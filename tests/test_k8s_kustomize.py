"""Guard: the k8s kustomizations must render (no base/overlay cycle)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

K8S = Path(__file__).resolve().parents[1] / "deploy" / "k8s"

pytestmark = pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl not installed")


@pytest.mark.parametrize("path", [K8S, K8S / "overlays" / "production"])
def test_kustomization_renders(path: Path) -> None:
    result = subprocess.run(
        ["kubectl", "kustomize", str(path)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "kind: Deployment" in result.stdout
