"""Agent reasoning steps drawn as a connected sequence."""

from __future__ import annotations

from html import escape

from frontend.components.document_view import meter


def trace_steps_html(steps: list[dict]) -> str:
    items = []
    for step in steps:
        query = (step.get("action_input") or {}).get("query", "")
        call = f"{step['action']}({query!r})"
        items.append(
            f'<li><span class="num">{int(step["step"])}</span><div>'
            f"<p>{escape(step['thought'])}</p><p><code>{escape(call)}</code></p>"
            f'<p class="seen">{escape(step["observation"])}</p>'
            f'<div style="width:8rem">Confidence {meter(step["confidence"])}</div></div></li>'
        )
    return f'<ol class="dx-steps">{"".join(items)}</ol>'
