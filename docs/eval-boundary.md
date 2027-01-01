# Eval Boundary: 28-Fixture Replay vs 200-Case Authoring Corpus

This note states what the replay score (0.8622, rounded to 86.2%) is, how it is computed, and what it does not prove. It is a regression test for the scorer, on 28 fixture files. It was 0.8652 until 2026-12-28, when a wrong number stopped earning credit, and 0.9551 until 2026-12-24, when the [answer key was corrected](evidence/2026-12-24-answer-key/README.md) and the unchanged fixture files turned out to leave out or alter values that the documents print.

Related: [eval-methodology.md](eval-methodology.md) (always-on vs paid live paths), [eval-guide.md](eval-guide.md) (eval runner runbook).

## The two denominators

| Asset | Size | Role | Scored by the CI badge? |
|---|---:|---|---|
| Authoring corpus | 200 cases (202 lines) | Authored inputs and expected outputs; an AI agent checked 72 cases and changed 63 on [2026-12-24](evidence/2026-12-24-answer-key/README.md) | No |
| Offline replay fixtures | 28 JSON files | Fixture files scored in CI | Yes |
| Accepted baseline | 86.2% | Weighted field score on those 28 | Yes (compared, not recomputed as a live grade) |

The authoring corpus is **200 cases** (150 golden + 50 adversarial) stored in 202 JSONL lines:

- `evals/golden_set.jsonl` (151 lines: 150 cases plus one `_meta` row)
- `evals/adversarial_set.jsonl` (51 lines: 50 cases plus one `_meta` row)

Each JSONL file starts with a `_meta` object (`version: 2.0.0`). The 200-case figure is authoring coverage, not the measured denominator.

The 28-fixture score lives in `autoresearch/baseline.json`:

```json
"overall_score": 0.86218,
"case_count": 28
```

Call it the **replay score** or **weighted field score**. Do not call it accuracy or F1. Script output keys were renamed from `extraction_f1_*` to `field_acc_*` in 2026-09; artifacts recorded before that keep the old names.

Reproduce:

```bash
python scripts/eval_offline_replay.py --floor 0.85
```

## How the three eval files relate

```text
evals/golden_set.jsonl          151 lines  (150 cases + _meta)
evals/adversarial_set.jsonl      51 lines  (50 cases + _meta)
        \______________________________/
                      |
              200-case authoring corpus (202 lines)
              (labels, Promptfoo/Ragas inputs)
                      |
                      |  IDs overlap, separate files
                      v
autoresearch/eval_dataset_72.json   72 cases (51 golden + 21 adversarial)
        expected fields + case weights + critical_fields
                      |
                      |  script iterates this file
                      v
autoresearch/golden_responses/<id>.json   28 committed fixtures
        parsed_extraction is what gets scored
                      |
                      v
score_extraction(parsed, expected, critical_fields)
                      |
                      v
autoresearch/baseline.json   overall_score 0.86218, case_count 28
```

`scripts/eval_offline_replay.py` does **not** read the JSONL authoring files. It loads `autoresearch/eval_dataset_72.json`, looks up `autoresearch/golden_responses/<id>.json`, and scores `parsed_extraction` against `case["expected"]`.

Cases in the 72-file with no fixture are listed as **pending** and skipped. They are not scored as failures. `--min-cases` defaults to 28 so the committed fixture set cannot shrink silently.

`autoresearch/eval_dataset.json` is the original 28-case dataset. Its case IDs match the 28 fixture filenames exactly. `scripts/run_eval_ci.py` still loads that 28-case file. All 28 fixture IDs also appear in the JSONL authoring corpus (16 golden, 12 adversarial).

## Pipeline relation

Production extraction is a two-pass Claude pipeline (ADR-0003): Pass 1 extracts; Pass 2 runs only when confidence is below a per-type threshold.

CI offline replay does **not** run that pipeline. It does **not** call a live model. It scores committed fixture JSON against expected fields.

Optional paid paths (Promptfoo, Ragas, LLM-as-judge) run only when `ANTHROPIC_API_KEY` is present. They are skipped otherwise and are not the Eval Gate badge driver. See `.github/workflows/eval-gate.yml` (`offline` vs `live` jobs).

