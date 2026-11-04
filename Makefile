.PHONY: install build format

VENV   ?= .venv
PYTHON ?= $(VENV)/bin/python

install: $(PYTHON)
	uv pip install --python $(PYTHON) -e ".[dev]"

$(PYTHON):
	uv venv $(VENV)

build:
	rm -rf dist
	uv build

format:
	$(PYTHON) -m ruff check --select I --fix src tests
	$(PYTHON) -m ruff format src tests
