"""Generate themed copies of the real preview page for visual comparison.

Run from the repo root:  python theme-preview/build.py
Writes theme-preview/<name>.html next to the base preview built from
qcqa_stress_test.docx. Colours come from the palettes in RUST_PORT.md.
"""
from __future__ import annotations

import os

from qcaa_word_count.count import count_words
from qcaa_word_count.interactive import resolve_all
from qcaa_word_count.output.html import write_html_preview
from qcaa_word_count.pipeline import _prepare

HERE = os.path.dirname(os.path.abspath(__file__))


def mix(a: str, b: str, t: float) -> str:
    """Blend hex colour ``a`` toward ``b`` by fraction ``t``."""
    a, b = a.lstrip("#"), b.lstrip("#")
    out = []
    for i in (0, 2, 4):
        av, bv = int(a[i:i + 2], 16), int(b[i:i + 2], 16)
        out.append(round(av + (bv - av) * t))
    return "#" + "".join(f"{v:02X}" for v in out)


def dark_theme(name: str, ramp: list[str]) -> dict[str, str]:
    c1, c2, c3, c4, c5, c6 = ramp
    # Cards are built from c3, not c2: in the indigo ramp c2 (#0D2C8E) is
    # bright enough that a card blended from it fights the page instead of
    # sitting on it.
    return {
        "--bg": c1,
        "--card": mix(c1, c3, 0.18),
        "--border": mix(c1, c3, 0.40),
        "--text": c6,
        "--grey": mix(c4, c6, 0.50),
        "--grey-bg": mix(c1, c3, 0.14),
        "--cyan": c4,
        "--cyan-bg": mix(c1, c4, 0.16),
        "--green": c5,
        "--green-bg": mix(c1, c5, 0.12),
        "--red": "#FF7A6E",
        "--red-bg": mix(c1, "#7F1D1D", 0.55),
        "--yellow": "#F2C14E",
        "--yellow-bg": mix(c1, "#7C5A10", 0.50),
        "--magenta": mix(c4, c6, 0.55),
        "--magenta-bg": mix(c1, c4, 0.20),
        "--shadow": "0 1px 3px rgba(0,0,0,.45)",
    }


def light_theme(name: str, ramp: list[str]) -> dict[str, str]:
    c1, c2, c3, c4, c5, c6 = ramp
    return {
        "--bg": c6,
        "--card": "#FFFFFF",
        "--border": c5,
        "--text": c1,
        "--grey": mix(c2, c3, 0.35),
        "--grey-bg": mix(c6, c5, 0.35),
        "--cyan": c3,
        "--cyan-bg": mix(c6, c5, 0.30),
        "--green": c3,
        "--green-bg": mix(c6, c5, 0.30),
        "--red": "#B42318",
        "--red-bg": "#FDEEEE",
        "--yellow": "#8A6100",
        "--yellow-bg": "#FFF8E5",
        "--magenta": mix(c3, c1, 0.25),
        "--magenta-bg": mix(c6, c5, 0.30),
        "--shadow": "0 1px 3px rgba(0,0,0,.06)",
    }


PALETTES = {
    "forest": ["#071D16", "#0E3B2E", "#174D38", "#2E7D5B", "#5EBE97", "#D6F7E8"],
    "indigo": ["#091747", "#0D2C8E", "#1746A2", "#3B82F6", "#7DB2FF", "#E6F0FF"],
    "teal": ["#0B2A3D", "#104E6F", "#1E7EA0", "#4DB6D6", "#A9E4F7", "#E6F8FF"],
}

VARIANTS = {
    "forest-dark": ("forest", dark_theme, True),
    "indigo-dark": ("indigo", dark_theme, True),
    "teal-dark": ("teal", dark_theme, True),
    "forest-light": ("forest", light_theme, False),
}


def main() -> None:
    document = _prepare(os.path.join(HERE, "..", "qcqa_stress_test.docx"))
    resolve_all(document, auto_accept=True)
    result = count_words(document)
    base = os.path.join(HERE, "base.html")
    write_html_preview(document, result, output_path=base, open_browser=False)
    html = open(base, encoding="utf-8").read()

    for name, (palette, builder, dark) in VARIANTS.items():
        decl = "\n".join(
            f"  {k}:{v} !important;"
            for k, v in builder(name, PALETTES[palette]).items()
        )
        script = (
            "<script>document.addEventListener('DOMContentLoaded',function(){"
            "document.body.classList.add('dark');});</script>\n"
            if dark else ""
        )
        block = (
            f'<style id="theme-{name}">\n'
            f"body, body.dark, body.light {{\n{decl}\n}}\n"
            # The page transitions background/colour over 0.2s; a headless
            # screenshot taken at first paint catches the blend.
            "*{transition:none !important;animation:none !important}\n"
            "</style>\n" + script
        )
        out = os.path.join(HERE, f"{name}.html")
        open(out, "w", encoding="utf-8").write(html.replace("</body>", block + "</body>"))
        print("wrote", out)


if __name__ == "__main__":
    main()
