# Performance Baselines

Unverified planning estimates for the DocExtract extraction pipeline, in a document originally dated 2026-03-24. Tables below are design assumptions, not committed live benchmark results. One metered [live run on 30 documents](evidence/2026-12-29-held-out/README.md) is committed, and its numbers are not used in these tables. The reproducible extraction replay and its separate denominators are documented in [retrieval-extraction evidence](retrieval-extraction-evidence.md).

## Token Usage by Document Type (planning targets)

Assumed tokens per extraction for planning (Sonnet primary model, single-page documents); not measured averages:

| Document Type | Avg Input Tokens | Avg Output Tokens | Total Tokens | Notes |
|---------------|-----------------|-------------------|-------------|-------|
| Invoice | ~1,200 | ~400 | ~1,600 | Standard format, 5-15 fields |
| Receipt | ~600 | ~250 | ~850 | Shorter documents, fewer fields |
| Purchase Order | ~1,800 | ~600 | ~2,400 | Higher due to line item tables |
| Bank Statement | ~2,200 | ~700 | ~2,900 | Transaction lists increase token count |
| Medical Record | ~1,500 | ~500 | ~2,000 | Diagnoses/medications add complexity |
| Identity Document | ~400 | ~200 | ~600 | Shortest documents, fixed fields |

**Two-pass planning assumption**: Assume correction on ~15-20% of extractions with ~800 additional input and ~300 output tokens. One [live run](evidence/2026-12-29-held-out/README.md) triggered it on 14 of 30 documents (47%), well above this assumption.

## Latency Distribution (planning targets)

Illustrative latency design estimates, not empirical percentiles. No committed load run reproduces this distribution; a pricing table cannot establish wall time:

| Operation | p50 | p95 | p99 | Conditions |
|-----------|-----|-----|-----|------------|
| Single-page extraction | 2.1s | 4.1s | 13.2s | Sonnet primary, includes Pass 2 probability (modeled) |
| Multi-page extraction (10 pages) | 18s | 38s | 52s | Page-by-page streaming via SSE |
| Document classification | 0.8s | 1.6s | 2.4s | Haiku primary |
| Semantic search | 45ms | 120ms | 180ms | pgvector HNSW, 768-dim, ~10K documents |
| Embedding generation | 0.3s | 0.8s | 1.2s | Gemini embedding, single document |

**Circuit breaker planning assumption**: Allow ~2-4s additional latency when classification fails over to Sonnet or the correction pass to Haiku; the first extraction pass does not fail over. This is not an observed p99 change.

## Cost per Extraction (planning targets)

Prices are Anthropic list prices checked 2026-12-23. The workload behind the per-extraction and blended figures is an unverified planning assumption, and none of this is observed billing:

| Model | Input Cost/1K | Output Cost/1K | Avg Cost/Extraction | Notes |
|-------|--------------|----------------|--------------------|----|
| Claude Sonnet 4.6 | $0.003 | $0.015 | ~$0.010 | Primary extraction model |
| Claude Haiku 4.5 | $0.001 | $0.005 | ~$0.003 | Classification model; fallback for the correction pass |

**Illustrative blended cost per document**: ~$0.012 under an assumed 80% Sonnet / 20% Haiku allocation, which the current routing does not produce for extraction, and unverified token counts. Provider allocation and embedding cost have not been measured; this figure is not a verified all-in cost. The [live run on 30 documents](evidence/2026-12-29-held-out/README.md) cost 0.035 USD per document, classification included and embedding not.

**Monthly planning examples**: Multiples of the illustrative blended cost above, using the same unverified token and allocation assumptions. These are not budget quotes.

| Volume | Blended Cost | Notes |
|--------|-------------|-------|
| 1,000 docs | ~$12 | Small business |
| 10,000 docs | ~$120 | Mid-market |
| 100,000 docs | ~$1,200 | Enterprise (volume discounts may apply) |

## Model Comparison: Evidence Status

No committed paired Sonnet/Haiku run establishes comparative accuracy, completeness, hallucination rate, latency or cost. The extraction replay is a regression test for the scorer on fixture files, not a live model comparison.

The default configuration uses Haiku-first classification, with fallback to Sonnet, and Sonnet for extraction. The correction pass falls back to Haiku; the first extraction pass does not, except while repeated correction errors keep the shared breaker open ([ADR-0006](adr/0006-circuit-breaker-model-fallback.md)). This describes routing intent, not observed traffic allocation or a quantified accuracy tradeoff. Runtime judging uses a separate Gemini-first, Claude-fallback path and is disabled by default.

## Extraction Score by Document Type

Use the [results and methodology](evidence-and-limits.md#methodology--limits) and [evidence note](retrieval-extraction-evidence.md) for the current replay score and per-type counts. Do not combine the replay population with the separate eval authoring corpus or treat it as a live-model accuracy estimate.

## Error Budget

The [SLO document](slo.md) describes targets. Production accuracy, uptime, latency percentiles and calibration are not established by committed operational measurements (one [live run on 30 documents](evidence/2026-12-29-held-out/README.md) is too small for that), so remaining error budgets cannot be calculated from these design estimates or frozen extraction fixtures.
