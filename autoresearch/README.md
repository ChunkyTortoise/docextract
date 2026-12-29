# autoresearch/: replay data, scorer and runtime prompts

This directory holds the files behind the replay score in the top-level README: the
fixture files, the expected values they are scored against, the scorer, and the prompt
file the running service loads. Paths below are written from the repo root.

## Used today

| Path | What it is | Who reads it |
|---|---|---|
| `autoresearch/golden_responses/` | 28 fixture files, one JSON per case, origin unconfirmed ([provenance](../docs/eval-boundary.md#fixture-provenance)) | Read by `scripts/eval_offline_replay.py`, `scripts/eval_hallucination.py`, `space_app.py`, `scripts/eval_braintrust.py`, `scripts/langfuse_demo.py`, `scripts/migrate_fixtures_to_jsonl.py`. Written by `scripts/benchmark.py` and `scripts/eval_run_72.py` |
| `autoresearch/eval_dataset_72.json` | 72 lookup cases with expected values (51 golden, 21 adversarial); 28 of them have a fixture | Read by `scripts/eval_offline_replay.py`, `scripts/eval_hallucination.py`, `space_app.py`, `scripts/eval_braintrust.py`, `scripts/langfuse_demo.py`, `scripts/benchmark.py`, `scripts/eval_run_72.py`. Written by `scripts/build_eval_dataset_72.py` |
| `autoresearch/eval_dataset.json` | 28 cases with the same ids as the fixtures | `scripts/run_eval_ci.py`, which the CI job `eval-golden` runs |
| `autoresearch/baseline.json` | Stored comparison score (`overall_score` 0.86218, `case_count` 28) | `scripts/run_eval_ci.py` compares against it; `scripts/eval_offline_replay.py` prints it; `scripts/eval_gate.py` and `space_app.py` also read it |
| `autoresearch/eval.py` | `score_extraction`, the weighted field scorer, and the golden-mode `run_eval` | Scorer: `scripts/eval_offline_replay.py`, `scripts/benchmark.py`, `scripts/eval_predictions.py`, `scripts/eval_braintrust.py`, `scripts/eval_run_72.py`, `space_app.py`. `run_eval`: `scripts/run_eval_ci.py` |
| `autoresearch/fixtures.py` | Loader for the fixture files | `autoresearch/eval.py` in golden mode |
| `autoresearch/grounding.py` | Deterministic check that each extracted value appears in the source text | `scripts/eval_hallucination.py`, `space_app.py` |
| `autoresearch/prompts.yaml` | Runtime prompt source | `app/services/prompt_config.py`; `.dockerignore` keeps this one file in the Docker image |

## Historical

| Path | What it is | Status |
|---|---|---|
| `python -m autoresearch.eval` (the CLI in `autoresearch/eval.py`) | Standalone runner: calls the live extractor unless `--golden` or `--dry-run` is passed, and appends each score to a gitignored results file | No workflow runs it |
| `autoresearch/reporter.py` | Report formatting helpers (JSON, Markdown, run comparison) | Imported only by `tests/unit/test_eval_reporter.py` |
| `autoresearch/program.md` | Instructions for a prompt-iteration loop from the first eval setup | Nothing in CI or the replay invokes it |

## Reproduce without an API key

```bash
python3 scripts/eval_offline_replay.py --floor 0.85
python3 scripts/eval_hallucination.py
```

As written, both commands score committed files, call no model and need only the standard library.

- Per-case scores and the fields that lost credit: [../docs/replay-results.md](../docs/replay-results.md)
- What the replay does and does not prove: [../docs/eval-boundary.md](../docs/eval-boundary.md)

New authoring cases go in `evals/` (150 golden, 50 adversarial; see [../evals/README.md](../evals/README.md)).
The replay score is a regression check on frozen outputs, not a held-out estimate.
