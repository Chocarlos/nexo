from __future__ import annotations

import errno
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexo.storage import (
    JsonlStore,
    PersistedState,
    ProjectStateStore,
    atomic_write_json,
    atomic_write_text,
)


class TestAtomicWriteTextRetry(unittest.TestCase):
    def test_permission_error_retries_then_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.txt"
            call_count = 0

            original_replace = __import__("os").replace

            def mock_replace(src, dst):
                nonlocal call_count
                call_count += 1
                if call_count < 2:
                    raise PermissionError("locked")
                return original_replace(src, dst)

            with patch("os.replace", side_effect=mock_replace):
                atomic_write_text(target, "hello", retries=3, backoff_seconds=0)

            self.assertEqual(target.read_text(encoding="utf-8"), "hello")
            self.assertEqual(call_count, 2)

    def test_permission_error_exceeds_retries_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.txt"

            with patch("os.replace", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    atomic_write_text(target, "hello", retries=1, backoff_seconds=0)

    def test_tmp_file_cleaned_up_on_fsync_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.txt"

            with patch("nexo.storage.os.fsync", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    atomic_write_text(target, "hello")

            self.assertEqual(list(Path(tmp).glob(".out.txt.*.tmp")), [])

    def test_fsyncs_temp_before_replace_and_parent_directory_on_posix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.txt"
            events: list[str] = []
            original_replace = __import__("os").replace

            def record_fsync(fd: int) -> None:
                events.append("fsync_dir" if fd == 999 else "fsync_tmp")

            def record_replace(src: Path, dst: Path) -> None:
                events.append("replace")
                original_replace(src, dst)

            def record_open(path: Path, flags: int) -> int:
                events.append("open_dir")
                return 999

            def record_close(fd: int) -> None:
                events.append("close_dir")

            with (
                patch("nexo.storage.os.name", "posix"),
                patch("nexo.storage.os.fsync", side_effect=record_fsync),
                patch("nexo.storage.os.replace", side_effect=record_replace),
                patch("nexo.storage.os.open", side_effect=record_open),
                patch("nexo.storage.os.close", side_effect=record_close),
            ):
                atomic_write_text(target, "hello", retries=0)

            self.assertEqual(events, ["fsync_tmp", "replace", "open_dir", "fsync_dir", "close_dir"])
            self.assertEqual(target.read_text(encoding="utf-8"), "hello")

    def test_unsupported_parent_directory_fsync_after_replace_is_portable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.txt"
            events: list[str] = []
            original_replace = __import__("os").replace

            def record_fsync(fd: int) -> None:
                events.append("fsync_dir" if fd == 999 else "fsync_tmp")
                if fd == 999:
                    raise OSError(errno.EINVAL, "invalid directory fsync")

            def record_replace(src: Path, dst: Path) -> None:
                events.append("replace")
                original_replace(src, dst)

            with (
                patch("nexo.storage.os.name", "posix"),
                patch("nexo.storage.os.fsync", side_effect=record_fsync),
                patch("nexo.storage.os.replace", side_effect=record_replace),
                patch("nexo.storage.os.open", return_value=999),
                patch("nexo.storage.os.close"),
            ):
                atomic_write_text(target, "hello", retries=0)

            self.assertEqual(events, ["fsync_tmp", "replace", "fsync_dir"])
            self.assertEqual(target.read_text(encoding="utf-8"), "hello")


class TestAtomicWriteJson(unittest.TestCase):
    def test_writes_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "data.json"
            atomic_write_json(target, {"key": "value"})
            data = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(data["key"], "value")


class TestJsonlStoreReadAll(unittest.TestCase):
    def test_corrupted_line_is_skipped_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "events.jsonl"
            store_path.write_text(
                '{"valid": true}\n\nnot_json_at_all\n{"also": "valid"}\n',
                encoding="utf-8",
            )
            store = JsonlStore(store_path)
            with self.assertLogs("nexo.storage", level="WARNING") as cm:
                rows = store.read_all()
            self.assertEqual(len(rows), 2)
            self.assertTrue(any("corrupta" in msg for msg in cm.output))

    def test_empty_file_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "events.jsonl"
            store_path.write_text("", encoding="utf-8")
            store = JsonlStore(store_path)
            self.assertEqual(store.read_all(), [])

    def test_missing_file_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JsonlStore(Path(tmp) / "nonexistent.jsonl")
            self.assertEqual(store.read_all(), [])

    def test_valid_lines_parsed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "events.jsonl"
            store_path.write_text(
                '{"event": "start"}\n{"event": "end"}\n',
                encoding="utf-8",
            )
            store = JsonlStore(store_path)
            rows = store.read_all()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["event"], "start")


class TestProjectStateStore(unittest.TestCase):
    def test_load_missing_file_returns_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProjectStateStore(Path(tmp) / "state.json")
            state = store.load("chat")
            self.assertEqual(state.mode, "chat")

    def test_save_and_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            store = ProjectStateStore(state_file)
            state = PersistedState(mode="dev", summary="test summary", turn_count=5)
            store.save(state)
            loaded = store.load("chat")
            self.assertEqual(loaded.mode, "dev")
            self.assertEqual(loaded.summary, "test summary")
            self.assertEqual(loaded.turn_count, 5)


if __name__ == "__main__":
    unittest.main()
