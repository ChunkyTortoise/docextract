# DocExtract AI

## Stack
FastAPI | SQLAlchemy | pgvector | ARQ (async queue) | Redis | Anthropic | google-genai (Gemini Embedding) | Streamlit | PostgreSQL | Python

## Architecture
3-service document extraction platform: API (FastAPI) + Worker (ARQ) + Frontend (Streamlit). Documents → extract → embed (pgvector) → semantic search. Migrations: `alembic/`. Key fix: migration `002_pgvector_extension.py` uses `sa.Text()` (not `Vector(384)`); `WorkerSettings.redis_settings` must be `RedisSettings.from_dsn(settings.redis_url)`.
- `app/`: FastAPI routes and services
- `worker/`: ARQ job processor
- `frontend/`: Streamlit UI
- `alembic/`: DB migrations (001-015; `alembic upgrade head` applies them)
- `site/`: static marketing front door (eval-first narrative; serve with `python -m http.server --directory site`)

## Deploy
Self-hosted via `docker compose up`:
- API: http://localhost:8000
- Worker: ARQ background service
- Frontend: http://localhost:8501
Also supports: Render Blueprint, K8s/Kustomize, AWS Terraform (RDS+ElastiCache)

## Test
```pytest tests/  # current suite; do not publish a collected-test count```

## Key Env
ANTHROPIC_API_KEY, DATABASE_URL, REDIS_URL, SECRET_KEY
OTEL_ENABLED (default false), EXTRACTION_MODELS, CLASSIFICATION_MODELS
LANGFUSE_* (human gate on live demo), OPENAI_API_KEY (optional eval-time multiprovider)

## Notes for agents
- Do not invent secrets, walkthrough URLs or metrics. A person supplies the Langfuse and Anthropic API keys.
- The replay score (0.9551) is a regression test for the scorer, on 28 fixture files whose origin is unconfirmed. Do not present it as model accuracy or F1. Cost and latency figures are modeled until measured.
- Keep the Streamlit frontend; do not rewrite it in Next.js.
- GraphRAG is optional and lives under `app/services/graph_rag/`, gated by `graph_retrieval_enabled` (search mode `graph`; hybrid search adds it as a third ranking when the flag is on).
- The semantic cache is not on the extraction path.
