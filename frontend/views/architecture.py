"""Architecture page: the request paths, and what runs beside them."""

import streamlit as st

# (title, note, css class, [(stage, detail)])
_LANES = [
    (
        "Ingest",
        "What happens to an uploaded document.",
        "",
        [
            ("Upload", "PDF or image"),
            ("FastAPI", "Accepts and queues"),
            ("ARQ worker", "Runs the job"),
            ("Classify, extract", "Two-pass extraction"),
            ("Validate", "Pydantic schemas"),
            ("pgvector", "HNSW index"),
        ],
    ),
    (
        "Ask",
        "How a question gets an answer.",
        "",
        [
            ("Question", "Streamlit or API client"),
            ("Retrieve", "Vector, BM25 or hybrid"),
            ("Ranked chunks", "Passages to reason over"),
            ("ReAct agent", "Think, act, observe"),
            ("Answer", "Streamed over SSE"),
        ],
    ),
    (
        "Check",
        "Runs in CI, never on a request.",
        "offline",
        [
            ("Offline replay", "28 stored cases"),
            ("eval-gate.yml", "Compares scores"),
            ("baseline.json", "Accepted baseline"),
        ],
    ),
]


def _lane_html(title: str, note: str, css: str, stages: list[tuple[str, str]]) -> str:
    items = "".join(f"<li>{stage}<span>{detail}</span></li>" for stage, detail in stages)
    return (
        f'<section class="dx-lane {css}"><div><h3>{title}</h3><p>{note}</p></div>'
        f'<ol class="dx-flow">{items}</ol></section>'
    )


def show() -> None:
    st.title("Architecture")
    st.markdown("Two request paths, and an evaluation gate that stays off both of them.")
    st.html("".join(_lane_html(*lane) for lane in _LANES))

    st.subheader("Observability")
    st.markdown(
        "Langfuse traces the worker and the ReAct agent. "
        "Prometheus reads API metrics from `/metrics`."
    )

    st.subheader("Available but off the main path")
    st.markdown(
        "GraphRAG is opt-in: a file-backed entity graph built with regex. "
        "The semantic cache is implemented, off by default, and not on the extraction path. "
        "docs/evidence-and-limits.md covers both."
    )
