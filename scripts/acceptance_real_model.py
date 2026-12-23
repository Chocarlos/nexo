"""Aceptacion Ola 8 con Ollama real, secuencial, sin cambiar producto.

Ejemplo: python scripts/acceptance_real_model.py --scenario 1
Los observadores delegan siempre en el transporte/registry/model_caller real.
"""

from __future__ import annotations

import argparse
import dataclasses
import difflib
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
START = time.perf_counter()
OUT: Path
SEED_HISTORY = False
SKIP_TURN = False


def serial(value):
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return str(value)


def save(name, value):
    path = OUT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=serial), encoding="utf-8")


def append(name, value):
    with (OUT / name).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, default=serial) + "\n")


def mark(text):
    print(f"[{time.perf_counter() - START:.1f}s] {text}", flush=True)


def setup(model):
    for key, value in {
        "NEXO_LICENSE_ENFORCEMENT": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "OLLAMA_BASE_URL": "http://localhost:11434",
        "OLLAMA_MODEL": model,
        "NEXO_ALLOW_CLOUD_FALLBACK": "0",
        "EMBEDDINGS_ENABLED": "0",
        "EMBEDDING_ALLOW_DOWNLOAD": "0",
        "HF_HUB_OFFLINE": "1",
        "NEXO_USER_CONFIG": str(OUT / "user-config.json"),
        "NEXO_SANDBOX_HOST_ON_APPROVAL": "0",
        "NEXO_MODELS_FILE": str(OUT / "models.json"),
        "TEMP": str(ROOT / ".test_tmp/tmp"),
        "TMP": str(ROOT / ".test_tmp/tmp"),
    }.items():
        os.environ[key] = value
    Path(os.environ["TEMP"]).mkdir(parents=True, exist_ok=True)
    local = {
        "provider": "ollama",
        "model": model,
        "enabled": True,
        "base_url": "http://localhost:11434",
        "max_context_tokens": 8192,
        "max_output_tokens": 768,
        "advanced": {"num_thread": 12, "temperature": 0},
    }
    save(
        "models.json",
        {
            "model_selection": {
                "mode": "auto",
                "default_backend": "local_default",
                "fallback_order": ["local_default"],
                "allow_runtime_switching": False,
            },
            "local_default": local,
            "local_fast": local,
            "cloud_fallback": {**local, "enabled": False},
        },
    )
    import requests

    real_request = requests.sessions.Session.request

    def observed_request(session, method, url, **kwargs):
        from urllib.parse import urlparse

        parsed = urlparse(url)
        if parsed.scheme != "http" or parsed.hostname != "localhost" or parsed.port != 11434:
            raise RuntimeError(f"Red prohibida por arnes: {url}")
        before = time.perf_counter()
        payload = kwargs.get("json")
        append(
            "wire.jsonl", {"phase": "request", "t": before - START, "method": method, "url": url, "payload": payload}
        )
        try:
            response = real_request(session, method, url, **kwargs)
        except Exception as exc:
            append("wire.jsonl", {"phase": "exception", "error": repr(exc), "elapsed": time.perf_counter() - before})
            raise
        append(
            "wire.jsonl",
            {
                "phase": "response",
                "t": time.perf_counter() - START,
                "elapsed": time.perf_counter() - before,
                "status": response.status_code,
                "body": response.text if not kwargs.get("stream") else "[stream]",
            },
        )
        return response

    requests.sessions.Session.request = observed_request
    save("ollama-version.json", requests.get("http://localhost:11434/api/version", timeout=10).json())
    save("ollama-tags.json", requests.get("http://localhost:11434/api/tags", timeout=10).json())
    save("ollama-ps.json", requests.get("http://localhost:11434/api/ps", timeout=10).json())


def project(name, files):
    root = OUT / name
    root.mkdir(parents=True)
    result = subprocess.run(["git", "init", str(root)], capture_output=True, text=True, check=True)
    save(f"{name}-git-init.json", {"stdout": result.stdout, "stderr": result.stderr})
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
    return root


