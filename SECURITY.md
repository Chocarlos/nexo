# Seguridad

🌐 **Español** · [English](SECURITY.en.md)

## Reportar una vulnerabilidad

Envía el reporte de forma privada a [dil343766@gmail.com](mailto:dil343766@gmail.com),
con el asunto «Nexo: seguridad». Evita publicar detalles explotables en issues,
pull requests o comentarios públicos mientras se evalúa el problema.

Incluye la versión o commit, sistema operativo, pasos mínimos de reproducción,
comportamiento observado e impacto esperado. Usa datos de prueba; elimina tokens,
credenciales, información personal y contenido privado del repositorio de los logs.
No envíes claves privadas ni bases de datos completas.

El responsable del proyecto evaluará el reporte, podrá pedir información adicional
y coordinará la corrección y la divulgación con quien lo haya reportado. Los
reportes de seguridad se gestionan por este correo; no se presupone que otro
servicio de reportes privados esté habilitado.

## Alcance y versiones

Nexo está en preparación para su primera publicación. No hay todavía una política
de mantenimiento de versiones estables ni una garantía de disponibilidad general.
Indica siempre el commit o artefacto afectado para que el hallazgo pueda comprobarse.
Consulta el [estado del proyecto](docs/project-status.md) para conocer la evidencia
vigente y sus límites.

Son relevantes, entre otros, los escapes de las fronteras del workspace, las
acciones sin aprobación, la exposición de credenciales, el egress cloud no
consentido y los fallos de verificación de actualizaciones. El comportamiento
esperado se explica en el [modelo de seguridad](docs/security-model.md).

## Otros problemas

Los errores funcionales sin información sensible pueden comunicarse con la
plantilla de bug del repositorio. Para incidentes de conducta, consulta el
[código de conducta](CODE_OF_CONDUCT.md).
