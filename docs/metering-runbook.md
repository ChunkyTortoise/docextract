# Reproduce the extraction benchmark

## Offline checks

Run these from the repository root with the project environment active.

```bash
python scripts/eval_offline_replay.py --floor 0.85 --check
python -m pytest tests/unit/test_showcase_benchmark.py tests/unit/test_replay_demo.py
```

The **0.9555 weighted field score** comes from 28 stored predictions among
72 lookup cases. It measures agreement with labels. It does not measure F1,
fresh model performance, latency or spend. The simulated missing totals score
is 0.8624. The benchmark tests use fake responses and fixed timings.
[Cost and latency projections](cost-model.md) remain modeled.

## Live procedure, paid calls

Get explicit approval for the account, spending limit and run size first.
Have the owner configure the provider key in the environment. Check the model
chain, tracing destinations and current pricing before starting. Use a clean
checkout and record the revision, model chain, enabled passes and dependency
versions alongside the private report. Never capture secrets.

```bash
git status --short
git rev-parse HEAD
python scripts/benchmark.py --limit 1 --output-dir ../doc-benchmark-smoke
```

Inspect the smoke report and call coverage. Stop on errors or missing usage.
Only with approval for the full sweep, run the following command.

```bash
python scripts/benchmark.py --output-dir ../doc-benchmark-full
```

Each invocation requires a new directory. It writes `report.json` and successful
`predictions/<id>.json` files. Keep raw responses private. The command leaves
the CI fixtures unchanged. A case error produces a nonzero exit after the
report is saved. The 72 cases overlap the replay set. Use the separate
[held-out protocol](held-out-live-eval-protocol.md) for generalization claims.

## Read the report

* Verify the dataset SHA-256, case IDs, model names, attempt count, errors
  and successful count before comparing runs. A full clean run has 72
  successes and no errors. Live outputs can vary.
* `field_acc_all_attempts` weights each case by its dataset weight and gives
  errors zero credit. `field_acc_combined`, split scores, per-type results
  and straight-through rate use successful cases only. Straight-through
  means neither correction nor reflection was applied.
* Latencies measure sequential extractor wall time in milliseconds, excluding
  upload, queue and storage. Sort successful times and index from zero at
  `round(q * (n - 1))` using Python rounding for p50 and p95.
* Each observed call records usage and, when priced, USD rates per 1,000
  tokens. Sum input and output tokens times their respective rates divided
  by 1,000. The mean across successful documents is an **estimate**.
  Missing traces, missing usage, unknown rates, recorded retries, errors
  within the call chain or cache activity leave that document unpriced.
  A single unpriced success makes the average null. Hidden SDK retries and
  failed attempts can still incur charges. Reconcile with provider billing
  before describing any figure as spend.
