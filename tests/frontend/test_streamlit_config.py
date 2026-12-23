"""Checks for the committed Streamlit config used by the demo UI."""
from __future__ import annotations

import tomllib
from pathlib import Path

from frontend.theme import ACTION, INK, RULE

CONFIG_PATH = Path(__file__).resolve().parents[2] / ".streamlit" / "config.toml"


def _load() -> dict:
    with CONFIG_PATH.open("rb") as fh:
        return tomllib.load(fh)


def test_auto_page_nav_is_hidden() -> None:
    # frontend/app.py declares navigation with st.navigation and draws its
    # own links, so Streamlit's built-in menu would duplicate them.
    assert _load()["client"]["showSidebarNavigation"] is False


def test_theme_matches_the_stylesheet() -> None:
    theme = _load()["theme"]
    assert theme == {
        "base": "light",
        "primaryColor": ACTION,
        "backgroundColor": "#E6EAED",
        "secondaryBackgroundColor": "#F6F8F9",
        "textColor": INK,
        "borderColor": RULE,
        "font": "Archivo, sans-serif",
        "headingFont": "Archivo, sans-serif",
        "baseRadius": "4px",
        "codeTextColor": INK,
        "codeBackgroundColor": "#F6F8F9",
    }