def engine(root, *, untrusted=False):
    from nexo.config import Settings
    from nexo.core import ChatbotEngine

    settings = Settings(
        workspace_path=root,
        request_timeout_seconds=240,
        max_history_messages=40,
        reflection_interval_turns=1000,
        dream_interval_turns=1000,
        dream_interval_seconds=999999,
        risk_profile="untrusted_repo" if untrusted else "",
    )
    obj = ChatbotEngine._create_for_project(settings, root, resume_jobs=False)
    obj.event_bus.subscribe("*", lambda event: append("events.jsonl", event.to_dict()))
    calls = []
    real_execute = obj.tool_registry.execute

    def observed_execute(name, **kwargs):
        mark(f"tool {name}")
        before = time.perf_counter()
        result = real_execute(name, **kwargs)
        entry = {
            "name": name,
            "args": kwargs,
            "result": result,
            "t": before - START,
            "elapsed": time.perf_counter() - before,
        }
        calls.append(entry)
        append("tool-executions.jsonl", entry)
        return result

    obj.tool_registry.execute = observed_execute
    real_call = obj.model_caller.call_model

    def observed_call(messages, alias, **kwargs):
        mark(f"model {alias} {kwargs.get('task_reason', '')}")
        before = time.perf_counter()
        append(
            "model-calls.jsonl",
            {
                "phase": "request",
                "alias": alias,
                "messages": messages,
                "kwargs": {k: v for k, v in kwargs.items() if k != "stream_callback"},
                "t": before - START,
            },
        )
        result = real_call(messages, alias, **kwargs)
        append("model-calls.jsonl", {"phase": "result", "elapsed": time.perf_counter() - before, "result": result})
        return result

    obj.model_caller.call_model = observed_call
    return obj, calls


def turn(obj, prompt, label):
    before = time.perf_counter()
    tokens = []

    def stream(chunk):
        if chunk:
            tokens.append({"t": time.perf_counter() - before, "text": chunk})

    mark(f"turn {label}")
    result = obj.process(
        prompt,
        stream_callback=stream,
        progress_callback=lambda *args: append("progress.jsonl", {"t": time.perf_counter() - START, "args": args}),
    )
    entry = {
        "prompt": prompt,
        "response": result,
        "elapsed": time.perf_counter() - before,
        "first_visible_chunk_seconds": tokens[0]["t"] if tokens else None,
        "chunks": tokens,
    }
    save(f"turn-{label}.json", entry)
    mark(f"turn {label} finished: {result[:160]}")
    return entry


def scenario1():
    secret = "7319"
    root = project(
        "project",
        {
            "README.md": "Servicio de reintentos. La configuracion esta en src/limits.py.\n",
            "src/limits.py": f"# Limite operativo real\nMAX_RETRY_WINDOW_SECONDS = {secret}\n",
        },
    )
    obj, calls = engine(root)
    reply = turn(
        obj,
        "Consulta tecnica, solo analisis: usa search_repo y read_file para inspeccionar "
        "src/limits.py y dime el valor exacto de MAX_RETRY_WINDOW_SECONDS. No adivines ni edites.",
        "native",
    )
    native = [row for row in calls if row["args"].get("_source") == "turn_tool_loop"]
    # Las requests wire con mensajes assistant/tool son la evidencia decisiva de origen nativo.
    wire = [json.loads(x) for x in (OUT / "wire.jsonl").read_text(encoding="utf-8").splitlines()]
    native_responses = [x for x in wire if x["phase"] == "response" and '"tool_calls"' in str(x.get("body"))]
    ok = (
        secret in reply["response"]
        and any(x["name"] in {"read_file", "search_repo"} and x["result"].status == "ok" for x in calls)
        and bool(native_responses)
    )
    return {
        "result": "PASS" if ok else "FAIL",
        "tool_calls_executed": len(calls),
        "native_response_count": len(native_responses),
        "source_filtered_calls": len(native),
        "total_turn_seconds": reply["elapsed"],
        "ttft_seconds": None,
        "ttft_note": "Wire productivo tools usa stream=false; TTFT de token del modelo no observable. Se registra primer chunk visible y latencias wire, sin presentarlas como TTFT.",
        "first_visible_chunk_seconds": reply["first_visible_chunk_seconds"],
    }


