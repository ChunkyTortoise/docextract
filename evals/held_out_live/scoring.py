"""Score stored records against answer_key.json. The rules are fixed in PLAN.md.

A document with a failed job or the wrong type gets every field wrong. A field that is not
printed counts as right only when it comes back empty.
"""

from __future__ import annotations

import math
import random
from decimal import Decimal, InvalidOperation
from typing import Any

FIELDS = {
    "invoice": ("invoice_number", "invoice_date", "vendor_name", "customer_name", "total_amount"),
    "receipt": ("item_totals", "subtotal", "tax_amount", "total"),
}
MONEY = {"total_amount", "subtotal", "tax_amount", "total"}
SEED = 20261229
RESAMPLES = 10_000


def cents(value: Any) -> Decimal | None:
    """The amount to the cent, or None when it is empty or not a number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value).strip())
        return amount.quantize(Decimal("0.01")) if amount.is_finite() else None
    except InvalidOperation:
        return None


def letters(value: Any) -> str:
    return "".join(c for c in str(value or "").casefold() if c.isalnum())


def item_totals(data: dict[str, Any]) -> list[Decimal]:
    """Line totals above or below zero, sorted. Rows with no total or 0 are left out."""
    items = data.get("items")
    rows = items if isinstance(items, list) else []
    found = [cents(row.get("total")) for row in rows if isinstance(row, dict)]
    return sorted(amount for amount in found if amount)


def field_right(name: str, data: dict[str, Any], expected: Any) -> bool:
    if name == "item_totals":
        return item_totals(data) == sorted(cents(v) for v in expected)  # type: ignore[type-var]
    value = data.get(name)
    if expected is None:
        return value is None or value == "" or cents(value) == 0
    if name in MONEY:
        return cents(value) == cents(expected)
    if name.endswith("_name"):
        return bool(letters(value)) and letters(value) in {letters(v) for v in expected}
    return str(value or "").strip().casefold() == str(expected).casefold()


def score_document(entry: dict[str, Any], row: dict[str, Any]) -> dict[str, bool]:
    names = FIELDS[entry["doc_type"]]
    if row["error"] or row["document_type"] != entry["doc_type"]:
        return dict.fromkeys(names, False)
    data = row["extracted_data"] or {}
    return {name: field_right(name, data, entry["fields"][name]) for name in names}


def wilson(right: int, n: int) -> tuple[float, float]:
    if not n:
        return 0.0, 1.0
    z, p = 1.959964, right / n
    middle = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (middle - half) / (1 + z * z / n)), min(1.0, (middle + half) / (1 + z * z / n))


def bootstrap(pairs: list[tuple[int, int]]) -> tuple[float, float]:
    """95% interval of sum(first) / sum(second), drawing whole documents."""
    rng = random.Random(SEED)
    values = []
    for _ in range(RESAMPLES):
        drawn = rng.choices(pairs, k=len(pairs))
        values.append(sum(a for a, _ in drawn) / sum(b for _, b in drawn))
    values.sort()
    return values[int(0.025 * RESAMPLES)], values[int(0.975 * RESAMPLES) - 1]


def mcnemar(only_first: int, only_second: int) -> float:
    """Exact two-sided p value for paired right or wrong results."""
    n = only_first + only_second
    if not n:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(only_first, only_second) + 1)) / 2**n
    return min(1.0, 2 * tail)


def usd(row: dict[str, Any]) -> Decimal:
    return sum((Decimal(c["usd"] or "0") for c in row["calls"]), Decimal(0))


def summary(key: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored = {row["id"]: score_document(key[row["id"]], row) for row in rows}
    n = len(rows)
    whole = sum(all(s.values()) for s in scored.values())
    pairs = [(sum(s.values()), len(s)) for s in scored.values()]
    right, total = sum(a for a, _ in pairs), sum(b for _, b in pairs)
    per_field = {}
    for doc_type, names in FIELDS.items():
        ids = [i for i in scored if key[i]["doc_type"] == doc_type]
        for name in names:
            printed = [i for i in ids if key[i]["fields"][name] is not None]
            per_field[f"{doc_type}.{name}"] = {
                "right": sum(scored[i][name] for i in ids),
                "of": len(ids),
                "printed_right": sum(scored[i][name] for i in printed),
                "printed_of": len(printed),
            }
    seconds = sorted(row["seconds"] for row in rows)
    return {
        "documents": n,
        "documents_fully_right": whole,
        "documents_fully_right_interval": wilson(whole, n),
        "fields_right": right,
        "fields": total,
        "fields_right_interval": bootstrap(pairs) if pairs else None,
        "per_field": per_field,
        "failed_jobs": {row["id"]: row["error"] for row in rows if row["error"]},
        "wrong_type": {
            row["id"]: row["document_type"]
            for row in rows
            if not row["error"] and row["document_type"] != key[row["id"]]["doc_type"]
        },
        "sent_to_review": sum(bool(row["needs_review"]) for row in rows),
        "wrong_and_not_sent_to_review": [
            row["id"]
            for row in rows
            if not row["error"] and not row["needs_review"] and not all(scored[row["id"]].values())
        ],
        "usd": str(sum((usd(row) for row in rows), Decimal(0))),
        "usd_per_document": str(sum((usd(row) for row in rows), Decimal(0)) / n) if n else None,
        "seconds_median": seconds[n // 2] if n else None,
        "seconds_max": seconds[-1] if n else None,
        "documents_detail": scored,
    }


def diagnostics(key: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Named error kinds. They explain a wrong field and never change a score."""
    gross, thousands = [], []
    for row in rows:
        entry, data = key[row["id"]], row["extracted_data"] or {}
        if entry.get("gross_amount") and cents(data.get("total_amount")) == cents(
            entry["gross_amount"]
        ):
            gross.append(row["id"])
        name = "total_amount" if entry["doc_type"] == "invoice" else "total"
        expected, value = cents(entry["fields"][name]), cents(data.get(name))
        if expected and value and value * 1000 == expected:
            thousands.append(row["id"])
    return {"gross_instead_of_net": gross, "total_1000_times_too_small": thousands}


