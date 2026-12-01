#!/usr/bin/env python3
"""unlimited_svg.py — trace pictures into SVG with Baidu's Unlimited-SVG on a local GPU, then make coloring pages.

    pip install -r requirements-unlimited-svg.txt        # torch for YOUR card (CUDA or ROCm) first, see that file
    python3 tools/unlimited_svg.py --kind drawing lineart.png
    python3 tools/unlimited_svg.py --kind photo dog.jpg cat.jpg --out traced/

For each picture it writes <out>/<name>/trace.svg (the model's SVG, cleaned so it is safe to open), coloring.svg
(black outlines on white, tools/svg_to_coloring.py) and PNG previews of both. See reference/unlimited-svg.md for what
to expect: on a photo the model draws a flat vector illustration (10-15k tokens, several minutes); on line art made by
an image editor it gives a clean vector page (4-8k tokens).

The model is https://huggingface.co/baidu/Unlimited-SVG (MIT), DeepSeek-OCR's encoder + a 3.3B mixture-of-experts
decoder. Baidu's code calls .cuda(): it needs a GPU (an AMD card works with the ROCm build of torch: "cuda" is HIP).
What this script adds to Baidu's example, all without touching the model's files:

  * fast_moe   Baidu's MoE layer copies per-expert token counts to the CPU in every layer of every decoded token;
               decode steps here gather the chosen experts' weights and use batched matmuls instead (~1.5x faster on
               an AMD R9700, same numbers to rounding).
  * loop guard greedy decoding loops on photos AND line art (one straight line repeated to the cap): photos are
               sampled at 0.6, drawings at 0.3, and a run whose last 600 tokens repeat is stopped as "looped".
  * NUMA       Linux, AMD: with the kernel's NUMA balancing on, page scans make the GPU driver evict and restore the
               process's queues (decoding stalls; "restore_userptr_worker hogged CPU" in the kernel log). The script
               opts itself out (set_mempolicy MPOL_BIND on all nodes, no locality change) when the kernel lets it.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("TORCH_DISABLE_NATIVE_JIT", "1")      # AMD: keep torch off Triton kernels that need a compiler

REVISION = "b639846504cd82058351bd2db65da17c4a848b6c"       # the revision these notes were measured on
CANVAS = 2048
TEMPERATURE = {"drawing": 0.3, "photo": 0.6}
LOOP_WINDOW, LOOP_PERIOD = 600, 64


def numa_opt_out() -> str:
    if sys.platform != "linux" or os.uname().machine != "x86_64" or not os.path.isdir("/sys/devices/system/node"):
        return "not needed here"
    import ctypes
    nodes = [int(d[4:]) for d in os.listdir("/sys/devices/system/node") if d.startswith("node") and d[4:].isdigit()]
    if len(nodes) < 2:
        return "one NUMA node: not needed"
    mask = ctypes.c_ulong(sum(1 << n for n in nodes))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(238, 2, ctypes.byref(mask), 64) != 0:      # set_mempolicy(MPOL_BIND, mask, maxnode)
        return f"could not opt out of NUMA balancing ({os.strerror(ctypes.get_errno())})"
    return "opted out of NUMA balancing"


def fast_moe(model, max_tokens: int = 8) -> int:
    """Replace each DeepseekV2MoE.moe_infer for decode steps (<= max_tokens tokens) with a sync-free version."""
    import torch

    patched = 0
    for module in model.modules():
        if type(module).__name__ != "DeepseekV2MoE" or getattr(module, "ep_size", 1) != 1:
            continue
        experts = module.experts
        wg = torch.stack([e.gate_proj.weight for e in experts])        # (E, I, H)
        wu = torch.stack([e.up_proj.weight for e in experts])          # (E, I, H)
        wd = torch.stack([e.down_proj.weight for e in experts])        # (E, H, I)

        def moe_infer(x, topk_ids, topk_weight, _o=module.moe_infer, _g=wg, _u=wu, _d=wd, _a=experts[0].act_fn):
            if x.shape[0] > max_tokens:
                return _o(x, topk_ids, topk_weight)
            g = torch.einsum("th,tkih->tki", x, _g[topk_ids])
            u = torch.einsum("th,tkih->tki", x, _u[topk_ids])
            y = torch.einsum("tki,tkhi->tkh", _a(g) * u, _d[topk_ids])
            return (y.type(topk_weight.dtype) * topk_weight.unsqueeze(-1)).sum(dim=1).type(x.dtype)

        module.moe_infer = moe_infer
        patched += 1
    return patched


def load(model_id: str, use_fast_moe: bool, threads: int):
    import torch

    torch.set_num_threads(threads)                              # the GPU does the work; many CPU threads only contend
    from huggingface_hub import snapshot_download
    from safetensors import safe_open
    from safetensors.torch import load_file
    from transformers import AutoModel, AutoTokenizer

    path = model_id if os.path.isdir(model_id) else snapshot_download(model_id, revision=REVISION)
    tokenizer = AutoTokenizer.from_pretrained(path, trust_remote_code=True)
    options: dict = {"low_cpu_mem_usage": True}
    weights = list(Path(path).glob("model*.safetensors"))
    if len(weights) == 1:                                       # Baidu's own workaround: the file has no metadata
        with safe_open(str(weights[0]), framework="pt", device="cpu") as shard:
            if shard.metadata() is None:
                options = {"low_cpu_mem_usage": False, "state_dict": load_file(str(weights[0]))}
    model = AutoModel.from_pretrained(path, trust_remote_code=True, use_safetensors=True, torch_dtype=torch.bfloat16,
                                      attn_implementation="eager", **options).eval().cuda()
    options.clear()                                             # drop the CPU copy of the weights
    torch.backends.cudnn.enabled = False                        # AMD: MIOpen searches per shape and keeps no cache here
    patched = fast_moe(model) if use_fast_moe else 0
    return torch, tokenizer, model, patched


def trace(torch, tokenizer, model, image_path: Path, kind: str, max_tokens: int, work: Path) -> dict:
    from PIL import Image, ImageOps
    from transformers import StoppingCriteria, StoppingCriteriaList

    state = {"tokens": 0, "looped": False}

    class Guard(StoppingCriteria):
        def __init__(self):
            self.start = None

        def __call__(self, input_ids, scores, **kw):
            n = input_ids.shape[1]
            self.start = n if self.start is None else self.start
            state["tokens"] = n - self.start
            if state["tokens"] and state["tokens"] % 1000 == 0:
                print(f"  {state['tokens']} tokens in {time.monotonic() - t0:.0f} s", flush=True)
            if state["tokens"] % 200 == 0 and state["tokens"] >= LOOP_WINDOW:
                tail = input_ids[0, -LOOP_WINDOW:]
                if any(bool((tail[p:] == tail[:-p]).all()) for p in range(1, LOOP_PERIOD + 1)):
                    state["looped"] = True
                    return True
            return False

    original = model.generate
    temperature = TEMPERATURE[kind]

    def generate(*args, **kwargs):
        kwargs.pop("temperature", None)
        kwargs.update(max_new_tokens=max_tokens, no_repeat_ngram_size=0, repetition_penalty=1,
                      do_sample=True, temperature=temperature, top_p=1.0,
                      stopping_criteria=StoppingCriteriaList([Guard()]))
        return original(*args, **kwargs)

    model.generate = generate
    t0 = time.monotonic()
    with Image.open(image_path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
            rgba = im.convert("RGBA")
            flat = Image.new("RGB", rgba.size, (255, 255, 255))
            flat.paste(rgba, mask=rgba.getchannel("A"))
            im = flat
        im = im.convert("RGB")
        size = im.size
        prepared = work / "input.png"
        ImageOps.pad(im, (CANVAS, CANVAS), method=Image.Resampling.BICUBIC, color=(127, 127, 127)).save(prepared)
    try:
        with torch.inference_mode():
            raw = model.infer(tokenizer, prompt="<image> SVG:", image_file=str(prepared), output_path=str(work),
                              base_size=CANVAS, image_size=CANVAS, crop_mode=False, eval_mode=True)
    finally:
        model.generate = original
    return {"raw": raw, "size": size, "seconds": round(time.monotonic() - t0, 1), **state}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Trace pictures with Unlimited-SVG and make coloring pages.")
    ap.add_argument("images", nargs="+", type=Path)
    ap.add_argument("--kind", choices=sorted(TEMPERATURE), default="photo",
                    help="photo (sampled at 0.6) or drawing: line art, cartoons, logos (0.3)")
    ap.add_argument("--model", default="baidu/Unlimited-SVG", help="Hugging Face id or a local snapshot folder")
    ap.add_argument("--max-tokens", type=int, default=16000)
    ap.add_argument("--out", type=Path, default=Path("traced"))
    ap.add_argument("--no-fast-moe", action="store_true", help="use Baidu's MoE code as is")
    ap.add_argument("--threads", type=int, default=min(8, os.cpu_count() or 8), help="CPU threads for torch (default 8)")
    args = ap.parse_args(argv)

    print(numa_opt_out(), flush=True)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import svg_to_coloring as sc

    t0 = time.monotonic()
    torch, tokenizer, model, patched = load(args.model, not args.no_fast_moe, args.threads)
    print(f"model loaded in {time.monotonic() - t0:.0f} s; fast MoE on {patched} layers", flush=True)
    work = args.out / ".work"
    work.mkdir(parents=True, exist_ok=True)
    for image in args.images:
        r = trace(torch, tokenizer, model, image, args.kind, args.max_tokens, work)
        m = re.search(r"<svg\b.*?</svg>", r["raw"], re.DOTALL)
        status = ("looped" if r["looped"] else "incomplete (raise --max-tokens)" if m is None else "ok")
        print(f"{image}: {status}, {r['tokens']} tokens in {r['seconds']} s", flush=True)
        if m is None or r["looped"]:
            continue
        dest = args.out / image.stem
        dest.mkdir(parents=True, exist_ok=True)
        cleaned, _ = sc.clean(m.group(), crop_to=(*r["size"], CANVAS))
        page, notes = sc.coloring(cleaned)
        for name, svg in (("trace", cleaned), ("coloring", page)):
            (dest / f"{name}.svg").write_text(svg, encoding="utf-8")
            sc.preview(svg, dest / f"{name}.png", 1024)
        print(f"  -> {dest}/ coloring: {notes}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
