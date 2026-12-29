# Second recorded run: the same 72 cases after the ISO date prompt

Run on 2026-12-26 (PST) at commit `e1ad384`, with `scripts/recorded_run.py`. The model, cases, answer key and scorer are the same as in the [first run](../recorded-sonnet-5-6/README.md). The only application change between the two is the prompt, which now asks for `YYYY-MM-DD` dates. One attempt per case, no fallback model.

| Measure | First run | This run |
|---|---|---|
| Weighted field score, all attempts | 0.9112 | **0.9308** |
| Cases with a perfect score | 20 of 72 | 20 of 72 |
| Cases that failed | 0 | 1 |
| Top-level dates that match exactly | 89 of 112 | 109 of 112 |
| Critical fields fully correct | 140 of 155 | 145 of 155 |
| Brier score of the reported confidence (0 is best) | 0.0479 | 0.0377 |
| Top-level numeric fields exactly correct | 154 of 154 | 154 of 154 |
| Currency left blank where one is expected | 6 | 10 |
| Latency per document, p50 and p95 | 3.7 s and 6.6 s | 3.8 s and 6.4 s |
| Cost at list prices | 0.557 USD | 0.565 USD |

21 cases scored higher, 14 lower and 37 the same.

## By document type

| Type | Cases | First run | This run |
|---|---|---|---|
| Bank statement | 9 | 0.953 | 0.976 |
| Receipt | 14 | 0.937 | 0.959 |
| Purchase order | 10 | 0.927 | 0.920 |
| Invoice | 27 | 0.938 | 0.914 |
| Identity document | 4 | 0.572 | 0.889 |
| Medical record | 8 | 0.877 | 0.882 |

These are plain means. The headline score weights the cases.

## What changed

- **Dates.** No expected top-level date came back in another format. Three still miss: two were left blank, and one change order returned its original order date.
- **The failed case.** On `adv_corrupted_pdf`, the first pass returned a valid answer with no currency. The second pass then set the currency to `$`, which the schema rejects, so the whole answer was marked invalid and scores zero. It scored 0.75 in the first run. This is most of the drop for invoices.
- **Currency.** Blank in 10 cases, up from 6. One run each cannot show whether the new prompt caused that or whether it is variation between runs.

## The second pass

It ran on 4 of 72 cases in both runs and cost 0.017 USD here. It changed one field in this run, and that change made the answer invalid.

## Limits

The cases are synthetic text, and the prompt was changed after reading the first run on these same cases, so this is not a held-out result. It is one run per prompt, so small differences may be chance.

## Rescored on 2026-12-28

The scorer used to give full credit to a number up to 1% off. It now wants the exact number. No case changed, and the score is still 0.9308. This table said 147 critical fields until then: it counted two from the failed answer, which now count as wrong.

The Brier score compares the confidence the model gave with the score its answer got. All 72 cases report one. 68 of them say 0.8 or more, on average 0.958, and score 0.939 on average. The two blank documents report 0.0 and score 1.0, because an empty answer is the right one. This is one run on synthetic text.

`python3 scripts/rescore_recorded.py docs/evidence/recorded-sonnet-5-6-iso-dates/full` prints all of this; `full/rescored.json` is its output.

## Replayed through today's code

The same 76 recorded answers, read by the code of 2026-12-28, score **0.9357**, with 147 of 155 critical fields right. This is not a new model result; the run scored 0.9308. One case changed: the correcting pass on `adv_corrupted_pdf` still sets the currency to `$`, but the code now refuses that value and keeps the first answer, which scores 0.75.

`python3 scripts/replay_recorded.py` checks this and `full/replayed.json` is its output. The required CI check runs it, and fails when the extraction prompt, schema or model no longer matches the recorded requests.

## Files

`full/report.json` has every case. `full/raw/` has each request and response with its request id. `full/predictions/` has the parsed output. `ledger.json` has the spend counted against this run's 1 USD cap.
