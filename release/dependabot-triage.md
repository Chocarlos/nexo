# Dependabot: propuesta de integraciÃƒÂ³n (25-10-2026)

Base revisada: `pruebas@0c83bea8`. Los 16 PR abiertos se consultaron en GitHub
junto con su diff. Esta propuesta no cierra, mergea ni aprueba PRs y adopta solamente el grupo npm menor y los fixes de seguridad validados. Los nÃƒÂºmeros de versiÃƒÂ³n siguientes identifican candidatos, el estado de cada candidato se distingue abajo. Mantener los locks reservados a Codex durante esta evaluaciÃƒÂ³n.

| PR | Cambio | Grupo / propuesta | EvaluaciÃƒÂ³n |
|---|---|---|---|
| [37](https://github.com/Chocarlos/local-first-dev-agent/pull/37) | pytest 9.0.3 Ã¢â€ â€™ 9.1.1 | Python menor | 51 tests focalizados + 4 subtests verdes en instalaciÃƒÂ³n aislada. No extrapolar a suite completa. |
| [33](https://github.com/Chocarlos/local-first-dev-agent/pull/33) | coverage 7.14.0 Ã¢â€ â€™ 7.16.2 | Python menor | Probar instrumentaciÃƒÂ³n por separado antes de integrar; no actualizar umbrales por el bump. |
| [29](https://github.com/Chocarlos/local-first-dev-agent/pull/29) | testing-library/react 16.3.2 Ã¢â€ â€™ 16.3.3 | npm parches/menores | Candidato conjunto: tipos y build verdes; detalles de regresiÃƒÂ³n abajo. |
| [34](https://github.com/Chocarlos/local-first-dev-agent/pull/34) | react-i18next 17.0.16 Ã¢â€ â€™ 17.0.20 | npm parches/menores | Mismo candidato conjunto; conservar sincronÃƒÂ­a de recursos es/en. |
| [31](https://github.com/Chocarlos/local-first-dev-agent/pull/31) | react-aria-components 1.21.1 Ã¢â€ â€™ 1.22.1 | npm parches/menores | Candidato conjunto; foco, Dialog y Menu incluidos en el subconjunto. |
| [35](https://github.com/Chocarlos/local-first-dev-agent/pull/35) | Ruff 0.15.17 Ã¢â€ â€™ 0.17.1 | Herramientas, separado | `ruff check nexo tests` verde con candidato aislado. Verificar formato y no reformatear renderer ni otros carriles. |
| [27](https://github.com/Chocarlos/local-first-dev-agent/pull/27) | Pyright 1.1.410 Ã¢â€ â€™ 1.1.414 | Herramientas, separado | La baseline detecta 1 diagnÃƒÂ³stico nuevo en mission_catalog: acceso a continuation_jobs desde None. Requiere corregir con dueÃƒÂ±o del bridge; no ampliar baseline para ocultarlo. |
| [36](https://github.com/Chocarlos/local-first-dev-agent/pull/36) | Vite 6.4.5 Ã¢â€ â€™ 8.3.5 | Mayor, diferir | Motor Rolldown y nueva lÃƒÂ­nea de plugins; engines ^20.19 o >=22.12. Requiere migraciÃƒÂ³n y bundle/E2E propios; no simple bump de lock. |
| [38](https://github.com/Chocarlos/local-first-dev-agent/pull/38) | plugin-react 4.7.0 Ã¢â€ â€™ 6.1.2 | Mayor, diferir | Peer `vite:^8.0.0`; no es compatible como actualizaciÃƒÂ³n aislada con Vite6 actual. Evaluar despuÃƒÂ©s de Vite8. |
| [32](https://github.com/Chocarlos/local-first-dev-agent/pull/32) | types/node 20.19.43 Ã¢â€ â€™ 26.6.5 | Mayor, diferir | Arrastra undici-types8; tipos deben coincidir con el mÃƒÂ­nimo Node del main y no habilitar accidentalmente API26 en target20. |
| [30](https://github.com/Chocarlos/local-first-dev-agent/pull/30) | pathspec <1 Ã¢â€ â€™ <2 | Rango mayor, diferir | Cambia contrato gitignore del inventario; requiere sonda de negaciones/directorios/fences. No confundir ampliaciÃƒÂ³n de rango con patch. |
| [28](https://github.com/Chocarlos/local-first-dev-agent/pull/28) | Textual <6 Ã¢â€ â€™ <9 | Rango mayor, diferir | Cruza tres lÃƒÂ­neas mayores de TUI; requiere aceptaciÃƒÂ³n terminal y pruebas de API por versiÃƒÂ³n. No necesario para empaquetar. |
| [40](https://github.com/Chocarlos/local-first-dev-agent/pull/40) | setup-python 5.6 Ã¢â€ â€™ 7.1 | Action mayor, diferir | Migra a ESM y elimina pip-install (no usado aquÃƒÂ­). Inputs actuales aparentan compatibles; ejecuciÃƒÂ³n real del runner pendiente. |
| [23](https://github.com/Chocarlos/local-first-dev-agent/pull/23) | setup-node 4.4 Ã¢â€ â€™ 7.1 | Action mayor, diferir | Migra ESM y cambia cache/runtime. No validar instalaciÃƒÂ³n/cachÃƒÂ© con YAML solamente. |
| [25](https://github.com/Chocarlos/local-first-dev-agent/pull/25) | checkout 4.3 Ã¢â€ â€™ 7.0 | Action mayor, diferir | Revisar credenciales persistidas y runner mÃƒÂ­nimo con la action real; conservar SHA estable mientras Actions no arranque. |
| [24](https://github.com/Chocarlos/local-first-dev-agent/pull/24) | upload-artifact 4.6 Ã¢â€ â€™ 7.0 | Action mayor, diferir | Backend de artefactos/runner no reproducible solo con comando local. Hashes y upload requieren ejecuciÃƒÂ³n remota antes de recomendar cambio. |

## Candidato npm

Copia aislada, nunca `npm install` a travÃƒÂ©s del junction al checkout principal:
`npm install --ignore-scripts --save-exact react-i18next@17.0.20 react-aria-components@1.22.1`
y `npm install --ignore-scripts --save-dev --save-exact @testing-library/react@16.3.3`.
`npm run typecheck` y `npm run build` pasan. BaterÃƒÂ­a shell/design/i18n/Dialog/Menu:
194 passed, 3 failed (197 tests). Fallos: ortografÃƒÂ­a ES en Memoria/Modelos y dos
aperturas sÃƒÂ­ncronas de Modelos diferido. Con lock base, los tres mismos tests fallan (3 failed, 32 passed de 35). Son
defectos previos: el grupo no aÃ±ade fallos en ese subconjunto. Corregir con el
carril propietario antes de integrar.

`npm audit --package-lock-only --json` del candidato informa Electron44, fast-uri3
y undici6/7 vulnerables (dos high, una moderate). No usar `npm audit fix` a ciegas
ni declarar un candidato listo para distribuir con esos avisos sin resolver.
La actualizaciÃƒÂ³n de Electron debe validar de nuevo el paquete nativo, fuses y
smoke. No se han cambiado las dependencias compartidas de otros agentes.

CodeQL usa el modo sin build de Python/TypeScript descrito por su
[documentaciÃƒÂ³n oficial](https://github.com/github/codeql-action/blob/main/README.md).
No corriÃƒÂ³ en remoto: la facturaciÃƒÂ³n bloquea Actions antes del primer paso. Tampoco
se han ejecutado localmente los servicios de checkout/cache/artifact ni un gate
completo; los jobs de fases existentes conservan sus comandos.


## Grupo npm adoptado en esta rama

Tres menores (#29/#31/#34) y fixes dentro de sus rangos: Electron44.9.3,
undici6.29.1 y7.30.1, fast-uri3.1.9. Floor de Electron elevado a44.9.3 para no
reinstalar una versión afectada ignorando el lock. Audit del candidato: **0
advisories**. Typecheck/build verdes; subconjunto main/preload/Dialog/Menu/i18n:
420 tests verdes. El grupo anterior ya había acreditado 194 verdes con los tres
fallos previos documentados. Node_modules compartido no se ha reinstalado.

Ruff0.17.1: check de nexo/tests verde. Pyright1.1.414 se difiere por el diagnóstico
nuevo de bridge. Pytest9.1.1 y coverage7.16.2 se proponen juntos, comprobados en
entorno separado; sus pins y uv.lock no se modifican en esta entrega.
Los mayores npm/Python y las cuatro actions se difieren individualmente según
la tabla. No se cierra ningún PR en GitHub.
