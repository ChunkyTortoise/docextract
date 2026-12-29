"""Read five made-up invoice and order pairs from PDF with one model, under a hard spend cap.

Paid. The PDFs are generated here from examples/invoice_po/cases.json, read by the same code as
scripts/compare_invoice_po.py, and compared. Every request and raw response is saved with its
request id. Run one document first as a cost check, with the same ledger.

    python scripts/check_invoice_po_pdfs.py --limit-documents 1 --output-dir RUN/check --ledger RUN/ledger.json
    python scripts/check_invoice_po_pdfs.py --output-dir RUN/full --ledger RUN/ledger.json

Exit codes: 0 all correct, 1 something was wrong or failed, 2 could not start, 3 stopped by the cap.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient  # noqa: E402
from fpdf import FPDF  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from app.config import settings  # noqa: E402
from app.schemas.document_types import InvoiceSchema, PurchaseOrderSchema  # noqa: E402
from app.services import claude_extractor  # noqa: E402
from app.services.invoice_matcher import compare  # noqa: E402
from app.services.model_router import reset_shared_routers  # noqa: E402
from app.services.prompt_config import prompt_fingerprint  # noqa: E402
from scripts.compare_invoice_po import _extract_pdf  # noqa: E402
from scripts.recorded_run import MODEL, _write, git_state  # noqa: E402
from scripts.spend_guard import SpendGuard  # noqa: E402

CASES_FILE = REPO / "examples" / "invoice_po" / "cases.json"
APPROVED_MAX_USD = Decimal("1.00")  # the cost check and the full run together
PAIR_IDS = ("clean", "price", "quantity_over", "extra_charge", "size")
CUSTOMER = "Example Trading Co"
# Per document type: key in a case, file stem, title, number and date fields, number prefix.
KINDS = {
    "invoice": ("invoice", "invoice", "Invoice", "invoice_number", "invoice_date", "INV"),
    "purchase_order": ("order", "order", "Purchase order", "po_number", "order_date", "PO"),
}
SCHEMAS: dict[str, type[BaseModel]] = {
    "invoice": InvoiceSchema,
    "purchase_order": PurchaseOrderSchema,
}
COLUMNS = (
    ("Item code", 24),
    ("Description", 82),
    ("Quantity", 22),
    ("Unit price", 30),
    ("Amount", 30),
)


@dataclass(frozen=True)
class Document:
    """One PDF to make. *fields* holds what is printed, under the schema's field names."""

    name: str  # file stem: it must not name the case
    case_id: str
    doc_type: str
    fields: dict[str, Any]

    @property
    def title(self) -> str:
        return KINDS[self.doc_type][2]

    @property
    def number_field(self) -> str:
        return KINDS[self.doc_type][3]

    @property
    def date_field(self) -> str:
        return KINDS[self.doc_type][4]

    @property
    def number(self) -> str:
        return self.fields[self.number_field]


def build_documents(cases: list[dict[str, Any]]) -> list[Document]:
    """The invoice and then the order of each pair, with made-up numbers and dates added."""
    by_id = {case["id"]: case for case in cases}
    documents = []
    for pair, case_id in enumerate(PAIR_IDS, start=1):
        for doc_type, (key, stem, _, number_field, date_field, prefix) in KINDS.items():
            source = by_id[case_id][key]
            day = 10 + pair if doc_type == "invoice" else pair
            subtotal = sum(Decimal(str(item["total"])) for item in source["line_items"])
            fields = {
                number_field: f"{prefix}-{4100 + 17 * pair}",
                date_field: f"2026-11-{day:02d}",
                "vendor_name": source["vendor_name"],
                "customer_name": CUSTOMER,
                "currency": source["currency"],
                "line_items": source["line_items"],
                "subtotal": float(subtotal),
                "total_amount": source["total_amount"],
            }
            documents.append(Document(f"{stem}-{pair:02d}", case_id, doc_type, fields))
    return documents


