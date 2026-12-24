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
        lint fmt smoke tokens secrets coverage gas slither mutation load scorecard bench chaos e2e deploy check-deployment check-mem \
        up-gasless abis gate-phase3 simulations up-x402 e2e-x402 gate-phase4 e2e-agent e2e-agents redteam eval-agent \
        console-up console demo-up demo-down console-owner console-fund console-request e2e-console e2e-compute e2e-disputes eval-disputes \
        up-indexer e2e-indexer e2e-console-data e2e-console-owner e2e-console-demo budgets e2e-console-scripts console-verify sandbox-image e2e-sandbox e2e-gateway gate-hosting hosting-up hosting-open hosting-close hosting-down hosting-status hosting-compute-up hosting-compute-down gate-compute-hosting browser

help: ## Show targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-18s\033[0m %s\n",$$1,$$2}'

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

up-gasless: check-mem ## Phase 3 on top of `make up`: canonical EntryPoint, deploy, AgentRail bundler + sponsor RPC
	@scripts/gasless-up.sh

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
	pnpm --filter @agentrail/sdk build   # workspace packages import the SDK's dist/
	pnpm -r typecheck
	pnpm -r test

test-py: ## Python tests with coverage
	$(UV) pytest --cov=agentrail_shared --cov=scripts --cov-report=term-missing --cov-fail-under=85

lint: ## All linters + formatting checks + design-token gate
	cd $(CONTRACTS) && forge fmt --check
	pnpm --filter @agentrail/sdk build
	pnpm -r lint
	pnpm exec prettier --check "packages/*/src/**/*.ts" "packages/*/test/**/*.ts" "apps/web/src/**/*.{ts,tsx}" "apps/web/test/**/*.ts" "apps/web/e2e/*.mjs"
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) mypy
	$(UV) python -m scripts.design.tokens check
	$(UV) python -m scripts.scorecard --check
	$(UV) python -m scripts.sdk.abis check

fmt: ## Auto-format everything
	cd $(CONTRACTS) && forge fmt
	pnpm exec prettier --write "packages/*/src/**/*.ts" "packages/*/test/**/*.ts" "apps/web/src/**/*.{ts,tsx}" "apps/web/test/**/*.ts" "apps/web/e2e/*.mjs"
	$(UV) ruff format .
	$(UV) ruff check --fix .

abis: ## Regenerate packages/sdk/src/generated/abis.ts from the forge build
	cd $(CONTRACTS) && forge build -q
	$(UV) python -m scripts.sdk.abis build

simulations: ## Rebuild EntryPointSimulations v0.7 and check the vendored artifact is identical (proves provenance)
	@scripts/bundler/build-simulations.sh check

tokens: ## Regenerate apps/web/src/styles/tokens.css from docs/design/tokens.json
	$(UV) python -m scripts.design.tokens build

secrets: ## Scan working tree + history for secrets
	gitleaks git --config .gitleaks.toml --redact --no-banner .
	gitleaks dir --config .gitleaks-dir.toml --redact --no-banner .

coverage: ## Contract coverage + gate (core >= 95% lines and branches, overall >= 90%)
	cd $(CONTRACTS) && FOUNDRY_PROFILE=coverage forge coverage --ir-minimum --report lcov --report-file lcov.info \
		--no-match-coverage '(test|script|lib)/' >/dev/null
	$(UV) python -m scripts.coverage_gate $(CONTRACTS)/lcov.info

gas: ## Gas snapshots: both P-256 paths (gas_solidity/gas_precompile.json) + guardrails.json + paymaster.json
	cd $(CONTRACTS) && forge test --match-path "test/gas/*.t.sol" -q
	cd $(CONTRACTS) && FOUNDRY_PROFILE=gas-osaka forge test --match-path test/gas/Gas.t.sol -q

slither: ## Static analysis (fails on medium or higher)
	cd $(CONTRACTS) && slither . --filter-paths "lib/|test/|script/" --exclude-dependencies --fail-medium

scorecard: ## Regenerate docs/SCORECARD.md from docs/scorecard/metrics.json
	$(UV) python -m scripts.scorecard

redteam: ## Phase 5 red team (>= 100 cases): rogue agent on-chain + adversarial LLM / servers vs the runtime; report -> e2e-out/redteam.json
	@scripts/redteam.sh

bench: ## Benchmarks (Phase 3b+; final numbers on the benchmark machine only)
	@echo "bench: not implemented yet (bundler benchmarks land with the own bundler, Phase 3b). See docs/BENCHMARK_PLAN.md." >&2; exit 2

