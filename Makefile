.PHONY: help check fix test lint format migrate backend frontend dev

help: ## Show available commands
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-15s\033[0m %s\n", $$1, $$2}'

check: lint format-check test ## Run all checks (same as CI)

migrate: ## Apply database migrations
	uv run python -m lakegen.migrate

backend: ## Start the API locally with hot reload
	uv run uvicorn lakegen.api.app:app --port 7310 --reload

frontend: ## Start the web app locally with hot reload
	cd apps/web && npm run dev

dev: migrate ## Start API and web locally with hot reload
	@$(MAKE) backend & backend=$$!; \
	$(MAKE) frontend & frontend=$$!; \
	trap 'pkill -TERM -P $$backend 2>/dev/null; pkill -TERM -P $$frontend 2>/dev/null; kill $$backend $$frontend 2>/dev/null' EXIT INT TERM; \
	wait

test: ## Run unit tests
	uv run pytest

lint: ## Run linter checks
	uv run ruff check .

format-check: ## Check formatting without modifying files
	uv run ruff format --check .

fix: ## Auto-fix linting issues and reformat code
	uv run ruff check --fix .
	uv run ruff format .