def money(value: float) -> str:
    return f"{Decimal(str(value)):,.2f}"


def number(value: float) -> str:
    return f"{Decimal(str(value)).normalize():f}"


def render_pdf(document: Document) -> bytes:
    fields = document.fields
    pdf = FPDF(format="A4")
    pdf.add_page()

    def line(text: str, size: int = 10) -> None:
        pdf.set_font("Helvetica", size=size)
        pdf.cell(0, 7, text, new_x="LMARGIN", new_y="NEXT")

    line(document.title, 18)
    line(f"{document.title} number: {document.number}")
    line(f"Date: {fields[document.date_field]}")
    line(f"Supplier: {fields['vendor_name']}")
    line(f"Customer: {fields['customer_name']}")
    line(f"Currency: {fields['currency']}")
    pdf.ln(3)
    widths = tuple(width for _, width in COLUMNS)
    with pdf.table(col_widths=widths, width=sum(widths), line_height=7) as table:
        table.row([heading for heading, _ in COLUMNS])
        for item in fields["line_items"]:
            table.row(
                [
                    item["sku"],
                    item["description"],
                    number(item["quantity"]),
                    money(item["unit_price"]),
                    money(item["total"]),
                ]
            )
    pdf.ln(3)
    line(f"Subtotal: {money(fields['subtotal'])}")
    line(f"Total: {money(fields['total_amount'])}")
    return bytes(pdf.output())


def _same(printed: Any, read: Any) -> bool:
    if isinstance(printed, str):
        return isinstance(read, str) and read.strip() == printed
    return isinstance(read, int | float) and Decimal(str(read)) == Decimal(str(printed))


def field_misses(document: Document, data: dict[str, Any]) -> list[dict[str, Any]]:
    """Every header and line value that was read differently from what was printed.

    Lines are paired by item code first and then by position, so one dropped or reordered line
    does not make every later line look wrong.
    """
    misses: list[dict[str, Any]] = []

    def check(field: str, printed: Any, read: Any) -> None:
        if not _same(printed, read):
            misses.append(
                {"document": document.name, "field": field, "printed": printed, "read": read}
            )

    for field in (
        document.number_field,
        document.date_field,
        "vendor_name",
        "currency",
        "subtotal",
        "total_amount",
    ):
        check(field, document.fields[field], data.get(field))

    printed_lines = document.fields["line_items"]
    unused = dict(enumerate(data.get("line_items") or []))
    paired: dict[int, dict[str, Any]] = {}
    for i, item in enumerate(printed_lines):
        same_code = [j for j, read in unused.items() if _same(item["sku"], read.get("sku"))]
        if same_code:
            paired[i] = unused.pop(i if i in same_code else same_code[0])
    for i in range(len(printed_lines)):
        if i not in paired and i in unused:
            paired[i] = unused.pop(i)
    for i, item in enumerate(printed_lines):
        if i not in paired:
            misses.append(
                {
                    "document": document.name,
                    "field": f"line_items[{i}]",
                    "printed": item,
                    "read": None,
                }
            )
            continue
        for field in ("sku", "description", "quantity", "unit_price", "total"):
            check(f"line_items[{i}].{field}", item[field], paired[i].get(field))
    for read in unused.values():
        misses.append(
            {"document": document.name, "field": "line_items[extra]", "printed": None, "read": read}
        )
    return misses