mutation: check-mem ## Mutation testing of the guardrail contracts in scratch copies (slow; ONLY=SpendGuard LINES=40-90 JOBS=2)
	$(UV) python -m scripts.mutation --jobs $(or $(JOBS),2) --only "$(ONLY)" --lines "$(LINES)"

load: check-mem ## k6 load test of /verify and the read API (`make up` + `make up-gasless`); tiny by default: VERIFY_RPS READ_RPS DURATION
	@scripts/load.sh

chaos: check-mem sandbox-image ## Phase 9b (`make up` + `make up-gasless`): outages, kills, a stalled chain and a reorg lose nothing (ONLY=rpc,reorg,..)
	@scripts/chaos.sh $(ONLY)

e2e: ## End-to-end gates on the local stack (`make up` + `make up-gasless`): Phase 1, 2, 3 (bundler + paymaster)
	@scripts/e2e-phase1.sh
	@scripts/e2e-phase2.sh
	@scripts/e2e-phase3.sh
	@node scripts/e2e-sponsor-state.mjs

up-x402: check-mem ## Phase 4 on top of `make up`: facilitator + paid API as compose services (X402_ASSET, X402_PAY_TO)
	@scripts/x402-up.sh

e2e-x402: ## Phase 4 gate on the lite stack (`make up`; starts the x402 services itself): 402 flow with curl, replay/expiry/amount/race, 0 double settlements
	@scripts/e2e-phase4.sh

eval-agent: ## D2: task success rate of the agent runtime with a mock LLM (60 seeded runs, no services)
	@uv run python services/agent-runtime/tests/task_eval.py --runs 60 --seed 1 --out e2e-out/d2.json

e2e-agents: ## Phase 5b gate on the lite stack (`make up`): orchestrator hires the research agent over x402 (two accounts, scripted LLMs)
	@scripts/e2e-phase5b.sh

console-up: ## Console demo on the lite stack (`make up`): fresh account, x402 services, agent with owner approvals
	@scripts/console.sh up

console: ## Run the console (Next.js dev server) on http://localhost:13000 (after `make console-up`)
	pnpm --filter @agentrail/sdk build
	NEXT_TELEMETRY_DISABLED=1 pnpm --filter @agentrail/web dev

console-owner: ## Make a browser passkey the demo account's owner: make console-owner X=0x.. Y=0x.. CRED=0x..
	@scripts/console.sh owner "$(X)" "$(Y)" "$(CRED)"

demo-up: check-mem sandbox-image ## The whole console demo (`make up` + `make up-gasless`): providers, verifiers, challenger, buyer, indexer; then `make console`
	@scripts/demo.sh up

demo-down: ## Stop what demo-up started
	@scripts/demo.sh down

console-fund: ## 20 test USDC on local Anvil: make console-fund ACCOUNT=0x..
	@scripts/console.sh fund "$(ACCOUNT)"

console-request: ## The demo agent asks for an owner approval and waits (approve it in the console)
	@scripts/console.sh request

e2e-console: ## Console approvals gate (`make up`): real browser passkey approves/denies, checked on-chain
	@scripts/e2e-console.sh

e2e-agent: ## Phase 5a gate on the lite stack (`make up`): agent runtime pays within its mandate (scripted LLM), refusals checked on-chain
	@scripts/e2e-phase5.sh

e2e-compute: check-mem sandbox-image ## Phase 6b gate (`make up` + `make up-gasless`): agent buys an inference job, receipt verified, escrow released
	@scripts/e2e-phase6.sh

e2e-disputes: check-mem sandbox-image ## Phase 7b gate (`make up` + `make up-gasless`): cheating worker slashed live, false challenge penalized
	@scripts/e2e-phase7.sh

up-indexer: check-mem ## Phase 8 on top of `make up` + `make up-gasless`: indexer with read API and live stream on :18050 (MARKETPLACES="0x.. 0x..")
	@scripts/indexer-up.sh $(MARKETPLACES)

sandbox-image: ## Image in which compute jobs run, one container per job (ADR-060); rebuild after a change of the worker
	@docker build --quiet --file infra/python/Dockerfile --tag agentrail-python:local . > /dev/null

e2e-sandbox: check-mem sandbox-image ## Phase 9d: hostile code in a job's container reaches no network, file, key or other job (needs only Docker)
	@AGENTRAIL_REQUIRE_SANDBOX=1 $(UV) pytest -q --no-cov services/compute-worker/tests/test_container.py

e2e-gateway: ## Phase 10c: the hosted services' gateway: key, allowed paths, size and rate limits, live stream (needs only Docker, ~30 s)
	@$(UV) python -m scripts.gateway_gate

