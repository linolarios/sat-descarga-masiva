PY ?= python3
VENV := .venv
BIN := $(VENV)/bin
# `desktop_native` needs a display server + GTK/WebKit, so it is opt-in (`make desktop-smoke`).
TEST_MARKERS := not integration and not desktop_native
.PHONY: setup test cov lint typecheck check itest browser desktop-smoke descargar-smoke hooks clean
BROWSER_P0_LOG := /tmp/sat-descarga-browser-p0.log
# `--python $(BIN)/python` is not decoration: without it `uv pip install` targets whatever
# virtualenv the caller happens to have active (a developer's shell exports VIRTUAL_ENV, CI may
# not), so the same command could install the project into one environment while the target runs
# in another. Naming the interpreter makes `make setup` mean one thing everywhere.
setup:
	@if command -v uv >/dev/null; then uv venv $(VENV) && uv pip install --python $(BIN)/python -e ".[dev]"; \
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
# The frontend gate: the browser specs (silence is a failure) plus the P0/state pixel
# comparisons. Deliberately *not* a skip: a missing renderer, a failed spec page or a
# skipped comparison fails here, because a green `make check` alone never proves that
# the design still draws the same pixels.
browser:
	@command -v google-chrome >/dev/null 2>&1 || command -v chromium >/dev/null 2>&1 \
	  || { echo "browser: Chrome/Chromium not found on PATH (set CHROME=...)" >&2; exit 1; }
	bash desktop/test/run_browser_tests.sh
	@$(BIN)/pytest -o addopts= -q \
	  tests/integration_offline/test_desktop_browser_flow.py \
	  tests/integration_offline/test_desktop_browser_states.py \
	  tests/integration_offline/test_desktop_browser_screens.py \
	  tests/integration_offline/test_desktop_escape_layers.py \
	  tests/integration_offline/test_desktop_localization.py > $(BROWSER_P0_LOG) 2>&1 \
	  || { cat $(BROWSER_P0_LOG); exit 1; }
	@tail -2 $(BROWSER_P0_LOG)
	@! grep -q skipped $(BROWSER_P0_LOG) \
	  || { echo "browser: P0 comparison was skipped — the visual gate did not run" >&2; exit 1; }
# The native desktop window: needs DISPLAY and the system GTK/WebKit bindings, e.g.
#   PYTHONPATH=/usr/lib/python3/dist-packages make desktop-smoke
desktop-smoke:
	$(BIN)/pytest -m desktop_native
# The standalone downloader, exercised the way a person starts it: --help must print the
# flags, and a half-scripted argv must exit 2 instead of turning into a prompt (a scheduled
# run that waits for a human is the defect this rule exists to prevent). The frozen Windows
# executable is built and launched in `.github/workflows/windows-downloader.yml`.
descargar-smoke:
	@$(BIN)/python -m sat_descarga_masiva.cli.descargar --help | grep -q -- --data-root
	@$(BIN)/python -m sat_descarga_masiva.cli.descargar --rfc AAA010101AAA --desde 2025-01 >/dev/null; \
	  test $$? -eq 2 || { echo "un conjunto parcial de argumentos debe salir con 2" >&2; exit 1; }
	@echo "descargar-smoke: --help documentado, argv parcial rechazado"
hooks:
	$(BIN)/pre-commit install
clean:
	rm -rf $(VENV) .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov
