# Tests de Nexo

🌐 **Español** · [English](README.en.md)

Comando recomendado:

```powershell
python scripts/test_phases.py full
```

Ese comando ejecuta compileall, Ruff, mypy, Pyright global con baseline, gate de
arquitectura, pytest con branch coverage, gate de cobertura critica, build
sdist/wheel y `git diff --check`.

Para feedback rapido existen fases (definidas en `nexo/test_strategy.py`, ver `docs/testing.md`):

```powershell
python scripts/test_phases.py phase1   # rapida: criticos + lint/type-check opcionales
python scripts/test_phases.py phase2   # integracion + runtime + componentes
python scripts/test_phases.py full     # cierre completo oficial
```

La narrativa oficial completa vive en `docs/testing.md`. Para iteracion focalizada usa `python -m pytest <targets> -q`.

## Capas

- Unit tests: viven en `tests/test_*.py` y usan fixtures temporales o mocks para aislar storage, shell runner, safety, patcher, retrieval y pipeline.
- Integration tests: viven en `tests/integration/` y usan repos reales de fixture, especialmente `tests/fixtures/sample_repo/`.
- Live model tests: no son obligatorios en la suite. Los smokes reales deben quedar opt-in y documentar si requieren Ollama, llama.cpp o credenciales cloud.

## Backends reales

La suite actual no requiere Ollama ni llama.cpp. Los flujos que llaman modelo usan mocks, clientes falsos o providers fake.

Smokes opcionales:

- `python scripts/smoke_autonomous_job.py --workspace .`
- `python scripts/smoke_llamacpp.py --endpoint http://127.0.0.1:8080`

## Fixtures

`tests/fixtures/sample_repo/` cubre inventario real, imports Python, tests relacionados, `.gitignore` y BFS del pipeline sin depender de red ni de un modelo local.