def compare(key: dict[str, Any], one: list[dict], two: list[dict]) -> dict[str, Any]:
    """The main comparison: fields right with the second pass minus without it, same documents."""
    first = {r["id"]: score_document(key[r["id"]], r) for r in one}
    second = {r["id"]: score_document(key[r["id"]], r) for r in two}
    if list(first) != list(second):
        raise ValueError("the two settings do not hold the same documents")
    fixed = [(i, f) for i in first for f in first[i] if second[i][f] and not first[i][f]]
    broken = [(i, f) for i in first for f in first[i] if first[i][f] and not second[i][f]]
    pairs = [(sum(second[i].values()) - sum(first[i].values()), len(first[i])) for i in first]
    whole_one = {i for i in first if all(first[i].values())}
    whole_two = {i for i in second if all(second[i].values())}
    extra = sum((usd(r) for r in two), Decimal(0)) - sum((usd(r) for r in one), Decimal(0))
    return {
        "second_pass_ran_on": [r["id"] for r in two if r["second_pass"]],
        "fields_fixed": fixed,
        "fields_broken": broken,
        "net_fields": len(fixed) - len(broken),
        "net_share_interval": bootstrap(pairs) if pairs else None,
        "documents_only_right_with_one_pass": sorted(whole_one - whole_two),
        "documents_only_right_with_two_passes": sorted(whole_two - whole_one),
        "mcnemar_p": mcnemar(len(whole_one - whole_two), len(whole_two - whole_one)),
        "extra_usd": str(extra),
        "counts_against_second_pass": extra > 0 and len(fixed) <= len(broken),
    }
