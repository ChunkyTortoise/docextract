"""The paid PDF check of invoice pairs: cap, ledger, failures and misses. All offline."""

from __future__ import annotations

import json
import sys
from decimal import Decimal

import anthropic
import pytest

from app.services import claude_extractor
from app.services.ingestion import ingest
from scripts import check_invoice_po_pdfs as check

# The HTTP library this SDK version was built on (httpx before 1.0, httpx2 since).
http = sys.modules[anthropic.DefaultAsyncHttpxClient.__mro__[-2].__module__.split(".")[0]]
CASES = json.loads(check.CASES_FILE.read_text(encoding="utf-8"))
DOCUMENTS = check.build_documents(CASES)
KEY = "test-key-never-saved"
EXPENSIVE = {"input_tokens": 1000, "output_tokens": 15000}  # about 0.15 USD


class FakeApi:
    """Answers each request with what was printed on the document it carries."""

    def __init__(self, change=None, usage=None):
        self.change = change or {}  # document name -> function that alters the answer
        self.usage = usage or {"input_tokens": 1000, "output_tokens": 500}
        self.requests = []
        self.documents = []

    def __call__(self, request):
        payload = json.loads(request.content)
        self.requests.append(payload)
        text = json.dumps(payload["messages"])
        [document] = [d for d in DOCUMENTS if d.number in text]
        self.documents.append(document.name)
        answer = json.loads(json.dumps(document.fields))
        if document.name in self.change:
            self.change[document.name](answer)
        body = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": check.MODEL,
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": payload["tools"][0]["name"],
                    "input": answer | {"extraction_confidence": 0.95},
                }
            ],
            "usage": self.usage,
        }
        return http.Response(200, json=body, headers={"request-id": f"req_{len(self.requests)}"})


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    async def no_wait(*_args, **_kwargs):
        return None

    monkeypatch.setattr(check.settings, "anthropic_api_key", KEY)
    monkeypatch.setattr(check, "git_state", lambda: {"commit": "abc", "dirty": False})
    monkeypatch.setattr("anthropic._base_client.anyio.sleep", no_wait)
    # Any request that is not given a fake fails instead of reaching the network.
    use(monkeypatch, refuse)


def refuse(request):
    raise AssertionError("a test reached for the network")


def use(monkeypatch, api):
    def client(**kwargs):
        return anthropic.DefaultAsyncHttpxClient(transport=http.MockTransport(api), **kwargs)

    monkeypatch.setattr(check, "DefaultAsyncHttpxClient", client)
    return api


def run(tmp_path, *extra, name="run"):
    argv = ["--output-dir", str(tmp_path / name), "--ledger", str(tmp_path / "ledger.json")]
    code = check.main([*argv, *extra])
    path = tmp_path / name / "report.json"
    return code, json.loads(path.read_text()) if path.exists() else None


def counted(tmp_path):
    return Decimal(json.loads((tmp_path / "ledger.json").read_text())["counted_usd"])


def statuses(report):
    return [pair["status"] for pair in report["pairs"]]


def test_five_pairs_in_order():
    assert [d.case_id for d in DOCUMENTS[::2]] == [
        "clean",
        "price",
        "quantity_over",
        "extra_charge",
        "size",
    ]
    assert [d.doc_type for d in DOCUMENTS] == ["invoice", "purchase_order"] * 5
    assert len({d.number for d in DOCUMENTS}) == 10


@pytest.mark.parametrize("document", DOCUMENTS, ids=[d.name for d in DOCUMENTS])
async def test_generated_pdf_text_holds_every_printed_value(document):
    content = await ingest(check.render_pdf(document), "application/pdf", "x.pdf")
    fields = document.fields
    case = next(c for c in CASES if c["id"] == document.case_id)
    source = case["invoice" if document.doc_type == "invoice" else "order"]
    assert fields["line_items"] == source["line_items"]
    printed = [
        document.title,
        document.number,
        fields[document.date_field],
        fields["vendor_name"],
        fields["customer_name"],
        fields["currency"],
        check.money(fields["subtotal"]),
        check.money(fields["total_amount"]),
    ]
    for item in fields["line_items"]:
        printed += [item["sku"], item["description"], check.number(item["quantity"])]
        printed += [check.money(item["unit_price"]), check.money(item["total"])]
    for value in printed:
        assert value in content.text, value
    for leaked in ("quantity_over", "extra_charge", "check by hand", "not on the order"):
        assert leaked not in content.text


def test_correct_reads_give_five_of_five(tmp_path, monkeypatch, capsys):
    api = use(monkeypatch, FakeApi())
    models = list(check.settings.extraction_models)
    code, report = run(tmp_path)
    assert code == 0, report
    assert report["correct"] == 5 and report["of"] == 5
    assert statuses(report) == ["correct"] * 5
    assert report["misses"] == []
    assert api.documents == [d.name for d in DOCUMENTS]
    assert {r["model"] for r in api.requests} == {check.MODEL}
    assert report["model"] == check.MODEL
    assert report["commit"] == "abc" and report["dirty"] is False
    assert report["pairs"][1]["actual"]["extra_billed"] == "100.00"
    assert report["pairs"][1]["expected"] == CASES[1]["expected"]
    assert report["cost"]["this_run_usd"] == str(counted(tmp_path))
    assert counted(tmp_path) == Decimal("0.070")
    raw = json.loads((tmp_path / "run" / "raw" / "0001.json").read_text())
    assert raw["request_id"] == "req_1" and raw["response_body"]
    read = json.loads((tmp_path / "run" / "read" / "invoice-01.json").read_text())
    assert read["data"]["invoice_number"] == DOCUMENTS[0].number
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path
    assert KEY not in capsys.readouterr().out
    assert check.settings.extraction_models == models
    assert claude_extractor.AsyncAnthropic is anthropic.AsyncAnthropic


