# Contributing to DocExtract AI

## Setup

```bash
git clone https://github.com/ChunkyTortoise/docextract
cd docextract
python3 -m venv .venv && source .venv/bin/activate   # Python 3.12, see requires-python in pyproject.toml
pip install -r requirements_ci.txt
make test
```

`make test` needs no API key, no `.env` and no running Redis or Postgres. Start services with `docker compose up -d postgres redis` only for the `pg`-marked tests (`pytest tests/ -m pg`, which need a pgvector `DATABASE_URL`) or for the full stack described in the README. Bare `make` prints the target list (same as `make help`) and runs nothing else.

| Requirements file | Installs | Used by |
|---|---|---|
| `requirements_ci.txt` | API, worker, test and lint dependencies (pytest, ruff, mypy) | contributors, CI, `Dockerfile`, `Dockerfile.worker` |
| `requirements_demo.txt` | Streamlit fixture explorer only | `streamlit_demo.py` (see `DEMO.md`) |
| `requirements_full.txt` | everything in `requirements_ci.txt` plus eval extras (deepeval, ragas, langchain-anthropic, datasets, wandb) | `render.yaml`, `make eval` |
| `requirements.txt` | streamlit and plotly only | Streamlit Cloud entry point |

## Tests and checks

No API key needed:

```bash
make test           # pytest, e2e and pg markers deselected, 83 coverage floor over app and worker
make lint           # ruff check
make format-check   # ruff format --check
make typecheck      # mypy over app and worker
make eval-offline   # replay of committed fixtures (floor 0.85), then hallucination rate (at most 0.05)
```

Paid, these call the Anthropic API and need `ANTHROPIC_API_KEY` plus Node.js for `npx promptfoo`:

```bash
make eval-fast      # Promptfoo assertions against the Anthropic provider
make eval           # full suite: Promptfoo, Ragas, LLM judge, offline replay, then the gate
```

`make eval` also needs the eval extras from `requirements_full.txt`. It starts with `make eval-clean`, which deletes generated top-level files in `eval_artifacts/` and keeps the tracked variance files.

## Adding a document type

1. `app/schemas/document_types.py`: add the schema class, a `DocumentType` member and a `DOCUMENT_TYPE_MAP` entry.
2. `app/services/classifier.py`: add the type string to `DOCUMENT_TYPES`, the enum the classify tool accepts.
3. `autoresearch/prompts.yaml`: add a one-line description to the type list in `classify_prompt`. The app loads this file, so this is the prompt the classifier sends. Make the same change to `_DEFAULT_CLASSIFY_PROMPT` in `app/services/prompt_config.py`, the fallback used when the file is missing or unreadable.
4. `app/config.py`: add a `confidence_thresholds` entry for the type.
5. `app/services/validator.py`: write `_validate_<type>` and register it in the `validators` dict inside `validate()`. A type with no entry gets no business-rule checks.
6. `evals/golden_set.jsonl`: add cases as described under "Adding New Cases" in `evals/README.md`.

Add tests next to the existing ones (`tests/unit/test_document_types.py`, `tests/unit/test_classifier.py`, `tests/unit/test_confidence_thresholds.py`) and run `make test`. Replay fixtures in `autoresearch/golden_responses/` are written by `scripts/benchmark.py` from a paid live call, so a new type has no offline replay coverage until those are recorded.

## Updating Prompts

Prompts live in `prompts/<family>/vX.Y.Z.txt` (families: classification, extraction, search) and follow semver. Never edit an existing version file in place, always create a new version. Design rationale and runbooks are in `docs/eval-methodology.md`.

- **Patch** (v1.0.1): wording tweaks, typo fixes, no behavior change
- **Minor** (v1.1.0): new field handling, structural changes, model instructions
- **Major** (v2.0.0): breaking schema changes (new required fields, removed fields)

1. Create the new version file:
   ```bash
   cp prompts/extraction/v1.1.0.txt prompts/extraction/v1.2.0.txt
   # edit v1.2.0.txt
   ```
2. Update `prompts/CHANGELOG.md` with the version, date, rationale and eval delta table. The `prompt-lint` pre-commit hook (`scripts/prompt_lint.py`) rejects a staged prompt file when the changelog is not staged with it.
3. Iterate with the eval loop:
   ```bash
   make eval-fast   # Promptfoo only, paid: calls the Anthropic API
   make eval        # full suite, paid: calls the Anthropic API
   ```
4. Push and open a PR. When an Anthropic API key is configured in CI, the paid live job in `.github/workflows/eval-gate.yml` posts a before/after metric table as a sticky PR comment. Without a key that job is skipped.
5. On merge, sync the new prompt to Langfuse (needs `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`):
   ```bash
   python scripts/sync_langfuse.py --family extraction --version 1.2.0 --label production
   ```
6. Create the git tag:
   ```bash
   git tag prompt/extraction-v1.2.0 -m "extraction v1.2.0: brief description"
   git push origin prompt/extraction-v1.2.0
   ```

## CI requirements

Branch protection on `main` requires one check, the `test` job in `.github/workflows/ci.yml`: pytest with the 83 coverage floor over `app/` and `worker/` (the `make test` command), then the `pg`-marked tests against a pgvector service. That suite includes `tests/unit/test_eval_offline_replay.py`, so the offline replay (floor 0.85) runs inside the required check. It also includes `tests/unit/test_replay_recorded.py`: a change to the extraction prompt, a document schema or the evaluated model fails until there is a new [recorded run](docs/runbooks/recorded-run.md), which is paid and needs the owner's approval.

These jobs in the same workflow also run on every PR: `ruff check`, `ruff format --check` and mypy (lint), bandit (security), gitleaks (secrets), the golden eval with no API calls (eval-golden), Terraform and kustomize manifest validation (deploy-validate) and three Docker image builds (docker-build).

On PRs, the Offline replay job in `.github/workflows/eval-gate.yml` runs only when the PR touches the paths listed in that workflow. It enforces the replay floor of 0.85 and a hallucination rate of at most 0.05.

## PR Guidelines

- One logical change per PR
- Add tests for new behavior
- Update relevant docs in `docs/`
- Follow existing patterns (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md))
