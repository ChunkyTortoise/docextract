# Architecture

## System Overview

DocExtract AI is a 3-service document intelligence platform: API (FastAPI), Worker (ARQ), and Frontend (Streamlit). Documents are uploaded, classified, extracted via two-pass Claude AI, embedded into pgvector, and delivered to downstream systems via webhooks.

```mermaid
graph TB
    subgraph "Client Layer"
        C[Client / Webhook Consumer]
        UI[Streamlit Frontend]
    end

    subgraph "API Layer"
        API[FastAPI REST API]
        AUTH[API Key Auth + Rate Limiter]
        SSE[SSE Event Stream]
        SEARCH[Semantic Search]
        METRICS[/metrics Prometheus/]
    end

    subgraph "Processing Layer"
        Q[Redis Queue]
        W[ARQ Worker]
        CLASS[Document Classifier]
        EXT[Two-Pass Extractor]
        EMB[Embedding Generator]
        WH[Webhook Dispatcher]
    end

    subgraph "AI Models"
        SONNET[Claude Sonnet 4.6]
        HAIKU[Claude Haiku 4.5]
        GEMINI[Gemini Embedding]
        CB1[Circuit Breaker]
        CB2[Circuit Breaker]
    end

    subgraph "Storage Layer"
        PG[(PostgreSQL + pgvector)]
        REDIS[(Redis)]
        STORE[Storage Backend<br>Local / Cloudflare R2]
    end

    C -->|POST /documents/upload| API
    C -->|GET /jobs/id/events| SSE
    C -->|GET /search| SEARCH
    UI -->|REST calls| API

    API --> AUTH --> Q
    API --> SSE
    API --> SEARCH --> PG

    Q --> W
    W --> CLASS -->|Haiku primary| CB1 --> HAIKU
    CB1 -.->|fallback| SONNET
    W --> EXT -->|Sonnet primary| CB2 --> SONNET
    CB2 -.->|pass 2 fallback, or breaker open| HAIKU
    W --> EMB --> GEMINI
    W --> WH --> C
    W --> PG
    W --> STORE

    REDIS --> Q
    REDIS --> SSE
    REDIS --> AUTH

    METRICS --> API
```

## Data Flow

### Extraction Pipeline (7 steps)

```
1. Upload          POST /documents/upload
                   SHA-256 dedup check → if duplicate, return existing job
                   Store raw file → Storage Backend (local or R2)
                   Enqueue job → Redis/ARQ

2. MIME Detect     Worker picks job from queue
                   Magic-byte sniffing (app/utils/mime.py) identifies file type
                   Route to appropriate text extractor

3. Text Extract    PDF → PyMuPDF text layer, pdfplumber for tables, Tesseract (OCR) for scans
                   Image → Tesseract OCR
                   Email → email.parser (headers + body + attachments)

4. Classify        Model Router → Haiku (primary) / Sonnet (fallback)
                   Circuit breaker wraps each model call
                   Returns doc_type + classification confidence

5. Extract         Pass 1: Sonnet structured JSON extraction
                   → Emits one confidence score for the document,
                     reported by the model itself
                   Pass 2 (if confidence is below the threshold for the
                   document type, 0.75 to 0.90): tool_use correction call
                   → Returns apply_corrections tool call, merged into Pass 1
                   → A correction that is cut off, leaves out rows or does not
                     fit the schema is not used,
                     and the record goes to review
                   Circuit breaker per model. On temporary API errors Pass 1 does
                   not fall back and the job fails; Pass 2 falls back to Haiku.
                   Both passes share the breaker: after repeated Pass 2 errors on
                   Sonnet, Pass 1 also goes to Haiku until Sonnet is tried again

6. Embed           gemini-embedding-2 (768-dim)
                   The whole text, in pieces of up to 2,000 characters
                   that overlap by about 200, one row per piece
                   Each is embedded as "title: {opening} | text: {piece}". The
                   opening is the first 150 characters of the stored text. The
                   row keeps the plain piece
                   SSN, card, phone and email patterns are redacted first only when
                   PII_REDACTION_ENABLED is on. The redacted text still goes to
                   the embedding provider. When it is off, the whole text, up to
                   the limit below, goes to the embedding provider and into the
                   rows (before: the first 2,000 characters)
                   Classification and extraction always send the unredacted
                   text to the model, with redaction on or off
                   At most 200 pieces per document (embedding_max_chunks), about
                   360,000 characters. The stage_detail of a job says how far the
                   index reaches when the text is longer
                   Waits up to 90 seconds per document when the per-minute limit
                   of Gemini refuses a request, and never into the last 30 seconds
                   of the job's own time limit. Then the job fails
                   Store in pgvector HNSW index
                   Enables semantic search across all extracted records

7. Deliver         HMAC-signed webhook POST to configured URL
                   4-attempt exponential backoff retry
                   Redis pub/sub triggers SSE update to listening clients
```

