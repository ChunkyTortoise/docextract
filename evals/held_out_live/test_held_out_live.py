"""Offline tests for the runner and the scorer. No key, no network.

CI runs pytest on tests/ only, so run these by hand:
    python -m pytest evals/held_out_live/test_held_out_live.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

import fitz
import httpx2
import pytest

REPO = Path(__file__).resolve().parents[2]
for folder in (REPO, REPO / "evals" / "held_out_live"):
    sys.path.insert(0, str(folder))

import scoring  # noqa: E402

from scripts import held_out_live as runner  # noqa: E402

FAKE_KEY = "sk-ant-test-not-a-key"


@pytest.fixture(autouse=True)
def _fake_key(monkeypatch):
    monkeypatch.setattr(runner.settings, "anthropic_api_key", FAKE_KEY)


@pytest.fixture
def case(tmp_path):
    """Three small invoices as real PDFs, with their answer key."""
    docs, key = [], {}
    for n in range(1, 4):
        lines = [
            "INVOICE",
            f"Invoice Number: T-{n}",
            "Invoice Date: 2026-01-05",
            "From: Acme Supplies Inc.",
            "Bill To: Globex LLC",
            f"Total Due: {n}00.00 USD",
        ]
        pdf = fitz.open()
        page = pdf.new_page()
        for i, line in enumerate(lines):
            page.insert_text((72, 72 + 20 * i), line)
        path = tmp_path / f"doc{n}.pdf"
        pdf.save(path)
        docs.append({"id": f"doc{n}", "file": path.name, "path": str(path)})
        key[f"doc{n}"] = {
            "doc_type": "invoice",
            "fields": {
                "invoice_number": f"T-{n}",
                "invoice_date": "2026-01-05",
                "vendor_name": ["Acme Supplies Inc."],
                "customer_name": ["Globex LLC"],
                "total_amount": f"{n}00.00",
            },
        }
    return docs, key


class Fake(runner.KeyAnswers):
    """Knows the document from the request text, counts calls, and can crash on one of them."""

    def __init__(self, key, confidence=0.5, crash_on=None):
        super().__init__(key, lambda: self.doc, confidence)
        self.doc, self.count, self.crash_on = "", 0, crash_on

    async def handle_async_request(self, request):
        self.count += 1
        if self.count == self.crash_on:
            raise KeyboardInterrupt
        text = request.content.decode()
        self.doc = next(i for i, e in self.key.items() if e["fields"]["invoice_number"] in text)
        return await super().handle_async_request(request)


def run(docs, work, fake, **kwargs):
    return asyncio.run(runner.run_two_pass(docs, work, {"commit": "x"}, inner=fake, **kwargs))


def test_both_settings_on_the_real_path(case, tmp_path):
    docs, key = case
    work, fake = tmp_path / "run", Fake(key)
    assert run(docs, work, fake) == 0
    two = json.loads((work / "two_pass.json").read_text())
    assert [r["error"] for r in two] == [None] * 3
    assert [c["operation"] for c in two[0]["calls"]] == ["classify", "extract", "correct"]
    asked = fake.count
    one = asyncio.run(runner.replay_one_pass(docs, work))
    assert fake.count == asked == 9
    assert [c["operation"] for c in one[0]["calls"]] == ["classify", "extract"]
    assert scoring.summary(key, two)["fields_right"] == 15
    assert scoring.summary(key, one)["documents_fully_right"] == 3


def test_a_confident_answer_has_no_second_pass(case, tmp_path):
    docs, key = case
    assert run(docs[:1], tmp_path / "run", fake := Fake(key, confidence=0.95)) == 0
    assert fake.count == 2


def test_the_cap_stops_the_run_before_the_call(case, tmp_path):
    docs, key = case
    work, fake = tmp_path / "run", Fake(key)
    assert run(docs, work, fake, max_usd=Decimal("0.01")) == 3
    assert json.loads((work / "stopped.json").read_text())["reason"].startswith("cap:")
    ledger = work / "ledger.json"
    counted = Decimal(json.loads(ledger.read_text())["counted_usd"]) if ledger.exists() else 0
    assert counted <= Decimal("0.01")
    assert not (work / "two_pass.json").exists()


@pytest.mark.parametrize("cap", ["5.01", "0", "-1"])
def test_a_cap_outside_the_approval_is_refused(case, tmp_path, cap):
    with pytest.raises(ValueError, match="at most 5"):
        run(case[0], tmp_path / "run", Fake(case[1]), max_usd=Decimal(cap))


def test_a_crash_halfway_resumes_without_paying_twice(case, tmp_path):
    docs, key = case
    work = tmp_path / "run"
    with pytest.raises(KeyboardInterrupt):
        run(docs, work, Fake(key, crash_on=5))  # classify of doc2 is paid, its extract is lost
    assert [r["id"] for r in json.loads((work / "two_pass.json").read_text())] == ["doc1"]
    before = Decimal(json.loads((work / "ledger.json").read_text())["counted_usd"])
    lost = json.loads((work / "raw" / "0005.json").read_text())
    assert lost["status"] is None and Decimal(lost["counted_usd"]) > 0

    again = Fake(key)
    assert run(docs, work, again) == 0
    assert again.count == 5  # extract and correct of doc2, all three of doc3
    assert [r["id"] for r in json.loads((work / "two_pass.json").read_text())] == [
        "doc1",
        "doc2",
        "doc3",
    ]
    assert len(list((work / "raw").glob("*.json"))) == 10  # nothing was written over
    after = Decimal(json.loads((work / "ledger.json").read_text())["counted_usd"])
    assert after > before >= Decimal(lost["counted_usd"])  # the lost call stays counted


def test_a_resume_with_other_settings_is_refused(case, tmp_path):
    docs, key = case
    run(docs[:1], tmp_path / "run", Fake(key))
    with pytest.raises(ValueError, match="commit"):
        asyncio.run(
            runner.run_two_pass(docs, tmp_path / "run", {"commit": "y"}, inner=Fake(key))
        )


def test_the_replay_refuses_a_request_it_has_no_reply_for(case, tmp_path):
    docs, key = case
    work = tmp_path / "run"
    run(docs[:1], work, Fake(key))
    (work / "raw" / "0002.json").unlink()
    with pytest.raises(RuntimeError, match="no saved reply"):
        asyncio.run(runner.replay_one_pass(docs[:1], work))


def test_documents_with_the_same_text_keep_their_own_replies(tmp_path):
    """Two photos the OCR cannot read send the same request. Each has its own paid reply."""
    docs, key, current = [], {}, {}
    for n in (1, 2):
        pdf = fitz.open()
        pdf.new_page().insert_text((72, 72), "The same unreadable text on both pages")
        pdf.set_metadata({"title": str(n)})  # other bytes, or the upload is a duplicate
        path = tmp_path / f"same{n}.pdf"
        pdf.save(path)
        docs.append({"id": f"same{n}", "file": path.name, "path": str(path)})
        fields = {"invoice_number": f"S-{n}", "invoice_date": "2026-01-05"}
        fields |= {"vendor_name": ["A"], "customer_name": ["B"], "total_amount": f"{n}.00"}
        key[f"same{n}"] = {"doc_type": "invoice", "fields": fields}
    fake = runner.KeyAnswers(key, lambda: current["id"], 0.5)
    work = tmp_path / "run"
    assert run(docs, work, fake, announce=lambda i: current.update(id=i)) == 0
    one = asyncio.run(runner.replay_one_pass(docs, work))
    assert [r["extracted_data"]["invoice_number"] for r in one] == ["S-1", "S-2"]


def test_a_rejected_key_or_empty_balance_stops_everything(case, tmp_path):
    class Rejects(httpx2.AsyncBaseTransport):
        count = 0

        async def handle_async_request(self, request):
            self.count += 1
            error = {"type": "invalid_request_error", "message": "credit balance is too low"}
            return httpx2.Response(400, json={"type": "error", "error": error}, request=request)

    rejects = Rejects()
    assert run(case[0], tmp_path / "run", rejects) == 3
    assert rejects.count == 1
    assert "credit balance is too low" in (tmp_path / "run" / "raw" / "0001.json").read_text()


def test_no_key_in_any_saved_file_and_names_are_removed(case, tmp_path):
    docs, key = case
    work, out = tmp_path / "run", tmp_path / "out"
    run(docs[:1], work, Fake(key))
    asyncio.run(runner.replay_one_pass(docs[:1], work))
    for path in work.rglob("*.json"):
        assert FAKE_KEY not in path.read_text()
    runner.publish(work, out, [["Globex(?:\\s|\\\\n)+LLC", "[name removed]"]], FAKE_KEY)
    text = "".join(p.read_text() for p in out.rglob("*.json"))
    assert "Globex" not in text and "[name removed]" in text
    result = runner.score(out, {"doc1": key["doc1"]})
    assert result["two_pass"]["fields_right"] == 4  # the key still holds the name here


def entry(**fields):
    base = {"item_totals": ["25000", "5000"], "subtotal": None, "tax_amount": None, "total": "30000"}
    return {"doc_type": "receipt", "fields": {**base, **fields}}


def row(data, **extra):
    base = {"id": "r", "error": None, "document_type": "receipt", "needs_review": False}
    return {**base, "extracted_data": data, "calls": [], "seconds": 1.0, "second_pass": False, **extra}


RIGHT = {"items": [{"total": 5000}, {"total": 25000.0}, {"total": 0}, {}], "total": 30000}


@pytest.mark.parametrize(
    ("data", "wrong"),
    [
        (RIGHT, set()),
        ({**RIGHT, "tax_amount": 0}, set()),
        ({**RIGHT, "total": 30000.01}, {"total"}),
        ({**RIGHT, "total": 30.0}, {"total"}),
        ({**RIGHT, "total": True}, {"total"}),
        ({**RIGHT, "total": "NaN"}, {"total"}),
        ({**RIGHT, "subtotal": 30000}, {"subtotal"}),
        ({**RIGHT, "items": [{"total": 25000}]}, {"item_totals"}),
        ({**RIGHT, "items": "two"}, {"item_totals"}),
        ({}, {"item_totals", "total"}),
    ],
)
def test_receipt_scores(data, wrong):
    result = scoring.score_document(entry(), row(data))
    assert {name for name, right in result.items() if not right} == wrong


def test_a_failed_job_or_wrong_type_gets_nothing_right():
    assert not any(scoring.score_document(entry(), row(RIGHT, error="boom")).values())
    assert not any(scoring.score_document(entry(), row(RIGHT, document_type="invoice")).values())


def test_names_ignore_case_and_punctuation_only():
    names = ["WJZ-TV", "WJZ"]
    assert scoring.field_right("vendor_name", {"vendor_name": "wjz tv"}, names)
    assert not scoring.field_right("vendor_name", {"vendor_name": "WJZ-TV Baltimore"}, names)
    assert not scoring.field_right("vendor_name", {"vendor_name": None}, names)


def test_statistics_against_known_values():
    low, high = scoring.wilson(15, 30)
    assert (round(low, 4), round(high, 4)) == (0.3315, 0.6685)
    assert scoring.wilson(30, 30)[1] == 1.0
    assert scoring.mcnemar(0, 0) == 1.0
    assert scoring.mcnemar(0, 5) == pytest.approx(0.0625)


def test_the_second_pass_counts_against_itself_when_it_costs_and_does_not_help():
    paid = [{"usd": "0.02"}]
    one = [row(RIGHT)]
    worse = [row({**RIGHT, "total": 1}, calls=paid, second_pass=True)]
    result = scoring.compare({"r": entry()}, one, worse)
    assert result["net_fields"] == -1 and result["counts_against_second_pass"] is True
    fixed = scoring.compare({"r": entry()}, [row({})], [row(RIGHT, calls=paid, second_pass=True)])
    assert fixed["net_fields"] == 2 and fixed["counts_against_second_pass"] is False


def test_publish_of_a_run_with_no_finished_document_says_so_and_writes_nothing(case, tmp_path):
    docs, _ = case
    work, out = tmp_path / "run", tmp_path / "out"
    assert run(docs, work, Fake(case[1]), max_usd=Decimal("0.01")) == 3
    with pytest.raises(SystemExit, match="no document finished.*cap:.*nothing was published"):
        runner.publish(work, out, [], FAKE_KEY)
    assert not out.exists()


@pytest.mark.parametrize("rows", [None, "[]"])
def test_publish_with_nothing_run_says_so(tmp_path, rows):
    work, out = tmp_path / "run", tmp_path / "out"
    work.mkdir()
    if rows:
        (work / "two_pass.json").write_text(rows)
    with pytest.raises(SystemExit, match="no document finished"):
        runner.publish(work, out, [], None)
    assert not out.exists()


@pytest.mark.parametrize("replayed", [None, 1])
def test_publish_without_a_matching_replay_says_so(case, tmp_path, replayed):
    """A run that crashed after its first document has no replay, or one from before."""
    docs, key = case
    work, out = tmp_path / "run", tmp_path / "out"
    run(docs[:2], work, Fake(key))
    if replayed:
        rows = asyncio.run(runner.replay_one_pass(docs[:2], work))
        (work / "one_pass.json").write_text(json.dumps(rows[:replayed]))
    with pytest.raises(SystemExit, match="one_pass.json.*nothing was published"):
        runner.publish(work, out, [], FAKE_KEY)
    assert not out.exists()


def test_publish_of_a_partial_run_says_it_is_partial(case, tmp_path, capsys):
    docs, key = case
    work, out = tmp_path / "run", tmp_path / "out"
    run(docs[:1], work, Fake(key))
    asyncio.run(runner.replay_one_pass(docs[:1], work))
    runner.publish(work, out, [], FAKE_KEY, expected=list(key))
    assert "PARTIAL run: 1 of 3 documents finished" in capsys.readouterr().out
    assert runner.score(out, key)["not_run"] == ["doc2", "doc3"]


def test_the_publish_command_checks_the_run_against_the_document_list(
    case, tmp_path, capsys, monkeypatch
):
    docs, key = case
    work = tmp_path / "run"
    run(docs[:1], work, Fake(key))
    asyncio.run(runner.replay_one_pass(docs[:1], work))
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "redactions.json").write_text("[]")
    monkeypatch.setattr(runner, "HERE", tmp_path)
    monkeypatch.setattr(runner, "WORK", work)
    monkeypatch.setattr(runner, "EVIDENCE", tmp_path / "out")
    monkeypatch.setattr(runner, "load_documents", lambda: docs)
    monkeypatch.setattr(runner, "load_key", lambda: key)
    assert runner.main(["publish"]) == 0
    assert "PARTIAL run: 1 of 3 documents finished" in capsys.readouterr().out


def test_the_second_run_has_its_own_folders_and_a_lower_cap(case, tmp_path, monkeypatch):
    for name in runner.SECOND:
        monkeypatch.setattr(runner, name, getattr(runner, name))
    first = {name: getattr(runner, name) for name in runner.SECOND}
    monkeypatch.setattr(runner, "load_key", lambda: case[1])
    monkeypatch.setattr(runner, "score", lambda out, key: {"out": str(out)})
    assert runner.main(["score"]) == 0
    assert {name: getattr(runner, name) for name in first} == first
    assert runner.main(["score", "--second"]) == 0
    assert all(getattr(runner, name) != first[name] for name in first)
    with pytest.raises(ValueError, match="at most 3"):
        run(case[0], tmp_path / "over", Fake(case[1]), max_usd=Decimal("3.01"))
    monkeypatch.setattr(runner, "APPROVED_MAX_USD", Decimal("0.01"))
    assert run(case[0], tmp_path / "run", Fake(case[1])) == 3  # the default is the cap in force
