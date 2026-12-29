# Check five answers by eye (about ten minutes)

An AI agent made the answer key by reading every page. No person has checked it yet. These five are the first three
invoices and the first two receipts in the fixed document order, so nobody chose the easy ones.

Open each file, compare it with the table, and write yes or no. If a value is wrong, write what the page says.
For an invoice, the total is the amount due after the agency's commission, not the gross amount.

Open all five from the repository root:

```bash
open evals/held_out_live/data/docs/vrdu-e35e4852-2bb2-3d9f-5201-52b5cf13ff96.pdf evals/held_out_live/data/docs/vrdu-eff55361-0e39-53a1-da0b-a337a361b66b.pdf evals/held_out_live/data/docs/vrdu-1d216cea-0c6e-d344-1d03-b39f9184ac43.pdf evals/held_out_live/data/docs/cord-v2-test-070.png evals/held_out_live/data/docs/cord-v2-test-078.png
```

## 1. `vrdu-e35e4852-2bb2-3d9f-5201-52b5cf13ff96.pdf` (4 pages)

| Field | Key | Matches the page? |
|---|---|---|
| invoice_number | 250020137 | |
| invoice_date | 2020-05-10 | |
| vendor_name | WJZ-TV or WJZ | |
| customer_name | Friends of Sheila Dixon or Screen Strategies Media | |
| total_amount | 12856.25 | |

## 2. `vrdu-eff55361-0e39-53a1-da0b-a337a361b66b.pdf` (4 pages)

| Field | Key | Matches the page? |
|---|---|---|
| invoice_number | 2007974-1 | |
| invoice_date | 2020-05-03 | |
| vendor_name | WBAL-TV11 or WBAL | |
| customer_name | Vignarajah/D/Mayor or TBC Advertising Inc. | |
| total_amount | 7947.50 | |

## 3. `vrdu-1d216cea-0c6e-d344-1d03-b39f9184ac43.pdf` (1 page)

| Field | Key | Matches the page? |
|---|---|---|
| invoice_number | 7296418 | |
| invoice_date | 2020-03-01 | |
| vendor_name | WXLV or Greensboro (WXLV) or ABC 45 WXLV or Sinclair Broadcast or Sinclair Broadcast c/o WXLV or Sinclair Broadcast Group | |
| customer_name | Faith and Power PAC or Faith and Power PAC (134874) or Neylan and Partners or Neylan and Partners (6890) | |
| total_amount | 4301.00 | |

## 4. `cord-v2-test-070.png` (1 page)

| Field | Key | Matches the page? |
|---|---|---|
| item_totals | 432000, 108000, 172000, 222000, 163000, 116000, 60000, 70000 | |
| subtotal | 1343000 | |
| tax_amount | 142358 | |
| total | 1565938 | |

## 5. `cord-v2-test-078.png` (1 page)

| Field | Key | Matches the page? |
|---|---|---|
| item_totals | 25000, 5000 | |
| subtotal | not printed | |
| tax_amount | not printed | |
| total | 30000 | |

Checked by: ____________  Date: ____________
