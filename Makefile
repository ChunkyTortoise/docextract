.PHONY: help test lint format-check typecheck quickstart-client aws-build aws-push aws-deploy k8s-apply k8s-delete k8s-logs eval eval-fast eval-judge eval-baseline eval-clean eval-offline eval-braintrust eval-braintrust-dry

# Bare `make` prints the target list. It never runs an eval or deletes a file.
.DEFAULT_GOAL := help

# The list is read from the `## ` note on each target line below, so it cannot drift.
help: ## List targets with a one-line description
	@echo "Usage: make <target>"
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  %-20s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ── Eval targets ──────────────────────────────────────────────────────────────
EVAL_OUT ?= eval_artifacts

# Full suite: Promptfoo, Ragas, LLM judge, offline replay, then the gate.
# Paid: calls model provider APIs and needs ANTHROPIC_API_KEY. Cost and duration are not measured here.
eval: eval-clean ## [paid, needs API keys] Full eval suite, then the gate
	@mkdir -p $(EVAL_OUT)
	npx promptfoo eval -c promptfooconfig.yaml -o $(EVAL_OUT)/promptfoo.json
	python scripts/eval_predictions.py generate --golden evals/golden_set.jsonl --adv --out $(EVAL_OUT)/predictions.json
	python scripts/eval_ragas.py --golden evals/golden_set.jsonl --predictions $(EVAL_OUT)/predictions.json --out $(EVAL_OUT)/ragas.json
	python scripts/eval_llm_judge.py --golden evals/golden_set.jsonl --adv --predictions $(EVAL_OUT)/predictions.json --out $(EVAL_OUT)/llm_judge.json
	python scripts/eval_offline_replay.py --out $(EVAL_OUT)/offline_replay.json
	python scripts/eval_gate.py \
	  --promptfoo $(EVAL_OUT)/promptfoo.json \
	  --ragas     $(EVAL_OUT)/ragas.json \
	  --judge     $(EVAL_OUT)/llm_judge.json \
	  --replay    $(EVAL_OUT)/offline_replay.json \
	  --baseline  autoresearch/baseline.json \
	  --out       $(EVAL_OUT)/scores.json \
	  --report    $(EVAL_OUT)/eval_report.html \
	  --mode      local

# Promptfoo only, against the Anthropic provider. Paid. Use during prompt iteration.
eval-fast: ## [paid, needs API keys] Prompt assertions only, Anthropic provider
	npx promptfoo eval -c promptfooconfig.yaml --filter-providers anthropic --max-concurrency 4

# Re-run the LLM judge against the last run's predictions. Paid: the judge is a model call.
eval-judge: ## [paid, needs API keys] Re-run the LLM judge on the last predictions
	python scripts/eval_llm_judge.py --golden evals/golden_set.jsonl --adv --predictions $(EVAL_OUT)/predictions.json --out $(EVAL_OUT)/llm_judge.json

# Accept current scores as new baseline (requires a green eval run first).
eval-baseline: ## Accept the current scores as the new baseline (after a green eval run)
	python scripts/eval_gate.py --accept-baseline \
	  --out $(EVAL_OUT)/scores.json --baseline autoresearch/baseline.json

# Clear generated top-level files in $(EVAL_OUT). Keeps variance_baseline.json and never
# touches a directory, so the tracked variance_runs/ files survive. An empty EVAL_OUT
# fails at mkdir instead of matching the current directory.
eval-clean: ## Delete generated top-level files in EVAL_OUT (tracked files are kept)
	@mkdir -p $(EVAL_OUT)
	@find "$(EVAL_OUT)" -maxdepth 1 -type f ! -name variance_baseline.json -delete

# Offline checks on committed fixtures: replay score floor, then hallucination rate.
# No API key.
eval-offline: ## Offline replay (floor 0.85) and hallucination check, no API key
	python3 scripts/eval_offline_replay.py --floor 0.85
	python3 scripts/eval_hallucination.py

