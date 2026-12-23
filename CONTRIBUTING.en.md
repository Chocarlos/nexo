# Contributing to Nexo

🌐 [Español](CONTRIBUTING.md) · **English**

Thank you for your interest. This guide summarizes how to set up the environment,
validate a change and maintain the documentation.

## Development environment

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]" -c constraints-ci.txt
```

`constraints-ci.txt` pins the same ruff, mypy, pyright, pytest, coverage and build
versions as CI. Without it you may get results that differ from the gate.

For the Desktop, also: `cd desktop && npm ci` with Node.js 24, matching CI.

## Validating a change

Impact-based validation policy (AGENTS.md, 2026-10-24): fast, scoped checks by
default; the comprehensive gate is reserved for the close-out of large plans.

| When | Command |
|---|---|
| While iterating | `python -m pytest <tests> -q` |
| Before closing (default) | focused impact checks: pytest + `ruff check` + `mypy` + `python scripts/check_architecture.py` |
| Only large-plan close-outs or very important changes | `python scripts/test_phases.py full` |
| Desktop | `cd desktop && npm run typecheck && npm test && npm run build` |

The comprehensive gate is the CI equivalent: compileall, Ruff, mypy, Pyright
with its baseline, the architecture gate, pytest with branch coverage, critical
coverage, the package build and `git diff --check`. Do not run it routinely for
each task or wave. Details in [docs/testing.en.md](docs/testing.en.md).

## Code rules

- **Threads, never asyncio** in the runtime.
- Text shown by the Python runtime is **Spanish without accents**.
- Do not grow the hotspots or introduce import cycles:
  [docs/contracts/architecture-baseline.en.md](docs/contracts/architecture-baseline.en.md).
- New public commands are registered in `nexo/command_catalog.py` and
  `nexo/commands/builtin.py`.
- No silent failures, and no excluding code from coverage to "pass".
- A feature is not done until it has documentation, backend, caller, user surface
  (CLI/HTTP/UI) and a test that covers it.

## Documentation

The documentation has **two faces** and **two languages**.

- **Friendly face:** `README.md` and `docs/guide/`. Short sentences, numbered
  steps, no internal jargon, and "learn more" links to the reference.
- **Technical face:** the rest of `docs/`, `docs/contracts/`, `desktop/README.md`
  and `integrations/`. Complete and precise.
- **Two languages:** each `X.md` document (Spanish, the reference version) has its
  `X.en.md` pair (English) in the same folder, with the language switcher at the
  top. If you change one, **update the other in the same change**. Pairs must have
  the same headings and code blocks; a test checks this.
- Links in an English document point to the `.en.md` versions when they exist.
- **Dated figures:** test results, coverage and versions only appear in
  [docs/project-status.en.md](docs/project-status.en.md), with date and commit.
- **Honest claims:** do not claim capabilities that are not backed by the runtime
  or a contract. If something is missing, say so.
- **No internal material:** no people's names, personal paths, task or session
  IDs, and no links to internal material: it is not part of the public export.
- Some sentences and table rows are checked by tests (for example the routes in
  `docs/contracts/local-http.md` or the commands in the README). If a test fails
  after editing a document, adjust the text, not the test.
- In Spanish documents use full Spanish orthography, with accents.
- No trailing whitespace (the gate runs `git diff --check`).

Spanish → English glossary: misión → *mission*, aprobación → *approval*, modo de
permisos → *permission mode*, carpeta de trabajo → *working folder*, proyecto →
*project*, Bandeja de aprobaciones → *Approvals inbox*, esfuerzo → *effort*.

### Screenshots

The screenshots in `docs/assets/screenshots/` are generated from the Desktop's
sample-data harness; regenerate them when the interface changes:

```powershell
cd desktop
node scripts/capture-doc-screenshots.mjs
```

## Commits and pull requests

- Small, focused commits: a refactor and a feature do not go together.
- Messages in Spanish with a type prefix (`fix:`, `feat:`, `docs:`, `test:`,
  `chore:`, `refactor:`).
- Include the tests in the same change and describe in the PR how you validated it.

## Security and participation

Report vulnerabilities through the private channel in [SECURITY.en.md](SECURITY.en.md).
Participation in the project follows the [code of conduct](CODE_OF_CONDUCT.en.md).

## License

By contributing you agree that your contribution is distributed under the
project's license, `MIT OR Apache-2.0` ([LICENSE-MIT](LICENSE-MIT),
[LICENSE-APACHE](LICENSE-APACHE)).
