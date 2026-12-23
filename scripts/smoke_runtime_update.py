"""E2E del canal de actualizacion del runtime (`nexo update`) sobre un wheel real.

Escenario QA local, sin red y sin tocar la instalacion del usuario:

1. Construye (o acepta) el wheel del runtime y lo instala en un venv limpio.
2. Prepara un ``install_root`` QA con el runtime actual y datos hermanos sembrados.
3. ``nexo update check`` verifica el release ZIP experimental (sin firma, opt-in).
4. ``apply`` sin opt-in es rechazado; ``apply`` con ``NEXO_EXPERIMENTAL_UNSIGNED_UPDATES``
   instala la version nueva dejando backup y registro de rollback.
5. ``nexo update rollback`` en un proceso nuevo (tras "reiniciar") restaura la
   version anterior byte a byte y no toca los datos hermanos.
6. Fallos controlados: archivo alterado (sha256), version no mas nueva, producto
   ajeno; cada rechazo deja el install_root intacto.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path

RELEASE_VERSION = "9.9.9"
PRODUCT = "nexo-agent"
UNSIGNED_OPT_IN_ENV = "NEXO_EXPERIMENTAL_UNSIGNED_UPDATES"
SEEDED_DATA_FILES = {
    "projects/demo/project.json": b'{"project": "demo"}\n',
    "projects/demo/blob.bin": bytes(range(256)) * 4,
}


class SmokeError(RuntimeError):
    """Raised when the runtime update smoke cannot complete a required step."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_tree(root: Path) -> dict[str, str]:
    if not root.is_dir():
        return {}
    return {
        path.relative_to(root).as_posix(): _sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _assert_equal_trees(before: dict[str, str], after: dict[str, str], *, label: str) -> None:
    if before != after:
        missing = sorted(set(before) - set(after))
        changed = sorted(name for name in set(before) & set(after) if before[name] != after[name])
        added = sorted(set(after) - set(before))
        raise SmokeError(f"{label}: arbol cambiado (perdidos={missing}, modificados={changed}, nuevos={added})")


def _run(command: list[str], *, timeout: int, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(command, check=False, capture_output=True, text=True, timeout=timeout, env=env)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()[:2000]
        raise SmokeError(f"comando fallo ({completed.returncode}): {' '.join(command)}\n{detail}")
    return completed


def _expect_failure(command: list[str], *, timeout: int, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(command, check=False, capture_output=True, text=True, timeout=timeout, env=env)
    if completed.returncode == 0:
        raise SmokeError(f"comando que debia fallar termino en 0: {' '.join(command)}")
    raw = completed.stderr or completed.stdout or ""
    if not isinstance(raw, str):
        raw = raw.decode(errors="replace")
    return raw.strip()[:500]


def _build_wheel(out_dir: Path, *, timeout: int) -> Path:
    _run([sys.executable, "-m", "build", "--wheel", "--outdir", str(out_dir)], timeout=timeout)
    wheels = sorted(out_dir.glob("nexo_agent-*.whl"))
    if not wheels:
        raise SmokeError(f"el build no produjo wheel en {out_dir}")
    return wheels[-1]


def _make_venv(root: Path, wheel: Path, *, timeout: int) -> Path:
    venv_dir = root / "venv"
    _run([sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)], timeout=timeout)
    bin_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
    venv_python = bin_dir / ("python.exe" if os.name == "nt" else "python")
    target_site_text = _run(
        [str(venv_python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"], timeout=60
    ).stdout.strip()
    # Dependencias desde el venv de desarrollo: sin red y aislado del site-packages base.
    (Path(target_site_text) / "nexo-update-smoke-dependencies.pth").write_text(
        sysconfig.get_paths()["purelib"] + "\n", encoding="utf-8"
    )
    _run(
        [
            str(venv_python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--force-reinstall",
            "--no-deps",
            str(wheel),
        ],
        timeout=timeout,
    )
    nexo = bin_dir / ("nexo.exe" if os.name == "nt" else "nexo")
    if not nexo.is_file():
        raise SmokeError(f"la instalacion del wheel no produjo el CLI: {nexo}")
    return nexo


def _wheel_members(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as bundle:
        return [name for name in bundle.namelist() if name.startswith("nexo/") and not name.endswith("/")]


def _seed_install_root(install_root: Path, wheel: Path) -> None:
    """El runtime "instalado" actual es el contenido del wheel recien construido."""

    install_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel) as bundle:
        for name in _wheel_members(wheel):
            target = install_root / Path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bundle.read(name))


def _craft_release(dest_dir: Path, wheel: Path, *, version: str, product: str = PRODUCT) -> tuple[Path, Path]:
    """ZIP experimental con payload/nexo del runtime real + un marcador QA visible."""

    payload_dir = dest_dir / "release-payload"
    if payload_dir.exists():
        shutil.rmtree(payload_dir)
    payload_dir.mkdir(parents=True)
    with zipfile.ZipFile(wheel) as bundle:
        for name in _wheel_members(wheel):
            target = payload_dir / "payload" / Path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bundle.read(name))
    marker = payload_dir / "payload" / "nexo" / f"_qa_update_marker_{version}.txt"
    marker.write_text(f"qa runtime update {version}\n", encoding="utf-8")
    archive_path = dest_dir / f"nexo-agent-{version}.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted((payload_dir / "payload").rglob("*")):
            if path.is_file():
                bundle.write(path, path.relative_to(payload_dir).as_posix())
    manifest = {
        "product": product,
        "version": version,
        "channel": "experimental",
        "archive_sha256": _sha256_file(archive_path),
        "platforms": ["windows" if os.name == "nt" else "linux"],
        "architectures": ["x64"],
        "signed": False,
    }
    manifest_path = dest_dir / f"nexo-agent-{version}.manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return archive_path, manifest_path


def _tamper_archive(source: Path, target: Path) -> None:
    payload = bytearray(source.read_bytes())
    payload[len(payload) // 2] ^= 0xFF
    target.write_bytes(bytes(payload))


def _update_command(nexo: Path, action: str, *extra: str, install_root: Path) -> list[str]:
    return [str(nexo), "update", action, *extra, f"--install-root={install_root}"]


def _pipx_env(temp_root: Path) -> dict[str, str]:
    """Entorno con pipx aislado: nada en ~/.local/pipx del usuario."""

    env = os.environ.copy()
    env.pop("PYTHONUTF8", None)
    env.pop("PYTHONIOENCODING", None)
    env["PIPX_HOME"] = str(temp_root / "pipx-home")
    env["PIPX_BIN_DIR"] = str(temp_root / "pipx-bin")
    return env


def _pipx_install(temp_root: Path, wheel: Path, *, timeout: int) -> Path:
    """Instala el wheel via pipx real (deps desde PyPI; requiere red) y devuelve el CLI."""

    driver = temp_root / "driver-venv"
    _run([sys.executable, "-m", "venv", str(driver)], timeout=timeout)
    driver_bin = driver / ("Scripts" if os.name == "nt" else "bin")
    driver_python = driver_bin / ("python.exe" if os.name == "nt" else "python")
    _run(
        [str(driver_python), "-m", "pip", "install", "--disable-pip-version-check", "-q", "pipx"],
        timeout=timeout,
    )
    env = _pipx_env(temp_root)
    _run([str(driver_python), "-m", "pipx", "install", str(wheel)], timeout=timeout, env=env)
    nexo = temp_root / "pipx-bin" / ("nexo.exe" if os.name == "nt" else "nexo")
    if not nexo.is_file():
        raise SmokeError(f"pipx no produjo el CLI: {nexo}")
    version = _run([str(nexo), "--version"], timeout=timeout, env=env).stdout.strip()
    if "nexo-agent" not in version:
        raise SmokeError(f"CLI de pipx no reporta el producto: {version}")
    return nexo


def run_smoke(wheel: Path | None, *, timeout: int, with_pipx: bool = False) -> dict[str, str]:
    temp_root = Path(tempfile.mkdtemp(prefix="nexo-runtime-update-smoke-"))
    summary: dict[str, str] = {}
    try:
        print("[1/7] preparando wheel y venv limpio")
        wheel = wheel or _build_wheel(temp_root / "dist", timeout=timeout)
        summary["wheel"] = wheel.name
        summary["wheel_sha256"] = _sha256_file(wheel)
        nexo = _make_venv(temp_root, wheel, timeout=timeout)
        version_out = _run([str(nexo), "--version"], timeout=timeout).stdout.strip()
        print(f"  CLI instalado: {version_out.splitlines()[0]}")

        qa_root = temp_root / "qa"
        install_root = qa_root / "runtime"
        data_root = qa_root / "datos"
        _seed_install_root(install_root, wheel)
        for relative, payload in SEEDED_DATA_FILES.items():
            target = data_root / Path(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
        original_tree = _hash_tree(install_root)
        original_data = _hash_tree(data_root)
        summary["install_files"] = str(len(original_tree))

        print(f"[2/7] craft del release experimental {RELEASE_VERSION}")
        archive, manifest = _craft_release(temp_root, wheel, version=RELEASE_VERSION)
        summary["release_sha256"] = _sha256_file(archive)

        print("[3/7] check del release (proceso nuevo)")
        check = _run(
            _update_command(nexo, "check", f"--archive={archive}", f"--manifest={manifest}", install_root=install_root)
            + ["--json"],
            timeout=timeout,
        )
        payload = json.loads(check.stdout)
        if payload.get("status") != "verified" or payload.get("signature_status") != "unsigned-experimental":
            raise SmokeError(f"check inesperado: {payload!r}")
        if payload.get("version") != RELEASE_VERSION:
            raise SmokeError(f"version del check {payload.get('version')} != {RELEASE_VERSION}")

        print("[4/7] apply sin opt-in experimental debe ser rechazado")
        denial = _expect_failure(
            _update_command(nexo, "apply", f"--archive={archive}", f"--manifest={manifest}", "--allow-unsigned", install_root=install_root)
            + ["--json"],
            timeout=timeout,
        )
        if "opt-in experimental" not in denial:
            raise SmokeError(f"motivo de rechazo inesperado: {denial}")
        _assert_equal_trees(original_tree, _hash_tree(install_root), label="install tras rechazo sin opt-in")

        print("[5/7] apply con opt-in instala y registra rollback")
        env = os.environ.copy()
        env[UNSIGNED_OPT_IN_ENV] = "1"
        applied = _run(
            _update_command(nexo, "apply", f"--archive={archive}", f"--manifest={manifest}", "--allow-unsigned", install_root=install_root)
            + ["--json"],
            timeout=timeout,
            env=env,
        )
        if json.loads(applied.stdout).get("status") != "applied":
            raise SmokeError(f"apply no reporto applied: {applied.stdout}")
        marker = install_root / "nexo" / f"_qa_update_marker_{RELEASE_VERSION}.txt"
        if not marker.is_file():
            raise SmokeError("el payload nuevo no quedo instalado")
        rollback_manifest = qa_root / ".nexo-rollback" / "rollback.json"
        entries = json.loads(rollback_manifest.read_text(encoding="utf-8"))["entries"]
        if not any(item.get("to") == RELEASE_VERSION for item in entries):
            raise SmokeError(f"rollback.json sin entrada para {RELEASE_VERSION}: {entries}")
        _assert_equal_trees(original_data, _hash_tree(data_root), label="datos tras apply")

        print("[6/7] rollback en proceso nuevo (tras reinicio) restaura byte a byte")
        _run(_update_command(nexo, "rollback", RELEASE_VERSION, install_root=install_root) + ["--json"], timeout=timeout)
        _assert_equal_trees(original_tree, _hash_tree(install_root), label="install tras rollback")
        _assert_equal_trees(original_data, _hash_tree(data_root), label="datos tras rollback")
        entries = json.loads(rollback_manifest.read_text(encoding="utf-8"))["entries"]
        if any(item.get("to") == RELEASE_VERSION for item in entries):
            raise SmokeError("rollback.json conservo la entrada consumida")

        print("[7/7] fallos controlados: sha alterado, version no mas nueva, producto ajeno")
        tampered = temp_root / "tampered.zip"
        _tamper_archive(archive, tampered)
        _expect_failure(
            _update_command(nexo, "check", f"--archive={tampered}", f"--manifest={manifest}", install_root=install_root)
            + ["--json"],
            timeout=timeout,
        )
        old_archive, old_manifest = _craft_release(temp_root / "old-release", wheel, version="0.0.1")
        _expect_failure(
            _update_command(nexo, "check", f"--archive={old_archive}", f"--manifest={old_manifest}", install_root=install_root)
            + ["--json"],
            timeout=timeout,
        )
        other_archive, other_manifest = _craft_release(temp_root / "other-release", wheel, version="9.9.10", product="otro-producto")
        _expect_failure(
            _update_command(nexo, "check", f"--archive={other_archive}", f"--manifest={other_manifest}", install_root=install_root)
            + ["--json"],
            timeout=timeout,
        )
        _assert_equal_trees(original_tree, _hash_tree(install_root), label="install tras fallos controlados")
        print("  los tres rechazos dejaron el runtime intacto: OK")

        if with_pipx:
            print("[pipx] instalacion real via pipx aislado (deps desde PyPI)")
            pipx_nexo = _pipx_install(temp_root, wheel, timeout=timeout)
            doctor = _run([str(pipx_nexo), "doctor"], timeout=timeout, env=_pipx_env(temp_root))
            if "Resultado: OK" not in doctor.stdout:
                raise SmokeError(f"doctor desde pipx no termino OK:\n{doctor.stdout[-1500:]}")
            print("  pipx: nexo --version y doctor OK")

        for key in sorted(summary):
            print(f"  {key}: {summary[key]}")
        return summary
    finally:
        if not os.environ.get("NEXO_RUNTIME_UPDATE_SMOKE_KEEP_TEMP"):
            shutil.rmtree(temp_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E2E del canal nexo update sobre wheel instalado en venv limpio.")
    parser.add_argument("--wheel", type=Path, help="Wheel ya construido; por defecto se construye en un temporal.")
    parser.add_argument("--timeout", type=int, default=300, help="Segundos por paso (default 300).")
    parser.add_argument(
        "--with-pipx",
        action="store_true",
        help="Anade instalacion real via pipx aislado (requiere red para pipx y dependencias).",
    )
    parser.add_argument("--keep-temp", action="store_true", help="Conserva el directorio QA temporal al terminar.")
    args = parser.parse_args(argv)
    if args.keep_temp:
        os.environ["NEXO_RUNTIME_UPDATE_SMOKE_KEEP_TEMP"] = "1"
    try:
        run_smoke(args.wheel, timeout=args.timeout, with_pipx=args.with_pipx)
    except (SmokeError, subprocess.TimeoutExpired, OSError, ValueError) as exc:
        print(f"SMOKE_FAILED: {exc}", file=sys.stderr)
        return 2
    print(
        f"SMOKE_OK: nexo update check/apply/rollback + 3 rechazos controlados probados en venv limpio "
        f"({RELEASE_VERSION} aplicada y revertida byte a byte)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
