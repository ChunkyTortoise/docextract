# Retrieval and Extraction Evidence

This note keeps extraction replay evidence separate from retrieval evidence. It follows the boundaries documented in [Eval Boundary](eval-boundary.md) and [Eval Gate Proof](eval-gate-proof.md).

## Extraction replay

The table shows the offline extraction replay as of 2026-12-24, after the [answer key correction](evidence/2026-12-24-answer-key/README.md). To reproduce it from a clean checkout:

```sh
python3 scripts/eval_offline_replay.py --floor 0.85
```

The command exited with status 0. It replayed 28 of 72 lookup cases and reported:

| Result | Value |
|---|---:|
| Combined weighted field score | 0.8622 |
| Golden fixture score | 0.8378 |
| Adversarial fixture score | 0.8995 |
| Baseline score | 0.86218 |
| Floor | 0.85 |
| Pending fixtures | 44 |

The JSON output goes to `eval_artifacts/offline_replay.json` (gitignored; rerun the command to regenerate it). The committed comparison artifact is [autoresearch/baseline.json](../autoresearch/baseline.json), with `case_count` 28 and `overall_score` 0.86218.

The replay score is a weighted field score over 28 fixture files. It is a regression test for the scorer ([fixture provenance](eval-boundary.md#fixture-provenance)). Output recorded before 2026-09 used `f1` key names and current output uses `field_acc`; neither is F1. It is also not a live model result.

## Three separate denominators

These populations have different roles and must not be summed or substituted for one another.

| Population | Count | Role |
|---|---:|---|
| Fixture files | 28 | Files scored by the offline extraction replay, matching `baseline.json` case count 28 |
| Lookup cases in [autoresearch/eval_dataset_72.json](../autoresearch/eval_dataset_72.json) | 72 | Expected outputs and lookup records, split into 51 golden and 21 adversarial cases; 44 currently have no fixture file |
| Authoring lines in the JSONL corpus | 202 | 151 lines in [evals/golden_set.jsonl](../evals/golden_set.jsonl) and 51 lines in [evals/adversarial_set.jsonl](../evals/adversarial_set.jsonl) |

Each JSONL authoring file opens with one `_meta` row at version `2.0.0`. Removing those two metadata rows leaves 150 golden cases and 50 adversarial cases, or 200 non-metadata authoring cases. The 202 authoring lines are not the extraction replay denominator.

## Retrieval measures are separate

Retrieval recall is the fraction of required ground-truth information present in the retrieved contexts for a retrieval query. Its population must be a specified set of queries with ground truth and captured retrieved contexts. Retrieval recall on real documents is unmeasured in the committed tree because there is no committed enabled judge run containing query-level ground truth, retrieved contexts, scores, and an aggregate over a declared population. One [offline run](evidence/2026-12-27-search-index/README.md) asks 60 labelled questions about 40 synthetic documents through the search code of the app. It uses a word count in place of the Gemini embeddings, so it shows how much of a document the index reaches and not how good production search is. The [same questions with Gemini embeddings](evidence/2026-12-28-search-index-gemini/README.md) were asked once: the agent's hybrid search found the right document in the first 3 results for 48 of 60. With the [text format the app uses now](evidence/2026-12-28-search-format/README.md) it found 54. `/records/search` was not measured; its hybrid mode only looks at the records vector search returned.

Support, called faithfulness in the evaluator, is the fraction of answer claims supported by retrieved contexts. Its population must be answers paired with the contexts used to produce them. Support is unmeasured in the committed tree because there is no committed enabled judge run containing claim decisions, source contexts, scores, and an aggregate over a declared answer population.

Abstention is whether the system declines to answer when the available evidence is insufficient. Its population must include labeled answerable and unanswerable queries, recorded system decisions, and an explicit abstention metric such as recall on unanswerable queries plus false-abstention rate on answerable queries. Abstention is unmeasured in the committed tree because no such labeled retrieval population and result artifact are committed.

The 0.8622 extraction replay score establishes none of retrieval recall, support, or abstention. It compares the fixture files' fields with expected document fields. It does not execute retrieval, inspect retrieved contexts, score answer claims, or test abstention decisions.

## Optional LLM judge implementation

The in-app Ragas evaluator (`app/services/ragas_evaluator.py`) was removed in PR #56. The `ragas_enabled` flag is still defined in `app/config.py` and defaults to off, but no application code reads it. Ragas now runs only through `scripts/eval_ragas.py` in the paid live job of `.github/workflows/eval-gate.yml`, which skips without an API key. The committed tree therefore holds no measured retrieval score.

## Demo fixture provenance trap

[frontend/demo_data/eval_sample.json](../frontend/demo_data/eval_sample.json) contains `context_recall` 0.91, `faithfulness` 0.93, `answer_relevancy` 0.88, `overall` 0.91, and `fixtures_evaluated` 16. Its `run_id` is `demo-eval-run-001` and its timestamp is `2024-11-20T09:00:00Z`.

Those values are demo fixture data, not a measurement. They do not establish retrieval recall, support, abstention, or a production evaluation result.

## CI and merge enforcement

[The Eval Gate workflow](../.github/workflows/eval-gate.yml) can execute the offline replay and report a passing or failing job. CI execution is distinct from enforced merge protection. The repository branch-protection query returned `Branch not protected`, and the branch-rules query returned an empty list. A passing job must not be described as an enforced merge gate under that repository state.

Update, 2026-10-03: `main` is now branch-protected and requires the CI `test` check. The eval-gate Offline replay job is not a required check. It runs on PRs that touch eval-relevant paths, on pushes to `main` and on a daily 13:23 UTC schedule, so it still must not be described as an enforced merge gate.

Update, 2026-12-05: the sentence above holds for the standalone job only. The required CI `test` check runs the `tests/` tree with the `e2e` and `pg` markers deselected on every pull request to `main`, with no path filter ([ci.yml](../.github/workflows/ci.yml)). That tree includes [tests/unit/test_eval_offline_replay.py](../tests/unit/test_eval_offline_replay.py), which runs `scripts/eval_offline_replay.py` with its default thresholds (floor 0.85, at least 28 fixtures; a 0.03 drop rule that could not fire before the floor was removed on 2026-12-28) and asserts exit status 0. A replay regression therefore fails a required check on every pull request. On PR #32 both the Offline replay job and the `test` job failed ([Eval Gate Proof](eval-gate-proof.md)). The standalone Offline replay job is path-filtered on pull requests (prompts, the extractor and classifier, evals, the replay fixtures and eval scripts), also runs on pushes to `main` and daily, and is not itself a required check. Limits, as read from the branch-protection API (`gh api repos/ChunkyTortoise/docextract/branches/main/protection`) on 2026-12-05: `test` is the only required check, branches need not be up to date with `main` before merging, and administrators are not bound by the rule.

The README's gate and corpus wording was corrected on 2026-10-03 (#65 and #66) to match this note.
