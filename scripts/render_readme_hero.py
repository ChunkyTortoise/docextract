#!/usr/bin/env python3
"""Render the README hero and the link preview card from ``docs/assets/hero/slot.html``.

The invoice values come from ``frontend/demo_data/invoice_sample.json`` and the confidence
threshold from ``app/config.py``. The scanner is an illustration: no extraction runs.

Usage (needs Google Chrome):
  uv run --no-project --with playwright --with pillow python scripts/render_readme_hero.py

Outputs in ``docs/assets/hero/``: ``slot-loop.webp`` (animated), ``slot-still.webp`` (for
reduced motion), ``slot-narrow.webp`` (phones) and ``social.jpg`` (1280x640).
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SAMPLE = REPO / "frontend" / "demo_data" / "invoice_sample.json"
CONFIG = REPO / "app" / "config.py"
HERO = REPO / "docs" / "assets" / "hero"
FPS = 15
FIELDS = ("vendor_name", "invoice_number", "invoice_date", "total")


def sample_values() -> dict[str, str]:
    """Return the values drawn in the art, read from the sample and the app config."""
    stored = json.loads(SAMPLE.read_text(encoding="utf-8"))
    match = re.search(r'"invoice":\s*([0-9.]+)', CONFIG.read_text(encoding="utf-8"))
    if match is None:
        raise SystemExit("No invoice confidence threshold found in app/config.py")
    threshold = float(match.group(1))
    if stored["confidence"] < threshold:
        raise SystemExit("The art shows a single pass, but this sample would get a second one")
    values = {name: stored["extracted_data"][name] for name in FIELDS}
    return values | {"confidence": f"{stored['confidence']:.2f}", "threshold": f"{threshold:.2f}"}


def page_html() -> str:
    """Return the art page with the sample values filled in."""
    template = (HERO / "slot.html").read_text(encoding="utf-8")
    payload = json.dumps(sample_values()).replace("<", "\\u003c")
    return template.replace("/*SAMPLE*/null", payload)


def main() -> None:
    from PIL import Image
    from playwright.sync_api import sync_playwright

    html = page_html()

    def open_page(browser, scale: int):
        page = browser.new_page(viewport={"width": 1400, "height": 900}, device_scale_factor=scale)
        page.route("**/*", lambda route: route.fulfill(body=html, content_type="text/html"))
        page.goto("http://hero.localhost/?still")
        return page

    def shot(page, selector: str) -> Image.Image:
        return Image.open(io.BytesIO(page.locator(selector).screenshot())).convert("RGB")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        sharp = open_page(browser, 2)
        still = shot(sharp, "#hero-wide").resize((1760, 990), Image.Resampling.LANCZOS)
        still.save(HERO / "slot-still.webp", quality=88)
        shot(sharp, "#hero-narrow").save(HERO / "slot-narrow.webp", quality=88)
        card = shot(sharp, "#social").resize((1280, 640), Image.Resampling.LANCZOS)
        card.save(HERO / "social.jpg", quality=90)
        page = open_page(browser, 1)
        frames = []
        for index in range(int(page.evaluate("window.LOOP_SECONDS") * FPS)):
            page.evaluate("t => window.seek(t)", index / FPS)
            frames.append(shot(page, "#hero-wide"))
        browser.close()
    frames[0].save(
        HERO / "slot-loop.webp",
        save_all=True,
        append_images=frames[1:],
        duration=round(1000 / FPS),
        loop=0,
        quality=78,
        method=4,
    )


if __name__ == "__main__":
    main()
