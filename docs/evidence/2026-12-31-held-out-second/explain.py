"""Numbers on the results page that `score` does not print. Written after the run.

The counts are those of the first run's explain.py, pointed at this run's committed files. It
changes no score: results.json stays as planned.

    python docs/evidence/2026-12-31-held-out-second/explain.py
"""

import json
import runpy
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
# Accepted by a ruling in the plan, which asks for the score without it.
CLIPPED_VENDOR = "Sinclair Broadcast Group Inc c/o WVAH"

# Answers that join two names the key lists apart. Picked by reading the answers, after the run.
JOINED_NAMES = {
    "vrdu-7e00d875-a0c3-6dc1-c2df-8f924a0a159a": ("vendor_name",),
    "vrdu-5d8e8c4f-86fb-51d0-c6f1-adee002055d8": ("vendor_name",),
    "vrdu-d112d83b-a0ab-724f-3fab-6fecff30358d": ("vendor_name",),
    "vrdu-35805840-c73f-51f1-b177-153bea46e4fd": ("vendor_name", "customer_name"),
}


def explain() -> dict:
    first = runpy.run_path(str(REPO / "docs/evidence/2026-12-29-held-out/explain.py"))["explain"]
    first.__globals__.update(
        HERE=HERE, KEY=REPO / "evals/held_out_second/answer_key.json", VENDOR=CLIPPED_VENDOR
    )
    found = first()
    del found["if_the_vendor_name_in_the_pdf_text_counts"]
    del found["invoices_cut_at_8000_characters"]

    rows = json.loads((HERE / "run.json").read_text())["two_pass"]
    detail = json.loads((HERE / "results.json").read_text())["two_pass"]["documents_detail"]
    clipped = [r["id"] for r in rows if r["extracted_data"].get("vendor_name") == CLIPPED_VENDOR]
    strict = {i: {**s, "vendor_name": False} if i in clipped else s for i, s in detail.items()}
    found["without_the_clipped_vendor_name"] = {
        "documents": clipped,
        "fields_right": sum(sum(s.values()) for s in strict.values()),
        "documents_fully_right": sum(all(s.values()) for s in strict.values()),
    }
    joined = [(i, f) for i, fields in JOINED_NAMES.items() for f in fields]
    assert not any(detail[i][f] for i, f in joined)
    loose = {i: {**s, **dict.fromkeys(JOINED_NAMES.get(i, ()), True)} for i, s in detail.items()}
    found["documents_if_joined_names_counted"] = sum(all(s.values()) for s in loose.values())
    for kind in ("vrdu", "cord"):
        scores = [s for i, s in detail.items() if i.startswith(kind)]
        found[f"{kind}_documents_and_fields_right"] = [
            sum(all(s.values()) for s in scores),
            sum(sum(s.values()) for s in scores),
        ]
    return found


if __name__ == "__main__":
    print(json.dumps(explain(), indent=1, ensure_ascii=False))
