"""Sidebar navigation: every page resolves, and demo mode hides seeded dashboards."""

from importlib import import_module, reload
from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[2] / "frontend" / "app.py"


def _pages(monkeypatch, demo: str) -> dict[str, SimpleNamespace]:
    monkeypatch.setenv("DEMO_MODE", demo)
    app = reload(import_module("frontend.app"))
    # st.Page only exposes its title inside a running script.
    monkeypatch.setattr(app.st, "Page", lambda run, **kw: SimpleNamespace(run=run, **kw))
    return {page.title: page for group in app.build_pages().values() for page in group}


def test_demo_mode_hides_synthetic_dashboards(monkeypatch):
    titles = set(_pages(monkeypatch, "true"))
    assert {"Demo", "Architecture", "Agent Trace", "Records", "Results", "Review"} <= titles
    assert not titles & {"Evaluation", "Cost Dashboard", "Quality Monitor", "Dashboard", "ROI"}


def test_full_app_lists_every_page_module(monkeypatch):
    pages = _pages(monkeypatch, "")
    modules = {p.stem for p in (APP.parent / "views").glob("*.py")} - {"__init__", "demo_sandbox"}
    assert {page.url_path for page in pages.values()} == modules | {"demo"}


@pytest.mark.parametrize("demo,title", [("true", "Document to data"), ("", "Upload Document")])
def test_default_page_renders(monkeypatch, demo, title):
    monkeypatch.setenv("DEMO_MODE", demo)
    app = AppTest.from_file(str(APP))
    app.session_state["authenticated"] = True
    app.run(timeout=20)
    assert not app.exception
    assert app.title[0].value == title


def test_nav_target_opens_the_requested_page(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    app = AppTest.from_file(str(APP))
    app.session_state["nav_target"] = "Results"
    app.run(timeout=20)
    assert not app.exception
    assert app.title[0].value == "Extraction Results"


def test_sidebar_links_are_drawn(monkeypatch):
    # The config hides built-in navigation, so the app must draw its own links.
    monkeypatch.setenv("DEMO_MODE", "true")
    app = AppTest.from_file(str(APP)).run(timeout=20)
    labels = {link.proto.label for link in app.sidebar.get("page_link")}
    assert {"Demo", "Records", "Architecture"} <= labels


def test_streamlit_cannot_auto_run_page_files():
    # Streamlit runs files in a "pages" folder beside the entry point directly,
    # skipping login, until st.navigation is first called. Deep links go blank.
    assert not (APP.parent / "pages").exists()
