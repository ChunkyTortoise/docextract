# Security

DocExtract AI implements defense-in-depth across authentication, transport, storage, and rate limiting.

## Authentication

- **API key hashing**: API keys are HMAC-SHA256 hashed with `API_KEY_SECRET` before storage. Raw keys are returned only once and are never written to the database.
- **Admin vs user roles**: Admin endpoints require a separate elevated key. User keys cannot access key management routes.

## Secrets Management

- **AES-GCM encrypted webhook secrets**: Webhook signing secrets are encrypted at rest using AES-256-GCM. The encryption key is loaded from `AES_KEY` (base64-encoded 32-byte key), never hardcoded.
- **Keyed hashing**: `API_KEY_SECRET` (32+ chars, env-only) is used for HMAC hashing of all API keys.

## Webhook Security

- **HMAC-SHA256 signatures**: All outbound webhook payloads include an `X-Signature-256` header signed with the per-endpoint secret. Recipients validate before processing.
- **4-attempt exponential backoff**: Delivery retries back off to prevent thundering-herd behavior on webhook endpoint failures.

## Rate Limiting

- **Sliding-window per-API-key limiter**: Enforced in Redis with `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset` response headers.
- **Configurable limits**: Default limits are set at the middleware layer; can be tuned per deployment without code changes.

## Input Validation

- **Pydantic v2 on all boundaries**: Every request body, query parameter, and path parameter is validated before reaching service code. No raw dict access.
- **MIME-type detection**: Uploaded files are verified by magic bytes, not just file extension. Unsupported types are rejected at ingestion.
- **Max upload size**: Configurable via `MAX_FILE_SIZE_MB` (default: 50MB). Requests exceeding this are rejected before processing begins.

## Data Storage

- **Logs can contain document data**: Treat logs as containing personal data. They include job IDs and original filenames. When a model reply cannot be parsed as JSON, its first 100 characters are logged, and error messages can include document text or complete model replies. The error message is also kept on the failed job (first 500 characters) and in its queue result. `PII_REDACTION_ENABLED` (default OFF) redacts matching patterns in the 100-character snippet, not in error messages.
- **SHA-256 deduplication**: Identical file uploads reuse existing jobs. The API computes the hash from the uploaded bytes before storage.
- **Pluggable storage backends**: Local filesystem or Cloudflare R2. R2 credentials are env-only and never committed.
- **PII redaction at persistence**: `PII_REDACTION_ENABLED` (default OFF in code) replaces PII values with redaction tokens before records are stored or returned. The render.yaml and fly.toml deploy profiles set it to `true` (fly.toml also ships `DEMO_MODE=true` for the demo UI; unset it for a demo-free production deployment). The k8s configmap and ecs.tf do not set it yet. The detect-and-flag boundary is separate (`GUARDRAILS_ENABLED`).

## Operational Endpoints

- **/metrics (Prometheus)**: Mounted only when `OTEL_ENABLED=true` (default OFF). When enabled it serves metrics unauthenticated at the API root; point an internal collector at it or add an auth boundary before enabling on a public deployment.

## Prompt-Injection Defense

- **Fenced untrusted content**: Extracted document text and caller-supplied doc-type hints are wrapped in an untrusted fence so injected instructions are far less likely to steer the model. This is heuristic mitigation, not a guarantee (ADR-0020 instruction hierarchy).
- **Defense system clause**: Both the text and vision extraction paths carry a defense clause in the system block.
- **Output sanitization**: Extracted results pass through sanitize-and-scan before persistence; exfiltration keys are stripped and scan hits are logged.

## Reporting Security Issues

Open a private GitHub Security Advisory at [github.com/ChunkyTortoise/docextract/security/advisories](https://github.com/ChunkyTortoise/docextract/security/advisories).

## PII and data handling

- Document text and extracted records are stored in your configured PostgreSQL instance and object storage. Treat both as containing personal data.
- `pii_redaction_enabled` defaults to **off** (a deployment decision). When enabled, the worker redacts record fields and raw text before persistence.
- Webhook payloads contain extracted record data. Deliveries are signed with HMAC-SHA256; signing secrets are encrypted at rest with AES-GCM when `AES_KEY` is set.
- No automatic data retention or deletion is implemented. Older docs mentioned `DATA_RETENTION_DAYS` and `STORE_DOCUMENTS`; those have no implementation. Enforce retention at the database and storage layer.
- `DELETE /api/v1/documents/{document_id}` removes the document, its jobs, extracted records, embeddings, validation errors, corrections and feedback, then the stored file (kept if another document uses it). It returns 409 while the document is being processed. If removing the file raises an error, its path is logged. A delete leaves these behind:
  - audit log rows (a reviewed record's entries include the corrected values) and quality scores
  - `llm_traces.error_message`, the job result kept in Redis (one hour by default) and application logs. Error text in any of these can hold a piece of document text.
  - entries in a graph store file that the API cannot reach. A delete removes the records from the file at `graph_store_path` as the API sees it, so the API and the worker must share that file (the provided `docker-compose.yml` does not share `data/`). If the file cannot be cleaned, the delete returns 503 and removes nothing. Entries of documents deleted before this cleanup existed stay in the file.
  - database backups and external traces

## Known limitations (internal audit, 2026-09-23)

- Deduplication is a soft check with no unique constraint. `?force=true` creates duplicates, and a later normal upload of the same bytes returns one of them.
- PII redaction is pattern-based (SSNs, card numbers, phone numbers, emails). When enabled it covers stored records, the embedding text and the optional entity graph, but not error messages (see Data Storage above).
