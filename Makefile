PY ?= python3
VENV := .venv
BIN := $(VENV)/bin
# `desktop_native` needs a display server + GTK/WebKit, so it is opt-in (`make desktop-smoke`).
TEST_MARKERS := not integration and not desktop_native
.PHONY: setup test cov lint typecheck check itest desktop-smoke hooks clean
setup:
	@if command -v uv >/dev/null; then uv venv $(VENV) && uv pip install -e ".[dev]"; \
	else $(PY) -m venv $(VENV) && $(BIN)/pip install -U pip && $(BIN)/pip install -e ".[dev]"; fi
test:
	$(BIN)/pytest -m "$(TEST_MARKERS)"
cov:
	$(BIN)/pytest -m "$(TEST_MARKERS)" --cov --cov-report=term-missing --cov-fail-under=0  # raise as you build
lint:
	$(BIN)/ruff check . && $(BIN)/ruff format --check .
typecheck:
	$(BIN)/mypy
check: lint typecheck test
itest:
	$(BIN)/pytest -m integration
# The native desktop window: needs DISPLAY and the system GTK/WebKit bindings, e.g.
#   PYTHONPATH=/usr/lib/python3/dist-packages make desktop-smoke
desktop-smoke:
	$(BIN)/pytest -m desktop_native
hooks:
	$(BIN)/pre-commit install
clean:
	rm -rf $(VENV) .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov
