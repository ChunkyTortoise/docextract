"""Numbers on the results page that `score` does not print. Written after the run.

It reads only committed files, and it changes no score: results.json stays as planned.

    python docs/evidence/2026-12-29-held-out/explain.py
"""

import json
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEY = HERE.parents[2] / "evals" / "held_out_live" / "answer_key.json"
# In the text of three PDFs, but cut off on the visible page, so the key does not list it.
VENDOR = "Sinclair Broadcast Group Inc c/o WXLV"


def text_read(row: dict) -> str:
    """The document text the app sent with its first request."""
    call = json.loads((HERE / row["calls"][0]["file"]).read_text())
    content = call["request_body"]["messages"][0]["content"]
    text = content if isinstance(content, str) else "".join(p.get("text", "") for p in content)
    return text.partition("(first 2000 chars):\n")[2].rpartition("\n\nRespond with JSON")[0]


def explain() -> dict:
    run = json.loads((HERE / "run.json").read_text())
    two = json.loads((HERE / "results.json").read_text())["two_pass"]
    key = json.loads(KEY.read_text())["documents"]
    rows, detail, fields = run["two_pass"], two["documents_detail"], two["per_field"].values()
    right = {i for i, scores in detail.items() if all(scores.values())}
    review = {r["id"] for r in rows if r["needs_review"]}
    letters = {
        r["id"]: sum(c.isalnum() for c in text_read(r))
        for r in rows
        if key[r["id"]]["doc_type"] == "receipt"
    }
    vendor = [r["id"] for r in rows if r["extracted_data"].get("vendor_name") == VENDOR]
    with_vendor = {i: {**s, "vendor_name": True} if i in vendor else s for i, s in detail.items()}
    calls = [c for r in rows for c in r["calls"]]
    return {
        "printed_fields_right": [
            sum(f["printed_right"] for f in fields),
            sum(f["printed_of"] for f in fields),
        ],
        "if_the_vendor_name_in_the_pdf_text_counts": {
            "documents": vendor,
            "fields_right": sum(sum(s.values()) for s in with_vendor.values()),
            "documents_fully_right": sum(all(s.values()) for s in with_vendor.values()),
        },
        "wrong_documents": len(rows) - len(right),
        "wrong_and_sent_to_review": len(review - right),
        "right_and_sent_to_review": len(review & right),
        "invoices_cut_at_8000_characters": [
            r["id"] for r in rows if "Only the first 8,000" in (r["review_reason"] or "")
        ],
        "receipt_letters_and_digits_read": letters,
        "receipts_with_no_text": sum(n == 0 for n in letters.values()),
        "receipts_under_100": sum(n < 100 for n in letters.values()),
        "fields_lost_to_unknown_type": sum(len(detail[i]) for i in two["wrong_type"]),
        "calls": Counter(c["operation"] for c in calls),
        "documents_with_a_second_extraction_call": [
            r["id"] for r in rows if sum(c["operation"] == "extract" for c in r["calls"]) > 1
        ],
        "corrections_partly_refused_by_the_app": sum(
            "the first extraction was kept for" in (r["review_reason"] or "") for r in rows
        ),
        "misses": {
            r["id"]: {
                "read": {
                    f: [i.get("total") for i in r["extracted_data"].get("items") or []]
                    if f == "item_totals"
                    else r["extracted_data"].get(f)
                    for f, ok in detail[r["id"]].items()
                    if not ok
                },
                "expected": {
                    f: key[r["id"]]["fields"][f] for f, ok in detail[r["id"]].items() if not ok
                },
            }
            for r in rows
            if r["id"] not in right
        },
    }


if __name__ == "__main__":
    print(json.dumps(explain(), indent=1, ensure_ascii=False))
