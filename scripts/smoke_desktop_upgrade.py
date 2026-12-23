"""Smoke-test upgrade/rollback de dos instaladores NSIS QA con preservacion de datos.

Escenario (Windows, QA local, perfiles temporales; nunca la instalacion del usuario):

1. Instala el instalador ``--old-installer`` en un directorio temporal y comprueba
   que la app arranca en modo smoke con perfil aislado.
2. Siembra datos de usuario y licencia realistas y registra su hash byte a byte.
3. Ejecuta ``--new-installer`` sobre la misma instalacion (upgrade real) y verifica
   version, arranque y que datos/licencia quedaron identicos byte a byte.
4. Fallo controlado: un instalador corrupto no debe danar la instalacion vigente.
5. Rollback: reinstalar el instalador viejo restaura la version anterior con los
   datos intactos.
6. Desinstalar preserva los datos y la licencia del perfil QA.

Los instaladores QA se construyen con ``scripts/build_desktop_dist.py --unsigned-dev
[--app-version X.Y.Z]``; este smoke no firma ni distribuye nada.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from desktop_installer_registry import product_installations as _uninstall_registry_display_names

APP_EXE_NAME = "Nexo Desktop.exe"
UNINSTALLER_PATTERN = "Uninstall*.exe"
SMOKE_SUCCESS_MARKER = "DESKTOP_SMOKE_OK:"
CREATE_NO_WINDOW_FLAG_NAME = "CREATE_NO_WINDOW"
VERSION_FROM_FILENAME_RE = re.compile(r"-(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)-x64\.exe$")
SEEDED_DATA_FILES = {
    "projects/demo/project.json": b'{"project": "demo", "pinned": true}\n',
    "projects/demo/notes.bin": bytes(range(256)) * 8,
}
SEEDED_LICENSE_FILES = {
    "license.json": (
        b'{"schema": "nexo.license", "version": "1.0", "algorithm": "ed25519", '
        b'"key_id": "qa-smoke", "payload": {"product": "nexo-agent", "edition": "pro"}}\n'
    ),
    "installation.json": b'{"installation_id": "qa-upgrade-smoke", "created_at": "2026-10-22T00:00:00Z"}\n',
}


class SmokeError(RuntimeError):
    """Raised when the upgrade smoke cannot complete a required step."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_tree(root: Path) -> dict[str, str]:
    """Hash sha256 de cada archivo bajo root, indexado por ruta relativa posix."""

    if not root.is_dir():
        return {}
    tree: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            tree[path.relative_to(root).as_posix()] = _sha256_file(path)
    return tree


def _assert_trees_equal(before: dict[str, str], after: dict[str, str], *, label: str) -> None:
    missing = sorted(set(before) - set(after))
    changed = sorted(name for name in set(before) & set(after) if before[name] != after[name])
    added = sorted(set(after) - set(before))
    problems = []
    if missing:
        problems.append(f"archivos eliminados: {missing}")
    if changed:
        problems.append(f"archivos modificados: {changed}")
    if problems:
        raise SmokeError(f"{label}: preservacion byte a byte violada -> " + "; ".join(problems))
    if added:
        print(f"  nota: {label} agrego archivos nuevos (permitido): {added}")


def _assert_no_loss(before: dict[str, str], after: dict[str, str], *, label: str) -> None:
    """Tras arrancar la app solo se exige que no pierda archivos preexistentes.

    La app puede reescribir sus propios logs/estado; eliminar un archivo que
    existia antes es perdida de datos y siempre falla.
    """

    missing = sorted(set(before) - set(after))
    if missing:
        raise SmokeError(f"{label}: archivos preexistentes eliminados: {missing}")


