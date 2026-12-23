# Console web y API local

🌐 **Español** · [English](console.en.md)

Además de la terminal y el Desktop, Nexo puede servir una **Console web** en tu
propio equipo para seguir y operar misiones desde el navegador, y una **API HTTP
local** para integrarlo con otras herramientas. Ambas escuchan solo en
`127.0.0.1` y exigen un token.

## 1. Arrancar el modo daemon con HTTP

```powershell
nexo run --daemon --http-port 7654
```

- `--daemon` hace que el runtime avance las misiones en segundo plano
  (`--tick-interval N` cambia el intervalo; por defecto 30 s).
- `--http-port` levanta la API en `127.0.0.1:<puerto>`. Sin esa opción no se abre
  ningún puerto.

Al arrancar verás algo así:

```text
Nexo: HTTP API escuchando en 127.0.0.1:7654.
Nexo: Console web en http://127.0.0.1:7654/console (dashboard read-only en /dashboard).
Nexo: token de sesion HTTP (cabecera 'Authorization: Bearer <token>' o 'X-Nexo-Token'):
  <token>
```

El token cambia en cada arranque. Para fijar uno estable, define la variable
`NEXO_HTTP_TOKEN` antes de arrancar.

## 2. Abrir la Console

1. Abre `http://127.0.0.1:7654/console` en el navegador.
2. Pega el token que imprimió la terminal. La página lo guarda solo en memoria
   (no en disco ni en cookies) y nunca viene incrustado en el HTML.

Desde la Console puedes:

- ver la salud del runtime, indicadores, la misión activa y los eventos recientes;
- crear misiones, opcionalmente dentro de un worktree gestionado;
- aprobar o rechazar acciones pendientes y ver el diff antes de decidir;
- consultar el catálogo de Skills y el árbol de ejecución de cada misión.

`/dashboard` es una vista de solo lectura, pensada para observar sin operar.

## 3. Usar la API desde scripts

Todas las peticiones llevan el token en `Authorization: Bearer <token>` (o en la
cabecera `X-Nexo-Token`).

```powershell
$h = @{ Authorization = "Bearer <token>" }
Invoke-RestMethod -Uri http://127.0.0.1:7654/status -Headers $h

Invoke-RestMethod -Method Post -Uri http://127.0.0.1:7654/missions -Headers $h `
  -ContentType application/json `
  -Body '{"objective":"Revisa los jobs, corrige lo seguro y deja evidencia","autonomous":true}'
```

```bash
curl -H "Authorization: Bearer <token>" http://127.0.0.1:7654/status
```

Endpoints que más se usan:

| Endpoint | Para qué |
|---|---|
| `GET /health`, `GET /capabilities` | Estado y versión del contrato |
| `GET /status` | Resumen operativo: cola, misión activa, aprobaciones |
| `GET /missions`, `POST /missions` | Listar y crear misiones |
| `GET /approvals`, `POST /approvals/<id>/approve` | Revisar y aprobar |
| `GET /missions/<id>/report` | Reporte de una misión |
| `GET /events?since_id=…` | Eventos, paginados |
| `POST /tick` | Avanzar el runtime un paso (sin daemon) |

La lista completa, los formatos y los códigos de error están en el contrato
[`local-http.md`](../contracts/local-http.md).

## Seguridad

- Solo escucha en loopback (`127.0.0.1`); no acepta conexiones externas.
- Sin token, la respuesta es `401`. El token se compara en tiempo constante y hay
  límite de peticiones.
- La API **no** salta aprobaciones ni la política de riesgo: crear una misión no
  autoriza acciones delicadas, que siguen esperando tu aprobación.
- Las acciones destructivas por HTTP (por ejemplo borrar un worktree) usan una
  concesión de un solo uso, ligada a esa acción exacta y con caducidad.

## Siguiente paso

- [Permisos y seguridad](permissions-and-safety.md)
- [Integraciones con editores](editors.md)
