"""Sonda opt-in de Ollama CPU. No descarga modelos ni aprueba efectos."""

import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.inventory import ProjectInventory
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_caller import ModelCaller
from nexo.models import ModelProfile, ModelRegistry
from nexo.ollama_client import OllamaClient
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.subagent_runtime import _run_tool_mini_loop
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tool_schemas import registry_tool_definitions
from nexo.tools import AgentToolRegistry
from nexo.turn_tools_seam import maybe_run_turn_tool_loop


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ["NEXO_TOOL_TRANSPORT"] = "text"
    # Directorio fuera del worktree: nunca probar codigo del repositorio real.
    root = Path(tempfile.mkdtemp(prefix="nexo-text-tools-"))
    (root / "sample.py").write_text("ANSWER = 42\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_sample.py").write_text(
        "import unittest\nfrom sample import ANSWER\nclass SampleTests(unittest.TestCase):\n    def test_answer(self):\n        self.assertEqual(ANSWER, 42)\n",
        encoding="utf-8",
    )
    context = ProjectContextManager(root, ".nexo_data")
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=2000)
    inventory.refresh()
    ledger = ToolEvidenceLedger(root / "evidence.jsonl")
    registry = AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=RepoPatcher(context),
        shell_runner=SafeShellRunner(project_root=root, timeout_seconds=30),
        tool_evidence_ledger=ledger,
    )
    registry._specs = {
        name: spec for name, spec in registry._specs.items() if name in {"read_file", "search_repo", "run_tests"}
    }
    profiles = ModelRegistry(
        local_default=ModelProfile(provider="ollama", model=args.model, max_context_tokens=8192, max_output_tokens=768),
        local_fast=ModelProfile(provider="ollama", model=args.model, max_context_tokens=8192, max_output_tokens=768),
        cloud_fallback=ModelProfile(provider="openai_compatible", model="disabled", enabled=False),
    )
    client = OllamaClient(base_url="http://127.0.0.1:11434", model=args.model, timeout_seconds=300)
    caller = ModelCaller(
        client=client,
        settings=Settings(workspace_path=root),
        model_registry=profiles,
        providers=ProviderRegistry.from_settings(Settings(workspace_path=root), profiles, ollama_client=client),
        activity_logger=ActivityLogger(root / "activity.log"),
    )
    objective = "Lee sample.py con read_file, busca ANSWER con search_repo y solicita run_tests para tests/test_sample.py. Usa las tres herramientas antes de concluir. /no_think"
    metrics = []

    def call(messages, alias, **kwargs):
        started = time.perf_counter()
        try:
            r = caller.call_model(
                messages,
                alias,
                reasoning_effort=ReasoningEffort.NONE,
                **{k: v for k, v in kwargs.items() if k != "attachment_context"},
            )
            metrics.append(
                {
                    "seconds": round(time.perf_counter() - started, 3),
                    "valid": True,
                    "tools": [c.name for c in r.tool_calls],
                }
            )
            print(json.dumps(metrics[-1]), flush=True)
            return r.response
        except Exception as exc:
            metrics.append(
                {"seconds": round(time.perf_counter() - started, 3), "valid": False, "error": str(exc)[:300]}
            )
            print(json.dumps(metrics[-1]), flush=True)
            raise

    flow = SimpleNamespace(model_caller=caller, tool_registry=registry, _call_model=call)
    report = {
        "model": args.model,
        "transport": "text",
        "fixture_allowlist": ["read_file", "search_repo", "run_tests"],
        "workspace": str(root),
    }
    try:
        outcome = maybe_run_turn_tool_loop(
            flow,
            messages=[{"role": "user", "content": objective}],
            alias="local_default",
            reasoning_effort=ReasoningEffort.NONE,
            effective_mode="BUILD",
        )
        report["turn"] = {
            "state": outcome.stopped_reason,
            "steps": [s.tool_name for s in outcome.steps],
            "content": outcome.content,
        }
        selected = tuple(
            t
            for t in registry_tool_definitions(registry, mode="BUILD")
            if t.name in {"read_file", "search_repo", "run_tests"}
        )

        class MeteredCaller:
            def call_model(self, messages, alias, **kwargs):
                call(messages, alias, **kwargs)
                return caller.last_call_result

        transcript, executed, used, blocked, _history = _run_tool_mini_loop(
            MeteredCaller(),
            model_alias="local_default",
            registry=registry,
            tools=selected,
            system="Eres un investigador Nexo. Reune evidencia real.",
            user=objective,
            max_tool_iterations=4,
            max_tool_calls=6,
        )
        report["subagent"] = {"executed": executed, "used": used, "blocked": blocked, "transcript": transcript}
    finally:
        report["calls"] = metrics
        report["valid_percent"] = 100 * sum(m["valid"] for m in metrics) / max(1, len(metrics))
        records = ledger.recent(limit=100)
        report["ledger"] = [r.to_dict() for r in records]
        report["tool_success_percent"] = (
            100 * sum(r.ok and r.outcome != "skipped" for r in records) / max(1, len(records))
        )
        report["verified_test_passes"] = sum(r.tool_name == "run_tests" and r.outcome == "pass" for r in records)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(str(args.output), flush=True)


if __name__ == "__main__":
    main()
