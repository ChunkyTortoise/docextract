# Cost Model

## Token Cost Comparison

Anthropic list prices per 1,000 tokens, from the [pricing page](https://platform.claude.com/docs/en/about-claude/pricing), checked 2026-12-23. They are not observed billing; verify provider terms before budgeting.

| Model | Input | Output | Best For |
|-------|-------|--------|----------|
| Claude Sonnet 4.6 | $0.003 | $0.015 | Complex extraction, high accuracy |
| Claude Haiku 4.5 | $0.001 | $0.005 | Classification, simple queries |
| Claude Opus 4.6 | $0.005 | $0.025 | Evaluation, edge cases |

Classification defaults to Haiku-first (failover chain in config); extraction uses Sonnet.

## Per-Operation Costs

Illustrative cost and latency assumptions. Cost figures depend on unverified token-count assumptions; latency figures are separate design estimates, not derived from prices or measured wall times:

| Model | Operation | Avg Cost/Request | Avg Latency (modeled) |
|-------|-----------|-----------------|-------------|
| claude-sonnet-4-6 | Extraction (2-pass) | $0.004-$0.012 | 1.8s |
| claude-haiku-4-5 | Classification | $0.0012-$0.004 | 0.4s |

**Model routing strategy:** Classification defaults to Haiku-first and extraction to Sonnet-first. Reranking uses local TF-IDF, not an LLM. The feature-flagged runtime judge tries Gemini 2.5 Flash first and falls back to the configured classification model (Haiku by default); it is disabled by default. Judge cost and latency are unmeasured. See [ADR-0018](adr/0018-independent-judge-and-multi-provider-router.md) and [ADR-0019](adr/0019-reranker-and-agentic-reflection.md). Do not treat allocation as a measured live split until an experiment is recorded.

## Cost Calculator

Illustrative planning estimates, not measured workload averages. Token counts and correction overhead are unverified assumptions.

| Document Type | Model | Avg Tokens | Cost/Doc | Cost/1,000 |
|--------------|-------|------------|----------|------------|
| Invoice (1 page) | Sonnet | ~2,500 | $0.025 | $25.00 |
| Invoice (1 page) | Haiku (price comparison; the worker's first extraction pass does not fall back to it, except while repeated correction errors keep the shared breaker open) | ~2,500 | $0.008 | $8.33 |
| Receipt | Sonnet | ~1,200 | $0.012 | $12.00 |
| Multi-page PDF (10p) | Sonnet | ~15,000 | $0.150 | $150.00 |

*The retained calculation uses the list prices above, plus assumed ~20% correction overhead. Embedding cost remains unmeasured.*

One metered [live run on 30 documents](evidence/2026-12-29-held-out/README.md) cost 1.06 USD, or 0.035 USD per document without embedding: 0.054 for an invoice of 1 to 4 pages and 0.017 for a receipt photo. The correction pass ran on 14 of 30 (47%), and the median time was 24.5 s per document on one laptop with in-memory services. The table above is still modeled.

## Monitoring

Cost monitoring: `/metrics` (Prometheus), `/api/v1/metrics/llm` (JSON) and the Cost Dashboard in the Streamlit frontend.

Track live cost-per-query in the [Cost Dashboard](../frontend/views/cost_dashboard.py).
