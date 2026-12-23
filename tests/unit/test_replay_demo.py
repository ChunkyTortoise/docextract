"""Keep the browser's evidence in sync with the Python scorer."""

import json
from pathlib import Path

from scripts.build_replay_demo import build_demo


def test_replay_demo_matches_scorer_and_exposes_regression():
    asset = Path(__file__).resolve().parents[2] / "site" / "replay-data.js"
    script = asset.read_text()
    assert script == build_demo()
    data = json.loads(script.removeprefix("const replay = ").removesuffix(";\n"))
    assert len(data["rows"]) == 28
    assert data["score"] == 0.9555
    assert data["withoutTotals"] == 0.8624
    assert data["floor"] < data["withoutTotals"] < data["baseline"] - 0.03 <= data["score"]
    receipt = data["rows"][0]
    assert receipt["id"] == "receipt_sparse"
    fields = {field["field"]: field for field in receipt["fields"]}
    assert fields["transaction_date"]["score"] == 0
    assert fields["total"]["score"] == 1
    assert fields["total"]["withoutTotal"] == 0


def test_static_assets_resolve_under_project_subdirectory():
    import re
    from urllib.parse import urlsplit

    site = Path(__file__).resolve().parents[2] / "site"
    for page in ("index.html", "replay.html"):
        html = (site / page).read_text()
        for target in re.findall(r'(?:href|src)="([^"]+)"', html):
            url = urlsplit(target)
            if url.scheme:
                continue
            assert not url.netloc
            if url.path:
                asset = (site / url.path).resolve()
                assert asset.is_relative_to(site) and asset.is_file(), target
            elif url.fragment:
                assert f'id="{url.fragment}"' in html
