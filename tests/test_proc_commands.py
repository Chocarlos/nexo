from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nexo.commands import proc_commands


class _FakeManager:
    def __init__(self) -> None:
        self.stopped: list[str] = []
        self.rows: list[dict] = []
        self._status: dict[str, dict] = {}
        self._logs: dict[str, str | None] = {}
        self.start_error: str | None = None

    def start(self, command: str):
        if self.start_error:
            raise ValueError(self.start_error)
        return SimpleNamespace(proc_id="p1", command=command)

    def list(self):
        return self.rows

    def status(self, proc_id: str):
        return self._status.get(proc_id)

    def logs(self, proc_id: str):
        return self._logs.get(proc_id)

    def stop(self, proc_id: str) -> bool:
        if proc_id in {row["proc_id"] for row in self.rows} or proc_id == "p1":
            self.stopped.append(proc_id)
            return True
        return False

    def stop_all(self) -> int:
        return 3


def _run(text: str, manager):
    with patch.object(proc_commands, "_manager_for", return_value=manager):
        return proc_commands.handle_proc_command(text, SimpleNamespace())


class ProcCommandsTests(unittest.TestCase):
    def test_help_and_empty_show_usage(self) -> None:
        for text in ("/proc", "/proc help", "/proc ayuda"):
            result = _run(text, _FakeManager())
            self.assertTrue(result.handled)
            self.assertIn("/proc start", result.user_message)

    def test_no_manager_reports_unavailable(self) -> None:
        result = _run("/proc list", None)
        self.assertIn("no disponible", result.user_message)

    def test_start_requires_command(self) -> None:
        result = _run("/proc start", _FakeManager())
        self.assertIn("Uso: /proc start", result.user_message)

    def test_start_success(self) -> None:
        result = _run("/proc start python -m http.server", _FakeManager())
        self.assertIn("p1 arrancado", result.user_message)
        self.assertIn("python -m http.server", result.user_message)

    def test_start_rejects_disallowed_command(self) -> None:
        # Rama de seguridad: la allowlist del shell rechaza el comando y /proc lo
        # reporta sin arrancar nada.
        manager = _FakeManager()
        manager.start_error = "ejecutable no permitido: curl"
        result = _run("/proc start curl http://evil", manager)
        self.assertIn("No se pudo arrancar", result.user_message)
        self.assertIn("curl", result.user_message)

    def test_list_empty_and_populated(self) -> None:
        self.assertIn("Sin procesos", _run("/proc list", _FakeManager()).user_message)
        manager = _FakeManager()
        manager.rows = [{"proc_id": "p1", "status": "running", "command": "npm run dev"}]
        result = _run("/proc list", manager)
        self.assertIn("p1 [running] npm run dev", result.user_message)

    def test_status_found_and_missing(self) -> None:
        manager = _FakeManager()
        manager._status = {
            "p1": {"proc_id": "p1", "status": "running", "returncode": None, "command": "make", "log_file": "x.log"}
        }
        self.assertIn("p1 [running]", _run("/proc status p1", manager).user_message)
        self.assertIn("no encontrado", _run("/proc status pX", manager).user_message)

    def test_logs_found_empty_and_missing(self) -> None:
        manager = _FakeManager()
        manager._logs = {"p1": "line1\nline2", "p2": ""}
        self.assertIn("line1", _run("/proc logs p1", manager).user_message)
        self.assertIn("sin salida", _run("/proc logs p2", manager).user_message)
        self.assertIn("no encontrado", _run("/proc logs pX", manager).user_message)

    def test_stop_found_and_missing(self) -> None:
        manager = _FakeManager()
        self.assertIn("detenido", _run("/proc stop p1", manager).user_message)
        self.assertIn("no encontrado", _run("/proc stop pX", manager).user_message)

    def test_unknown_subcommand_shows_help(self) -> None:
        self.assertIn("/proc start", _run("/proc frobnicate", _FakeManager()).user_message)


class StopAllManagersTests(unittest.TestCase):
    def tearDown(self) -> None:
        proc_commands._MANAGERS.clear()

    def test_stop_all_sums_and_clears_and_survives_errors(self) -> None:
        class _Raising:
            def stop_all(self):
                raise RuntimeError("boom")

        proc_commands._MANAGERS.clear()
        proc_commands._MANAGERS[1] = _FakeManager()  # devuelve 3
        proc_commands._MANAGERS[2] = _Raising()  # no debe romper el apagado

        total = proc_commands.stop_all_managers()

        self.assertEqual(total, 3)
        self.assertEqual(proc_commands._MANAGERS, {})


if __name__ == "__main__":
    unittest.main()