gate-hosting: check-mem ## Phase 10c: the production Compose project on this machine against Base Sepolia, checked through its gateway (keys in .env; sends nothing)
	@scripts/gate-hosting.sh

hosting-up: ## Phase 10c: start the hosted services on this machine (Base Sepolia, keys in .env), on loopback only
	@scripts/hosting.sh up

hosting-open: ## Make their gateway public through Tailscale Funnel (hosting-close takes it back)
	@scripts/hosting.sh open

hosting-close: ## Stop being public; the services keep running
	@scripts/hosting.sh close

hosting-down: ## Stop being public and stop the services (data is kept)
	@scripts/hosting.sh down

hosting-status: ## What runs, what is public, how far the indexer is
	@scripts/hosting.sh status

hosting-compute-up: ## Phase 10c: install and start the hosted worker, verifiers and challenger (needs hosting-up, a registered provider)
	@scripts/hosting-compute.sh install && scripts/hosting-compute.sh up

hosting-compute-down: ## Stop them
	@scripts/hosting-compute.sh down

gate-compute-hosting: check-mem ## Phase 10c: those services on a private fork of Base Sepolia: job paid, cheater slashed (sends nothing, ~80 s)
	@$(UV) python -m scripts.compute_hosting_gate

browser: ## Install the headless Chromium that matches the pinned playwright-core (for the console gates)
	@pnpm --silent --filter @agentrail/web exec playwright-core install $(BROWSER_FLAGS) chromium-headless-shell

e2e-console-data: check-mem ## Phase 8b gate (`make up` + `make up-gasless`): console pages equal the contracts, live, through a reorg and an outage
	@scripts/e2e-console-data.sh

e2e-console-owner: check-mem ## Phase 8c gate (`make up` + `make up-gasless`): onboarding, policy editor, kill switch with a real browser passkey
	@scripts/e2e-console-owner.sh

budgets: check-mem ## Script and style size of every console route, and the design system page against committed pictures (UPDATE=--update rewrites them)
	@pnpm --silent --filter @agentrail/sdk build && NEXT_TELEMETRY_DISABLED=1 pnpm --silent --filter @agentrail/web build > /dev/null
	@cd apps/web && node e2e/budgets.mjs $(UPDATE)

e2e-console-scripts: check-mem ## Phase 9d: injected markup runs nothing in the console, and console-verify notices a changed server (no backend needed)
	@pnpm --silent --filter @agentrail/sdk build && NEXT_TELEMETRY_DISABLED=1 pnpm --silent --filter @agentrail/web build > /dev/null
	@cd apps/web && node e2e/scripts.e2e.mjs

console-verify: check-mem ## Is the console at URL=http://localhost:13000 (production build) the one this source tree builds?
	@pnpm --silent --filter @agentrail/sdk build && NEXT_TELEMETRY_DISABLED=1 pnpm --silent --filter @agentrail/web build > /dev/null
	@cd apps/web && node e2e/verify.mjs "$(URL)"

e2e-console-demo: check-mem sandbox-image ## Phase 8d gate (`make up` + `make up-gasless`): arena, kill switch, compute theater and guide from the UI, checked on-chain
	@scripts/e2e-console-demo.sh

e2e-indexer: check-mem ## Phase 8a gate (`make up` + `make up-gasless`): index equals the contracts through real reorgs and a crash (private Anvil fork)
	@scripts/e2e-phase8.sh

eval-disputes: check-mem ## E3/E4 (`make up` + `make up-gasless`): 400 real on-chain jobs, cheat detection at 100% / 10% sampling, false slashes
	@scripts/eval-disputes.sh

gate-phase4: ## Phase 4 gate on Base Sepolia (needs `make up` + funded testnet keys in .env; report -> docs/evidence/)
	@scripts/gate-phase4-base-sepolia.sh

gate-phase3: ## Phase 3 gate on Base Sepolia (needs funded testnet keys in .env; never mainnet)
	@scripts/gate-phase3-base-sepolia.sh

deploy: ## Contracts to Base Sepolia (84532 only; keys in .env): simulates, sends only with BROADCAST=1. Local Anvil: `make up-gasless`
	@scripts/release-base-sepolia.sh $(if $(filter 1,$(BROADCAST)),--broadcast)

check-deployment: ## Is the code on Base Sepolia the code of this source tree? (reads only; RPC=.. DEP=.. for another chain)
	@cd $(CONTRACTS) && forge build -q
	@$(UV) python -m scripts.check_deployment --rpc "$(or $(RPC),https://sepolia.base.org)" $(or $(DEP),$(CONTRACTS)/deployments/84532.json)
