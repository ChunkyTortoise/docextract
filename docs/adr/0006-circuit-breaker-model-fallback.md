# ADR-0006: Circuit Breaker Model Fallback

**Status**: Accepted
**Date**: 2026-03

## Context

Single-model LLM pipelines have a hard dependency on one provider endpoint. Rate limit spikes and regional outages hit at unpredictable times and can take minutes to hours to resolve. DocExtract's extraction pipeline must remain available even when the primary model is degraded.

## Decision

Wrap LLM API calls in a per-model circuit breaker with an ordered fallback chain: Claude Haiku → Claude Sonnet for classification; Claude Sonnet → Claude Haiku for extraction.

**Current behavior:** on temporary API errors classification falls back to Sonnet, and the correction pass falls back to Haiku. The first extraction pass does not fall back, and the job fails: Instructor wraps the API error, so the router does not see it as temporary. Both extraction passes share one breaker per model, so after repeated correction errors on Sonnet (5 by default, with no success in between) first passes also go to Haiku until the recovery window ends and Sonnet is tried again.

## Consequences

**Why:** A circuit breaker prevents wasted retries against a degraded endpoint (fail fast) and automatically restores the primary model after a recovery window. The fallback chain is meant to let work continue, at potentially lower quality, rather than fail entirely; the first extraction pass does not have this yet (see Current behavior). The per-operation chain is inverted by intent: extraction uses Sonnet-first (higher quality needed), classification uses Haiku-first (simpler task, lower cost), so the "degraded" fallback for each is the opposite model rather than a worse one.

**Tradeoff:** A second model call is slightly more expensive than a single-model retry with backoff. Accepted because availability outweighs marginal cost at typical DocExtract volumes, and because the circuit breaker suppresses repeated calls to a dead endpoint - which actually reduces cost during outages compared to naive retry loops.
