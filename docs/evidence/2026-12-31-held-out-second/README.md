# Second live run on 30 new real documents: 13 of 30 fully right

One live run on 2026-12-31 through the real upload path. Neither the project nor its fixes had used these invoices and
receipts before. The [plan](../../../evals/held_out_second/PLAN.md) was pushed before the first model call.

| | Right | Share | 95% interval | First run (2026-12-29) |
|---|---|---|---|---|
| **Documents with every scored field right** | **13 of 30** | **43%** | **27% to 61%** | 10 of 30, 19% to 51% |
| Fields, all | 102 of 135 | 76% | 64% to 86% | 94 of 135, 57% to 81% |
| Fields, 15 invoices (PDFs) | 66 of 75 | 88% | 80% to 95% | 64 of 75, 77% to 93% |
| Fields, 15 receipts (phone photos) | 36 of 60 | 60% | 40% to 78% | 30 of 60, 30% to 68% |

Fully right: 8 of 15 invoices and 5 of 15 receipts.

**No clear change from the first run.** 13 against 10 is well inside chance (two-sided Fisher exact test, p = 0.60). The plan said
before the run that about 18 would be needed. The documents differ between the runs too, so this cannot say whether the fixes
made in between helped. Receipts still need a person to check every one.

**Fewer wrong documents got past review: 1 of 17, against 5 of 20.** The price is more review: 24 of 30 documents were sent,
against 21. Of those 24, 16 were wrong and 8 were right. All 15 receipts were sent in both runs.

## Limits

- 30 documents is a small sample, and the intervals are wide. It says nothing about other kinds of document.
- AI agents made the answer key by reading each page. **No person has checked it.**
  [`HUMAN_CHECK.md`](../../../evals/held_out_second/HUMAN_CHECK.md) is a short check of five documents.
- Both document sets are public, so the models may have seen them in training.
- The plan accepts a vendor name that is in the PDF text but clipped on the page. The app returned it for one document,
  `vrdu-9736d40e`. Without that ruling the result is 101 of 135 fields and still 13 of 30 documents.
- Times are from one laptop, with a stand-in for the embedding step. The database, Redis and file storage were in memory.

## What went wrong

**Invoices: 9 wrong fields.**

- **2 totals are the gross amount, not the amount due** (`vrdu-c0aae421`, 21,100.00 for 17,935.00, and `vrdu-d112d83b`, 1,160.00 for
  986.00). "Net Amount Due" was in the text both times. The first run had no such miss. Both went to review.
- 4 vendor names and 1 customer name join two names that the key lists apart, such as "KPTH / Sinclair Broadcast Group Inc".
  They are scored as wrong, as planned. A looser rule that accepted them would give 16 of 30, but it would be chosen after
  seeing the answers, so it is not the result.
- 1 vendor name is the buying agency, with the station in brackets (`vrdu-26815c68`). This is the one wrong document that was
  not sent to review.
- 1 invoice number is the value of another box (`vrdu-9736d40e`). The check added after the first run sent it to review.

**Receipts: 24 wrong fields.**

- 12 are on 3 receipts filed as "unknown", which get no extraction. The text read from those photos was badly damaged.
- 6 are 1,000 times too small, on 2 receipts: 40.000 rupiah became 40.0. The amounts were read correctly from the photo, so the
  fault is in how they were understood. One of the six is a subtotal that the key marks as not readable.
- 5 come from misread digits on 4 receipts, such as 22,728 read as 22,128.
- 1 is a subtotal that is not printed.

**Long documents.** One invoice (`vrdu-37d58dcd`) is longer than the old limit of 8,000 characters, and its amount due comes after that
point. It came back fully right. One document does not show how well the higher limit works.

## Review

Sent to review: 9 of 15 invoices (6 wrong, 3 right) and all 15 receipts (10 wrong, 5 right).

## One pass against two

| | One pass | Two passes (shipped) |
|---|---|---|
| Documents fully right | 13 of 30 | 13 of 30 |
| Fields right | 99 of 135 | 102 of 135 |
| Sent to review | 24 | 24 |
| Wrong and not sent to review | 1 | 1 |
| Cost per document | 0.028 USD | 0.036 USD |
| Median time per document | 13.1 s | 23.9 s |

The second pass ran on 13 documents. It fixed three fields, all on one receipt, broke none, and made no further document fully
right. The 95% interval of the difference in fields is 0 to +6.9 points. Together with the first run, where it fixed one field and
broke one, there is still little sign that it earns its cost.

## The run

- **Code:** commit `cd3d2b5b4eb38b69193b39541d300f32da4e6370`, which holds `main` at `8e5cd2f`.
- **Models:** `claude-haiku-4-5-20251001` to classify and `claude-sonnet-4-6` to extract, the shipped defaults.
- **Cost:** 1.07 USD for 73 calls, under a hard cap of 3.00 USD. No document failed, and the run was not stopped. One document went
  first and the rest followed on the same commit. Three extra calls came from receipts where the model answered "IDR", a
  currency code the app does not accept.

## Files and how to check the numbers

- `run.json`: the manifest, the spend and the stored record of every document in both settings.
- `raw/`: every request and reply.
- `results.json`: written by `score`. `explain.py` was written after the run for the extra counts on this page. It changes no score.

```bash
python scripts/held_out_live.py score --second
python docs/evidence/2026-12-31-held-out-second/explain.py
```

Documents: VRDU by Google Research and CORD by NAVER CLOVA, both CC BY 4.0. The files themselves are not in this repository.
