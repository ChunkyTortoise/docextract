"""A sample document beside its stored fields, linked by hover and focus.

The page is laid out from the stored values, so it illustrates the output. It is
not the source PDF and says so under the page.
"""

from __future__ import annotations

import re
from html import escape
from typing import Any

import streamlit as st


def _slug(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")


def label(key: str) -> str:
    return key.replace("_", " ").strip().capitalize()


class _Marker:
    """Wrap stored values in highlighter marks, numbered in reading order."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.count = 0

    def wrap(self, key: str, html: str, tag: str = "span") -> str:
        self.count += 1
        return f'<{tag} class="dx-mark f-{_slug(key)}" style="--i:{self.count}">{html}</{tag}>'

    def __call__(self, key: str) -> str:
        return self.wrap(key, escape(str(self.data[key])))

    def each(self, key: str) -> list[str]:
        return [self.wrap(key, escape(str(item))) for item in self.data[key]]


def _invoice(m: _Marker) -> str:
    rows = "".join(
        f"<tr><td>{m.wrap('line_items', escape(item['description']))}</td>"
        f'<td class="n">{escape(str(item["quantity"]))}</td>'
        f'<td class="n">{escape(item["unit_price"])}</td>'
        f'<td class="n">{escape(item["total"])}</td></tr>'
        for item in m.data["line_items"]
    )
    return f"""
<div class="row"><div class="big">Invoice</div><div>{m("invoice_number")}</div></div>
<div><strong>{m("vendor_name")}</strong><br>{m("vendor_address")}</div>
<div class="row block"><div>Bill to<br><strong>{m("client_name")}</strong></div>
<div>Issued {m("invoice_date")}<br>Due {m("due_date")}</div></div>
<table><thead><tr><th>Description</th><th class="n">Qty</th><th class="n">Price</th>
<th class="n">Total</th></tr></thead><tbody>{rows}</tbody></table>
<div class="sum block"><div class="row"><span>Subtotal</span>{m("subtotal")}</div>
<div class="row"><span>Tax</span>{m("tax")}</div>
<div class="row grand"><span>Total due</span>{m("total")}</div></div>
<div>Terms: {m("payment_terms")}<br>Pay by {" or ".join(m.each("payment_methods"))}</div>"""


def _contract(m: _Marker) -> str:
    duties = "".join(f"<li>{item}</li>" for item in m.each("key_obligations"))
    return f"""
<div class="big center">{m("contract_type")}</div>
<p>Between {" and ".join(m.each("parties"))}.</p>
<p>Effective {m("effective_date")}. Expires {m("expiry_date")}.</p>
<p>The parties agree to the following obligations:</p><ol>{duties}</ol>
<p>Confidentiality period: {m("confidentiality_period")}.</p>
<p>Termination: {m("termination_notice")}.</p>
<p>Governing law: {m("governing_law")}.</p>"""


def _receipt(m: _Marker) -> str:
    items = "".join(
        f'<div class="row">{m.wrap("items", escape(item["name"]))}'
        f"<span>{escape(item['price'])}</span></div>"
        for item in m.data["items"]
    )
    return f"""
<div class="center"><strong>{m("merchant_name")}</strong><br>{m("merchant_address")}</div>
<div class="row block"><span>{m("transaction_date")}</span><span>{m("transaction_time")}</span></div>
{items}
<div class="block"><div class="row"><span>Subtotal</span>{m("subtotal")}</div>
<div class="row"><span>Tax</span>{m("tax")}</div>
<div class="row"><span>Tip</span>{m("tip")}</div>
<div class="row grand"><span>Total</span>{m("total")}</div></div>
<div>{m("payment_method")}<br>Receipt {m("receipt_number")}</div>"""


_LAYOUTS = {"invoice": _invoice, "contract": _contract, "receipt": _receipt}


def _display_value(value: Any) -> str:
    if isinstance(value, list):
        parts = [
            str(next(iter(item.values()), "")) if isinstance(item, dict) else str(item)
            for item in value
        ]
        return "<br>".join(escape(part) for part in parts)
    if isinstance(value, dict):
        return "<br>".join(f"{escape(label(k))}: {escape(str(v))}" for k, v in value.items())
    return escape(str(value))


def meter(score: float) -> str:
    """A labelled 0 to 1 bar. The number is always shown beside the bar."""
    pct = max(0.0, min(1.0, score)) * 100
    return f'{pct:.0f}%<span class="dx-meter"><i style="width:{pct:.0f}%"></i></span>'


def field_list_html(data: dict[str, Any], confidences: dict[str, float]) -> str:
    """Every stored field. A missing confidence is stated, never assumed high."""
    rows = []
    for key, value in data.items():
        if key in confidences:
            confidence = f'<dd class="c">{meter(confidences[key])}</dd>'
        else:
            confidence = '<dd class="c none">No score</dd>'
        rows.append(
            f'<div class="dx-field f-{_slug(key)}" tabindex="0"><dt>{escape(label(key))}</dt>'
            f"<dd>{_display_value(value)}</dd>{confidence}</div>"
        )
    return f'<dl class="dx-fields">{"".join(rows)}</dl>'


def document_view_html(doc_type: str, data: dict[str, Any], confidences: dict[str, float]) -> str:
    page = _LAYOUTS[doc_type](_Marker(data))
    # Pointing at a field or its mark hides every mark, then the longer selectors
    # bring back the active ones. A focused and a hovered field can both show.
    rules = (
        ".dx-view:has(.dx-field:is(:hover,:focus),.dx-mark:hover) .dx-mark"
        "{background-size:0 100%}"
    )
    for s in map(_slug, data):
        active = f".dx-view:has(.f-{s}:is(:hover,:focus))"
        rules += (
            f"{active} .dx-mark.f-{s}{{background-size:100% 100%}}"
            f"{active} .dx-field.f-{s}{{background:var(--mark)}}"
        )
    return (
        f"<style>{rules}</style>"
        f'<div class="dx-view"><div><div class="dx-page {doc_type}">{page}</div>'
        '<p class="dx-note">Synthetic page laid out from the stored values. '
        "Not the original PDF.</p></div>"
        f"{field_list_html(data, confidences)}</div>"
    )


def render_document_view(result: dict[str, Any]) -> None:
    st.html(
        document_view_html(
            result["document_type"], result["extracted_data"], result["field_confidence"]
        )
    )
