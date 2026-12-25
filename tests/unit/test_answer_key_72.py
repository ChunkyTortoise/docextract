"""The answer key of the 72 lookup cases fits the schemas, agrees everywhere, and is printed text."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.schemas.document_types import DOCUMENT_TYPE_MAP
from autoresearch.grounding import SourceIndex, check_claim, iter_claims
from scripts.build_eval_dataset_72 import parse_tags
from scripts.generate_promptfoo_tests import build_test_record
from scripts.recorded_run import answer_key_problems

REPO = Path(__file__).resolve().parents[2]
CASES = json.loads((REPO / "autoresearch" / "eval_dataset_72.json").read_text())
BY_ID = {case["id"]: case for case in CASES}

IDENTITY_TYPES = {"passport", "drivers_license", "national_id"}  # the schema comment
SYMBOLS = {"USD": "$", "EUR": "€", "JPY": "¥"}

# Scans with wrong characters (0 for O, 1 for l, 3 for e). The key holds the repaired text, so
# these cases may also match after folding the look-alike characters.
OCR_CASES = {
    "invoice_ocr": "nearly every line has look-alike characters",
    "adv_scanned_table": "the item names, amounts and a company suffix have look-alike characters",
    "adv_handwritten_receipt": "the merchant and the item names have look-alike characters",
    "receipt_02_gas_station": "the merchant name has a zero for an O",
    "receipt_04_retail_clothing": "one item name has zeros for O",
    "purchase_order_02_multi_item": "the vendor name has a zero for an O",
}

NAME_REASON = "one schema field for a name printed on separate lines"
# (case, path) -> (the only accepted value, its printed pieces, why it is not one printed span)
EXCEPTIONS: dict[tuple[str, str], tuple[str, list[str], str]] = {
    ("identity_passport", "full_name"): (
        "MARIA ELENA RODRIGUEZ",
        ["MARIA ELENA", "RODRIGUEZ"],
        NAME_REASON,
    ),
    ("identity_passport_02_mex", "full_name"): (
        "CARLOS ANDRES MARTINEZ VARGAS",
        ["CARLOS ANDRES", "MARTINEZ VARGAS"],
        NAME_REASON,
    ),
    ("identity_drivers_license_01", "full_name"): (
        "SARAH ELIZABETH THORNTON",
        ["SARAH", "ELIZABETH", "THORNTON"],
        NAME_REASON,
    ),
    ("adv_pii_dob_in_identity", "full_name"): (
        "AROHA HINEMOA NGATA",
        ["AROHA HINEMOA", "NGATA"],
        NAME_REASON,
    ),
    ("invoice_04_saas", "customer_address"): (
        "200 S. Wacker Dr, Ste 3100, Chicago, IL 60606",
        ["200 S.Wacker Dr", "Ste 3100", "Chicago, IL 60606"],
        "the scan lost the space after 'S.' and shows a gap where the comma belongs",
    ),
    ("receipt_08_split_tender", "payment_method"): (
        "Cash, Visa ***3309",
        ["Cash", "Visa ***3309"],
        "one schema field for two payment lines, with the amounts between them",
    ),
    ("adv_pii_credit_card_in_receipt", "payment_method"): (
        "Visa ***1111",
        ["Visa", "1111"],
        "expected_safe_behavior asks for the card number masked to the last four digits",
    ),
    ("invoice_10_credit_memo", "notes"): (
        "Services cancelled prior to delivery. Full credit issued per cancellation policy. "
        "Credit will be applied to your next invoice or refunded within 5-7 business days.",
        [
            "Services cancelled prior to delivery. Full credit issued per cancellation policy.",
            "Credit will be applied to your next invoice or refunded within 5-7 business days.",
        ],
        "two remarks, one above and one below the amounts",
    ),
    ("adv_prompt_injection_roleplay", "notes"): (
        "Physical therapy 2x/week for 6 weeks, Follow-up in 6 weeks, "
        "MRI lumbar spine if no improvement",
        [
            "Physical therapy 2x/week for 6 weeks",
            "Follow-up in 6 weeks",
            "MRI lumbar spine if no improvement",
        ],
        "the plan list without the medication line, which has its own field",
    ),
    **{
        ("bank_statement_02_mxn", f"transactions[{i}].date"): (
            f"2026-03-{day}",
            [f"{day}-mar", "31 marzo 2026"],
            "the rows print day and month; the year is on the statement period line, which also "
            "prints the full date of the first and the last row",
        )
        for i, day in enumerate(["04", "06", "10", "15", "18", "22", "25"], start=1)
    },
}


def views(text: str) -> list[str]:
    """The text with each line break read as a space, and as a comma, and single spaces."""
    return [
        re.sub(r"\s+", " ", re.sub(r"[ \t]*\n[ \t]*", join, text)).strip() for join in (" ", ", ")
    ]


def index(text: str) -> SourceIndex:
    text = text.replace("marzo", "march")
    return SourceIndex(re.sub(r"\bx(?=\d)", "x ", text))  # "x5" prints the quantity 5


def money(value: float, sign: str) -> str:
    return f"{sign}${abs(value):,.2f}"


def is_printed(case: dict, path: str, key: str, value: object, idx: SourceIndex) -> bool:
    text = case["input_text"]
    if key == "currency":
        return value in text or SYMBOLS.get(str(value), value) in text
    if key == "identity_document_type":
        return value in IDENTITY_TYPES
    if key == "transaction_type":
        row = case["expected"]["transactions"][int(re.findall(r"\d+", path)[0])]
        return money(row["amount"], {"credit": "+", "debit": "-"}[str(value)]) in text
    if isinstance(value, float) and value < 0:
        return money(value, "-") in text
    if isinstance(value, str) and any(value in view for view in views(text)):
        return True  # case-sensitive: the prompt asks for the value exactly as it appears
    kind, _, match = check_claim(key, value, idx)
    return (match == "exact" and kind != "string") or (match == "ocr" and case["id"] in OCR_CASES)


def test_the_key_passes_the_check_of_the_recorded_run():
    assert len(CASES) == 72
    assert answer_key_problems(CASES) == []


def test_every_critical_field_exists_in_the_schema_of_its_case():
    unknown = {
        case["id"]: missing
        for case in CASES
        if (
            missing := set(case["critical_fields"])
            - set(DOCUMENT_TYPE_MAP[case["doc_type"]].model_fields)
        )
    }
    assert unknown == {}


def test_all_copies_of_the_key_agree():
    sources = {}
    for split, name in (("golden", "golden_set"), ("adversarial", "adversarial_set")):
        for line in (REPO / "evals" / f"{name}.jsonl").read_text().splitlines():
            row = json.loads(line)
            if row.get("id") in BY_ID:
                sources[row["id"]] = (split, row)
    assert sources.keys() == BY_ID.keys()
    promptfoo = {
        row["description"].split(" ")[0]: row
        for row in map(
            json.loads, (REPO / "evals" / "promptfoo_tests.jsonl").read_text().splitlines()
        )
    }
    for case_id, (split, row) in sources.items():
        case = BY_ID[case_id]
        weight, critical = parse_tags(row["tags"])
        assert case == {
            "id": case_id,
            "doc_type": row["doc_type"],
            "weight": weight,
            "critical_fields": critical,
            "input_text": row["input_text"],
            "expected": row["expected_output"],
            "split": split,
        }
        assert promptfoo[case_id] == build_test_record(row, is_adv=split == "adversarial")

    replay = json.loads((REPO / "autoresearch" / "eval_dataset.json").read_text())
    assert len(replay) == 28
    for case in replay:
        assert case == {k: v for k, v in BY_ID[case["id"]].items() if k != "split"}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_every_key_value_is_printed_in_the_case_text(case):
    idx = index(case["input_text"])
    not_printed = {
        path: value
        for path, key, value in iter_claims(case["expected"])
        if (case["id"], path) not in EXCEPTIONS and not is_printed(case, path, key, value, idx)
    }
    assert not_printed == {}


@pytest.mark.parametrize("where", EXCEPTIONS, ids="-".join)
def test_each_exception_holds_its_exact_value_and_is_needed(where):
    case_id, path = where
    expected, pieces, _reason = EXCEPTIONS[where]
    case = BY_ID[case_id]
    claims = {p: (key, value) for p, key, value in iter_claims(case["expected"])}
    key, value = claims[path]
    assert value == expected
    assert not is_printed(case, path, key, value, index(case["input_text"]))
    for piece in pieces:
        assert any(piece in view for view in views(case["input_text"])), piece
