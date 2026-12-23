# Changelog

## [Unreleased]

### Fixed

- **The low-confidence correction pass runs again.** With the installed Instructor client the
  second call raised a `TypeError` that was logged and swallowed, so no correction was applied.
  A test now runs both passes through the real client on a fake transport.

### Added

- **Request settings for models that always think** (Sonnet 5.5 and 5.6, Opus 5.5 and 5.6): no
  forced tool call, room for thinking in `max_tokens`, and an explicit effort level.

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
