"""tools/svg_to_coloring.py: the safety clean-up of model-made SVG and the coloring-page rules."""
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))

import svg_to_coloring as sc  # noqa: E402

EVIL = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 2048 2048" '
        'onload="alert(1)"><script>alert(2)</script><foreignObject><div/></foreignObject>'
        '<image href="http://x/y.png"/><use xlink:href="http://x/#a"/>'
        '<a href="javascript:alert(3)"><path d="M0 0L10 10"/></a>'
        '<path d="M100 100 L900 100 L900 900 Z" fill="url(http://x/#g)" style="fill:#f00;behavior:url(x.htc)"/>'
        '<rect x="0" y="0" width="2048" height="2048" fill="#123456" onclick="x()"/>'
        '<linearGradient id="g" xlink:href="#h"/></svg>')


def test_clean_strips_everything_that_can_run_or_fetch():
    out, _ = sc.clean(EVIL)
    for bad in ("script", "onload", "onclick", "foreignObject", "<image", "javascript", "http://x", "behavior", "<a"):
        assert bad not in out
    assert 'href="#h"' in out            # a local gradient link survives
    assert "fill:#f00" in out            # the safe half of a style survives


def test_clean_keeps_local_use_only():
    out, _ = sc.clean('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
                      '<defs><path id="b" d="M0 0L5 5"/></defs><use xlink:href="#b"/><use href="#b"/>'
                      '<use href="data:x#b"/></svg>')
    assert out.count('href="#b"') == 2 and "data:" not in out


def test_clean_refuses_entities_and_non_svg():
    for bad in ('<!DOCTYPE svg [<!ENTITY a "b">]><svg xmlns="http://www.w3.org/2000/svg"/>',
                '<html xmlns="http://www.w3.org/1999/xhtml"/>'):
        try:
            sc.clean(bad)
        except ValueError:
            continue
        raise AssertionError("accepted: " + bad)


def test_crop_back_to_the_picture():
    _, notes = sc.clean('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2048 2048"/>', crop_to=(1000, 500, 2048))
    assert notes["viewBox"] == [0.0, 512.0, 2048.0, 1024.0]


ART = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2048 2048">'
       '<rect x="0" y="0" width="2048" height="2048" fill="#7fb04a"/>'                        # big light: outlined
       '<path d="M100 100 L1100 100 L1100 105 L100 105 Z" fill="#111"/>'                      # thin dark: ink line
       '<path d="M500 500 L1500 500 L1500 1500 L500 1500 Z" fill="#000"/>'                     # big dark: outlined
       '<circle cx="50" cy="50" r="5" fill="#f00"/>'                                            # speck: dropped
       '<g transform="scale(10)"><rect x="10" y="10" width="20" height="20" fill="#aaa"/></g>'  # scaled: outlined
       '<path d="M0 2000 L2048 2000" fill="none" stroke="#c00" stroke-width="1"/>'             # long stroke: line
       '<circle cx="1800" cy="300" r="20" fill="#050505"/>'                                     # small dark: an eye
       '<path d="M300 300 L1700 300 L1700 1700 Z" fill="#fff" opacity="0.3"/>'                 # see-through: shading
       '<path d="M10 10 L30 30" fill="none" stroke="#000"/>'                                     # short stroke: texture
       '<path d="M100 900 110 890M600 900 610 890M1200 900 1210 890M1900 900 1910 890" fill="none" stroke="#000"/>'
       '<text x="5" y="5">hi</text></svg>')


def test_coloring_rules():
    page, notes = sc.coloring(ART)
    assert notes == {"outlined": 2, "ink": 2, "lines": 1, "dropped_small": 1, "dropped_texture": 2,
                     "dropped_shading": 1, "mode": "illustration"}
    assert not any(c in page for c in ("#7fb04a", "#f00", "#c00", "#aaa", "#111"))
    assert "<text" not in page
    widths = [float(x) for x in re.findall(r'stroke-width="([0-9.]+)"', page)]
    assert min(widths) < 1 < 4 < max(widths)   # the outline inside scale(10) is drawn 10x thinner in its own units


def test_line_art_is_kept_as_it_is():
    art = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000"><rect width="1000" height="1000" fill="#fff"/>'
           '<path d="M100 100 H900 V900 H100 Z M150 150 V850 H850 V150 Z" fill="#000" fill-rule="evenodd"/>'
           '<path d="M300 300 C 400 200 600 200 700 300" fill="#fff" stroke="#222" stroke-width="12"/>'
           '<circle cx="400" cy="400" r="40" fill="#111"/><circle cx="600" cy="400" r="40" fill="#0a0a0a"/></svg>')
    page, notes = sc.coloring(art)
    assert notes["mode"] == "line art" and notes["ink"] == 3
    assert page.count('stroke="#000"') == 1          # the stroked curve keeps its line; nothing new is outlined


def test_cli_writes_page_and_png(tmp_path):
    src = tmp_path / "pic.svg"
    src.write_text("model said: " + ART + " done")
    assert sc.main([str(src), "--png"]) == 0
    assert (tmp_path / "pic.coloring.svg").read_text().startswith("<svg")
    assert (tmp_path / "pic.coloring.png").read_bytes()[:4] == b"\x89PNG"
