# Plan: one live accuracy run on 30 real documents

Written and pushed before the first model call. Nothing below changes after a result is seen: not the documents, the
answer key, the prompts or the scoring. If a scoring bug turns up later, both numbers are published and the bug is named.

## Question

How often does the shipped upload path store the right values for real invoices and receipts that this project had never
used, and does the second model pass earn its cost?

## Documents

30 documents, picked by the fixed rule in `select_documents.py` before any of them was opened. None was skipped.

| Set | Used | Candidates | What they are | License |
|---|---|---|---|---|
| VRDU ad-buy forms | 15 | 237 | US TV station invoices from public FCC files, 1 to 4 pages, PDFs with a text layer | CC BY 4.0 |
| CORD v2, test split | 15 | 100 | Phone photos of Indonesian shop receipts, names and dates blurred by the publisher | CC BY 4.0 |

Attribution: VRDU by Google Research (<https://github.com/google-research-datasets/vrdu>, license stated at
<https://research.google/blog/advances-in-document-understanding/>); CORD by NAVER CLOVA
(<https://github.com/clovaai/cord>). `documents.json` holds the pinned versions, ids and file hashes. The files are not
in this repository.

Both sets are public, so the models may have seen them in training. "Held out" here means only that this project had
not used them.

## Answer key

`answer_key.json` was made from the page images and compared with the labels of the sets. An AI agent read every
document by eye before any model output existed. **No person has checked it yet.** `HUMAN_CHECK.md` is a ten-minute check
of five documents for a person.

Rules used for the key:

- **Invoice total** is the amount due after the agency's commission. 14 of the 15 invoices also print a larger gross
  total. The app's prompt does not say which one `total_amount` means, so returning the gross amount is counted as wrong
  and also reported as its own count.
- **Customer** may be the advertiser or the billed agency, and **vendor** may be the station or its owner, in any form
  printed on the page. The key lists every accepted name.
- **Receipt amounts** such as 25.000 mean twenty-five thousand. An answer of 25.0 is wrong.
- **Receipt items** are the printed line totals that are not zero, as a set. Item names are not scored.
- Merchant, date and receipt number are not scored for receipts, because the publisher blurred them. Currency is not
  scored, because the app has no code for Indonesian rupiah.
- One invoice is billed to a private person. The name and street address are replaced by markers in every committed file.

## Scoring

`scoring.py`, 135 fields: 5 per invoice (number, date, vendor, customer, total) and 4 per receipt (item totals,
subtotal, tax, total).

- Money must match to the cent. Dates must be the exact ISO date. Invoice numbers must match exactly, ignoring case.
  Names ignore case, spaces and punctuation, and nothing else.
- A field that is not printed is right only when the answer is empty or 0. Results also show the score on printed
  fields alone, so empty answers cannot hide behind this rule.
- A failed job, or a document filed under the wrong type, gets every field wrong.
- What is scored is the stored record, not the model's reply.

This is stricter than `score_extraction` in `docs/held-out-live-eval-protocol.md`, which gives partial credit. That
protocol also asks for a partition manifest and a larger private set. This run does not claim to meet it.

## Reported numbers

Every one comes from `python scripts/held_out_live.py score` on the committed `run.json`.

1. Documents fully right, with a 95% Wilson interval. This is the headline.
2. Fields right, overall and per field, with a 95% interval from 10,000 redraws of whole documents (seed 20261229).
3. Invoices and receipts apart, since they fail for different reasons.
4. Share sent to review, and which wrong documents were **not** sent to review.
5. Cost and time per document. Time is on one laptop, with a stand-in for the embedding step.

## Main comparison: one pass against two

The same documents, fields right with the second pass minus fields right without it, with the interval above. An exact
McNemar test on fully right documents is reported beside it.

The second pass runs only when the model reports low confidence. The one-pass result is computed offline: the same
documents go through the same path with the second pass turned off, answered only by the saved replies. Both settings
therefore share the same first answer, and any difference comes from the second pass.

**It counts against the second pass** if it cost money and did not fix more fields than it broke. If it ran on fewer than
five documents, the result says that this run cannot judge it.

30 documents is small. At 15 of 30 right, the 95% interval is 33% to 67%. A small difference proves nothing at this size.

## Known before the run

Found by reading the code and by the free dry run, with no model call:

- `app/services/preprocessor.py`, `_deskew`, can turn an upright photo on its side before the text is read. On the commit
  of this plan, 3 of 15 receipts reach the model with no text at all, and 12 of 15 with fewer than 100 letters and digits.
  Unless a fix is on `main` at run time, the receipt half mostly measures this bug.
- That bug was found while checking the text read from 4 receipts, before any model output existed. All 4 are among
  the 30: `cord-v2-test-003`, `007`, `017` and `018`. So if a fix is in the tested code, the receipts are not a blind
  test of that fix, and the results page says so. The fix is built in another session. Its tests use generated pages.
  The session that assigned it reports that it was built and tuned on other pages. This lane read the tests only.
- The app sends the model the first 8,000 characters. In 3 of 15 invoices the amount due comes after that point.
- `app/services/image_extractor.py`, `_extract_with_tesseract`, sorts words by their exact top edge before it groups them
  into lines, so words on one line of a photo can reach the model in the wrong order. No fix for this is expected before
  the run.

The results page says which of these were fixed before the run, if any.

## The run

- **Code:** `main` once it holds all three fixes below, or `main` as it stands at 6 PM PST on 2026-12-29, whichever
  comes first, merged into this branch. If the rotation fix is not on `main` by then, the run goes ahead and the
  results page says plainly that scans are affected by the bug.
- **Models:** `claude-haiku-4-5-20251001` to classify and `claude-sonnet-4-6` to extract, the shipped defaults. Fallback
  to the other model is off, so the results never mix models.
- **Path:** the real upload route, parser, OCR, classifier, extractor, validator and worker function. In memory instead of
  real: the database, Redis and file storage. Replaced by a stand-in: the embedding call, which runs after extraction.
- **One run.** One document goes first. A document is never paid for twice, also after a crash.

### Tested code

Filled in and pushed after `main` is merged and before the first model call. Nothing else in this plan is edited then.

| What | Value |
|---|---|
| `main` commit | `dad7b8dd5b3fc8ed69b76e5cf1e9e78801a95a5c` |
| Holds pull request 139 (documents not read to the end go to review) | yes, `4ec9c47` |
| Holds pull request 141 (scanned page with a typed header) | yes, `dad7b8d` |
| Holds the rotation fix (`_deskew`) | yes, `673caf8`, pull request 142 |

## Stop rule

- Hard cap of 5.00 USD for everything: first document, retries and restarts. Before each call its worst possible price
  must still fit. The dry run expects 0.91 USD for one pass and at most 1.42 USD with a second pass on every document.
- Any rejected request, such as an empty balance or a refused key, stops the run. No other key, provider or account is
  tried, and nothing is topped up.
- If the run stops early, the documents that did not run are listed and the numbers cover only those that did.
- The result is published either way.

## Repeat it

```bash
python scripts/held_out_live.py dry-run
python scripts/held_out_live.py score
python -m pytest evals/held_out_live/test_held_out_live.py --no-cov
```

`score` needs only the committed files. The dry run needs the documents: put the VRDU `dataset.jsonl.gz` and the CORD
`test.parquet` named in `documents.json` under `data/vrdu/` and `data/cord/`, then run `select_documents.py`. CI does not
run the tests in this folder.
