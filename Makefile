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
	$(PYTHON) -m ruff check --select I,F401 --fix src tests
	$(PYTHON) -m ruff format src tests

fix:
	$(PYTHON) -m ruff check --select UP045 --fix src tests