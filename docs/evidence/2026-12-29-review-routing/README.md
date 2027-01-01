# Review routing replayed on saved answers

Written by `python scripts/review_routing.py --write`. No model was called. It applies today's validator and source check to the answers saved in [the held-out run](../2026-12-29-held-out/README.md).

**Read this first.** These 30 documents are development data now. The rules were written after their errors were known, and a threshold picked after looking proves nothing on new documents. No confidence threshold is changed. The source check can only say that a value was not found. A value that is found may still come from the wrong box.

A wrong document has at least one scored field wrong. A silent error is a wrong document that is not sent to review. The interval is the 95% Wilson interval for the share of wrong documents among those accepted. The label check is a separate rule, added after the run, that doubts an invoice number printed next to another label.

## Invoices: 15 documents, 8 wrong, 7 right

| Signal | Sent to review | Silent errors | Right documents sent | Wrong among accepted (95% interval) |
|---|---|---|---|---|
| Routing as it ran | 6 | 5 | 3 | 5 of 9 = 56% (27% to 81%) |
| Missing total, alone | 3 | 5 | 0 | 5 of 12 = 42% (19% to 68%) |
| Missing invoice number, alone | 0 | 8 | 0 | 8 of 15 = 53% (30% to 75%) |
| Line totals do not add up, alone | 0 | 8 | 0 | 8 of 15 = 53% (30% to 75%) |
| Header value not found in the text, alone | 4 | 4 | 0 | 4 of 11 = 36% (15% to 65%) |
| As it ran, plus all four new signals | 10 | 1 | 3 | 1 of 5 = 20% (4% to 62%) |
| Invoice number not next to its label, alone | 4 | 4 | 0 | 4 of 11 = 36% (15% to 65%) |
| As it ran, plus the new signals and the label check | 11 | 0 | 3 | 0 of 4 = 0% (0% to 49%) |
| Confidence below 0.7, alone | 0 | 8 | 0 | 8 of 15 = 53% (30% to 75%) |
| Confidence below 0.8, alone | 4 | 4 | 0 | 4 of 11 = 36% (15% to 65%) |
| Confidence below 0.9, alone | 8 | 0 | 0 | 0 of 7 = 0% (0% to 35%) |

## Receipts: 15 documents, 12 wrong, 3 right

| Signal | Sent to review | Silent errors | Right documents sent | Wrong among accepted (95% interval) |
|---|---|---|---|---|
| Routing as it ran | 15 | 0 | 3 | none accepted |
| Missing total, alone | 1 | 11 | 0 | 11 of 14 = 79% (52% to 92%) |
| Missing invoice number, alone | 0 | 12 | 0 | 12 of 15 = 80% (55% to 93%) |
| Line totals do not add up, alone | 0 | 12 | 0 | 12 of 15 = 80% (55% to 93%) |
| Header value not found in the text, alone | 2 | 10 | 0 | 10 of 13 = 77% (50% to 92%) |
| As it ran, plus all four new signals | 15 | 0 | 3 | none accepted |
| Invoice number not next to its label, alone | 0 | 12 | 0 | 12 of 15 = 80% (55% to 93%) |
| As it ran, plus the new signals and the label check | 15 | 0 | 3 | none accepted |
| Confidence below 0.7, alone | 15 | 0 | 3 | none accepted |
| Confidence below 0.8, alone | 15 | 0 | 3 | none accepted |
| Confidence below 0.9, alone | 15 | 0 | 3 | none accepted |

## All: 30 documents, 20 wrong, 10 right

| Signal | Sent to review | Silent errors | Right documents sent | Wrong among accepted (95% interval) |
|---|---|---|---|---|
| Routing as it ran | 21 | 5 | 6 | 5 of 9 = 56% (27% to 81%) |
| Missing total, alone | 4 | 16 | 0 | 16 of 26 = 62% (43% to 78%) |
| Missing invoice number, alone | 0 | 20 | 0 | 20 of 30 = 67% (49% to 81%) |
| Line totals do not add up, alone | 0 | 20 | 0 | 20 of 30 = 67% (49% to 81%) |
| Header value not found in the text, alone | 6 | 14 | 0 | 14 of 24 = 58% (39% to 76%) |
| As it ran, plus all four new signals | 25 | 1 | 6 | 1 of 5 = 20% (4% to 62%) |
| Invoice number not next to its label, alone | 4 | 16 | 0 | 16 of 26 = 62% (43% to 78%) |
| As it ran, plus the new signals and the label check | 26 | 0 | 6 | 0 of 4 = 0% (0% to 49%) |
| Confidence below 0.7, alone | 15 | 8 | 3 | 8 of 15 = 53% (30% to 75%) |
| Confidence below 0.8, alone | 19 | 4 | 3 | 4 of 11 = 36% (15% to 65%) |
| Confidence below 0.9, alone | 23 | 0 | 3 | 0 of 7 = 0% (0% to 35%) |

