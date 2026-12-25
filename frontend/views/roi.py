"""ROI dashboard page."""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta

import plotly.graph_objects as go
import streamlit as st

import frontend.api_client as api
from frontend.theme import PLOTLY_LAYOUT, SERIES


def render() -> None:
    st.title("ROI Dashboard")

    demo_mode = os.environ.get("DEMO_MODE", "").lower() in ("1", "true", "yes")

    # Date range selector
    col_from, col_to, col_interval = st.columns(3)
    with col_from:
        date_from = st.date_input("From", value=date.today() - timedelta(days=30))
    with col_to:
        date_to = st.date_input("To", value=date.today())
    with col_interval:
        interval = st.selectbox("Interval", ["week", "month"], index=0)

    date_from_str = date_from.isoformat() if date_from else None
    # A bare date means midnight to the API, which would leave out the last day.
    date_to_str = datetime.combine(date_to, time.max).isoformat() if date_to else None

    try:
        kpis = api.get_roi_summary(date_from=date_from_str, date_to=date_to_str)["kpis"]

        # KPI cards
        col1, col2, col3, col4, col5 = st.columns(5)
        with col1:
            st.metric("Jobs Completed", kpis["jobs_completed"])
        with col2:
            st.metric("Avg Confidence", f"{kpis['avg_confidence']:.1%}")
        with col3:
            st.metric("Minutes Saved", f"{kpis['estimated_minutes_saved']:,.0f}")
        with col4:
            st.metric("Dollars Saved", f"${kpis['estimated_dollars_saved']:,.2f}")
        with col5:
            st.metric("Net Value", f"${kpis['net_value']:,.2f}")

        st.divider()

        # Trend charts
        try:
            trends = api.get_roi_trends(
                interval=interval,
                date_from=date_from_str,
                date_to=date_to_str,
            )
            points = trends["points"]

            col_left, col_right = st.columns(2)

            with col_left:
                st.subheader("Dollars Saved Over Time")
                if points:
                    fig = go.Figure(
                        go.Scatter(
                            x=[p["bucket_start"][:10] for p in points],
                            y=[p["dollars_saved"] for p in points],
                            mode="lines+markers",
                            line=dict(color=SERIES[0]),
                        )
                    )
                    fig.update_layout(
                        xaxis_title="Period", yaxis_title="Dollars Saved ($)", **PLOTLY_LAYOUT
                    )
                    st.plotly_chart(fig, use_container_width=True)
                else:
                    st.info("No trend data available for this period.")

            with col_right:
                st.subheader("Net Value Over Time")
                if points:
                    fig = go.Figure(
                        go.Scatter(
                            x=[p["bucket_start"][:10] for p in points],
                            y=[p["net_value"] for p in points],
                            mode="lines+markers",
                            line=dict(color=SERIES[0]),
                        )
                    )
                    fig.update_layout(
                        xaxis_title="Period", yaxis_title="Net Value ($)", **PLOTLY_LAYOUT
                    )
                    st.plotly_chart(fig, use_container_width=True)
                else:
                    st.info("No trend data available for this period.")

        except Exception as e:
            st.warning(f"Could not load trend data: {e}")

    except Exception as e:
        st.error(f"Could not load ROI summary: {e}")

    st.divider()

    # Report section
    st.subheader("Reports")

    if not demo_mode:
        with st.expander("Generate New Report"):
            fmt = st.selectbox("Format", ["both", "json", "html"], index=0)
            if st.button("Generate Report", type="primary"):
                with st.spinner("Generating report..."):
                    try:
                        result = api.generate_report(
                            date_from=date_from_str,
                            date_to=date_to_str,
                            format=fmt,
                        )
                        st.success(f"Report generated: {result.get('report_id', '')}")
                        st.rerun()
                    except Exception as e:
                        st.error(f"Report generation failed: {e}")
    else:
        st.info("Report generation is disabled in demo mode.")

    # Past reports table
    try:
        report_items = api.list_reports(limit=20)["items"]
        if report_items:
            st.caption(f"{len(report_items)} report(s) available")
            for r in report_items:
                generated = (r["generated_at"] or "")[:10]
                with st.expander(f"Report {r['report_id'][:8]}... - {generated} ({r['format']})"):
                    st.json(r)
        else:
            st.info("No reports generated yet.")
    except Exception as e:
        st.warning(f"Could not load reports: {e}")
