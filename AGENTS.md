# Repository Guidelines

## Project Structure & Module Organization

This Python package uses a `src` layout. Package code lives in `src/sonify/`; `__init__.py` exposes the `sonify` command through `cli.py`. Keep translation, synthesis, orchestration, and shared instrumentation in `core/`, independent of desktop modules. Desktop selection, playback, hotkeys, paths, and daemon integration belong in `platform/`. Project metadata and tool configuration are in `pyproject.toml`. Tests live in `tests/`, benchmark scripts in `tools/`, and saved benchmark reports and data in `docs/benchmarks/`. Keep package resources inside `src/sonify/`.

## Build, Test, and Development Commands

- `uv sync` creates or updates the local environment for Python 3.14 or newer.
- `uv run sonify` runs the installed command locally.
- `uv build` creates source and wheel distributions in `dist/`.
- `uv run python -m compileall -q src` checks the current source for syntax errors.
- `uv run python -m unittest discover -s tests` runs the test suite.
- `uv run ruff check .` and `uv run ruff format --check .` check lint and formatting.
- `uv run ty check` checks types.

Runtime dependencies and the Ruff/ty development tools are declared in `pyproject.toml`. Update it and `uv.lock` together when changing dependencies. Benchmark scripts call network services and external binaries; run them only when needed for performance work.

## Coding Style & Naming Conventions

Use four spaces for indentation and follow PEP 8. Name modules and functions with `snake_case`, classes with `PascalCase`, and constants with `UPPER_SNAKE_CASE`. Add type hints to new public functions. Keep command behavior in small, testable functions rather than growing the entry point. Ruff uses an 88-character line length; run `uv run ruff format .` to format code.

## Testing Guidelines

Tests use Python's built-in `unittest`; no coverage threshold is configured. Use `tests/test_*.py` and name cases for the behavior they verify. Run them with `uv run python -m unittest discover -s tests`. Include tests for new behavior and bug fixes. Mock network services and desktop integrations so the suite works without network access or a desktop session.

## Commit & Pull Request Guidelines

Use short, imperative subjects such as `Add audio input validation`. In pull requests, explain the change, include the commands used to verify it, and link relevant issues. For changes to CLI output, include a brief before-and-after example.
