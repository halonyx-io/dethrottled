"""Build the README hero, escalation and social-preview images (Halonyx house style).

    python scripts/build_readme_art.py --fonts DIR [--chrome PATH]

DIR holds the Halonyx style kit's static fonts (Inter-Regular.ttf,
Inter-SemiBold.ttf, SpaceGrotesk-SemiBold.ttf, SpaceGrotesk-Bold.ttf); see
https://halonyx.io/style/. GitHub shows SVGs as images, which cannot load web
fonts, so each file embeds a WOFF2 subset of exactly the glyphs it uses.
Needs fontTools and brotli. Palette and type follow the kit's tokens.json.

social-preview.svg is the repository's GitHub social preview (1280x640, set
under Settings > General > Social preview, which takes a PNG). The PNG beside
it, docs/assets/social-preview.png, is that SVG rendered by Chromium at 1280x640:
pass --chrome with a Chrome or Chromium binary to render it. social-preview.sha256
records the pair, so tests fail when one changes without the other, and
`release_audit.py --published` fails until GitHub shows this PNG.
"""

from __future__ import annotations

import argparse
import base64
import io
import re
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/assets"
# The package version, shown on the hero and the link card. Read from the source,
# never typed here: tests/test_readme_art.py fails when the built art disagrees.
VERSION = re.search(r'__version__ = "([^"]+)"',
                    (ROOT / "src/dethrottled/__init__.py").read_text())[1]
EYEBROW = f"THE WEB, SELF-HOSTED, FOR AI AGENTS · VERSION {VERSION}"

INK, CARD, SURFACE = "#0F1720", "#16212C", "#1D2B38"
OFFWHITE, MUTED, CYAN, RULE = "#F8FAFC", "#93A3B2", "#22D3EE", "#2A3A48"
FONTS = {  # family name in the SVG -> kit file
    "hx-inter": "Inter-Regular.ttf",
    "hx-inter-semibold": "Inter-SemiBold.ttf",
    "hx-grotesk": "SpaceGrotesk-SemiBold.ttf",
    "hx-grotesk-bold": "SpaceGrotesk-Bold.ttf",
}


class Canvas:
    def __init__(self, width, height, title):
        self.width, self.height, self.title = width, height, title
        self.parts, self.used = [], {name: set() for name in FONTS}

    def text(self, x, y, value, *, size=16, family="hx-inter", fill=OFFWHITE,
             spacing=0.0, anchor="start"):
        self.used[family].update(value)
        extra = f' letter-spacing="{spacing:.2f}"' if spacing else ""
        self.parts.append(
            f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" '
            f'fill="{fill}" text-anchor="{anchor}"{extra}>{escape(value)}</text>')

    def spans(self, x, y, pieces, *, size=16, family="hx-inter"):
        """One line of differently coloured runs: [(text, colour), ...]."""
        runs = ""
        for value, colour in pieces:
            self.used[family].update(value)
            runs += f'<tspan fill="{colour}">{escape(value)}</tspan>'
        self.parts.append(f'<text x="{x}" y="{y}" font-family="{family}" '
                          f'font-size="{size}" xml:space="preserve">{runs}</text>')

    def raw(self, svg):
        self.parts.append(svg)

    def card(self, x, y, w, h, *, fill=CARD, rule=True, radius=12):
        self.raw(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" '
                 f'fill="{fill}" stroke="{RULE}"/>')
        if rule:  # house style: 2px cyan top rule on cards
            self.raw(f'<path d="M{x + radius} {y + 1}H{x + w - radius}" stroke="{CYAN}" '
                     f'stroke-width="2" stroke-linecap="round"/>')

    def chip(self, x, y, label):
        width = round(len(label) * 8.9 + 40)
        self.raw(f'<rect x="{x}" y="{y}" width="{width}" height="34" rx="17" '
                 f'fill="{CARD}" stroke="{RULE}"/>')
        self.raw(f'<circle cx="{x + 16}" cy="{y + 17}" r="3.5" fill="{CYAN}"/>')
        self.text(x + 27, y + 22, label, size=14, family="hx-inter-semibold")
        return x + width + 10

    def save(self, name, fonts_dir):
        faces = "".join(_face(family, fonts_dir / file, self.used[family])
                        for family, file in FONTS.items() if self.used[family])
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" '
               f'height="{self.height}" viewBox="0 0 {self.width} {self.height}" '
               f'role="img" aria-labelledby="t"><title id="t">{escape(self.title)}</title>'
               f'<defs><style>{faces}</style>'
               f'<pattern id="grid" width="32" height="32" patternUnits="userSpaceOnUse">'
               f'<path d="M32 0H0V32" fill="none" stroke="{SURFACE}" stroke-width="1"/>'
               f'</pattern>'
               f'<marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" '
               f'markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" '
               f'fill="{CYAN}"/></marker></defs>'
               f'<rect width="{self.width}" height="{self.height}" rx="16" fill="{INK}"/>'
               f'<rect width="{self.width}" height="{self.height}" rx="16" fill="url(#grid)" '
               f'opacity=".55"/>' + "".join(self.parts) + "</svg>\n")
        (OUT / name).write_text(svg)
        return len(svg)


def _face(family, path, chars):
    from fontTools import subset
    from fontTools.ttLib import TTFont
    font = TTFont(path)
    options = subset.Options()
    options.flavor, options.layout_features, options.name_IDs = "woff2", ["kern"], []
    subsetter = subset.Subsetter(options)
    subsetter.populate(text="".join(sorted(chars | {" "})))
    subsetter.subset(font)
    buffer = io.BytesIO()
    font.flavor = "woff2"
    font.save(buffer)
    data = base64.b64encode(buffer.getvalue()).decode()
    return (f'@font-face{{font-family:"{family}";'
            f'src:url(data:font/woff2;base64,{data}) format("woff2")}}')


def hero(fonts):
    c = Canvas(1280, 440, "dethrottled: the web, self-hosted, for AI agents. "
               "Search it. Read it. Drive it. Keep it. No API keys.")
    c.text(64, 92, EYEBROW, size=14,
           family="hx-inter-semibold", fill=CYAN, spacing=1.2)
    c.text(60, 178, "dethrottled", size=84, family="hx-grotesk-bold")
    c.text(64, 232, "Search it. Read it. Drive it. Keep it.", size=28, family="hx-grotesk")
    c.text(64, 274, "On your own hardware, with evidence of what loaded", size=18, fill=MUTED)
    c.text(64, 300, "and what stopped the browser.", size=18, fill=MUTED)
    x = 64
    for label in ("No API keys", "AMD64 + ARM64", "MCP + REST", "MIT licensed"):
        x = c.chip(x, 340, label)

    # A real /fetch response, trimmed (README "What a result looks like").
    left, top, width, height = 724, 56, 492, 336
    c.card(left, top, width, height)
    c.text(left + 28, top + 40, "POST /fetch", size=13, family="hx-inter-semibold",
           fill=CYAN, spacing=0.9)
    c.text(left + 132, top + 40, "sqlite.org/wal.html", size=14, fill=MUTED)
    c.raw(f'<path d="M{left + 28} {top + 58}H{left + width - 28}" stroke="{RULE}"/>')
    rows = HERO_ROWS
    y = top + 92
    c.spans(left + 28, y, [("{", OFFWHITE)], size=17)
    for index, (key, value) in enumerate(rows):
        y += 28
        tail = "," if index < len(rows) - 1 else ""
        shown = [("[]", OFFWHITE)] if value is None else [(f'"{value}"', CYAN)]
        c.spans(left + 48, y, [(f'"{key}"', MUTED), (": ", OFFWHITE), *shown,
                                (tail, OFFWHITE)], size=17)
    c.spans(left + 28, y + 28, [("}", OFFWHITE)], size=17)
    return c.save("hero.svg", fonts)


