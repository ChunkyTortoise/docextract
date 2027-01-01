# ADR-0003: Two-Pass Extraction over Single-Pass

**Status**: Accepted
**Date**: 2026-01

## Context

Claude extraction quality varies by document condition. Blurry scans, mixed layouts, and handwritten annotations produce uncertain results. The system needs a way to detect and correct low-confidence extractions without paying the cost on every document.

## Decision

Run up to two Claude passes per document. Pass 1 extracts the fields and returns a confidence score: on the typed path it is the `extraction_confidence` field added to the response model in [`app/services/claude_extractor.py`](../../app/services/claude_extractor.py), and the untyped JSON path reads a `_confidence` key. Pass 2 is a `tool_use` call to `apply_corrections` that runs only when that score is below the threshold for the document type.

**Thresholds** (`confidence_thresholds` in [`app/config.py`](../../app/config.py)): invoice, purchase_order, bank_statement and unknown 0.80; receipt 0.75; medical_record 0.85; identity_document 0.90.

## Consequences

**Why:** A cheap signal is needed to decide which documents get a second call. The score is not an independent measurement: the model reports it about its own answer in the same Pass 1 call, and it is not calibrated, so a confident mistake skips Pass 2. Pass 2 receives the same text that Pass 1 read (the first 60,000 characters by default) *and* the Pass 1 result so the model focuses on fixing specific fields rather than re-extracting the whole document. Documents at or above the threshold skip Pass 2, so they pay for one extraction pass, plus repeat calls if an answer fails validation.

**Evaluation status:** in the [recorded run](../evidence/recorded-sonnet-5-6/README.md) of 72 synthetic text cases, the correction pass ran on 4 and changed no field. In the [second run](../evidence/recorded-sonnet-5-6-iso-dates/README.md) it ran on 4 again and changed one: it set a blank currency to `$`, which the schema rejects, so a valid answer became invalid. These are too few cases to establish an accuracy gain or loss. The 28-fixture offline replay scores fixture files and does not measure the effect of a second model call. What is tested is the control flow: `test_corrections_applied_on_low_confidence` and `test_no_corrections_when_high_confidence` in [`tests/unit/test_claude_extractor.py`](../../tests/unit/test_claude_extractor.py), and `test_low_confidence_triggers_the_correction_pass` in [`tests/e2e/test_pipeline_provider_mocks.py`](../../tests/e2e/test_pipeline_provider_mocks.py), assert that the correction pass runs when the score is below the threshold and is skipped when it is above, with the whole client mocked. [`tests/unit/test_correction_pass_real_client.py`](../../tests/unit/test_correction_pass_real_client.py) runs both passes through the real Anthropic and Instructor clients on a fake transport.

**Tradeoff:** A second call adds tokens and latency for low-confidence documents. The second calls cost 0.0140 USD in the first recorded run and 0.0173 USD in the second; their latency was not reported separately.
