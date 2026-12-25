"""Review page, run with Streamlit's AppTest against the real API app."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import streamlit
from streamlit.testing.v1 import AppTest

from app.models.record import ExtractedRecord


def _page() -> None:
    from frontend.views import review

    review.render()


def _button(app: AppTest, label: str):
    [button] = [button for button in app.button if button.label == label]
    return button


@pytest.fixture
def first_row_selected(monkeypatch):
    """AppTest cannot click a dataframe row, so report the first row as selected."""
    selected = SimpleNamespace(selection=SimpleNamespace(rows=[0]))
    monkeypatch.setattr(streamlit, "dataframe", lambda *args, **kwargs: selected)


async def test_queue_metrics_and_items_are_shown(
    frontend_api, seed_stale_review_items, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "")
    [claimed_id, *_] = await seed_stale_review_items(n_stale=1, n_fresh=3)
    await asyncio.to_thread(frontend_api.claim_review_item, claimed_id)

    app = await asyncio.to_thread(AppTest.from_function(_page).run, timeout=20)

    assert not app.exception and not app.error and not app.warning
    assert {m.label: m.value for m in app.metric} == {
        "Pending": "3",
        "Claimed": "1",
        "Total Open": "4",
        "SLA Breach Rate": "25.0%",
    }
    assert sorted(app.dataframe[0].value["status"]) == ["claimed"] + ["pending_review"] * 3


async def test_api_accepts_every_status_filter(frontend_api, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "")
    app = await asyncio.to_thread(AppTest.from_function(_page).run, timeout=20)
    options = app.selectbox(key="q_status").options
    assert len(options) > 1

    for option in options:
        app.selectbox(key="q_status").set_value(option)
        await asyncio.to_thread(app.run, timeout=20)
        assert not app.error, f"{option}: {app.error[0].value}"


async def test_item_can_be_claimed_and_corrected(
    frontend_api, db_session, seed_stale_review_items, first_row_selected, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "")
    [record_id] = await seed_stale_review_items(n_stale=0, n_fresh=1)
    app = await asyncio.to_thread(AppTest.from_function(_page).run, timeout=20)

    await asyncio.to_thread(_button(app, "Claim").click().run, timeout=20)
    await asyncio.to_thread(_button(app, "Correct & Submit").click().run, timeout=20)
    app.text_input(key=f"qfield_{record_id}_amount").set_value("120.00")
    await asyncio.to_thread(_button(app, "Submit Corrections").click().run, timeout=20)

    assert not app.exception and not app.error
    record = await db_session.get(ExtractedRecord, record_id, populate_existing=True)
    assert record.validation_status == "corrected"
    assert record.corrected_data == {"amount": "120.00"}


async def test_claimed_item_can_be_approved(
    frontend_api, db_session, seed_stale_review_items, first_row_selected, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "")
    [record_id] = await seed_stale_review_items(n_stale=0, n_fresh=1)
    await asyncio.to_thread(frontend_api.claim_review_item, record_id)
    app = await asyncio.to_thread(AppTest.from_function(_page).run, timeout=20)

    await asyncio.to_thread(_button(app, "Approve").click().run, timeout=20)

    assert not app.exception and not app.error
    record = await db_session.get(ExtractedRecord, record_id, populate_existing=True)
    assert record.validation_status == "approved"


async def test_demo_mode_disables_action_buttons(
    frontend_api, seed_stale_review_items, first_row_selected, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "true")
    await seed_stale_review_items(n_stale=0, n_fresh=1)

    app = await asyncio.to_thread(AppTest.from_function(_page).run, timeout=20)

    assert "Queue actions are disabled in demo mode." in [info.value for info in app.info]
    assert not app.button


async def test_direct_review_shows_the_stored_status(
    frontend_api, seed_stale_review_items, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "")
    [record_id] = await seed_stale_review_items(n_stale=0, n_fresh=1)
    await asyncio.to_thread(frontend_api.approve_review_item, record_id)
    app = AppTest.from_function(_page)
    app.session_state["current_record_id"] = record_id

    await asyncio.to_thread(app.run, timeout=20)

    assert not app.exception and not app.error
    assert {m.label: m.value for m in app.metric}["Status"] == "Approved"
