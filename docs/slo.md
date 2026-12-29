# Service Level Objectives (SLOs)

## Overview

These are targets, not measurements. No committed load test or production monitoring export shows the service meeting them. One metered [live run on 30 documents](evidence/2026-12-29-held-out/README.md) is committed. It missed the accuracy target and the correction-rate target below. Its median was 24.5 s per document from upload to stored record, on one laptop with in-memory services and a stand-in for the embedding step. That is far slower than the single-page targets below, but it is not the same measurement. They define the reliability targets for DocExtract AI in a production environment. They inform alerting thresholds, capacity planning, and incident response priorities.

## Extraction Quality

| Metric | Target | Measurement | Rationale |
|--------|--------|-------------|-----------|
| Field-level accuracy | >= 92% | A live run over labeled documents. One is committed: 94 of 135 fields on 30 documents (70%), below the target ([results](evidence/2026-12-29-held-out/README.md)) | The CI replay tests the scorer on 28 fixture files and does not measure this target |
| Pass 2 correction rate | 15-20% of extractions | Two-pass pipeline metrics | Below 10% suggests thresholds too lenient; above 30% suggests prompt degradation. The live run on 30 documents: 14 of 30 (47%), outside the target: 4 of 15 invoices and 10 of 15 receipt photos |
| Confidence calibration | Brier score < 0.15 | Per-document-type confidence vs actual accuracy | Confidence scores should be meaningful, not inflated |

## Latency

| Metric | Target | Conditions |
|--------|--------|------------|
| Single-page extraction (p50) | < 3s | Sonnet primary, no correction pass |
| Single-page extraction (p95) | < 8s | Design target; assumes a ~20% correction pass rate; the one live run had 47% on 30 documents |
| Single-page extraction (p99) | < 15s | Design target; the first extraction pass has no failover |
| Multi-page extraction (p95) | < 45s | 10-page PDF, page-by-page streaming |
| Semantic search (p95) | < 200ms | pgvector HNSW, 768-dim embeddings |
| Classification (p95) | < 2s | Haiku primary |

## Availability

| Metric | Target | Error Budget |
|--------|--------|-------------|
| API uptime (monthly) | 99.5% | ~3.6 hours/month of allowed downtime |
| Worker availability | 99.0% | Queue absorbs short outages via Redis persistence |
| Search availability | 99.5% | pgvector backed by PostgreSQL |

## Circuit Breaker

| Metric | Target |
|--------|--------|
| Recovery time (model restoration) | < 60s after provider recovery |
| Fallback success rate (classification and correction pass) | > 95% of requests served via fallback model |
| False-open rate | < 1% (circuit should not open on transient errors) |

## Cost

| Metric | Target |
|--------|--------|
| Cost per extraction (Sonnet) | < $0.03 per single-page document |
| Cost per extraction (Haiku) | < $0.005 per single-page document; design target only, the first extraction pass does not fall back to Haiku, except while repeated correction errors keep the shared breaker open ([ADR-0006](adr/0006-circuit-breaker-model-fallback.md)) |
| Cost per 1,000 documents | < $25 (blended design target, assuming 80% Sonnet / 20% Haiku; first extraction passes use Sonnet, except while repeated correction errors keep the shared breaker open) |
| Embedding cost per document | < $0.001 up to about 16,000 characters, about $0.02 at the limit of 200 pieces (Gemini embedding; estimated at $0.20 per million tokens and 4 characters per token, not metered) |

## Monitoring

These SLOs are tracked via:
- **Prometheus metrics**: `llm_call_duration_ms`, `llm_calls_total`, for calls made in the API process only; the worker does not set up telemetry (`circuit_breaker_state` is defined but nothing sets it yet)
- **Golden eval CI gate**: Runs on eval-gated PRs, fails the check on regression (merge enforcement depends on branch settings)
- **RAGAS evaluation**: Context recall, faithfulness, answer relevancy (paid live job only; skipped when no API key is configured)
- **Cost tracker**: Per-request USD computation via `llm_traces`

See [Prometheus alert rules](../deploy/prometheus/alerts.yml) for automated alerting on SLO breaches.

## Revision History

| Date | Change | Rationale |
|------|--------|-----------|
| 2026-03-24 | Initial SLO document | Establish baseline targets from existing metrics |
