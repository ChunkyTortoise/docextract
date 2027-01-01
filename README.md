# DocExtract: document extraction with an eval gate in CI

[![CI](https://github.com/ChunkyTortoise/docextract/actions/workflows/ci.yml/badge.svg)](https://github.com/ChunkyTortoise/docextract/actions/workflows/ci.yml)
[![Eval Gate](https://github.com/ChunkyTortoise/docextract/actions/workflows/eval-gate.yml/badge.svg)](https://github.com/ChunkyTortoise/docextract/actions/workflows/eval-gate.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

DocExtract turns invoices, receipts, statements and other PDFs or scans into structured records you can search. It is a FastAPI service that uses Claude for extraction and Postgres with pgvector for storage.

<p align="center">
  <a href="https://docextract-demo.streamlit.app">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/hero/slot-narrow.webp">
      <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/hero/slot-still.webp">
      <img src="docs/assets/hero/slot-loop.webp" width="880" alt="Invoice in, record out. A sample invoice from Acme Technology Solutions feeds into a scanner. Its confidence, 0.94, is above the 0.80 threshold, so no second pass is needed, and a saved record comes out with the invoice number, the date and the $5,286.50 total.">
    </picture>
  </a>
</p>
<p align="center"><sub>An illustration, drawn from <a href="frontend/demo_data/invoice_sample.json">a stored, made-up sample</a>. It is not a live run.</sub></p>

**[Open the demo](https://docextract-demo.streamlit.app)**: point at a saved value and see where it sits on the page. No sign-in. It shows stored samples and calls no model. If it is asleep, press "Yes, get this app back up!" and give it a minute or so.

## What it does

1. **Reads the document.** A worker takes the text from the PDF, or runs OCR on a scan, and Claude Haiku works out the document type.
2. **Extracts the fields.** Claude Sonnet fills a schema for that type and rates its own confidence from 0 to 1. A low score triggers a second, correcting pass ([ADR-0003](docs/adr/0003-two-pass-extraction.md)).
3. **Checks the result.** Output that breaks the schema, scores under 0.7 or trips a business rule is stored for a person to review instead of failing the job.
4. **Saves and indexes it.** Records and embeddings go into Postgres. An agent can then answer questions over them with vector, keyword and hybrid search.

The confidence score is the model's own opinion and is not calibrated, so a confident mistake skips the second pass. That and the other [known limits](docs/evidence-and-limits.md#decisions-failures-limits) are written down.

## Check the numbers yourself

After cloning, two commands reproduce the first three rows below. They need Python 3.12 and no API key:

```bash
git clone https://github.com/ChunkyTortoise/docextract.git && cd docextract
python3 scripts/eval_offline_replay.py --floor 0.85
python3 scripts/eval_hallucination.py
```

| What is tested | Result | What it covers |
|---|---|---|
| Scorer regression test | **0.8622** | 28 stored fixture files, scored field by field |
| Fixture values found in the source text | **474 of 482** | the same 28 files |
| Planted false values caught | **46 of 46** | a self-test in the same script |
| Prompt-injection cases flagged | **6 of 11** | a regex first layer; it misses paraphrases |

**These test the scoring code, not the model.** The origin of the fixture files is [unconfirmed](docs/eval-boundary.md#fixture-provenance). The score was 0.8652 until 2026-12-28, when a wrong number stopped earning credit, and 0.9551 until 2026-12-24, when the [answer key was corrected](docs/evidence/2026-12-24-answer-key/README.md); the files did not change. A pull request cannot pass the required CI check if the replay score falls below 0.85. A demo branch with eight corrupted fixtures [failed that check as intended](docs/eval-gate-proof.md).

**On a live model:** Claude Sonnet 5.6 scored **0.9308** on 72 synthetic text cases on 2026-12-26 (145 of 155 critical fields exactly right), for about 0.008 USD and 3.8 seconds (median) per document. 20 cases were perfect and one failed, because the correcting pass wrote a currency the schema rejects. The [first run](docs/evidence/recorded-sonnet-5-6/README.md) scored 0.9112; the prompt was then changed to ask for ISO dates, so this is not a held-out result. Scans and PDFs are not covered ([results, misses and raw responses](docs/evidence/recorded-sonnet-5-6-iso-dates/README.md)). The required CI check replays those 72 cases through the current code and fails when the extraction prompt, schema or evaluated model changes without a new recording. That recording does not cover the app's default model, Claude Sonnet 4.6. The run below used it.

**On 30 real invoices and receipts this project had not used before**, the shipped path got every scored field right on **13** (43%, 95% interval 27% to 61%): 66 of 75 invoice fields and 36 of 60 on phone photos of receipts. One of the 17 wrong documents was not sent to review. An [earlier run on 30 others](docs/evidence/2026-12-29-held-out/README.md) got 10, so there is no clear change after the fixes made in between. An AI agent made the answer keys, and no person has checked them. [Results and limits](docs/evidence/2026-12-31-held-out-second/README.md).

Datasets, dates and methods for each row: [Evidence and limits](docs/evidence-and-limits.md).

## Where to look in the code

- [`app/services/claude_extractor.py`](app/services/claude_extractor.py): extraction, the confidence gate and the correcting pass.
- [`scripts/eval_offline_replay.py`](scripts/eval_offline_replay.py): the no-key replay that CI runs.
- [`scripts/replay_recorded.py`](scripts/replay_recorded.py): the recorded model answers, replayed through the current code.
- [`app/services/agentic_rag.py`](app/services/agentic_rag.py): the search agent, with its step limit and optional spend ceiling.
- [`worker/tasks.py`](worker/tasks.py): the job pipeline, with retries and one lock per job.
- [`mcp_server.py`](mcp_server.py): two tools for MCP clients, with a guard on which URLs can be fetched.

## Architecture

```mermaid
flowchart LR
  UI["Streamlit UI or API client"] -->|"upload"| API["FastAPI"]
  API -->|"enqueue"| Q[("Redis + ARQ")]
  Q --> W["Worker: read, classify, extract, validate, embed"]
  W --> DB[("Postgres + pgvector")]
  W -.->|"progress events"| API
  UI -->|"ask a question"| RAG["Search agent"]
  RAG --> DB
```

Choices that shaped it, each with a short record of the reasons:

- [ARQ on Redis](docs/adr/0001-arq-over-celery.md) for the queue, and [pgvector](docs/adr/0002-pgvector-over-dedicated-vector-db.md) instead of a second database.
- A [circuit breaker per model](docs/adr/0006-circuit-breaker-model-fallback.md), so repeated API errors move work to a fallback.
- An [independent judge](docs/adr/0018-independent-judge-and-multi-provider-router.md) from a different provider, off by default.
- A [prompt-injection defense](docs/adr/0020-indirect-prompt-injection-defense.md) that fences document text. It is a first layer, not a proof of safety.

All of them are in [docs/adr](docs/adr/). The [reliability notes](docs/reliability-evidence.md) cover queue and database failures that were found and repaired.

## Run it locally

The demo, with no keys:

```bash
python3 -m venv .venv-demo
.venv-demo/bin/python -m pip install -r requirements_demo.txt
.venv-demo/bin/python -m streamlit run streamlit_demo.py
```

On Windows, use `.venv-demo\Scripts\python`. [DEMO.md](DEMO.md) walks through each tab.

`scripts/compare_invoice_po.py` compares a supplier invoice with its purchase order and lists the differences for a person to check. With the test dependencies installed (see [Run the tests](#run-the-tests)), this runs it on the made-up documents in [`examples/invoice_po/`](examples/invoice_po/) with no API key:

```bash
python scripts/compare_invoice_po.py examples/invoice_po/invoice.json examples/invoice_po/purchase_order.json --out result.csv
```

Its accuracy on real PDFs has not been measured. To see the result as one page, open [`examples/invoice_po/demo.html`](examples/invoice_po/demo.html) in a browser.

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

The API is on port 8000 (`/docs` for Swagger) and the UI on 8501, both on 127.0.0.1 only. The full path from upload to stored record runs in CI with model answers faked. It has not been run end to end from a fresh clone with live keys.

## Run the tests

Zero API cost. A pass is exit status 0 with the coverage floor met. Tests marked `pg` and `e2e` are deselected; CI runs the `pg` set separately against a pgvector service:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements_ci.txt aiosqlite pytest-cov
make test                                # same pytest command as the CI test job
make eval                                # optional paid live eval; needs credentials
```

## Roadmap

- Replace the fixture files in the replay with the responses from the [recorded run](docs/evidence/recorded-sonnet-5-6/README.md) over all 72 lookup cases.
- Run the [held-out live eval protocol](docs/held-out-live-eval-protocol.md) and publish the live-model result next to the replay score.
- Measure retrieval recall on real documents ([60 synthetic questions](docs/evidence/2026-12-28-search-format/README.md) are done), and support and abstention, on a labeled query set ([what is needed](docs/retrieval-extraction-evidence.md#retrieval-measures-are-separate)).
- Replace modeled cost and latency with the metered figures from the [recorded run](docs/evidence/recorded-sonnet-5-6/README.md) ([cost model](docs/cost-model.md)).

## License

MIT
