"""NX-05 / GAP-NEXO-013: gestor de procesos de larga vida (start/status/logs/stop).

Usa un popen_factory fake (sin procesos reales) para probar el ciclo completo y
un SafeShellRunner real para verificar que el allowlist se aplica antes de
arrancar (fail-closed).
"""

import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from nexo.process_manager import MAX_DEAD_RETAINED, MAX_LIVE_PROCESSES, BackgroundProcessManager
from nexo.shell_runner import SafeShellRunner


class _FakePopen:
    """Popen fake compatible con el diseño PIPE: expone .stdout iterable que el
    hilo lector del manager drena; poll() sigue en None hasta finish()."""

    def __init__(self, argv, **kwargs) -> None:
        self.argv = argv
        self._returncode = None
        self._killed = False
        # El pump del manager lee de .stdout y lo vuelca (redactado) al log.
        self.stdout = io.StringIO(f"arranque: {' '.join(argv)}\n")

    def poll(self):
        return self._returncode

    def wait(self, timeout=None):
        return self._returncode or 0

    def finish(self, returncode: int = 0) -> None:
        self._returncode = returncode

    # atributos que _kill_process_tree podria tocar
    pid = 4321

    def terminate(self) -> None:
        self._returncode = -15

    def kill(self) -> None:
        self._returncode = -9


class ProcessManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".git").mkdir()
        # El allowlist de SafeShellRunner permite `python <script.py>` del proyecto
        # (caso real: `python manage.py runserver`). Creamos scripts reales.
        for name in ("server.py", "build.py", "a.py", "b.py", "after.py", "overflow.py"):
            (self.root / name).write_text("print('run')\n", encoding="utf-8")
        for i in range(MAX_LIVE_PROCESSES):
            (self.root / f"s{i}.py").write_text("print('run')\n", encoding="utf-8")
        self.runner = SafeShellRunner(self.root, timeout_seconds=20)
        self.spawned: list[_FakePopen] = []

        def factory(argv, **kwargs):
            proc = _FakePopen(argv, **kwargs)
            self.spawned.append(proc)
            return proc

        self.manager = BackgroundProcessManager(self.runner, self.root / "processes", popen_factory=factory)
        # Los handles de los .log los cierra el hilo lector daemon de forma
        # ASINCRONA (en su finally). Sin drenarlos, en Windows el
        # TemporaryDirectory.cleanup() intenta borrar un .log aun abierto ->
        # WinError 32. addCleanup es LIFO: registrado despues de _tmp.cleanup,
        # corre ANTES del borrado del dir. Cubre toda la clase (list/cap/etc.).
        self.addCleanup(self._drain_readers)

    def _drain_readers(self) -> None:
        for managed in list(self.manager._processes.values()):
            reader = managed.reader
            if reader is not None:
                reader.join(timeout=5)

    def test_start_disallowed_command_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.manager.start("rm -rf /")
        self.assertEqual(self.spawned, [])

    def test_start_shell_operators_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.manager.start("python -m http.server && curl evil")
        self.assertEqual(self.spawned, [])

    def test_start_status_logs_lifecycle(self) -> None:
        managed = self.manager.start("python server.py 8000")
        self.assertTrue(managed.proc_id.startswith("proc_"))
        info = self.manager.status(managed.proc_id)
        self.assertEqual(info["status"], "running")  # poll() None hasta finish()
        # El pump es asincrono: espera a que vuelque la salida bufferizada.
        assert managed.reader is not None
        managed.reader.join(timeout=5)
        logs = self.manager.logs(managed.proc_id)
        self.assertIn("arranque", logs)
        # El proceso termina; el status refleja exited.
        self.spawned[0].finish(0)
        self.assertEqual(self.manager.status(managed.proc_id)["status"], "exited")

    def test_failed_process_reports_failed(self) -> None:
        managed = self.manager.start("python build.py")
        self.spawned[0].finish(2)
        self.assertEqual(self.manager.status(managed.proc_id)["status"], "failed")

    def test_stop_kills_running_process(self) -> None:
        # El kill del arbol es a nivel de SO (taskkill/killpg); con un Popen fake
        # verificamos el contrato del gestor: stop encuentra y actua sobre el
        # proceso vivo (True), y stop de un id inexistente devuelve False.
        managed = self.manager.start("python server.py")
        self.assertTrue(self.manager.stop(managed.proc_id))
        self.assertEqual(self.manager.status(managed.proc_id)["status"], "cancelled")
        self.assertFalse(self.manager.stop("proc_inexistente"))

    def test_stop_unknown_returns_false(self) -> None:
        self.assertFalse(self.manager.stop("proc_999"))

    def test_status_unknown_returns_none(self) -> None:
        self.assertIsNone(self.manager.status("proc_999"))
        self.assertIsNone(self.manager.logs("proc_999"))

    def test_list_reports_all(self) -> None:
        self.manager.start("python a.py")
        self.manager.start("python b.py")
        rows = self.manager.list()
        self.assertEqual(len(rows), 2)

    def test_live_process_cap(self) -> None:
        for i in range(MAX_LIVE_PROCESSES):
            self.manager.start(f"python s{i}.py")
        with self.assertRaises(ValueError):
            self.manager.start("python overflow.py")
        # Al terminar uno, se libera un slot.
        self.spawned[0].finish(0)
        managed = self.manager.start("python after.py")
        self.assertTrue(managed.proc_id.startswith("proc_"))


class ProcCommandSurfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".git").mkdir()
        import nexo.commands.proc_commands as proc_commands

        proc_commands._MANAGERS.clear()
        self.proc_commands = proc_commands
        self.runner = SafeShellRunner(self.root, timeout_seconds=20)
        self.context = SimpleNamespace(
            shell_runner=self.runner,
            project_context=SimpleNamespace(profile=SimpleNamespace(data_dir=self.root / ".chatbot_data")),
        )

    def test_help_without_subcommand(self) -> None:
        result = self.proc_commands.handle_proc_command("/proc", self.context)
        self.assertIn("/proc start", result.user_message)

    def test_start_rejects_disallowed(self) -> None:
        result = self.proc_commands.handle_proc_command("/proc start rm -rf /", self.context)
        self.assertIn("No se pudo arrancar", result.user_message)

    def test_unavailable_without_shell_runner(self) -> None:
        ctx = SimpleNamespace(shell_runner=None, project_context=None)
        result = self.proc_commands.handle_proc_command("/proc list", ctx)
        self.assertIn("no disponible", result.user_message.lower())


class ProcessManagerRealTests(unittest.TestCase):
    """Ciclo real con subprocesos: redaccion (NX-11), apagado y reap (NX-05)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".git").mkdir()
        self.runner = SafeShellRunner(self.root, timeout_seconds=30)
        self.manager = BackgroundProcessManager(self.runner, self.root / "processes")
        self.addCleanup(self.manager.stop_all)

    def _script(self, name: str, body: str) -> None:
        (self.root / name).write_text(body, encoding="utf-8")

    def _drain(self, managed, timeout: float = 15.0) -> None:
        assert managed.reader is not None
        managed.reader.join(timeout=timeout)

    def test_output_is_redacted_in_logs_and_on_disk(self) -> None:
        secret = "sk-live-ABCDEF1234567890abcdef1234"
        self._script("leak.py", f"print('API_KEY={secret}')\n")
        managed = self.manager.start("python leak.py")
        self._drain(managed)
        logs = self.manager.logs(managed.proc_id)
        self.assertIsNotNone(logs)
        self.assertNotIn(secret, logs)
        self.assertIn("[REDACTED]", logs)
        on_disk = managed.log_file.read_text(encoding="utf-8", errors="replace")
        self.assertNotIn(secret, on_disk)

    def test_command_with_secret_arg_is_redacted(self) -> None:
        self._script("noop.py", "pass\n")
        secret = "ghp_ABCDEF1234567890abcdef1234567890ABCD"
        managed = self.manager.start(f"python noop.py --token={secret}")
        self._drain(managed)
        self.assertNotIn(secret, managed.command)
        self.assertNotIn(secret, str(self.manager.status(managed.proc_id)["command"]))
        self.assertNotIn(secret, str(self.manager.list()[0]["command"]))

    def test_stop_all_stops_live_processes(self) -> None:
        self._script("sleeper.py", "import time\ntime.sleep(30)\n")
        m1 = self.manager.start("python sleeper.py")
        m2 = self.manager.start("python sleeper.py")
        self.assertIsNone(m1.popen.poll())
        stopped = self.manager.stop_all()
        self.assertEqual(stopped, 2)
        self.assertIsNotNone(m1.popen.poll())
        self.assertIsNotNone(m2.popen.poll())

    def test_reap_bounds_dead_entries(self) -> None:
        self._script("quick.py", "pass\n")
        for _ in range(MAX_DEAD_RETAINED + 6):
            managed = self.manager.start("python quick.py")
            self._drain(managed)
        # reap corre al listar; la tabla de muertos no crece sin cota.
        self.assertLessEqual(len(self.manager.list()), MAX_DEAD_RETAINED)

    def test_module_shutdown_hook_stops_managers(self) -> None:
        import nexo.commands.proc_commands as proc_commands

        proc_commands._MANAGERS.clear()
        self._script("sleeper.py", "import time\ntime.sleep(30)\n")
        ctx = SimpleNamespace(
            shell_runner=self.runner,
            project_context=SimpleNamespace(profile=SimpleNamespace(data_dir=self.root / ".chatbot_data")),
        )
        proc_commands.handle_proc_command("/proc start python sleeper.py", ctx)
        stopped = proc_commands.stop_all_managers()
        self.assertGreaterEqual(stopped, 1)
        self.assertEqual(proc_commands._MANAGERS, {})


if __name__ == "__main__":
    unittest.main()
