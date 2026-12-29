# Live accuracy on 30 real documents: 10 of 30 fully right

One live run on 2026-12-29 through the real upload path, on invoices and receipts this project had not used before.

| | Right | Share | 95% interval |
|---|---|---|---|
| **Documents with every scored field right** | **10 of 30** | **33%** | **19% to 51%** |
| Fields, all | 94 of 135 | 70% | 57% to 81% |
| Fields, 15 invoices (PDFs) | 64 of 75 | 85% | 77% to 93% |
| Fields, 15 receipts (phone photos) | 30 of 60 | 50% | 30% to 68% |

Fully right: 7 of 15 invoices and 3 of 15 receipts. This is a weak result. On phone photos of receipts the app is not usable without a
person checking every one. Counting only fields that are printed on the page, 81 of 119 are right.

**The second model pass did not earn its cost.** It ran on 14 documents, fixed one field, broke one, and added 0.28 USD to a
0.78 USD run. By the rule written before the run, that counts against it.

## Limits

- 30 documents is a small sample, and the intervals above are wide. It says nothing about other kinds of document.
- An AI agent made the answer key by reading each page. **No person has checked it.** `evals/held_out_live/HUMAN_CHECK.md` is a
  ten-minute check of five documents.
- Both document sets are public, so the models may have seen them in training.
- The receipts are not a blind test of the photo rotation fix (pull request 142). That bug was found on 4 of these 15 receipts,
  before any model output existed. The author of the fix reports tuning it on drawn pages and six made-up PDFs, and opening none
  of these documents.
- Times are from one laptop, with a stand-in for the embedding step. The database, Redis and file storage were in memory.

## What went wrong

**Receipts: the text was mostly lost before the model saw it.** With the rotation fix in, 2 of 15 photos still gave no text and
9 of 15 gave fewer than 100 letters and digits (3 and 12 before the fix, from the plan).

- 5 receipts were filed as "unknown" and got no extraction. That is 20 of the 30 wrong receipt fields.
- Misread digits explain 5 of the other 10. On one receipt 156,000 was read as 186,000 for the item and 146,000 for the subtotal. On
  another, 13,000 became 3,000, the 12,000 line was lost, and the total of 54,000 reached the model as "5¢ ,000" and came back
  empty. On a third, a total of 63,000 became 63,009.
- One receipt came back 1,000 times too small: 25.000 rupiah became 25.0. That is 2 fields.
- The last 3: category sums were added to the list of items, item prices were missing from the text, and a subtotal was given
  that is not printed.

**Invoices: 11 wrong fields.**

- 3 totals came back empty. The app sends the model the first 8,000 characters, and the amount due came later. All three went
  to review.
- 4 invoice numbers are wrong. In three, the model took the value of another box, "Est/External #". In one, the text the app read lacks
  the "-1" at the end.
- 4 vendor names are wrong. Three of them are "Sinclair Broadcast Group Inc c/o WXLV", which is what the PDF text says. On the
  visible page "Group Inc" is cut off, so the key, made from page images, does not list it. The key was not changed. If those
  three counted, the result would be 97 of 135 fields and still 10 of 30 documents.

No invoice returned the gross amount in place of the amount due.

**Known fault, not fixed:** words on one line of a photo can come out in the wrong order (`_extract_with_tesseract`). The saved text
shows it in several receipts. It may have added to one miss, where 25.000 was read as "000 25.". On the same receipt "5. 000" was
in the right order and was also read as 5, so word order alone does not explain it.

## Review

21 of 30 documents were sent to review: 15 of the 20 wrong ones and 6 right ones. All 15 receipts were sent.

**5 wrong documents were not sent to review**, all invoices: `vrdu-1d216cea`, `vrdu-d49f6141`, `vrdu-ca356a4b`, `vrdu-a451f1d4` and
`vrdu-5f244e75`. Four hold a wrong invoice number. The fifth has only a vendor name that does not match the key.

## One pass against two

| | One pass | Two passes (shipped) |
|---|---|---|
| Documents fully right | 11 of 30 | 10 of 30 |
| Fields right | 94 of 135 | 94 of 135 |
| Sent to review | 22 | 21 |
| Wrong and not sent to review | 4 | 5 |
| Cost per document | 0.026 USD | 0.035 USD |
| Median time per document | 20.6 s | 24.5 s |

The difference in fields is 0, with a 95% interval of -2.3 to +2.2 points (exact McNemar test on whole documents: p = 1.0). The second pass
fixed one invoice total and turned a right receipt total of 63,000 into 63,009. In 5 of its 14 replies the app refused some values.
Both settings share the same first answers, as the plan explains, so this says nothing about changes from one run to the next.

## The run

- **Code:** commit `6715dd1ba6136bd717875b7fe1e908b5a70e5178`, which holds `main` at `dad7b8d` with pull requests 139, 141 and 142.
- **Models:** `claude-haiku-4-5-20251001` to classify and `claude-sonnet-4-6` to extract, the shipped defaults.
- **Cost:** 1.06 USD for 71 calls, under a hard cap of 5.00 USD. No document failed, and the run was not stopped. One document went
  first and the rest followed on the same commit. Two extra calls came from receipts where the model answered "IDR", a currency
  code the app does not accept.
- **Plan:** [`evals/held_out_live/PLAN.md`](../../../evals/held_out_live/PLAN.md), pushed before the first model call. It holds the document
  sources, licenses, scoring rules and stop rule.

## Files and how to check the numbers

- `run.json`: the manifest, the spend and the stored record of every document in both settings.
- `raw/`: every request and reply. One private person's name and street address are replaced by markers.
- `results.json`: written by `score`. `explain.py` was written after the run for the extra counts on this page. It changes no score.

```bash
python scripts/held_out_live.py score
python docs/evidence/2026-12-29-held-out/explain.py
```

Documents: VRDU by Google Research and CORD by NAVER CLOVA, both CC BY 4.0. The files themselves are not in this repository.