async def read_document(document: Document, path: Path, guard: SpendGuard) -> dict[str, Any]:
    """One attempt at one PDF. A failure is recorded, never raised."""
    reset_shared_routers()  # an earlier failure must not skip this document
    guard.case_id = document.name
    first_call = len(guard.calls)
    data: dict[str, Any] | None = None
    warnings: list[str] = []
    error = None
    try:
        data, warnings = await _extract_pdf(path, document.doc_type)
        SCHEMAS[document.doc_type].model_validate(data)
    except Exception as exc:
        # Instructor's own message repeats every raw answer; its cause is the short reason.
        cause = exc.__cause__ if getattr(exc, "failed_attempts", None) else exc
        error = f"{type(cause).__name__}: {cause}".replace(settings.anthropic_api_key, "[key]")
    # The correction pass swallows a refused call, so ask the guard, not the result.
    if guard.stopped:
        error = f"RunStopped: {guard.stopped}"
    calls = guard.calls[first_call:]
    return {
        "name": document.name,
        "error": error,
        "warnings": warnings,
        "data": data,
        "misses": [] if error or data is None else field_misses(document, data),
        "raw_files": [f"raw/{call['call']:04d}.json" for call in calls],
        "request_ids": [call["request_id"] for call in calls if call["request_id"]],
    }


