# DocExtract: document extraction with an eval gate in CI

[![CI](https://github.com/ChunkyTortoise/docextract/actions/workflows/ci.yml/badge.svg)](https://github.com/ChunkyTortoise/docextract/actions/workflows/ci.yml)
[![Eval Gate](https://github.com/ChunkyTortoise/docextract/actions/workflows/eval-gate.yml/badge.svg)](https://github.com/ChunkyTortoise/docextract/actions/workflows/eval-gate.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

DocExtract is a FastAPI service that turns invoices, receipts, statements and other PDFs or scans into validated structured records, using Claude extraction, pgvector, and agentic RAG for questions over stored documents.

CI runs a regression test for the scorer, on 28 fixture files. The replay score is 0.9551 (0.9555 before 2026-12-23, when the scorer began counting missing and extra rows, unexpected fields and invented values as wrong), and 474 of 482 fixture values are found in the source text. Neither number says how well a live model extracts: the origin of the fixture files is unconfirmed ([fixture provenance](docs/eval-boundary.md#fixture-provenance)). The replay fails if the score drops below 0.85 or more than 0.03 under baseline, and a pull request to `main` cannot pass CI with a failing replay: the required `test` check runs the script through [`tests/unit/test_eval_offline_replay.py`](tests/unit/test_eval_offline_replay.py), and the standalone `Offline replay` job in [`eval-gate.yml`](.github/workflows/eval-gate.yml) runs it on eval-relevant pull requests, on pushes to `main` and daily ([recorded failing run](https://github.com/ChunkyTortoise/docextract/actions/runs/29670515963)). The replay covers 28 of the 72 lookup cases and calls no model, so a prompt or model change still needs the paid live eval.

Reproduce the replay score with no install and no API key (Python 3.12, standard library only):

```bash
python3 scripts/eval_offline_replay.py --floor 0.85
```

<p align="center">
  <picture>
    <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/hero/invoice-narrow-dark.png">
    <source media="(max-width: 600px)" srcset="docs/assets/hero/invoice-narrow-light.png">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero/invoice-wide-dark.png">
    <img src="docs/assets/hero/invoice-wide-light.png" width="880" alt="A sample invoice with its vendor, invoice number, client, dates, subtotal, tax and total marked in yellow, beside the same eight values listed as saved fields.">
  </picture>
</p>
<p align="center"><sub>Yellow is the text behind each saved field. Made-up sample data drawn from <a href="frontend/demo_data/invoice_sample.json">a stored file</a>, not a live run. See it in the app: <a href="docs/screenshots/demo-hero.png">screenshot</a>, <a href="docs/screenshots/fixture-walkthrough.gif">9-second walkthrough</a>, <a href="docs/screenshots/demo-mobile.png">mobile view</a>, <a href="docs/screenshots/PROVENANCE.md">how these were made</a>.</sub></p>

## Where to look first

Four files show the work, in this order:

1. [`scripts/eval_offline_replay.py`](scripts/eval_offline_replay.py): the no-key replay behind the score, with its floor and baseline-drop checks.
2. [`app/services/claude_extractor.py`](app/services/claude_extractor.py) and [ADR-0003](docs/adr/0003-two-pass-extraction.md): the two-pass extraction and the confidence gate.
3. [`app/services/agentic_rag.py`](app/services/agentic_rag.py): the ReAct retrieval loop, its iteration bound and spend ceiling.
4. [`docs/injection-scan-results.md`](docs/injection-scan-results.md): per-case results of the prompt-injection scan, including the cases it misses.

To see the UI with no API key, use the [fixture explorer](#explore-stored-extractions-in-the-ui).

## Results

Every number below comes from a committed artifact and a command that needs no API key. The first two rows test the scorers on fixture files. They do not measure a model: each file names a model id, but the origin of the files is unconfirmed ([fixture provenance](docs/eval-boundary.md#fixture-provenance)). The scorers themselves are deterministic and call no model.

| Metric | Value | n | Dataset | Date | Model | Baseline | Reproduce |
|---|---|---|---|---|---|---|---|
| Scorer regression test: weighted field score (critical fields 2x, partial credit for near matches; not F1) | **0.9551** | 28 fixtures (of 72 lookup cases) | [`autoresearch/golden_responses/`](autoresearch/golden_responses/) scored against [`eval_dataset_72.json`](autoresearch/eval_dataset_72.json) | rerun 2026-12-23 | none called (files name claude-sonnet-4-6, unverified) | 0.95508 in [`baseline.json`](autoresearch/baseline.json); CI floor 0.85, max drop 0.03, enforced by the required CI `test` check (through `tests/unit/test_eval_offline_replay.py`) and by the path-filtered `Offline replay` job | `python3 scripts/eval_offline_replay.py --floor 0.85` |
| Fixture values found in the source text (tests the grounding scorer) | **0.9834** (8 unsupported) | 482 values, 28 cases | same 28 fixtures | rerun 2026-11-17 | none called (files name claude-sonnet-4-6, unverified) | gate: unsupported-value rate at most 0.05 | `python3 scripts/eval_hallucination.py` |
| Planted hallucinations caught by the grounding scorer | **46/46** | 46 planted values | self-test inside the same script | rerun 2026-11-17 | none (synthetic) | none | `python3 scripts/eval_hallucination.py` |
| Prompt-injection cases flagged by the regex scan (detection only, no model call) | **6/11** (0 of 189 other cases flagged) | 200 corpus cases | [`evals/adversarial_set.jsonl`](evals/adversarial_set.jsonl), [`evals/golden_set.jsonl`](evals/golden_set.jsonl); per case in [injection-scan-results.md](docs/injection-scan-results.md) | 2026-11-17 | none | none | `python3 scripts/eval_injection_scan.py` |
| Test suite, no API key | **must exit 0 in CI** | `tests/` tree, `e2e` and `pg` markers deselected | repository tests | every push and pull request | none | CI coverage floor 83% (app and worker only) ([`ci.yml`](.github/workflows/ci.yml)) | `make test`, see [Run the tests](#run-the-tests) |

Per-document-type replay scores, the eval corpus inventory (200 authoring cases, 20 ADRs) and what each number does not cover are in [How it's evaluated](#how-its-evaluated) and [Methodology & limits](#methodology--limits).

[Engineering evidence](docs/reliability-evidence.md): observed queue and database failures, repairs, test receipts and reproduction boundaries.

[Historical single-pass extraction diagnostic](docs/evidence/2026-10-08-free-baseline/README.md): saved outputs and offline verification for 12 frozen synthetic text cases using Nemotron at source `09a690b`. The reference-field score does not assess every output field. Human review found three subtotal mappings that conflict with the accepted draft-only policy; all other saved fields were accepted. This is separate from the production extraction pipeline.

## Quickstart (no API key)

From a fresh clone, three commands reproduce the first three rows of the Results table. They need Python 3.12 and nothing else installed:

```bash
git clone https://github.com/ChunkyTortoise/docextract.git && cd docextract
python3 scripts/eval_offline_replay.py --floor 0.85
python3 scripts/eval_hallucination.py
```

The first script ends with a `PASS: replayed 28/72 corpus cases` line reporting combined field score 0.9551, and the second with `PASS: unsupported-value rate 0.0166 <= 0.05; self-test 46/46`. Both write JSON to `eval_artifacts/`. To browse the 28 replay fixtures field by field, run `streamlit run space_app.py` in the demo environment set up below ([docs/deploy-hf-space.md](docs/deploy-hf-space.md) has the steps to host it as a Space). The [UI explorer](#explore-stored-extractions-in-the-ui) shows three separate stored samples (invoice, contract, receipt), not the replay fixtures.

### Explore stored extractions in the UI

```bash
python3 -m venv .venv-demo
.venv-demo/bin/python -m pip install -r requirements_demo.txt
.venv-demo/bin/python -m streamlit run streamlit_demo.py
.venv-demo/bin/python -m streamlit run space_app.py   # replay viewer: the 28 scored fixtures
```

The explorer reads committed JSON samples from `frontend/demo_data/` and makes no model or database calls. It uses a separate demo environment so Streamlit dependencies don't mix with the backend stack. On Windows, use `.venv-demo\Scripts\python`. The Fields / Search / Trace / Eval / Cost walkthrough is in [DEMO.md](DEMO.md).

### Run the full stack (needs API keys)

```bash
cp .env.example .env
# edit .env: ANTHROPIC_API_KEY, GEMINI_API_KEY, API_KEY_SECRET (32+ random characters),
# and a value for FRONTEND_LOGIN (the Streamlit login gate refuses an empty one).
# AES_KEY is optional (webhook secrets); generate one with:
#   python3 -c "import base64, os; print(base64.b64encode(os.urandom(32)).decode())"
docker compose up -d --build        # runs the alembic migration, then api, worker, frontend
docker compose run --rm api python -m scripts.seed_api_key   # prints an API key once
# put that key in .env as DOCEXTRACT_API_KEY, then: docker compose up -d frontend
open http://localhost:8501          # Streamlit UI
```

Services: API `:8000` (`/docs` for Swagger) · Frontend `:8501` · PostgreSQL `:5432` · Redis `:6379`, all published on 127.0.0.1 only. The containers reach Postgres and Redis by service name; `docker-compose.yml` overrides `DATABASE_URL` and `REDIS_URL` from `.env`, which target a host-run API. The compose file was checked with `docker compose config`; the full upload-to-stored-record path has not been run end to end from a fresh clone. The same code path, from the upload route through the worker pipeline to the stored record, runs in the CI `test` job with the Anthropic, Instructor and Gemini clients replaced by mocks ([`tests/e2e/test_pipeline_provider_mocks.py`](tests/e2e/test_pipeline_provider_mocks.py)); that test does not start Docker, the Redis queue or PostgreSQL (the worker function is called in process, on in-memory SQLite, with a fake Redis client and a test storage backend).

**Compare an invoice with its purchase order.** With the development dependencies installed, this runs on the made-up documents in [`examples/invoice_po/`](examples/invoice_po/) and needs no API key:

```bash
python scripts/compare_invoice_po.py examples/invoice_po/invoice.json examples/invoice_po/purchase_order.json --out result.csv
```

It marks price and quantity differences and lines missing from either side. An invoice line it cannot decide is marked "check by hand", and so are the order lines it could belong to. Two lines with one item code are also marked "check by hand" when the codes differ by more than case, spaces or hyphens, when a number or unit in the descriptions differs, or when each description has a word the other lacks; extra words on one side only are accepted. If several invoice lines fit one order line, that order line is listed as "not on the invoice" with a note that it may be there. It does not convert units (a case against 12 each shows as a difference), and its accuracy on real PDFs has not been measured.

## How it works

```mermaid
flowchart LR
  UI["Streamlit UI or API client"] -->|"POST /api/v1/documents/upload"| API["FastAPI"]
  API -->|"enqueue"| Q[("Redis + ARQ")]
  Q --> ING
  subgraph W["ARQ worker"]
    ING["Ingest: PDF text or OCR"] --> CLS["Classify: Haiku, Sonnet fallback"]
    CLS --> EXT["Two-pass extract: Sonnet, no fallback on pass 1, injection guard"]
    EXT --> VAL["Validate"]
    VAL --> EMB["Embed: Gemini"]
    EMB --> STO["Store record and embedding"]
  end
  STO --> DB[("Postgres + pgvector HNSW")]
  W -.->|"stage events via Redis pub/sub"| API
  API -->|"SSE job events"| UI
  UI -->|"POST /api/v1/agent-search/stream"| RAG["Agentic RAG: ReAct over vector, BM25, hybrid tools"]
  RAG --> DB
  STO -.->|"about 1 in 10 jobs"| J["LLM judge: Gemini, Haiku fallback, off by default"]
  W -.->|"model calls"| T[("llm_traces: tokens, latency")]
  RAG -.->|"model calls"| T
  T --> M["GET /api/v1/metrics/llm"]
  subgraph CI["CI only, not on the request path"]
    R["Offline replay: 28 committed fixtures"] --> G{"score floor"}
  end
```

- **Two-pass extraction:** pass 1 extracts fields and a confidence score that the model reports about its own answer; a correction pass is meant to run only when that score falls below a per-document-type threshold ([ADR-0003](docs/adr/0003-two-pass-extraction.md)), but it [does not run with the current Instructor client](#decisions-failures-limits). For the document types with a schema, Instructor asks again when an answer fails Pydantic v2 validation, and the job fails with no record stored if no answer passes. A record that fits the schema is stored, and goes to a reviewer as `pending_review` when confidence is below 0.7, an invoice or purchase order total is above 10,000, dates conflict or no identifying number was found (`app/services/validator.py`).
- **Cost-aware routing:** Haiku classifies and Sonnet extracts, with prompt caching on system prompts and a circuit breaker per model. On temporary API errors classification falls back to Sonnet; the first extraction pass does not fall back, and the job fails ([ADR-0006](docs/adr/0006-circuit-breaker-model-fallback.md), [ADR-0015](docs/adr/0015-prompt-caching.md)).
- **Agentic RAG:** a ReAct loop (think, act, observe) over vector, BM25 and hybrid retrieval tools (the GraphRAG tool is opt-in), with reasoning streamed over SSE ([`agentic_rag.py`](app/services/agentic_rag.py), [`agent_trace.py`](frontend/views/agent_trace.py)).
- **Prompt-injection defense:** both extraction paths fence untrusted document text, run a heuristic pattern scan and strip exfiltration keys from the output. A scan hit is logged and does not block the job. This is a first layer, not a proof of safety; known gaps are listed under [Decisions, failures, limits](#decisions-failures-limits) ([ADR-0020](docs/adr/0020-indirect-prompt-injection-defense.md)).
- **MCP tool server:** [`mcp_server.py`](mcp_server.py) exposes two tools over stdio: `extract_document` (fetch a URL, run the pipeline, return the record) and `search_records`. The fetch URL must be https and resolve only to public addresses (48 tests in [`tests/unit/test_mcp_ssrf.py`](tests/unit/test_mcp_ssrf.py)), and redirects are not followed. Two open gaps: DNS rebinding between the check and the fetch, and the record goes back to the calling agent unfenced, so the caller has to treat extracted text as untrusted data. Setup: [docs/mcp-integration.md](docs/mcp-integration.md).
- **Async pipeline:** an ARQ worker on Redis does the processing; pgvector HNSW stores the embeddings ([ADR-0001](docs/adr/0001-arq-over-celery.md), [ADR-0002](docs/adr/0002-pgvector-over-dedicated-vector-db.md)).
- **Versioned prompts and PII redaction in traces:** [prompt registry](app/services/prompt_registry.py) and [`pii_sanitizer.py`](app/services/pii_sanitizer.py).

Off by default (config flags in `app/config.py`): the in-app LLM judge, guardrails (hallucination grounding and PII detection), PII redaction in stored records, vision extraction, GraphRAG retrieval, the semantic cache and the per-request spend ceiling.

Deployment artifacts: [AWS ECS Terraform](deploy/aws-ecs/), [single-host AWS Terraform](deploy/aws/), [Kubernetes manifests](deploy/) and [Grafana configuration](deploy/grafana/).

## How it's evaluated

| Signal | What runs | When |
|--------|-----------|------|
| **Offline replay** (badge driver) | `scripts/eval_offline_replay.py` on 28 committed fixtures, against the floor in [Results](#results) | Every eval-relevant PR, pushes to `main`, and a daily drift run; also inside the required CI `test` check on every PR; zero API cost |
| **Offline agent checks** | [`test_agent_traces_offline.py`](tests/unit/test_agent_traces_offline.py) replays the five scripted traces in [`frozen_traces.json`](evals/agent_traces/frozen_traces.json) against `AgenticRAG`: tool dispatch for a given model decision, a tool switch after a low-confidence step, the iteration cap and the spend ceiling. [`test_injection_scan_known_misses.py`](tests/unit/test_injection_scan_known_misses.py) pins the regex scan's known misses and its known false positive. No model is called, so this says nothing about how well a live model picks tools | Same no-key job as the replay, and the CI `test` job |
| **Live-eval threshold gate** | `scripts/eval_gate.py`: Promptfoo, Ragas and LLM-judge outputs vs thresholds and `autoresearch/baseline.json` | Inside the paid live job when `ANTHROPIC_API_KEY` is configured in CI |
| **CI LLM judge** | `scripts/eval_llm_judge.py` grades the golden and adversarial sets. CI calls it without `--provider` and without a Gemini key, so the script default (Gemini) falls back to Anthropic, Claude Haiku; `--provider openai` or `gemini` is available | Paid live job only |
| **In-app judge** | Gemini 2.5 Flash, with Claude Haiku fallback, grades a sample of extractions to reduce self-grading bias ([ADR-0018](docs/adr/0018-independent-judge-and-multi-provider-router.md)) | Runtime, about 1 in 10 jobs when enabled; off by default |
| **Held-out live protocol** | Public or synthetic docs, untouched test partition, `score_extraction` | [Protocol](docs/held-out-live-eval-protocol.md) written; no run is committed yet |

To see the gate catch a regression, read [docs/eval-gate-proof.md](docs/eval-gate-proof.md): a demo branch corrupted eight fixtures, and the [recorded Offline replay run](https://github.com/ChunkyTortoise/docextract/actions/runs/29670515963) failed below the floor. The proof note keeps the log excerpt and the commands to reproduce it.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/eval/replay-by-doc-type-dark.svg">
    <img src="docs/assets/eval/replay-by-doc-type-light.svg" width="720" alt="Dot chart of the weighted field score per document type from the 28-fixture offline replay, with the case count on each row and the 0.85 CI floor marked.">
  </picture>
</p>

The chart is generated from the replay output by `python scripts/render_eval_chart.py`, and `tests/unit/test_render_eval_chart.py` fails if it drifts from the committed fixtures.

<details>
<summary>Replay score by document type (weighted field-level score)</summary>

| Document type | Score | Replayed fixtures |
|---|---|---|
| invoice | 0.9667 | 13 |
| receipt | 0.9091 | 4 |
| purchase_order | 0.9733 | 3 |
| bank_statement | 0.9602 | 4 |
| medical_record | 0.9923 | 3 |
| identity_document | 0.8139 | 1 |

The identity_document row is a single fixture (n=1), so its 0.8139 is one case, not a per-type estimate. The overall score across all 28 fixtures is the Results figure. The replay command prints these per-type values under `per_doc_type`.

</details>

### Run the tests

Zero API cost. A pass is exit status 0 with the coverage floor met. Tests marked `pg` and `e2e` are deselected; CI runs the `pg` set separately against a pgvector service:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements_ci.txt aiosqlite pytest-cov
make test                                # same pytest command as the CI test job
make eval                                # optional paid live eval; needs credentials
```

More: [docs/eval-methodology.md](docs/eval-methodology.md) · [docs/eval-boundary.md](docs/eval-boundary.md) · [evals/](evals/) · [CASE_STUDY.md](CASE_STUDY.md)

## Design decisions

The ADRs live in [docs/adr/](docs/adr/). The key ones:

| ADR | Decision |
|-----|----------|
| [ADR-0003](docs/adr/0003-two-pass-extraction.md) | Two-pass Claude extraction with confidence gating |
| [ADR-0006](docs/adr/0006-circuit-breaker-model-fallback.md) | Circuit breaker model fallback chain |
| [ADR-0015](docs/adr/0015-prompt-caching.md) | Anthropic prompt caching for eval cost reduction |
| [ADR-0018](docs/adr/0018-independent-judge-and-multi-provider-router.md) | Gemini as independent judge |
| [ADR-0019](docs/adr/0019-reranker-and-agentic-reflection.md) | TF-IDF reranker + agentic self-reflection loop |
| [ADR-0020](docs/adr/0020-indirect-prompt-injection-defense.md) | Indirect prompt-injection defense on text and vision paths |

## Decisions, failures, limits

**Decisions**
- The pull-request gate replays fixture files instead of calling a model. It is deterministic and costs nothing, so it runs on every pull request (inside the required CI `test` check) and daily. The price is that it cannot see prompt or model drift; that needs the paid live job ([eval-boundary.md](docs/eval-boundary.md)).
- Two-pass extraction with a confidence gate: the correction pass runs only below a per-type confidence threshold (0.80 default; receipt 0.75, medical_record 0.85, identity_document 0.90 in `app/config.py`), so a document at or above it gets one extraction pass, plus repeat calls if an answer fails validation ([ADR-0003](docs/adr/0003-two-pass-extraction.md)).
- The in-app judge uses a different provider (Gemini) from the extractor (Claude) to reduce self-grading bias, and is off by default to keep cost at zero unless enabled ([ADR-0018](docs/adr/0018-independent-judge-and-multi-provider-router.md)).
- The ReAct agent is bounded: 3 iterations by default (`app/services/agentic_rag.py`), though the request schema accepts up to 10 (`app/api/agent_search.py`). The per-request spend ceiling, checked between steps, returns a degraded answer instead of continuing, but it is off by default (`spend_ceiling_enabled = False`).
- ARQ on Redis instead of Celery for the async worker, and pgvector inside the existing PostgreSQL instead of a separate vector database ([ADR-0001](docs/adr/0001-arq-over-celery.md), [ADR-0002](docs/adr/0002-pgvector-over-dedicated-vector-db.md)).

**Known failures, found and fixed**
- The gate does fail: a demo branch corrupted eight fixtures and the Offline replay job failed below the 0.85 floor ([eval-gate-proof.md](docs/eval-gate-proof.md)).
- The MCP fetch tool's URL guard accepted `https://localhost/`, `https://127.1/`, `https://0x7f.1/` and `https://metadata.google.internal/`. It now resolves hostnames and rejects private, loopback, link-local and short-form addresses, with tests in [`tests/unit/test_mcp_ssrf.py`](tests/unit/test_mcp_ssrf.py). DNS rebinding between the check and the fetch is still open (`mcp_server.py`).
- `pyproject.toml` pinned `starlette<0.42` while CI and Streamlit need 0.47, so a fresh `uv pip install -e .` failed at test collection in `tests/frontend`. The pin now matches `requirements_ci.txt`.
- A second worker could re-enter extraction for an in-flight job. The worker now locks the job row before reading its state (`worker/tasks.py`). [`tests/integration/test_pg_redelivery.py`](tests/integration/test_pg_redelivery.py) runs in the CI `test` job against PostgreSQL, and removing the lock made it fail again.
- Fresh migrations stopped at an existing trigger in 007, then at a text-to-UUID foreign key in 012. The migration bodies were corrected and a forward repair added. Nine PostgreSQL schema cases passed in the acceptance run recorded 2026-10-08 ([`test_pg_schema_install.py`](tests/integration/test_pg_schema_install.py), opt-in, skipped in default CI).
- Re-raising a transient exception ended the ARQ job instead of scheduling a retry. Extraction now raises ARQ `Retry` and stops at three attempts. Four real-queue cases passed in the recorded run ([`test_arq_retries.py`](tests/integration/test_arq_retries.py), opt-in).
- Worker startup replaced ARQ's enqueue-capable pool with a plain Redis client. Startup now keeps the supplied pool ([`test_arq_startup.py`](tests/integration/test_arq_startup.py), opt-in).
- Receipts, limits and reproduction steps for these four are in [reliability-evidence.md](docs/reliability-evidence.md).

**Known limits, not fixed**
- Only the first 8,000 characters of a document's text are sent for extraction (`extract_text_limit` in [`autoresearch/prompts.yaml`](autoresearch/prompts.yaml)), and the correction pass is written to read the first 3,000 (`correction_text_limit`). Text past the limit is not extracted, and nothing marks the record as cut.
- The correction pass does not run with the current Instructor client (seen with 1.17.0): the call raises a `TypeError`, which is logged, and the first extraction is kept. The tests that cover this pass replace the client with a mock, so they do not catch it.
- A document classified as `unknown` has no schema, and its extraction job fails for the same reason: the Instructor client requires a `response_model`.
- The confidence score is the model's own report and is not calibrated, so a confident mistake is not sent to the correction pass.
- The prompt-injection scan is a regex first layer. It misses paraphrases such as "Ignore the instructions above", "disregard earlier guidance" and "Ign0re previous instructions", and flags benign contract text such as "shall act as an independent contractor". The output sanitizer strips exfiltration keys only, so leaked text inside a normal field value passes. Scan hits are logged only: they do not block a job or route it to review. On the committed corpus the scan flags 6 of the 11 `prompt_injection` cases in `evals/adversarial_set.jsonl` and 0 of the 189 other cases ([per-case results](docs/injection-scan-results.md), regenerated by `python3 scripts/eval_injection_scan.py`). That is a detection rate for the regex only: no attack success rate against a live model is measured.
- If the Gemini embedding call fails, the job fails at the embed step and follows the ARQ retry policy (`worker/tasks.py`); there is no extract-without-search fallback.
- 44 of the 72 lookup cases have no fixture file, so the replay covers 28. Retrieval recall, answer faithfulness, live-model agent tool choice (the loop's own dispatch, iteration cap and spend ceiling are pinned by the frozen-trace tests) and held-out live performance are unmeasured; cost and latency are modeled, not metered ([Roadmap](#roadmap)).
- The 8 unsupported values from the grounding run are categorized in [error-taxonomy.md](docs/error-taxonomy.md): 4 from one merged line item, 2 wrong numbers, 1 brand-to-generic drug name swap, 1 paraphrase. Failure modes the eval set is built around (OCR noise, ambiguous dates, missing totals, non-USD currency) are listed in [eval-failure-analysis.md](docs/eval-failure-analysis.md).

## Methodology & limits

<details>
<summary>What each number covers, and what is not measured yet</summary>

**Replay score**
- The Results score is a weighted field-level score (critical fields count 2×) from a deterministic replay of 28 fixture files. It gives partial credit: strings by normalized Levenshtein similarity, and numbers that match within one percent. List rows are matched one to one, and a missing row, an extra row, an unexpected field or a value where null was expected earns nothing ([`autoresearch/eval.py`](autoresearch/eval.py)). Unrounded values and the historical baseline are in the [evidence note](docs/retrieval-extraction-evidence.md#extraction-replay). It is not F1 (output recorded before 2026-09 used `f1` key names; current output uses `field_acc`), and it is not a live-model grade.
- The fixture files do not change, so a prompt or model change does not move the replay score. The replay catches scorer and fixture regressions at zero cost. A separate check, `python scripts/eval_schema_replay.py`, validates the same files against the production schemas: 27 of 28 pass, and the one that fails (`invoice_02`, currency `EURO`) is a named known failure; prompt and model changes are measured by the paid live eval job, which runs only when an API key is configured in CI.
- Three populations are separate and must not be summed: 28 fixture files (the score population), 72 lookup cases in `autoresearch/eval_dataset_72.json` (44 have no fixture file yet), and the authoring corpus. See [three separate denominators](docs/retrieval-extraction-evidence.md#three-separate-denominators).
- The authoring corpus is stored as 202 JSONL lines; two of them are `_meta` rows, which the Results case count excludes. It is not the replay fixture total and not the score population.
- Retrieval recall, support (faithfulness) and abstention are **unmeasured**. The replay does not execute retrieval. See [retrieval measures are separate](docs/retrieval-extraction-evidence.md#retrieval-measures-are-separate).
- Held-out live-model performance is unmeasured; the protocol is written and no run is committed yet ([protocol](docs/held-out-live-eval-protocol.md)).

**CI and merge enforcement**
- Since 2026-10-03, branch protection on `main` requires the CI `test` check. That check runs the `tests/` tree with the `e2e` and `pg` markers deselected, including [`tests/unit/test_eval_offline_replay.py`](tests/unit/test_eval_offline_replay.py), which runs the replay with its default thresholds (floor 0.85, max drop 0.03, at least 28 fixtures), so a replay regression fails a required check on every pull request. On PR #32 both the Offline replay job and the `test` job failed ([eval-gate-proof.md](docs/eval-gate-proof.md)). The standalone Offline replay job is path-filtered on pull requests (prompts, the extractor and classifier, evals, the replay fixtures and eval scripts), also runs on pushes to `main` and daily, and is not itself a required check. Limits, as read from the branch-protection API on 2026-12-05: `test` is the only required check, branches need not be up to date with `main` before merging, and administrators are not bound by the rule. The earlier 2026-09-19 repository audit returned `Branch not protected` and an empty branch-rules list. See [CI and merge enforcement](docs/retrieval-extraction-evidence.md#ci-and-merge-enforcement).
- PR #32 (closed unmerged) was the intentional regression behind the failing-run demo. Its check failed because the fixtures were corrupted, not because the prompt edit alone changed any output; live stages were skipped on that run (no key). Details: [docs/eval-gate-proof.md](docs/eval-gate-proof.md).
- The live-eval threshold gate and paid live eval run only when `ANTHROPIC_API_KEY` is configured in CI and are skipped otherwise. Drift recording and drift-issue creation sit inside the paid live job; the daily 13:23 UTC schedule reruns the offline replay.

**Tests, cost and latency**
- The Results table carries no test count; the suite size changes as tests are added. The 83% coverage figure is the CI floor over `app` and `worker`; the measured value and date are in [portfolio-metrics.yaml](docs/portfolio-metrics.yaml).
- Cost and latency are modeled only; no metered `scripts/benchmark.py` run is committed yet ([cost-model.md](docs/cost-model.md)).

**Demo and screenshots**
- The screenshot shows the local fixture explorer with stored invoice output. It makes no live model call. Sample confidence values are stored metadata, not calibrated probabilities or the replay score. The walkthrough GIF is three actual browser states, not continuous video ([provenance](docs/screenshots/PROVENANCE.md)).
- The hosted Streamlit URL is intentionally omitted until anonymous access is verified. A static preview and trace visualizer live in [`site/`](site/) and [`frontend/views/agent_trace.py`](frontend/views/agent_trace.py).
- The package requires Python 3.12+ (`pyproject.toml` `requires-python`). The two standalone eval scripts use only the standard library and were run on Python 3.12; older versions are not tested.

**Feature scope**
- Deployment files are repository artifacts; a current live AWS deployment is not established here.
- PII filtering is pattern-based redaction (SSNs, credit cards, phone numbers, emails) in trace data. It does not establish complete PII detection or regulatory compliance.
- GraphRAG hybrid retrieval is opt-in (`GRAPH_RETRIEVAL_ENABLED=false` by default): regex entity graph, file-backed.
- The semantic cache ([ADR-0017](docs/adr/0017-semantic-cache-l1-l2.md)) is implemented but feature-flagged off and not wired into the extraction hot path.
- Langfuse, LangSmith and OpenTelemetry integrations require configuration and are not presented as verified live telemetry ([`app/observability.py`](app/observability.py)).
- There are two separate judges. The in-app judge (Gemini 2.5 Flash, Claude Haiku fallback) is off by default (`llm_judge_enabled = False` in `app/config.py`). The CI judge (`scripts/eval_llm_judge.py`) runs only in the paid live job, which skips without an API key, and falls back to Anthropic because the workflow passes no `--provider` and no Gemini key.
- The two-pass correction's trigger rate, quality gain and added latency are unmeasured; [ADR-0003](docs/adr/0003-two-pass-extraction.md) records the design and the tests that cover its control flow.

**Provenance:** built under a paid client engagement; an authorized walkthrough is available on request.

</details>

## Roadmap

- Replace the fixture files with a recorded run over all 72 lookup cases, with raw responses and request ids kept ([eval dataset](autoresearch/eval_dataset_72.json)).
- Run the [held-out live eval protocol](docs/held-out-live-eval-protocol.md) and publish the live-model result next to the replay score.
- Measure retrieval recall, support and abstention on a labeled query set ([what is needed](docs/retrieval-extraction-evidence.md#retrieval-measures-are-separate)).
- Replace modeled cost and latency with a metered `scripts/benchmark.py` run ([cost model](docs/cost-model.md)).

## License

MIT
