# Nexo tests

🌐 [Español](README.md) · **English**

Recommended command:

```powershell
python scripts/test_phases.py full
```

That command runs compileall, Ruff, mypy, global Pyright with its baseline, the
architecture gate, pytest with branch coverage, the critical coverage gate, the
sdist/wheel build and `git diff --check`.

For quick feedback there are phases (defined in `nexo/test_strategy.py`, see `docs/testing.en.md`):

```powershell
python scripts/test_phases.py phase1   # fast: critical + optional lint/type-check
python scripts/test_phases.py phase2   # integration + runtime + components
python scripts/test_phases.py full     # official full closure
```

The full official narrative lives in `docs/testing.en.md`. For focused iteration use `python -m pytest <targets> -q`.

## Layers

- Unit tests: live in `tests/test_*.py` and use temporary fixtures or mocks to isolate storage, the shell runner, safety, the patcher, retrieval and the pipeline.
- Integration tests: live in `tests/integration/` and use real fixture repos, especially `tests/fixtures/sample_repo/`.
- Live model tests: not required in the suite. Real smokes must stay opt-in and document whether they need Ollama, llama.cpp or cloud credentials.

## Real backends

The current suite does not need Ollama or llama.cpp. Flows that call a model use mocks, fake clients or fake providers.

Optional smokes:

- `python scripts/smoke_autonomous_job.py --workspace .`
- `python scripts/smoke_llamacpp.py --endpoint http://127.0.0.1:8080`

## Fixtures

`tests/fixtures/sample_repo/` covers the real inventory, Python imports, related tests, `.gitignore` and the pipeline BFS without depending on the network or a local model.
