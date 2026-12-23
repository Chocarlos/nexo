# Update contract

🌐 [Español](update-contract.md) · **English**

`nexo update check` and `nexo update apply` work on a local ZIP and an external
JSON manifest. The manifest contains the product, the semver version, platforms,
architecture, channel and `archive_sha256`; the checksum does not live inside the
ZIP to avoid a circular verification.

The `stable` channel requires an Ed25519 signature verifiable with the public keys
configured by the license contract. Unsigned packages can only be `experimental`,
require `--allow-unsigned` and also `NEXO_EXPERIMENTAL_UNSIGNED_UPDATES=1`. There
is no implicit network download.

Applying extracts only `payload/`, rejects unsafe paths and performs a
transactional swap that keeps a local rollback. A rollback downloads or publishes
nothing. Always specify `--install-root APP`: the CLI currently uses the working
directory when omitted.

Example of the manual flow:

```text
nexo update check --archive nexo.zip --manifest release.json --json
nexo update apply --archive nexo.zip --manifest release.json --install-root APP
nexo update rollback 1.2.0 --install-root APP
```
