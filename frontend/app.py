"""DocExtract AI -- Streamlit frontend entry point."""

import hmac
import os
from importlib import import_module
from typing import Any

import streamlit as st

from frontend.theme import apply_theme

# Page config must be first
st.set_page_config(
    page_title="DocExtract AI",
    page_icon="📄",
    layout="wide",
    initial_sidebar_state="expanded",
)
apply_theme()

# Pages whose module name differs from their title.
_MODULES = {"Demo": "demo_sandbox"}

DEMO_MODE = os.getenv("DEMO_MODE", "").lower() in ("true", "1", "yes")


def _secret_login() -> str:
    """Login value from .streamlit/secrets.toml; empty when there is no secrets file."""
    try:
        return str(st.secrets.get("password", ""))
    except Exception:  # no secrets.toml: Streamlit raises instead of returning the default
        return ""


def authenticate() -> bool:
    """Simple password gate. Bypassed in demo mode."""
    if st.session_state.get("authenticated"):
        return True

    # Demo mode: skip login, auto-populate demo API key
    if DEMO_MODE:
        st.session_state["authenticated"] = True
        st.session_state["api_key"] = os.getenv("DEMO_API_KEY", "demo-key-docextract-2026")
        return True

    st.title("DocExtract AI")
    st.subheader("Login")

    password = st.text_input("Password", type="password")
    if st.button("Login"):
        expected = os.getenv("FRONTEND_LOGIN") or _secret_login()
        if expected and hmac.compare_digest(password.encode(), expected.encode()):
            st.session_state["authenticated"] = True
            st.rerun()
        else:
            st.error("Invalid password")
    return False


def init_session_state() -> None:
    """Initialize session state defaults."""
    defaults = {
        "authenticated": False,
        "current_job_id": None,
        "current_doc_id": None,
        "current_record_id": None,
        "filters": {},
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _page(title: str, icon: str, function: str = "render", **options: Any) -> Any:
    """Build a page that imports its module only when it is opened."""
    slug = title.lower().replace(" ", "_")
    module = _MODULES.get(title, slug)

    def run() -> None:
        getattr(import_module(f"frontend.views.{module}"), function)()

    return st.Page(run, title=title, icon=f":material/{icon}:", url_path=slug, **options)


def build_pages() -> dict[str, list[Any]]:
    """Return sidebar sections. Demo mode omits pages that would show seed data."""
    documents = [
        _page("Upload", "upload_file", default=not DEMO_MODE),
        _page("Progress", "hourglass_top"),
        _page("Results", "fact_check"),
        _page("Records", "folder_open"),
        _page("Review", "rate_review"),
    ]
    explore = [
        _page("Demo", "ink_highlighter", "show", default=DEMO_MODE),
        _page("Agent Trace", "account_tree"),
        _page("Architecture", "schema", "show"),
    ]
    # Hiring-path DEMO_MODE: hide synthetic-seed dashboards so reviewers
    # never bounce on mock Evaluation/Cost/Quality without live API data.
    if DEMO_MODE:
        return {"Explore": explore, "Documents": documents}

    documents.insert(1, _page("Batch Upload", "drive_folder_upload"))
    return {
        "Documents": documents,
        "Operations": [
            _page("Dashboard", "bar_chart"),
            _page("Cost Dashboard", "payments"),
            _page("ROI", "trending_up"),
        ],
        "Quality": [
            _page("Evaluation", "grading"),
            _page("Quality Monitor", "monitoring"),
            _page("Prompt Lab", "experiment"),
        ],
        "Explore": explore,
    }


def main() -> None:
    init_session_state()

    if not authenticate():
        return

    pages = build_pages()
    # Hidden because the sidebar links are drawn below. Page modules live in views/,
    # not pages/: Streamlit runs files in pages/ directly, before login.
    current = st.navigation(pages, position="hidden")

    # Pages request a move by setting nav_target to a page title and rerunning.
    target = st.session_state.pop("nav_target", None)
    if target and target != current.title:
        for page in (page for group in pages.values() for page in group):
            if page.title == target:
                st.switch_page(page)

    with st.sidebar:
        for section, group in pages.items():
            st.markdown(f"**{section}**")
            for page in group:
                st.page_link(page)
        if DEMO_MODE:
            st.caption("Demo mode: read-only access")

    current.run()


if __name__ == "__main__":
    main()