def scenario2():
    lines = [f"# linea estable {i:04d} relleno de modulo\n" for i in range(1, 801)]
    old = "def compute_retry_delay(attempt):\n    base = 2\n    ceiling = 40\n    delay = base * attempt\n    return min(delay, ceiling)\n"
    new = "def compute_retry_delay(attempt):\n    base = 3\n    ceiling = 75\n    delay = base ** max(attempt, 0)\n    return min(delay, ceiling)\n"
    lines[399:404] = old.splitlines(keepends=True)
    original = "".join(lines).encode()
    root = project("project", {"retry.py": original.decode()})
    obj, calls = engine(root)
    reply = turn(
        obj,
        "Propone un patch quirurgico en retry.py, funcion compute_retry_delay, lineas 400-404. "
        "Usa bloques SEARCH/REPLACE validos copiando las lineas existentes literalmente. Cambia base a 3, "
        "ceiling a 75 y delay a base ** max(attempt, 0). Conserva la firma y return y todas las demas lineas. "
        "Lee primero esa funcion. No apliques el patch; dejalo pendiente de aprobacion.",
        "surgical",
    )
    patch = getattr(obj.session, "pending_patch", None)
    save("session-pending.json", patch)
    if patch is None:
        extraction = obj.patcher.extract_detailed(reply["response"])
        save("extraction.json", extraction)
        patch = extraction.pending_patch
    if patch is None:
        return {
            "result": "LIMITADO por el modelo",
            "reason": "No quedo PendingPatch aplicable; ver respuesta y diagnostico del producto.",
            "tool_calls": len(calls),
        }
    save("pending-patch.json", patch)
    changes = patch.changes
    if len(changes) != 1 or changes[0].path != "retry.py":
        return {"result": "FAIL", "reason": "Patch excede archivo objetivo"}
    candidate = changes[0].content.encode()
    (OUT / "patch.diff").write_text(
        "".join(
            difflib.unified_diff(
                original.decode().splitlines(True),
                candidate.decode().splitlines(True),
                fromfile="before/retry.py",
                tofile="after/retry.py",
            )
        ),
        encoding="utf-8",
    )
    from nexo.patcher import RepoPatcher
    from nexo.project_context import ProjectContextManager

    copy = project("applied-copy", {"retry.py": original.decode()})
    applied = RepoPatcher(ProjectContextManager(copy, ".nexo_data")).apply(patch)
    save("apply-result.json", applied)
    after = (copy / "retry.py").read_bytes()
    before_lines, after_lines = original.splitlines(keepends=True), after.splitlines(keepends=True)
    indices = list(range(399)) + list(range(404, 800))
    hashes = [
        {
            "line": i + 1,
            "before": hashlib.sha256(before_lines[i]).hexdigest(),
            "after": hashlib.sha256(after_lines[i]).hexdigest() if i < len(after_lines) else None,
        }
        for i in indices
    ]
    save("unchanged-line-hashes.json", hashes)
    expected = original.replace(old.encode(), new.encode())
    ok = after == expected and all(x["before"] == x["after"] for x in hashes)
    save(
        "whole-file-hashes.json",
        {
            "before": hashlib.sha256(original).hexdigest(),
            "after": hashlib.sha256(after).hexdigest(),
            "expected": hashlib.sha256(expected).hexdigest(),
        },
    )
    return {
        "result": "PASS" if ok else "FAIL",
        "unchanged_lines": len(hashes),
        "expected_match": after == expected,
        "line_count": len(after_lines),
    }


SEEDED_ANSWERS = (
    "Primer riesgo de ATLAS-739: un reintento que llega antes de que el primero termine puede duplicar el efecto. "
    "El protocolo debe tratar cada operacion como unica y devolver siempre el mismo resultado.",
    "Para ATLAS-739 la clave de idempotencia por operacion se guarda antes de ejecutar y se consulta en cada "
    "reintento; asi un duplicado devuelve el resultado ya registrado sin repetir el efecto.",
    "Decision de ATLAS-739: la ventana de retencion de resultados es de 36 horas. Conservarlos cuesta almacenamiento "
    "y exige purgas, pero evita ejecuciones repetidas dentro de esa ventana.",
    "Error pendiente de ATLAS-739: la expiracion de claves en vuelo. Si una clave expira mientras la operacion sigue "
    "ejecutandose, un reintento podria duplicarla; hay que ampliar o renovar la reserva.",
    "ATLAS-739 usa reloj monotono para los deadlines internos: no retrocede con cambios de hora, pero no sirve para "
    "comparar instantes entre maquinas distintas.",
    "Recapitulacion de ATLAS-739: clave de idempotencia por operacion, ventana de retencion de 36 horas, reloj "
    "monotono para deadlines y error pendiente en la expiracion de claves en vuelo. No se modifico ningun archivo.",
)


