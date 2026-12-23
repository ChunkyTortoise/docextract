"""Check every stored prediction against the production schema for its document type.

The offline replay (`scripts/eval_offline_replay.py`) scores values with the standard
library only, so it cannot load the Pydantic schemas. This script does that half and needs
the project's dependencies. It makes no network call.

A prediction that fails and is not named in KNOWN_FAILURES exits 1. So does a named failure
that starts to pass, which keeps the list from going stale.

Run: python scripts/eval_schema_replay.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from app.schemas.document_types import DOCUMENT_TYPE_MAP  # noqa: E402
from app.services.response_validator import validate_extraction  # noqa: E402

DATASET = REPO / "autoresearch" / "eval_dataset_72.json"
FIXTURE_DIR = REPO / "autoresearch" / "golden_responses"
MIN_CASES = 28

# The stored predictions are evidence, so a failing one is named here and never edited to pass.
KNOWN_FAILURES = {"invoice_02": "currency is EURO, which is not a CurrencyCode value"}


def check_fixtures() -> list[dict]:
    rows = []
    for case in json.loads(DATASET.read_text()):
        path = FIXTURE_DIR / f"{case['id']}.json"
        if not path.exists():
            continue
        if case["doc_type"] not in DOCUMENT_TYPE_MAP:
            raise ValueError(f"{case['id']}: no schema for document type {case['doc_type']}")
        parsed = json.loads(path.read_text()).get("parsed_extraction")
        if parsed:
            outcome = validate_extraction(parsed, case["doc_type"])
            valid, errors = outcome.schema_valid, outcome.validation_errors
        else:
            # Every schema field is optional, so an empty prediction would validate.
            valid, errors = False, ["parsed_extraction is missing or empty"]
        rows.append({"id": case["id"], "schema_valid": valid, "errors": errors})
    return rows


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    rows = check_fixtures()
    failed = {r["id"]: r["errors"] for r in rows if not r["schema_valid"]}
    print(f"schema_valid: {len(rows) - len(failed)} of {len(rows)}")
    for case_id, errors in failed.items():
        label = "known failure" if case_id in KNOWN_FAILURES else "NEW FAILURE"
        print(f"  {label}: {case_id}: {'; '.join(errors)}")

    problems = []
    if len(rows) < MIN_CASES:
        problems.append(f"only {len(rows)} stored predictions found, expected {MIN_CASES}")
    if new := sorted(set(failed) - set(KNOWN_FAILURES)):
        problems.append(f"new schema failures: {', '.join(new)}")
    if stale := sorted(set(KNOWN_FAILURES) - set(failed)):
        problems.append(f"listed as known failures but not failing: {', '.join(stale)}")
    for problem in problems:
        print(f"FAIL: {problem}")
    if not problems:
        print("PASS: no schema failure beyond the known list")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
