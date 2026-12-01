#!/usr/bin/env python3
"""svg_to_coloring.py — turn any SVG of a picture into a safe, printable coloring page.

Made for the output of image-to-SVG models such as Baidu's Unlimited-SVG (see reference/unlimited-svg.md), which
redraw a photo as a flat vector illustration with colour fills, shading layers and texture strokes. Standard library
only; cairosvg (already a dependency) for the optional PNG preview.

    python3 tools/svg_to_coloring.py picture.svg                 # -> picture.coloring.svg
    python3 tools/svg_to_coloring.py picture.svg --png           # + picture.coloring.png
    python3 tools/svg_to_coloring.py raw.txt --crop 1280x936     # model output padded onto a square: crop it back

clean(svg, crop_to)  an allow-list copy: only drawing elements and presentation attributes survive; <use>, <pattern>
                     and gradients may point only at a local #id. No <script>, <foreignObject>, <image>, event
                     handlers, external href or url(), CSS imports, DOCTYPE or entities. Model output gets opened
                     in browsers: it keeps nothing that can run or fetch. crop_to = (width, height, canvas) when the
                     model saw the picture padded onto a square canvas.
coloring(svg)        line art (nearly all fills near-black or near-white, e.g. an image editor's coloring page) is kept
                     as it is, only the colour goes. Otherwise: see-through layers (shading, highlights) and short marks (fur, grass texture, hatching) are
                     dropped; small dark shapes (eyes, nose) and thin dark ones (the drawing's own lines) stay solid
                     black; every other filled shape becomes white with a ~3 pt black outline; specks go; gradients,
                     colour and text go. The thresholds are named constants below; they were tuned on real photos
                     traced by Unlimited-SVG (a dog, a teddy bear, a cat, a tractor, a train).
preview(svg, path)   a PNG, nothing fetched.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET

NS = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"
SHAPES = {"path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}
ELEMENTS = SHAPES | {"svg", "g", "defs", "linearGradient", "radialGradient", "stop", "clipPath", "text", "tspan", "use",
                     "symbol", "pattern"}
LINKERS = {"linearGradient", "radialGradient", "use", "pattern"}          # may point at a local #id, nothing else
ATTRS = {
    "id", "class", "viewBox", "width", "height", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "d",
    "points", "transform", "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity",
    "stroke-linecap", "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset", "opacity",
    "clip-path", "clip-rule", "clipPathUnits", "gradientUnits", "gradientTransform", "offset", "stop-color",
    "stop-opacity", "fx", "fy", "fr", "spreadMethod", "preserveAspectRatio", "font-size", "font-family",
    "font-weight", "text-anchor", "dominant-baseline", "style", "version", "color", "visibility", "display",
    "patternUnits", "patternContentUnits", "patternTransform",
}
STYLE_KEYS = {"fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
              "stroke-dasharray", "stroke-dashoffset",
              "stroke-linejoin", "opacity", "stop-color", "stop-opacity", "font-size", "font-family", "font-weight",
              "display", "visibility", "color"}
LOCAL_URL = re.compile(r"^\s*url\(\s*['\"]?#[A-Za-z0-9_.:-]+['\"]?\s*\)\s*$")
MAX_BYTES = 8 * 2**20
MAX_ELEMENTS = 60000
MIN_AREA = 0.00015            # of the page: ~25 x 25 px on a 2048 page
INK_LUMA = 0.30               # a small fill darker than this is "ink" (eyes, nose): solid black
LINE_LUMA = 0.20              # a thin fill darker than this is one of the drawing's own lines: solid black
SMALL_INK = 0.01              # "small": its box is under 1 % of the page
TEXTURE = 0.03                # a stroke or repeated mark shorter than 3 % of the page diagonal is texture: dropped
SHADING_OPACITY = 0.6         # a layer more see-through than this is shading or a highlight: dropped
BACKGROUND = 0.9              # a shape covering this much of the page is the backdrop: white, not outlined
LINE_ART_MID = 0.1            # at most this share of fills in mid tones = the picture is line art already
LINE_WIDTH = 0.0035           # outline width, as a share of the page's long side (≈ 3 pt on a letter page)

ET.register_namespace("", NS)
ET.register_namespace("xlink", XLINK)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _safe_value(key: str, value: str) -> bool:
    if "url(" in value.lower():
        return bool(LOCAL_URL.match(value))
    return not any(bad in value.lower() for bad in ("javascript:", "expression(", "@import", "data:"))


def _clean_style(style: str) -> str:
    keep = []
    for part in style.split(";"):
        if ":" not in part:
            continue
        k, v = (x.strip() for x in part.split(":", 1))
        if k.lower() in STYLE_KEYS and _safe_value(k, v):
            keep.append(f"{k.lower()}:{v}")
    return ";".join(keep)


def _numbers(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", text or "")]


def clean(svg: str, crop_to: tuple[int, int, int] | None = None) -> tuple[str, dict]:
    if len(svg.encode()) > MAX_BYTES:
        raise ValueError("the SVG is larger than 8 MiB")
    if "<!DOCTYPE" in svg or "<!ENTITY" in svg:
        raise ValueError("the SVG declares a DOCTYPE or entities")
    src = ET.fromstring(svg)
    if _local(src.tag) != "svg":
        raise ValueError("the root element is not <svg>")
    notes = {"kept": 0, "dropped_elements": 0, "dropped_attributes": 0}

    def copy(node, parent):
        name = _local(node.tag)
        if name not in ELEMENTS or (node.tag.startswith("{") and not node.tag.startswith("{" + NS)):
            notes["dropped_elements"] += 1 + sum(1 for _ in node.iter()) - 1
            return
        if notes["kept"] >= MAX_ELEMENTS:
            notes["dropped_elements"] += 1
            return
        out = ET.Element(f"{{{NS}}}{name}") if parent is None else ET.SubElement(parent, f"{{{NS}}}{name}")
        notes["kept"] += 1
        for k, v in node.attrib.items():
            key = _local(k)
            if k.startswith("{") and key != "href":
                notes["dropped_attributes"] += 1
                continue
            if key == "href":
                if re.fullmatch(r"#[A-Za-z0-9_.:-]{1,64}", v) and name in LINKERS:
                    out.set("href", v)
                else:
                    notes["dropped_attributes"] += 1
                continue
            if key == "style":
                v = _clean_style(v)
                if v:
                    out.set(key, v)
                continue
            if key not in ATTRS or not _safe_value(key, v):
                notes["dropped_attributes"] += 1
                continue
            out.set(key, v)
        if name in {"text", "tspan"} and node.text:
            out.text = node.text[:200]
        for child in node:
            copy(child, out)
        return out

    root = copy(src, None)
    vb = _numbers(root.get("viewBox", ""))
    if len(vb) != 4:
        w, h = _numbers(root.get("width", "")), _numbers(root.get("height", ""))
        vb = [0.0, 0.0, w[0] if w else 2048.0, h[0] if h else 2048.0]
    if crop_to:
        width, height, canvas = crop_to
        scale = canvas / max(width, height)
        fx, fy = (canvas - width * scale) / 2 / canvas, (canvas - height * scale) / 2 / canvas
        vb = [vb[0] + fx * vb[2], vb[1] + fy * vb[3], vb[2] * (1 - 2 * fx), vb[3] * (1 - 2 * fy)]
    root.set("viewBox", " ".join(f"{x:.2f}".rstrip("0").rstrip(".") for x in vb))
    root.set("width", f"{vb[2]:.0f}")
    root.set("height", f"{vb[3]:.0f}")
    notes["viewBox"] = [round(x, 2) for x in vb]
    return ET.tostring(root, encoding="unicode"), notes


# ---------------------------------------------------------------------------------------------- geometry ---------


def _matrix(transform: str) -> tuple[float, ...]:
    """The transform attribute as one affine matrix (a, b, c, d, e, f)."""
    m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for op, args in re.findall(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)", transform or ""):
        n = _numbers(args)
        if op == "matrix" and len(n) == 6:
            t = tuple(n)
        elif op == "translate" and n:
            t = (1, 0, 0, 1, n[0], n[1] if len(n) > 1 else 0)
        elif op == "scale" and n:
            t = (n[0], 0, 0, n[1] if len(n) > 1 else n[0], 0, 0)
        elif op == "rotate" and n:
            a = math.radians(n[0])
            cx, cy = (n[1], n[2]) if len(n) == 3 else (0, 0)
            c, s = math.cos(a), math.sin(a)
            t = (c, s, -s, c, cx - c * cx + s * cy, cy - s * cx - c * cy)
        elif op in ("skewX", "skewY") and n:
            k = math.tan(math.radians(n[0]))
            t = (1, 0, k, 1, 0, 0) if op == "skewX" else (1, k, 0, 1, 0, 0)
        else:
            continue
        a, b, c, d, e, f = m
        m = (a * t[0] + c * t[1], b * t[0] + d * t[1], a * t[2] + c * t[3], b * t[2] + d * t[3],
             a * t[4] + c * t[5] + e, b * t[4] + d * t[5] + f)
    return m


def _path_points(d: str) -> list[tuple[float, float]]:
    """End and control points of a path (enough for a bounding box and a rough area)."""
    return [q for sub in _subpaths(d) for q in sub]


def _subpaths(d: str) -> list[list[tuple[float, float]]]:
    """The points of a path, one list per subpath (each M/m starts one)."""
    subs: list[list[tuple[float, float]]] = []
    pts, x, y, sx, sy = [], 0.0, 0.0, 0.0, 0.0
    for cmd, args in re.findall(r"([MmLlHhVvCcSsQqTtAaZz])([^MmLlHhVvCcSsQqTtAaZz]*)", d or ""):
        n = _numbers(args)
        rel = cmd.islower()
        c = cmd.upper()
        if c == "Z":
            x, y = sx, sy
            pts.append((x, y))
            continue
        step = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "A": 7}[c]
        for i in range(0, len(n) - step + 1, step):
            g = n[i:i + step]
            if c == "H":
                x = x + g[0] if rel else g[0]
            elif c == "V":
                y = y + g[0] if rel else g[0]
            elif c == "A":
                x, y = (x + g[5], y + g[6]) if rel else (g[5], g[6])
            else:
                for j in range(0, step - 2, 2):
                    pts.append((x + g[j], y + g[j + 1]) if rel else (g[j], g[j + 1]))
                x, y = (x + g[-2], y + g[-1]) if rel else (g[-2], g[-1])
            if c == "M" and i == 0:
                sx, sy = x, y
                pts = []
                subs.append(pts)
            elif not subs:
                subs.append(pts)
            pts.append((x, y))
    return subs


def _shape_points(el) -> list[tuple[float, float]]:
    name, g = _local(el.tag), (lambda k: (_numbers(el.get(k, "0")) or [0.0])[0])
    if name == "path":
        return _path_points(el.get("d", ""))
    if name == "rect":
        x, y, w, h = g("x"), g("y"), g("width"), g("height")
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    if name in ("circle", "ellipse"):
        cx, cy = g("cx"), g("cy")
        rx, ry = (g("r"), g("r")) if name == "circle" else (g("rx"), g("ry"))
        return [(cx + rx * math.cos(t / 16 * math.tau), cy + ry * math.sin(t / 16 * math.tau)) for t in range(16)]
    if name == "line":
        return [(g("x1"), g("y1")), (g("x2"), g("y2"))]
    n = _numbers(el.get("points", ""))
    return list(zip(n[0::2], n[1::2]))


def _area(pts) -> tuple[float, float]:
    """(bounding-box area, |shoelace area|) of a point list."""
    if len(pts) < 2:
        return 0.0, 0.0
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    box = (max(xs) - min(xs)) * (max(ys) - min(ys))
    shoe = abs(sum(pts[i][0] * pts[i - 1][1] - pts[i - 1][0] * pts[i][1] for i in range(len(pts)))) / 2
    return box, shoe


def _luma(color: str | None) -> float | None:
    """0 (black) .. 1 (white) for #rgb, #rrggbb, rgb() and a few names; None for none/url/unknown."""
    if not color:
        return None
    c = color.strip().lower()
    names = {"black": "#000000", "white": "#ffffff", "gray": "#808080", "grey": "#808080"}
    c = names.get(c, c)
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", c)
    if m:
        h = m.group(1)
        h = "".join(ch * 2 for ch in h) if len(h) == 3 else h
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    else:
        n = _numbers(c) if c.startswith("rgb") else []
        if len(n) < 3:
            return None
        r, g, b = (v / 100 if "%" in c else v / 255 for v in n[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _style(el, key: str, inherited: dict) -> str | None:
    for part in el.get("style", "").split(";"):
        if ":" in part and part.split(":", 1)[0].strip() == key:
            return part.split(":", 1)[1].strip()
    return el.get(key, inherited.get(key))


def _opacity(el, inherited: float) -> float:
    o = inherited
    for key in ("opacity", "fill-opacity"):
        v = _style(el, key, {})
        try:
            o *= float(v) if v is not None else 1.0
        except ValueError:
            pass
    return o


def _is_line_art(root) -> bool:
    """True when (almost) every filled shape is near-black or near-white: the picture is already line art (an image
    editor's coloring page, a cartoon). Then the colour rules would only hollow its bold lines out."""
    mid = total = 0
    for el in root.iter():
        if _local(el.tag) not in SHAPES:
            continue
        luma = _luma(_style(el, "fill", {}) or "")
        if luma is None:
            continue
        total += 1
        mid += 0.2 <= luma <= 0.85
    return total >= 3 and mid <= LINE_ART_MID * total


def coloring(svg: str) -> tuple[str, dict]:
    """A coloring page from a cleaned SVG (rules measured on real photos traced by Unlimited-SVG, 2026-12)."""
    root = ET.fromstring(svg)
    vb = _numbers(root.get("viewBox", "")) or [0, 0, 2048, 2048]
    page = vb[2] * vb[3]
    diag = math.hypot(vb[2], vb[3])
    width = LINE_WIDTH * max(vb[2], vb[3])
    notes = {"outlined": 0, "ink": 0, "lines": 0, "dropped_small": 0, "dropped_texture": 0, "dropped_shading": 0}
    ids = {e.get("id"): e for e in root.iter() if e.get("id")}
    for defs in [e for e in root.iter() if _local(e.tag) in ("defs",)]:
        for child in list(defs):                     # gradients and patterns go; shapes kept for <use> copies
            if _local(child.tag) in ("linearGradient", "radialGradient", "pattern", "clipPath"):
                defs.remove(child)

    def compose(matrix, m):
        a, b, c, d, e, f = matrix
        return (a * m[0] + c * m[1], b * m[0] + d * m[1], a * m[2] + c * m[3], b * m[2] + d * m[3],
                a * m[4] + c * m[5] + e, b * m[4] + d * m[5] + f)

    def page_points(el, here):
        return [(here[0] * x + here[2] * y + here[4], here[1] * x + here[3] * y + here[5]) for x, y in _shape_points(el)]

    def extent(pts) -> float:
        if len(pts) < 2:
            return 0.0
        xs, ys = [q[0] for q in pts], [q[1] for q in pts]
        return math.hypot(max(xs) - min(xs), max(ys) - min(ys))

    def walk(node, matrix, inherited, opacity):
        for el in list(node):
            name = _local(el.tag)
            here = compose(matrix, _matrix(el.get("transform", "")))
            inh = {k: _style(el, k, inherited) for k in ("fill", "stroke")}
            op = _opacity(el, opacity)
            dashed = (_style(el, "stroke-dasharray", {}) or "none").strip() not in ("none", "")
            for k in ("opacity", "fill-opacity", "stroke-opacity", "clip-path", "style", "stroke-dasharray",
                      "stroke-dashoffset"):
                el.attrib.pop(k, None)
            if name in ("text", "tspan", "clipPath", "linearGradient", "radialGradient", "stop", "pattern"):
                node.remove(el)
                continue
            if name == "defs":
                continue
            if op < SHADING_OPACITY:
                # a see-through layer: shading or a highlight in the model's drawing, not an edge of the picture
                node.remove(el)
                notes["dropped_shading"] += 1
                continue
            if name in ("g", "svg", "symbol"):
                walk(el, here, inh, op)
                continue
            if name == "use":
                ref = ids.get((el.get("href") or "#")[1:])
                if ref is None:
                    node.remove(el)
                    continue
                at = compose(here, (1, 0, 0, 1, (_numbers(el.get("x", "0")) or [0])[0], (_numbers(el.get("y", "0")) or [0])[0]))
                if extent(page_points(ref, at)) < TEXTURE * diag:
                    node.remove(el)                       # a repeated small mark: grass blade, fur stroke
                    notes["dropped_texture"] += 1
                    continue
                el.set("fill", "#fff")
                el.set("stroke", "#000")
                notes["outlined"] += 1
                continue
            if name not in SHAPES:
                continue
            pts = page_points(el, here)
            box, shoe = _area(pts)
            fill = inh["fill"] if inh["fill"] is not None else "#000"
            filled = fill.strip().lower() not in ("none", "transparent")
            scale = math.sqrt(abs(here[0] * here[3] - here[1] * here[2])) or 1.0
            if not filled or name in ("line", "polyline"):
                subs = _subpaths(el.get("d", "")) if name == "path" else [pts]
                marks = sorted(extent([(here[0] * x + here[2] * y + here[4], here[1] * x + here[3] * y + here[5])
                                       for x, y in sub]) for sub in subs) or [0.0]
                hatch = len(subs) >= 3 and marks[len(marks) // 2] < TEXTURE * diag
                if dashed or hatch or extent(pts) < TEXTURE * diag:
                    node.remove(el)                       # a short stroke: texture (fur, grass), not a contour
                    notes["dropped_texture"] += 1
                    continue
                el.set("fill", "none")
                el.set("stroke", "#000")
                on_page = (_numbers(el.get("stroke-width", "")) or [width])[0] * scale
                el.set("stroke-width", f"{min(max(on_page, width * 0.6), width * 1.5) / scale:.3g}")
                notes["lines"] += 1
                continue
            if box < MIN_AREA * page:
                node.remove(el)
                notes["dropped_small"] += 1
                continue
            luma = _luma(fill)
            thin = shoe < 0.25 * box or shoe < 0.002 * page
            small = box < SMALL_INK * page
            if lineart:
                # the picture is already black lines on white: keep it so, only the colour goes
                dark = luma is not None and luma < 0.5
                el.set("fill", "#000" if dark else "#fff")
                stroked = (inh["stroke"] or "none").strip().lower() not in ("none", "transparent")
                el.set("stroke", "#000" if stroked else "none")
                notes["ink" if dark else "outlined"] += 1
                continue
            if box >= BACKGROUND * page:
                el.set("fill", "#fff")                    # the backdrop: white, no frame around the page
                el.set("stroke", "none")
                continue
            if luma is not None and ((luma < INK_LUMA and small) or (luma < LINE_LUMA and thin)):
                el.set("fill", "#000")                    # eyes, nose, the drawing's own dark lines
                el.set("stroke", "none")
                notes["ink"] += 1
            else:
                el.set("fill", "#fff")
                el.set("stroke", "#000")
                el.set("stroke-width", f"{width / scale:.3g}")
                el.set("stroke-linejoin", "round")
                notes["outlined"] += 1

    lineart = _is_line_art(root)
    notes["mode"] = "line art" if lineart else "illustration"
    walk(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), {}, 1.0)
    bg = ET.Element(f"{{{NS}}}rect", {"x": str(vb[0]), "y": str(vb[1]), "width": str(vb[2]), "height": str(vb[3]),
                                      "fill": "#fff"})
    root.insert(0, bg)
    return ET.tostring(root, encoding="unicode"), notes


def preview(svg: str, path, size: int = 1024) -> None:
    import cairosvg

    def refuse(*_a, **_k):
        raise ValueError("no fetching")
    root = ET.fromstring(svg)
    vb = _numbers(root.get("viewBox", "")) or [0, 0, 1, 1]
    wide = vb[2] >= vb[3]
    args = dict(bytestring=svg.encode(), write_to=str(path), unsafe=False, background_color="white",
                **({"output_width": size} if wide else {"output_height": size}))
    try:
        cairosvg.svg2png(url_fetcher=refuse, **args)
    except TypeError:            # cairosvg 2.9 dropped url_fetcher; the SVG is cleaned and the container has no network
        cairosvg.svg2png(**args)


def main(argv=None) -> int:
    import argparse
    import pathlib as _p

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("svg", nargs="+", help="SVG files (or raw model output containing one <svg>...</svg>)")
    ap.add_argument("--crop", help="WxH of the original picture when the model saw it padded onto a square")
    ap.add_argument("--canvas", type=int, default=2048, help="side of that square canvas (default 2048)")
    ap.add_argument("--png", action="store_true", help="also write a 1024 px PNG preview")
    args = ap.parse_args(argv)
    crop = None
    if args.crop:
        w, h = (int(x) for x in args.crop.lower().split("x"))
        crop = (w, h, args.canvas)
    for name in args.svg:
        src = _p.Path(name)
        text = src.read_text(encoding="utf-8")
        m = re.search(r"<svg\b.*?</svg>", text, re.S)
        if m is None:
            print(f"{src}: no complete <svg> element")
            continue
        cleaned, notes = clean(m.group(), crop_to=crop)
        page, cnotes = coloring(cleaned)
        out = src.with_suffix(".coloring.svg")
        out.write_text(page, encoding="utf-8")
        if args.png:
            preview(page, out.with_suffix(".png"), 1024)
        print(f"{out}: {cnotes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
