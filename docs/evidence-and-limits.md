# Evidence and limits

The full detail behind the [README](../README.md): every reported number, how the pipeline behaves, what was found and fixed, and what is not measured.

CI runs a regression test for the scorer, on 28 fixture files. The replay score is 0.8622 (0.8652 until 2026-12-28, when a wrong number stopped earning credit, and 0.9551 until 2026-12-24, when the [answer key was corrected](evidence/2026-12-24-answer-key/README.md) and the unchanged fixture files turned out to leave out or alter values that the documents print), and 474 of 482 fixture values are found in the source text. Neither number says how well a live model extracts: the origin of the fixture files is unconfirmed ([fixture provenance](eval-boundary.md#fixture-provenance)). The replay fails if the score drops below 0.85, and a pull request to `main` cannot pass CI with a failing replay: the required `test` check runs the script through [`tests/unit/test_eval_offline_replay.py`](../tests/unit/test_eval_offline_replay.py), and the standalone `Offline replay` job in [`eval-gate.yml`](../.github/workflows/eval-gate.yml) runs it on eval-relevant pull requests, on pushes to `main` and daily ([recorded failing run](https://github.com/ChunkyTortoise/docextract/actions/runs/29670515963)). The replay covers 28 of the 72 lookup cases and calls no model. A second check, [`scripts/replay_recorded.py`](../scripts/replay_recorded.py), replays the [72 recorded cases](evidence/recorded-sonnet-5-6-iso-dates/README.md) and fails when the extraction prompt, schema or evaluated model changes without a new recording.

## Results

Every number below comes from a committed artifact and a command that needs no API key. The first two rows test the scorers on fixture files. They do not measure a model: each file names a model id, but the origin of the files is unconfirmed ([fixture provenance](eval-boundary.md#fixture-provenance)). The scorers themselves are deterministic and call no model.

| Metric | Value | n | Dataset | Date | Model | Baseline | Reproduce |
|---|---|---|---|---|---|---|---|
| Scorer regression test: weighted field score (critical fields 2x, partial credit for near text matches, none for a wrong number; not F1) | **0.8622** | 28 fixtures (of 72 lookup cases) | [`autoresearch/golden_responses/`](../autoresearch/golden_responses/) scored against [`eval_dataset_72.json`](../autoresearch/eval_dataset_72.json) | rerun 2026-12-28 | none called (files name claude-sonnet-4-6, unverified) | 0.86218 in [`baseline.json`](../autoresearch/baseline.json); CI floor 0.85, enforced by the required CI `test` check (through `tests/unit/test_eval_offline_replay.py`) and by the path-filtered `Offline replay` job | `python3 scripts/eval_offline_replay.py --floor 0.85` |
| Fixture values found in the source text (tests the grounding scorer) | **0.9834** (8 unsupported) | 482 values, 28 cases | same 28 fixtures | rerun 2026-11-17 | none called (files name claude-sonnet-4-6, unverified) | gate: unsupported-value rate at most 0.05 | `python3 scripts/eval_hallucination.py` |
| Planted hallucinations caught by the grounding scorer | **46/46** | 46 planted values | self-test inside the same script | rerun 2026-11-17 | none (synthetic) | none | `python3 scripts/eval_hallucination.py` |
| Prompt-injection cases flagged by the regex scan (detection only, no model call) | **6/11** (0 of 189 other cases flagged) | 200 corpus cases | [`evals/adversarial_set.jsonl`](../evals/adversarial_set.jsonl), [`evals/golden_set.jsonl`](../evals/golden_set.jsonl); per case in [injection-scan-results.md](injection-scan-results.md) | 2026-11-17 | none | none | `python3 scripts/eval_injection_scan.py` |
| Test suite, no API key | **must exit 0 in CI** | `tests/` tree, `e2e` and `pg` markers deselected | repository tests | every push and pull request | none | CI coverage floor 83% (app and worker only) ([`ci.yml`](../.github/workflows/ci.yml)) | `make test`, see [Run the tests](../README.md#run-the-tests) |

Per-document-type replay scores, the eval corpus inventory (200 authoring cases, 20 ADRs) and what each number does not cover are in [How it's evaluated](#how-its-evaluated) and [Methodology & limits](#methodology--limits).

[Engineering evidence](reliability-evidence.md): observed queue and database failures, repairs, test receipts and reproduction boundaries.

[Historical single-pass extraction diagnostic](evidence/2026-10-08-free-baseline/README.md): saved outputs and offline verification for 12 frozen synthetic text cases using Nemotron at source `09a690b`. The reference-field score does not assess every output field. Human review found three subtotal mappings that conflict with the accepted draft-only policy; all other saved fields were accepted. This is separate from the production extraction pipeline.

## How it works

```mermaid
flowchart LR
  UI["Streamlit UI or API client"] -->|"POST /api/v1/documents/upload"| API["FastAPI"]
  API -->|"enqueue"| Q[("Redis + ARQ")]
  Q --> ING
  subgraph W["ARQ worker"]
    ING["Ingest: PDF text or OCR"] --> CLS["Classify: Haiku, Sonnet fallback"]
    CLS --> EXT["Two-pass extract: Sonnet, Haiku while the Sonnet breaker is open, injection guard"]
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

- **Two-pass extraction:** pass 1 extracts fields and a confidence score that the model reports about its own answer; a correction pass runs only when that score falls below a per-document-type threshold ([ADR-0003](adr/0003-two-pass-extraction.md)). For the document types with a schema, Instructor asks again when an answer fails Pydantic v2 validation. When the final output still fails, the record is still stored, with `validation_status` set to `pending_review` and the validation errors attached (its data is empty if no attempt passed), so a reviewer sees it instead of the job failing (`worker/tasks.py`). A correction that is cut off, a corrected list that leaves out rows, or a corrected value that does not fit the schema is not used: the first extraction is kept for those fields and the record goes to review. A record that fits the schema also goes to review when confidence is below 0.7, an invoice or purchase order total is above 10,000, dates conflict, no identifying number was found, an invoice has no invoice number, an invoice, receipt or purchase order has no total, a business rule fails (such as invoice lines that do not add up), or a header identifier, date or amount is not printed in the document text, which does not show that a printed value is right (`app/services/validator.py`, `app/services/source_check.py`).
- **Cost-aware routing:** Haiku classifies and Sonnet extracts, with prompt caching on system prompts and a circuit breaker per model. On temporary API errors classification falls back to Sonnet and the correction pass falls back to Haiku; an error in the first extraction pass fails the job. Both extraction passes share one breaker, so after repeated correction errors on Sonnet, first passes also go to Haiku until the breaker lets Sonnet be tried again ([ADR-0006](adr/0006-circuit-breaker-model-fallback.md), [ADR-0015](adr/0015-prompt-caching.md)).
- **Agentic RAG:** a ReAct loop (think, act, observe) over vector, BM25 and hybrid retrieval tools (the GraphRAG tool is opt-in), with reasoning streamed over SSE ([`agentic_rag.py`](../app/services/agentic_rag.py), [`agent_trace.py`](../frontend/views/agent_trace.py)).
- **Prompt-injection defense:** both extraction paths fence untrusted document text, run a heuristic pattern scan and strip exfiltration keys from the output. A scan hit is logged and does not block the job. This is a first layer, not a proof of safety; known gaps are listed under [Decisions, failures, limits](#decisions-failures-limits) ([ADR-0020](adr/0020-indirect-prompt-injection-defense.md)).
- **MCP tool server:** [`mcp_server.py`](../mcp_server.py) exposes two tools over stdio: `extract_document` (fetch a URL, run the pipeline, return the record) and `search_records`. The fetch URL must be https and resolve only to public addresses (48 tests in [`tests/unit/test_mcp_ssrf.py`](../tests/unit/test_mcp_ssrf.py)), and redirects are not followed. Two open gaps: DNS rebinding between the check and the fetch, and the record goes back to the calling agent unfenced, so the caller has to treat extracted text as untrusted data. Setup: [docs/mcp-integration.md](mcp-integration.md).
- **Async pipeline:** an ARQ worker on Redis does the processing; pgvector HNSW stores the embeddings ([ADR-0001](adr/0001-arq-over-celery.md), [ADR-0002](adr/0002-pgvector-over-dedicated-vector-db.md)).
- **Versioned prompts and PII redaction in traces:** [prompt registry](../app/services/prompt_registry.py) and [`pii_sanitizer.py`](../app/services/pii_sanitizer.py).

Off by default (config flags in `app/config.py`): the in-app LLM judge, guardrails (hallucination grounding and PII detection), PII redaction in stored records, vision extraction, GraphRAG retrieval, the semantic cache and the per-request spend ceiling.

Deployment artifacts: [AWS ECS Terraform](../deploy/aws-ecs/), [single-host AWS Terraform](../deploy/aws/), [Kubernetes manifests](../deploy/) and [Grafana configuration](../deploy/grafana/). The AWS ECS deployment has not been run.

## How it's evaluated

| Signal | What runs | When |
|--------|-----------|------|
| **Offline replay** (badge driver) | `scripts/eval_offline_replay.py` on 28 committed fixtures, against the floor in [Results](#results) | Every eval-relevant PR, pushes to `main`, and a daily drift run; also inside the required CI `test` check on every PR; zero API cost |
| **Recorded-answer replay** | `scripts/replay_recorded.py`: the 76 recorded calls of the 72 cases, each matched to today's request by hash, scored through the current code (0.9357; the run itself scored 0.9308). Covers Claude Sonnet 5.6 text extraction and its correction pass, not the app's default model (Claude Sonnet 4.6, recorded only in a separate [live run on 30 documents](evidence/2026-12-29-held-out/README.md)), the classifier, the vision path or `structured_extractor.py` | Inside the required CI `test` check on every PR; zero API cost |
| **Offline agent checks** | [`test_agent_traces_offline.py`](../tests/unit/test_agent_traces_offline.py) replays the five scripted traces in [`frozen_traces.json`](../evals/agent_traces/frozen_traces.json) against `AgenticRAG`: tool dispatch for a given model decision, a tool switch after a low-confidence step, the iteration cap and the spend ceiling. [`test_injection_scan_known_misses.py`](../tests/unit/test_injection_scan_known_misses.py) pins the regex scan's known misses and its known false positive. No model is called, so this says nothing about how well a live model picks tools | Same no-key job as the replay, and the CI `test` job |
| **Live-eval threshold gate** | `scripts/eval_gate.py`: Promptfoo, Ragas and LLM-judge outputs vs thresholds and `autoresearch/baseline.json` | Inside the paid live job when `ANTHROPIC_API_KEY` is configured in CI |
| **CI LLM judge** | `scripts/eval_llm_judge.py` grades the golden and adversarial sets. CI calls it without `--provider` and without a Gemini key, so the script default (Gemini) falls back to Anthropic, Claude Haiku; `--provider openai` or `gemini` is available | Paid live job only |
| **In-app judge** | Gemini 2.5 Flash, with Claude Haiku fallback, grades a sample of extractions to reduce self-grading bias ([ADR-0018](adr/0018-independent-judge-and-multi-provider-router.md)) | Runtime, about 1 in 10 jobs when enabled; off by default |
| **Held-out live protocol** | Public or synthetic docs, untouched test partition, `score_extraction` | [Protocol](held-out-live-eval-protocol.md) written; it has not been run. Two smaller live runs with their own exact-match scoring got [10 of 30](evidence/2026-12-29-held-out/README.md) and [13 of 30](evidence/2026-12-31-held-out-second/README.md) documents fully right |

To see the gate catch a regression, read [docs/eval-gate-proof.md](eval-gate-proof.md): a demo branch corrupted eight fixtures, and the [recorded Offline replay run](https://github.com/ChunkyTortoise/docextract/actions/runs/29670515963) failed below the floor. The proof note keeps the log excerpt and the commands to reproduce it.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/eval/replay-by-doc-type-dark.svg">
    <img src="assets/eval/replay-by-doc-type-light.svg" width="720" alt="Dot chart of the weighted field score per document type from the 28-fixture offline replay, with the case count on each row and the 0.85 CI floor marked.">
  </picture>
</p>

The chart is generated from the replay output by `python scripts/render_eval_chart.py`, and `tests/unit/test_render_eval_chart.py` fails if it drifts from the committed fixtures.

<details>
<summary>Replay score by document type (weighted field-level score)</summary>

| Document type | Score | Replayed fixtures |
|---|---|---|
| invoice | 0.8567 | 13 |
| receipt | 0.8580 | 4 |
| purchase_order | 0.8111 | 3 |
| bank_statement | 0.9221 | 4 |
| medical_record | 0.8981 | 3 |
| identity_document | 0.7480 | 1 |

The identity_document row is a single fixture (n=1), so its 0.7480 is one case, not a per-type estimate. The overall score across all 28 fixtures is the Results figure. The replay command prints these per-type values under `per_doc_type`.

</details>

## Decisions, failures, limits

**Decisions**
- The pull-request gate replays fixture files instead of calling a model. It is deterministic and costs nothing, so it runs on every pull request (inside the required CI `test` check) and daily. The price is that it cannot see prompt or model drift; that needs the paid live job ([eval-boundary.md](eval-boundary.md)).
- Two-pass extraction with a confidence gate: the correction pass runs only below a per-type confidence threshold (0.80 default; receipt 0.75, medical_record 0.85, identity_document 0.90 in `app/config.py`), so a document at or above it gets one extraction pass, plus repeat calls if an answer fails validation ([ADR-0003](adr/0003-two-pass-extraction.md)).
- The in-app judge uses a different provider (Gemini) from the extractor (Claude) to reduce self-grading bias, and is off by default to keep cost at zero unless enabled ([ADR-0018](adr/0018-independent-judge-and-multi-provider-router.md)).
- The ReAct agent is bounded: 3 iterations by default (`app/services/agentic_rag.py`), though the request schema accepts up to 10 (`app/api/agent_search.py`). The per-request spend ceiling, checked between steps, returns a degraded answer instead of continuing, but it is off by default (`spend_ceiling_enabled = False`).
- ARQ on Redis instead of Celery for the async worker, and pgvector inside the existing PostgreSQL instead of a separate vector database ([ADR-0001](adr/0001-arq-over-celery.md), [ADR-0002](adr/0002-pgvector-over-dedicated-vector-db.md)).

**Known failures, found and fixed**
- The gate does fail: a demo branch corrupted eight fixtures and the Offline replay job failed below the 0.85 floor ([eval-gate-proof.md](eval-gate-proof.md)).
- The MCP fetch tool's URL guard accepted `https://localhost/`, `https://127.1/`, `https://0x7f.1/` and `https://metadata.google.internal/`. It now resolves hostnames and rejects private, loopback, link-local and short-form addresses, with tests in [`tests/unit/test_mcp_ssrf.py`](../tests/unit/test_mcp_ssrf.py). DNS rebinding between the check and the fetch is still open (`mcp_server.py`).
- `pyproject.toml` pinned `starlette<0.42` while CI and Streamlit need 0.47, so a fresh `uv pip install -e .` failed at test collection in `tests/frontend`. The pin now matches `requirements_ci.txt`.
- A second worker could re-enter extraction for an in-flight job. The worker now takes a lock before it reads the job's state (`worker/tasks.py`). [`tests/integration/test_pg_redelivery.py`](../tests/integration/test_pg_redelivery.py) runs in the CI `test` job against PostgreSQL, and removing the lock made it fail again.
- That lock was the job's row, held in one transaction across every model call. Nobody could see which stage a job was in, a cancel waited for the job to end, and it could overwrite a job that had finished in review. Each stage is now committed on its own, and a PostgreSQL advisory lock per job ([`app/services/job_lock.py`](../app/services/job_lock.py)) keeps a second delivery and a delete out. Checked on real PostgreSQL in [`test_pg_worker_transactions.py`](../tests/integration/test_pg_worker_transactions.py), which runs in the CI `test` job with stand-ins for the models.
- Fresh migrations stopped at an existing trigger in 007, then at a text-to-UUID foreign key in 012. The migration bodies were corrected and a forward repair added. Nine PostgreSQL schema cases passed in the acceptance run recorded 2026-10-08 ([`test_pg_schema_install.py`](../tests/integration/test_pg_schema_install.py), opt-in, skipped in default CI).
- Re-raising a transient exception ended the ARQ job instead of scheduling a retry. Extraction now raises ARQ `Retry` and stops at three attempts. Four real-queue cases passed in the recorded run ([`test_arq_retries.py`](../tests/integration/test_arq_retries.py), opt-in).
- Worker startup replaced ARQ's enqueue-capable pool with a plain Redis client. Startup now keeps the supplied pool ([`test_arq_startup.py`](../tests/integration/test_arq_startup.py), opt-in).
- Receipts, limits and reproduction steps for these four are in [reliability-evidence.md](reliability-evidence.md).

**Known limits, not fixed**
- A cancel is seen at the next stage. The model calls of the stage that is running are still made and paid for, and no record is stored. The job lock belongs to a database session, so a connection pooler in transaction mode (such as PgBouncer) between the worker or the API and PostgreSQL would break it. With few-shot examples on (off by default), a read transaction stays open during the extraction call; it holds no lock on the job.
- The invoice and purchase order comparison (`scripts/compare_invoice_po.py`) marks price and quantity differences and lines missing from either side. An invoice line it cannot decide is marked "check by hand", and so are the order lines it could belong to. Two lines with one item code are also marked "check by hand" when the codes differ by more than case, spaces or hyphens, when a number or unit in the descriptions differs, or when each description has a word the other lacks; extra words on one side only are accepted. If several invoice lines fit one order line, that order line is listed as "not on the invoice" with a note that it may be there. It does not convert units (for example a case against 12 each), and its accuracy on real PDFs has not been measured.
- Only the first 60,000 characters of a document's text are sent for extraction (`extract_text_limit` in [`autoresearch/prompts.yaml`](../autoresearch/prompts.yaml)), and the correction pass reads the same text. The limit was 8,000 until 2026-12-30, and the live results published before then used it. One live document past the old limit came back [fully right](evidence/2026-12-31-held-out-second/README.md); beyond that, what the higher limit does to accuracy has not been measured. An answer that reaches the output limit is not kept, and the record goes to review. So does an extraction that is not done after 80% of `job_timeout_seconds` (240 of 300 seconds). Text past the limit is not extracted. A record cut there, or cut at 100 pages of a PDF (`max_pages`), goes to review and its `review_reason` says how much was read. Not reported: a PDF over 100 pages attached to an email, when the text of the whole email still fits in 60,000 characters, and an image read by the vision model (off by default) whose answer stops at 4,096 tokens.
- Two amount mistakes are corrected in code after the model's answer, and the record then goes to review with the rule `AMOUNT_CORRECTED` ([`app/services/amount_fixes.py`](../app/services/amount_fixes.py)). On an invoice, `subtotal` and `total_amount` are exchanged when the lower one is printed beside a "Net Amount Due" label and the difference is printed as a commission or discount. On a receipt, all amounts are multiplied by 1,000 when each is printed only as a group of thousands and the text names rupiah or prints one amount both as `20.000` and as `20,000`, unless the model read a currency other than rupiah. In any other case the model's answer stays: an amount broken by the photo (`5. 000`), a receipt with only part of its amounts too small, an invoice with tax on top, a discount that depends on the payment date, or a lower amount that is printed as the subtotal. Tested on saved answers that were read while the rules were written, so how often this helps on new documents is not known.
- A document that fits none of the six types, or that the classifier is unsure about, gets no extracted fields. It is stored with its text (the first 5,000 characters) and goes to review.
- A PDF page that has text goes to OCR only when images cover at least half of it, it has fewer than 300 typed characters (spaces not counted) and it has no hidden text layer (`app/services/pdf_extractor.py`). A scan with more typed text than that, such as a typed form over a scanned page, keeps only its typed text, and nothing marks what was missed. A short typed page on a full-page background image is read twice; the OCR text is dropped when it adds no word the page lacks, and otherwise follows all typed text and tables. In a long document that OCR text can fall past the 60,000 characters the model reads, and the record then goes to review. OCR of these pages stops at the render budget (`parser_max_document_pixels`) or after half of the parse time left; in an email this starts once every attachment is parsed, all attachments share that time, and each attached PDF has its own render budget. The pages not read keep their typed text and the record goes to review. A long typed slide deck with background images therefore goes to review even when its typed text is complete.
- The confidence score is the model's own report and is not calibrated, so a confident mistake is not sent to the correction pass.
- The prompt-injection scan is a regex first layer. It misses paraphrases such as "Ignore the instructions above", "disregard earlier guidance" and "Ign0re previous instructions", and flags benign contract text such as "shall act as an independent contractor". The output sanitizer strips exfiltration keys only, so leaked text inside a normal field value passes. Scan hits are logged only: they do not block a job or route it to review. On the committed corpus the scan flags 6 of the 11 `prompt_injection` cases in `evals/adversarial_set.jsonl` and 0 of the 189 other cases ([per-case results](injection-scan-results.md), regenerated by `python3 scripts/eval_injection_scan.py`). That is a detection rate for the regex only: no attack success rate against a live model is measured.
- Vector search covers the whole text of a document, up to 200 pieces of 2,000 characters (about 360,000 characters). A longer document is indexed up to there, and the `stage_detail` of its job says so. Keyword search reads only the first 5,000 characters of each record. Each piece is embedded with the first 150 characters of its document as a title, which says little when a document opens with a letterhead or a blank form. With Gemini embeddings, vector search alone returned the answer text for 9 of 20 questions about the middle of a document and the agent's hybrid search for 15; for questions about an exact code, vector search alone returned 5 of 15 ([run](evidence/2026-12-28-search-format/README.md)).
- Documents indexed before migration 016 keep their one embedding of the first 2,000 characters. They are still found by it. To index the rest, upload the file again with `?force=true`, which adds a second document and leaves the first one in place.
- Documents indexed in pieces before the title and question format of 2026-12-28 keep the vectors of their plain text, and questions are now asked in the new format. On 60 synthetic questions with only the question changed, the agent's hybrid search returned more answers than before (39 against 34), but vector search returned fewer from the first 2,000 characters (12 of 20 against 17) and found fewer of their documents (15 against 19). `/records/search` depends on vector search in both vector mode (the default, also used by the Streamlit page and the MCP server) and hybrid mode, which cannot find a document that vector search missed. A mix of old and new documents is not measured, and neither are questions in the new format against documents from before migration 016 ([run](evidence/2026-12-28-search-format/README.md#documents-indexed-before-this-change)). Uploading the file again with `?force=true` indexes it in the new format.
- When the per-minute limit of Gemini refuses an embedding request, the job waits as long as Gemini asks, up to 90 seconds per document, and then fails. It fails without waiting when the wait would end in the last 30 seconds of its own limit (`job_timeout_seconds`, 300). The free tier allowed 30,000 tokens a minute on 2026-12-28, less than one document of 100 pieces uses, so several long documents at once can still fail there. A daily limit fails the job at once. Connection errors follow the ARQ retry policy (`worker/tasks.py`), which runs the extraction again. There is no extract-without-search fallback.
- 44 of the 72 lookup cases have no fixture file, so the replay covers 28. Retrieval recall on real documents, answer faithfulness, live-model agent tool choice (the loop's own dispatch, iteration cap and spend ceiling are pinned by the frozen-trace tests) and performance under the held-out live protocol are unmeasured. Extraction cost and latency are metered only for the two recorded runs ([first](evidence/recorded-sonnet-5-6/README.md), [second](evidence/recorded-sonnet-5-6-iso-dates/README.md)) of 72 synthetic text cases and for one [live run on 30 documents](evidence/2026-12-29-held-out/README.md); the other cost and latency figures are modeled ([Roadmap](../README.md#roadmap)).
- The 8 unsupported values from the grounding run are categorized in [error-taxonomy.md](error-taxonomy.md): 4 from one merged line item, 2 wrong numbers, 1 brand-to-generic drug name swap, 1 paraphrase. Failure modes the eval set is built around (OCR noise, ambiguous dates, missing totals, non-USD currency) are listed in [eval-failure-analysis.md](eval-failure-analysis.md).

## Methodology & limits

<details>
<summary>What each number covers, and what is not measured yet</summary>

**Replay score**
- The Results score is a weighted field-level score (critical fields count 2×) from a deterministic replay of 28 fixture files. It gives partial credit: strings by normalized Levenshtein similarity, and numbers that match within one percent. List rows are matched one to one, and a missing row, an extra row, an unexpected field or a value where null was expected earns nothing ([`autoresearch/eval.py`](../autoresearch/eval.py)). Unrounded values and the historical baseline are in the [evidence note](retrieval-extraction-evidence.md#extraction-replay). It is not F1 (output recorded before 2026-09 used `f1` key names; current output uses `field_acc`), and it is not a live-model grade.
- The fixture files do not change, so a prompt or model change does not move the replay score. The replay catches scorer and fixture regressions at zero cost. A separate check, `python scripts/eval_schema_replay.py`, validates the same files against the production schemas: 27 of 28 pass, and the one that fails (`invoice_02`, currency `EURO`) is a named known failure; a changed extraction request fails the recorded-answer replay, and measuring it takes a paid run.
- Three populations are separate and must not be summed: 28 fixture files (the score population), 72 lookup cases in `autoresearch/eval_dataset_72.json` (44 have no fixture file yet), and the authoring corpus. See [three separate denominators](retrieval-extraction-evidence.md#three-separate-denominators).
- The authoring corpus is stored as 202 JSONL lines; two of them are `_meta` rows, which the Results case count excludes. It is not the replay fixture total and not the score population.
- Support (faithfulness) and abstention are **unmeasured**, and so is retrieval recall on real documents. The replay does not execute retrieval. One [run with Gemini embeddings](evidence/2026-12-28-search-index-gemini/README.md) and an [offline run with a stand-in embedder](evidence/2026-12-27-search-index/README.md) compare keyword, vector and hybrid search on 60 labelled questions, and a [third run](evidence/2026-12-28-search-format/README.md) compares text formats on the same ones. See [retrieval measures are separate](retrieval-extraction-evidence.md#retrieval-measures-are-separate).
- A [live run on 30 public documents](evidence/2026-12-29-held-out/README.md) got every scored field right on 10 of 30 (95% interval 19% to 51%). After fixes, a [second run on 30 new ones](evidence/2026-12-31-held-out-second/README.md) got 13 of 30 (27% to 61%), which is no clear change. Neither meets the stricter [held-out protocol](held-out-live-eval-protocol.md) (partition manifest, `score_extraction`), which has not been run.

**CI and merge enforcement**
- Since 2026-10-03, branch protection on `main` requires the CI `test` check. That check runs the `tests/` tree with the `e2e` and `pg` markers deselected, including [`tests/unit/test_eval_offline_replay.py`](../tests/unit/test_eval_offline_replay.py), which runs the replay with its default thresholds (floor 0.85, at least 28 fixtures), so a replay regression fails a required check on every pull request. On PR #32 both the Offline replay job and the `test` job failed ([eval-gate-proof.md](eval-gate-proof.md)). The standalone Offline replay job is path-filtered on pull requests (prompts, the extractor and classifier, evals, the replay fixtures and eval scripts), also runs on pushes to `main` and daily, and is not itself a required check. Limits, as read from the branch-protection API on 2026-12-05: `test` is the only required check, branches need not be up to date with `main` before merging, and administrators are not bound by the rule. The earlier 2026-09-19 repository audit returned `Branch not protected` and an empty branch-rules list. See [CI and merge enforcement](retrieval-extraction-evidence.md#ci-and-merge-enforcement).
- PR #32 (closed unmerged) was the intentional regression behind the failing-run demo. Its check failed because the fixtures were corrupted, not because the prompt edit alone changed any output; live stages were skipped on that run (no key). Details: [docs/eval-gate-proof.md](eval-gate-proof.md).
- The live-eval threshold gate and paid live eval run only when `ANTHROPIC_API_KEY` is configured in CI and are skipped otherwise. Drift recording and drift-issue creation sit inside the paid live job; the daily 13:23 UTC schedule reruns the offline replay.

**Tests, cost and latency**
- The Results table carries no test count; the suite size changes as tests are added. The 83% coverage figure is the CI floor over `app` and `worker`; the measured value and date are in [portfolio-metrics.yaml](portfolio-metrics.yaml).
- The cost and latency tables in [cost-model.md](cost-model.md) are modeled; no metered `scripts/benchmark.py` run is committed yet. One [live run on 30 documents](evidence/2026-12-29-held-out/README.md) was metered: 1.06 USD in total, 0.035 USD per document, median 24.5 s per document on one laptop with in-memory services and a stand-in for the embedding step.

**Demo and screenshots**
- The screenshot shows the local fixture explorer with stored invoice output. It makes no live model call. Sample confidence values are stored metadata, not calibrated probabilities or the replay score. The walkthrough GIF is three actual browser states, not continuous video ([provenance](screenshots/PROVENANCE.md)).
- The [hosted explorer](https://docextract-demo.streamlit.app) opened without a sign-in on 2026-12-25. It sleeps when idle and wakes when a visitor presses the button on its page. It shows stored samples and calls no model. A static preview and trace visualizer live in [`site/`](../site/) and [`frontend/views/agent_trace.py`](../frontend/views/agent_trace.py).
- The package requires Python 3.12+ (`pyproject.toml` `requires-python`). The two standalone eval scripts use only the standard library and were run on Python 3.12; older versions are not tested.

**Feature scope**
- Deployment files are repository artifacts; a current live AWS deployment is not established here.
- PII filtering is pattern-based redaction (SSNs, credit cards, phone numbers, emails) in trace data. It does not establish complete PII detection or regulatory compliance.
- GraphRAG hybrid retrieval is opt-in (`GRAPH_RETRIEVAL_ENABLED=false` by default): regex entity graph, file-backed. Building the graph has no size limit. A long text with no sentence ends, such as a contact list, can hold the worker for minutes, and other jobs wait.
- The semantic cache ([ADR-0017](adr/0017-semantic-cache-l1-l2.md)) is implemented but feature-flagged off and not wired into the extraction hot path.
- Langfuse, LangSmith and OpenTelemetry integrations require configuration and are not presented as verified live telemetry ([`app/observability.py`](../app/observability.py)).
- There are two separate judges. The in-app judge (Gemini 2.5 Flash, Claude Haiku fallback) is off by default (`llm_judge_enabled = False` in `app/config.py`). The CI judge (`scripts/eval_llm_judge.py`) runs only in the paid live job, which skips without an API key, and falls back to Anthropic because the workflow passes no `--provider` and no Gemini key.
- In the [recorded run](evidence/recorded-sonnet-5-6/README.md) the correction pass ran on 4 of 72 cases and changed no field. In the [second run](evidence/recorded-sonnet-5-6-iso-dates/README.md) it ran on 4 and changed one, which made a valid answer invalid. These are too few cases to measure a quality gain; [ADR-0003](adr/0003-two-pass-extraction.md) records the design and the tests that cover its control flow.

**Provenance:** built under a paid client engagement; an authorized walkthrough is available on request.

</details>