def test_wrong_quantity_is_a_miss_and_fails_the_pair(tmp_path, monkeypatch):
    def wrong(answer):
        answer["line_items"][0]["quantity"] = 41

    use(monkeypatch, FakeApi({"invoice-01": wrong}))
    code, report = run(tmp_path)
    assert code == 1
    assert report["correct"] == 4
    assert statuses(report) == ["not correct"] + ["correct"] * 4
    assert report["misses"] == [
        {"document": "invoice-01", "field": "line_items[0].quantity", "printed": 40, "read": 41.0}
    ]


def test_header_and_line_misses_are_recorded(tmp_path, monkeypatch):
    def wrong(answer):
        answer["invoice_date"] = "2026-01-01"
        answer["line_items"].reverse()
        answer["line_items"].pop()

    use(monkeypatch, FakeApi({"invoice-01": wrong}))
    code, report = run(tmp_path)
    fields = [m["field"] for m in report["misses"]]
    assert fields == ["invoice_date", "line_items[0]"]
    assert code == 1 and report["pairs"][0]["status"] == "not correct"


def test_failed_document_stays_in_the_results(tmp_path, monkeypatch):
    def broken(answer):
        answer["line_items"] = "not a list"

    api = use(monkeypatch, FakeApi({"invoice-02": broken}))
    code, report = run(tmp_path)
    assert code == 1
    assert report["correct"] == 4
    assert statuses(report) == ["correct", "not correct", "correct", "correct", "correct"]
    failed = report["pairs"][1]["documents"]["invoice"]
    assert "did not fit the schema" in failed["error"]
    assert report["pairs"][1]["actual"] is None
    assert "order-05" in api.documents


def test_cap_stops_and_nothing_further_is_sent(tmp_path, monkeypatch):
    api = use(monkeypatch, FakeApi(usage=EXPENSIVE))
    code, report = run(tmp_path, "--max-usd", "0.45")
    assert code == 3
    assert "cap" in report["stopped"]
    assert len(api.requests) == 2
    assert counted(tmp_path) <= Decimal("0.45")
    assert statuses(report) == ["correct", "not correct", "not run", "not run", "not run"]
    assert "RunStopped" in report["pairs"][1]["documents"]["invoice"]["error"]


def test_ledger_carries_from_the_one_document_check_into_the_full_run(tmp_path, monkeypatch):
    api = use(monkeypatch, FakeApi(usage=EXPENSIVE))
    code, report = run(tmp_path, "--max-usd", "0.45", "--limit-documents", "1", name="check")
    assert code == 0, report
    assert len(api.requests) == 1
    assert statuses(report) == ["not run"] * 5
    first = counted(tmp_path)
    assert first > Decimal("0.15")

    code, report = run(tmp_path, "--max-usd", "0.45", name="full")
    assert code == 3
    assert len(api.requests) == 2, "the check's spend leaves room for one more request only"
    assert report["cost"]["counted_usd_before"] == str(first)
    assert Decimal(report["cost"]["counted_usd_after"]) == 2 * first

    code, report = run(tmp_path, "--max-usd", "0.50", name="other-cap")
    assert code == 2 and report is None


@pytest.mark.parametrize("value", ["1.01", "5", "0", "-1", "nan", "inf", "abc"])
def test_bad_cap_is_refused_before_any_request(tmp_path, value):
    code, report = run(tmp_path, "--max-usd", value)
    assert code == 2 and report is None
    assert not (tmp_path / "ledger.json").exists()


def test_missing_key_exits_2_without_a_request(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(check.settings, "anthropic_api_key", "")
    code, report = run(tmp_path)
    assert code == 2 and report is None
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "run").exists()


def test_output_directory_in_use_is_refused(tmp_path):
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "old.txt").write_text("kept")
    assert run(tmp_path)[0] == 2
    assert [p.name for p in (tmp_path / "run").iterdir()] == ["old.txt"]


def test_empty_output_directory_is_accepted(tmp_path, monkeypatch):
    use(monkeypatch, FakeApi())
    (tmp_path / "run").mkdir()
    assert run(tmp_path, "--limit-documents", "2")[0] == 0


@pytest.mark.parametrize("content", ["not json", "{}", "[]"])
def test_broken_ledger_is_refused(tmp_path, content):
    (tmp_path / "ledger.json").write_text(content)
    assert run(tmp_path)[0] == 2
    assert (tmp_path / "ledger.json").read_text() == content


def test_zero_document_limit_is_refused(tmp_path):
    assert run(tmp_path, "--limit-documents", "0")[0] == 2
