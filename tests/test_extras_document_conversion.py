"""Comportamiento del conversor documental local; solo se simula la frontera con soffice."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import types
from pathlib import Path
from typing import Any

import pytest

from nexo.extras import document_conversion as dc
from nexo.extras.document_conversion import (
    ConvertedDocument,
    DocumentConversionFailed,
    DocumentConversionUnavailable,
    LocalDocumentConverter,
)

OOXML_BYTES = b"PK\x03\x04converted"


class FakePopen:
    """Sustituye al proceso soffice: registra la llamada y escribe la salida pedida."""

    instances: list[FakePopen] = []
    produce: bool = True
    returncode: int = 0
    output_bytes: bytes = OOXML_BYTES
    wait_error: BaseException | None = None
    spawn_error: BaseException | None = None
    pid = 4321

    def __init__(self, command: list[str], **kwargs: Any) -> None:
        if FakePopen.spawn_error is not None:
            raise FakePopen.spawn_error
        self.command = command
        self.kwargs = kwargs
        self.input_bytes = Path(command[-1]).read_bytes()
        outdir = Path(command[command.index("--outdir") + 1])
        if FakePopen.produce:
            suffix = "." + command[command.index("--convert-to") + 1].split(":", 1)[0]
            (outdir / f"input{suffix}").write_bytes(FakePopen.output_bytes)
        self.killed = False
        FakePopen.instances.append(self)

    def wait(self, timeout: float | None = None) -> int:
        if FakePopen.wait_error is not None:
            raise FakePopen.wait_error
        return FakePopen.returncode

    def poll(self) -> int | None:
        return FakePopen.returncode

    def kill(self) -> None:
        self.killed = True


@pytest.fixture(autouse=True)
def _reset_fake() -> None:
    FakePopen.instances = []
    FakePopen.produce = True
    FakePopen.returncode = 0
    FakePopen.output_bytes = OOXML_BYTES
    FakePopen.wait_error = None
    FakePopen.spawn_error = None


@pytest.fixture
def popen(monkeypatch: pytest.MonkeyPatch) -> type[FakePopen]:
    monkeypatch.setattr(dc.subprocess, "Popen", FakePopen)
    return FakePopen


@pytest.fixture
def soffice(tmp_path: Path) -> Path:
    executable = tmp_path / "bin" / "soffice"
    executable.parent.mkdir()
    executable.write_bytes(b"binary")
    executable.chmod(0o755)
    return executable


def _fake_os(**overrides: object) -> types.SimpleNamespace:
    return types.SimpleNamespace(**{**vars(os), **overrides})


def _convert(soffice: Path, suffix: str = ".doc", **overrides: Any) -> ConvertedDocument:
    arguments: dict[str, Any] = {
        "source_suffix": suffix,
        "max_output_bytes": 1024,
        "timeout_seconds": 30,
    }
    arguments.update(overrides)
    return LocalDocumentConverter(soffice).convert(b"legacy-bytes", **arguments)


# --- validacion de entrada -------------------------------------------------


def test_rejects_non_bytes_payload_and_non_text_suffix(soffice: Path) -> None:
    converter = LocalDocumentConverter(soffice)
    with pytest.raises(TypeError, match="bytes"):
        converter.convert("texto", source_suffix=".doc", max_output_bytes=10, timeout_seconds=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="texto"):
        converter.convert(b"x", source_suffix=1, max_output_bytes=10, timeout_seconds=1)  # type: ignore[arg-type]


def test_unknown_legacy_family_is_unavailable_not_failed(soffice: Path) -> None:
    with pytest.raises(DocumentConversionUnavailable, match="No hay conversion semantica"):
        _convert(soffice, ".docx")


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_output_bytes": 0},
        {"max_output_bytes": -5},
        {"max_output_bytes": True},
        {"max_output_bytes": 1.5},
        {"timeout_seconds": 0},
        {"timeout_seconds": True},
        {"timeout_seconds": "9"},
    ],
)
def test_budgets_must_be_positive_integers(soffice: Path, overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="presupuestos"):
        _convert(soffice, **overrides)


def test_empty_payload_and_precancelled_event_never_spawn(soffice: Path, popen: type[FakePopen]) -> None:
    converter = LocalDocumentConverter(soffice)
    with pytest.raises(DocumentConversionFailed, match="vacio"):
        converter.convert(b"", source_suffix=".doc", max_output_bytes=10, timeout_seconds=1)
    event = threading.Event()
    event.set()
    with pytest.raises(DocumentConversionFailed, match="cancelada"):
        converter.convert(b"x", source_suffix=".doc", max_output_bytes=10, timeout_seconds=1, cancellation=event)
    assert popen.instances == []


# --- construccion del comando y entorno -----------------------------------


@pytest.mark.parametrize(
    ("source", "target", "filter_name"),
    [
        (".doc", ".docx", "Office Open XML Text"),
        (".XLS", ".xlsx", "Calc MS Excel 2007 XML"),
        (".ppt", ".pptx", "Impress MS PowerPoint 2007 XML"),
    ],
)
def test_command_targets_the_ooxml_family_with_private_paths(
    soffice: Path, popen: type[FakePopen], source: str, target: str, filter_name: str
) -> None:
    result = _convert(soffice, source)
    assert result == ConvertedDocument(OOXML_BYTES, target)
    assert result.converter == f"libreoffice-{dc.PINNED_CONVERTER_VERSION}"

    call = popen.instances[0]
    command = call.command
    assert command[0] == str(soffice.resolve())
    assert command[1:7] == [
        "--headless",
        "--nologo",
        "--nodefault",
        "--nofirststartwizard",
        "--norestore",
        "--nolockcheck",
    ]
    assert command[command.index("--convert-to") + 1] == f"{target.removeprefix('.')}:{filter_name}"
    input_path = Path(command[-1])
    assert input_path.name == f"input{source.casefold()}"
    assert call.input_bytes == b"legacy-bytes"
    assert Path(command[command.index("--outdir") + 1]).parent == input_path.parent
    assert call.kwargs["cwd"] == input_path.parent
    assert call.kwargs["stdin"] is subprocess.DEVNULL
    assert call.kwargs["stdout"] is subprocess.DEVNULL
    assert call.kwargs["stderr"] is subprocess.DEVNULL


def test_environment_forces_software_rendering_and_workspace_is_removed(
    soffice: Path, popen: type[FakePopen], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXO_MARKER_ENV", "kept")
    _convert(soffice)
    env = popen.instances[0].kwargs["env"]
    assert isinstance(env, dict)
    assert env["SAL_DISABLE_OPENCL"] == "1"
    assert env["SAL_DISABLEGL"] == "1"
    assert env["SAL_USE_VCLPLUGIN"] == "svp"
    assert env["NEXO_MARKER_ENV"] == "kept"
    assert not Path(popen.instances[0].command[-1]).parent.exists()


def test_profile_disables_macros_before_launch(soffice: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, str] = {}

    class Recorder(FakePopen):
        def __init__(self, command: list[str], **kwargs: Any) -> None:
            super().__init__(command, **kwargs)
            profile = Path(command[command.index("--outdir") + 1]).parent / "profile" / "user"
            captured["xcu"] = (profile / "registrymodifications.xcu").read_text(encoding="utf-8")
            captured["uri"] = next(part for part in command if part.startswith("-env:UserInstallation="))

    monkeypatch.setattr(dc.subprocess, "Popen", Recorder)
    _convert(soffice)
    assert 'oor:name="MacroSecurityLevel"' in captured["xcu"]
    assert "<value>3</value>" in captured["xcu"]
    assert captured["uri"].startswith("-env:UserInstallation=file:///")


@pytest.mark.skipif(os.name != "nt", reason="flags especificos de Windows")
def test_windows_spawn_uses_no_window_and_new_process_group(soffice: Path, popen: type[FakePopen]) -> None:
    _convert(soffice)
    flags = popen.instances[0].kwargs["creationflags"]
    assert flags & subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    assert flags & subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    assert popen.instances[0].kwargs["start_new_session"] is False


def test_posix_spawn_starts_new_session(soffice: Path, popen: type[FakePopen], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dc, "os", _fake_os(name="posix"))
    _convert(soffice)
    kwargs = popen.instances[0].kwargs
    assert kwargs["start_new_session"] is True
    assert kwargs["creationflags"] == 0


# --- errores del proceso ---------------------------------------------------


def test_spawn_failure_is_reported_as_unavailable(soffice: Path, popen: type[FakePopen]) -> None:
    popen.spawn_error = PermissionError("denied")
    with pytest.raises(DocumentConversionUnavailable, match="No se pudo iniciar"):
        _convert(soffice)


def test_nonzero_exit_code_is_included_in_the_error(soffice: Path, popen: type[FakePopen]) -> None:
    popen.returncode = 81
    with pytest.raises(DocumentConversionFailed, match="codigo 81"):
        _convert(soffice)


def test_wait_oserror_becomes_execution_failure(soffice: Path, popen: type[FakePopen]) -> None:
    popen.wait_error = OSError("broken pipe")
    with pytest.raises(DocumentConversionFailed, match="fallo durante su ejecucion"):
        _convert(soffice)


def test_timeout_kills_the_process_and_reports_deadline(
    soffice: Path, popen: type[FakePopen], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(dc.time, "monotonic", lambda: clock["now"])
    waits: list[float] = []

    def never_finishes(self: FakePopen, timeout: float | None = None) -> int:
        waits.append(timeout or 0)
        clock["now"] += timeout or 0
        raise subprocess.TimeoutExpired("soffice", timeout or 0)

    monkeypatch.setattr(FakePopen, "wait", never_finishes)
    terminated: list[Any] = []
    monkeypatch.setattr(dc, "_terminate_process_tree", terminated.append)
    with pytest.raises(DocumentConversionFailed, match="tiempo limite"):
        _convert(soffice, timeout_seconds=1)
    assert terminated == [popen.instances[0]]
    # El sondeo nunca espera mas de _PROCESS_POLL_SECONDS ni se pasa del limite.
    assert max(waits) <= dc._PROCESS_POLL_SECONDS
    assert sum(waits) == pytest.approx(1.0)


def test_cancellation_during_run_stops_the_wait_loop(
    soffice: Path, popen: type[FakePopen], monkeypatch: pytest.MonkeyPatch
) -> None:
    event = threading.Event()

    def cancelling_wait(self: FakePopen, timeout: float | None = None) -> int:
        event.set()
        raise subprocess.TimeoutExpired("soffice", timeout or 0)

    monkeypatch.setattr(FakePopen, "wait", cancelling_wait)
    terminated: list[Any] = []
    monkeypatch.setattr(dc, "_terminate_process_tree", terminated.append)
    with pytest.raises(DocumentConversionFailed, match="cancelada"):
        _convert(soffice, cancellation=event)
    assert len(terminated) == 1


def test_cancellation_after_successful_run_discards_the_result(
    soffice: Path, popen: type[FakePopen], monkeypatch: pytest.MonkeyPatch
) -> None:
    event = threading.Event()
    original = dc._read_bounded_output

    def read_then_cancel(*args: Any, **kwargs: Any) -> bytes:
        data = original(*args, **kwargs)
        event.set()
        return data

    monkeypatch.setattr(dc, "_read_bounded_output", read_then_cancel)
    with pytest.raises(DocumentConversionFailed, match="cancelada"):
        _convert(soffice, cancellation=event)


def test_oserror_in_workspace_becomes_generic_failure(soffice: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(dc, "_run_bounded", explode)
    with pytest.raises(DocumentConversionFailed, match="No se pudo completar"):
        _convert(soffice)


# --- salida acotada --------------------------------------------------------


def test_missing_output_means_no_ooxml_produced(soffice: Path, popen: type[FakePopen]) -> None:
    popen.produce = False
    with pytest.raises(DocumentConversionFailed, match="no produjo un documento"):
        _convert(soffice)


def test_output_over_budget_is_rejected(soffice: Path, popen: type[FakePopen]) -> None:
    popen.output_bytes = b"x" * 2048
    with pytest.raises(DocumentConversionFailed, match="presupuesto seguro"):
        _convert(soffice, max_output_bytes=1024)


def test_output_exactly_at_budget_is_accepted(soffice: Path, popen: type[FakePopen]) -> None:
    popen.output_bytes = b"y" * 1024
    assert _convert(soffice, max_output_bytes=1024).payload == b"y" * 1024


def test_empty_output_is_rejected(soffice: Path, popen: type[FakePopen]) -> None:
    popen.output_bytes = b""
    with pytest.raises(DocumentConversionFailed, match="presupuesto seguro"):
        _convert(soffice)


def test_read_bounded_output_reads_in_chunks_and_honours_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "input.docx"
    target.write_bytes(b"abcdefghij")
    monkeypatch.setattr(dc, "_OUTPUT_READ_CHUNK_BYTES", 4)
    assert dc._read_bounded_output(target, output_dir=out_dir, max_output_bytes=10, cancellation=None) == b"abcdefghij"

    event = threading.Event()
    event.set()
    with pytest.raises(DocumentConversionFailed, match="cancelada"):
        dc._read_bounded_output(target, output_dir=out_dir, max_output_bytes=10, cancellation=event)

    class MidReadEvent(threading.Event):
        calls = 0

        def is_set(self) -> bool:
            MidReadEvent.calls += 1
            return MidReadEvent.calls > 1

    with pytest.raises(DocumentConversionFailed, match="cancelada"):
        dc._read_bounded_output(target, output_dir=out_dir, max_output_bytes=10, cancellation=MidReadEvent())


def test_output_outside_private_directory_is_rejected(tmp_path: Path) -> None:
    private = tmp_path / "private"
    private.mkdir()
    stray = tmp_path / "stray.docx"
    stray.write_bytes(b"data")
    with pytest.raises(DocumentConversionFailed, match="fuera del directorio privado"):
        dc._read_bounded_output(stray, output_dir=private, max_output_bytes=10, cancellation=None)


def test_unreadable_output_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "input.docx"
    target.write_bytes(b"data")
    real_open = Path.open

    def failing_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == target.resolve():
            raise PermissionError("locked")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)
    with pytest.raises(DocumentConversionFailed, match="No se pudo leer"):
        dc._read_bounded_output(target, output_dir=tmp_path, max_output_bytes=10, cancellation=None)


# --- terminacion del arbol de procesos ------------------------------------


class _Proc:
    pid = 777

    def __init__(self, poll_values: list[int | None], *, wait_error: BaseException | None = None) -> None:
        self._poll = list(poll_values)
        self.killed = False
        self.waited = False
        self._wait_error = wait_error

    def poll(self) -> int | None:
        return self._poll.pop(0) if len(self._poll) > 1 else self._poll[0]

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        if self._wait_error:
            raise self._wait_error
        return 0


def test_terminate_is_a_noop_for_finished_processes() -> None:
    proc = _Proc([0])
    dc._terminate_process_tree(proc)  # type: ignore[arg-type]
    assert not proc.killed and not proc.waited


def test_terminate_on_windows_uses_taskkill_tree_with_exact_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(dc, "os", _fake_os(name="nt"))
    monkeypatch.setattr(dc.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)))
    proc = _Proc([None, None, 0])
    dc._terminate_process_tree(proc)  # type: ignore[arg-type]
    assert calls[0][0] == ["taskkill.exe", "/PID", "777", "/T", "/F"]
    assert calls[0][1]["timeout"] == dc._PROCESS_TERMINATION_SECONDS
    assert calls[0][1]["check"] is False
    assert proc.waited


def test_terminate_on_windows_falls_back_to_kill_if_taskkill_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dc, "os", _fake_os(name="nt"))

    def failing_run(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("taskkill", 5)

    monkeypatch.setattr(dc.subprocess, "run", failing_run)
    proc = _Proc([None], wait_error=subprocess.TimeoutExpired("x", 5))
    dc._terminate_process_tree(proc)  # type: ignore[arg-type]
    assert proc.killed


def test_terminate_on_posix_kills_the_whole_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(dc, "signal", types.SimpleNamespace(SIGKILL=9))
    monkeypatch.setattr(dc, "os", _fake_os(name="posix", killpg=lambda pid, sig: killed.append((pid, sig))))
    proc = _Proc([None, None, 0])
    dc._terminate_process_tree(proc)  # type: ignore[arg-type]
    assert killed == [(777, 9)]
    assert proc.killed


def test_terminate_on_posix_survives_killpg_and_poll_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_group(pid: int, sig: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(dc, "signal", types.SimpleNamespace(SIGKILL=9))
    monkeypatch.setattr(dc, "os", _fake_os(name="posix", killpg=no_group))
    proc = _Proc([None])
    dc._terminate_process_tree(proc)  # type: ignore[arg-type]
    assert proc.killed

    class Broken(_Proc):
        def poll(self) -> int | None:
            raise OSError("gone")

    broken = Broken([None])
    dc._terminate_process_tree(broken)  # type: ignore[arg-type]
    assert not broken.killed


# --- resolucion y validacion del ejecutable -------------------------------


def test_explicit_executable_must_be_a_real_nonempty_file(tmp_path: Path) -> None:
    with pytest.raises(DocumentConversionUnavailable, match="no esta disponible"):
        dc._validated_executable(tmp_path / "missing")
    with pytest.raises(DocumentConversionUnavailable):
        dc._validated_executable(tmp_path)
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    with pytest.raises(DocumentConversionUnavailable):
        dc._validated_executable(empty)
    ok = tmp_path / "soffice"
    ok.write_bytes(b"x")
    ok.chmod(0o755)
    assert dc._validated_executable(ok) == ok.resolve()


def test_posix_requires_execute_permission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    candidate = tmp_path / "soffice"
    candidate.write_bytes(b"x")
    monkeypatch.setattr(dc, "os", _fake_os(name="posix", access=lambda path, mode: False))
    with pytest.raises(DocumentConversionUnavailable):
        dc._validated_executable(candidate)


def test_symlinked_executable_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "real"
    real.write_bytes(b"x")
    link = tmp_path / "link"
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == link)
    with pytest.raises(DocumentConversionUnavailable):
        dc._validated_executable(link)


def test_executable_must_stay_inside_runtime_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"x")
    with pytest.raises(DocumentConversionUnavailable):
        dc._validated_executable(outside, runtime_root=root)
    inside = root / "soffice"
    inside.write_bytes(b"x")
    inside.chmod(0o755)
    assert dc._validated_executable(inside, runtime_root=root) == inside.resolve()


_FAKE_RUNTIME = dc._PinnedRuntime("test-x64", ("program", "soffice"), "ab" * 32)


def _marker(overrides: dict[str, object] | None = None) -> dict[str, object]:
    marker: dict[str, object] = {
        "schema_version": 1,
        "runtime": "LibreOffice",
        "version": dc.PINNED_CONVERTER_VERSION,
        "platform": "test-x64",
        "archive_sha256": "ab" * 32,
        "executable": "program/soffice",
    }
    marker.update(overrides or {})
    return marker


def _install_runtime(resources: Path, marker: object = None) -> Path:
    root = resources / "document-converter"
    (root / "program").mkdir(parents=True)
    executable = root / "program" / "soffice"
    executable.write_bytes(b"binary")
    executable.chmod(0o755)
    marker_path = root / dc._RUNTIME_MARKER_NAME
    if isinstance(marker, bytes):
        marker_path.write_bytes(marker)
    else:
        marker_path.write_text(json.dumps(marker if marker is not None else _marker()), encoding="utf-8")
    return root


def test_pinned_runtime_resolves_only_with_matching_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dc, "_current_runtime", lambda: _FAKE_RUNTIME)
    root = _install_runtime(tmp_path)
    monkeypatch.setenv("NEXO_DESKTOP_RESOURCES", str(tmp_path))
    assert LocalDocumentConverter()._resolve_executable() == (root / "program" / "soffice").resolve()


def test_runtime_resolution_degrades_when_env_or_platform_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dc, "_current_runtime", lambda: _FAKE_RUNTIME)
    monkeypatch.setenv("NEXO_DESKTOP_RESOURCES", "   ")
    with pytest.raises(DocumentConversionUnavailable):
        LocalDocumentConverter()._resolve_executable()
    monkeypatch.setenv("NEXO_DESKTOP_RESOURCES", str(tmp_path))
    monkeypatch.setattr(dc, "_current_runtime", lambda: None)
    with pytest.raises(DocumentConversionUnavailable):
        LocalDocumentConverter()._resolve_executable()
    monkeypatch.setattr(dc, "_current_runtime", lambda: _FAKE_RUNTIME)
    with pytest.raises(DocumentConversionUnavailable):  # sin runtime instalado
        LocalDocumentConverter()._resolve_executable()


@pytest.mark.parametrize(
    "marker",
    [
        _marker({"version": "1.0.0"}),
        _marker({"archive_sha256": "00" * 32}),
        _marker({"platform": "linux-x64"}),
        _marker({"schema_version": 2}),
        {**_marker(), "extra": "campo"},
        b"{no es json",
        b"\xff\xfe\x00",
        b'["lista"]',
        b" " * (dc._MAX_RUNTIME_MARKER_BYTES + 1),
    ],
)
def test_marker_mismatch_or_corruption_makes_runtime_unavailable(tmp_path: Path, marker: object) -> None:
    root = _install_runtime(tmp_path, marker)
    assert dc._runtime_marker_matches(root, _FAKE_RUNTIME) is False


def test_marker_matches_and_missing_marker_is_false(tmp_path: Path) -> None:
    root = _install_runtime(tmp_path)
    assert dc._runtime_marker_matches(root, _FAKE_RUNTIME) is True
    (root / dc._RUNTIME_MARKER_NAME).unlink()
    assert dc._runtime_marker_matches(root, _FAKE_RUNTIME) is False


def test_symlinked_marker_is_not_trusted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _install_runtime(tmp_path)
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == dc._RUNTIME_MARKER_NAME)
    assert dc._runtime_marker_matches(root, _FAKE_RUNTIME) is False


# --- plataforma ------------------------------------------------------------


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("win32", "AMD64", "win32-x64"),
        ("Windows", "x86_64", "win32-x64"),
        ("linux", "x86_64", "linux-x64"),
        ("linux2", "aarch64", "linux-arm64"),
        ("darwin", "arm64", "darwin-arm64"),
        ("Darwin", "x64", "darwin-x64"),
        ("linux", "riscv", "linux-riscv"),
        ("freebsd", "amd64", ""),
    ],
)
def test_platform_key_normalizes_system_and_machine(system: str, machine: str, expected: str) -> None:
    assert dc._platform_key(system, machine) == expected


def test_platform_key_defaults_to_the_running_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dc.sys, "platform", "linux")
    monkeypatch.setattr(dc.platform, "machine", lambda: "x86_64")
    assert dc._platform_key() == "linux-x64"
    assert dc._current_runtime() is dc._PINNED_RUNTIMES["linux-x64"]
    assert dc._PINNED_RUNTIMES["linux-x64"].executable_name == "opt/libreoffice25.2/program/soffice"


def test_resource_candidates_follow_pinned_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dc, "_current_runtime", lambda: _FAKE_RUNTIME)
    assert dc._resource_candidates(tmp_path) == (tmp_path / "document-converter" / "program" / "soffice",)
    monkeypatch.setattr(dc, "_current_runtime", lambda: None)
    assert dc._resource_candidates(tmp_path) == ()


# --- factoria --------------------------------------------------------------


def test_factory_verifies_the_extra_and_passes_explicit_executable(tmp_path: Path) -> None:
    verified: list[str] = []

    class Manager:
        def verify(self, extra_id: str) -> str:
            verified.append(extra_id)
            return "ok"

    converter = dc.create_document_converter(Manager(), executable=tmp_path / "soffice")
    assert verified == ["document-conversion"]
    assert converter._explicit_executable == tmp_path / "soffice"