Intentional red demo of the gate: [PR #32](https://github.com/ChunkyTortoise/docextract/pull/32) (closed unmerged; the failing Offline replay job and its log are preserved in [eval-gate-proof.md](eval-gate-proof.md)).

## Scoring: `score_extraction`

Implementation: `autoresearch/eval.py`. The metric is the **weighted field score**.

The function scores every expected key. An extracted key that is not in `expected` and is not blank is added with weight 1.0 and score `0.0`. Blank means null, empty text, or a container of only blanks.

### Field weights

- Critical field (`key in critical_fields`): weight `2.0`
- Any other expected field: weight `1.0`

`critical_fields` come from the case record in `eval_dataset_72.json` (and the matching 28-case file).

### Scalars

`_score_scalar(extracted, expected)`:

| Expected | Extracted | Score |
|---|---|---|
| `None` | `None` or blank | `1.0` |
| `None` | any other value | `0.0` |
| non-null | `None` | `0.0` |
| number | the same number | `1.0` else `0.0` |
| string | string | normalized Levenshtein after `.strip()` |

Numeric rule: `abs(extracted - expected) < 1e-6`, which allows only for float arithmetic. It applies to every number: totals, unit prices, rates and quantities. Until 2026-12-28 a number up to 1% off earned full credit. String values that parse as float are accepted for numeric expected fields.

String similarity:

```text
sim = 1 - levenshtein(a, b) / max(len(a), len(b))
```

Empty vs empty is `1.0`.

### Exact critical fields

The weighted score gives partial credit for near text. `critical_exact` does not: it counts the critical fields that score exactly `1.0`. The replay reports it beside the score.

### Lists

`_score_list` matches rows one to one, choosing the pairing with the highest total `_score_list_item` score. The list score is that total divided by the length of the longer list.

- Empty expected list: `1.0` if the extracted value is blank, else `0.0`
- Missing or non-list extracted when expected is non-empty: `0.0`
- A missing row and an extra row each cost one full row; blank extracted rows are ignored

Inside a list item, an expected `None` is skipped when the extracted value is blank. Any other value there, or under a key the expected row does not have, counts as one wrong value.

### Per-case formula

```text
case_score = sum(w_k * s_k) / sum(w_k)

where for each key k in expected, plus each unexpected non-blank key:
  w_k = 2.0 if k is critical else 1.0
  s_k = list or scalar field score in [0.0, 1.0]
```

If `sum(w_k) == 0`, the function returns `0.0`.

### Overall formula (replay)

After each replayed case is scored, `eval_offline_replay.py` applies **case weights** from the dataset (`case["weight"]`):

```text
overall = sum(case.weight * case.score) / sum(case.weight)
```

The 28 fixture cases currently use weights `1.0` (15 cases), `0.8` (6), and `0.5` (7). The 72-case file also contains `2.0` weights on some pending (unfixtured) cases; those do not enter the published 28-case score.

The script rounds the combined overall to 4 decimal places, then:

1. Fails if replayed count `< --min-cases` (default 28)
2. Fails if overall `< --floor` (CI uses `0.85`)

Until 2026-12-28 a third rule failed a drop of more than 0.03 under the baseline. With a baseline of 0.86218 that is 0.8322, so the floor always failed first, and the rule was removed.

`scripts/run_eval_ci.py` uses a separate regression tolerance of `0.02` against the same `baseline.json`.

### Worked example (illustration only)

Not a measured result. One case, expected:

```text
invoice_number = "INV-001"   (critical, weight 2.0)
vendor_name    = "Acme"      (critical, weight 2.0)
notes          = "Net 30"    (not critical, weight 1.0)
```

Extracted: `invoice_number` matches, `vendor_name` is missing (`None`), `notes` matches.

```text
s_invoice = 1.0
s_vendor  = 0.0    # expected non-null, extracted None
s_notes   = 1.0

case_score = (2.0*1.0 + 2.0*0.0 + 1.0*1.0) / (2.0 + 2.0 + 1.0)
           = 3.0 / 5.0
           = 0.60
```

Null illustration on a single non-critical field: expected `None` and extracted `None` scores `1.0`; expected `None` and extracted `"Acme"` scores `0.0`.

## Fixture provenance

**Known (CI behavior):** the offline job does not call a model. It reads committed JSON.

**Known (file shape):** every file in `autoresearch/golden_responses/` currently has:

- `case_id`
- `model` (all 28 files store `claude-sonnet-4-6`)
- `recorded_at`
- `raw_response`
- `parsed_extraction` (this is what the scorer reads)

`scripts/benchmark.py` writes this same JSON shape from a live `extract()` call (side effect: `autoresearch/golden_responses/<id>.json`).

**Unconfirmed:** the origin of these 28 files. Nothing in this repository shows that they came from a model run, so treat them as test fixtures and their score as a test of the scorer only. This page makes no claim about how they were made. What the repository does show:

- No raw API log or request id is committed for any of them. For the same reason they carry no request hash: nobody can say which request they answer.
- Fourteen of the 28 (the twelve adversarial files, `doc_empty` and `doc_truncated`) equaled the expected values exactly until the answer key was corrected on 2026-12-24. Five still do.
- Twelve adversarial files store midnight UTC timestamps (`2026-03-24T00:00:00Z` or `2026-03-25T00:00:00Z`). Sixteen others store 1-minute increments on `2026-01-15`. Neither the stamps nor the stored `model` value establish how a file was made.
- Until 2026-12-23, `docs/eval-guide.md` showed a hand-written example of this shape that carried a model id and a timestamp. The guide now labels such a file as hand-written.

How to verify a given fixture:

1. Open `autoresearch/golden_responses/<id>.json` and inspect `model`, `recorded_at`, `raw_response`, `parsed_extraction`.
2. `git log -- autoresearch/golden_responses/<id>.json`
3. Compare the writer in `scripts/benchmark.py` (live `extract()`, `datetime.now(UTC).isoformat()`) with the committed stamp format.
4. For its score and the fields that lost credit, see [replay-results.md](replay-results.md), regenerated with `python3 scripts/eval_offline_replay.py --write-doc`.

Do not describe CI replay as a live two-pass Claude grade.

## Recorded-answer replay

`python scripts/replay_recorded.py` runs the 72 cases of the [recorded run](evidence/recorded-sonnet-5-6-iso-dates/README.md) through today's extractor with the real Anthropic and Instructor clients. Only HTTP is replaced. A saved answer is returned when the SHA-256 of today's whole request (model, system prompt, tools, settings, prompt and document) equals that of the recorded request. The first pass and the correcting pass send different requests, so each has its own hash.

It fails, inside the required `test` check, when:

1. A request has no recorded answer. The message names the case and the part that changed.
2. The score differs from the committed `replayed.json`, so a changed score always shows in the diff.
3. The score is below 0.85, or the recording covers fewer than 72 cases.
4. The app's default extraction models gain a model with no recorded run.

Limits:

- The score is **0.9357**, replayed through today's code. The run itself scored **0.9308**. The answers are the same; the code now refuses the `$` that made `adv_corrupted_pdf` invalid. It is not a new model result.
- It covers `claude-sonnet-5-6`, the model of the recorded run. The app's defaults, `claude-sonnet-4-6` and `claude-haiku-4-5-20251001`, have never been recorded.
- It covers text extraction and the correcting pass. The classifier, vision, citation and reflection prompts and `app/services/structured_extractor.py` have no recording.
- The tool description comes from Instructor, so a new Instructor release that words it differently also fails the check: the model would get another request.

## What this does NOT prove

- **A 200-case score.** The authoring corpus is not the replay denominator. There is no published 200-case score here.
- **Live model grade.** CI replay does not call Anthropic (or any other provider). A change to prompts or the extractor does not move the fixture score. The [recorded-answer replay](#recorded-answer-replay) is what stops an unmeasured prompt change.
- **Held-out freshness.** The 28 fixture files are not a fresh sample drawn at eval time. Procedure for a funded live run on an untouched partition (not run yet): [held-out-live-eval-protocol.md](held-out-live-eval-protocol.md). Two separate live runs on public documents, outside that protocol, got [10 of 30](evidence/2026-12-29-held-out/README.md) and, on 30 other documents, [13 of 30](evidence/2026-12-31-held-out-second/README.md) fully right.
- **The 44 pending cases in `eval_dataset_72.json`.** No fixture means not scored, not failed.
- **Generalization** to new vendors, layouts, languages, or document types outside these 28.
- **Cost or latency.** Those remain modeled until a metered `scripts/benchmark.py` artifact is committed (`docs/cost-model.md`).
- **F1 / precision / recall.** The metric is a weighted field score, even where an older recorded artifact says `extraction_f1_*`.

## Claim checklist

When citing eval results:

1. Name the command: `python scripts/eval_offline_replay.py --floor 0.85`
2. Name the artifact: `autoresearch/baseline.json` (`overall_score` 0.86218, `case_count` 28)
3. Name the metric: weighted field score (critical fields 2x), a regression test for the scorer
4. Name the denominator: 28 fixture files of unconfirmed origin
5. Keep the 200-case (202-line) corpus labeled as authoring coverage, not the measured population