def _exe_product_version(path: Path) -> str:
    """ProductVersion de los recursos de version de un PE (Windows, via ctypes)."""

    size = ctypes.windll.version.GetFileVersionInfoSizeW(str(path), None)
    if size <= 0:
        raise SmokeError(f"sin recursos de version legibles: {path}")
    data = ctypes.create_string_buffer(size)
    if not ctypes.windll.version.GetFileVersionInfoW(str(path), 0, size, data):
        raise SmokeError(f"no se pudo leer la version de: {path}")
    translation_ptr = ctypes.c_void_p()
    length = ctypes.c_uint()
    if not ctypes.windll.version.VerQueryValueW(
        data, "\\VarFileInfo\\Translation", ctypes.byref(translation_ptr), ctypes.byref(length)
    ):
        raise SmokeError(f"sin tabla de traduccion de version: {path}")
    lang_codepage = ctypes.cast(translation_ptr, ctypes.POINTER(ctypes.c_uint16))
    codepage = f"{lang_codepage[0]:04x}{lang_codepage[1]:04x}"
    value = ctypes.c_wchar_p()
    for block in (f"\\StringFileInfo\\{codepage}\\ProductVersion", f"\\StringFileInfo\\{codepage}\\FileVersion"):
        if ctypes.windll.version.VerQueryValueW(data, block, ctypes.byref(value), ctypes.byref(length)):
            return value.value or ""
    raise SmokeError(f"sin ProductVersion/FileVersion en: {path}")


def _version_from_installer_name(path: Path) -> str | None:
    match = VERSION_FROM_FILENAME_RE.search(path.name)
    return match.group(1) if match else None


def _version_matches(installed: str, expected: str) -> bool:
    """Windows rellena ProductVersion con una cuarta componente (0.1.0 -> 0.1.0.0)."""

    expected_parts = expected.strip().split(".")
    return installed.strip().split(".")[: len(expected_parts)] == expected_parts


def _run(command: list[str], *, timeout: int, allow_failure: bool = False) -> subprocess.CompletedProcess[str]:
    creationflags = getattr(subprocess, CREATE_NO_WINDOW_FLAG_NAME, 0)
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=creationflags,
    )
    if completed.returncode != 0 and not allow_failure:
        detail = (completed.stderr or completed.stdout).strip()[:2000]
        raise SmokeError(f"comando fallo ({completed.returncode}): {' '.join(command)}\n{detail}")
    return completed


def _install(installer: Path, install_dir: Path, *, timeout: int) -> None:
    install_dir.parent.mkdir(parents=True, exist_ok=True)
    _run([str(installer), "/S", f"/D={install_dir}"], timeout=timeout)
    app_exe = install_dir / APP_EXE_NAME
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if app_exe.is_file():
            return
        time.sleep(0.25)
    raise SmokeError(f"la instalacion no produjo {app_exe}")


