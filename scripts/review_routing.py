"""What today's review rules would do with answers that are already saved. No key, no model call.

    python scripts/review_routing.py            routing table on the 30 held-out documents
    python scripts/review_routing.py --write    also save it as docs/evidence/.../README.md

It reads the saved live run of 2026-12-29 (30 invoices and receipts), applies today's
validator and source check to the stored answers, and counts what each signal would send to
review. Those documents were looked at while the rules were written, so they are development
data: the table says nothing about new documents. The second table counts what the new
rules newly flag on the 72 recorded cases and the 28 fixtures.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO, REPO / "evals" / "held_out_live"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from scoring import wilson  # noqa: E402

from app.services.source_check import check_source  # noqa: E402
from app.services.validator import REVIEW_TRIGGERS, ErrorSeverity, validate  # noqa: E402
from scripts.rescore_recorded import confidence_from_raw  # noqa: E402

RUN = REPO / "docs" / "evidence" / "2026-12-29-held-out"
RECORDED = REPO / "docs" / "evidence" / "recorded-sonnet-5-6-iso-dates" / "full"
FIXTURES = REPO / "autoresearch" / "golden_responses"
DATASET = REPO / "autoresearch" / "eval_dataset_72.json"
RESULT = REPO / "docs" / "evidence" / "2026-12-29-review-routing" / "README.md"

TOTAL_FIELD = {"invoice": "total_amount", "purchase_order": "total_amount", "receipt": "total"}
MISSING_TOTAL = "Missing total"
MISSING_NUMBER = "Missing invoice number"
LINE_SUM = "Line totals do not add up"
NOT_PRINTED = "Header value not found in the text"
NEW_SIGNALS = (MISSING_TOTAL, MISSING_NUMBER, LINE_SUM, NOT_PRINTED)
AS_RUN = "Routing as it ran"
ALL = "As it ran, plus all four new signals"
LABEL = "Invoice number not next to its label"
EVERY = "As it ran, plus the new signals and the label check"
CUT_OFFS = (0.7, 0.8, 0.9)


def new_signals(doc_type: str, data: dict[str, Any], text: str) -> dict[str, set[str]]:
    """The fields each new signal points at."""
    signals: dict[str, set[str]] = {name: set() for name in NEW_SIGNALS}
    for error in validate(doc_type, data).errors:
        name = _new_rule(doc_type, error.field_path, error.error_type)
        if name:
            signals[name].add(error.field_path)
    signals[NOT_PRINTED] = {p.field for p in check_source(data, text).problems}
    return signals


def _new_rule(doc_type: str, field: str, error_type: str) -> str | None:
    """The new signal a validator error belongs to, or None for a rule that was there before."""
    if error_type == "LINE_SUM_MISMATCH":
        return LINE_SUM
    if doc_type not in TOTAL_FIELD:
        return None
    if error_type in ("MISSING_REQUIRED", "NOT_A_NUMBER"):
        return MISSING_NUMBER if field == "invoice_number" else MISSING_TOTAL
    return None


def label_check(doc_type: str, data: dict[str, Any], text: str) -> bool:
    """Whether the label check, a rule added after the run, doubts the invoice number."""
    errors = validate(doc_type, data, text=text).errors
    return any(e.error_type.startswith("INVOICE_NUMBER_") for e in errors)


def sent_before(doc_type: str, data: dict[str, Any], confidence: float, text: str) -> bool:
    """Whether the rules that were there before these send the record to review."""
    old_error = any(
        e.severity == ErrorSeverity.ERROR and not _new_rule(doc_type, e.field_path, e.error_type)
        for e in validate(doc_type, data, confidence, text=text).errors
    )
    return old_error or any(trigger(data, confidence) for trigger in REVIEW_TRIGGERS)


# ---------------------------------------------------------------------------
# The 30 held-out documents
# ---------------------------------------------------------------------------


def text_read(row: dict[str, Any]) -> str:
    """The document text inside the extraction request, at most the 8,000 characters sent."""
    call = next((c for c in row["calls"] if c["operation"] == "extract"), None)
    if call is None:
        return ""  # no schema for this type, so nothing was extracted
    content = json.loads((RUN / call["file"]).read_text())["request_body"]["messages"][0]["content"]
    if not isinstance(content, str):
        content = "".join(part.get("text", "") for part in content)
    found = re.search(r"<untrusted_document>\n(.*)\n</untrusted_document>", content, re.DOTALL)
    if found is None:
        raise ValueError(f"{call['file']} holds no document text")
    return found[1]


def held_out() -> list[dict[str, Any]]:
    rows = json.loads((RUN / "run.json").read_text())["two_pass"]
    detail = json.loads((RUN / "results.json").read_text())["two_pass"]["documents_detail"]
    key = json.loads((REPO / "evals" / "held_out_live" / "answer_key.json").read_text())
    documents = []
    for row in rows:
        data = row["extracted_data"] or {}
        signals = new_signals(row["document_type"], data, text_read(row))
        documents.append(
            {
                "id": row["id"],
                "doc_type": key["documents"][row["id"]]["doc_type"],
                "right": all(detail[row["id"]].values()),
                "wrong_fields": [f for f, ok in detail[row["id"]].items() if not ok],
                "confidence": row["confidence"],
                "cut": "Only the first 8,000" in (row["review_reason"] or ""),
                "sent": bool(row["needs_review"]),
                "net_terms": bool(re.search(r"\bnet\s*\d+", text_read(row), re.IGNORECASE)),
                "signals": signals,
                "label": label_check(row["document_type"], data, text_read(row)),
            }
        )
    return documents


def routings(document: dict[str, Any]) -> dict[str, bool]:
    signals = document["signals"]
    return {
        AS_RUN: document["sent"],
        **{f"{name}, alone": bool(signals[name]) for name in NEW_SIGNALS},
        ALL: document["sent"] or any(signals.values()),
        f"{LABEL}, alone": document["label"],
        EVERY: document["sent"] or any(signals.values()) or document["label"],
        **{
            f"Confidence below {cut}, alone": (document["confidence"] or 0) < cut
            for cut in CUT_OFFS
        },
    }


def table(documents: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result = {}
    for name in routings(documents[0]):
        sent = [routings(d)[name] for d in documents]
        accepted = [d for d, s in zip(documents, sent, strict=True) if not s]
        silent = sum(not d["right"] for d in accepted)
        result[name] = {
            "sent": sum(sent),
            "silent": silent,
            "right_sent": sum(d["right"] and s for d, s in zip(documents, sent, strict=True)),
            "accepted": len(accepted),
            "interval": wilson(silent, len(accepted)) if accepted else None,
        }
    return result


# ---------------------------------------------------------------------------
# The 72 recorded cases and the 28 fixtures
# ---------------------------------------------------------------------------


def false_alarms(predictions: Path, confidences: dict[str, float | None]) -> dict[str, Any]:
    """Records the earlier rules accept and a new signal sends to review."""
    cases = {c["id"]: c for c in json.loads(DATASET.read_text())}
    checked, accepted, flagged, fields = 0, 0, {}, Counter()
    for path in sorted(predictions.glob("*.json")):
        case = cases[path.stem]
        data = json.loads(path.read_text()).get("parsed_extraction")
        if data is None:
            continue
        checked += 1
        confidence = confidences.get(case["id"])
        confidence = 1.0 if confidence is None else confidence
        if sent_before(case["doc_type"], data, confidence, case["input_text"]):
            continue
        accepted += 1
        signals = new_signals(case["doc_type"], data, case["input_text"])
        if names := sorted({f for found in signals.values() for f in found}):
            flagged[case["id"]] = {s: sorted(f) for s, f in signals.items() if f}
            fields.update(names)
    return {"checked": checked, "accepted": accepted, "flagged": flagged, "fields": fields}


def recorded_confidences() -> tuple[dict[str, float | None], dict[str, float]]:
    """Confidence and field score of each of the 72 recorded cases."""
    rows = json.loads((RECORDED / "report.json").read_text())["per_case"]
    confidences = {r["id"]: confidence_from_raw(RECORDED, r["raw_files"]) for r in rows}
    return confidences, {r["id"]: r["score"] for r in rows}


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _share(row: dict[str, Any]) -> str:
    if not row["accepted"]:
        return "none accepted"
    low, high = row["interval"]
    share = row["silent"] / row["accepted"]
    return f"{row['silent']} of {row['accepted']} = {share:.0%} ({low:.0%} to {high:.0%})"


def _spread(values: list[float]) -> str:
    if not values:
        return "none"
    ordered = sorted(values)
    return (
        f"{len(ordered)} cases, lowest {ordered[0]:.2f}, median {ordered[len(ordered) // 2]:.2f}, "
        f"highest {ordered[-1]:.2f}"
    )


def report() -> str:
    documents = held_out()
    invoices = [d for d in documents if d["doc_type"] == "invoice"]
    receipts = [d for d in documents if d["doc_type"] == "receipt"]
    out = [
        "# Review routing replayed on saved answers",
        "",
        "Written by `python scripts/review_routing.py --write`. No model was called. It applies "
        "today's validator and source check to the answers saved in "
        "[the held-out run](../2026-12-29-held-out/README.md).",
        "",
        "**Read this first.** These 30 documents are development data now. The rules were written "
        "after their errors were known, and a threshold picked after looking proves nothing on "
        "new documents. No confidence threshold is changed. The source check can only say that "
        "a value was not found. A value that is found may still come from the wrong box.",
        "",
        "A wrong document has at least one scored field wrong. A silent error is a wrong "
        "document that is not sent to review. The interval is the 95% Wilson interval for the "
        "share of wrong documents among those accepted. The label check is a separate rule, added "
        "after the run, that doubts an invoice number printed next to another label.",
    ]
    for title, group in (("Invoices", invoices), ("Receipts", receipts), ("All", documents)):
        wrong = sum(not d["right"] for d in group)
        out += [
            "",
            f"## {title}: {len(group)} documents, {wrong} wrong, {len(group) - wrong} right",
            "",
            "| Signal | Sent to review | Silent errors | Right documents sent | "
            "Wrong among accepted (95% interval) |",
            "|---|---|---|---|---|",
        ]
        out += [
            f"| {name} | {r['sent']} | {r['silent']} | {r['right_sent']} | {_share(r)} |"
            for name, r in table(group).items()
        ]

    silent = [d for d in invoices if not d["right"] and not d["sent"]]
    right = [d for d in invoices if d["right"]]
    out += [
        "",
        "## What the source check found",
        "",
        f"Of the {len(silent)} invoices that were wrong and not sent when the run was made, it "
        f"flags {sum(bool(d['signals'][NOT_PRINTED]) for d in silent)}. It flags "
        f"{sum(bool(d['signals'][NOT_PRINTED]) for d in right)} of the {len(right)} fully right "
        "invoices.",
        "",
        "| Document | Right | Scored fields that are wrong | Sent as it ran | Fields not found |",
        "|---|---|---|---|---|",
    ]
    out += [
        f"| `{d['id'][:13] if d['id'].startswith('vrdu') else d['id']}` "
        f"| {'yes' if d['right'] else 'no'} | {', '.join(d['wrong_fields'])} "
        f"| {'yes' if d['sent'] else 'no'} | {', '.join(sorted(d['signals'][NOT_PRINTED]))} |"
        for d in documents
        if d["signals"][NOT_PRINTED]
    ]
    worked_out = [d for d in silent if "due_date" in d["signals"][NOT_PRINTED]]
    out += [
        "",
        "**The flagged field is mostly not the wrong one.** A due date is not a scored field. "
        f"{len(worked_out)} of the silent invoices are flagged for a due date that is not printed, "
        f"and {sum(d['net_terms'] for d in worked_out)} of those texts give terms such as "
        "\"Net 30\", so the model appears to have worked the date out. Their scored errors "
        "are caught by coincidence, and a right invoice with a worked-out due date would be "
        "flagged the same way. The prompt was not changed.",
        "",
        "The replay reads at most the "
        "8,000 characters that were sent to the model, and the app searches the whole text, so "
        f"on the {sum(d['cut'] for d in documents)} documents cut at that length the replay can "
        "flag more than the app would. All of those were already sent to review.",
    ]

    confidences, scores = recorded_confidences()
    known = {i: c for i, c in confidences.items() if c is not None}
    out += [
        "",
        "## Confidence did not carry over",
        "",
        "| Answers | Right | Wrong |",
        "|---|---|---|",
        "| 15 held-out invoices, `claude-sonnet-4-6` | "
        f"{_spread([d['confidence'] for d in invoices if d['right']])} | "
        f"{_spread([d['confidence'] for d in invoices if not d['right']])} |",
        "| 72 synthetic cases, `claude-sonnet-5-6` (right means a field score of 1.0) | "
        f"{_spread([c for i, c in known.items() if scores[i] == 1.0])} | "
        f"{_spread([c for i, c in known.items() if scores[i] != 1.0])} |",
        "",
        "Below each cut-off on the 72: "
        + "; ".join(
            f"{cut}: {sum(c < cut for i, c in known.items() if scores[i] != 1.0)} wrong and "
            f"{sum(c < cut for i, c in known.items() if scores[i] == 1.0)} right"
            for cut in CUT_OFFS
        )
        + ".",
    ]

    out += [
        "",
        "## False-alarm cost on synthetic records",
        "",
        "Records that the earlier rules accept and a new signal sends to review. The earlier rules "
        "include the label check. The text is the case's own input text.",
    ]
    for title, predictions, conf in (
        ("72 recorded cases", RECORDED / "predictions", confidences),
        ("28 fixtures", FIXTURES, {}),
    ):
        cost = false_alarms(predictions, conf)
        out += [
            "",
            f"**{title}:** {cost['checked']} with an answer, {cost['accepted']} accepted by the "
            f"earlier rules, {len(cost['flagged'])} of those newly flagged, "
            f"{sum(NOT_PRINTED in s for s in cost['flagged'].values())} of them by the source "
            "check.",
        ]
        if cost["flagged"]:
            by_field = ", ".join(f"{f} {n}" for f, n in sorted(cost["fields"].items()))
            out += ["", f"By field: {by_field}.", "", "| Case | Signal: fields |", "|---|---|"]
            out += [
                f"| `{case}` | "
                + "; ".join(f"{s}: {', '.join(f)}" for s, f in signals.items())
                + " |"
                for case, signals in cost["flagged"].items()
            ]
    out += [
        "",
        "Read by hand on 2026-12-29: in the missing-total cases the expected answer has no total "
        "either, so the flag asks a person to look at a record that has none. "
        "`bank_statement_02_mxn` is a false alarm: the statement writes its period with Spanish "
        "month names, and only English ones are read. The `invoice_02` fixture lost a line "
        "item, which is a real error.",
        "",
        "## Known gaps, not seen in these cases",
        "",
        "Right records that still go to review: a statement period that prints the year once "
        "(`March 1 - March 31, 2024`), dates such as `March 15,2024`, `15MAR2024` and `20240315`, "
        "a tax printed as two parts, amounts such as `1,23,456` and `RM12.50`, an identifier "
        "that is masked in print or whose separators the model dropped or changed, a purchase order without "
        "prices, line totals that miss the subtotal by more than 0.02 through rounding, and an "
        "invoice with shipping but no subtotal.",
        "",
        "Wrong records that still pass: a day and month swapped in an all-number date, 1.25 "
        "read from a printed `1,250`, and `1234` read from two columns `12 34`. When the vision "
        "path returns no raw text, the text searched is the model's own answer, so almost every "
        "value passes.",
    ]
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--write", action="store_true", help=f"save to {RESULT.relative_to(REPO)}")
    args = parser.parse_args()
    text = report()
    print(text, end="")
    if args.write:
        RESULT.parent.mkdir(parents=True, exist_ok=True)
        RESULT.write_text(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
