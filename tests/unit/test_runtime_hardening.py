"""Production-settings validation, container hardening and prompt-source packaging."""

from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest
import yaml

from app.config import Settings
from app.services.prompt_config import load_prompt_config, prompt_fingerprint

REPO = Path(__file__).resolve().parents[2]
GOOD_KEY = base64.b64encode(b"k" * 32).decode()


@pytest.fixture(autouse=True)
def _clean_settings_env(monkeypatch):
    """Other tests set these process-wide; Settings must see only what each test passes."""
    for name in ("ENVIRONMENT", "DEMO_MODE", "DEMO_API_KEY", "AES_KEY", "DATABASE_URL", "REDIS_URL"):
        monkeypatch.delenv(name, raising=False)


def _prod(**overrides: object) -> Settings:
    base = {
        "environment": "production",
        "api_key_secret": "x" * 40,
        "database_url": "postgresql+asyncpg://u:p@h/d",
        "redis_url": "redis://localhost",
    }
    return Settings(_env_file=None, **{**base, **overrides})


class TestProductionSettings:
    def test_default_demo_key_rejected_when_demo_mode_is_on_outside_development(self):
        with pytest.raises(ValueError, match="demo_api_key"):
            _prod(demo_mode=True)

    def test_custom_demo_key_accepted(self):
        assert _prod(demo_mode=True, demo_api_key="a-private-demo-key").demo_mode is True

    def test_default_demo_key_is_fine_when_demo_mode_is_off(self):
        assert _prod().demo_mode is False

    @pytest.mark.parametrize(
        "bad",
        [
            "not base64!!",
            base64.b64encode(b"short").decode(),
            base64.b64encode(b"k" * 16).decode(),
            base64.b64encode(b"k" * 33).decode(),
        ],
    )
    def test_malformed_aes_key_rejected_outside_development(self, bad: str):
        with pytest.raises(ValueError, match="aes_key"):
            _prod(aes_key=bad)

    def test_valid_aes_key_accepted_and_empty_is_allowed(self):
        assert _prod(aes_key=GOOD_KEY).aes_key == GOOD_KEY
        assert _prod().aes_key == ""

    def test_development_does_not_validate(self):
        assert Settings(_env_file=None, aes_key="anything", demo_mode=True).environment == "development"


class TestEnvExample:
    def test_fresh_env_example_loads_into_settings(self):
        cfg = Settings(_env_file=REPO / ".env.example")
        assert cfg.environment == "development"
        assert cfg.database_url.endswith("@localhost:5432/docextract")


class TestContainersAndCompose:
    def test_worker_image_does_not_run_as_root(self):
        text = (REPO / "Dockerfile.worker").read_text()
        users = re.findall(r"^USER\s+(\S+)", text, flags=re.M)
        assert users and users[-1] != "root"

    def test_compose_binds_datastores_to_loopback(self):
        compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
        for name in ("postgres", "redis", "api", "frontend"):
            for port in compose["services"][name]["ports"]:
                assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port}"

    def test_containers_use_service_hostnames_not_localhost(self):
        compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
        for name in ("migrate", "api", "worker"):
            env = compose["services"][name]["environment"]
            assert "@postgres:5432" in env["DATABASE_URL"]
            assert env["REDIS_URL"].startswith("redis://redis:")

    def test_migration_runs_before_api_and_worker(self):
        compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
        assert compose["services"]["migrate"]["command"][:3] == ["alembic", "upgrade", "head"]
        for name in ("api", "worker"):
            dep = compose["services"][name]["depends_on"]["migrate"]
            assert dep["condition"] == "service_completed_successfully"

    def test_frontend_streamlit_matches_the_project_requirement(self):
        pyproject = (REPO / "pyproject.toml").read_text()
        want = re.search(r'"streamlit([^"]+)"', pyproject).group(1)  # type: ignore[union-attr]
        dockerfile = (REPO / "Dockerfile.frontend").read_text()
        assert f"streamlit{want}" in dockerfile

    def test_env_example_has_no_placeholder_aes_key(self):
        line = next(
            ln for ln in (REPO / ".env.example").read_text().splitlines() if ln.startswith("AES_KEY=")
        )
        assert line == "AES_KEY="


class TestPromptSource:
    def test_prompt_yaml_ships_in_the_image(self):
        lines = [ln.strip() for ln in (REPO / ".dockerignore").read_text().splitlines()]
        assert "!autoresearch/prompts.yaml" in lines
        assert "autoresearch/" not in lines  # a bare directory pattern would drop the file

    def test_fingerprint_tracks_file_content(self, tmp_path: Path):
        assert prompt_fingerprint(tmp_path / "missing.yaml") == "builtin-defaults"
        f = tmp_path / "p.yaml"
        f.write_text("extract_prompt: a\n")
        first = prompt_fingerprint(f)
        f.write_text("extract_prompt: b\n")
        assert first != prompt_fingerprint(f)

    def test_missing_prompt_file_is_logged_not_silent(self, tmp_path: Path, caplog):
        with caplog.at_level("WARNING"):
            cfg = load_prompt_config(tmp_path / "absent.yaml")
        assert "using built-in default prompts" in caplog.text
        assert cfg.extract_prompt
