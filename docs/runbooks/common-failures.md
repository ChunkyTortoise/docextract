# Runbook: Common Failure Modes

## 1. Model Provider Down

**Symptoms**:
- Haiku failing with temporary errors (429, 5xx, connection): classification falls back to Sonnet, and the logs show `failed for 'classify'` with `trying next`. After 5 failures in a row the breaker skips Haiku until the recovery window ends.
- Sonnet failing: extraction jobs are marked failed. The first extraction pass has no fallback, and its errors do not open the circuit breaker. Correction-pass errors do: they fall back to Haiku, and after 5 in a row first passes also use Haiku until the recovery window ends.
- Both failing, a 4xx error such as an unknown model ID, or a classify prompt that does not format: the job is marked failed with the classification error, and no record is stored. A document that a model did read but could not type goes to review instead.

The `circuit_breaker_state` metric is defined but nothing sets it yet, so use the logs and the failed jobs.

**Diagnosis**:
```bash
# Look for failed model calls and failed jobs
docker compose logs worker | grep -E "trying next|Classification failed|Permanent error processing job"

# Check Anthropic API status
curl -s https://status.anthropic.com/api/v2/status.json | jq '.status'
```

**Resolution**:
1. If the provider is down: pause ingestion until it recovers. Failed jobs are not queued again; upload those files again with `?force=true`.
2. If the provider is up but classification still uses Sonnet: check `CIRCUIT_BREAKER_RECOVERY_SECONDS` (default 60). Restart the worker if it stays that way.

**Prevention**: Monitor the Anthropic status page and the count of failed jobs.

---

## 2. Redis Connection Timeout

**Symptoms**: 500 errors on API requests; rate limiting fails open; SSE streaming stops.

**Diagnosis**:
```bash
# Test Redis connectivity
redis-cli -u $REDIS_URL ping

# Check connection pool
redis-cli -u $REDIS_URL info clients
```

**Resolution**:
1. Check Redis memory usage (`info memory`). If at max, evict keys or scale.
2. Check network connectivity between API and Redis.
3. If Redis is unrecoverable: API will function without rate limiting (fails open). Queue processing stops until Redis returns.

**Prevention**: Set `maxmemory-policy allkeys-lru` in Redis config. Monitor `redis_connected_clients` metric.

---

## 3. Database Connection Pool Exhaustion

**Symptoms**: Slow API responses; `OperationalError: QueuePool limit` in logs; extraction jobs hang.

**Diagnosis**:
```bash
# Check active connections
psql $DATABASE_URL -c "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database();"

# Check pool settings
grep POOL_SIZE .env
```

**Resolution**:
1. Check for long-running queries: `SELECT pid, now() - pg_stat_activity.query_start AS duration, query FROM pg_stat_activity WHERE state != 'idle' ORDER BY duration DESC;`
2. Kill stuck queries: `SELECT pg_terminate_backend(pid);`
3. Increase `POOL_SIZE` if consistently near limit (default: 5, recommended: 10-20 for production).

**Prevention**: Set `pool_pre_ping=True` in SQLAlchemy config (already enabled). Monitor connection count vs pool size.

---

## 4. Queue Backlog (ARQ Worker Lag)

**Symptoms**: Document processing delays; extraction jobs queued but not starting; `/api/v1/jobs` shows many `queued` jobs.

**Diagnosis**:
```bash
# Check queue depth
redis-cli -u "$REDIS_URL" zcard "${WORKER_QUEUE:-docextract}"

# Check worker status
redis-cli -u "$REDIS_URL" get "${WORKER_QUEUE:-docextract}:health-check"
```

**Resolution**:
1. Check if worker process is running. Restart if crashed.
2. If queue is deep: scale workers horizontally (K8s: increase replica count in `deploy/k8s/overlays/production/`).
3. If a single job is stuck: check for a model timeout. The whole job is limited by `JOB_TIMEOUT_SECONDS`.

**Prevention**: Alert on queue depth > 100. Auto-scale workers based on queue length in K8s HPA.

---

## 5. Vector Index Slow Query

**Symptoms**: Search requests take > 1s; pgvector HNSW index scan shows sequential scan in `EXPLAIN`.

**Diagnosis**:
```sql
-- Check index usage
EXPLAIN ANALYZE SELECT * FROM content_embeddings ORDER BY embedding <=> $1 LIMIT 10;

-- Check index size
SELECT pg_size_pretty(pg_relation_size('content_embeddings_embedding_idx'));
```

**Resolution**:
1. Verify HNSW index exists: `\d content_embeddings` should show `content_embeddings_embedding_idx`.
2. If index is missing: `CREATE INDEX content_embeddings_embedding_idx ON content_embeddings USING hnsw (embedding vector_cosine_ops);`
3. If index exists but not used: run `VACUUM ANALYZE content_embeddings;` to update statistics.
4. If dataset grew significantly: consider increasing `m` and `ef_construction` parameters.

**Prevention**: Monitor search latency p95. Rebuild index after bulk ingestion.

---

## 6. OTEL Exporter Connection Failure

**Symptoms**: Traces not appearing in Jaeger/Tempo; `OTEL_ENABLED=true` but no trace data.

**Diagnosis**:
```bash
# Check OTEL endpoint
curl -s http://localhost:4317/health  # gRPC
curl -s http://localhost:4318/health  # HTTP

# Check env
echo $OTEL_EXPORTER_OTLP_ENDPOINT
```

**Resolution**:
1. OTEL failure is non-blocking by design. API continues operating normally.
2. Check that Jaeger/Tempo container is running: `docker-compose -f docker-compose.observability.yml ps`
3. Verify `OTEL_EXPORTER_OTLP_ENDPOINT` points to the correct host (default: `http://localhost:4317`).

**Prevention**: OTEL is feature-flagged (`OTEL_ENABLED=false` by default). Failures are logged but do not affect extraction pipeline.

---

## Escalation Path

1. **Automated recovery**: Circuit breaker for classification and the correction pass, extraction queue retry, Redis reconnect.
   Anthropic errors in the first extraction pass are not retried by the queue; the job fails.
   Extraction retries `httpx.TimeoutException`, built-in `ConnectionError`, and
   `OSError` for at most 3 attempts total. Attempts 1 and 2 request ARQ retry
   after 1 and 2 seconds, without marking the job failed. Attempt 3 attempts to record a
   terminal failure and raises the original error, even if failure reporting fails. Permanent errors are recorded
   as failed after one attempt (the existing ARQ result is a failed-status payload).
   This cap applies to `process_document`, not the judge task. Retries rerun the
   pipeline; terminal-job guards prevent rerunning completed, review, or cancelled
   jobs. This policy does not promise recovery after a worker crash.
2. **Manual intervention**: Restart service, scale workers, kill stuck queries
3. **Architecture change needed**: If failures are systemic (e.g., model provider consistently slow), consider adjusting circuit breaker thresholds or switching primary/fallback model ordering
