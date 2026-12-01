# Photo → coloring page: four pipelines on five photos

The sheets and SVGs behind [`reference/unlimited-svg.md`](../../reference/unlimited-svg.md) (numbers, method,
findings). December 2026, one AMD Radeon AI PRO R9700.

- `comparison.png`: each photo through **A** `lib/photolib.py`, **B** Unlimited-SVG on the photo +
  `tools/svg_to_coloring.py`, **C** Qwen-Image 2.1 edit asked for a coloring page, **D** C's page vectorized by
  Unlimited-SVG + `tools/svg_to_coloring.py`. "(not run)" cells were not tried (each Unlimited-SVG photo run took
  15-20 minutes on the test machine). The P-H3-Image editor's pages are described in the reference but not shown
  (licence).
- `unlimited-svg-on-photo.png`: what Unlimited-SVG actually draws from a photo (a flat vector illustration) and
  the coloring page made from it.
- `svg/`: the vector pages, cleaned by `svg_to_coloring` (safe to open in a browser).

Photos: Wikimedia Commons, credited in [`CREDITS.md`](../../CREDITS.md) (CC BY-SA 2.0/3.0/4.0 and public
domain). Everything in this folder is a derivative of them and is shared under **CC BY-SA 4.0**. Made with Baidu's
Unlimited-SVG (MIT) and Qwen-Image 2.1 (Apache-2.0).
