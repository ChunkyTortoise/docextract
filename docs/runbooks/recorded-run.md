# Recorded run: 72 cases on one model, under a spend cap

Status: run twice on 2026-12-26 ([first results](../evidence/recorded-sonnet-5-6/README.md), [second, after a prompt change](../evidence/recorded-sonnet-5-6-iso-dates/README.md)). On 2026-12-24 the answer key was corrected from the case texts ([every change](../evidence/2026-12-24-answer-key/README.md)), and all 72 cases now pass the check in step 2 below.

`scripts/recorded_run.py` sends the 72 text cases in `autoresearch/eval_dataset_72.json` through the real extractor on `claude-sonnet-5-6`, one attempt per case. It is a paid run and needs the owner's approval. The approved limit is 5 USD in total, smoke run and retries included. The script refuses a higher `--max-usd`.

## Before the run

1. The scorer fix and the price table are merged, and the checkout has no uncommitted changes. The script refuses a dirty checkout.
2. Every expected answer scores 1.0 when it goes through the schema of its own document type. The script checks all 72 cases before the first call, also with `--limit`, and names the cases that fail. A model can only answer in the fields of the schema, so a case that fails would measure the answer key and not the model. Fix the answer key; do not remove the check.
3. The owner sets `ANTHROPIC_API_KEY` in the environment. The key is never written to a file.
4. Prices in `app/services/cost_tracker.py` match the [price page](https://platform.claude.com/docs/en/about-claude/pricing). They were checked on 2026-12-23.

## Run

```bash
RUN=docs/evidence/recorded-sonnet-5-6
python scripts/recorded_run.py --limit 3 --output-dir $RUN/smoke --ledger $RUN/ledger.json
python scripts/recorded_run.py --output-dir $RUN/full --ledger $RUN/ledger.json
```

Read `$RUN/smoke/report.json` before the second command. Go on only if it has no errors and no `stopped` reason. Use the same ledger for both, because it carries the spend from one run to the next. Do not delete it to continue after a stop.

Exit codes: 0 all cases succeeded, 1 some cases failed, 3 the guard stopped the run.

## After the run

The required `test` check replays one recording through the current code and fails when the extraction prompt, a schema or the model has changed since. To make a new full run the one it replays, set `RECORDING` in `scripts/replay_recorded.py` to its directory, run `python scripts/replay_recorded.py --write`, and commit the recording, `replayed.json` and the code change together. Never edit a recorded file to make the check pass.

## How the cap works

- `scripts/spend_guard.py` hooks the HTTP client, so it sees every attempt, SDK and Instructor retries included.
- Before a request leaves, its worst possible price goes into the ledger on disk. A request that could pass the cap is not sent.
- When the response reports its usage, the real price replaces the worst case. Cache writes and reads have their own prices.
- A timeout or a server error stays counted at its worst case, because its real price is unknown. The counted total can therefore be higher than the bill.
- The run stops at once on a call it cannot price, on a response from another model, and on a rejected request (HTTP 4xx except 408, 409 and 429).

## What is saved

| File | Content |
|---|---|
| `manifest.json` | Commit, model, cap, dataset hash, prompt fingerprint, prices and package versions, written before the first call |
| `raw/NNNN.json` | Each request body and raw response body, with its request id and price. No headers, so no key |
| `predictions/<case>.json` | The parsed extraction of each case, failures included |
| `report.json` | Score with failed cases as zero, errors, cases not run, p50 and p95 latency, measured and counted USD |

Publish the score even if it is lower than expected. These cases are synthetic text, so the result says nothing about scans, PDFs or held-out documents.
