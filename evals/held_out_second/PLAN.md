# Plan: a second live accuracy run, on 30 more real documents

Written and pushed before the first model call. Nothing below changes after a result is seen: not the documents, the
answer key, the prompts or the scoring. If a scoring bug turns up later, both numbers are published and the bug is named.

The method is the one in [`evals/held_out_live/PLAN.md`](../held_out_live/PLAN.md). This file states what is the same in
short, and everything that differs.

## Question

The first run (2026-12-29) got 10 of 30 documents fully right. Fixes were then made from what it showed, and the photo
fix was tuned on its 15 receipts. So those 30 documents can no longer test the fixes. How often does the app store the
right values on documents that neither the project nor the fixes have seen?

## Documents

The next 15 of each set in the same fixed order, documents 16 to 30 (`select_documents.py --second`). The order is a
hash, set before the first run. None was skipped, and none is in the first run.

| Set | Used | Candidates | License |
|---|---|---|---|
| VRDU ad-buy forms (US TV station invoices, 1 to 4 pages) | 15 | 237 | CC BY 4.0 |
| CORD v2, test split (phone photos of Indonesian receipts) | 15 | 100 | CC BY 4.0 |

Attribution: VRDU by Google Research (<https://github.com/google-research-datasets/vrdu>), CORD by NAVER CLOVA
(<https://github.com/clovaai/cord>). `documents.json` holds the pinned versions, ids and hashes. The files are not in
this repository. Both sets are public, so the models may have seen them in training.

## Answer key

`answer_key.json` was made from the page images by AI agents, before any model output existed, and then compared with the
labels of the sets. No scored value differs from a label. The invoice number, date and amount due have no label.
**No person has checked it.** The agent that runs this looked again at the eight entries
marked as unsure.

The rules are those of the first plan. Rulings made before the run:

- **Two KOB invoices** (`vrdu-e8afd93c`, `vrdu-b34fc957`) print "Net Amount Due" after commission, then add a local tax and
  print "Amount Due". The key holds the last one, 527.24 and 2416.13.
- **A vendor name that is in the PDF text but clipped on the page** is accepted here. The first run did not accept it, and
  that cost three fields. It matters for one document, `vrdu-9736d40e` ("Sinclair Broadcast Group Inc c/o WVAH"). If the app
  returns that name, the result also says what the score is without it.
- **Receipts that print the item sum beside "ITEMS :n"** (`cord-v2-test-036`, `051`, `096`) have that sum as their subtotal.
- **`cord-v2-test-092`** has two lines blurred by the publisher. Subtotal and tax are keyed as not readable.
- Where the shop rounds the total, the key follows the print.

Names of contact persons at firms stay as in the public files. No invoice here is billed to a private person.

## Scoring and reported numbers

`evals/held_out_live/scoring.py`, unchanged: 135 fields. The headline is documents fully right, with a 95% Wilson interval.
Then fields right, invoices and receipts apart, wrong documents that were **not** sent to review, one pass against two,
cost and time.

**Comparison with the first run.** The two runs use different documents, and several fixes landed between them. So the
comparison is two independent shares side by side, each with its interval. It cannot say which fix did what. With 30
documents each, only a large change is visible: against 10 of 30, a result needs about 18 of 30 before a two-sided Fisher
exact test gives p under 0.1. A smaller difference is reported as "no clear change", whichever way it points.

## Known before the run

- Found by the free dry run: 15 of 15 receipts give the model some text, and 6 of 15 give fewer than 100 letters and digits. The
  publisher blurred the headers, so short text is partly expected.
- 1 of 15 invoices is longer than 8,000 characters, the old limit. So this run says little about the long-document fix
  (pull request 151).
- Words on one line of a photo can still reach the model in the wrong order.

## The run

- **Models:** `claude-haiku-4-5-20251001` to classify and `claude-sonnet-4-6` to extract, the shipped defaults. Fallback to the
  other model is off.
- **Path:** the real upload route, parser, OCR, classifier, extractor, validator and worker function. In memory: database,
  Redis, file storage. Replaced by a stand-in: the embedding call, which runs after extraction.
- **One run.** One document goes first. A document is never paid for twice.

### Tested code

| What | Value |
|---|---|
| `main` commit | `8e5cd2feb037b468aae341f4250e052ecf79c92f` |
| Holds, since the first run | pull requests 143, 146, 147, 149, 150, 151, 152, 153 |

## Stop rule

- Hard cap of 3.00 USD for everything: first document, retries and restarts. Before each call its worst possible price
  must still fit. The dry run expects 0.92 USD with one pass and 1.44 USD with a second pass on every
  document. If every call were as long as allowed it would be 8.38 USD, so the cap could stop the run early, though that is
  unlikely.
- Any rejected request, such as an empty balance or a refused key, stops the run. No other key, provider or account is
  tried, and nothing is topped up.
- If the run stops early, the documents that did not run are listed and the numbers cover only those that did.
- The result is published either way.

## Repeat it

```bash
python scripts/held_out_live.py dry-run --second
python scripts/held_out_live.py score --second
```

`score` needs only the committed files. The dry run needs the documents: put the VRDU `dataset.jsonl.gz` and the CORD
`test.parquet` under `data/vrdu/` and `data/cord/`, then run `python evals/held_out_live/select_documents.py --second`.
