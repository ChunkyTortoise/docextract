from __future__ import annotations

import base64
import binascii
import difflib
import json
import logging
from pathlib import Path

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings

_DEFAULT_DEMO_API_KEY = "demo-key-docextract-2026"

logger = logging.getLogger(__name__)

# .env is shared with the frontend, eval scripts and docker compose; these prefixes belong
# to them and are not typos.
_FOREIGN_ENV_PREFIXES = ("BRAINTRUST_", "FRONTEND_", "DOCEXTRACT_", "POSTGRES_", "VITE_", "NEXT_")


def unknown_env_file_keys(env_file: str | Path, known: set[str]) -> list[str]:
    """Keys in *env_file* that Settings does not read (case-insensitive), minus foreign ones."""
    path = Path(env_file)
    if not path.is_file():
        return []
    from dotenv import dotenv_values

    known_lower = {k.lower() for k in known}
    return sorted(
        key
        for key in dotenv_values(path)
        if key.lower() not in known_lower and not key.upper().startswith(_FOREIGN_ENV_PREFIXES)
    )


def warn_unknown_env_file_keys(env_file: str | Path, known: set[str]) -> list[str]:
    """Log a warning per unknown key (with a close-match hint). Never raises."""
    try:
        unknown = unknown_env_file_keys(env_file, known)
    except Exception:  # a broken .env must not take the app down here
        return []
    for key in unknown:
        close = difflib.get_close_matches(key.lower(), sorted(known), n=1)
        hint = f" (did you mean {close[0].upper()}?)" if close else ""
        logger.warning("Unknown setting %s in %s is ignored%s", key, env_file, hint)
    return unknown


def _check_aes_key(value: str) -> None:
    """AES_KEY must be base64 that decodes to exactly 32 bytes (AES-256-GCM)."""
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("aes_key must be valid base64") from exc
    if len(raw) != 32:
        raise ValueError(f"aes_key must decode to 32 bytes, got {len(raw)}")


