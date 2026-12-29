# Metering Runbook - flip modeled → measured

`extraction_f1` (86.2%, a legacy key name) is the replay score: a regression test for the
scorer, on 28 fixture files, computed by `scripts/eval_offline_replay.py` at zero API cost.

`avg_cost_per_document`, `p95_latency`, and `straight_through_rate` are **modeled**
(`docs/cost-model.md`). They are modeled only because metering requires live
Anthropic calls and the account had no credit balance when this was written. The eval
runner was complete: `scripts/benchmark.py --limit 1` ran end to end and failed
*solely* with HTTP 400 `credit balance is too low` (no code/config blocker).

A separate [live run on 30 documents](evidence/2026-12-29-held-out/README.md) was metered on 2026-12-29. It is not the benchmark run described
here, so these three figures stay modeled.

## When ~$20 of Anthropic credit is available

1. Run the full 72-case live sweep (≈$15-20, one-shot, ~10 min):

   ```
   .venv/bin/python scripts/benchmark.py
   ```

   Writes `autoresearch/benchmark_<YYYYMMDD>.json` (measured F1/p50/p95/cost/
   straight-through) and records the remaining `autoresearch/golden_responses/`
   fixtures so CI replay covers all 72 cases.

2. Propagate the measured numbers to the **three** reviewer-facing surfaces:
   - `README.md` and `docs/evidence-and-limits.md` - the results tables have no cost, p95 or straight-through rows today: add them as *Measured - <date>, N=72, <sha>*.
   - `docs/portfolio-metrics.yaml` - set `basis: measured` and update `source:` for `avg_cost_per_document_usd`, `p95_latency_seconds`, `straight_through_rate_percent`.
   - Your resume - drop the "modeled … (metering runbook committed, run-once-ready)" qualifier, state the measured values.

3. Consistency check (must pass before sending applications):

   ```
   .venv/bin/python scripts/audit_portfolio_claims.py
   ```

   Every shared number must agree across README ↔ portfolio-metrics.yaml ↔ resume.

One pass, deterministic, ~30 min total. Until then the modeled labels are the
honest framing and must stay on every surface.