## What the source check found

Of the 5 invoices that were wrong and not sent when the run was made, it flags 4. It flags 0 of the 7 fully right invoices.

| Document | Right | Scored fields that are wrong | Sent as it ran | Fields not found |
|---|---|---|---|---|
| `vrdu-1d216cea` | no | invoice_number, vendor_name | no | due_date |
| `vrdu-d49f6141` | no | vendor_name | no | due_date, total_amount |
| `vrdu-ca356a4b` | no | invoice_number, vendor_name | no | due_date |
| `vrdu-5f244e75` | no | invoice_number, vendor_name | no | due_date |
| `cord-v2-test-070` | no | item_totals | yes | tip_amount |
| `cord-v2-test-078` | no | item_totals, total | yes | total |

**The flagged field is mostly not the wrong one.** A due date is not a scored field. 4 of the silent invoices are flagged for a due date that is not printed, and 4 of those texts give terms such as "Net 30", so the model appears to have worked the date out. Their scored errors are caught by coincidence, and a right invoice with a worked-out due date would be flagged the same way. The prompt was not changed.

The replay reads at most the 8,000 characters that were sent to the model, and the app searches the whole text, so on the 6 documents cut at that length the replay can flag more than the app would. All of those were already sent to review.

## Confidence did not carry over

| Answers | Right | Wrong |
|---|---|---|
| 15 held-out invoices, `claude-sonnet-4-6` | 7 cases, lowest 0.92, median 0.93, highest 0.95 | 8 cases, lowest 0.72, median 0.82, highest 0.88 |
| 72 synthetic cases, `claude-sonnet-5-6` (right means a field score of 1.0) | 20 cases, lowest 0.00, median 0.98, highest 0.99 | 52 cases, lowest 0.30, median 0.97, highest 0.99 |

Below each cut-off on the 72: 0.7: 2 wrong and 2 right; 0.8: 2 wrong and 2 right; 0.9: 6 wrong and 2 right.

## False-alarm cost on synthetic records

Records that the earlier rules accept and a new signal sends to review. The earlier rules include the label check. The text is the case's own input text.

**72 recorded cases:** 72 with an answer, 49 accepted by the earlier rules, 3 of those newly flagged, 1 of them by the source check.

By field: statement_period_end 1, statement_period_start 1, total 1, total_amount 1.

| Case | Signal: fields |
|---|---|
| `adv_hallucinate_blank_lineitems` | Missing total: total_amount |
| `adv_hallucinate_missing_total` | Missing total: total |
| `bank_statement_02_mxn` | Header value not found in the text: statement_period_end, statement_period_start |

**28 fixtures:** 28 with an answer, 18 accepted by the earlier rules, 3 of those newly flagged, 0 of them by the source check.

By field: line_items 1, total_amount 2.

| Case | Signal: fields |
|---|---|
| `adv_corrupted_pdf` | Missing total: total_amount |
| `doc_truncated` | Missing total: total_amount |
| `invoice_02` | Line totals do not add up: line_items |

Read by hand on 2026-12-29: in the missing-total cases the expected answer has no total either, so the flag asks a person to look at a record that has none. `bank_statement_02_mxn` is a false alarm: the statement writes its period with Spanish month names, and only English ones are read. The `invoice_02` fixture lost a line item, which is a real error.

## Known gaps, not seen in these cases

Right records that still go to review: a statement period that prints the year once (`March 1 - March 31, 2024`), dates such as `March 15,2024`, `15MAR2024` and `20240315`, a tax printed as two parts, amounts such as `1,23,456` and `RM12.50`, an identifier that is masked in print or whose separators the model dropped or changed, a purchase order without prices, line totals that miss the subtotal by more than 0.02 through rounding, and an invoice with shipping but no subtotal.

Wrong records that still pass: a day and month swapped in an all-number date, 1.25 read from a printed `1,250`, and `1234` read from two columns `12 34`. When the vision path returns no raw text, the text searched is the model's own answer, so almost every value passes.
