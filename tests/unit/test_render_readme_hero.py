"""The README hero must show only values stored in the sample file."""

from __future__ import annotations

import importlib.util
import json
import re
import struct
from html import unescape
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "render_readme_hero", REPO_ROOT / "scripts" / "render_readme_hero.py"
)
assert _spec and _spec.loader
hero = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hero)

DATA = json.loads(hero.SAMPLE.read_text(encoding="utf-8"))["extracted_data"]


@pytest.mark.parametrize("layout", hero.SIZES)
@pytest.mark.parametrize("theme", hero.THEMES)
def test_every_listed_field_is_stored_and_marked(layout: str, theme: str) -> None:
    html = hero.build_html(DATA, layout, theme)
    listed = re.findall(r"<dt>(.*?)</dt><dd>(.*?)</dd>", html)
    assert [(name, unescape(value)) for name, value in listed] == [
        (name, DATA[name]) for name in hero.FIELDS
    ]
    expected = [
        hero.long_date(DATA[name]) if name.endswith("_date") else DATA[name]
        for name in hero.FIELDS
    ]
    marked = [unescape(value) for value in re.findall(r"<mark>(.*?)</mark>", html)]
    assert sorted(marked) == sorted(expected)


def test_values_are_escaped() -> None:
    html = hero.build_html({**DATA, "vendor_name": "A & B <Ltd>"}, "wide", "light")
    assert "A &amp; B &lt;Ltd&gt;" in html
    assert "<Ltd>" not in html


@pytest.mark.parametrize("layout", hero.SIZES)
@pytest.mark.parametrize("theme", hero.THEMES)
def test_committed_image_has_the_declared_size(layout: str, theme: str) -> None:
    raw = (hero.OUT_DIR / f"invoice-{layout}-{theme}.png").read_bytes()
    width, height = hero.SIZES[layout]
    assert struct.unpack(">II", raw[16:24]) == (width * 2, height * 2)
