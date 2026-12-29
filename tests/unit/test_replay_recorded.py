"""A changed prompt, schema or model must not merge on answers to the old request. All offline."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import create_model

from app.config import Settings
from app.schemas.document_types import DOCUMENT_TYPE_MAP
from app.services import claude_extractor, injection_guard
from scripts import recorded_run
from scripts import replay_recorded as gate

REPO = Path(__file__).resolve().parents[2]
RAW = gate.RECORDING / "raw"


def _change_system_prompt(monkeypatch):
    prompts = claude_extractor.prompt_config
    changed = prompts.extract_system_prompt.replace("Be precise", "Be exact")
    assert changed != prompts.extract_system_prompt
    monkeypatch.setattr(prompts, "extract_system_prompt", changed)


def _change_document_prompt(monkeypatch):
    prompts = claude_extractor.prompt_config
    changed = prompts.extract_prompt.replace("Extract all data", "Extract every value")
    assert changed != prompts.extract_prompt
    monkeypatch.setattr(prompts, "extract_prompt", changed)


def _change_correction_prompt(monkeypatch):
    prompts = claude_extractor.prompt_config
    changed = prompts.correction_prompt.replace("correct any errors", "fix any errors")
    assert changed != prompts.correction_prompt
    monkeypatch.setattr(prompts, "correction_prompt", changed)


def _change_security_clause(monkeypatch):
    clause = injection_guard.DEFENSE_SYSTEM_CLAUSE
    monkeypatch.setattr(injection_guard, "DEFENSE_SYSTEM_CLAUSE", clause + " Be careful.")


def _change_schema(monkeypatch):
    schema = DOCUMENT_TYPE_MAP["receipt"]
    wider = create_model(schema.__name__, __base__=schema, cashier_name=(str | None, None))
    monkeypatch.setitem(DOCUMENT_TYPE_MAP, "receipt", wider)


def _change_correction_tool(monkeypatch):
    monkeypatch.setitem(claude_extractor.CORRECTION_TOOL, "description", "Fix the fields")


def _change_model(monkeypatch):
    monkeypatch.setattr(recorded_run, "MODEL", "claude-sonnet-5-5")


@pytest.mark.parametrize(
    ("change", "part"),
    [
        (_change_system_prompt, "system"),
        (_change_document_prompt, "messages"),
        (_change_correction_prompt, "messages"),
        (_change_security_clause, "system"),
        (_change_schema, "tools"),
        (_change_correction_tool, "tools"),
        (_change_model, "model"),
    ],
)
async def test_a_changed_request_fails_without_a_new_recording(monkeypatch, change, part):
    change(monkeypatch)
    with pytest.raises(gate.ReplayError, match="no recorded answer") as failure:
        await gate.replay()
    assert part in str(failure.value).split("changed: ")[1]


async def test_the_recording_answers_every_request_of_todays_code():
    result = await gate.replay()
    assert result["cases"] == 72
    # The file says what a reader may conclude; a code change that moves the score has to
    # rewrite it, so the new number shows up in the diff.
    assert json.loads(gate.RESULT.read_text()) == result, (
        "run: python scripts/replay_recorded.py --write"
    )
    assert result["replayed_score"] >= gate.FLOOR


def test_the_two_passes_have_their_own_keys():
    calls = [json.loads(p.read_text())["request_body"] for p in sorted(RAW.glob("*.json"))]
    corrupted = [c for c in calls if "INV-2024-CORRUPT" in json.dumps(c["messages"])]
    assert len(corrupted) == 2
    assert gate.request_key(corrupted[0]) != gate.request_key(corrupted[1])


def test_key_ignores_only_the_order_of_the_top_level_names():
    body = {"model": "m", "tools": [{"a": 1, "b": 2}]}
    assert gate.request_key(body) == gate.request_key(dict(reversed(body.items())))
    # A model reads schema fields in order, so another order is another request.
    assert gate.request_key(body) != gate.request_key({"model": "m", "tools": [{"b": 2, "a": 1}]})


async def test_settings_from_the_environment_do_not_change_the_replay(monkeypatch):
    monkeypatch.setattr(claude_extractor.settings, "confidence_thresholds", {"invoice": 1.0})
    monkeypatch.setattr(claude_extractor.settings, "extraction_models", ["other-model"])
    before = claude_extractor.AsyncAnthropic
    assert await gate.replay() == json.loads(gate.RESULT.read_text())
    assert claude_extractor.settings.extraction_models == ["other-model"]
    assert claude_extractor.AsyncAnthropic is before


@pytest.fixture
def copied_run(tmp_path):
    return Path(shutil.copytree(gate.RECORDING, tmp_path / "run"))


async def test_a_recording_with_missing_cases_is_refused(copied_run):
    manifest = json.loads((copied_run / "manifest.json").read_text())
    manifest["case_ids"] = manifest["case_ids"][:3]
    (copied_run / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(gate.ReplayError, match="3 cases"):
        await gate.replay(copied_run)


async def test_a_recording_with_a_missing_answer_is_refused(copied_run):
    (copied_run / "raw" / "0055.json").unlink()
    with pytest.raises(gate.ReplayError, match="adv_corrupted_pdf.*no recorded answer"):
        await gate.replay(copied_run)


@pytest.mark.parametrize("content", ["", "{", "[]", '{"case_id": "invoice_01"}'])
async def test_a_broken_recording_is_refused_by_name(copied_run, content):
    (copied_run / "raw" / "0001.json").write_text(content)
    with pytest.raises(gate.ReplayError, match="0001.json"):
        await gate.replay(copied_run)


async def test_a_failed_call_is_not_an_answer(copied_run):
    path = copied_run / "raw" / "0001.json"
    call = json.loads(path.read_text()) | {"status": 529}
    path.write_text(json.dumps(call))
    with pytest.raises(gate.ReplayError, match="invoice_01.*no recorded answer"):
        await gate.replay(copied_run)


def test_a_new_default_model_needs_a_recording(monkeypatch):
    assert gate.unmeasured_defaults() == []
    field = Settings.model_fields["extraction_models"]
    monkeypatch.setattr(field, "default", ["claude-opus-5-6", recorded_run.MODEL])
    assert gate.unmeasured_defaults() == ["claude-opus-5-6"]


def test_command_passes_and_calls_it_a_replay():
    done = subprocess.run(
        [sys.executable, "scripts/replay_recorded.py"], cwd=REPO, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "replayed through today's code" in done.stdout


def test_command_fails_on_a_stale_result(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(gate, "RESULT", tmp_path / "replayed.json")
    assert gate.main([]) == 1
    assert "--write" in capsys.readouterr().out
    assert gate.main(["--write"]) == 0
    assert gate.main([]) == 0