def judge_pair(case: dict[str, Any], reads: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compare what was read with what the case expects. *reads* is keyed by document type."""
    expected = case["expected"]
    pair: dict[str, Any] = {
        "id": case["id"],
        "status": "not run",
        "expected": expected,
        "actual": None,
        "reasons": [],
        "documents": {KINDS[doc_type][0]: read for doc_type, read in reads.items()},
    }
    for read in reads.values():
        if read["error"]:
            pair["reasons"].append(f"{read['name']}: {read['error']}")
        pair["reasons"] += read["warnings"]
    if len(reads) < len(KINDS):
        if pair["reasons"]:
            pair["status"] = "not correct"
        return pair
    pair["status"] = "not correct"
    if any(read["error"] for read in reads.values()):
        return pair

    result = compare(
        InvoiceSchema.model_validate(reads["invoice"]["data"]),
        PurchaseOrderSchema.model_validate(reads["purchase_order"]["data"]),
    )
    actual = {
        "statuses": [line.status.value for line in result.lines],
        "extra_billed": str(result.extra_billed),
        "needs_review": result.needs_review,
        "warnings": result.warnings,
    }
    pair["actual"] = actual
    for key in ("statuses", "extra_billed", "needs_review"):
        if actual[key] != expected[key]:
            pair["reasons"].append(f"{key}: expected {expected[key]}, got {actual[key]}")
    wanted = expected["warning_contains"]
    if wanted is None:
        pair["reasons"] += result.warnings
    elif not any(wanted in warning for warning in result.warnings):
        pair["reasons"].append(f"no warning contains {wanted!r}")
    if not pair["reasons"]:
        pair["status"] = "correct"
    return pair


def _counted(guard: SpendGuard) -> Decimal:
    if not guard.ledger.exists():
        return guard.counted
    return Decimal(json.loads(guard.ledger.read_text())["counted_usd"])


async def _run(
    output: Path,
    guard: SpendGuard,
    state: dict[str, Any],
    cases: list[dict[str, Any]],
    documents: list[Document],
    limit: int | None,
) -> int:
    by_id = {case["id"]: case for case in cases}
    to_read = {document.name for document in documents[:limit]}
    counted_before = guard.counted
    pairs = [judge_pair(by_id[case_id], {}) for case_id in PAIR_IDS]

    def report() -> dict[str, Any]:
        after = _counted(guard)
        return {
            "date": datetime.now(UTC).isoformat(),
            "commit": state["commit"],
            "dirty": state["dirty"],
            "model": guard.model,
            "prompt_fingerprint": prompt_fingerprint(),
            "limit_documents": limit,
            "stopped": guard.stopped,
            "correct": sum(pair["status"] == "correct" for pair in pairs),
            "of": len(pairs),
            "misses": [
                miss
                for pair in pairs
                for read in pair["documents"].values()
                for miss in read["misses"]
            ],
            "cost": {
                "max_usd": str(guard.max_usd),
                "counted_usd_before": str(counted_before),
                "counted_usd_after": str(after),
                "this_run_usd": str(after - counted_before),
                "calls": len(guard.calls),
                "calls_without_usage": sum(c["measured_usd"] is None for c in guard.calls),
            },
            "pairs": pairs,
        }

    def metered_client(**kwargs: Any) -> AsyncAnthropic:
        return AsyncAnthropic(
            http_client=DefaultAsyncHttpxClient(event_hooks=guard.hooks), **kwargs
        )

    models, client_class = settings.extraction_models, claude_extractor.AsyncAnthropic
    settings.extraction_models = [MODEL]  # no fallback, or the results would mix models
    claude_extractor.AsyncAnthropic = metered_client  # type: ignore[assignment,misc]
    try:
        for index, case_id in enumerate(PAIR_IDS):
            reads: dict[str, dict[str, Any]] = {}
            for document in documents[2 * index : 2 * index + 2]:
                if guard.stopped or document.name not in to_read:
                    break
                read = await read_document(document, output / f"{document.name}.pdf", guard)
                reads[document.doc_type] = read
                _write(output / "read" / f"{document.name}.json", read)
                print(f"{document.name}: {read['error'] or 'read'}")
            if not reads:
                break
            pairs[index] = judge_pair(by_id[case_id], reads)
            _write(output / "report.json", report())
    finally:
        settings.extraction_models = models
        claude_extractor.AsyncAnthropic = client_class  # type: ignore[misc]

    final = report()
    _write(output / "report.json", final)
    for pair in pairs:
        print(f"{pair['id']:<14} {pair['status']}")
        for reason in pair["reasons"]:
            print(f"    {reason}")
    print(f"{final['correct']} of {final['of']} pairs correct, {len(final['misses'])} field misses")
    print(
        f"cost: {final['cost']['this_run_usd']} USD this run, "
        f"{final['cost']['counted_usd_after']} of {guard.max_usd} USD counted against the cap"
    )
    if guard.stopped:
        print(f"STOPPED: {guard.stopped}")
        return 3
    # Pairs still "not run" here were left out by --limit-documents.
    wrong = any(pair["status"] == "not correct" for pair in pairs)
    return 1 if wrong or final["misses"] else 0


def _usd(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"{text!r} is not an amount") from None
    if not value.is_finite() or not 0 < value <= APPROVED_MAX_USD:
        raise argparse.ArgumentTypeError(
            f"must be above 0 and at most {APPROVED_MAX_USD}, the approved cap"
        )
    return value


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", type=Path, required=True, help="new or empty directory")
    parser.add_argument("--ledger", type=Path, required=True, help="same file for every run")
    parser.add_argument("--max-usd", type=_usd, default=APPROVED_MAX_USD)
    parser.add_argument("--limit-documents", type=_positive, help="read only the first N")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except SystemExit as exc:  # argparse has printed the reason
        return int(exc.code or 0)
    output: Path = args.output_dir
    try:
        if not settings.anthropic_api_key:
            raise ValueError("ANTHROPIC_API_KEY is not set")
        if output.exists() and (not output.is_dir() or any(output.iterdir())):
            raise ValueError(f"{output} is in use: give a new or empty directory")
        state = git_state()
        cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
        documents = build_documents(cases)
        args.ledger.parent.mkdir(parents=True, exist_ok=True)
        lock = args.ledger.with_suffix(".lock").open("w")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # two runs must not share one budget
        guard = SpendGuard(MODEL, args.max_usd, args.ledger, output / "raw")
        (output / "raw").mkdir(parents=True)
        (output / "read").mkdir()
        for document in documents:
            (output / f"{document.name}.pdf").write_bytes(render_pdf(document))
    except (
        ValueError,
        KeyError,
        TypeError,
        ArithmeticError,
        OSError,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"error: could not start: {exc}", file=sys.stderr)
        return 2
    with lock:
        return asyncio.run(_run(output, guard, state, cases, documents, args.limit_documents))


if __name__ == "__main__":
    raise SystemExit(main())
