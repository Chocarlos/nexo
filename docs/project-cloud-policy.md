# Politica cloud por proyecto

🌐 **Español** · [English](project-cloud-policy.en.md)

El engine consulta la politica del proyecto activo antes de seleccionar cloud,
antes de enviar una llamada (incluso aprobada) y antes de cada healthcheck cloud.
El proyecto solo puede restringir: sin politica guardada (o sin proyecto abierto)
se hereda la configuracion global. Una politica deshabilitada, con consentimiento
obsoleto o ilegible bloquea cloud. Una politica habilitada nunca
relaja `NEXO_ALLOW_CLOUD_FALLBACK=0` ni `NEXO_MODEL_PRIVACY_MODE=privacy_strict`.
Se conserva ademas la aprobacion de cada intento segun la politica global.

En Desktop, abre Ajustes > Nube y privacidad desde una conversacion. La seccion
Nube por proyecto consulta la politica guardada y distingue herencia global,
bloqueo y consentimiento pendiente de renovar. Revisar consentimiento muestra
el proyecto y la version vigente antes de permitir nube; Bloquear nube revoca
la politica. Los cambios esperan confirmacion del runtime y no se aceptan
mientras la conversacion trabaja. Hace falta abrir una carpeta como proyecto.
Una version de runtime sin esta capacidad muestra que no esta disponible.

La API HTTP autenticada que gestiona el proyecto ofrece:

- `GET /conversation/cloud-policy`: politica y version de consentimiento vigente.
- `POST /conversation/cloud-policy` con `{"enabled": false}`: revoca el permiso.
- Para habilitar, enviar `enabled: true` y `consent_version` igual a la version
  devuelta por GET, tras mostrarla y obtener el consentimiento del usuario.
  Sin esa version devuelve 409 con `requires_reconsent: true`.

El permiso se guarda en el root privado de ConversationScopeStore bajo
`projects/<project_id>/cloud-policy.json` y se relee en cada gate, sin cache de
consentimiento. Los callers de ModelCaller sin resolver de conversacion aplican
solo la politica global. GET indica `configured`/`inherits_global`.
Un caller con scope propio puede fijar `Settings.project_cloud_data_root`.
