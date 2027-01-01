.PHONY: help install install-lite install-dev run seed produce produce-full verify test smoke docker docker-down clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

install: ## Create venv and install full requirements
	python -m venv .venv && . .venv/bin/activate && pip install -r requirements-full.txt

install-lite: ## Install the minimal production set (no torch/faiss/opencv)
	pip install -r requirements-lite.txt

install-dev: ## Install the CI set (lite + pytest + ruff)
	pip install -r requirements-dev.txt

run: ## Start the development server
	python run_server.py

seed: ## Seed demo story, products and vector index
	python scripts/seed_demo.py

produce: ## Build cover + interior + metadata + zip into output/
	python scripts/produce_demo.py

produce-full: ## One-command manuscript -> print + digital + EPUB + release report
	python scripts/produce_full_book.py --out output/book $(ARGS)

verify: ## Check that the repository is 100% complete
	python scripts/verify_upload.py --path .

test: ## Run ruff + pytest
	ruff check app scripts tests
	python -m pytest -q

smoke: ## End-to-end checks through the Flask test client
	python scripts/smoke_test.py

docker: ## Build and start the full stack
	docker compose up --build

docker-down: ## Stop the stack
	docker compose down

clean: ## Remove generated artifacts
	rm -rf output/*.pdf output/*.json output/*_final_export output/*.zip .pytest_cache
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
