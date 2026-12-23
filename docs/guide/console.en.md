# Web Console and local API

🌐 [Español](console.md) · **English**

Besides the terminal and the Desktop, Nexo can serve a **web Console** on your
own machine to follow and operate missions from the browser, and a **local HTTP
API** to integrate it with other tools. Both listen only on `127.0.0.1` and
require a token.

## 1. Start daemon mode with HTTP

```powershell
nexo run --daemon --http-port 7654
```

- `--daemon` makes the runtime advance missions in the background
  (`--tick-interval N` changes the interval; 30 s by default).
- `--http-port` starts the API on `127.0.0.1:<port>`. Without that option no port
  is opened.

At startup you will see something like this:

```text
Nexo: HTTP API escuchando en 127.0.0.1:7654.
Nexo: Console web en http://127.0.0.1:7654/console (dashboard read-only en /dashboard).
Nexo: token de sesion HTTP (cabecera 'Authorization: Bearer <token>' o 'X-Nexo-Token'):
  <token>
```

The token changes on every start. To pin a stable one, set the `NEXO_HTTP_TOKEN`
variable before starting.

## 2. Open the Console

1. Open `http://127.0.0.1:7654/console` in the browser.
2. Paste the token the terminal printed. The page keeps it in memory only (not on
   disk or in cookies) and it is never embedded in the HTML.

From the Console you can:

- see the runtime health, indicators, the active mission and recent events;
- create missions, optionally inside a managed worktree;
- approve or reject pending actions and see the diff before deciding;
- browse the Skills catalog and each mission's execution tree.

`/dashboard` is a read-only view, meant for observing without operating.

## 3. Use the API from scripts

Every request carries the token in `Authorization: Bearer <token>` (or in the
`X-Nexo-Token` header).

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

Most used endpoints:

| Endpoint | What for |
|---|---|
| `GET /health`, `GET /capabilities` | Status and contract version |
| `GET /status` | Operational summary: queue, active mission, approvals |
| `GET /missions`, `POST /missions` | List and create missions |
| `GET /approvals`, `POST /approvals/<id>/approve` | Review and approve |
| `GET /missions/<id>/report` | A mission's report |
| `GET /events?since_id=…` | Events, paginated |
| `POST /tick` | Advance the runtime one step (without the daemon) |

The full list, the formats and the error codes are in the
[`local-http.en.md`](../contracts/local-http.en.md) contract.

## Security

- It only listens on loopback (`127.0.0.1`); it does not accept external
  connections.
- Without a token, the answer is `401`. The token is compared in constant time
  and there is a request rate limit.
- The API does **not** skip approvals or the risk policy: creating a mission does
  not authorize sensitive actions, which keep waiting for your approval.
- Destructive actions over HTTP (for example removing a worktree) use a
  single-use grant, bound to that exact action and with an expiry.

## Next step

- [Permissions and safety](permissions-and-safety.en.md)
- [Editor integrations](editors.en.md)
