"""A job that ends in needs_review is over: the pages must not treat it as running."""

from __future__ import annotations

import pytest
from streamlit.testing.v1 import AppTest

from app.schemas.events import JobStatus

JOB = {"job_id": "j1", "status": "needs_review"}


def _page(view: str, session: dict) -> AppTest:
    def script(view_name: str) -> None:
        import importlib

        importlib.import_module(f"frontend.views.{view_name}").render()

    app = AppTest.from_function(script, args=(view,), default_timeout=30)
    for name, value in session.items():
        app.session_state[name] = value
    return app


def test_progress_page_shows_needs_review_and_no_cancel(fresh_api_client, monkeypatch):
    monkeypatch.setattr(fresh_api_client, "get_job", lambda job_id: JOB)

    app = _page("progress", {"current_job_id": "j1"}).run()

    assert not app.exception and not app.error
    assert "Cancel Job" not in [b.label for b in app.button]
    assert any("needs review" in w.value.lower() for w in app.warning)
    assert "View Results" in [b.label for b in app.button]
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Status"] == "Needs Review" and metrics["Progress"] == "100%"
    assert app.get("progress")[0].proto.text == "Processing complete, needs review"


def test_batch_page_counts_needs_review_as_finished(fresh_api_client, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.setattr(fresh_api_client, "get_job", lambda job_id: JOB)

    app = _page("batch_upload", {"batch_job_ids": ["j1"]}).run()

    assert not app.exception
    assert {m.label: m.value for m in app.metric}["Processing"] == "0"
    assert "Cancel" not in [b.label for b in app.button]
    assert [e.label for e in app.expander] == ["j1 - Needs Review"]
    assert any("need review" in w.value.lower() for w in app.warning)


@pytest.mark.parametrize("status", list(JobStatus))
def test_frontend_agrees_with_the_api_on_which_states_are_final(status):
    """The frontend image holds only frontend/, so it keeps its own copy of the set."""
    from app.schemas.events import TERMINAL_STATUSES
    from frontend.job_status import TERMINAL_STATUSES as SHOWN

    assert (status in SHOWN) == (status in TERMINAL_STATUSES)


def test_the_api_and_the_event_stream_use_one_definition():
    from app.api import jobs
    from app.schemas import events
    from worker import events as stream

    assert jobs.TERMINAL_STATUSES is events.TERMINAL_STATUSES
    assert stream.TERMINAL_STATUSES is events.TERMINAL_STATUSES
