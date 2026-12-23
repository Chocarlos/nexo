# Contrato de actualizacion

🌐 **Español** · [English](update-contract.en.md)

`nexo update check` y `nexo update apply` trabajan sobre un ZIP local y un
manifiesto JSON externo. El manifiesto contiene producto, version semver,
plataformas, arquitectura, canal y `archive_sha256`; el checksum no vive
dentro del ZIP para evitar una verificacion circular.

El canal `stable` requiere firma Ed25519 verificable con las claves publicas
configuradas por el contrato de licencias. Los paquetes sin firma solo pueden
ser `experimental`, requieren `--allow-unsigned` y ademas
`NEXO_EXPERIMENTAL_UNSIGNED_UPDATES=1`. No existe descarga de red implícita.

La aplicacion extrae solamente `payload/`, rechaza rutas inseguras y hace un
intercambio transaccional conservando un rollback local. Un rollback no
descarga ni publica nada. Especifica siempre `--install-root APP`: actualmente el CLI
utiliza el directorio de trabajo si se omite.

Ejemplo de flujo manual:

```text
nexo update check --archive nexo.zip --manifest release.json --json
nexo update apply --archive nexo.zip --manifest release.json --install-root APP
nexo update rollback 1.2.0 --install-root APP
```
