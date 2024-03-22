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

