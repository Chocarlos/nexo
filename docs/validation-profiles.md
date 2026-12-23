# Perfiles de validacion

🌐 **Español** · [English](validation-profiles.en.md)

El ciclo de respuesta deriva ValidationProfile de TurnIntent, la ruta y los
artefactos recuperados. ResponseValidator aplica requisitos de patch, estructura
de revision, rutas de evidencia y cobertura de los requisitos tipados. Un requisito
sin cubrir se comunica como `validation_blocked` en el resultado del turno.
Las llamadas directas al validador sin perfil mantienen su politica anterior.

Los jobs admiten `artifacts.validation_profile` con `task_kind` (`answer`, `change`,
`fix`, `review`), `expected_actions` y `artifact_paths` (listas de cadenas).
ObjectiveEvaluator y JobObjectiveEvaluator exigen observaciones de herramientas
exitosas para los requisitos solicitados. Un texto del modelo o unos tests
genericos no suplen una auditoria de seguridad, accesibilidad, rendimiento,
documentacion o plataformas. Un perfil mal formado bloquea el cierre.
Sin perfil se mantiene el comportamiento anterior del evaluador: el runtime no
deriva un perfil a partir de `expected_actions`; solo se aplica el perfil explicito.

Ejemplo: `{"task_kind":"change","expected_actions":["run_tests","audit_security"],
"artifact_paths":["main.rs"]}`. Solicitar un requisito no instala una herramienta
para ejecutarlo: si no existe la herramienta correspondiente, el job queda
incompleto hasta disponer de evidencia verificable.
