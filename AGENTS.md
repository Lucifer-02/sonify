# Repository Guidelines

## Project Structure & Module Organization

This is a small Python package using a `src` layout. Package code lives in `src/sonify/`; `src/sonify/__init__.py` currently defines the `main()` function exposed by the `sonify` command. Project metadata, Python requirements, and the build backend are in `pyproject.toml`. `README.md` is currently empty. There is no test or asset directory yet; place future tests in `tests/` and keep package resources inside `src/sonify/`.

## Build, Test, and Development Commands

- `uv sync` creates or updates the local environment for Python 3.14 or newer.
- `uv run sonify` runs the installed command locally.
- `uv build` creates source and wheel distributions in `dist/`.
- `uv run python -m compileall -q src` checks the current source for syntax errors.

The project declares no runtime dependencies. Update `pyproject.toml` when adding dependencies or development tools.

## Coding Style & Naming Conventions

Use four spaces for indentation and follow PEP 8. Name modules and functions with `snake_case`, classes with `PascalCase`, and constants with `UPPER_SNAKE_CASE`. Add type hints to new public functions, as `main()` does. Keep command behavior in small, testable functions rather than growing the entry point. No formatter or linter is configured; avoid claiming formatting checks pass until one is added.

## Testing Guidelines

No test framework, tests, or coverage threshold is configured. When adding tests, use `tests/test_*.py` and name cases for the behavior they verify. If using Python's built-in `unittest`, run them with `uv run python -m unittest discover -s tests`. Include tests for new behavior and bug fixes.

## Commit & Pull Request Guidelines

This repository has no commits yet, so it has no established commit-message convention. Use short, imperative subjects such as `Add audio input validation`. In pull requests, explain the change, include the commands used to verify it, and link relevant issues. For changes to CLI output, include a brief before-and-after example.
