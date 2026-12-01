# Unlimited-SVG and image editors for photo-to-coloring-page — what we measured

*December 2026. Five open-licensed photos (credits in `CREDITS.md`), one AMD Radeon AI PRO R9700 (32 GB), Linux.*

[Unlimited-SVG](https://huggingface.co/baidu/Unlimited-SVG) (Baidu, MIT) redraws any picture as a structured SVG:
DeepSeek-OCR's image encoder plus a 3.3B mixture-of-experts decoder (0.5B active per token). It came out on
2026-12-01; this page is a first look at whether it helps make coloring pages from photos, next to this skill's own
local tracer (`lib/photolib.py`) and to instruction-following image editors that are told to "turn this photo into a
coloring book page".

## The pipelines compared

| | pipeline | output | runs on |
|---|---|---|---|
| A | `lib/photolib.py` (this skill, OpenCV) | SVG | CPU, 5-25 s |
| B | Unlimited-SVG on the photo → `tools/svg_to_coloring.py` | SVG | GPU, 7-15k tokens |
| C | image editor on the photo (one fixed instruction) | PNG | GPU, 1-3 min |
| D | C, then Unlimited-SVG on the editor's line art → `tools/svg_to_coloring.py` | SVG | GPU |

Editors tried: **Qwen-Image 2.1 edit** (Apache-2.0; 25 steps, 1024 px) and **P-H3-Image edit** (Pruna's LoRA on
MiniMax H3; 8 steps, 2 MP). A third, Qwen-Image-Edit 2511, could not run on the test machine (missing text encoder).
P-H3-Image's pictures are not reproduced here: its base model's community licence restricts use by territory and to
non-commercial purposes, so only its numbers are reported. The instruction, the same for every photo and editor:

> Turn this photo into a printable children's coloring book page: clean, bold, closed black outlines on a pure white
> background. No shading, no gray tones, no color, no hatching or fur texture lines, no text. Keep the main subject's
> pose, shape and recognizable features, simplified into large areas a five-year-old can color. Replace a busy
> background with a few simple outlines or leave it white.

## Results

See `examples/photo-comparison/` for the sheets. Numbers are from `tools/page_metrics.py` on the finished page at
1200 px: **regions** = white areas a child can color (≥ 0.05 % of the page), **slivers** = fiddly white areas
(0.002-0.05 %), **specks** = ink blobs < 0.01 %, **gray** = share of pixels that are neither clean white nor clean ink.

Regions / slivers / specks per page (higher regions with few slivers and specks = easier to color and to print):

| photo | A photolib | B Unlimited-SVG on photo | C Qwen-Image 2.1 edit | D = C → Unlimited-SVG | C' P-H3-Image edit | D' = C' → Unlimited-SVG |
|---|---|---|---|---|---|---|
| dog | 2 / 4 / 7 | **66** / 46 / 1 | 3 / 9 / 1 | 1 / 4 / 0 (outline lost a leg) | out of memory | — |
| teddy | 3 / 0 / 0 | 21 / 5 / 13 | 4 / 2 / 8 | 4 / 2 / 1 | **9 / 2 / 0** | **9 / 2 / 0** |
| cat | 2 / 4 / 6 | not run | 8 / 4 / 50, **kept colour** | — | 7 / 10 / 0 | 8 / 22 / 5 |
| tractor | 2 / 4 / 1 | not run | 29 / 79 / 32, **kept colour** | — | 47 / 68 / 26 | — |
| train | 4 / 25 / 16 | not run | 17 / 40 / 427, **kept colour** | — | 41 / 118 / 465 | — |

Time per picture on the R9700: A 5-25 s (CPU); C 110-190 s (Qwen-Image 2.1), 55-65 s (P-H3-Image); Unlimited-SVG
2,600-5,500 tokens / 100-480 s on editor line art, 7,300-13,200 tokens / 15-20 min on a photo (B), including the
stalls described below. For scale: this skill's own hand-built cover page scores 33 / 63 / 18.

## What we learned

1. **Ask an image editor for the page; don't trace the photo.** Both editors removed backgrounds, closed the
   outlines and kept faces, which tracing (A) never does: `photolib`'s outlines rarely close, so its pages have only
   2-4 colorable regions. P-H3-Image gave the most "coloring-book" pages (bold, simple, closed; teddy and cat had zero
   specks) and was the faster editor.
2. **Editors ignore "no colour" on busy pictures.** Qwen-Image 2.1 returned a coloured cat, tractor and train (3 of
   5) despite the instruction; P-H3-Image never did here. Always check the page for colour (the `gray` number, or a
   look) before printing.
3. **Busy scenes stay hard.** A steam train with smoke over a bridge gives hundreds of specks with every method; pick
   one framed subject.
4. **Unlimited-SVG is an excellent vectorizer for bold line art** (D'): the P-H3 teddy came back the same page as
   clean, scalable paths, eyes and nose solid, in 2,600 tokens. **Thin lines lose pieces**: on Qwen-Image's
   hairline dog the model dropped the belly and a hind leg (D). Feed it bold lines.
5. **Unlimited-SVG straight from a photo (B) is a different product**: a flat vector *illustration* of the photo
   (background, shading, grass) that `svg_to_coloring` turns into a detailed page (66 regions for the dog). Good for
   older children; too busy for ages 3-6, and the slowest path.

## Unlimited-SVG in practice

- **What it draws.** On a photo it does not trace edges: it *re-illustrates* the picture as a flat vector drawing
  (layers of filled shapes, gradients for shading, repeated `<use>` marks for grass and fur). That is why the raw SVG
  is not yet a coloring page, and why `tools/svg_to_coloring.py` exists: it drops see-through shading layers and short
  texture marks, keeps small dark shapes (eyes, nose) solid, and outlines everything else.
- **Length.** A photo took 7,000-13,000 tokens; editor line art 4,000-8,000. A run that never closes its `</svg>` hit
  the cap: raise `--max-tokens`.
- **Loops.** Greedy decoding loops (one straight line repeated until the cap) on photos *and* on line art. Sample:
  0.6 for photos (Baidu's advice), 0.3 for drawings. `tools/unlimited_svg.py` also stops a run whose last 600 tokens
  repeat.
- **Old Transformers.** The model's own code needs `transformers==4.46.3` (it uses cache APIs removed later), and its
  safetensors file has no metadata (Baidu's loader works around it; so does `tools/unlimited_svg.py`).
- **Speed (R9700, PyTorch ROCm 7.2, eager attention).** Baidu's MoE code forces a GPU→CPU sync in every layer of
  every token; replacing it for decode steps (`fast_moe` in `tools/unlimited_svg.py`, identical results to rounding)
  took decoding from ~25 to ~37 tokens/s. On the test machine (a VM with the card passed through) decoding also
  paused for minutes at a time; part of that was the kernel's NUMA balancing (fixed by the script's opt-out), part is
  still unexplained, so real throughput there was 8-15 tokens/s, i.e. **5-20 minutes per picture**. Baidu's vLLM
  path should be much faster on NVIDIA; it was not tried here.
- **Checked.** `tools/unlimited_svg.py` itself was run on the R9700 (ROCm 7.2, torch 2.13, Transformers 4.46.3) on
  an editor page: 2,399 tokens, a clean vector page. On NVIDIA it is untested here.
- **Safety.** The SVG is model output that will be opened in a browser. `svg_to_coloring.clean` keeps an allow-list
  of drawing elements only (no script, foreignObject, image, event handlers, external links or entities).

## How to use it with this skill

1. Photo of a pet, a toy or a vehicle → **an image editor first** (pipeline C) if you have one; check the page has no
   color left (editors sometimes ignore "no color").
2. Want a vector page (it scales to any paper, and `lib/validate.py` and the PDF assembly work on it)? Run the
   editor's PNG through `tools/unlimited_svg.py --kind drawing` (pipeline D), or straight through Unlimited-SVG from
   the photo (pipeline B) for a more detailed, illustrated page.
3. No GPU? `lib/photolib.py` (pipeline A) stays the offline default: deterministic and fast, but its outlines rarely
   close, so it gives few colorable regions.

Photos of real children never belong in this pipeline (see the README); none were used here.
