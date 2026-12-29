# Five made-up invoice and order pairs, read from PDF

Run on 2026-12-28 (PST) at commit `376ed44`, with `scripts/check_invoice_po_pdfs.py` on `claude-sonnet-5-6`. One full run, no fallback model, no repeat.

| Measure | Result |
|---|---|
| Pairs with the expected comparison result | 5 of 5 |
| Documents read | 10 of 10 |
| Printed header and line fields read differently | 0 |
| Cost of the full run at list prices | 0.0531 USD |
| Cost with the one-document check before it | 0.0627 USD, under a 1.00 USD cap |

The pairs are `clean`, `price`, `quantity_over`, `extra_charge` and `size` from [`cases.json`](../../../examples/invoice_po/cases.json). A pair counts only when the line results, the extra amount and the review flag all match, and reading raised no warning.

## Limits

This shows that the path from PDF to comparison works on a live model. It is not an accuracy figure for real invoices:

- The PDFs were made by the script, all with one simple layout, real text and one or two lines.
- No scan, photo, handwriting, long invoice or supplier's own layout was tested.
- It is one run on five pairs chosen by someone who knows the rules.

## Files

`full/report.json` has every pair, the data read and the misses. `full/raw/` has each request and response. `check/` is the one-document cost check, and `ledger.json` has the spend counted against the cap.
