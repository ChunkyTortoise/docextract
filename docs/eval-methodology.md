# Eval Methodology

DocExtract separates a deterministic, merge-safe offline replay from optional paid live evaluation.

## Evidence map

| Asset | Current size | Purpose |
|---|---:|---|
| Golden authoring corpus | 150 cases (151 lines incl. `_meta`) | Authored extraction inputs and expected outputs; an AI agent checked the 51 cases in the lookup set and changed 46 on [2026-12-24](evidence/2026-12-24-answer-key/README.md) |
| Adversarial authoring corpus | 50 cases (51 lines incl. `_meta`) | Failure-mode and prompt-injection coverage |
| Offline replay fixtures | 28 cases | Deterministic zero-cost CI signal |
| Accepted replay baseline | 86.2% | Weighted field score over the 28 fixture files |
| [Recorded live run](evidence/recorded-sonnet-5-6/README.md) | 72 cases | One paid run on Claude Sonnet 5.6, weighted field score 0.9112; not held out |
| [Second recorded run](evidence/recorded-sonnet-5-6-iso-dates/README.md) | 72 cases | Same cases after the ISO date prompt, weighted field score 0.9308; not held out |
| Held-out live protocol | n/a | Paid live extract on a locked test partition; not run yet |

The 200-case authoring corpus (202 JSONL lines including two metadata rows) is separate from the 28-fixture replay. The published 86.2% result uses only the replay fixtures as its denominator and must not be described as F1 or as a 200-case live-model result.

Scoring formulas, missing-field rules, fixture provenance, and the 28-vs-202 denominator boundary: [eval-boundary.md](eval-boundary.md). Held-out live evaluation (protocol only, not run yet): [held-out-live-eval-protocol.md](held-out-live-eval-protocol.md). Two separate live runs on public documents, outside that protocol, got [10 of 30](evidence/2026-12-29-held-out/README.md) and, on 30 other documents, [13 of 30](evidence/2026-12-31-held-out-second/README.md) fully right.

## Always-on gate

The `offline` job in `.github/workflows/eval-gate.yml` runs:

```bash
python scripts/eval_offline_replay.py --floor 0.85
```

It loads the fixture files in `autoresearch/golden_responses/`, scores them against expected outputs, and fails below the floor. It requires no model API key and is the merge-safe signal behind the Eval Gate badge.

```text
eval-gated change -> 28 committed fixtures -> offline replay -> 0.85 floor -> pass or block
```

The committed baseline holds the weighted field score. Critical fields receive twice the weight of noncritical fields. A replay below the configured floor fails the job.

A changed extraction prompt, schema or evaluated model is caught by a second check, `python scripts/replay_recorded.py`, inside the required `test` job: it replays the 72 recorded cases and fails when a request has no recorded answer ([what it covers](eval-boundary.md#recorded-answer-replay)).

Public proof that this job fails on intentionally wrong fixtures (and what was replayed vs skipped) is in [eval-gate-proof.md](eval-gate-proof.md), using [PR #32](https://github.com/ChunkyTortoise/docextract/pull/32).

## Optional live evaluation

Promptfoo, Ragas, and LLM-as-judge paths provide deeper model-dependent checks when credentials and budget are available. They are conditional jobs, not unconditional required checks. When `ANTHROPIC_API_KEY` is absent, the workflow skips them.

- Promptfoo checks structured output and prompt-injection assertions.
- Ragas measures retrieval-oriented qualities such as faithfulness and answer relevancy.
- LLM-as-judge applies a structured rubric across repeated samples.
- Gemini can act as an independent judge to reduce same-provider self-grading.

Live results should be published only with a dated artifact, provider and model identifiers, case count, run count, cost, and latency. Modeled cost or latency belongs in `docs/cost-model.md`, not in the README as measured performance.

Those optional CI jobs are not a held-out live grade. For a paid live run on public or synthetic documents with an untouched test partition and the predeclared `score_extraction` rubric, follow [held-out-live-eval-protocol.md](held-out-live-eval-protocol.md). That protocol stays `STATUS: PROTOCOL ONLY - PERFORMANCE UNMEASURED` until a run artifact is logged. Repeating offline replay does not satisfy it.

## Observability boundary

Langfuse, LangSmith, and OpenTelemetry integrations exist in the codebase but require explicit configuration. They are useful for trace inspection and prompt-version workflows when enabled. An unverified hosted dashboard or live trace is not public evidence.

## Updating the baseline

Baseline changes are reviewed code changes. Use the repository commands to generate a candidate artifact, inspect case-level differences, and commit the updated artifact only when the change is intentional. Do not use `--update-baseline` merely to silence a regression.

Before publishing a new metric:

1. Record the exact command and immutable artifact.
2. State whether the run is deterministic replay or a paid live run.
3. State the denominator and weighting method.
4. Repeat stochastic runs when variance matters.
5. Update `docs/portfolio-metrics.yaml` with a measured status and date.

## Reproduce the public result

```bash
python scripts/eval_offline_replay.py --floor 0.85
```

Expected public interpretation: a regression test for the scorer, on 28 fixture files, with a replay score of 0.8622 at zero API cost. The 200-case corpus describes authored evaluation coverage, not the measured denominator.
