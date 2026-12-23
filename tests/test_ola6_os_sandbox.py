"""Ola 6.3: tiers WSL2 y bubblewrap, y Job Objects de Windows (estos ultimos, reales)."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo import os_sandbox
from nexo.execution_isolation import ExecutionIsolation
from nexo.shell_runner import PendingAction, SafeShellRunner, _confine_in_job, as_agent_origin

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects solo existen en Windows")


# --------------------------------------------------------------------------- #
# Rutas Windows -> WSL                                                         #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("windows", "wsl"),
    [
        ("C:\\Users\\dev\\repo", "/mnt/c/Users/dev/repo"),
        ("c:/Users/dev/repo", "/mnt/c/Users/dev/repo"),
        ("D:\\", "/mnt/d"),
        ("E:\\a b\\c", "/mnt/e/a b/c"),
    ],
)
def test_windows_path_to_wsl(windows: str, wsl: str) -> None:
    assert os_sandbox.windows_path_to_wsl(windows) == wsl


@pytest.mark.parametrize("path", ["\\\\server\\share\\repo", "relativo\\repo", "/mnt/c/ya/traducida", ""])
def test_windows_path_to_wsl_rejects_what_it_cannot_translate(path: str) -> None:
    with pytest.raises(ValueError):
        os_sandbox.windows_path_to_wsl(path)


# --------------------------------------------------------------------------- #
# bubblewrap                                                                   #
# --------------------------------------------------------------------------- #


def _flag_values(argv: list[str], flag: str) -> list[str]:
    return [argv[index + 1] for index, item in enumerate(argv) if item == flag]


def test_bwrap_command_isolates_namespaces_environment_and_filesystem() -> None:
    argv = os_sandbox.bwrap_command(
        [sys.executable, "tests/x.py"],
        cwd="/work/repo/sub",
        project_root="/work/repo",
        protected=["/work/repo/.git/hooks", "/work/repo/.nexo_data"],
        extra_env={"FOO": "1"},
        bwrap="/usr/bin/bwrap",
    )

    assert argv[0] == "/usr/bin/bwrap"
    assert "--unshare-all" in argv and "--die-with-parent" in argv and "--clearenv" in argv
    assert "--share-net" not in argv
    # El disco del host no se expone: solo directorios de sistema de solo lectura y el workspace.
    assert "/" not in _flag_values(argv, "--ro-bind") + _flag_values(argv, "--bind")
    assert _flag_values(argv, "--bind") == ["/work/repo"]
    assert _flag_values(argv, "--ro-bind") == ["/work/repo/.git/hooks", "/work/repo/.nexo_data"]
    assert argv.index("--bind") < argv.index("--ro-bind")  # lo protegido se monta sobre el rw
    assert "/usr" in _flag_values(argv, "--ro-bind-try")
    assert _flag_values(argv, "--chdir") == ["/work/repo/sub"]
    env = {argv[i + 1]: argv[i + 2] for i, item in enumerate(argv) if item == "--setenv"}
    assert env["HOME"] == "/tmp/nexo-home" and env["FOO"] == "1" and "OPENAI_API_KEY" not in env
    assert argv[argv.index("--") + 1 :] == ["python3", "tests/x.py"]


def test_bwrap_probe_command_asks_for_namespaces_without_privileges() -> None:
    probe = os_sandbox.bwrap_probe_command("bwrap", prefix=("wsl.exe", "--exec"))

    assert probe[:3] == ["wsl.exe", "--exec", "bwrap"]
    assert "--unshare-all" in probe and probe[-2:] == ["--", "/usr/bin/true"]


def test_wsl_command_translates_windows_paths_and_runs_bubblewrap_in_the_distro() -> None:
    argv = os_sandbox.wsl_command(
        "C:/Windows/wsl.exe",
        ["python", "C:\\work\\repo\\tests\\x.py", "C:\\otro\\fuera.txt"],
        cwd="C:\\work\\repo\\sub",
        project_root="C:\\work\\repo",
        protected=["C:\\work\\repo\\.git\\hooks"],
    )

    assert argv[:5] == ["C:/Windows/wsl.exe", "--cd", "/mnt/c/work/repo/sub", "--exec", "bwrap"]
    assert _flag_values(argv, "--bind") == ["/mnt/c/work/repo"]
    assert _flag_values(argv, "--ro-bind") == ["/mnt/c/work/repo/.git/hooks"]
    # Solo se traducen los argumentos que viven dentro del workspace.
    assert argv[argv.index("--") + 1 :] == ["python3", "/mnt/c/work/repo/tests/x.py", "C:\\otro\\fuera.txt"]


def test_wrap_command_dispatches_by_tier(tmp_path: Path) -> None:
    bwrap = ExecutionIsolation(
        kind="os",
        provider="bwrap",
        executable="/usr/bin/bwrap",
        available=True,
        fs_isolated=True,
        net_isolated=True,
        wrapper_ready=True,
    )
    wrapped = bwrap.wrap_command(["python", "x.py"], cwd=tmp_path, project_root=tmp_path)

    assert wrapped[0] == "/usr/bin/bwrap" and "--unshare-all" in wrapped
    assert wrapped[wrapped.index("--") + 1 :] == ["python3", "x.py"]


@pytest.mark.skipif(sys.platform != "win32", reason="traduce rutas de unidad de Windows")
def test_wrap_command_for_wsl2_uses_wsl_exe(tmp_path: Path) -> None:
    wsl = ExecutionIsolation(
        kind="wsl2",
        provider="wsl2",
        executable="C:/Windows/wsl.exe",
        available=True,
        fs_isolated=True,
        net_isolated=True,
        wrapper_ready=True,
    )

    wrapped = wsl.wrap_command(["python", "x.py"], cwd=tmp_path, project_root=tmp_path)

    assert wrapped[:2] == ["C:/Windows/wsl.exe", "--cd"] and wrapped[2].startswith("/mnt/")
    assert "bwrap" in wrapped and "--unshare-all" in wrapped


def test_wrap_command_without_an_executable_tier_returns_the_argv_unchanged(tmp_path: Path) -> None:
    detection_only = ExecutionIsolation(
        kind="wsl2", provider="wsl2", executable="wsl.exe", available=True, fs_isolated=True, net_isolated=True
    )

    assert detection_only.wrap_command(["python", "x.py"], cwd=tmp_path, project_root=tmp_path) == ["python", "x.py"]


def test_wrap_command_refuses_a_cwd_outside_the_workspace_on_every_tier(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    bwrap = ExecutionIsolation(
        kind="os",
        provider="bwrap",
        executable="bwrap",
        available=True,
        fs_isolated=True,
        net_isolated=True,
        wrapper_ready=True,
    )

    with pytest.raises(ValueError, match="fuera del workspace"):
        bwrap.wrap_command(["python"], cwd=tmp_path, project_root=tmp_path / "repo")


def test_wrapper_tiers_never_open_container_sessions_or_cidfiles(tmp_path: Path) -> None:
    from nexo.sandbox_session import session_pool

    bwrap = ExecutionIsolation(
        kind="os",
        provider="bwrap",
        executable="bwrap",
        available=True,
        fs_isolated=True,
        net_isolated=True,
        wrapper_ready=True,
    )

    assert session_pool(bwrap) is None
    wrapped = bwrap.wrap_command(["python"], cwd=tmp_path, project_root=tmp_path, cidfile=tmp_path / "x.cid", name="n")
    assert "--cidfile" not in wrapped and "--name" not in wrapped


# --------------------------------------------------------------------------- #
# Job Objects (Windows): pruebas reales                                        #
# --------------------------------------------------------------------------- #


def test_job_ui_restrictions_use_the_documented_winnt_bits() -> None:
    # JOB_OBJECT_UILIMIT_*: un bit equivocado restringe otra cosa o es un bit indefinido.
    assert os_sandbox._JOB_UI_LIMITS == 0xFE
    assert os_sandbox._JOB_UI_LIMITS & 0x01 == 0  # HANDLES queda libre
    assert os_sandbox._JOB_UI_LIMITS & ~0xFF == 0  # ningun bit indefinido


def test_parse_memory_bytes() -> None:
    assert os_sandbox.parse_memory_bytes("2g") == 2 * 1024**3
    assert os_sandbox.parse_memory_bytes("512M") == 512 * 1024**2
    assert os_sandbox.parse_memory_bytes("100") == 100
    assert os_sandbox.parse_memory_bytes("") == 0
    assert os_sandbox.parse_memory_bytes("--privileged") == 0


def _alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False)
    return str(pid) in out.stdout


def _wait_dead(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.2)
    return False


_SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]


@windows_only
def test_job_object_terminate_kills_the_process() -> None:
    proc = subprocess.Popen(_SLEEPER)
    job = os_sandbox.confine_process(proc.pid, max_processes=16)
    assert job is not None
    try:
        job.terminate()
        proc.wait(timeout=10)
    finally:
        job.close()
        if proc.poll() is None:
            proc.kill()

    assert proc.returncode is not None


@windows_only
def test_job_object_close_kills_what_is_left_running() -> None:
    proc = subprocess.Popen(_SLEEPER)
    job = os_sandbox.confine_process(proc.pid, max_processes=16)
    assert job is not None

    job.close()

    try:
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode is not None


@windows_only
def test_job_object_caps_active_processes() -> None:
    script = (
        "import subprocess, sys\n"
        "kids, failed = [], 0\n"
        "for _ in range(6):\n"
        "    try:\n"
        "        kids.append(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']))\n"
        "    except OSError:\n"
        "        failed += 1\n"
        "print('failed=%d' % failed, flush=True)\n"
        "for kid in kids:\n"
        "    kid.kill()\n"
    )
    # El proceso entra en el Job mientras espera su script en stdin, antes de crear hijos.
    launcher = subprocess.Popen(
        [sys.executable, "-c", "import sys; exec(sys.stdin.read())"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    job = os_sandbox.confine_process(launcher.pid, max_processes=3)
    assert job is not None
    try:
        out, _ = launcher.communicate(script, timeout=60)
    finally:
        job.close()
        if launcher.poll() is None:
            launcher.kill()

    assert int(out.strip().split("=")[1]) >= 1, out


@windows_only
def test_runner_kills_background_children_an_agent_command_leaves_behind(tmp_path: Path) -> None:
    (tmp_path / "leave_child.py").write_text(
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],\n"
        "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "print(child.pid)\n",
        encoding="utf-8",
    )
    runner = SafeShellRunner(tmp_path, timeout_seconds=60, isolation=ExecutionIsolation())

    result = runner.execute(as_agent_origin(runner.prepare_command("python leave_child.py")))

    child_pid = int(result.stdout.strip().splitlines()[-1])
    assert _wait_dead(child_pid), "el hijo huerfano del comando del agente sigue vivo"


@windows_only
def test_runner_leaves_user_commands_unconfined(tmp_path: Path) -> None:
    (tmp_path / "leave_child.py").write_text(
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],\n"
        "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "print(child.pid)\n",
        encoding="utf-8",
    )
    runner = SafeShellRunner(tmp_path, timeout_seconds=60, isolation=ExecutionIsolation())

    result = runner.execute(runner.prepare_command("python leave_child.py"))

    child_pid = int(result.stdout.strip().splitlines()[-1])
    try:
        assert _alive(child_pid), "un comando que escribe el usuario no se confina"
    finally:
        subprocess.run(["taskkill", "/F", "/PID", str(child_pid)], capture_output=True, check=False)


def test_the_wsl_probe_waits_for_a_stopped_distro_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    # Con la distro parada, `wsl.exe --exec` la arranca: un limite corto se tomaria por "sin bubblewrap".
    from nexo import execution_isolation

    seen: list[float] = []

    def fake_run(args, **kwargs):
        seen.append(kwargs["timeout"])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(execution_isolation.subprocess, "run", fake_run)

    assert execution_isolation._default_probe(("C:\\Windows\\System32\\wsl.exe", "--exec", "bwrap", "--version"))
    assert execution_isolation._default_probe(("wsl", "--status"))
    assert execution_isolation._default_probe(("docker", "info"))
    assert seen[0] == seen[1] == execution_isolation._WSL_PROBE_TIMEOUT
    assert seen[2] == execution_isolation._PROBE_TIMEOUT < execution_isolation._WSL_PROBE_TIMEOUT


def test_a_probe_that_times_out_still_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    from nexo import execution_isolation

    def hang(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(execution_isolation.subprocess, "run", hang)

    assert execution_isolation._default_probe(("wsl.exe", "--exec", "bwrap", "--version")) is False


def test_probe_handles_non_utf8_output_without_readerthread_crash() -> None:
    from nexo import execution_isolation

    # Simula salida UTF-16LE de herramientas Windows como wsl.exe bajo PYTHONUTF8=1.
    script = "import sys; sys.stdout.buffer.write(b'D\\x00i\\x00s\\x00t\\x00r\\x00i\\x00b\\x00u\\x00c\\x00i\\x00\\xf3\\x00n\\x00')"
    assert execution_isolation._default_probe((sys.executable, "-c", script)) is True


def test_confinement_only_applies_to_agent_actions_with_a_real_pid() -> None:
    user = PendingAction(description="x", argv=["python"], cwd=".", origin="user")
    agent = PendingAction(description="x", argv=["python"], cwd=".", origin="agent")

    assert _confine_in_job(SimpleNamespace(pid=1234), user) is None
    assert _confine_in_job(SimpleNamespace(), agent) is None
    assert _confine_in_job(SimpleNamespace(pid=None), agent) is None
    assert _confine_in_job(SimpleNamespace(pid=1234), None) is None