def _launch_smoke(app_exe: Path, *, user_data_dir: Path, license_file: Path, timeout: int) -> None:
    env = os.environ.copy()
    env.update(
        {
            "NEXO_DESKTOP_SMOKE": "1",
            "NEXO_MODEL_PRIVACY_MODE": "local_first",
            "NEXO_ALLOW_CLOUD_FALLBACK": "0",
            "NEXO_ASK_BEFORE_CLOUD": "1",
            "NEXO_LICENSE_FILE": str(license_file),
        }
    )
    creationflags = getattr(subprocess, CREATE_NO_WINDOW_FLAG_NAME, 0)
    try:
        completed = subprocess.run(
            [str(app_exe), f"--user-data-dir={user_data_dir}"],
            cwd=app_exe.parent,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired as exc:
        raise SmokeError(f"la app no completo el smoke en {timeout}s: {app_exe}") from exc
    output = f"{completed.stdout or ''}{completed.stderr or ''}"
    if completed.returncode != 0 or SMOKE_SUCCESS_MARKER not in output:
        detail = output.strip()[:2000]
        raise SmokeError(
            f"la app instalada no probo composicion offline (exit {completed.returncode}): {app_exe}\n{detail}"
        )


def _seed_profile(user_data_dir: Path, license_dir: Path) -> list[str]:
    seeded: list[str] = []
    for relative, payload in SEEDED_DATA_FILES.items():
        target = user_data_dir / Path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        seeded.append(f"data:{relative}")
    for relative, payload in SEEDED_LICENSE_FILES.items():
        target = license_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        seeded.append(f"license:{relative}")
    return seeded


def _seeded_hashes(user_data_dir: Path, license_dir: Path) -> dict[str, str]:
    seeded: dict[str, str] = {}
    for label, root in (("data", user_data_dir), ("license", license_dir)):
        for relative in SEEDED_DATA_FILES if label == "data" else SEEDED_LICENSE_FILES:
            path = root / Path(relative)
            seeded[f"{label}:{relative}"] = _sha256_file(path)
    return seeded


def _assert_seeded_identical(seeded: dict[str, str], *, user_data_dir: Path, license_dir: Path, label: str) -> None:
    current = _seeded_hashes(user_data_dir, license_dir)
    changed = sorted(name for name in seeded if seeded[name] != current.get(name))
    if changed:
        raise SmokeError(f"{label}: datos/licencia sembrados modificados o perdidos: {changed}")


def _uninstall(install_dir: Path, *, timeout: int) -> None:
    uninstallers = sorted(install_dir.glob(UNINSTALLER_PATTERN)) if install_dir.exists() else []
    if not uninstallers:
        raise SmokeError(f"instalacion sin uninstaller detectable en {install_dir}")
    _run([str(uninstallers[0]), "/S"], timeout=timeout)
    app_exe = install_dir / APP_EXE_NAME
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not app_exe.exists():
            return
        time.sleep(0.25)
    raise SmokeError(f"la desinstalacion no retiro {app_exe}")


def _wait_install_dir_cleared(install_dir: Path, *, timeout: float = 90.0) -> tuple[list[str], float]:
    """Espera a que NSIS termine de borrar el arbol y devuelve lo que sobre y cuanto tardo.

    El uninstaller se copia a TEMP y sigue borrando cuando el proceso invocado ya salio: el
    ejecutable desaparece antes que el resto (``resources`` trae miles de archivos del sidecar),
    asi que mirar el directorio en ese instante mide una carrera, no un resto de la instalacion.
    """
    started = time.monotonic()
    while True:
        leftovers = sorted(entry.name for entry in install_dir.iterdir()) if install_dir.exists() else []
        elapsed = time.monotonic() - started
        if not leftovers or elapsed >= timeout:
            return leftovers, elapsed
        time.sleep(0.5)


def _corrupt_installer(source: Path, target: Path) -> None:
    payload = bytearray(source.read_bytes())
    if len(payload) < 1024:
        raise SmokeError("instalador demasiado corto para el fallo controlado")
    for index in range(len(payload) // 3, len(payload) // 3 + 512):
        payload[index] ^= 0xFF
    target.write_bytes(bytes(payload))


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Smoke upgrade/rollback/preservacion de instaladores NSIS QA.")
    parser.add_argument(
        "--old-installer", type=Path, required=True, help="Instalador NSIS de la version anterior (QA)."
    )
    parser.add_argument("--new-installer", type=Path, required=True, help="Instalador NSIS de la version nueva (QA).")
    parser.add_argument(
        "--old-version", help="Version esperada del instalador viejo; por defecto del nombre de archivo."
    )
    parser.add_argument(
        "--new-version", help="Version esperada del instalador nuevo; por defecto del nombre de archivo."
    )
    parser.add_argument("--require-windows", action="store_true", help="Falla si no es Windows en vez de saltar.")
    parser.add_argument(
        "--launch-timeout", type=int, default=180, help="Segundos por arranque de la app (default 180)."
    )
    parser.add_argument("--install-timeout", type=int, default=300, help="Segundos por instalacion (default 300).")
    parser.add_argument("--uninstall-timeout", type=int, default=180, help="Segundos por desinstalacion (default 180).")
    parser.add_argument("--keep-temp", action="store_true", help="Conserva el directorio QA temporal al terminar.")
    return parser.parse_args(argv)


def _resolve_expected_version(explicit: str | None, installer: Path, *, label: str) -> str:
    version = explicit or _version_from_installer_name(installer)
    if not version:
        raise SmokeError(f"no se pudo inferir la version {label} desde {installer.name}; usa --{label}-version")
    return version


def run_smoke(
    old_installer: Path,
    new_installer: Path,
    *,
    old_version: str,
    new_version: str,
    launch_timeout: int,
    install_timeout: int,
    uninstall_timeout: int,
) -> dict[str, str]:
    """Ejecuta el escenario completo y devuelve un resumen con hashes y versiones."""

    for installer, label in ((old_installer, "old"), (new_installer, "new")):
        if not installer.is_file():
            raise SmokeError(f"instalador {label} no encontrado: {installer}")
    registry_before = _uninstall_registry_display_names()
    if registry_before:
        raise SmokeError("QA NSIS requiere un perfil Windows sin Nexo Desktop instalado; usa una cuenta o VM dedicada")
    temp_root = Path(tempfile.mkdtemp(prefix="nexo-desktop-upgrade-smoke-"))
    install_dir = temp_root / "install"
    user_data_dir = temp_root / "profile" / "user-data"
    license_dir = temp_root / "profile" / "license"
    license_file = license_dir / "license.json"
    summary: dict[str, str] = {}
    try:
        print(f"[1/7] instalando version anterior {old_version}: {old_installer.name}")
        _install(old_installer, install_dir, timeout=install_timeout)
        app_exe = install_dir / APP_EXE_NAME
        old_exe_hash = _sha256_file(app_exe)
        installed_old_version = _exe_product_version(app_exe)
        if not _version_matches(installed_old_version, old_version):
            raise SmokeError(f"version instalada {installed_old_version} != esperada {old_version}")
        summary["old_exe_sha256"] = old_exe_hash
        summary["old_version"] = installed_old_version
        install_tree_baseline = _hash_tree(install_dir)
        _launch_smoke(app_exe, user_data_dir=user_data_dir, license_file=license_file, timeout=launch_timeout)
        print("  arranque smoke de la version vieja: OK")

        print("[2/7] sembrando datos y licencia del perfil QA")
        _seed_profile(user_data_dir, license_dir)
        seeded = _seeded_hashes(user_data_dir, license_dir)
        tree_before_upgrade = {"data": _hash_tree(user_data_dir), "license": _hash_tree(license_dir)}

        print(f"[3/7] upgrade real a {new_version}: {new_installer.name}")
        _install(new_installer, install_dir, timeout=install_timeout)
        new_exe_hash = _sha256_file(app_exe)
        installed_new_version = _exe_product_version(app_exe)
        if not _version_matches(installed_new_version, new_version):
            raise SmokeError(f"version tras upgrade {installed_new_version} != esperada {new_version}")
        if new_exe_hash == old_exe_hash:
            raise SmokeError("el upgrade no cambio el ejecutable instalado")
        summary["new_exe_sha256"] = new_exe_hash
        summary["new_version"] = installed_new_version
        _assert_trees_equal(tree_before_upgrade["data"], _hash_tree(user_data_dir), label="datos tras upgrade")
        _assert_trees_equal(tree_before_upgrade["license"], _hash_tree(license_dir), label="licencia tras upgrade")
        install_tree_upgraded = _hash_tree(install_dir)
        _launch_smoke(app_exe, user_data_dir=user_data_dir, license_file=license_file, timeout=launch_timeout)
        _assert_seeded_identical(
            seeded, user_data_dir=user_data_dir, license_dir=license_dir, label="datos tras upgrade+arranque"
        )
        _assert_no_loss(
            tree_before_upgrade["data"], _hash_tree(user_data_dir), label="datos tras arranque de la version nueva"
        )
        print("  upgrade preservo datos/licencia byte a byte y la app nueva arranca: OK")

        print("[4/7] fallo controlado: instalador corrupto no debe danar la instalacion")
        corrupt = temp_root / "corrupt-setup.exe"
        _corrupt_installer(new_installer, corrupt)
        try:
            _run([str(corrupt), "/S", f"/D={install_dir}"], timeout=install_timeout, allow_failure=True)
        except subprocess.TimeoutExpired:
            # Un NSIS corrupto puede quedarse en un MessageBox de error que nunca
            # termina en modo silencioso: el proceso ya fue terminado por el timeout.
            print("  nota: instalador corrupto quedo bloqueado y fue terminado (esperable)")
        _assert_trees_equal(install_tree_upgraded, _hash_tree(install_dir), label="instalacion tras fallo controlado")
        if _sha256_file(app_exe) != new_exe_hash:
            raise SmokeError("el instalador corrupto modifico el ejecutable instalado")
        _assert_seeded_identical(
            seeded, user_data_dir=user_data_dir, license_dir=license_dir, label="datos tras fallo controlado"
        )
        print("  instalacion vigente y datos intactos tras fallo: OK")

        print("[5/7] rollback: reinstalar la version anterior sobre la nueva")
        _install(old_installer, install_dir, timeout=install_timeout)
        if _sha256_file(app_exe) != old_exe_hash:
            raise SmokeError("el rollback no restauro el ejecutable anterior exacto")
        if not _version_matches(_exe_product_version(app_exe), old_version):
            raise SmokeError(f"version tras rollback {_exe_product_version(app_exe)} != {old_version}")
        _assert_trees_equal(install_tree_baseline, _hash_tree(install_dir), label="instalacion tras rollback")
        _assert_seeded_identical(
            seeded, user_data_dir=user_data_dir, license_dir=license_dir, label="datos tras rollback"
        )
        _launch_smoke(app_exe, user_data_dir=user_data_dir, license_file=license_file, timeout=launch_timeout)
        print("  rollback exacto con datos intactos y arranque verificado: OK")

        print("[6/7] desinstalacion preservando datos y licencia del perfil QA")
        _uninstall(install_dir, timeout=uninstall_timeout)
        leftovers, cleanup_seconds = _wait_install_dir_cleared(install_dir)
        if leftovers:
            remaining = sum(1 for path in install_dir.rglob("*") if path.is_file())
            raise SmokeError(
                f"la desinstalacion dejo archivos en {install_dir} tras {cleanup_seconds:.0f} s "
                f"({remaining} archivos; primeras entradas: {leftovers[:10]})"
            )
        print(f"  arbol de instalacion vacio {cleanup_seconds:.1f} s despues de retirar el ejecutable")
        # NSIS: el uninstaller se copia a TEMP y sigue limpiando (incluido el registro)
        # despues de que el proceso invocado termina y los archivos ya no estan.
        deadline = time.monotonic() + 30
        registry_leftovers = _uninstall_registry_display_names() - registry_before
        while registry_leftovers and time.monotonic() < deadline:
            time.sleep(0.5)
            registry_leftovers = _uninstall_registry_display_names() - registry_before
        if registry_leftovers:
            raise SmokeError(f"la desinstalacion dejo claves de registro: {sorted(registry_leftovers)}")
        _assert_seeded_identical(
            seeded, user_data_dir=user_data_dir, license_dir=license_dir, label="datos tras uninstall"
        )
        print("  uninstall retiro la app (archivos y registro) y conservo datos/licencia: OK")

        print("[7/7] resumen")
        for key in sorted(summary):
            print(f"  {key}: {summary[key]}")
        return summary
    finally:
        if temp_root.exists() and not os.environ.get("NEXO_UPGRADE_SMOKE_KEEP_TEMP"):
            shutil.rmtree(temp_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if os.name != "nt":
        print("SMOKE_SKIPPED: upgrade smoke solo corre en Windows")
        return 2 if args.require_windows else 0
    if args.keep_temp:
        os.environ["NEXO_UPGRADE_SMOKE_KEEP_TEMP"] = "1"
    try:
        old_version = _resolve_expected_version(args.old_version, args.old_installer, label="old")
        new_version = _resolve_expected_version(args.new_version, args.new_installer, label="new")
        if old_version == new_version:
            raise SmokeError("los instaladores viejo y nuevo deben tener versiones distintas")
        run_smoke(
            args.old_installer,
            args.new_installer,
            old_version=old_version,
            new_version=new_version,
            launch_timeout=args.launch_timeout,
            install_timeout=args.install_timeout,
            uninstall_timeout=args.uninstall_timeout,
        )
    except (SmokeError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"SMOKE_FAILED: {exc}", file=sys.stderr)
        return 2
    print(
        "SMOKE_OK: upgrade real + fallo controlado + rollback + uninstall con preservacion "
        f"byte a byte de datos/licencia ({old_version} -> {new_version} -> {old_version})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
