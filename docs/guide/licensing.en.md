# Usage license

🌐 [Español](licensing.md) · **English**

> This page is about the **product usage license** (Free and paid editions). The
> **source code** license is `MIT OR Apache-2.0`: see `LICENSE-MIT` and
> `LICENSE-APACHE` at the repository root.

Nexo works without an account or a connection. Without an imported license, it
runs in the **Free** edition. Paid licenses are signed JSON files that Nexo
verifies on your machine, without calling any server.

## Features and limits

Free retains chat, patches and basic mission reports. With enforcement
(`enforced`), it allows 1 active repository, 1 executing background mission and
3 counted persistent jobs; approval waits count toward the latter limit. Builds
that include the official license public key start in `enforced`;
`NEXO_LICENSE_ENFORCEMENT=0` forces `advisory` mode, in which limits do not block.

Paid editions (Personal, Professional and Enterprise) raise limits such as the
number of active repositories or parallel missions, and enable features such as
cloud profiles or advanced reports.

## See your license

```powershell
nexo license status
```

Also with `/license` in a conversation, in **Account and license** in the Desktop
or with `GET /license/status` on the local API.

## Import a license

1. Install the signature verifier: `pip install -e ".[license]"`.
2. Import the file you received:

   ```powershell
   nexo license import C:\ruta\a\licencia.json
   ```

If the signature is invalid, the license expired or the public key is missing,
Nexo **unlocks nothing** and stays in Free, with a message explaining why. If the
license includes grace days (`offline_grace_days`), an expired subscription stays
active during those days.

## Offline activation

To issue a license bound to an installation, support may ask you for the
activation identifier:

```powershell
nexo license activation
```

It generates a fingerprint (`installation_id_sha256`) of your installation so
support can issue the license bound to it.

## Remove the license

```powershell
nexo license clear CONFIRM-CLEAR-LICENSE
```

The confirmation text prevents accidental deletions. It only deletes the local
license file and goes back to Free.

## Where it is stored

`%LOCALAPPDATA%\Nexo\license.json` on Windows and `$XDG_CONFIG_HOME/nexo/license.json`
on Linux and macOS (change it with `NEXO_LICENSE_FILE`).

**For developers:** the artifact format, the editions and the verification are in
[contracts/license-artifact.en.md](../contracts/license-artifact.en.md).