# Log the offline golden corpus to Braintrust (needs BRAINTRUST_API_KEY).
# Add --judge to also run the LLMJudge scorer (API calls).
eval-braintrust: ## Log the offline golden corpus to Braintrust (needs BRAINTRUST_API_KEY)
	python scripts/eval_braintrust.py

# Score the corpus locally with the same weighted field-accuracy scorer, no upload / no API key.
eval-braintrust-dry: ## Score the corpus locally with the Braintrust scorer, no upload, no key
	python scripts/eval_braintrust.py --dry-run

# ── AWS deployment helpers ───────────────────────────────────────────────────
# Prerequisites: AWS CLI configured, Terraform installed, ECR repos created
# Usage:
#   make aws-build                    # build images locally
#   AWS_REGION=us-east-1 make aws-push ECR_API=<uri> ECR_WORKER=<uri>
#   cd deploy/aws && terraform apply  # provision EC2 + S3 + ECR (single-host stack; ECS variant is in deploy/aws-ecs)

AWS_REGION   ?= us-east-1
ECR_API      ?= $(shell cd deploy/aws && terraform output -raw ecr_api_uri 2>/dev/null)
ECR_WORKER   ?= $(shell cd deploy/aws && terraform output -raw ecr_worker_uri 2>/dev/null)

aws-build: ## Build the API and worker images locally
	docker build -t docextract-api:latest -f Dockerfile .
	docker build -t docextract-worker:latest -f Dockerfile.worker .

aws-push: aws-build ## Tag and push both images to ECR
	aws ecr get-login-password --region $(AWS_REGION) \
	  | docker login --username AWS --password-stdin $(shell echo $(ECR_API) | cut -d/ -f1)
	docker tag docextract-api:latest $(ECR_API):latest
	docker tag docextract-worker:latest $(ECR_WORKER):latest
	docker push $(ECR_API):latest
	docker push $(ECR_WORKER):latest

aws-deploy: ## Provision the single-host AWS stack in deploy/aws (auto-approve)
	cd deploy/aws && terraform init && terraform apply -auto-approve

test: ## Unit and integration tests with the 83 coverage floor (the CI test command)
	pytest tests/ -m "not e2e and not pg" --cov=app --cov=worker --cov-report=xml --cov-fail-under=83 -v --tb=short

lint: ## ruff check over app, worker, tests, scripts, frontend
	ruff check app/ worker/ tests/ scripts/ frontend/

format-check: ## ruff format --check over app, worker, scripts, frontend
	ruff format --check app/ worker/ scripts/ frontend/

typecheck: ## mypy over app and worker
	mypy app/ worker/ --ignore-missing-imports

# ── Kubernetes helpers ───────────────────────────────────────────────────────
# Prerequisites: kubectl + kustomize installed, kubeconfig pointing at target cluster
# Usage:
#   make k8s-apply                    # deploy base manifests
#   K8S_ENV=production make k8s-apply # deploy production overlay

K8S_ENV ?= base

k8s-apply: ## Apply the Kubernetes manifests (K8S_ENV=production for the overlay)
ifeq ($(K8S_ENV),production)
	kubectl apply -k deploy/k8s/overlays/production/
else
	kubectl apply -k deploy/k8s/
endif

k8s-delete: ## Delete the Kubernetes base manifests
	kubectl delete -k deploy/k8s/ --ignore-not-found=true

k8s-logs: ## Follow logs for the docextract pods
	kubectl logs -n docextract -l app.kubernetes.io/name=docextract --all-containers=true --prefix=true -f

quickstart-client: ## Print the setup checklist for a new client install
	@echo "Quickstart checklist for new DocExtract client"
	@echo "1) cp .env.example .env"
	@echo "2) Set database_url, redis_url, anthropic_api_key"
	@echo "3) docker compose up -d postgres redis"
	@echo "4) uvicorn app.main:app --reload"
	@echo "5) POST /api/v1/reports/generate after first run"
