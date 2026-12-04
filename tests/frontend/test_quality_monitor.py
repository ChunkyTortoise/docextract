"""Tests for the HITL escalation rate rendering on the Quality Monitor page."""
from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch


def _import_page():
    stubs = {name: MagicMock(name=name) for name in ("streamlit", "plotly", "plotly.graph_objects")}
    with patch.dict(sys.modules, stubs):
        sys.modules.pop("frontend.pages.quality_monitor", None)
        import frontend.pages.quality_monitor as page

        return page


def test_format_escalation_rate_none_is_not_measured():
    page = _import_page()
    assert page.format_escalation_rate(None) == "not measured"


def test_format_escalation_rate_formats_real_value():
    page = _import_page()
    assert page.format_escalation_rate(0.25) == "25.0%"
    assert page.format_escalation_rate(0.0) == "0.0%"


def test_demo_trend_does_not_fabricate_escalation_rate():
    page = _import_page()
    assert page._demo_trend(30)["escalation_rate"] is None
