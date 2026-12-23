# Changelog

## [Unreleased]

### Changed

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
- **`schema_valid` describes the final extraction.** It is checked again after the correction and
  reflection passes, so a record they break goes to review.
- **The eval gate writes the real `drift_detected` value** instead of always `false`. The alert step
  still needs a workflow change to run after a failed gate.
- **New `scripts/eval_schema_replay.py`** checks stored predictions against the production schemas
  (27 of 28 pass; `invoice_02` is a named known failure).
