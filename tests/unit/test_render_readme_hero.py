"""The README hero must show only stored values and stay true to the pipeline."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest
from PIL import Image

from app.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "render_readme_hero", REPO_ROOT / "scripts" / "render_readme_hero.py"
)
assert _spec and _spec.loader
hero = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hero)

STORED = json.loads(hero.SAMPLE.read_text(encoding="utf-8"))
TEMPLATE = (hero.HERO / "slot.html").read_text(encoding="utf-8")


def test_values_come_from_the_sample_and_the_config() -> None:
    values = hero.sample_values()
    assert {name: values[name] for name in hero.FIELDS} == {
        name: STORED["extracted_data"][name] for name in hero.FIELDS
    }
    assert float(values["confidence"]) == STORED["confidence"]
    thresholds = Settings.model_fields["confidence_thresholds"].default
    assert float(values["threshold"]) == thresholds["invoice"]


def test_template_holds_no_copied_values() -> None:
    assert "/*SAMPLE*/null" in TEMPLATE
    for name in hero.FIELDS:
        assert STORED["extracted_data"][name] not in TEMPLATE
    assert not re.search(r"\b0\.(94|80)\b", TEMPLATE)


def test_page_fills_and_escapes_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hero, "sample_values", lambda: {"vendor_name": "</script><b>"})
    html = hero.page_html()
    assert "/*SAMPLE*/null" not in html
    assert "</script><b>" not in html


def test_low_confidence_sample_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sample = tmp_path / "sample.json"
    sample.write_text(json.dumps({**STORED, "confidence": 0.5}), encoding="utf-8")
    monkeypatch.setattr(hero, "SAMPLE", sample)
    with pytest.raises(SystemExit, match="second one"):
        hero.sample_values()


@pytest.mark.parametrize(
    ("name", "size", "animated"),
    [
        ("slot-loop.webp", (1280, 720), True),
        ("slot-still.webp", (1760, 990), False),
        ("slot-narrow.webp", (780, 1120), False),
        ("social.jpg", (1280, 640), False),
    ],
)
def test_committed_image_size_and_motion(name: str, size: tuple[int, int], animated: bool) -> None:
    with Image.open(hero.HERO / name) as image:
        assert image.size == size
        assert getattr(image, "is_animated", False) is animated
