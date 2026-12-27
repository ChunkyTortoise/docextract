"""Client functions for reviews, ROI and reports, sent through the real API app."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.models.record import ExtractedRecord


async def test_review_claim_then_approve(frontend_api, db_session, seed_stale_review_items):
    [record_id] = await seed_stale_review_items(n_stale=1, n_fresh=0)

    pending = await asyncio.to_thread(
        frontend_api.get_review_items, status="pending_review", doc_type="invoice"
    )
    assert [item["id"] for item in pending["items"]] == [record_id]

    claim = await asyncio.to_thread(frontend_api.claim_review_item, record_id)
    assert claim["status"] == "claimed"
    mine = await asyncio.to_thread(frontend_api.get_review_items, assignee=claim["assignee"])
    assert [item["status"] for item in mine["items"]] == ["claimed"]

    approval = await asyncio.to_thread(frontend_api.approve_review_item, record_id)
    assert approval["status"] == "approved"
    record = await db_session.get(ExtractedRecord, record_id, populate_existing=True)
    assert record.validation_status == "approved"


async def test_review_items_are_paged(frontend_api, seed_stale_review_items):
    record_ids = await seed_stale_review_items(n_stale=1, n_fresh=1)

    second = await asyncio.to_thread(frontend_api.get_review_items, page=2, page_size=1)

    assert [item["id"] for item in second["items"]] == record_ids[1:]
    assert second["total"] == 2


async def test_review_corrections_are_stored(frontend_api, db_session, seed_stale_review_items):
    [record_id] = await seed_stale_review_items(n_stale=1, n_fresh=0)

    await asyncio.to_thread(
        frontend_api.correct_review_item, record_id, {"amount": "120.00"}, reviewer_notes="typo"
    )

    record = await db_session.get(ExtractedRecord, record_id, populate_existing=True)
    assert record.validation_status == "corrected"
    assert record.corrected_data == {"amount": "120.00"}
    assert record.reviewer_notes == "typo"


async def test_review_metrics_use_the_stale_window(frontend_api, seed_stale_review_items):
    await seed_stale_review_items(n_stale=1, n_fresh=1)

    day = await asyncio.to_thread(frontend_api.get_review_metrics, stale_after_hours=24)
    two_days = await asyncio.to_thread(frontend_api.get_review_metrics, stale_after_hours=48)

    assert (day["queue"]["stale"], two_days["queue"]["stale"]) == (1, 0)


async def test_api_errors_are_raised(frontend_api):
    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await asyncio.to_thread(frontend_api.approve_review_item, "no-such-item")
    assert exc_info.value.response.json()["detail"] == "Review item not found"


async def test_roi_summary_and_trends_cover_the_requested_range(frontend_api):
    dates = {"date_from": "2026-01-01", "date_to": "2026-03-02"}

    summary = await asyncio.to_thread(frontend_api.get_roi_summary, **dates)
    trends = await asyncio.to_thread(frontend_api.get_roi_trends, interval="month", **dates)

    assert (summary["from"][:10], summary["to"][:10]) == tuple(dates.values())
    assert [p["bucket_start"][:10] for p in trends["points"]] == ["2026-01-01", "2026-01-31"]


async def test_generated_report_can_be_listed_and_read(frontend_api):
    date_to = datetime.now(UTC).date()
    date_from = date_to - timedelta(days=7)

    created = [
        await asyncio.to_thread(
            frontend_api.generate_report,
            date_from=date_from.isoformat(),
            date_to=date_to.isoformat(),
            format=fmt,
        )
        for fmt in ("json", "html")
    ]
    ids = {report["report_id"] for report in created}

    everything = await asyncio.to_thread(frontend_api.list_reports)
    assert {item["report_id"] for item in everything["items"]} == ids
    limited = await asyncio.to_thread(frontend_api.list_reports, limit=1)
    assert len(limited["items"]) == 1

    report = await asyncio.to_thread(frontend_api.get_report, created[0]["report_id"])
    assert report["metadata"]["from"][:10] == date_from.isoformat()
    assert [a["content_type"] for a in report["artifacts"]] == ["application/json"]