# Real /fetch fields for sqlite.org/wal.html from the live service, trimmed. Every key must
# exist in a recorded fetch response (tests/test_readme_art.py).
HERO_ROWS = [("quality", "ok"), ("content_status", "complete"), ("tier", "direct/trafilatura"),
             ("published", "2026-08-25"), ("date_basis", "inferred"),
             ("document_id", "doc_eaa97f2d…"), ("warnings", None)]
SOCIAL_ROWS = [("quality", "ok"), ("content_status", "complete"), ("published", "2026-08-25"),
               ("date_basis", "inferred"), ("warnings", None)]


def social(fonts):
    """GitHub's link card: 1280x640, everything inside a 40 px safe margin."""
    c = Canvas(1280, 640, "dethrottled: the web, self-hosted, for AI agents. "
               "Search it. Read it. Drive it. Keep it. No API keys.")
    c.text(88, 132, EYEBROW, size=18,
           family="hx-inter-semibold", fill=CYAN, spacing=1.5)
    c.text(82, 250, "dethrottled", size=118, family="hx-grotesk-bold")
    c.text(88, 320, "Search it. Read it. Drive it. Keep it.", size=38, family="hx-grotesk")
    c.text(88, 378, "See what loaded and what stopped", size=24, fill=MUTED)
    c.text(88, 412, "the browser, with screenshots on failure.", size=24, fill=MUTED)
    x = 88
    for label in ("No API keys", "MCP + REST", "AMD64 + ARM64", "MIT licensed"):
        x = c.chip(x, 470, label)
    left, top, width = 88, 540, 480
    c.raw(f'<rect x="{left}" y="{top}" width="{width}" height="48" rx="10" '
          f'fill="{CARD}" stroke="{RULE}"/>')
    c.spans(left + 22, top + 31, [("$ ", MUTED), ("uvx dethrottled mcp", OFFWHITE)], size=20)

    left, top, width, height = 812, 132, 380, 336
    c.card(left, top, width, height)
    c.text(left + 28, top + 44, "POST /fetch", size=15, family="hx-inter-semibold",
           fill=CYAN, spacing=0.9)
    c.raw(f'<path d="M{left + 28} {top + 64}H{left + width - 28}" stroke="{RULE}"/>')
    rows = SOCIAL_ROWS
    y = top + 102
    c.spans(left + 28, y, [("{", OFFWHITE)], size=19)
    for index, (key, value) in enumerate(rows):
        y += 34
        tail = "," if index < len(rows) - 1 else ""
        shown = [("[]", OFFWHITE)] if value is None else [(f'"{value}"', CYAN)]
        c.spans(left + 46, y, [(f'"{key}"', MUTED), (": ", OFFWHITE), *shown,
                                (tail, OFFWHITE)], size=19)
    c.spans(left + 28, y + 34, [("}", OFFWHITE)], size=19)
    return c.save("social-preview.svg", fonts)


