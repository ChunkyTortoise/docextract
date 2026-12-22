"""Interactive fixture explorer. No model, retrieval, or billing calls."""

from __future__ import annotations

from html import escape

import streamlit as st

from frontend.comparison_samples import DATA_DIR, LABEL
from frontend.components.document_view import label, meter, render_document_view
from frontend.components.trace_steps import trace_steps_html
from frontend.demo_mode import (
    list_demo_doc_types,
    load_demo_agent_trace,
    load_demo_cost,
    load_demo_eval,
    load_demo_extraction,
    load_demo_search,
)


def _set_recorded_search_complete(completed: bool) -> None:
    st.session_state["recorded_search_complete"] = completed


def show() -> None:
    st.title("Document to data")
    st.markdown(
        "Point at a value to find it on the page. These are stored sample outputs: "
        "nothing is uploaded and no model runs."
    )
    extract_tab, search_tab, trace_tab, eval_tab, cost_tab = st.tabs(
        ["Fields", "Search", "Trace", "Eval", "Cost"]
    )

    with extract_tab:
        picker, _ = st.columns([1, 2])
        doc_type = picker.selectbox("Document sample", list_demo_doc_types(), format_func=str.title)
        result = load_demo_extraction(doc_type)
        render_document_view(result)
        st.caption(
            "Confidence is the sample's stored score. It is not calibrated accuracy "
            "or the offline replay score."
        )
        with st.expander("Compare a synthetic source sample"):
            comparison = (DATA_DIR / "comparison" / f"{doc_type}.html").read_text()
            st.caption(LABEL)
            st.html(comparison)
            st.download_button(
                "Download synthetic comparison HTML",
                comparison,
                file_name=f"synthetic_{doc_type}_comparison.html",
                mime="text/html",
                key=f"comparison_download_{doc_type}",
            )
        with st.expander("View the fields as a table"):
            st.table(
                [
                    {
                        "Field": key.replace("_", " ").title(),
                        "Stored value": str(value)
                        if not isinstance(value, list)
                        else f"{len(value)} entries (see JSON)",
                        "Sample confidence": (
                            f"{result['field_confidence'][key]:.0%}"
                            if key in result["field_confidence"]
                            else "Not supplied"
                        ),
                    }
                    for key in dict.fromkeys(
                        [*result["field_confidence"], *result["extracted_data"]]
                    )
                    for value in [result["extracted_data"][key]]
                ],
            )
            st.caption(
                f"Source: frontend/demo_data/{doc_type}_sample.json. "
                f"Stored sample: {result['filename']}"
            )
        with st.expander("Inspect the complete fixture JSON"):
            st.json(result)
        st.markdown(
            "**Reproduce the separate offline evaluation:** "
            "`python scripts/eval_offline_replay.py --floor 0.85`"
        )

    with search_tab:
        sample = load_demo_search()
        st.subheader("Replay a stored search result")
        st.caption(
            "This replays search_sample.json for its original question. "
            "It does not accept arbitrary queries or search a running database. "
            "This recorded invoice question is independent of the Fields sample selection."
        )
        st.text_input("Recorded question", value=sample["query"], disabled=True)
        st.button(
            "Replay stored search",
            type="primary",
            on_click=_set_recorded_search_complete,
            args=(True,),
        )
        st.button(
            "Reset recorded search",
            disabled=not st.session_state.get("recorded_search_complete", False),
            on_click=_set_recorded_search_complete,
            args=(False,),
        )
        if st.session_state.get("recorded_search_complete", False):
            st.caption(
                f"Stored mode: {sample['retrieval_mode']} | "
                f"Illustrative latency: {sample['latency_ms']} ms"
            )
            for index, result in enumerate(sample["results"], 1):
                with st.expander(
                    f"Result {index}: {result['source']} / stored score {result['score']:.2f}",
                    expanded=True,
                ):
                    st.text(result["content"])
                    st.caption(f"Document: {result['doc_id']} | Chunk: {result['chunk_id']}")

    with trace_tab:
        trace = load_demo_agent_trace()
        st.subheader("Illustrative agent trace")
        st.caption(
            "Static agent_trace_demo.json. These steps and confidence values are fixture data, "
            "not a trace captured from this session."
        )
        st.markdown(f"**{trace['question']}**")
        st.html(trace_steps_html(trace["reasoning_trace"]))
        st.markdown("**Stored answer**")
        st.html(f'<div class="dx-answer">{escape(trace["answer"])}</div>')

    with eval_tab:
        result = load_demo_eval()
        st.subheader("Illustrative evaluation display")
        st.warning(
            "Seeded UI sample, not measured RAGAS performance or the 28-fixture offline replay. "
            "Do not use these sample scores as portfolio metrics."
        )
        rows = "".join(
            f'<div class="dx-field"><dt>{escape(label(name))}</dt><dd></dd>'
            f'<dd class="c">{meter(score)}</dd></div>'
            for name, score in result["summary"].items()
            if not isinstance(score, bool)
        )
        st.html(f'<dl class="dx-fields dx-scores">{rows}</dl>')
        with st.expander("Inspect the seeded eval JSON"):
            st.json(result)
        st.markdown(
            "[Measured offline replay and limitations]"
            "(https://github.com/ChunkyTortoise/docextract/blob/main/docs/retrieval-extraction-evidence.md)"
        )

    with cost_tab:
        st.subheader("Illustrative cost display")
        st.warning(
            "Seeded UI sample, not metered spend, measured savings, or a completed A/B experiment. "
            "No provider is called by this page."
        )
        cost = load_demo_cost()
        st.dataframe(
            [
                {
                    "Model": row["model"],
                    "Operation": label(row["operation"]),
                    "Requests": row["requests"],
                    "Sample cost": row["total_cost"],
                    "Average latency": row["avg_latency_ms"],
                }
                for row in cost["by_model"]
            ],
            hide_index=True,
            column_config={
                "Sample cost": st.column_config.NumberColumn(format="$%.2f"),
                "Average latency": st.column_config.NumberColumn(format="%d ms"),
            },
        )
        with st.expander("Inspect the seeded cost JSON"):
            st.json(cost)
