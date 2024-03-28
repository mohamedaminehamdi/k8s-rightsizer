IMAGE ?= k8s-rightsizer:dev

.PHONY: install lint format test check image clean

install:  ## Create .venv with runtime and dev dependencies
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

test:
	uv run pytest

check: lint test

image:
	docker build -t $(IMAGE) .

clean:
	rm -rf .venv .pytest_cache .ruff_cache dist
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