def escalation(fonts):
    c = Canvas(1280, 760, "How a read escalates: plain HTTP, a browser-compatible client, a "
               "JavaScript renderer, then a real browser. The result is assessed after "
               "every step and the read stops at the first step that yields the page.")
    c.text(56, 76, "HOW A READ ESCALATES", size=14, family="hx-inter-semibold",
           fill=CYAN, spacing=1.2)
    c.text(56, 118, "Each read climbs only as far as the page needs", size=34,
           family="hx-grotesk")
    c.text(56, 154, "It stops at the first step that yields the page. Steps that cannot "
           "help are skipped, and every step has a deadline.", size=17, fill=MUTED)

    steps = [
        ("01", "Plain HTTP", ["Static pages, PDFs and", "files usually stop here."]),
        ("02", "Browser-compatible", ["The same HTTPS handshake", "a browser makes, for sites",
                                      "built for browsers."]),
        ("03", "JavaScript render", ["A browser renders the page,", "waits for text to settle",
                                     "and scrolls endless feeds."]),
        ("04", "Real browser", ["A full browser loads it", "as a visitor would, opens",
                                "sections, waits out loaders."]),
    ]
    width, gap, base = 262, 40, 352
    for index, (number, title, lines) in enumerate(steps):
        x, y = 56 + index * (width + gap), base - index * 54
        height = 150
        c.card(x, y, width, height)
        c.text(x + 24, y + 42, number, size=15, family="hx-grotesk", fill=CYAN)
        c.text(x + 60, y + 42, title, size=20, family="hx-grotesk")
        for row, line in enumerate(lines):
            c.text(x + 24, y + 76 + row * 23, line, size=15, fill=MUTED)
        if index < len(steps) - 1:
            sx, sy = x + width + 4, y + 30
            c.raw(f'<path d="M{sx} {sy}C{sx + 18} {sy} {sx + 18} {sy - 54} {sx + 32} '
                  f'{sy - 54}" fill="none" stroke="{CYAN}" stroke-width="2" '
                  f'marker-end="url(#arrow)"/>')

    # Outcome: what comes back, whichever step read the page.
    ox, oy, ow, oh = 56, 538, 1168, 132
    c.card(ox, oy, ow, oh, fill=SURFACE)
    c.text(ox + 28, oy + 40, "WHICHEVER STEP READS THE PAGE, THE RESULT CARRIES",
           size=13, family="hx-inter-semibold", fill=CYAN, spacing=0.9)
    for index, (label, detail) in enumerate([
            ("quality, warnings", "ok, thin, partial or failed, and why"),
            ("provenance", "every attempt, tier, timing and hash"),
            ("document_id", "read further without fetching again"),
            ("next_actions", "the exact next call when something is missing")]):
        x, y = ox + 28 + (index % 2) * 572, oy + 78 + (index // 2) * 30
        c.raw(f'<circle cx="{x + 4}" cy="{y - 5}" r="3.5" fill="{CYAN}"/>')
        c.text(x + 18, y, label, size=16, family="hx-inter-semibold")
        c.text(x + 178, y, detail, size=15, fill=MUTED)

    c.text(56, 720, "Assessed after every attempt:", size=15, family="hx-inter-semibold")
    x = 292
    for label in ("readable text?", "app shell?", "verification page?", "error banner?",
                  "only a teaser?"):
        x = c.chip(x, 698, label)
    return c.save("escalation.svg", fonts)




def card_pair() -> str:
    """social-preview.sha256: the SVG and the PNG rendered from it."""
    import hashlib
    return "".join(f"{hashlib.sha256((OUT / name).read_bytes()).hexdigest()}  {name}\n"
                   for name in ("social-preview.svg", "social-preview.png"))


def render_card(chrome: str) -> None:
    import shutil
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(OUT / "social-preview.svg", tmp)
        page = Path(tmp) / "card.html"
        page.write_text("<html><body style='margin:0'><img src='social-preview.svg' "
                        "width='1280' height='640'></body></html>")
        subprocess.run([chrome, "--headless=new", "--no-sandbox", "--disable-gpu",
                        "--hide-scrollbars", "--window-size=1280,640",
                        f"--screenshot={OUT / 'social-preview.png'}", page.as_uri()],
                       check=True, capture_output=True)
    (OUT / "social-preview.sha256").write_text(card_pair())


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fonts", type=Path, required=True)
    parser.add_argument("--chrome", help="render social-preview.png with this browser")
    args = parser.parse_args()
    for build in (hero, escalation, social):
        print(build.__name__, build(args.fonts), "bytes")
    if args.chrome:
        render_card(args.chrome)
        print("social-preview.png rendered; upload it under Settings > Social preview")


if __name__ == "__main__":
    main()