### Search Pipeline

```
Query text → "task: search result | query: {question}"
          → Gemini embedding (768-dim)
          → pgvector HNSW cosine similarity, nearest piece of each record
          → Optional: hybrid BM25 + vector RRF fusion (?mode=hybrid)
          → Return top-k results with similarity scores
```

Apply migration 016 before the new worker or search code starts. The agent's answers send
more text to the model than before: the evaluation prompt holds at most about 32,000
characters of results, up from about 2,000.

## Key Services

| Service | Path | Responsibility |
|---------|------|---------------|
| `claude_extractor.py` | `app/services/` | Two-pass extraction (JSON + tool_use correction) |
| `model_router.py` | `app/services/` | Route to primary/fallback model per circuit breaker state |
| `circuit_breaker.py` | `app/services/` | Per-model CLOSED/OPEN/HALF_OPEN state machine |
| `classifier.py` | `app/services/` | Document type classification |
| `semantic_cache.py` | `app/services/` | Embedding-based response dedup (feature-flagged) |
| `cost_tracker.py` | `app/services/` | Per-request USD cost computation from token counts |
| `agent_evaluator.py` | `app/services/` | Agentic RAG evaluation (tool selection, iteration efficiency) |
| `prompt_registry.py` | `app/services/` | Versioned prompt management with frozen registries |
| `agentic_rag.py` | `app/services/` | ReAct-loop RAG with tool_use for multi-doc synthesis |
| `finetune_exporter.py` | `app/services/` | DPO/JSONL dataset export for fine-tuning |
| `guardrails.py` | `app/services/` | PII regex detection + hallucination boundary checking |

## Failure Modes

