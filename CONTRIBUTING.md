# Contribuir a Nexo

🌐 **Español** · [English](CONTRIBUTING.en.md)

Gracias por tu interés. Esta guía resume cómo preparar el entorno, validar un
cambio y mantener la documentación.

## Entorno de desarrollo

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]" -c constraints-ci.txt
```

`constraints-ci.txt` fija las mismas versiones de ruff, mypy, pyright, pytest,
coverage y build que la CI. Sin él puedes obtener resultados distintos al gate.

Para el Desktop, además: `cd desktop && npm ci` con Node.js 24, como en la CI.

## Validar un cambio

Política de validación por impacto (AGENTS.md, 2026-10-24): comprobaciones
rápidas y acotadas por defecto; el gate integral se reserva para el cierre de
planes grandes.

| Cuándo | Comando |
|---|---|
| Mientras iteras | `python -m pytest <tests> -q` |
| Antes de cerrar (por defecto) | checks focalizados por impacto: pytest + `ruff check` + `mypy` + `python scripts/check_architecture.py` |
| Solo cierre de planes grandes o cambios muy relevantes | `python scripts/test_phases.py full` |
| Desktop | `cd desktop && npm run typecheck && npm test && npm run build` |

El gate integral es el equivalente a CI: compileall, Ruff, mypy, Pyright con
baseline, gate de arquitectura, pytest con cobertura de ramas, cobertura
crítica, build del paquete y `git diff --check`. No lo corras de forma
rutinaria por cada tarea u ola. Detalles en [docs/testing.md](docs/testing.md).

## Reglas del código

- **Hilos, nunca asyncio** en el runtime.
- Los textos que muestra el runtime de Python van en **español sin acentos**.
- No hagas crecer los hotspots ni introduzcas ciclos de imports:
  [docs/contracts/architecture-baseline.md](docs/contracts/architecture-baseline.md).
- Los comandos públicos nuevos se registran en `nexo/command_catalog.py` y
  `nexo/commands/builtin.py`.
- Nada de fallos silenciosos ni de excluir código de la cobertura para "pasar".
- Una función no está terminada hasta que tiene documentación, backend, caller,
  superficie de usuario (CLI/HTTP/UI) y un test que la cubra.

## Documentación

La documentación tiene **dos caras** y **dos idiomas**.

- **Cara amigable:** `README.md` y `docs/guide/`. Frases cortas, pasos numerados,
  sin jerga interna y con enlaces "para saber más" hacia la referencia.
- **Cara técnica:** el resto de `docs/`, `docs/contracts/`, `desktop/README.md` e
  `integrations/`. Completa y precisa.
- **Dos idiomas:** cada documento `X.md` (español, versión de referencia) tiene su
  par `X.en.md` (inglés) en la misma carpeta, con el selector de idioma al
  principio. Si cambias uno, **actualiza el otro en el mismo cambio**. Los pares
  deben tener los mismos encabezados y bloques de código; un test lo comprueba.
- Los enlaces de un documento en inglés apuntan a las versiones `.en.md` cuando
  existen.
- **Cifras con fecha:** los resultados de tests, la cobertura y las versiones solo
  aparecen en [docs/project-status.md](docs/project-status.md), con fecha y commit.
- **Afirmaciones honestas:** no declares capacidades que no estén respaldadas por
  el runtime o un contrato. Si algo no está, dilo.
- **Sin material interno:** nada de nombres de personas, rutas personales, IDs de
  tareas o de sesiones, ni enlaces a material interno: no forma parte de la
  exportación pública.
- Algunas frases y filas de tabla las comprueban tests (por ejemplo las rutas de
  `docs/contracts/local-http.md` o los comandos del README). Si un test falla tras
  editar un documento, ajusta el texto, no el test.
- En los documentos usa ortografía española completa, con acentos.
- Sin espacios al final de línea (el gate ejecuta `git diff --check`).

Glosario español → inglés: misión → *mission*, aprobación → *approval*, modo de
permisos → *permission mode*, carpeta de trabajo → *working folder*, proyecto →
*project*, Bandeja de aprobaciones → *Approvals inbox*, esfuerzo → *effort*.

### Capturas de pantalla

Las capturas de `docs/assets/screenshots/` se generan desde el arnés con datos de
ejemplo del Desktop; regenéralas cuando cambie la interfaz:

```powershell
cd desktop
node scripts/capture-doc-screenshots.mjs
```

## Commits y pull requests

- Commits pequeños y enfocados: un refactor y una funcionalidad no van juntos.
- Mensajes en español con prefijo de tipo (`fix:`, `feat:`, `docs:`, `test:`,
  `chore:`, `refactor:`).
- Incluye los tests en el mismo cambio y describe en el PR cómo lo validaste.

## Seguridad y convivencia

Las vulnerabilidades se reportan por el canal privado de [SECURITY.md](SECURITY.md).
La participación en el proyecto se rige por el [código de conducta](CODE_OF_CONDUCT.md).

## Licencia

Al contribuir aceptas que tu aportación se distribuya bajo la licencia del
proyecto, `MIT OR Apache-2.0` ([LICENSE-MIT](LICENSE-MIT),
[LICENSE-APACHE](LICENSE-APACHE)).