class Settings(BaseSettings):
    # Database
    database_url: str = "postgresql+asyncpg://user:pass@localhost:5432/docextract"
    redis_url: str = "redis://localhost:6379/0"

    # Auth
    # anthropic_api_key is consumed as a plain str by call sites outside this
    # fix's scope (e.g. app/services/claude_extractor.py), so it stays str
    # and is only hidden from repr/str via Field(repr=False).
    anthropic_api_key: str = Field(default="", repr=False)
    openai_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    api_key_secret: SecretStr = SecretStr("change-me-32-chars-minimum-secret")

    # Storage
    storage_backend: str = "local"  # "local" or "r2"
    storage_local_path: str = "./storage/local"
    r2_account_id: str = ""
    # r2_access_key_id/r2_secret_access_key are consumed as plain str by
    # app/storage/r2.py and mocked as plain str in tests/unit/test_storage.py
    # (out of scope for this fix), so they stay str with repr hidden.
    r2_access_key_id: str = Field(default="", repr=False)
    r2_secret_access_key: str = Field(default="", repr=False)
    r2_bucket_name: str = "docextract"

    # Encryption
    # aes_key is consumed as a plain str by app/api/documents.py (out of
    # scope for this fix), so it stays str with repr hidden.
    aes_key: str = Field(default="", repr=False)  # base64-encoded 32-byte key for AES-GCM

    # API
    cors_origins: list[str] = ["http://localhost:8501"]
    log_level: str = "INFO"

    # Processing limits
    max_file_size_mb: int = 50
    max_pages: int = 100
    # Pieces of up to 2,000 characters embedded per document. 200 cover about 360,000
    # characters, at most 2 embedding requests. The job says so when text is left out.
    embedding_max_chunks: int = Field(default=200, ge=1)
    ocr_engine: str = "tesseract"  # "tesseract", "paddle", or "vision"
    vision_extraction_enabled: bool = False  # when True, route image MIMEs to vision_extractor

    # Parser decoded-resource budgets (checked before allocation, lane B B8)
    parser_max_image_pixels: int = 40_000_000  # per decoded image / rendered page
    parser_max_document_pixels: int = 200_000_000  # per document (pages + attachments)
    parser_max_attachment_bytes: int = 50 * 1024 * 1024  # per email attachment (decoded)
    parser_attachment_budget_bytes: int = 150 * 1024 * 1024  # shared per email
    parser_time_budget_seconds: float = 120.0  # wall clock for blocking parsing

    # Worker
    worker_queue: str = "docextract"
    worker_max_jobs: int = 10
    job_timeout_seconds: int = 300

    # Extraction
    extraction_confidence_threshold: float = 0.8
    confidence_thresholds: dict[str, float] = {
        "invoice": 0.80,
        "purchase_order": 0.80,
        "receipt": 0.75,
        "bank_statement": 0.80,
        "identity_document": 0.90,
        "medical_record": 0.85,
        "unknown": 0.80,
    }

    # Environment
    environment: str = "development"

    # Demo mode
    demo_mode: bool = False
    demo_api_key: SecretStr = SecretStr(_DEFAULT_DEMO_API_KEY)

    # Active learning
    active_learning_enabled: bool = False

    # GraphRAG hybrid retrieval (opt-in entity graph + BM25)
    graph_retrieval_enabled: bool = False
    graph_store_path: str = "data/knowledge_graph.json"

    # RAGAS evaluation pipeline
    ragas_enabled: bool = False

    # LLM-as-judge evaluator
    llm_judge_enabled: bool = False

    # Agent evaluation framework
    agent_eval_enabled: bool = False

    # Guardrails — PII detection and hallucination boundary checking
    guardrails_enabled: bool = False

    # PII redaction at persistence and response boundaries. guardrails_enabled
    # only detects and flags; this flag actually replaces PII values with
    # redaction tokens before records are stored or returned.
    pii_redaction_enabled: bool = False

    # Semantic cache — cache LLM responses by embedding similarity
    semantic_cache_enabled: bool = False
    semantic_cache_similarity_threshold: float = 0.95
    semantic_cache_ttl_seconds: int = 3600

    # Observability
    otel_enabled: bool = False
    otel_service_name: str = "docextract"
    # OTLP span export — set to your Jaeger/Tempo/Honeycomb gRPC endpoint
    # e.g. http://jaeger:4317 (local dev) or https://api.honeycomb.io:443 (cloud)
    otel_exporter_otlp_endpoint: str = ""
    otel_exporter_otlp_insecure: bool = True  # False for TLS endpoints (cloud)

    # LangSmith tracing
    langsmith_enabled: bool = False
    langsmith_api_key: SecretStr = SecretStr("")
    langsmith_project: str = "docextract"

    # Langfuse cloud tracing
    langfuse_enabled: bool = False
    langfuse_public_key: SecretStr = SecretStr("")
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_host: str = "https://cloud.langfuse.com"

    # Local LoRA adapter — feature-flagged, falls back to Claude when disabled/unavailable
    use_local_adapter: bool = False

    # Model routing — fallback chains and circuit breaker config (Anthropic only in production)
    extraction_models: list[str] = ["claude-sonnet-4-6", "claude-haiku-4-5-20251001"]
    classification_models: list[str] = ["claude-haiku-4-5-20251001", "claude-sonnet-4-6"]
    circuit_breaker_failure_threshold: int = 5
    circuit_breaker_recovery_seconds: float = 60.0

    # Spend ceiling — enforced before each model call in the agentic RAG loop.
    # Disabled by default; inert while off (deploy decision belongs to the operator).
    spend_ceiling_enabled: bool = False
    spend_ceiling_per_request_usd: float = 0.50
    spend_ceiling_per_day_usd: float = 25.0

    @field_validator("database_url", mode="before")
    @classmethod
    def fix_database_url(cls, v: str) -> str:
        # Render (and Heroku) provide postgres:// or postgresql:// — both need asyncpg driver
        if v.startswith("postgres://"):
            return v.replace("postgres://", "postgresql+asyncpg://", 1)
        if v.startswith("postgresql://"):
            return v.replace("postgresql://", "postgresql+asyncpg://", 1)
        return v

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: str | list[str]) -> list[str]:
        if isinstance(v, str):
            return json.loads(v)
        return v

    @field_validator("confidence_thresholds", mode="before")
    @classmethod
    def parse_confidence_thresholds(cls, v: str | dict) -> dict:
        if isinstance(v, str):
            return json.loads(v)
        return v

    @model_validator(mode="after")
    def validate_production_secrets(self) -> Settings:
        if self.environment != "development":
            if self.api_key_secret.get_secret_value() == "change-me-32-chars-minimum-secret":
                raise ValueError(
                    "api_key_secret must be changed from the default value in non-development environments"
                )
            if self.demo_mode and self.demo_api_key.get_secret_value() == _DEFAULT_DEMO_API_KEY:
                raise ValueError(
                    "demo_api_key must be changed from the published default when demo_mode "
                    "is enabled in non-development environments"
                )
            if self.aes_key:
                _check_aes_key(self.aes_key)
        return self

    @model_validator(mode="after")
    def _warn_unknown_env_keys(self) -> Settings:
        """extra="ignore" hides .env typos, so surface them as warnings (never an error)."""
        env_file = self.model_config.get("env_file")
        if isinstance(env_file, str | Path):
            warn_unknown_env_file_keys(env_file, set(type(self).model_fields))
        return self

    # extra="ignore": .env is shared with the frontend, eval scripts and docker compose
    # (BRAINTRUST_PROJECT, FRONTEND_LOGIN, DOCEXTRACT_API_KEY), which Settings does not read.
    # Without it, a fresh copy of .env.example crashes the API at import.
    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


settings = Settings()