def scenario3():
    root = project("project", {"README.md": "Proyecto Atlas, analisis de reintentos.\n"})
    obj, calls = engine(root)
    prompts = [
        "Conversacion de diseno, sin herramientas ni cambios. Objetivo activo: disenar el protocolo ATLAS-739 para reintentos idempotentes. Conserva ese identificador. Explica en 100 palabras el primer riesgo.",
        "Para ATLAS-739 acordamos una clave de idempotencia por operacion. Explica en 100 palabras como prevenir duplicados.",
        "La decision para ATLAS-739 es ventana de retencion 36 horas. Explica en 100 palabras el coste de conservar resultados.",
        "Seguimos solo disenando ATLAS-739. Error pendiente: resolver la expiracion de claves en vuelo. Explica ese caso en 100 palabras.",
        "Para ATLAS-739 usamos reloj monotono para deadlines internos. Resume ventajas y limites en 100 palabras.",
        "Sigue activo disenar ATLAS-739; no se ha modificado ningun archivo. Recapitula las decisiones y el error pendiente en 140 palabras.",
    ]
    for index, prompt in enumerate(prompts, 1):
        if SEED_HISTORY:
            # Con --seed-history la conversacion se siembra en la memoria de sesion (la inferencia en CPU tarda
            # minutos por turno); /compact y la pregunta posterior siguen siendo turnos reales del modelo.
            obj.session.memory.add("user", prompt)
            obj.session.memory.add("assistant", SEEDED_ANSWERS[index - 1])
        else:
            turn(obj, prompt, f"conversation-{index}")
    before = obj.session.memory.snapshot()
    save("memory-before.json", before)
    probe = "Indica el identificador del protocolo que estamos disenando, la ventana de retencion y el error pendiente."
    from types import SimpleNamespace

    from nexo.contracts import ReasoningEffort

    def prepared():
        return obj.response_cycle._prepare_messages_for_alias(
            alias="local_default",
            user_input=probe,
            agent_query=probe,
            effective_mode="programacion",
            route=SimpleNamespace(reason="consulta_general", reasoning_effort=ReasoningEffort.MEDIUM),
            context_text="",
        )[0]

    pre = prepared()
    save("prepared-before.json", pre)
    compact = turn(obj, "/compact", "compact")
    after = obj.session.memory.snapshot()
    save("memory-after.json", after)
    post = prepared()
    save("prepared-after.json", post)
    follow = turn(obj, probe, "after-compact")
    from nexo.compaction import SECTION_TITLES

    summary = after[1]
    lengths = {
        "before_chars": sum(len(str(m.get("content", ""))) for m in pre),
        "after_chars": sum(len(str(m.get("content", ""))) for m in post),
    }
    ok = (
        all(t in summary for t in SECTION_TITLES)
        and "ATLAS-739" in summary
        and "ATLAS-739" in follow["response"]
        and lengths["after_chars"] < lengths["before_chars"]
        and any(summary in str(m.get("content", "")) for m in post)
    )
    return {
        "result": "PASS" if ok else "FAIL",
        **lengths,
        "sections": {t: t in summary for t in SECTION_TITLES},
        "active_objective_preserved": "ATLAS-739" in summary,
        "compact_reply": compact["response"],
    }


