"""Durable validation evidence, independent of the bounded context window.

Only an executed command can replace its own earlier result. Mutating actions
advance the job's evidence revision; observation compaction never drops a failure.
Command fingerprints preserve argument boundaries without storing another raw copy.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Protocol

from nexo.action_contracts import FILE_MUTATION_ACTIONS

MAX_TEST_TARGETS = 64
MUTATING_ACTIONS = FILE_MUTATION_ACTIONS | {
    "repair_patch",
    "rollback_patch",
    "run_command",
    "run_safe_command",
    "run_read_only_command",
}


@dataclass(frozen=True)
class ValidationRun:
    command_key: str
    action_id: str
    revision: int
    passed: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "command_digest": self.command_key,
            "action_id": self.action_id,
            "revision": self.revision,
            "passed": self.passed,
        }


@dataclass(frozen=True)
class ValidationObservation:
    status: str
    output_excerpt: str
    action_type: str = "run_tests"


@dataclass(frozen=True)
class ValidationHistory:
    runs: tuple[ValidationRun, ...] = ()
    revision: int = 0
    incomplete: bool = False

    def advance(self, action_type: str, action_id: str, status: str, result: Mapping[str, object]) -> ValidationHistory:
        if action_type in MUTATING_ACTIONS and status.upper() not in {"PENDING", "AWAITING_APPROVAL", "BLOCKED"}:
            return replace(self, revision=self.revision + 1)
        if action_type != "run_tests":
            return self
        command = result.get("command")
        # No shell tokenization: quoted strings and argv lists have distinct identities.
        known = (
            isinstance(command, str)
            and bool(command.strip())
            or (isinstance(command, (list, tuple)) and bool(command) and all(isinstance(item, str) for item in command))
        )
        identity = [command, result.get("cwd", "")] if known else ["unknown", action_id, len(self.runs)]
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
        code = result.get("returncode")
        passed = (
            type(code) is int
            and code == 0
            and status.upper() in {"PASS", "COMPLETED", "OK"}
            and str(result.get("outcome", "pass")).lower() == "pass"
            and str(result.get("execution_status", "completed")) == "completed"
            and not result.get("timed_out")
        )
        run = ValidationRun(key, action_id, self.revision, passed)
        others = tuple(item for item in self.runs if item.command_key != key)
        if len(others) >= MAX_TEST_TARGETS:
            # Keep the existing failures; an oversized target set cannot imply success.
            return replace(self, incomplete=True)
        return replace(self, runs=(*others, run))

    def to_dict(self) -> dict[str, object]:
        return {"runs": [run.to_dict() for run in self.runs], "revision": self.revision, "incomplete": self.incomplete}

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> ValidationHistory:
        try:
            revision = payload["revision"]
            raw_runs = payload["runs"]
            if type(revision) is not int or revision < 0 or not isinstance(raw_runs, list):
                raise ValueError("invalid validation history")
            runs = []
            for item in raw_runs[:MAX_TEST_TARGETS]:
                if not isinstance(item, dict):
                    raise ValueError("invalid validation run")
                epoch = item["revision"]
                if type(epoch) is not int or not 0 <= epoch <= revision or type(item["passed"]) is not bool:
                    raise ValueError("invalid validation revision/outcome")
                key = item["command_digest"]
                if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
                    raise ValueError("invalid command identity")
                runs.append(ValidationRun(key, str(item["action_id"]), epoch, item["passed"]))
            return cls(
                tuple(runs), revision, bool(payload.get("incomplete", False)) or len(raw_runs) > MAX_TEST_TARGETS
            )
        except (KeyError, TypeError, ValueError):
            return cls(incomplete=True)

    @classmethod
    def from_legacy(cls, observations: Iterable[object], facts: Iterable[str] = ()) -> ValidationHistory:
        history = cls(incomplete=any(item.startswith("run_tests/") for item in facts))
        for observation in observations:
            excerpt = str(getattr(observation, "output_excerpt", ""))
            result: dict[str, object] = {}
            # Only parse the old serializer's leading fields, never stdout contents.
            command = re.match(r"command: ([^\r\n]+)\r?\nreturncode: (-?\d+)(?:\r?\n|$)", excerpt)
            if command:
                result = {"command": command[1], "returncode": int(command[2])}
            else:
                code = re.match(r"returncode: (-?\d+)(?:\r?\n|$)", excerpt)
                if code:
                    result["returncode"] = int(code[1])
            history = history.advance(
                str(getattr(observation, "action_type", "")),
                str(getattr(observation, "action_id", "")),
                str(getattr(observation, "status", "")),
                result,
            )
        return history


def history_for_memory(memory: object) -> ValidationHistory:
    history = getattr(memory, "test_history", None)
    if isinstance(history, ValidationHistory):
        return history
    return ValidationHistory.from_legacy(getattr(memory, "observations", ()), getattr(memory, "facts", ()))


def current_tests_passed(memory: object) -> bool:
    history = history_for_memory(memory)
    return (
        bool(history.runs)
        and not history.incomplete
        and all(run.passed and run.revision == history.revision for run in history.runs)
    )


class ObservationView(Protocol):
    @property
    def action_type(self) -> str: ...

    @property
    def status(self) -> str: ...

    @property
    def output_excerpt(self) -> str: ...


def effective_observations(memory: object) -> tuple[ObservationView, ...]:
    """Project current validation without rewriting the original action history."""
    observations = tuple(item for item in getattr(memory, "observations", ()) if item.action_type != "run_tests")
    history = history_for_memory(memory)
    tests = tuple(
        ValidationObservation(
            "PASS" if run.passed and run.revision == history.revision else "FAIL",
            "returncode: 0" if run.passed and run.revision == history.revision else "validacion fallida u obsoleta",
        )
        for run in history.runs
    )
    if history.incomplete:
        tests = (*tests, ValidationObservation("FAIL", "historial de validacion incompleto"))
    return (*observations, *tests)
