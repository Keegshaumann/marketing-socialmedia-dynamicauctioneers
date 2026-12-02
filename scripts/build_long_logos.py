"""Build the studio's long (landscape) logos from the team's own artwork.

The board, the billboard, the app icon and the second ad layout carry the logo
on its side: the DS dragon with DYNAMIC beside it and AUCTIONEERS or REAL
ESTATE under that, both lines the same width. Until 1 Dec 2026 the studio typed
those words in its own font (Oswald) next to a crop of the square logo, so the
second line came out small and did not line up with the dragon (Nikki).

This lays the team's own pieces out the way their landscape logos do:

- the mark: the dragon cropped from the square logo the studio already uses
  (studio/assets/logos/logo-auctioneers-on-dark.png);
- the words: the vector DYNAMIC, AUCTIONEERS and REAL ESTATE from Marketing >
  2. MISC DESIGN FILES > 2. MARKETING & DESIGN ONLY > DYNAMIC REAL ESTATE WEBSITE >
  New Logos > SVG & PSD, copied to studio/assets/logos/src;
- the spacing: measured off the logo in Nikki's own Canva ad, DP2936 FOR SALE AD 2
  (src/team-canva-long-realestate.png, cut from that ad). Her ads set the words
  much bigger beside the dragon than the agency files do ("DA - LANDSCAPE
  LGO.png", "P24/DRE - AGENCY LOGO.png", copies in src/ as official-long-*.png):
  the words are 3.1 times the dragon's height wide instead of 2, and DYNAMIC
  starts near the dragon's top. The 1 Dec 2026 build followed the agency files
  and the team said the logo was still too small (2 Dec 2026).

Writes studio/assets/logos/long-auctioneers-on-dark.svg and
long-realestate-on-dark.svg. Needs rsvg-convert (to measure the words) and Pillow.

    python3.12 scripts/build_long_logos.py
"""

from __future__ import annotations

import base64
import io
import re
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

LOGOS = Path(__file__).resolve().parent.parent / "studio" / "assets" / "logos"
SRC = LOGOS / "src"

# The gold of the second line, left to right, sampled off the team's landscape logo.
GOLD = ("#ad884b", "#b59154", "#c1a163", "#caad6f", "#d3b87a")

# Measured off the logo in the team's Canva ad, in units of the mark's height: the
# gap between the mark and the words, the width of the words, and where the top of
# each line sits below the top of the mark. AUCTIONEERS takes REAL ESTATE's place.
SPACING = "team-canva-long-realestate.png"
LAYOUT = {
    "auctioneers": {"word": "AUCTIONEERS.svg"},
    "realestate": {"word": "REAL-ESTATE.svg"},
}

H = 1000  # the mark's height in the output's own units


def _runs(flags: list[bool]) -> list[tuple[int, int]]:
    out, start = [], None
    for i, v in enumerate(flags):
        if v and start is None:
            start = i
        if not v and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(flags)))
    return out


def measure_official(path: Path) -> dict[str, float]:
    """Where the mark and the two lines sit in a landscape logo on black."""
    im = Image.open(path).convert("RGB")
    w, h = im.size
    px = im.load()

    def on(x: int, y: int) -> bool:
        return max(px[x, y]) > 40

    cols = _runs([any(on(x, y) for y in range(h)) for x in range(w)])
    gaps = [cols[i + 1][0] - cols[i][1] for i in range(len(cols) - 1)]
    split = cols[gaps.index(max(gaps))][1]                 # the widest gap ends the mark
    mx = [x for x in range(split) for y in range(h) if on(x, y)]
    my = [y for x in range(split) for y in range(h) if on(x, y)]
    m_left, m_top, m_right, m_bottom = min(mx), min(my), max(mx) + 1, max(my) + 1
    rows = _runs([any(on(x, y) for x in range(split, w)) for y in range(h)])
    (d_top, _), (s_top, _) = rows[0], rows[1]
    wx = [x for x in range(split, w) for y in range(h) if on(x, y)]
    mh = m_bottom - m_top
    return {"gap": (min(wx) - m_right) / mh, "width": (max(wx) + 1 - min(wx)) / mh,
            "dynamic_top": (d_top - m_top) / mh, "second_top": (s_top - m_top) / mh}