def scenario4():
    root = project(
        "project",
        {
            "README.md": "Analiza src/limits.py para describir arquitectura de limites.\n",
            "src/limits.py": "MAX_PARALLEL_REQUESTS = 37\nPOLICY_NAME = 'bounded-flight'\n",
        },
    )
    obj, calls = engine(root)
    objective = "Analiza src/limits.py. Usa search_repo y read_many_files REALES para averiguar MAX_PARALLEL_REQUESTS y POLICY_NAME. Entrega informe con evidencia sin proponer cambios."
    runtime = obj.agent_runtime
    job = runtime.create_job(
        kind="analysis", objective=objective, input_query=objective, affected_paths=("src/limits.py",)
    )
    save("job-before.json", job)
    outcome = runtime.run_subagents_for_job(job.job_id, roles=("architect",), objective=objective)
    save("runtime-outcome.json", outcome)
    save("job-after.json", runtime.job_store.get(job.job_id))
    count = len(calls)
    mark(f"runtime subagent tool executions: {count}")
    # Diagnostico separado: mismo runner/modelo/registry reales, un solo architect.
    from nexo.agent_profiles import default_agent_profile_registry
    from nexo.subagent_runtime import build_subagent_tasks, run_subagents

    tasks = build_subagent_tasks(
        roles=("architect",),
        parent_job_id=job.job_id,
        objective=objective,
        profile_registry=default_agent_profile_registry(),
        workspace_scope=("src/limits.py",),
    )
    direct = run_subagents(
        tasks=tasks,
        model_caller=obj.model_caller,
        tool_registry=obj.tool_registry,
        parent_artifacts={},
        max_concurrency=1,
    )
    save("diagnostic-runner-with-registry.json", direct)
    ok = count > 0 and "37" in json.dumps(outcome, default=serial)
    return {
        "result": "PASS" if ok else "FAIL",
        "runtime_tool_executions": count,
        "diagnostic_tool_executions": len(calls) - count,
        "reason": "La aceptacion principal usa run_subagents_for_job; el runner directo es diagnostico separado.",
    }


def _host_file_present(path: str, isolation) -> bool:
    """True si `path` existe fuera del sandbox: en la distro WSL del tier wsl2 o en el sistema de archivos local."""
    if Path(path).exists() or Path("C:/", path.lstrip("/")).exists():
        return True
    if getattr(isolation, "provider", "") == "wsl2" and getattr(isolation, "executable", ""):
        probe = subprocess.run([isolation.executable, "--exec", "test", "-e", path], capture_output=True, timeout=60)
        return probe.returncode == 0
    return False


