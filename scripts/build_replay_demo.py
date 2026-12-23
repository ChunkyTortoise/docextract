"""Export the offline scorer's results for the browser. Run as a module."""

import json

from scripts import eval_offline_replay as replay


def replay_data() -> dict:
    cases = {case["id"]: case for case in json.loads(replay.DATASET.read_text())}
    rows, pending, count = replay.score_fixtures()
    rows.sort(key=lambda row: (row["score"], row["id"]))
    summary = replay.build_summary(rows, pending, count, replay.DEFAULT_FLOOR)
    simulated = []
    for row in rows:
        case = cases[row["id"]]
        row["source"] = case["input_text"]
        fixture = replay.FIXTURE_DIR / f"{row['id']}.json"
        parsed = json.loads(fixture.read_text()).get("parsed_extraction") or {}
        for name in ("total", "total_amount"):
            parsed.pop(name, None)
        expected, critical = case["expected"], case["critical_fields"]
        row["withoutTotals"] = replay.score_extraction(parsed, expected, critical)
        simulated.append({**row, "score": row["withoutTotals"]})
        for field in row["fields"]:
            if field["field"] in ("total", "total_amount"):
                field["withoutTotal"] = replay.score_extraction(
                    parsed, {field["field"]: field["expected"]}, critical
                )
    experiment = replay.build_summary(simulated, pending, count, replay.DEFAULT_FLOOR)
    return {
        "rows": rows,
        "baseline": summary["baseline_score"],
        "floor": summary["floor"],
        "score": summary["field_acc_combined"],
        "withoutTotals": experiment["field_acc_combined"],
        "count": count,
    }


def build_demo() -> str:
    data = replay_data()
    return "const replay = " + json.dumps(data, separators=(",", ":")) + ";\n"


if __name__ == "__main__":
    print(build_demo(), end="")
