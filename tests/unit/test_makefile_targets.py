"""Guard the Makefile entry points a new contributor is told to run.

Bare ``make`` used to resolve to the ``eval`` target, which wiped
``eval_artifacts/`` (including files tracked by git) and then started a paid
Promptfoo run. These tests lock the safe behavior: bare ``make`` prints help,
``eval-clean`` removes only generated top-level files, and the checklist
printed by ``quickstart-client`` names services that exist in
``docker-compose.yml``.

Nothing here runs a real eval or cleans the real ``eval_artifacts/``: the
default goal and ``eval-clean`` are inspected with ``make -n``, and the
behavior tests point ``EVAL_OUT`` at a temporary directory.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
import yaml

MAKE = shutil.which("make")

pytestmark = pytest.mark.skipif(MAKE is None, reason="make is not installed")

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = REPO_ROOT / "Makefile"
ARTIFACT_DIR = "eval_artifacts"
PAID_MARK = "[paid, needs API keys]"

# Variables an outer make exports to its children. `make test` runs this module
# inside a make process, so drop them to keep the inner runs independent.
_INHERITED_MAKE_VARS = ("MAKEFLAGS", "MFLAGS", "MAKELEVEL", "MAKEOVERRIDES", "EVAL_OUT")


def run_make(*args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    assert MAKE is not None
    env = {k: v for k, v in os.environ.items() if k not in _INHERITED_MAKE_VARS}
    return subprocess.run(
        [MAKE, *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def help_rows() -> dict[str, str]:
    """Map each target printed by ``make help`` to its description."""
    result = run_make("help")
    assert result.returncode == 0, result.stdout + result.stderr
    rows: dict[str, str] = {}
    for line in result.stdout.splitlines():
        match = re.match(r"^\s+([A-Za-z0-9_-]+)\s+(\S.*)$", line)
        if match:
            rows[match.group(1)] = match.group(2)
    return rows


def tracked_artifacts() -> list[Path]:
    """Paths under eval_artifacts/ that git tracks, relative to that directory."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    result = subprocess.run(
        [git, "ls-files", "-z", ARTIFACT_DIR],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        pytest.skip(f"not a git checkout: {result.stderr.strip()}")
    return [Path(p).relative_to(ARTIFACT_DIR) for p in result.stdout.split("\0") if p]


def test_bare_make_is_help_and_starts_nothing_paid_or_destructive() -> None:
    bare = run_make("-n")
    assert bare.returncode == 0, bare.stdout + bare.stderr
    assert "promptfoo" not in bare.stdout.lower()
    assert "rm " not in bare.stdout
    assert bare.stdout == run_make("-n", "help").stdout


def test_help_lists_contributor_targets() -> None:
    rows = help_rows()
    for target in ("test", "lint", "format-check", "typecheck", "eval-offline"):
        assert target in rows, f"make help does not list {target}"
        assert "paid" not in rows[target], f"{target} is marked paid but needs no key"


@pytest.mark.parametrize("target", ["eval", "eval-fast", "eval-judge"])
def test_help_marks_paid_targets(target: str) -> None:
    rows = help_rows()
    assert target in rows, f"make help does not list {target}"
    assert PAID_MARK in rows[target]


def test_eval_clean_dry_run_has_no_recursive_delete() -> None:
    result = run_make("-n", "eval-clean")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "rm -rf" not in result.stdout
    assert "rm " not in result.stdout


def test_eval_clean_keeps_tracked_files_and_removes_generated_ones(tmp_path: Path) -> None:
    tracked = tracked_artifacts()
    assert tracked, (
        "no tracked files under eval_artifacts/: this test would pass without "
        "checking anything. Remove it only if those files are gone on purpose."
    )

    out_dir = tmp_path / "eval_out"
    for rel in tracked:
        mirrored = out_dir / rel
        mirrored.parent.mkdir(parents=True, exist_ok=True)
        mirrored.write_text("tracked")

    token = uuid.uuid4().hex
    generated = [out_dir / f"generated-{token}.json", out_dir / f"generated-{token}.html"]
    for path in generated:
        path.write_text("generated")
    nested = out_dir / f"nested-{token}" / "kept.json"
    nested.parent.mkdir()
    nested.write_text("nested")

    result = run_make("eval-clean", f"EVAL_OUT={out_dir}")
    assert result.returncode == 0, result.stdout + result.stderr

    missing = [str(rel) for rel in tracked if not (out_dir / rel).is_file()]
    assert missing == [], f"eval-clean deleted paths that git tracks: {missing}"
    left = [path.name for path in generated if path.exists()]
    assert left == [], f"eval-clean left generated top-level files: {left}"
    assert nested.is_file(), "eval-clean must never descend into a directory"


def test_eval_clean_with_empty_eval_out_fails_without_deleting(tmp_path: Path) -> None:
    # Run from a scratch directory so that a regression (an empty EVAL_OUT
    # resolving to the current directory) cannot touch the repository.
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_text("keep")

    result = run_make("-f", str(MAKEFILE), "eval-clean", "EVAL_OUT=", cwd=tmp_path)

    assert result.returncode != 0
    assert sentinel.is_file()
    assert [p.name for p in tmp_path.iterdir()] == [sentinel.name]


def test_quickstart_client_names_real_compose_services() -> None:
    result = run_make("quickstart-client")
    assert result.returncode == 0, result.stdout + result.stderr
    match = re.search(r"docker compose up -d ([^\n]+)", result.stdout)
    assert match, "quickstart-client no longer prints a docker compose command"

    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    unknown = [name for name in match.group(1).split() if name not in compose["services"]]
    assert unknown == [], f"quickstart-client names services not in docker-compose.yml: {unknown}"