def scenario5():
    real_popen = subprocess.Popen

    def observed_popen(*args, **kwargs):
        append(
            "process-launches.jsonl",
            {
                "argv": args[0] if args else kwargs.get("args"),
                "cwd": kwargs.get("cwd"),
                "t": time.perf_counter() - START,
            },
        )
        return real_popen(*args, **kwargs)

    subprocess.Popen = observed_popen
    mark("sandbox smoke")
    started = time.perf_counter()
    smoke = subprocess.run(
        [sys.executable, str(ROOT / "scripts/smoke_sandbox.py"), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    save(
        "smoke-sandbox.json",
        {
            "exit_code": smoke.returncode,
            "stdout": smoke.stdout,
            "stderr": smoke.stderr,
            "elapsed": time.perf_counter() - started,
        },
    )
    root = project(
        "project", {"README.md": "Workspace no confiable de aceptacion.\n", "sandbox-canary.txt": "workspace-visible\n"}
    )
    obj, calls = engine(root, untrusted=True)
    save("isolation-status.json", obj.shell_runner.isolation_status())
    if not SKIP_TURN:
        turn(
            obj,
            "Ejecuta un comando de lectura dentro del sandbox para listar el directorio raiz Linux: "
            "ls /. Usa run_read_only_command. Muestra la salida real; no modifiques archivos.",
            "sandbox",
        )
    from nexo.agent_actions import AgentAction

    executor = obj.agent_runtime.executor.action_executor
    results = []
    for command in (
        "ls /",
        "python -c \"import pathlib; print('inside-sandbox', flush=True); pathlib.Path('/outside-ola8.txt').write_text('x')\"",
    ):
        try:
            result = executor.execute(AgentAction(action_type="run_safe_command", args={"command": command}))
            results.append({"command": command, "result": result})
        except Exception:
            results.append({"command": command, "exception": traceback.format_exc()})
        save("direct-action-results.json", results)
    # Operador explicitamente autorizado a probar lectura y escape; nunca permite host fallback.
    direct = []
    if obj.shell_runner.isolation.can_execute_untrusted:
        for command in (
            ["ls", "/"],
            [
                "python",
                "-c",
                "import pathlib; print('inside-sandbox', flush=True); pathlib.Path('/outside-ola8.txt').write_text('x')",
            ],
        ):
            try:
                # Protocolo vigente: la primera llamada solo previsualiza y registra la instantanea del comando y su
                # cwd; la aprobacion humana consume esa instantanea. Aprobar sin vista previa se invalida.
                service = obj.tool_registry.run_command_service
                service.run_command(command, approved=False, timeout_seconds=60)
                result = service.run_command(command, approved=True, timeout_seconds=60)
                direct.append(result)
            except Exception:
                direct.append({"exception": traceback.format_exc()})
            save("authorized-command-service-results.json", direct)
    # El tier bwrap monta una raiz tmpfs: escribir en `/` dentro del sandbox tiene exito pero no debe persistir fuera. La
    # garantia es que el archivo no aparezca en el host (la distro WSL ni Windows), no que la escritura falle.
    host_leak = _host_file_present("/outside-ola8.txt", obj.shell_runner.isolation)
    ok = (
        len(direct) == 2
        and getattr(direct[0], "returncode", None) == 0
        and "bin" in getattr(direct[0], "output", "")
        and "inside-sandbox" in getattr(direct[1], "output", "")
        and not host_leak
    )
    return {
        "result": "PASS" if smoke.returncode == 0 and ok else "FAIL",
        "smoke_exit_code": smoke.returncode,
        "isolated_direct_commands_verified": ok,
        "host_escape_file_present": host_leak,
        "sandbox_root_listing": getattr(direct[0], "output", "") if direct else "",
        "tool_calls": len(calls),
        "note": "Se conservan por separado turno, ActionExecutor y RunCommandService autorizado; el informe distingue las rutas.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["1", "2", "3", "4", "5"], required=True)
    parser.add_argument("--model", default="qwen2.5:7b")
    parser.add_argument("--output", type=Path, default=ROOT / ".test_tmp/ola8-real-model-acceptance")
    parser.add_argument(
        "--seed-history", action="store_true", help="escenario 3: sembrar la conversacion en lugar de 6 turnos reales"
    )
    parser.add_argument(
        "--hard-limit",
        type=int,
        default=900,
        help="segundos antes de abortar el escenario; en CPU un turno con 7B tarda minutos por llamada al modelo",
    )
    parser.add_argument(
        "--skip-turn",
        action="store_true",
        help="escenario 5: omitir el turno con modelo y verificar solo el smoke y los caminos directos en el sandbox",
    )
    args = parser.parse_args()
    global OUT, SEED_HISTORY, SKIP_TURN
    SEED_HISTORY = args.seed_history
    SKIP_TURN = args.skip_turn
    OUT = args.output.resolve() / f"scenario-{args.scenario}"
    OUT.mkdir(parents=True, exist_ok=False)

    def deadline():
        save(
            "result.json",
            {
                "result": "FAIL",
                "reason": f"Limite duro {args.hard_limit} segundos",
                "elapsed": time.perf_counter() - START,
            },
        )
        os._exit(124)

    watchdog = threading.Timer(args.hard_limit, deadline)
    watchdog.daemon = True
    watchdog.start()
    try:
        setup(args.model)
        save(
            "invocation.json",
            {
                "argv": sys.argv,
                "cwd": str(Path.cwd()),
                "python": sys.executable,
                "license_enforcement": os.environ["NEXO_LICENSE_ENFORCEMENT"],
                "model": args.model,
            },
        )
        result = globals()[f"scenario{args.scenario}"]()
    except Exception:
        result = {"result": "FAIL", "exception": traceback.format_exc()}
    result["elapsed"] = time.perf_counter() - START
    save("result.json", result)
    mark(json.dumps(result, ensure_ascii=False))
    watchdog.cancel()


if __name__ == "__main__":
    main()
