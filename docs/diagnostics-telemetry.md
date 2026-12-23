# Diagnosticos tecnicos locales

🌐 **Español** · [English](diagnostics-telemetry.en.md)

Nexo no envia telemetria por defecto. La variable `NEXO_DIAGNOSTICS_ENABLED=1`
activa un export local opt-in en
`.nexo_data/diagnostics/events.jsonl`.

El contrato solo admite eventos tecnicos acotados y campos allowlisted: estado
de disponibilidad, contadores, plataforma y version mayor. Nunca se guardan
prompts, respuestas, contenido de archivos, rutas, nombres de repositorios,
parches, secretos, tokens ni logs crudos. El modulo no contiene cliente de red;
si en el futuro se agrega transporte remoto debe existir un contrato separado,
consentimiento explicito y una prueba de no-egress con la variable desactivada.

El archivo se escribe de forma atomica. Si el proceso no puede crear el
directorio local, la diagnostica sigue siendo util y el evento se descarta sin
interrumpir el runtime.
