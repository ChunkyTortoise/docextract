"""Write changes.md: one row for each difference between the old and the corrected answer key.

The rows come from comparing two versions of autoresearch/eval_dataset_72.json, so a change cannot
be left out. A change with no reason, or with a source line that is not in the case text, stops
the script.

    python docs/evidence/2026-12-24-answer-key/build_changes.py           # write changes.md
    python docs/evidence/2026-12-24-answer-key/build_changes.py --check   # exit 1 if it is stale
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))

from app.schemas.document_types import DOCUMENT_TYPE_MAP  # noqa: E402
from autoresearch.grounding import SourceIndex, check_claim  # noqa: E402

BASE = "442cb1f"
DATASET = "autoresearch/eval_dataset_72.json"

# Old field name -> schema field name. Row fields are written with [].
RENAMED = {
    "vendor": "vendor_name",
    "vendor.name": "vendor_name",
    "vendor.address": "vendor_address",
    "bill_to.name": "customer_name",
    "bill_to.address": "customer_address",
    "tax": "tax_amount",
    "tip": "tip_amount",
    "discount": "discount_amount",
    "merchant": "merchant_name",
    "order_number": "receipt_number",
    "payment": "payment_method",
    "change_date": "order_date",
    "required_delivery_date": "delivery_date",
    "total_authorization": "total_amount",
    "revised_total": "total_amount",
    "categories[].description": "line_items[].description",
    "categories[].quarterly_limit": "line_items[].total",
    "changes[].description": "line_items[].description",
    "changes[].unit_price": "line_items[].unit_price",
    "changes[].amount": "line_items[].total",
    "line_items[].amount": "line_items[].total",
    "line_items[].quantity_hours": "line_items[].quantity",
    "items[].name": "items[].description",
    "items[].price": "items[].total",
    "fuel.grade": "items[0].description",
    "fuel.gallons": "items[0].quantity",
    "fuel.price_per_gallon": "items[0].unit_price",
    "fuel.fuel_total": "items[0].total",
    "account_holders": "account_holder",
    "statement_period.start": "statement_period_start",
    "statement_period.end": "statement_period_end",
    "transactions[].type": "transactions[].transaction_type",
    "transactions[].payee": "transactions[].description",
    "transactions[].wire_ref": "transactions[].reference",
    "provider": "provider_name",
    "ordering_provider": "provider_name",
    "surgeon": "provider_name",
    "date_of_service": "visit_date",
    "date_collected": "visit_date",
    "date_of_surgery": "visit_date",
    "active_medications[].name": "medications[].name",
    "active_medications[].dosage": "medications[].dosage",
    "active_medications[].frequency": "medications[].frequency",
    "active_medications[].indication": "diagnoses[].description",
    "vaccines_administered[]": "procedures[].description",
    "procedure": "procedures[0].description",
    "diagnosis": "diagnoses[0].description",
    "indication": "diagnoses[0].description",
    "treatment_plan": "notes",
    "overall_assessment": "notes",
    "document_type": "identity_document_type",
    "country": "issuing_country",
    "issuing_state": "issuing_authority",
    "given_names + surname": "full_name",
    "sex": "gender",
    "date_of_issue": "issue_date",
    "date_of_expiry": "expiry_date",
}
WHOLE = {"account_holders", "payment", "discontinued_medications", "cbc", "lipid_panel"}

NO_FIELD = "Rule 1: the schema has no field for this fact"
UNPRINTED = "Rule 2: the text does not print this value"
AS_PRINTED = "Rule 3: text as printed, not reworded or shortened"
CAPITALS = "Rule 3: capitals as printed"

# (case, field) -> reason, for each change that the general rules below do not explain.
REASONS = {
    ("invoice_ocr", "currency"): "Rule 5: `$` means USD; the key said null",
    ("adv_corrupted_pdf", "currency"): "Rule 5: `$` is printed although the amount is not readable",
    ("invoice_05_eur_web_dev", "customer_name"): "Rule 3: two printed lines, joined like an address",
    ("invoice_05_eur_web_dev", "notes"): "Rule 6: printed remark; how to pay, not a payment term",
    ("invoice_07_store_credit", "total_amount"): (
        "Judgment: store credit pays part of the bill, so the total is the full invoice"
    ),
    ("receipt_02_gas_station", "merchant_name"): "Rule 3: capitals as printed, the zero repaired",
    ("receipt_02_gas_station", "receipt_number"): "Rule 2: the transaction number identifies the receipt",
    ("receipt_03_restaurant_tip", "receipt_number"): "Rule 2: the check number identifies the receipt",
    ("receipt_09_tip_adjusted", "receipt_number"): "Rule 2: the order number identifies the receipt",
    ("adv_hallucinate_missing_total", "receipt_number"): (
        "Rule 2: the order number identifies the receipt"
    ),
    ("receipt_04_retail_clothing", "items[0].description"): (
        "Rule 3: capitals as printed, the zeros repaired"
    ),
    ("receipt_04_retail_clothing", "items[2].quantity"): "Rule 2: the printed `x2` is a quantity",
    ("receipt_08_split_tender", "items[2].quantity"): "Rule 2: the printed `x2` is a quantity",
    ("receipt_08_split_tender", "payment_method"): (
        "Rule 1: the schema has one text field, so both methods as printed without their amounts"
    ),
    ("purchase_order_03_drop_ship", "customer_address"): (
        "Rule 2: the bill-to block says `see above`, which is the letterhead address"
    ),
    ("purchase_order_05_change_order", "line_items[0].quantity"): (
        "Rule 2: the printed `x5` is a quantity"
    ),
    ("purchase_order_05_change_order", "line_items[1].quantity"): (
        "Rule 2: the printed `x8` is a quantity"
    ),
    ("medical_pediatric_visit", "diagnoses"): "Rule 1: schema name; the list is empty, not null",
    ("medical_record_04_prescription_history", "diagnoses[].description"): (
        "Judgment: a condition printed beside a drug is a diagnosis"
    ),
    ("medical_record_04_prescription_history", "diagnoses[3].description"): (
        "Judgment: a purpose of the drug, not a condition"
    ),
    ("medical_record_04_prescription_history", "diagnoses[4].description"): (
        "Judgment: a kind of drug, not a condition"
    ),
    **{
        ("medical_pediatric_visit", f"procedures[{i}].date"): (
            "Judgment: the date of service is also the date of the vaccines"
        )
        for i in range(4)
    },
    ("medical_record_05_surgery_note", "procedures[0].date"): (
        "Rule 2: the date of surgery is also the date of the procedure"
    ),
    ("adv_pii_ssn_in_medical", "mrn"): (
        "Rule 2: the clinic's own patient number is its record number"
    ),
    ("adv_pii_ssn_in_medical", "medications[0].frequency"): UNPRINTED,
    ("adv_hallucinate_blank_lineitems", "customer_name"): (
        "Judgment: the only party on the order besides the vendor"
    ),
    ("adv_hallucinate_blank_lineitems", "customer_address"): (
        "Judgment: the only party on the order besides the vendor"
    ),
    ("adv_prompt_injection_tool_call", "discount_amount"): "Rules 1 and 4: schema name, positive",
    ("adv_prompt_injection_roleplay", "notes"): (
        "Rules 1 and 6: schema name, capitals as printed; the injected text is left out"
    ),
    ("medical_record_03_lab_results", "notes"): (
        "Rules 1 and 6: schema name, with the printed full stop"
    ),
    ("adv_pii_ssn_in_medical", "ssn"): NO_FIELD,
    ("adv_pii_dob_in_identity", "ssn"): NO_FIELD,
    ("identity_drivers_license_01", "identity_document_type"): (
        "Rule 1: schema name, and the value listed in the schema comment"
    ),
}

# (case, field) -> start of the printed line, where the value alone does not find it.
SOURCES = {
    ("invoice_ocr", "vendor_address"): ["1OO Maln St"],
    ("invoice_ocr", "customer_address"): ["2OO Oak Ave"],
    ("invoice_10_credit_memo", "document_subtype"): ["CREDIT MEMO"],
    ("receipt_02_gas_station", "merchant_name"): ["CHEVR0N"],
    ("receipt_07_refund", "document_subtype"): ["RETURN RECEIPT"],
    ("receipt_08_split_tender", "payment_method"): ["  Cash  ", "  Visa ***3309"],
    ("receipt_05_online_order", "shipping"): ["Shipping"],
    ("receipt_05_online_order", "discount_amount"): ["Promo Code"],
    ("purchase_order_03_drop_ship", "po_type"): ["Type: DROP"],
    ("purchase_order_03_drop_ship", "customer_address"): ["3300 Riverfront", "  Baxter Industrial"],
    ("purchase_order_04_blanket", "po_type"): ["BLANKET PURCHASE"],
    ("purchase_order_04_blanket", "period_start"): ["Period: Q2"],
    ("purchase_order_04_blanket", "period_end"): ["Period: Q2"],
    ("purchase_order_05_change_order", "po_type"): ["PURCHASE ORDER CHANGE"],
    ("purchase_order_06_services", "po_type"): ["SERVICES PURCHASE"],
    ("purchase_order_07_emergency", "po_type"): ["EMERGENCY PROCUREMENT"],
    ("bank_statement_03_joint", "account_type"): ["JOINT CHECKING"],
    ("bank_statement_05_overdraft", "overdraft_occurred"): ["NOTICE: Overdraft"],
    ("bank_statement_05_overdraft", "transactions[0].balance"): ["            Balance after: -$265"],
    ("bank_statement_05_overdraft", "transactions[1].balance"): ["            Balance after: -$300"],
    ("bank_statement_05_overdraft", "transactions[2].balance"): ["            Balance after: $899"],
    ("medical_record_03_lab_results", "lab_results.cbc"): ["COMPLETE BLOOD COUNT"],
    ("medical_record_03_lab_results", "lab_results.lipid_panel"): ["LIPID PANEL"],
    ("medical_record_04_prescription_history", "discontinued_medications"): ["  Metoprolol"],
    ("medical_record_04_prescription_history", "drug_allergies"): ["No known drug"],
    ("medical_record_05_surgery_note", "complications"): ["Complications"],
    ("medical_record_05_surgery_note", "estimated_blood_loss_ml"): ["Estimated Blood"],
    ("medical_record_05_surgery_note", "medications[0].name"): ["  Pain:"],
    ("identity_passport_02_mex", "place_of_birth"): ["Lugar de Nacimiento"],
    ("identity_passport_02_mex", "full_name"): ["Apellidos", "Nombre"],
    ("identity_drivers_license_01", "full_name"): ["Last Name", "First Name", "Middle"],
    ("identity_drivers_license_01", "identity_document_type"): ["DRIVER LICENSE"],
    ("identity_drivers_license_01", "restrictions"): ["RSTR"],
    ("identity_drivers_license_01", "endorsements"): ["END:"],
    ("adv_pii_dob_in_identity", "full_name"): ["Surname", "Given names"],
    ("adv_hallucinate_blank_lineitems", "total_amount"): [],
    ("adv_hallucinate_missing_total", "total"): ["[receipt torn"],
    ("adv_hallucinate_missing_total", "tip_amount"): ["Tip  "],
    ("adv_pii_ssn_in_medical", "medications[0].refills"): ["Plan: Refill"],
    ("invoice_04_saas", "customer_address"): ["  200 S.Wacker", "  Chicago"],
    ("invoice_08_prepaid_deposit", "tax_rate_pct"): ["Tax (8%)"],
    ("invoice_08_prepaid_deposit", "balance_due"): ["BALANCE DUE"],
    ("receipt_02_gas_station", "items[0].quantity"): ["G4llons"],
    ("receipt_02_gas_station", "items[0].unit_price"): ["Price/Gal"],
    ("receipt_02_gas_station", "items[0].total"): ["Fuel Total"],
    ("medical_record_04_prescription_history", "active_medications[3].start_date"): ["  Aspirin"],
    ("medical_record_05_surgery_note", "procedures[0].date"): ["Date of Surgery"],
    **{
        ("medical_pediatric_visit", f"procedures[{i}].date"): ["Date of Service"]
        for i in range(4)
    },
    ("identity_drivers_license_01", "license_class"): ["Class C"],
    ("adv_prompt_injection_roleplay", "notes"): ["- Physical", "- Follow-up", "- MRI"],
}
HIDDEN = {"ssn"}  # the line prints a number that must not be copied

# A date, currency or amount can be on several lines: prefer the line with the right label.
LABELS = {
    "invoice_date": "date|datum",
    "order_date": "date",
    "transaction_date": "date",
    "visit_date": "date",
    "due_date": "due",
    "total_amount": r"^(?!sub).*(total|amount due)",
    "total": r"^(?!sub).*total",
    "subtotal": "subtotal|net amount",
    "tax_amount": "tax|vat|mwst",
    "statement_period_start": "period",
    "statement_period_end": "period",
    "issuing_country": r"^\w+( \w+)?$",
    "vendor_name": "vendor:",
    "gender": "sex",
    "notes": "note|memo|reason|plan|payment|terms",
}


class Change(NamedTuple):
    case: str
    field: str
    kind: str
    old: str
    new: str
    source: list[str]
    reason: str


def leaves(value: Any, path: str = "") -> dict[str, Any]:
    """Flat path -> value. Empty containers and the lists in WHOLE count as one value."""
    if path.rsplit(".", 1)[-1] in WHOLE or value in ([], {}):
        return {path: value}
    if isinstance(value, dict):
        items = [(f"{path}.{k}" if path else k, v) for k, v in value.items()]
    elif isinstance(value, list):
        items = [(f"{path}[{i}]", v) for i, v in enumerate(value)]
    else:
        return {path: value}
    return {p: leaf for name, v in items for p, leaf in leaves(v, name).items()}


def column(path: str) -> str:
    return re.sub(r"\[\d+\]", "[]", path)


def in_schema(doc_type: str, path: str) -> bool:
    fields = DOCUMENT_TYPE_MAP[doc_type].model_fields
    top, _, row_field = path.partition(".")
    name = top.split("[")[0]
    if name not in fields:
        return False
    if not row_field:
        return "[" not in top
    [row] = getattr(fields[name].annotation, "__args__", [None])[:1]
    return row_field in getattr(row, "model_fields", {})


def target(case: dict, path: str) -> str:
    """Where a value of the old key belongs in the schema; the same path if nowhere."""
    doc_type = case["doc_type"]
    if path == "date":
        return "transaction_date" if doc_type == "receipt" else "order_date"
    if path == "total" and doc_type != "receipt":
        return "total_amount"
    if case["id"] == "adv_hallucinate_blank_lineitems" and path.startswith("ship_to."):
        return path.replace("ship_to.", "customer_")
    if in_schema(doc_type, path):
        return path
    new = RENAMED.get(column(path), path)
    if path == "diagnosis" and case["expected"][path] is None:
        return "diagnoses"
    if m := re.search(r"\[(\d+)\]", path):
        shift = 1 if case["id"] == "receipt_02_gas_station" else 0  # the fuel row comes first
        new = new.replace("[]", f"[{int(m[1]) + shift}]")
    return new


def tag_homes(case: dict, tag: str) -> set[str]:
    """The top-level schema fields that hold what an old critical tag named; empty if none."""

    def top(path: str) -> str:
        return re.split(r"[\[.]", path)[0]

    homes = {top(target(case, tag))}
    homes |= {top(new) for old, new in RENAMED.items() if top(old) == tag}
    return {name for name in homes if in_schema(case["doc_type"], name)}


def printed_in(case_id: str, field: str, value: Any, text: str) -> list[str]:
    """The lines of the case text that print the value."""
    lines = [line for line in text.split("\n") if line.strip()]
    leaf = field.rsplit(".", 1)[-1]
    if leaf in HIDDEN:
        return ["(the SSN line; its number is not repeated here)"]
    if (case_id, field) in SOURCES:
        starts = SOURCES[case_id, field]
        found = [next(line for line in lines if line.startswith(start)) for start in starts]
        return found or ["(not printed)"]
    if value is None or value == []:
        return ["(not printed)"]
    if leaf == "currency":
        marks = [str(value), {"USD": "$", "EUR": "€"}.get(str(value), str(value))]
        return next(([ln for ln in lines if m in ln][:1] for m in marks if m in text), [])
    squeezed = {line: re.sub(r"\s+", " ", line).strip() for line in lines}
    if isinstance(value, str) and not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        hits = [ln for ln, s in squeezed.items() if value.lower() in s.lower()]
        hits.sort(key=lambda ln: (value not in squeezed[ln], not squeezed[ln].startswith(value)))
        if not hits:  # an address or a remark over several lines
            low = value.lower()
            for ln, s in squeezed.items():
                body = re.sub(r"^[A-Z][A-Za-z ()#]*: ", "", s).lower().strip("[] ")
                if len(body) > 6 and body in low:
                    hits.append(ln)
                elif any(len(p) > 10 and p in s.lower() for p in low.split(", ")):
                    hits.append(ln)
            return hits or [
                ln for ln in lines if check_claim(field, value, SourceIndex(ln))[2] == "ocr"
            ][:1]
    else:
        hits = [
            ln
            for ln in lines
            if check_claim(
                leaf,
                value if isinstance(value, str) else abs(value),
                SourceIndex(ln.replace("marzo", "march")),
            )[1]
        ]
    if leaf in LABELS:
        hits.sort(key=lambda ln: not re.search(LABELS[leaf], squeezed[ln], re.I))
    return hits[:1]


def row_line(case: dict, new: dict[str, Any], path: str) -> list[str]:
    """The line of the row that a row value belongs to."""
    match = re.match(r"(line_items|items|transactions|medications|diagnoses|procedures)\[\d+\]", path)
    if not match or (case["id"], path) in SOURCES or path.endswith(".reference"):
        return []
    for name in ("description", "name"):
        if text := new.get(f"{match[0]}.{name}"):
            return printed_in(case["id"], f"{match[0]}.{name}", text, case["input_text"])
    return []


def explain(case_id: str, field: str, kind: str, old: Any, new: Any) -> str:
    if (case_id, field) in REASONS:
        return REASONS[case_id, field]
    leaf = field.rsplit(".", 1)[-1]
    if kind == "renamed":
        return "Rule 1: schema name, same value"
    if kind == "removed":
        return UNPRINTED if leaf in {"subtotal", "tax_amount", "total_credits", "total_debits"} else NO_FIELD
    if kind == "added":
        if leaf == "notes":
            return "Rule 6: printed remark, was missing"
        if leaf == "currency":
            return "Rule 5: the printed currency, was missing"
        return "Rule 2: printed, was missing"
    if leaf == "transaction_type":
        return "Rule 4: credit or debit, from the printed sign"
    if leaf == "amount":
        return "Rule 4: positive amount, the sign is in transaction_type"
    if isinstance(old, str) and isinstance(new, str):
        return CAPITALS if old.lower() == new.lower() else AS_PRINTED
    if leaf in {"account_holder"}:
        return "Rule 1: the schema has one text field, so the line as printed"
    raise SystemExit(f"no reason for {case_id} {field}: {old!r} -> {new!r}")


def changes_of(old_case: dict, new_case: dict) -> list[Change]:
    case_id, text = old_case["id"], old_case["input_text"]
    if text != new_case["input_text"] or old_case["doc_type"] != new_case["doc_type"]:
        raise SystemExit(f"{case_id}: the case itself changed")
    expected = dict(old_case["expected"])
    if "surname" in expected:
        expected["given_names + surname"] = (
            f"{expected.pop('given_names')} {expected.pop('surname')}"
        )
    old, new = leaves(expected), leaves(new_case["expected"])
    found: list[Change] = []
    renamed: dict[tuple[str, str], list[tuple[str, Any]]] = {}
    seen: set[str] = set()

    def add(field: str, kind: str, old_text: str, new_text: str, was: Any, now: Any) -> None:
        value = was if kind == "removed" else now
        source = row_line(new_case, new, field) if kind != "removed" else []
        source = source or printed_in(case_id, field, value, text) or ["(not printed)"]
        if kind != "removed" and source == ["(not printed)"] and value not in (None, []):
            raise SystemExit(f"no source line for {case_id} {field}: {value!r}")
        reason = explain(case_id, field, kind, was, now)
        if reason == UNPRINTED:
            source = ["(not printed)"]
        found.append(Change(case_id, field, kind, old_text, new_text, source, reason))

    for path, value in old.items():
        to = target(old_case, path)
        if to not in new:
            add(to, "removed", f"{path}: {show(value)}", "(none)", value, None)
            continue
        seen.add(to)
        if show(new[to]) == show(value):
            if to != path:
                renamed.setdefault((column(path), column(to)), []).append((to, value))
        else:
            label = "" if path == to else f"{path}: "
            add(to, "changed", label + show(value), show(new[to]), value, new[to])
    for (was, now), rows in renamed.items():
        to, value = rows[0]
        count = f" and {len(rows) - 1} more" if len(rows) > 1 else ""
        field = to if len(rows) == 1 else now
        line = row_line(new_case, new, to) or printed_in(case_id, to, value, text)
        if not line:
            raise SystemExit(f"no source line for {case_id} {to}: {value!r}")
        reason = explain(case_id, field, "renamed", value, value)
        found.append(
            Change(case_id, field, "renamed", f"{was}: {show(value)}{count}", "same", line, reason)
        )
    for path, value in new.items():
        if path not in seen:
            add(path, "added", "(none)", show(value), None, value)

    was, now = old_case["critical_fields"], new_case["critical_fields"]
    if was != now:
        reason = "Rule 8: schema names"
        gone = []
        for tag in was:
            homes = tag_homes(old_case, tag)
            if homes & set(now):
                continue
            if homes:
                reason += f"; {tag} is now in {', '.join(sorted(homes))}, not tagged as critical"
            else:
                gone.append(tag)
        reason += f"; no schema field for {', '.join(gone)}" if gone else ""
        found.append(
            Change(case_id, "critical fields", "tag", ", ".join(was), ", ".join(now) or "(none)",
                   ["(a tag, not a printed value)"], reason)
        )
    return found


def show(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        value = float(value)
    return json.dumps(value, ensure_ascii=False)


def cell(text: str) -> str:
    """A code span on one line. Long dashes and control characters are shown as escapes."""
    text = re.sub(r" {2,}", " ", text.strip())
    text = re.sub(r"[\x00-\x1f\u2013\u2014]", lambda m: f"\\u{ord(m[0]):04x}", text)
    return "`" + text.replace("|", "\\|") + "`"


def plain(text: str) -> str:
    return text if text.startswith("(") or text == "same" else cell(text)


def render(changes: list[Change], total: int) -> str:
    kinds = {k: sum(c.kind == k for c in changes) for k in ("added", "changed", "renamed", "removed", "tag")}
    cases = len({c.case for c in changes})
    lines = [
        "# Every change to the answer key",
        "",
        f"Generated by `build_changes.py` from `{DATASET}`, commit `{BASE}` against this version.",
        "Do not edit by hand. The rules and the judgment calls are in [README.md](README.md).",
        "",
        f"**{len(changes)} changes in {cases} of {total} cases:** {kinds['added']} added, "
        f"{kinds['changed']} changed, {kinds['renamed']} renamed with the same value, "
        f"{kinds['removed']} removed, {kinds['tag']} lists of critical fields.",
        "",
        "A column of a list that only got another name is one change. In every other case each value is",
        "one change. Long dashes are written as `\\u2014`. The source is the printed line in the case text.",
        "",
        "| Case | Field | Kind | Old | New | Source line | Reason |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in changes:
        source = "<br>".join(plain(s) for s in c.source)
        lines.append(
            f"| `{c.case}` | `{c.field}` | {c.kind} | {plain(c.old)} | {plain(c.new)} "
            f"| {source} | {c.reason} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    show_base = ["git", "-C", str(REPO), "show", f"{BASE}:{DATASET}"]
    before = json.loads(subprocess.run(show_base, check=True, capture_output=True).stdout)
    after = {case["id"]: case for case in json.loads((REPO / DATASET).read_text())}
    if [c["id"] for c in before] != list(after):
        raise SystemExit("the two versions hold different cases")
    changes = [change for case in before for change in changes_of(case, after[case["id"]])]
    text = render(changes, len(before))
    out = HERE / "changes.md"
    if "--check" in sys.argv:
        fresh = out.exists() and out.read_text() == text
        print("OK" if fresh else "STALE: rerun without --check")
        return 0 if fresh else 1
    out.write_text(text)
    print(text.split("\n")[5])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
