"""Bounded local conversion of legacy Office files to inspectable OOXML.

Only the pinned Desktop LibreOffice runtime (or an explicit development
override) is used. Input/output names are generated inside a private temporary
directory, macros are disabled through a fresh profile, and no user pathname is
passed to the converter.
"""

from __future__ import annotations

import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

PINNED_CONVERTER_VERSION = "25.2.7.2"
_RUNTIME_MARKER_NAME = ".nexo-document-converter.json"
_MAX_RUNTIME_MARKER_BYTES = 16 * 1024
_OUTPUT_READ_CHUNK_BYTES = 1024 * 1024
_PROCESS_POLL_SECONDS = 0.2
_PROCESS_TERMINATION_SECONDS = 5
_OUTPUTS = {
    ".doc": (".docx", "Office Open XML Text"),
    ".xls": (".xlsx", "Calc MS Excel 2007 XML"),
    ".ppt": (".pptx", "Impress MS PowerPoint 2007 XML"),
}
_MACRO_SECURITY_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
  </item>
</oor:items>
"""


class DocumentConversionUnavailable(RuntimeError):
    """The local converter is not installed or the legacy family is unknown."""


class DocumentConversionFailed(RuntimeError):
    """The converter failed, timed out, was cancelled, or exceeded a budget."""


@dataclass(frozen=True)
class _PinnedRuntime:
    platform_key: str
    executable_parts: tuple[str, ...]
    archive_sha256: str

    @property
    def executable_name(self) -> str:
        return "/".join(self.executable_parts)


_PINNED_RUNTIMES = {
    "win32-x64": _PinnedRuntime(
        "win32-x64",
        ("program", "soffice.com"),
        "9fdd22f8ea7a92a67de5beaa08588ef6da58c1930ac86fd57c46b0c6d7ca9d34",
    ),
    "linux-x64": _PinnedRuntime(
        "linux-x64",
        ("opt", "libreoffice25.2", "program", "soffice"),
        "3f6a85c57d2d16a222b219b5eb42aacda82fa8ce9590c90e2f9b649c6e3d1581",
    ),
    "darwin-x64": _PinnedRuntime(
        "darwin-x64",
        ("LibreOffice.app", "Contents", "MacOS", "soffice"),
        "add4a02e69273fc4dd634145ca418a2cbc6618cf091aa1b6a26652ea51b0687a",
    ),
    "darwin-arm64": _PinnedRuntime(
        "darwin-arm64",
        ("LibreOffice.app", "Contents", "MacOS", "soffice"),
        "5ef9d90cd03b950f42f836d158ee67162ba51a686a759856207034d2c634b456",
    ),
}


@dataclass(frozen=True)
class ConvertedDocument:
    payload: bytes
    suffix: str
    converter: str = f"libreoffice-{PINNED_CONVERTER_VERSION}"


class LocalDocumentConverter:
    """Run the native headless converter with a per-operation private profile."""

    def __init__(self, executable: Path | None = None) -> None:
        self._explicit_executable = executable

    def convert(
        self,
        payload: bytes,
        *,
        source_suffix: str,
        max_output_bytes: int,
        timeout_seconds: int,
        cancellation: threading.Event | None = None,
    ) -> ConvertedDocument:
        if not isinstance(payload, bytes):
            raise TypeError("El contenido documental debe proporcionarse como bytes.")
        if not isinstance(source_suffix, str):
            raise TypeError("El formato documental debe proporcionarse como texto.")
        normalized_suffix = source_suffix.casefold()
        try:
            output_suffix, output_filter = _OUTPUTS[normalized_suffix]
        except KeyError:
            raise DocumentConversionUnavailable("No hay conversion semantica local para este formato.") from None
        if (
            not isinstance(max_output_bytes, int)
            or isinstance(max_output_bytes, bool)
            or max_output_bytes <= 0
            or not isinstance(timeout_seconds, int)
            or isinstance(timeout_seconds, bool)
            or timeout_seconds <= 0
        ):
            raise ValueError("Los presupuestos del conversor deben ser positivos.")
        if not payload:
            raise DocumentConversionFailed("El documento de origen esta vacio.")
        if cancellation is not None and cancellation.is_set():
            raise DocumentConversionFailed("Conversion documental cancelada.")

        executable = self._resolve_executable()
        try:
            with tempfile.TemporaryDirectory(prefix="nexo-office-convert-") as temporary:
                root = Path(temporary).resolve()
                input_path = root / f"input{normalized_suffix}"
                output_dir = root / "output"
                profile = root / "profile"
                output_dir.mkdir()
                (profile / "user").mkdir(parents=True)
                (profile / "user" / "registrymodifications.xcu").write_text(
                    _MACRO_SECURITY_PROFILE,
                    encoding="utf-8",
                )
                input_path.write_bytes(payload)
                command = [
                    str(executable),
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--nofirststartwizard",
                    "--norestore",
                    "--nolockcheck",
                    f"-env:UserInstallation={profile.as_uri()}",
                    "--convert-to",
                    f"{output_suffix.removeprefix('.')}:{output_filter}",
                    "--outdir",
                    str(output_dir),
                    str(input_path),
                ]
                _run_bounded(
                    command,
                    cwd=root,
                    timeout_seconds=timeout_seconds,
                    cancellation=cancellation,
                )
                converted = _read_bounded_output(
                    output_dir / f"input{output_suffix}",
                    output_dir=output_dir,
                    max_output_bytes=max_output_bytes,
                    cancellation=cancellation,
                )
        except DocumentConversionFailed:
            raise
        except OSError:
            raise DocumentConversionFailed("No se pudo completar la conversion documental local.") from None
        if cancellation is not None and cancellation.is_set():
            raise DocumentConversionFailed("Conversion documental cancelada.")
        return ConvertedDocument(converted, output_suffix)

    def _resolve_executable(self) -> Path:
        if self._explicit_executable is not None:
            return _validated_executable(self._explicit_executable)

        resources = os.environ.get("NEXO_DESKTOP_RESOURCES", "").strip()
        runtime = _current_runtime()
        if not resources or runtime is None:
            raise _converter_unavailable()

        runtime_root = Path(resources).expanduser() / "document-converter"
        if not _runtime_marker_matches(runtime_root, runtime):
            raise _converter_unavailable()
        candidate = runtime_root.joinpath(*runtime.executable_parts)
        return _validated_executable(candidate, runtime_root=runtime_root)


def create_document_converter(manager: object, *, executable: Path | None = None) -> LocalDocumentConverter:
    """Create the converter only after verifying its explicitly installed extra."""
    from nexo.extras.availability import require_extra

    require_extra(manager, "document-conversion")  # type: ignore[arg-type]
    return LocalDocumentConverter(executable)


def _resource_candidates(root: Path) -> tuple[Path, ...]:
    runtime = _current_runtime()
    if runtime is None:
        return ()
    return ((root / "document-converter").joinpath(*runtime.executable_parts),)


def _platform_key(system: str | None = None, machine: str | None = None) -> str:
    raw_system = (system or sys.platform).casefold()
    if raw_system.startswith("win"):
        normalized_system = "win32"
    elif raw_system == "darwin":
        normalized_system = "darwin"
    elif raw_system.startswith("linux"):
        normalized_system = "linux"
    else:
        return ""
    raw_machine = (machine or platform.machine()).casefold().replace("_", "-")
    if raw_machine in {"amd64", "x86-64", "x64"}:
        normalized_machine = "x64"
    elif raw_machine in {"arm64", "aarch64"}:
        normalized_machine = "arm64"
    else:
        normalized_machine = raw_machine
    return f"{normalized_system}-{normalized_machine}"


def _current_runtime() -> _PinnedRuntime | None:
    return _PINNED_RUNTIMES.get(_platform_key())


def _runtime_marker_matches(runtime_root: Path, runtime: _PinnedRuntime) -> bool:
    marker = runtime_root / _RUNTIME_MARKER_NAME
    try:
        if runtime_root.is_symlink() or marker.is_symlink() or not marker.is_file():
            return False
        with marker.open("rb") as handle:
            raw_marker = handle.read(_MAX_RUNTIME_MARKER_BYTES + 1)
        if len(raw_marker) > _MAX_RUNTIME_MARKER_BYTES:
            return False
        payload = json.loads(raw_marker.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    expected = {
        "schema_version": 1,
        "runtime": "LibreOffice",
        "version": PINNED_CONVERTER_VERSION,
        "platform": runtime.platform_key,
        "archive_sha256": runtime.archive_sha256,
        "executable": runtime.executable_name,
    }
    return payload == expected


def _validated_executable(candidate: Path, *, runtime_root: Path | None = None) -> Path:
    try:
        if candidate.is_symlink():
            raise _converter_unavailable()
        resolved = candidate.expanduser().resolve(strict=True)
        if runtime_root is not None:
            resolved_root = runtime_root.resolve(strict=True)
            resolved.relative_to(resolved_root)
        if not resolved.is_file() or resolved.stat().st_size <= 0:
            raise _converter_unavailable()
        if os.name != "nt" and not os.access(resolved, os.X_OK):
            raise _converter_unavailable()
    except DocumentConversionUnavailable:
        raise
    except (OSError, RuntimeError, ValueError):
        raise _converter_unavailable() from None
    return resolved


def _converter_unavailable() -> DocumentConversionUnavailable:
    return DocumentConversionUnavailable("El conversor documental local fijado no esta disponible en este paquete.")


def _read_bounded_output(
    output: Path,
    *,
    output_dir: Path,
    max_output_bytes: int,
    cancellation: threading.Event | None,
) -> bytes:
    if cancellation is not None and cancellation.is_set():
        raise DocumentConversionFailed("Conversion documental cancelada.")
    try:
        if output.is_symlink() or not output.is_file():
            raise DocumentConversionFailed("El conversor no produjo un documento OOXML.")
        resolved = output.resolve(strict=True)
        if resolved.parent != output_dir.resolve(strict=True):
            raise DocumentConversionFailed("El conversor produjo una salida fuera del directorio privado.")
        chunks: list[bytes] = []
        total = 0
        with resolved.open("rb") as handle:
            while total <= max_output_bytes:
                if cancellation is not None and cancellation.is_set():
                    raise DocumentConversionFailed("Conversion documental cancelada.")
                chunk = handle.read(min(_OUTPUT_READ_CHUNK_BYTES, max_output_bytes + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
    except DocumentConversionFailed:
        raise
    except OSError:
        raise DocumentConversionFailed("No se pudo leer la salida documental convertida.") from None
    if total <= 0 or total > max_output_bytes:
        raise DocumentConversionFailed("La salida del conversor excedio el presupuesto seguro.")
    return b"".join(chunks)


def _run_bounded(
    command: list[str],
    *,
    cwd: Path,
    timeout_seconds: int,
    cancellation: threading.Event | None,
) -> None:
    creationflags = 0
    start_new_session = False
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        start_new_session = True
    environment = dict(os.environ)
    environment.update(
        {
            "SAL_DISABLE_OPENCL": "1",
            "SAL_DISABLEGL": "1",
            "SAL_USE_VCLPLUGIN": "svp",
        }
    )
    try:
        process = subprocess.Popen(  # noqa: S603 - fixed executable and generated private paths
            command,
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )
    except OSError:
        raise DocumentConversionUnavailable("No se pudo iniciar el conversor documental local.") from None

    deadline = time.monotonic() + timeout_seconds
    return_code: int | None = None
    try:
        while True:
            if cancellation is not None and cancellation.is_set():
                raise DocumentConversionFailed("Conversion documental cancelada.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DocumentConversionFailed("La conversion documental agoto su tiempo limite.")
            try:
                return_code = process.wait(timeout=min(_PROCESS_POLL_SECONDS, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                raise DocumentConversionFailed("El conversor documental fallo durante su ejecucion.") from None
    finally:
        _terminate_process_tree(process)
    if return_code != 0:
        raise DocumentConversionFailed(f"El conversor documental termino con codigo {return_code}.")


def _terminate_process_tree(process: subprocess.Popen[bytes]) -> None:
    try:
        if process.poll() is not None:
            return
    except OSError:
        return
    if os.name == "nt":
        try:
            subprocess.run(  # noqa: S603 - exact PID of the process created above
                ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=_PROCESS_TERMINATION_SECONDS,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        if process.poll() is None:
            process.kill()
    except OSError:
        pass
    try:
        process.wait(timeout=_PROCESS_TERMINATION_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        pass
