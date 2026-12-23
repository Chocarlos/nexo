from __future__ import annotations

import json
import shutil
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import nexo.storage as storage_module
from nexo.contracts import (
    ActionResult,
    AgentAction,
    AgentGoal,
    AgentRuntimeState,
    PendingPlan,
    PipelineSubtask,
    TaskRuntimeState,
)
from nexo.storage import JsonlStore, PersistedState, ProjectStateStore


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.temp_dir = workspace_root / ".test_tmp" / f"storage-{uuid4().hex}"
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _build_state(self, *, mode: str = "revision", summary: str = "resumen") -> PersistedState:
        return PersistedState(
            mode=mode,
            summary=summary,
            active_context="contexto",
            messages=[{"role": "user", "content": "hola"}],
            pending_plan=PendingPlan(
                original_input="crea modulo",
                effective_query="crea modulo",
                summary="1. Crear modulo",
                kind="generate_module",
                output_paths=("chatbot/cache.py",),
            ).to_dict(),
            last_task_state=TaskRuntimeState(
                status="ready_for_model",
                current_step="respond",
                loop_iteration=2,
                read_paths=("chatbot/router.py",),
                completed_steps=("interpret", "plan"),
                subtasks=(
                    PipelineSubtask(
                        key="inspect_targets",
                        objective="Leer archivos objetivo.",
                        status="completed",
                        detail="chatbot/router.py",
                    ),
                ),
                dynamic_context=("Se leyo chatbot/router.py",),
            ).to_dict(),
            last_agent_goal=AgentGoal("revisa router", "revisa router", "review").to_dict(),
            last_agent_state=AgentRuntimeState(
                goal=AgentGoal("revisa router", "revisa router", "review"),
                current_plan=(AgentAction(name="search_code", args={"query": "router"}),),
                observations=(ActionResult("search_code", "success", "ok", {}),),
                status="completed",
                confidence=0.8,
            ).to_dict(),
            last_agent_plan=[AgentAction(name="search_code", args={"query": "router"}).to_dict()],
            last_action_results=[ActionResult("search_code", "success", "ok", {}).to_dict()],
        )

    def test_state_roundtrip(self) -> None:
        store = ProjectStateStore(self.temp_dir / "state.json")
        state = self._build_state()
        store.save(state)

        loaded = store.load(default_mode="programacion")
        self.assertEqual(loaded.mode, "revision")
        self.assertEqual(loaded.summary, "resumen")
        self.assertEqual(loaded.active_context, "contexto")
        self.assertEqual(len(loaded.messages), 1)
        self.assertEqual(loaded.pending_plan["kind"], "generate_module")
        self.assertEqual(loaded.last_task_state["current_step"], "respond")
        self.assertEqual(loaded.last_agent_goal["kind"], "review")
        self.assertEqual(loaded.last_agent_state["status"], "completed")
        self.assertEqual(loaded.last_agent_plan[0]["name"], "search_code")
        self.assertEqual(loaded.last_action_results[0]["status"], "success")

    def test_state_save_redacts_secret_text(self) -> None:
        store = ProjectStateStore(self.temp_dir / "state.json")
        secret = "sk-abcdefghijklmnop123456"
        state = PersistedState(
            mode="revision",
            active_context=f"OPENAI_API_KEY={secret}",
            messages=[{"role": "user", "content": f"token={secret}"}],
            last_action_results=[{"output": f"Bearer abcdefghijklmnopqr {secret}"}],
        )

        store.save(state)
        raw = store.state_file.read_text(encoding="utf-8")

        self.assertNotIn(secret, raw)
        self.assertIn("[REDACTED", raw)

    def test_save_is_atomic(self) -> None:
        store = ProjectStateStore(self.temp_dir / "state.json")
        original = self._build_state(mode="programacion", summary="estado original")
        store.save(original)
        updated = self._build_state(mode="depuracion", summary="estado nuevo")

        with patch.object(storage_module.os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.save(updated)

        loaded = store.load(default_mode="fallback")
        self.assertEqual(loaded.mode, "programacion")
        self.assertEqual(loaded.summary, "estado original")
        self.assertEqual(list(self.temp_dir.glob(".state.json.*.tmp")), [])

    def test_read_all_skips_corrupt_lines(self) -> None:
        store = JsonlStore(self.temp_dir / "memory.jsonl")
        store.file_path.write_text(
            '{"user":"uno"}\n{"user":"rota"\n{"user":"dos"}\n',
            encoding="utf-8",
        )

        with self.assertLogs("nexo.storage", level="WARNING") as logs:
            rows = store.read_all()

        self.assertEqual(rows, [{"user": "uno"}, {"user": "dos"}])
        self.assertIn("Linea corrupta ignorada en memory.jsonl", logs.output[0])

    def test_jsonlstore_survives_invalid_utf8(self) -> None:
        store = JsonlStore(self.temp_dir / "memory.jsonl")
        store.file_path.write_bytes(b'{"user":"uno"}\n\xff\xfe\n{"user":"dos"}\n')

        with self.assertLogs("nexo.storage", level="WARNING"):
            rows = store.read_all()

        self.assertEqual(rows, [{"user": "uno"}, {"user": "dos"}])

    def test_roundtrip_after_bad_write(self) -> None:
        store = ProjectStateStore(self.temp_dir / "state.json")
        initial = self._build_state(mode="programacion", summary="estable")
        updated = self._build_state(mode="depuracion", summary="guardado final")
        store.save(initial)
        should_fail = True

        def flaky_fsync(fd: int) -> None:
            nonlocal should_fail
            if should_fail:
                should_fail = False
                raise OSError("interrupted write")

        with patch.object(storage_module.os, "fsync", side_effect=flaky_fsync):
            with self.assertRaises(OSError):
                store.save(updated)

        store.save(updated)
        loaded = store.load(default_mode="fallback")
        self.assertEqual(loaded.mode, "depuracion")
        self.assertEqual(loaded.summary, "guardado final")
        self.assertEqual(loaded.messages, updated.messages)

    def test_load_corrupt_state_returns_default(self) -> None:
        store = ProjectStateStore(self.temp_dir / "state.json")
        store.state_file.write_text("{bad json", encoding="utf-8")

        with self.assertLogs("nexo.storage", level="WARNING"):
            loaded = store.load(default_mode="programacion")

        self.assertEqual(loaded.mode, "programacion")

    def test_load_invalid_state_values_returns_default(self) -> None:
        store = ProjectStateStore(self.temp_dir / "state.json")
        store.state_file.write_text('{"mode": "revision", "patch_retry_count": {"bad": true}}', encoding="utf-8")

        loaded = store.load(default_mode="programacion")

        self.assertEqual(loaded.mode, "revision")
        self.assertEqual(loaded.patch_retry_count, 0)
        self.assertTrue(store.state_file.exists())
        self.assertFalse((self.temp_dir / "state.json.corrupt").exists())

    def test_load_state_filters_invalid_roles_and_limits_messages(self) -> None:
        store = ProjectStateStore(self.temp_dir / "state.json")
        secret = "sk-abcdefghijklmnop123456"
        messages = [{"role": "tool", "content": "drop me"}]
        messages.extend({"role": "user", "content": f"msg-{i} token={secret}"} for i in range(90))
        store.state_file.write_text(
            json.dumps({"mode": "revision", "messages": messages, "summary": "x" * 50_000}),
            encoding="utf-8",
        )

        loaded = store.load(default_mode="programacion")

        self.assertEqual(loaded.mode, "revision")
        self.assertEqual(len(loaded.messages), storage_module.MAX_PERSISTED_MESSAGES)
        self.assertTrue(all(message["role"] == "user" for message in loaded.messages))
        self.assertNotIn(secret, str(loaded.messages))
        self.assertLessEqual(len(loaded.summary), storage_module.MAX_PERSISTED_SUMMARY_CHARS)

    def test_jsonl_append_is_thread_safe(self) -> None:
        store = JsonlStore(self.temp_dir / "memory.jsonl")

        def append_one(index: int) -> None:
            store.append({"index": index})

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(append_one, range(40)))

        rows = store.read_all()
        self.assertEqual(len(rows), 40)
        self.assertEqual(sorted(row["index"] for row in rows), list(range(40)))

    def test_jsonl_tail_streams_last_rows(self) -> None:
        store = JsonlStore(self.temp_dir / "memory.jsonl")
        for index in range(6):
            store.append({"index": index})

        rows = store.tail(3)

        self.assertEqual([row["index"] for row in rows], [3, 4, 5])

    def test_jsonl_read_slice_returns_page_and_total_valid_rows(self) -> None:
        store = JsonlStore(self.temp_dir / "memory.jsonl")
        store.file_path.write_text(
            '{"index":0}\n{"index":1}\n{bad\n{"index":2}\n{"index":3}\n',
            encoding="utf-8",
        )

        rows, total = store.read_slice(start=1, limit=2)

        self.assertEqual([row["index"] for row in rows], [1, 2])
        self.assertEqual(total, 4)

    def test_jsonl_append_redacts_secret_text(self) -> None:
        store = JsonlStore(self.temp_dir / "memory.jsonl")
        secret = "sk-abcdefghijklmnop123456"

        store.append({"kind": "memory", "content": f"token={secret}", "nested": {"auth": f"Bearer {secret}"}})
        raw = store.file_path.read_text(encoding="utf-8")
        rows = store.read_all()

        self.assertNotIn(secret, raw)
        self.assertIn("[REDACTED", raw)
        self.assertNotIn(secret, str(rows))

    def test_append_rotates_oversized_jsonl_before_writing(self) -> None:
        store = JsonlStore(self.temp_dir / "memory.jsonl")
        store.file_path.write_text('{"old":"record"}\n', encoding="utf-8")

        with patch.object(storage_module, "MAX_JSONL_SIZE_MB", 0):
            store.append({"kind": "fresh"})

        archives = list(self.temp_dir.glob("memory.jsonl.*.old"))
        self.assertEqual(len(archives), 1)
        self.assertIn('"old":"record"', archives[0].read_text(encoding="utf-8"))

        current = store.read_all()
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["kind"], "fresh")
        self.assertNotIn("old", current[0])


if __name__ == "__main__":
    unittest.main()
