# Product-check: checklist de preparacion del producto

🌐 **Español** · [English](beta-readiness.en.md)

Esta checklist define el gate local-first de producto para Nexo. La UI/TUI puede
evolucionar aparte; aqui se valida el runtime, contratos, seguridad, conectores
opt-in, empaquetado, Desktop release policy y smoke end-to-end offline. Pasar
este gate no declara GA comercial ni release Desktop distribuible: certificado
real, instalador validado por plataforma y updater se cierran fuera de este
checklist.

> Compatibilidad: el archivo conserva el nombre historico `beta-readiness.md`.
> El comando recomendado para producto es `nexo product-check`; `nexo beta-check`
> queda como alias heredado para scripts existentes.

## Prerequisitos

- Python 3.10+.
- Repo en una rama limpia o con cambios revisados.
- `pip install -e ".[dev]"` o entorno equivalente.
- Ollama, Docker/Podman, WSL2 y GitHub token son opcionales: sus smokes live deben
  saltar limpio si faltan.
- Sin secretos en el repo; claves cloud/GitHub solo por variables de entorno o
  store seguro.

## Gate obligatorio

```powershell
python scripts/test_phases.py full
```

`test_phases.py full` es el gate CI-equivalente: sintaxis, Ruff, mypy, baseline
Pyright, gate de arquitectura, pytest con cobertura, coverage critico, package
build y `git diff --check`.

## Gate de producto oficial

```powershell
python -m nexo.cli product-check
python -m nexo.cli product-check --json
```

Cubre:

- `doctor`.
- Contrato HTTP `nexo.local_http`.
- Estado de sandbox (`none`, `wsl2`, `container`, futuro `vm`) y fail-closed de
  `untrusted_repo` cuando no hay aislamiento real.
- Configuracion local-only (`NEXO_ALLOW_CLOUD_FALLBACK=0`,
  `NEXO_ASK_BEFORE_CLOUD=1`).
- MCP disabled/enabled smoke.
- Redaction smoke.
- Web/docs fetch con `official_docs_only`, approval, citas y `web_audit.jsonl`.
- GitHub fake + cloud disabled por defecto.
- Desktop: policy de signing/release, sidecar congelado y Authenticode en
  Windows cuando existe release distribuible. Desde wheel/pipx sin fuentes
  `desktop/`, solo reporta Desktop no verificable; el cierre estricto requiere
  build/smoke de Desktop desde checkout. No certifica que ya haya certificado
  comercial, instalador firmado publicado ni updater cerrado.
- Packaging: entrypoint `nexo = "nexo.cli:main"` (con compatibilidad legacy `main:main`) y disponibilidad de build local.

Artefactos por defecto:

- `.test_tmp/product-check/product-check.json`
- `.test_tmp/product-check/product-check.md`

Contrato JSON:

- `product-check --json` y `beta-check --json` exponen `exit_code` y
  `strict_exit_code`.
- `product-check` usa semantica estricta por defecto: `exit_code` coincide con
  el codigo de proceso y con `strict_exit_code` cuando hay warnings bloqueantes.
- `beta-check` conserva semantica soft por compatibilidad: sin `--strict`, un
  `WARN` bloqueante queda en JSON como `strict_exit_code=1` pero el proceso puede
  salir `0`; con `--strict`, `exit_code` coincide con `strict_exit_code`.
- `beta-check` conserva nombre, artefactos y contrato de compatibilidad
  (`nexo.beta_check`, `beta-check.json`, `beta-check.md`).

## Demo end-to-end

```powershell
python -m nexo.cli demo --decision approve
python -m nexo.cli demo --decision reject
```

Criterios:

- Crea fixture local aislado bajo `.test_tmp/nexo-demo/`.
- Crea mision/job persistente.
- Adjunta contexto como `ContextItem`.
- Propone diff seguro con `PendingPatch`/`diff_view`.
- En `approve`, aplica el patch solo al fixture.
- En `reject`, no modifica el fixture.
- Genera `demo-report.json` y `demo-report.md`.
- En JSON declara `exit_code=0` y `exit_code_semantics`; `decision=reject`
  tambien sale 0 porque es una rama valida de demostracion, no un fallo.

## Smoke HTTP loopback

```powershell
nexo run --daemon --http-port 7654
```

En otra terminal:

```powershell
$headers = @{ "X-Nexo-Token" = "<token impreso al arrancar o NEXO_HTTP_TOKEN>" }
Invoke-RestMethod http://127.0.0.1:7654/health -Headers $headers
Invoke-RestMethod http://127.0.0.1:7654/capabilities -Headers $headers
Invoke-RestMethod http://127.0.0.1:7654/models -Headers $headers
Invoke-RestMethod http://127.0.0.1:7654/diagnostics -Headers $headers
```

Criterios:

- Server solo en `127.0.0.1`.
- Token obligatorio salvo ruta HTML local permitida.
- `/health` y `/capabilities` exponen contrato/version.
- `/models` expone policy de egress.
- Respuestas no contienen secretos ni patches completos.

## Sandbox live opcional

Variables:

- `NEXO_SANDBOX_PROVIDER=auto|none|wsl2|container|docker|podman`
- `NEXO_SANDBOX_IMAGE=python:3.12-slim`
- `NEXO_WSL2_NET_ISOLATED=1` solo si tu policy local realmente aisla red WSL2.

Criterios:

- Si Docker/Podman no tiene imagen local, Nexo no hace pull automatico y reporta
  warning honesto.
- WSL2 se reporta como estado/capacidad detectada, pero no ejecuta codigo no
  confiable hasta que exista wrapper propio de mounts/env/red.
- Si hay contenedor real, comandos agent-origin de test se envuelven con
  `--network none`, HOME/TMP/cache efimeros y workspace montado en `/workspace`.
- Sin provider real, `untrusted_repo` no auto-ejecuta codigo del repo.

## Conectores opt-in

GitHub:

- `CloudGitHubProvider` deshabilitado por defecto.
- Requiere `NEXO_GITHUB_TOKEN`/`GITHUB_TOKEN`, repo `owner/repo` y approval.
- Lee recursos GitHub como `ContextItem` externo redactado.
- Crea draft PR via API despues de approval.
- No ejecuta `git push`, `git commit` ni `git merge`; esas acciones siguen por
  `SafeShellRunner` y `confirm_strict`.

Web/docs:

- Sin permiso `/web` en la conversación (apagado por defecto), `NEXO_ENABLE_REAL_WEB_FETCH=1` o fetcher inyectado, no hay red real.
- `docs_fetch` usa `official_docs_only` por defecto.
- Todo fetch aprobado persiste audit redactado y citas.

## Must-fix antes de release consumible

- Cualquier fallo del gate full atribuible a codigo.
- HTTP escuchando fuera de loopback.
- Patches completos o secretos expuestos por HTTP/dashboard/reporting/audit.
- Cloud, GitHub o web egress posible sin configuracion y decision explicita.
- MCP habilitado por defecto sin decision del operador.
- `untrusted_repo` ejecutando tests/scripts sin aislamiento real o approval.
- Desktop distribuible por un canal que no declare honestamente su estado de
  firma: el canal sin firma (`npm run dist:unsigned`, ver
  [desktop-release.md](desktop-release.md)) exige SHA-256 publicados y el aviso
  de SmartScreen documentado; el canal firmado exige Authenticode valido. En
  ambos casos hacen falta smoke de instalador por plataforma y updater
  decidido/probado.