def mark_png() -> tuple[bytes, float]:
    """The dragon alone, cut from the square logo above its words; PNG bytes and width/height."""
    im = Image.open(LOGOS / "logo-auctioneers-on-dark.png").convert("RGBA")
    alpha = im.split()[3]
    w, h = im.size
    rows = _runs([any(alpha.getpixel((x, y)) > 16 for x in range(w)) for y in range(h)])
    top, bottom = rows[0][0], rows[-3][1]                  # the last two runs are the words
    band = im.crop((0, top, w, bottom))
    band = band.crop(band.getbbox())
    buf = io.BytesIO()
    band.save(buf, "PNG", optimize=True)
    return buf.getvalue(), band.width / band.height


def word_bbox(svg: Path) -> tuple[float, float, float, float]:
    """The word's ink, in the SVG's own viewBox units (rendered at 10x and measured)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "w.png"
        subprocess.run(["rsvg-convert", "-w", "3750", "-h", "3750", str(svg), "-o", str(out)], check=True)
        x0, y0, x1, y1 = Image.open(out).split()[3].getbbox()
    return x0 / 10, y0 / 10, (x1 - x0) / 10, (y1 - y0) / 10


def nested(svg: Path, fill: str, x: float, y: float, width: float, extra_defs: str = "") -> str:
    """The word as a nested <svg>, cropped to its ink and scaled to ``width``."""
    bx, by, bw, bh = word_bbox(svg)
    text = svg.read_text()
    inner = re.sub(r"^.*?<svg[^>]*>", "", text, count=1, flags=re.S)
    inner = re.sub(r"</svg>\s*$", "", inner)
    inner = inner.replace('fill="#000000"', f'fill="{fill}"')
    if extra_defs:
        inner = inner.replace("<defs>", "<defs>" + extra_defs, 1)
    height = width * bh / bw
    return (f'<svg x="{x:.2f}" y="{y:.2f}" width="{width:.2f}" height="{height:.2f}" '
            f'viewBox="{bx:.3f} {by:.3f} {bw:.3f} {bh:.3f}" preserveAspectRatio="none" overflow="visible">'
            f"{inner}</svg>"), height


def build(kind: str) -> str:
    spec = LAYOUT[kind]
    m = measure_official(SRC / SPACING)
    png, aspect = mark_png()
    mark_w = H * aspect
    x0 = mark_w + m["gap"] * H
    words_w = m["width"] * H

    dyn_svg, dyn_h = nested(SRC / "DYNAMIC.svg", "#ffffff", x0, m["dynamic_top"] * H, words_w)
    sec = SRC / spec["word"]
    bx, _, bw, _ = word_bbox(sec)
    stops = "".join(f'<stop offset="{i / (len(GOLD) - 1):.2f}" stop-color="{c}"/>' for i, c in enumerate(GOLD))
    grad = (f'<linearGradient id="gold-{kind}" gradientUnits="userSpaceOnUse" x1="{bx:.3f}" y1="0" '
            f'x2="{bx + bw:.3f}" y2="0">{stops}</linearGradient>')
    sec_svg, sec_h = nested(sec, f"url(#gold-{kind})", x0, m["second_top"] * H, words_w, grad)

    total_w = x0 + words_w
    total_h = max(H, m["second_top"] * H + sec_h)
    mark = base64.b64encode(png).decode()
    return (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'viewBox="0 0 {total_w:.2f} {total_h:.2f}" width="{total_w:.0f}" height="{total_h:.0f}">'
            f"<!-- built by scripts/build_long_logos.py; edit that, not this -->"
            f'<image x="0" y="0" width="{mark_w:.2f}" height="{H}" xlink:href="data:image/png;base64,{mark}"/>'
            f"{dyn_svg}{sec_svg}</svg>\n")


def main() -> None:
    for kind in LAYOUT:
        out = LOGOS / f"long-{kind}-on-dark.svg"
        out.write_text(build(kind))
        print(out.relative_to(LOGOS.parent.parent.parent), measure_official(SRC / SPACING))


if __name__ == "__main__":
    main()