| Failure | Detection | Recovery | Impact |
|---------|-----------|----------|--------|
| Sonnet unavailable | API error on the first extraction pass | No fallback for that pass, except while repeated correction errors keep the shared breaker open (see [ADR-0006](adr/0006-circuit-breaker-model-fallback.md)); the job fails | No record is stored and the job stays failed; upload the file again with `?force=true` (see [SECURITY.md](../SECURITY.md#known-limitations-internal-audit-2026-09-23) for its duplicate-row limit) |
| Haiku unavailable | Circuit breaker opens | Failover to Sonnet for classification | Cost increases ~3x for classification |
| Redis down | Connection error on queue/rate-limit | API returns 503; queued jobs survive only if Redis persistence is enabled (not set in `docker-compose.yml`) | No new jobs accepted; existing jobs resume on recovery |
| PostgreSQL down | Connection pool exhaustion | API returns 503; worker retries with backoff | Full outage until DB recovery |
| Gemini embedding down | API error on embed call | The `embed_batch` call in `worker/tasks.py` is not caught, so the job fails at the embed step, also when only the second request of a long document fails. A 429 (other than a daily quota) or 5xx answer is first sent again by the embedder, without a second extraction, for at most 90 s of waiting per document; errors classed as transient by the worker are retried as a whole job (max 3 tries) | Document is not stored unless a retry succeeds |
| Webhook target down | HTTP 4xx/5xx or timeout | 4-attempt exponential backoff; dead letter after exhaustion | Downstream notified late; SSE still works |
| Storage backend down | I/O error on file write | Job fails; retryable via ARQ retry policy | Upload fails; client retries |

## Technology Decisions (ADR Summary)

| ADR | Decision | Why |
|-----|----------|-----|
| [001](adr/0001-arq-over-celery.md) | ARQ over Celery | Async worker interface fits existing services; no comparative throughput benchmark |
| [002](adr/0002-pgvector-over-dedicated-vector-db.md) | pgvector over Pinecone | Single storage dependency, ACID transactions, scales to ~100M vectors |
| [003](adr/0003-two-pass-extraction.md) | Two-pass extraction | Confidence-gated optional correction; ran on 4 of 72 cases in each recorded run, changed one field in total and made that answer invalid; accuracy lift unproven |
| [004](adr/0004-gemini-embeddings.md) | Gemini embeddings | Configured Gemini adapter with 768 output dimensions; comparative retrieval quality and actual cost unmeasured |
| [005](adr/0005-sse-over-websocket.md) | SSE over WebSocket | Unidirectional pattern, works through standard proxies |
| [006](adr/0006-circuit-breaker-model-fallback.md) | Circuit breaker fallback | Availability over marginal cost; fails fast during outages |
| [007](adr/0007-otel-bridge-over-full-migration.md) | OTel bridge (not replacement) | Custom tracer powers product features, not just ops |
| [008](adr/0008-kustomize-over-helm.md) | Kustomize over Helm | Single-app deployment, operators read YAML directly |
| [009](adr/0009-managed-dbs-rds-elasticache.md) | RDS + ElastiCache | Automated backups, point-in-time recovery, multi-AZ |
| [010](adr/0010-regex-first-guardrails.md) | Regex guardrails | Runs on every extraction; LLM call would double latency |
| [011](adr/0011-api-key-auth-over-oauth-jwt.md) | API key auth | Server-to-server integrations, binary permission model |
| [012](adr/0012-pluggable-storage-local-r2.md) | Pluggable storage (local/R2) | Zero egress cost, single env var deployment switch |

## Deployment

### Docker Compose (Default)
- API: `localhost:8000`
- Worker: ARQ background service
- Frontend: `localhost:8501`
- PostgreSQL + Redis: Docker-managed services

### AWS (Terraform)
- `deploy/aws/` (EC2 host): RDS PostgreSQL 16 + ElastiCache Redis 7.1
- `deploy/aws-ecs/` (ECS Fargate): RDS PostgreSQL (engine default 15.8 in `variables.tf`) + a `redis:7-alpine` sidecar container, no ElastiCache
- Cloudflare R2 for document storage

### Kubernetes (Kustomize)
- Base manifests in `deploy/k8s/`
- Production overlay in `deploy/k8s/overlays/production/`
- HPA for API + Worker pods
- Ingress with TLS termination

## Observability

- **Prometheus**: `llm_call_duration_ms`, `llm_calls_total`, custom extraction metrics, from the API process only; the worker does not set up telemetry (`circuit_breaker_state` is defined but nothing sets it yet)
- **OpenTelemetry**: Feature-flagged span export to Jaeger/Tempo (`OTEL_ENABLED=true`)
- **Grafana**: Pre-built dashboard (`deploy/grafana/docextract-dashboard.json`) with 7 panels in 4 rows
- **Cost tracking**: Per-request USD via `cost_tracker.py`, exposed on `/stats` endpoint
- **Alert rules**: `deploy/prometheus/alerts.yml` (6 rules tied to SLOs)

## Cross-References

- [Case Study](../CASE_STUDY.md) - Business context and impact narrative
- [SLO Targets](slo.md) - Service level objectives and error budgets
- [Eval Guide](eval-guide.md) - How the evaluation harness works
- [Performance Baselines](performance-baselines.md) - Token usage, latency, cost data
- [Security](SECURITY.md) - API keys, webhooks, CORS, data handling
- [Runbooks](runbooks/common-failures.md) - Incident response procedures
- [MCP Integration](mcp-integration.md) - Claude Desktop / MCP server setup
