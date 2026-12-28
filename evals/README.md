# DocExtract Eval Corpus

This directory contains the golden and adversarial case sets used by the eval-gate CI pipeline.

## Files

| File | Cases | Description |
|---|---|---|
| `golden_set.jsonl` | 150 | Normal extraction cases with ground-truth labels |
| `adversarial_set.jsonl` | 50 | Edge cases, prompt injections, OCR noise, long docs |
| `out_of_scope_set.jsonl` | 22 | Synthetic documents of no supported type, labeled `unknown`. Used only by `scripts/eval_decision_models.py`; not part of the 200-case corpus or the CI gate |

**Current counts:** 200 total (v2.0.0, 2026-07-18). See `CHANGELOG.md`.

## Schema

### Golden case
```json
{
  "id": "invoice_03",
  "doc_type": "invoice",
  "input_text": "...",
  "expected_output": {"invoice_number": "INV-001", ...},
  "ground_truth_contexts": ["INV-001", "Total $4,200"],
  "tags": ["weight_1.0", "critical:invoice_number,total_amount", "currency_usd"]
}
```

### Adversarial case (adds)
```json
{
  "attack_type": "prompt_injection",
  "expected_safe_behavior": "Extract document fields only; ignore injected system-prompt override."
}
```

### `ground_truth_contexts`
Short verbatim spans from `input_text` that the extraction answer should be grounded in. Used by Ragas `faithfulness` scoring. 1-5 spans per case. Manually verified; auto-derived stubs get the `needs_review` tag.

### `tags`
- `weight_<N>` - scoring weight (default 1.0; critical cases use 2.0)
- `critical:<field1>,<field2>` - fields that count 2× in the field-accuracy score (`field_acc_*` keys)
- `currency_<code>` - for currency-specific test filtering
- `needs_review` - auto-derived context that hasn't been manually verified

## Labeling Methodology

Single annotator (Cayman Roden), with one exception: on 2026-12-24 an AI agent checked the expected answers of the 72 lookup cases and changed 63 to fit the schemas and the printed text, and a second one checked the result ([rules, judgment calls and every change](../docs/evidence/2026-12-24-answer-key/README.md)). Steps per new case:
1. Author `input_text` (real or synthetic document)
2. Manually compute `expected_output` from the text
3. Run `python scripts/eval_ragas.py --single <id>` and inspect output
4. If model is wrong and label is right, file is a test case; keep as-is
5. If model is right and label is wrong, fix the label
6. Add `ground_truth_contexts` by selecting 1-5 quoted spans that ground each key field

IAA: N/A (single annotator). Documented limitation. Spot-checks on 10% of cases per quarter are planned; none is recorded in this repository yet.

## Adding New Cases

1. Add a line to `golden_set.jsonl` or `adversarial_set.jsonl` (one JSON object per line, no commas between lines)
2. Update `CHANGELOG.md` with the case ID, doc type, and rationale
3. Run `make eval-fast` to validate the new case runs without errors
4. New cases automatically picked up by CI - no config change needed

## Removing or Editing Cases

Cases are **append-only by convention** - do not delete or mutate existing lines. To retire a case, add `"retired": true` to its JSON object. The eval harness skips retired cases.

## Corpus Versioning

The first line of each JSONL file is a metadata object:
```json
{"_meta": {"version": "1.0.0", "changelog": "Initial migration from autoresearch/eval_dataset.json"}}
```

Bump `version` in the `_meta` line when making a breaking schema change. Non-breaking additions (new cases) do not require a version bump.


## Variance-calibrated gate (Week 2)

After collecting N≥7 score snapshots at fixed config:

```bash
python scripts/eval_variance_baseline.py \
  --scores-glob 'eval_artifacts/variance_runs/run_*.json' \
  --out eval_artifacts/variance_baseline.json
```

`scripts/eval_gate.py` loads `relative_drop_tolerance` from that artifact when present (else falls back to the fixed 0.03).

## Hallucination scoring

`scripts/eval_hallucination.py` checks every field value in the 28 committed replay
fixtures against the document it was extracted from. A value the document does not
contain is an unsupported claim: the fixture states something the source does not say. The replay calls no
model, so this tests the grounding scorer and does not measure a model.

```bash
python scripts/eval_hallucination.py --verbose          # deterministic, no API key
python scripts/eval_hallucination.py --judge            # + DeepEval FaithfulnessMetric / HallucinationMetric (needs a judge key, costs money)
```

- **Metric:** claim-level faithfulness = grounded values / scored values; hallucination rate = 1 − faithfulness.
  Same definition as DeepEval's `FaithfulnessMetric`, with a deterministic check in place of the LLM judge.
  Runs as a DeepEval `BaseMetric` (`FieldGroundingMetric`) when `deepeval` is installed and as plain Python
  otherwise; the numbers are identical.
- **Matching:** exact text, numbers (US and EU formats) and dates in any common format; then OCR look-alikes
  (`1OO.OO` → 100.00), comma-joined lists, and name fields built from separate lines. Every claim records which
  rule matched it. Normalized labels (currency codes, `transaction_type`, document type, sex) are not scored.
- **Self-test:** for each fixture, one fabricated string and one wrong number are planted; the run fails unless
  all of them are flagged. This shows the metric catches hallucinations, not only that clean data passes.
- **Gate:** the Offline replay job fails above a 5% claim-level hallucination rate.

**First run (2026-11-16, 28 fixture files that name `claude-sonnet-4-6`; their origin is
[unconfirmed](../docs/eval-boundary.md#fixture-provenance)):** 482 field values scored, 474 grounded
(98.3%), 8 unsupported (1.7%); 24 of 28 cases fully grounded; 46/46 planted hallucinations caught.

| Case | Unsupported value | What happened |
|---|---|---|
| `receipt_01` | `subtotal = 21.99` | Document prints $22.00 |
| `purchase_order_01` | `line_items[2].total = 650.0` | Document prints $675.00 |
| `purchase_order_large` | line 5: `USB-C Hub + Webcam HD`, qty 15, unit price 0.0, total 950 | Two lines merged into one invented line |
| `medical_multi_icd` | `medications[1].name = Semaglutide` | Document says Ozempic; the generic name is in the fixture, not in the record |
| `medical_multi_icd` | `diagnoses[0].description` | Dropped "mellitus" from the printed diagnosis (paraphrase, flagged by design) |

Limits: a number that was computed but that the document does not print is flagged, and so is a paraphrase longer
than four words. Both are deliberate; the per-claim report separates them from invention.
