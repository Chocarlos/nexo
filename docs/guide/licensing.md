# Licencia de uso

🌐 **Español** · [English](licensing.en.md)

> Esta página trata de la **licencia de uso del producto** (ediciones Free y de
> pago). La licencia del **código fuente** es `MIT OR Apache-2.0`: ver
> `LICENSE-MIT` y `LICENSE-APACHE` en la raíz del repositorio.

Nexo funciona sin cuenta ni conexión. Sin licencia importada, opera en la edición
**Free**. Las licencias de pago son archivos JSON firmados que Nexo verifica en tu
equipo, sin llamar a ningún servidor.

## Funciones y límites

Free conserva el chat, los parches y el reporte básico de misión. Con enforcement
(`enforced`), limita a 1 repositorio activo, 1 misión de fondo ejecutándose y
3 jobs persistentes computables; las esperas de aprobación cuentan para este
último límite. Las compilaciones que incluyen la llave pública oficial de licencias
arrancan en `enforced`; `NEXO_LICENSE_ENFORCEMENT=0` fuerza el modo `advisory`, en
el que los límites no bloquean.

Las ediciones de pago (Personal, Professional y Enterprise) amplían límites como
el número de repositorios activos o de misiones en paralelo, y habilitan funciones
como perfiles cloud o reportes avanzados.

## Ver tu licencia

```powershell
nexo license status
```

También con `/license` en una conversación, en **Cuenta y licencia** en el
Desktop o con `GET /license/status` en la API local.

## Importar una licencia

1. Instala el verificador de firmas: `pip install -e ".[license]"`.
2. Importa el archivo que recibiste:

   ```powershell
   nexo license import C:\ruta\a\licencia.json
   ```

Si la firma no es válida, la licencia caducó o falta la llave pública, Nexo **no
desbloquea nada** y sigue en Free, con un mensaje que explica por qué. Si la
licencia incluye días de gracia (`offline_grace_days`), una suscripción vencida
sigue activa durante esos días.

## Activación sin conexión

Para emitir una licencia ligada a una instalación, soporte puede pedirte el
identificador de activación:

```powershell
nexo license activation
```

Genera una huella (`installation_id_sha256`) de tu instalación para que soporte
pueda emitir la licencia ligada a ella.

## Quitar la licencia

```powershell
nexo license clear CONFIRM-CLEAR-LICENSE
```

El texto de confirmación evita borrados accidentales. Borra solo el archivo de
licencia local y vuelve a Free.

## Dónde se guarda

`%LOCALAPPDATA%\Nexo\license.json` en Windows y `$XDG_CONFIG_HOME/nexo/license.json`
en Linux y macOS (cambia con `NEXO_LICENSE_FILE`).

**Para desarrolladores:** el formato del artefacto, las ediciones y la
verificación están en [contracts/license-artifact.md](../contracts/license-artifact.md).
