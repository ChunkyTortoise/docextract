"""Unknown .env keys are warned about, never fatal."""

from __future__ import annotations

import logging
from pathlib import Path

from app.config import Settings, unknown_env_file_keys, warn_unknown_env_file_keys

KNOWN = set(Settings.model_fields)


def _env(tmp_path: Path, body: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(body)
    return path


def test_typo_key_is_reported_with_hint(tmp_path: Path, caplog) -> None:
    env = _env(tmp_path, "REDIS_URLL=redis://x\nDATABASE_URL=postgresql://a\n")
    with caplog.at_level(logging.WARNING, logger="app.config"):
        unknown = warn_unknown_env_file_keys(env, KNOWN)
    assert unknown == ["REDIS_URLL"]
    assert "REDIS_URLL" in caplog.text and "REDIS_URL?" in caplog.text


def test_known_and_foreign_keys_do_not_warn(tmp_path: Path) -> None:
    env = _env(tmp_path, "database_url=x\nBRAINTRUST_PROJECT=p\nFRONTEND_LOGIN=u\n")
    assert unknown_env_file_keys(env, KNOWN) == []


def test_missing_env_file_is_fine(tmp_path: Path) -> None:
    assert unknown_env_file_keys(tmp_path / "nope.env", KNOWN) == []


def test_settings_construction_warns_but_does_not_fail(tmp_path: Path, monkeypatch, caplog) -> None:
    _env(tmp_path, "TOTALLY_MISSPELLED_SETTING=1\n")
    monkeypatch.chdir(tmp_path)
    with caplog.at_level(logging.WARNING, logger="app.config"):
        s = Settings()
    assert isinstance(s, Settings)
    assert "TOTALLY_MISSPELLED_SETTING" in caplog.text
