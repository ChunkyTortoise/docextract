# Recorded run: 72 text cases on claude-sonnet-5-6

Run on 2026-12-26 (PST) at commit `a9d7b6e`, with `scripts/recorded_run.py` ([runbook](../../runbooks/recorded-run.md)). One attempt per case, no fallback model.

| Measure | Result |
|---|---|
| Weighted field score, all attempts | 0.9112 |
| Cases with a perfect score | 20 of 72 |
| Cases that failed to run | 0 |
| Critical fields fully correct | 140 of 155 |
| Top-level numeric fields exactly correct | 154 of 154 |
| Brier score of the reported confidence (0 is best) | 0.0479, 72 of 72 cases |
| Latency per document, p50 and p95 | 3.7 s and 6.6 s |
| Cost at list prices | 0.557 USD for 72 cases, about 0.0077 USD each |

A three-case smoke run came first and cost 0.027 USD. Both runs together: 0.584 USD of the 5 USD cap.

## By document type

| Type | Cases | Mean score |
|---|---|---|
| Bank statement | 9 | 0.953 |
| Invoice | 27 | 0.938 |
| Receipt | 14 | 0.937 |
| Purchase order | 10 | 0.928 |
| Medical record | 8 | 0.877 |
| Identity document | 4 | 0.572 |

## What went wrong

- **Date format.** Of 112 expected dates, 89 matched exactly and 20 were the right date in another format, such as `25 MAR 1988` for `1988-03-25`. The prompt tells the model to copy each value exactly as it appears, and the answer key expects ISO dates, so the two disagree. With those 20 counted as right, the score would be 0.941. The published score is 0.9112. This is most of the identity document loss.
- **Notes.** The largest single source of lost points. The model writes long notes where the answer key expects a short one or none.
- **Currency.** Left blank in 6 cases where the answer key expects one.
- **Misread characters.** In the case with simulated OCR errors, the model copied `INV-2O24-OO7` and `15/O1/2O24` as written.

## The second pass

It ran on 4 of 72 cases, changed no field, and cost 0.014 USD. It runs only when the model reports low confidence. The model reported 0.95 or more on all four identity documents, which scored lowest, so none of them reached it. Four cases are too few to say what the pass would do on harder documents.

## Limits

The cases are synthetic text. The result says nothing about scans, PDFs or held-out documents. It is one run on one model, so there is no measure of variation between runs.

## Rescored on 2026-12-28

The scorer used to give full credit to a number up to 1% off. It now wants the exact number. No case changed, and the score is still 0.9112. `python3 scripts/rescore_recorded.py docs/evidence/recorded-sonnet-5-6/full` prints this, the exact critical fields and the calibration bins; `full/rescored.json` is its output.

## Files

`full/report.json` has every case. `full/raw/` has each request and response with its request id. `full/predictions/` has the parsed output. `ledger.json` has the spend counted against the cap.
