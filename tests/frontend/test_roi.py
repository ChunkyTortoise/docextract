"""ROI page, run with Streamlit's AppTest.

Most tests use responses built from the API's own models; the date range runs on the real app.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

from app.models.job import ExtractionJob
from app.schemas.responses import (
    KPIs,
    ReportListResponse,
    ReportMetadata,
    ROISummaryResponse,
    ROITrendsResponse,
    TrendPoint,
)

RANGE = {"from": "2026-03-01T00:00:00", "to": "2026-03-15T00:00:00"}


def _page() -> None:
    from frontend.views import roi

    roi.render()


def _wire(model) -> dict:
    return model.model_dump(mode="json", by_alias=True)


def _kpis(**values) -> KPIs:
    return KPIs(**(dict.fromkeys(KPIs.model_fields, 0) | values))


@pytest.fixture
def serve(fresh_api_client, monkeypatch):
    """Make the client return the given API responses."""
    def _serve(kpis: KPIs, points: list[TrendPoint], reports: list[ReportMetadata]) -> None:
        summary = _wire(ROISummaryResponse(**RANGE, kpis=kpis))
        trends = _wire(ROITrendsResponse(**RANGE, interval="week", points=points))
        listing = _wire(ReportListResponse(items=reports))
        monkeypatch.setattr(fresh_api_client, "get_roi_summary", lambda **kwargs: summary)
        monkeypatch.setattr(fresh_api_client, "get_roi_trends", lambda **kwargs: trends)
        monkeypatch.setattr(fresh_api_client, "list_reports", lambda **kwargs: listing)

    monkeypatch.setenv("DEMO_MODE", "")
    return _serve


def test_kpis_trends_and_reports_are_shown(serve):
    points = [
        TrendPoint(
            bucket_start="2026-03-01T00:00:00",
            bucket_end="2026-03-08T00:00:00",
            jobs_completed=30,
            dollars_saved=140.0,
            net_value=136.4,
        ),
        TrendPoint(
            bucket_start="2026-03-08T00:00:00",
            bucket_end="2026-03-15T00:00:00",
            jobs_completed=12,
            dollars_saved=56.0,
            net_value=54.5,
        ),
    ]
    serve(
        _kpis(
            jobs_completed=42,
            avg_confidence=0.87,
            estimated_minutes_saved=336.0,
            estimated_dollars_saved=196.0,
            net_value=190.9,
        ),
        points,
        [ReportMetadata(report_id="0123456789", generated_at="2026-03-16T09:00:00", format="json")],
    )

    app = AppTest.from_function(_page).run(timeout=20)

    assert not app.exception and not app.error and not app.warning
    assert {m.label: m.value for m in app.metric} == {
        "Jobs Completed": "42",
        "Avg Confidence": "87.0%",
        "Minutes Saved": "336",
        "Dollars Saved": "$196.00",
        "Net Value": "$190.90",
    }
    traces = [json.loads(chart.proto.spec)["data"][0] for chart in app.get("plotly_chart")]
    assert [trace["y"] for trace in traces] == [[140.0, 56.0], [136.4, 54.5]]
    assert all(trace["x"] == ["2026-03-01", "2026-03-08"] for trace in traces)
    assert "Report 01234567... - 2026-03-16 (json)" in [e.label for e in app.expander]


def test_empty_period_shows_zeroes(serve):
    serve(_kpis(), [], [])

    app = AppTest.from_function(_page).run(timeout=20)

    assert not app.exception and not app.error and not app.warning
    assert next(m.value for m in app.metric if m.label == "Jobs Completed") == "0"
    assert "No reports generated yet." in [info.value for info in app.info]


def test_report_generation_is_disabled_in_demo_mode(serve, monkeypatch):
    serve(_kpis(), [], [])
    monkeypatch.setenv("DEMO_MODE", "true")

    app = AppTest.from_function(_page).run(timeout=20)

    assert "Report generation is disabled in demo mode." in [info.value for info in app.info]
    assert "Generate Report" not in [button.label for button in app.button]


async def test_default_range_covers_all_of_today(
    frontend_api, db_session, seed_stale_review_items, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "")
    await seed_stale_review_items(n_stale=0, n_fresh=3)
    noon_today = datetime.combine(date.today(), time(12), UTC)
    jobs = (await db_session.execute(select(ExtractionJob))).scalars().all()
    for job, created_at in zip(
        jobs, [noon_today, noon_today, noon_today + timedelta(days=1)], strict=True
    ):
        job.status = "completed"
        job.created_at = created_at
    await db_session.commit()

    app = await asyncio.to_thread(AppTest.from_function(_page).run, timeout=20)

    assert not app.exception and not app.error and not app.warning
    assert next(m.value for m in app.metric if m.label == "Jobs Completed") == "2"
    traces = [json.loads(chart.proto.spec)["data"][0] for chart in app.get("plotly_chart")]
    assert sum(traces[0]["y"]) == pytest.approx(2 * 8 / 60 * 35, abs=0.01)
