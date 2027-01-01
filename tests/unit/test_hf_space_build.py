"""The Hugging Face Space folder must hold every module its app imports."""

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_the_built_folder_runs_the_replay_without_the_repo(tmp_path):
    out = tmp_path / "space"
    subprocess.run(["bash", str(REPO / "scripts/build_hf_space.sh"), str(out)], check=True)
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import space_app, autoresearch.grounding as g; space_app.replay(); print(g.__file__)"
    )
    # -I and another folder keep the repository off the import path.
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, str(out)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().startswith(str(out))
