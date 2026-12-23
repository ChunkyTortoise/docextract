#!/usr/bin/env python3
"""Compare one supplier invoice with its purchase order and write the differences as CSV.

    python scripts/compare_invoice_po.py invoice.json purchase_order.json --out result.csv

Each input is extracted JSON (no API key needed) or a PDF. A PDF is sent to the configured
model provider for extraction, so it needs ANTHROPIC_API_KEY and costs money.

Exit codes: 0 everything agreed, 1 something needs a person, 2 an input could not be used.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TypeVar

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import BaseModel, ValidationError  # noqa: E402

from app.schemas.document_types import InvoiceSchema, PurchaseOrderSchema  # noqa: E402
from app.services.invoice_matcher import compare, to_csv  # noqa: E402

LOW_CONFIDENCE = 0.8
SchemaT = TypeVar("SchemaT", bound=BaseModel)


class InputError(Exception):
    pass


async def _extract_pdf(path: Path, doc_type: str) -> tuple[dict, list[str]]:
    from app.services.claude_extractor import extract, prompt_config
    from app.services.ingestion import ingest

    content = await ingest(path.read_bytes(), "application/pdf", path.name)
    if not content.text.strip():
        raise InputError(f"{path.name}: no text could be read")
    result = await extract(content.text, doc_type)
    warnings = []
    if len(content.text) > prompt_config.params.extract_text_limit:
        warnings.append(f"{path.name} is too long to read in full, so lines may be missing")
    if not result.schema_valid or result.confidence < LOW_CONFIDENCE:
        warnings.append(f"{path.name} was read with low confidence ({result.confidence:.2f})")
    return result.data, warnings


def load(path: Path, doc_type: str, schema: type[SchemaT]) -> tuple[SchemaT, list[str]]:
    label = doc_type.replace("_", " ")
    warnings: list[str] = []
    try:
        if path.suffix.lower() == ".pdf":
            data, warnings = asyncio.run(_extract_pdf(path, doc_type))
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            other = "invoice_number" if doc_type == "purchase_order" else "po_number"
            own = "po_number" if doc_type == "purchase_order" else "invoice_number"
            if isinstance(data, dict) and other in data and own not in data:
                raise InputError(
                    f"{path.name} does not look like the {label}. "
                    "Give the invoice first, then the purchase order."
                )
        return schema.model_validate(data), warnings
    except (OSError, ValueError, ValidationError) as exc:
        raise InputError(f"{path.name}: could not be read as the {label}: {exc}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare a supplier invoice with its order.")
    parser.add_argument("invoice", type=Path, help="invoice, .json or .pdf")
    parser.add_argument("order", type=Path, help="purchase order, .json or .pdf")
    parser.add_argument("--out", type=Path, help="CSV file to write (default: print it)")
    parser.add_argument(
        "--price-tolerance", default="0", help="ignore unit price differences up to this amount"
    )
    args = parser.parse_args()

    try:
        invoice, warnings = load(args.invoice, "invoice", InvoiceSchema)
        order, order_warnings = load(args.order, "purchase_order", PurchaseOrderSchema)
        result = compare(invoice, order, price_tolerance=Decimal(args.price_tolerance))
    except (InputError, ValueError, InvalidOperation) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    result.warnings[:0] = warnings + order_warnings

    text = to_csv(result)
    if args.out:
        # The byte order mark makes Excel read accented supplier names correctly.
        args.out.write_text(text, encoding="utf-8-sig", newline="")
    else:
        print(text)
    for status, count in Counter(line.status.value for line in result.lines).items():
        print(f"{count:>4}  {status}")
    for warning in result.warnings:
        print(f"   !  {warning}")
    print(
        f"Billed above the order: {result.extra_billed} (lines marked 'check by hand' not counted)"
    )
    return 1 if result.needs_review else 0


if __name__ == "__main__":
    raise SystemExit(main())
