# Didit Python SDK

Read [the shared SDK contract](docs/DESIGN.md) and [the contribution guide](CONTRIBUTING.md).
Coordinate public API and shared behaviour changes across all seven SDKs.

Use uv with the committed lockfile, hatchling, pytest, Ruff, strict mypy and Pyright.

```sh
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pyright
uv run python codegen/generate.py --check
uv run pytest -m "not live" --cov --cov-fail-under=90
uv build
```

Edit the generator in `codegen/` or SDK naming in `openapi/overlay.json`, then run
`uv run python codegen/generate.py`. It owns `src/didit/types/`, `src/didit/resources/`
and `tests/generated/`. The remaining SDK core, Authentication and webhooks are hand-written.
Spec sync owns upstream OpenAPI copies. Regenerate breaking vectors with
`uv run python codegen/breaking_vectors.py`.

Use synthetic fixtures and offline unit tests. Live smoke tests require a sandbox key.
Release-please owns the changelog, tags and publication.
