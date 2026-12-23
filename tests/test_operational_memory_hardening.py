from __future__ import annotations

import shutil
import threading
import types
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.operational_memory import OperationalMemory


class OperationalMemoryConcurrencyTests(unittest.TestCase):
    """Regresion del lost-update en OperationalMemory.

    Cada mutador hace read-modify-write sobre ``self._snapshot`` (leer ->
    construir nueva tupla -> ``_replace_snapshot`` -> ``_save``). Sin un lock que
    serialice TODA esa secuencia, dos hilos concurrentes (p.ej. el daemon
    registrando un fallo y el hilo de turno fijando la preferencia de esfuerzo)
    pueden partir del mismo snapshot stale y pisarse la mutacion: clasico lost
    update que descarta senales de riesgo/aprendizaje y preferencias del usuario.

    Estas pruebas coreografian deterministicamente la ventana critica: el primer
    hilo (A) se aparca DENTRO de ``_replace_snapshot`` (ya leyo el snapshot y
    construyo su tupla); mientras esta aparcado se lanza un segundo hilo (B). Con
    el lock correcto, A lo mantiene a traves de ``_replace_snapshot``, asi que B
    queda bloqueado hasta que A termina y ninguna mutacion se pierde. Sin lock, B
    progresa y su escritura es descartada cuando A reanuda con su tupla stale.
    """

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"operational-memory-hardening-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _gate_first_replace(self, memory: OperationalMemory):
        """Aparca al PRIMER llamador de _replace_snapshot tras construir su tupla.

        Devuelve (a_parked, a_release): eventos para coreografiar el segundo hilo.
        El metodo gateado preserva el lock real porque envuelve la implementacion
        original (la cual entra en ``with self._lock`` tras esta funcion); el gate
        ocurre ANTES de llamar al original, de modo que en la version corregida el
        lock ya esta tomado por el mutador externo.
        """
        original = type(memory)._replace_snapshot
        a_parked = threading.Event()
        a_release = threading.Event()
        state = {"first": True}
        guard = threading.Lock()

        def gated(self, **kwargs):
            should_gate = False
            with guard:
                if state["first"]:
                    state["first"] = False
                    should_gate = True
            if should_gate:
                a_parked.set()
                a_release.wait(timeout=5)
            return original(self, **kwargs)

        memory._replace_snapshot = types.MethodType(gated, memory)
        return a_parked, a_release

    def test_concurrent_record_failure_does_not_lose_updates(self) -> None:
        memory = OperationalMemory(self.root / "operational_memory.json")
        a_parked, a_release = self._gate_first_replace(memory)

        def thread_a() -> None:
            memory.record_failure(module_path="chatbot/A.py", error_signature="EA", rollback=True)

        def thread_b() -> None:
            memory.record_failure(module_path="chatbot/B.py", error_signature="EB", rollback=True)

        ta = threading.Thread(target=thread_a)
        ta.start()
        self.assertTrue(a_parked.wait(timeout=5), "A nunca llego a _replace_snapshot")

        tb = threading.Thread(target=thread_b)
        tb.start()
        tb.join(timeout=1.0)
        # Con lock, B debe quedar bloqueado mientras A lo retiene.
        self.assertTrue(tb.is_alive(), "B no quedo serializado: el read-modify-write no esta bajo lock")

        a_release.set()
        tb.join(timeout=5)
        ta.join(timeout=5)
        self.assertFalse(ta.is_alive())
        self.assertFalse(tb.is_alive())

        recorded = sorted(pattern.module_path for pattern in memory.snapshot().failure_patterns)
        # Sin lock se perderia 'chatbot/B.py' (sobrescrito por la tupla stale de A).
        self.assertEqual(recorded, ["chatbot/A.py", "chatbot/B.py"])

    def test_record_failure_does_not_clobber_set_preferred_effort(self) -> None:
        memory = OperationalMemory(self.root / "operational_memory.json")
        a_parked, a_release = self._gate_first_replace(memory)

        def thread_a() -> None:
            # A fija la preferencia; queda aparcado en _replace_snapshot con la
            # preferencia construida pero aun no publicada.
            memory.set_preferred_effort("high")

        def thread_b() -> None:
            memory.record_failure(module_path="chatbot/svc.py", error_signature="boom", rollback=True)

        ta = threading.Thread(target=thread_a)
        ta.start()
        self.assertTrue(a_parked.wait(timeout=5), "A nunca llego a _replace_snapshot")

        tb = threading.Thread(target=thread_b)
        tb.start()
        tb.join(timeout=1.0)
        self.assertTrue(tb.is_alive(), "B no quedo serializado: el read-modify-write no esta bajo lock")

        a_release.set()
        tb.join(timeout=5)
        ta.join(timeout=5)

        snapshot = memory.snapshot()
        # Ambas mutaciones deben sobrevivir: la preferencia y el fallo.
        self.assertEqual(snapshot.preferences.preferred_effort, "high")
        recorded = [pattern.module_path for pattern in snapshot.failure_patterns]
        self.assertIn("chatbot/svc.py", recorded)

    def test_stable_failures_lock_is_reentrant(self) -> None:
        # stable_failures() llama internamente a expire_old_patterns() y ambos
        # toman self._lock; los mutadores llaman a _replace_snapshot() que tambien
        # lo toma. Un Lock plano causaria deadlock: verificamos reentrada (RLock).
        memory = OperationalMemory(self.root / "operational_memory.json")
        memory.record_failure(module_path="chatbot/x.py", error_signature="E", rollback=True)
        memory.record_failure(module_path="chatbot/x.py", error_signature="E", rollback=True)

        result: list[int] = []

        def run() -> None:
            result.append(len(memory.stable_failures()))

        worker = threading.Thread(target=run)
        worker.start()
        worker.join(timeout=5.0)
        self.assertFalse(worker.is_alive(), "stable_failures() se colgo (lock no reentrante)")
        self.assertEqual(result, [1])

    def test_corrupt_numeric_fields_are_coerced_without_crashing_load(self) -> None:
        target = self.root / "operational_memory.json"
        target.write_text(
            ('{"failure_patterns":[{"module_path":"app.py","error_signature":"boom","frequency":{"bad":true}}]}'),
            encoding="utf-8",
        )

        memory = OperationalMemory(target)

        patterns = memory.snapshot().failure_patterns
        self.assertEqual(len(patterns), 1)
        self.assertEqual(patterns[0].frequency, 1)


if __name__ == "__main__":
    unittest.main()
