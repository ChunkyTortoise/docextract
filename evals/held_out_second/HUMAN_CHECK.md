# Check five answers by eye (about ten minutes)

An AI agent made the answer key by reading every page. No person has checked it yet. These five are the first three
invoices and the first two receipts in the fixed document order, so nobody chose the easy ones.

Open each file, compare it with the table, and write yes or no. If a value is wrong, write what the page says.
For an invoice, the total is the amount due after the agency's commission, not the gross amount.
Document 3 prints a local tax after the commission, and the key uses the last "Amount Due" line.

Open all five from the repository root:

```bash
open evals/held_out_second/data/docs/vrdu-d0af75ac-1258-3235-7f52-b3bf4fbaeb31.pdf evals/held_out_second/data/docs/vrdu-37d58dcd-aab1-4d83-8a0c-035cf3b3925b.pdf evals/held_out_second/data/docs/vrdu-e8afd93c-9910-0551-6596-b6b8567dd01b.pdf evals/held_out_second/data/docs/cord-v2-test-052.png evals/held_out_second/data/docs/cord-v2-test-001.png
```

## 1. `vrdu-d0af75ac-1258-3235-7f52-b3bf4fbaeb31.pdf` (2 pages)

| Field | Key | Matches the page? |
|---|---|---|
| invoice_number | 1607859-2 | |
| invoice_date | 2020-05-31 | |
| vendor_name | WSAZ or WSAZ 3 or WSAZ 3 HD | |
| customer_name | Justice for Governor or FP1 Strategies Inc or FP1 Strategies | |
| total_amount | 5015.00 | |

## 2. `vrdu-37d58dcd-aab1-4d83-8a0c-035cf3b3925b.pdf` (3 pages)

| Field | Key | Matches the page? |
|---|---|---|
| invoice_number | 1927837-1 | |
| invoice_date | 2020-01-26 | |
| vendor_name | WZZM or WZZM 13 or WZZM 13 ABC or TEGNA | |
| customer_name | POL/ Michael Bloomberg / D / PRES / US or Michael Bloomberg or Mike Bloomberg 2020 Inc or Mike Bloomberg 2020 or Assembly / POL or Assembly | |
| total_amount | 1287.75 | |

## 3. `vrdu-e8afd93c-9910-0551-6596-b6b8567dd01b.pdf` (1 page)

| Field | Key | Matches the page? |
|---|---|---|
| invoice_number | 387060-1 | |
| invoice_date | 2020-05-31 | |
| vendor_name | KOB or KOB 4 | |
| customer_name | Conservation Voters New Mexico or Targeted Platform Media LLC or Targeted Platform Media | |
| total_amount | 527.24 | |

## 4. `cord-v2-test-052.png` (1 page)

| Field | Key | Matches the page? |
|---|---|---|
| item_totals | 20000, 20000 | |
| subtotal | 40000 | |
| tax_amount | not printed | |
| total | 40000 | |

## 5. `cord-v2-test-001.png` (1 page)

| Field | Key | Matches the page? |
|---|---|---|
| item_totals | 17500, 46000, 27500 | |
| subtotal | not printed | |
| tax_amount | not printed | |
| total | 91000 | |

Checked by: ____________  Date: ____________
