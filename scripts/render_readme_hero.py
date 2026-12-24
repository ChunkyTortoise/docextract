#!/usr/bin/env python3
"""Render the README hero: a sample invoice beside the fields stored for it.

Every value shown is read from ``frontend/demo_data/invoice_sample.json``. The invoice
layout is drawn here; it is not a scan of a real document, and no extraction runs.
Yellow marks the text on the invoice behind each field listed next to it.

Usage:
  python scripts/render_readme_hero.py                        # needs Google Chrome
  python scripts/render_readme_hero.py --chrome /path/to/chrome

Outputs (``docs/assets/hero/``): wide and narrow layouts, each for GitHub's light and
dark themes. Fonts load from Google Fonts, so rendering needs a network connection.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from html import escape
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
SAMPLE = REPO / "frontend" / "demo_data" / "invoice_sample.json"
OUT_DIR = REPO / "docs" / "assets" / "hero"
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# Layout name to (width, height) in CSS pixels. Images are written at twice this size.
SIZES = {"wide": (880, 472), "narrow": (380, 824)}
THEMES = {
    "light": {"desk": "#E6EAED", "ink": "#17203A", "muted": "#535E73", "rule": "#C3CBD3"},
    "dark": {"desk": "#17203A", "ink": "#E6EAED", "muted": "#A9B4C6", "rule": "#3A4663"},
}
# The stored fields listed beside the invoice. Each one is marked on the invoice.
FIELDS = (
    "vendor_name",
    "invoice_number",
    "client_name",
    "invoice_date",
    "due_date",
    "subtotal",
    "tax",
    "total",
)

STYLE = """
* { box-sizing: border-box; margin: 0; }
body { width: %(width)spx; height: %(height)spx; background: %(desk)s; color: %(ink)s;
  font: 400 15px/1.5 Archivo, sans-serif; font-variant-numeric: tabular-nums;
  display: grid; align-content: center; }
body.wide { grid-template-columns: 430px 1fr; gap: 40px; padding: 0 40px; align-items: center; }
body.narrow { gap: 24px; padding: 0 20px; }
.sheet { background: #fff; color: #17203A; padding: 26px 28px;
  box-shadow: 0 1px 1px #17203a1f, 0 14px 30px -14px #17203a59; }
.narrow .sheet { padding: 20px; }
.narrow .vendor { font-size: 19px; }
.vendor { font-size: 21px; font-weight: 650; font-stretch: 108%%; line-height: 1.3; }
.address { color: #535E73; font-size: 14px; margin-bottom: 14px; }
mark { background: #FFE45C; color: #17203A; padding: .06em .14em; border-radius: 2px; }
table { width: 100%%; border-collapse: collapse; margin-top: 14px; }
td { padding: 6px 0; border-top: 1px solid #C3CBD3; vertical-align: top; }
td:last-child { text-align: right; white-space: nowrap; padding-left: 12px; }
.total td { font-weight: 700; }
h2 { font-size: 19px; font-weight: 620; font-stretch: 108%%; letter-spacing: -.012em;
  margin-bottom: 10px; }
dl div { display: flex; justify-content: space-between; gap: 12px; padding: 7px 0;
  border-top: 1px solid %(rule)s; }
dt { font: 400 15px/1.5 'Courier Prime', monospace; color: %(muted)s; }
dd { text-align: right; font-weight: 560; }
"""


def long_date(value: str) -> str:
    """Write a stored ISO date the way the invoice prints it."""
    day = date.fromisoformat(value)
    return f"{day:%B} {day.day}, {day.year}"


def build_html(data: dict[str, Any], layout: str, theme: str) -> str:
    width, height = SIZES[layout]
    style = STYLE % {"width": width, "height": height, **THEMES[theme]}

    def mark(field: str) -> str:
        value = data[field]
        shown = long_date(value) if field.endswith("_date") else value
        return f"<mark>{escape(shown)}</mark>"

    items = ""
    for item in data["line_items"]:
        label = item["description"]
        if item["quantity"] != 1:
            label += f", {item['quantity']} at {item['unit_price']}"
        items += f"<tr><td>{escape(label)}</td><td>{escape(item['total'])}</td></tr>"
    fields = "".join(f"<div><dt>{name}</dt><dd>{escape(data[name])}</dd></div>" for name in FIELDS)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>DocExtract sample</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@75..125,400..700&amp;family=Courier+Prime&amp;display=block">
<style>{style}</style></head>
<body class="{layout}">
<div class="sheet">
<p class="vendor">{mark("vendor_name")}</p>
<p class="address">{escape(data["vendor_address"])}</p>
<p>Invoice {mark("invoice_number")}</p>
<p>Billed to {mark("client_name")}</p>
<p>Date {mark("invoice_date")}</p>
<p>Due {mark("due_date")}</p>
<table><tbody>{items}
<tr><td>Subtotal</td><td>{mark("subtotal")}</td></tr>
<tr><td>Tax</td><td>{mark("tax")}</td></tr>
<tr class="total"><td>Total</td><td>{mark("total")}</td></tr>
</tbody></table>
</div>
<div><h2>Saved fields</h2><dl>{fields}</dl></div>
</body></html>
"""


def render(chrome: str, html: str, size: tuple[int, int], out: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "hero.html"
        page.write_text(html, encoding="utf-8")
        shot = Path(tmp) / "hero.png"
        subprocess.run(
            [
                chrome,
                "--headless=new",
                "--hide-scrollbars",
                "--force-device-scale-factor=2",
                f"--user-data-dir={tmp}/profile",
                f"--window-size={size[0]},{size[1]}",
                "--virtual-time-budget=5000",
                f"--screenshot={shot}",
                page.as_uri(),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        shutil.copyfile(shot, out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the README hero images.")
    parser.add_argument("--chrome", default=shutil.which("google-chrome") or MAC_CHROME)
    args = parser.parse_args(argv)
    if not Path(args.chrome).exists():
        print(f"Chrome not found at {args.chrome}; pass --chrome", file=sys.stderr)
        return 2
    data = json.loads(SAMPLE.read_text(encoding="utf-8"))["extracted_data"]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for layout, size in SIZES.items():
        for theme in THEMES:
            out = OUT_DIR / f"invoice-{layout}-{theme}.png"
            render(args.chrome, build_html(data, layout, theme), size, out)
            print(out.relative_to(REPO))
    return 0


if __name__ == "__main__":
    sys.exit(main())
