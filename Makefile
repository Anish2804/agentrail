# AgentRail developer entrypoints. `make help` lists targets.
# Targets for phases not built yet exit non-zero with a clear message: never fake success.
SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

export PATH := $(HOME)/.foundry/bin:$(HOME)/.local/bin:$(PATH)
COMPOSE := docker compose --env-file $(if $(wildcard .env),.env,.env.example)
CONTRACTS := packages/contracts
UV := uv run

.PHONY: help bootstrap up up-full down ps logs nuke test test-contracts test-contracts-ci test-ts test-py \
        lint fmt smoke tokens secrets coverage gas slither scorecard bench chaos e2e deploy check-mem

help: ## Show targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-18s\033[0m %s\n",$$1,$$2}'

check-mem:
	@scripts/check-mem.sh

bootstrap: ## Install pinned deps (submodules, pnpm, uv)
	git submodule update --init --recursive
	pnpm install --frozen-lockfile
	uv sync --frozen

# ---------- stack ----------
up: check-mem ## Start the LITE stack (anvil, postgres, redis) and wait until healthy
	$(COMPOSE) --profile lite up -d --wait
	@$(COMPOSE) ps
	@scripts/smoke-lite.sh

up-full: check-mem ## Start every built service (full profile)
	$(COMPOSE) --profile full up -d --wait

down: ## Stop this project's containers (volumes kept)
	$(COMPOSE) --profile full down

nuke: ## Stop and DELETE this project's volumes (agentrail-* only)
	$(COMPOSE) --profile full down -v

smoke: ## Verify the lite stack is usable (chain id, P-256 precompile, postgres, redis)
	@scripts/smoke-lite.sh

ps: ## Show this project's containers
	$(COMPOSE) ps

logs: ## Tail logs
	$(COMPOSE) logs -f --tail=100

# ---------- quality ----------
test: test-contracts test-ts test-py ## Run all fast test suites

test-contracts: ## Forge tests, local (short) fuzz profile
	cd $(CONTRACTS) && FOUNDRY_PROFILE=local forge test

test-contracts-ci: ## Forge tests, full-depth fuzz/invariant profile (CI)
	cd $(CONTRACTS) && FOUNDRY_PROFILE=ci forge test

test-ts: ## TypeScript typecheck + tests
	pnpm -r typecheck
	pnpm -r test

test-py: ## Python tests with coverage
	$(UV) pytest --cov=agentrail_shared --cov=scripts --cov-report=term-missing --cov-fail-under=85

lint: ## All linters + formatting checks + design-token gate
	cd $(CONTRACTS) && forge fmt --check
	pnpm -r lint
	pnpm exec prettier --check "packages/*/src/**/*.ts" "packages/*/test/**/*.ts"
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) mypy
	$(UV) python -m scripts.design.tokens check
	$(UV) python -m scripts.scorecard --check

fmt: ## Auto-format everything
	cd $(CONTRACTS) && forge fmt
	pnpm exec prettier --write "packages/*/src/**/*.ts" "packages/*/test/**/*.ts"
	$(UV) ruff format .
	$(UV) ruff check --fix .

tokens: ## Regenerate apps/web/src/styles/tokens.css from docs/design/tokens.json
	$(UV) python -m scripts.design.tokens build

secrets: ## Scan working tree + history for secrets
	gitleaks git --config .gitleaks.toml --redact --no-banner .
	gitleaks dir --config .gitleaks.toml --redact --no-banner .

coverage: ## Contract coverage + gate (core >= 95% lines and branches, overall >= 90%)
	cd $(CONTRACTS) && FOUNDRY_PROFILE=coverage forge coverage --ir-minimum --report lcov --report-file lcov.info \
		--no-match-coverage '(test|script|lib)/' >/dev/null
	$(UV) python -m scripts.coverage_gate $(CONTRACTS)/lcov.info

gas: ## Gas snapshots: both P-256 paths (gas_solidity/gas_precompile.json) + guardrails.json
	cd $(CONTRACTS) && forge test --match-path "test/gas/*.t.sol" -q
	cd $(CONTRACTS) && FOUNDRY_PROFILE=gas-osaka forge test --match-path test/gas/Gas.t.sol -q

slither: ## Static analysis (fails on medium or higher)
	cd $(CONTRACTS) && slither . --filter-paths "lib/|test/|script/" --exclude-dependencies --fail-medium

scorecard: ## Regenerate docs/SCORECARD.md from docs/scorecard/metrics.json
	$(UV) python -m scripts.scorecard

bench: ## Benchmarks (Phase 3+; final numbers on the benchmark machine only)
	@echo "bench: not implemented yet (first benchmarks land in Phase 3). See docs/BENCHMARK_PLAN.md." >&2; exit 2

chaos: ## Chaos / failure-injection suite (Phase 9)
	@echo "chaos: not implemented yet (Phase 9)." >&2; exit 2

e2e: ## End-to-end gates against the running lite stack (`make up` first): Phase 1 passkey op, Phase 2 guardrails
	@scripts/e2e-phase1.sh
	@scripts/e2e-phase2.sh

deploy: ## Deploy contracts (Phase 3+, Base Sepolia only)
	@echo "deploy: not implemented yet (Phase 3). Testnet only; never mainnet." >&2; exit 2
