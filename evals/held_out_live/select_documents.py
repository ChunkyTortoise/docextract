"""Pick the held-out documents by a fixed rule and write documents.json.

The rule was written before any document was opened and before any model call:

1. VRDU ad-buy forms: a PDF is a candidate when the data set's own OCR of page 1 has an invoice
   number or invoice date label (INVOICE_LABEL). CORD v2: every receipt of the test split is one.
2. Candidates are ordered by sha256 of SALT plus the document id. The first PER_SET of each set
   are used.
3. A document is skipped only when a person or agent looking at the page, with no model output
   for it, finds that it is not an invoice or receipt, or that its total cannot be read by eye.
   The skip and its reason go into SKIPPED and the next one in order takes the place.
   After the plan is pushed nothing is skipped or replaced.

    python evals/held_out_live/select_documents.py
    python evals/held_out_live/select_documents.py --second

--second takes the next PER_SET of each set in the same order, for evals/held_out_second.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
SALT = "docextract-held-out-2026-12-29:"
PER_SET = 15
START = 0
INVOICE_LABEL = re.compile(r"\binvoice\s*(#|no\b|num\b|number\b|date\b)", re.IGNORECASE)
SKIPPED: dict[str, str] = {}

VRDU_COMMIT = "04a4df7ac5cc694e51c48115c03fe428f0e240cc"
VRDU_LABELS_SHA256 = "5fbf579a023e1068433f3115006da109145307cdd3e1b64346b92c959384ef36"
VRDU_PDFS = (
    "https://raw.githubusercontent.com/google-research-datasets/vrdu/"
    f"{VRDU_COMMIT}/ad-buy-form/main/pdfs/"
)
CORD_REVISION = "7f0115a4b758a71d6473b8d085751692da2fef98"
CORD_TEST_SHA256 = "51c65f1788faff392abe2a0b55b023eb23e9be551c509138eaa3a832514224e7"


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def ordered(ids: list[str]) -> list[str]:
    """Skipped ids stay out; the rest come in salted hash order."""
    kept = [i for i in ids if i not in SKIPPED]
    return sorted(kept, key=lambda i: sha256((SALT + i).encode()))


def checked(path: Path, expected: str) -> bytes:
    content = path.read_bytes()
    if sha256(content) != expected:
        raise SystemExit(f"{path.name}: sha256 does not match the pinned file")
    return content


def pick_vrdu() -> tuple[list[dict[str, Any]], int]:
    content = checked(DATA / "vrdu" / "dataset.jsonl.gz", VRDU_LABELS_SHA256)
    candidates = {}
    for line in gzip.decompress(content).splitlines():
        row = json.loads(line)
        start, end = row["ocr"]["pages"][0]["segment"]
        if INVOICE_LABEL.search(row["ocr"]["text"][start:end]):
            candidates["vrdu-" + row["filename"].removesuffix(".pdf")] = row
    picked = []
    for doc_id in ordered(list(candidates))[START : START + PER_SET]:
        row = candidates[doc_id]
        path = DATA / "docs" / f"{doc_id}.pdf"
        if not path.exists():
            with urllib.request.urlopen(VRDU_PDFS + row["filename"], timeout=60) as response:
                path.write_bytes(response.read())
        (DATA / "labels" / f"{doc_id}.json").write_text(json.dumps(row["annotations"], indent=1))
        picked.append(
            {
                "id": doc_id,
                "source": "vrdu-ad-buy",
                "file": path.name,
                "sha256": sha256(path.read_bytes()),
                "pages": len(row["ocr"]["pages"]),
            }
        )
    return picked, len(candidates)


def pick_cord() -> tuple[list[dict[str, Any]], int]:
    import pyarrow.parquet as pq

    source = DATA / "cord" / "test.parquet"
    checked(source, CORD_TEST_SHA256)
    rows = pq.read_table(source).to_pylist()
    by_id = {f"cord-v2-test-{index:03d}": row for index, row in enumerate(rows)}
    picked = []
    for doc_id in ordered(list(by_id))[START : START + PER_SET]:
        image = by_id[doc_id]["image"]["bytes"]
        suffix = "png" if image.startswith(b"\x89PNG") else "jpg"
        path = DATA / "docs" / f"{doc_id}.{suffix}"
        path.write_bytes(image)
        (DATA / "labels" / f"{doc_id}.json").write_text(by_id[doc_id]["ground_truth"])
        picked.append(
            {
                "id": doc_id,
                "source": "cord-v2-test",
                "file": path.name,
                "sha256": sha256(image),
                "pages": 1,
            }
        )
    return picked, len(by_id)


def main() -> None:
    global HERE, DATA, START
    if sys.argv[1:] == ["--second"]:
        HERE = HERE.parent / "held_out_second"
        DATA, START = HERE / "data", PER_SET
    for name in ("docs", "labels"):
        (DATA / name).mkdir(parents=True, exist_ok=True)
    vrdu, vrdu_candidates = pick_vrdu()
    cord, cord_candidates = pick_cord()
    manifest = {
        "salt": SALT,
        "per_set": PER_SET,
        **({"start": START} if START else {}),
        "invoice_label": INVOICE_LABEL.pattern,
        "skipped": SKIPPED,
        "sources": {
            "vrdu-ad-buy": {
                "url": "https://github.com/google-research-datasets/vrdu",
                "commit": VRDU_COMMIT,
                "labels_sha256": VRDU_LABELS_SHA256,
                "license": "CC BY 4.0",
                "license_url": "https://research.google/blog/advances-in-document-understanding/",
                "candidates": vrdu_candidates,
            },
            "cord-v2-test": {
                "url": "https://huggingface.co/datasets/naver-clova-ix/cord-v2",
                "revision": CORD_REVISION,
                "file_sha256": CORD_TEST_SHA256,
                "license": "CC BY 4.0",
                "license_url": "https://github.com/clovaai/cord",
                "candidates": cord_candidates,
            },
        },
        "documents": vrdu + cord,
    }
    (HERE / "documents.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"{len(vrdu)} of {vrdu_candidates} VRDU, {len(cord)} of {cord_candidates} CORD")


if __name__ == "__main__":
    main()
