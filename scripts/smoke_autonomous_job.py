from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nexo.agent_actions import AgentAction  # noqa: E402
from nexo.config import Settings  # noqa: E402
from nexo.core import ChatbotEngine  # noqa: E402
from nexo.jobs import JobStatus  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test live de un job autonomo con Ollama local.")
    parser.add_argument("--workspace", default=".", help="Proyecto a abrir.")
    parser.add_argument("--objective", default="Inspecciona README.md y cierra con un reporte breve.")
    parser.add_argument(
        "--live-planner",
        action="store_true",
        help="Usa el planner/decider LLM real. Por defecto se usa un plan deterministico para evitar flakes.",
    )
    parser.add_argument("--max-ticks", type=int, default=8)
    args = parser.parse_args()

    base_url = Settings().ollama_base_url.rstrip("/")
    try:
        requests.get(f"{base_url}/api/tags", timeout=4).raise_for_status()
    except requests.RequestException as exc:
        print(f"SMOKE_SKIPPED: Ollama no disponible en {base_url}: {exc}")
        return 0

    root = Path(args.workspace).resolve()
    engine = ChatbotEngine._create_for_project(Settings(workspace_path=root), root)
    artifacts: dict[str, object] = {"llm_token_budget": 12000}
    if not args.live_planner:
        artifacts["actions"] = [
            AgentAction(action_type="read_file", args={"path": "README.md"}).to_dict(),
            AgentAction(
                action_type="final_report",
                args={"body": "Smoke autonomo: README.md inspeccionado y reporte final emitido."},
            ).to_dict(),
        ]
    job = engine.agent_runtime.create_job(
        kind="debug",
        objective=args.objective,
        input_query=args.objective,
        autonomous=True,
        priority=5,
        artifacts=artifacts,
    )
    print(f"SMOKE_JOB: {job.job_id}")
    final = job
    for _ in range(max(1, args.max_ticks)):
        engine.agent_runtime.tick()
        final = engine.agent_runtime.get_job(job.job_id)
        print(f"{final.job_id} status={final.status} reason={final.blocked_reason or final.final_result[:80]}")
        if final.status in {
            JobStatus.COMPLETED.value,
            JobStatus.BLOCKED.value,
            JobStatus.FAILED.value,
            JobStatus.AWAITING_APPROVAL.value,
            JobStatus.CANCELLED.value,
        }:
            break
        time.sleep(0.1)
    return 0 if final.status == JobStatus.COMPLETED.value else 1


if __name__ == "__main__":
    sys.exit(main())
