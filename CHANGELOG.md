# Changelog

## [Unreleased]

### Added

- **Invoice and purchase order comparison.** `scripts/compare_invoice_po.py` lists price, quantity
  and missing-line differences as CSV, from extracted JSON or from PDFs. It never approves an
  invoice, and undecided invoice lines are marked for a person, including one item code with
  conflicting sizes or descriptions. A PDF that cannot be read into the schema is an error (exit 2).

### Changed

- **One price table.** Metrics, the eval comparison table and the cache benchmark read
  `app/services/cost_tracker.py`, checked against the published prices on 2026-12-23.
  Haiku 4.5 is 1.00/5.00 USD per million tokens and Opus 4.6 is 5.00/25.00.
- **A model with no listed price is unpriced, not free.** `/api/v1/metrics/llm` returns null for its
  cost and names it in `unpriced_models`; `total_cost_usd` covers priced models only.
- **Webhook `event` values now derive from final job status.** The success-path
  webhook previously always emitted `"event": "job.completed"`. It now emits
  `"event": "job.<status>"` where `<status>` is the final job status string
  (`job.completed` on success — backward compatible — or `job.needs_review`
  when schema validation, business-rule validation, or guardrails route the
  extraction to the review lifecycle). The payload `status` field changes the
  same way. The `job.failed` status is set by the worker's failure handler and
  is not emitted as a webhook event. Downstream consumers matching exactly
  `job.completed` should also accept `job.needs_review` (and treat any
  `job.*` value as the final job status).
- **The eval scorer now counts invented and missing data as wrong.** List rows match one to one,
  and a missing row, an extra row, an unexpected field or a value where null was expected earns
  nothing. The same 28 fixtures score 0.9551, down from 0.9555.
- **The replay score is described as a regression test for the scorer, on 28 fixture files**, not as
  model accuracy, because the origin of those files is unconfirmed. The replay scripts now print
  "field score" and "unsupported-value rate". No score, floor or fixture file changed.
- **`schema_valid` describes the final extraction.** It is checked again after the correction and
  reflection passes, so a record they break goes to review.
- **The eval gate writes the real `drift_detected` value** instead of always `false`. The alert step
  still needs a workflow change to run after a failed gate.
- **New `scripts/eval_schema_replay.py`** checks stored predictions against the production schemas
  (27 of 28 pass; `invoice_02` is a named known failure).
