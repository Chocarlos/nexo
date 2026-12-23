from __future__ import annotations

import logging
import threading
from pathlib import Path

from nexo.http_handlers.engine_owner import engine_owner_for
from nexo.input_validation import optional_bool


def workspace_payload(handler) -> dict:
    root = handler._project_root()
    stack = []
    if (root / "pyproject.toml").exists() or (root / "requirements.txt").exists():
        stack.append("python")
    if (root / "package.json").exists():
        stack.append("node")
    try:
        from nexo.test_runner import TestFrameworkDetector

        detected = TestFrameworkDetector().detect(root)
        test_command = " ".join(detected.default_command)
    except Exception:
        test_command = ""
    return {
        "root": str(root),
        "detected_stack": ", ".join(stack) or "unknown",
        "test_command": test_command,
        "config_files": [
            name
            for name in ("pyproject.toml", "models.yaml", "risk_policy.yaml", "package.json")
            if (root / name).exists()
        ],
    }


def active_runtime_work(handler, logger: logging.Logger) -> dict[str, object]:
    from nexo.jobs import ACTIVE_JOB_STATUSES

    active_jobs: list[str] = []
    try:
        for job in handler.runtime.list_jobs():
            if job.status in ACTIVE_JOB_STATUSES:
                active_jobs.append(job.job_id)
    except Exception:
        logger.warning("No se pudieron leer los jobs activos del runtime", exc_info=True)
    locks: list[str] = []
    lock_mgr = getattr(handler.runtime, "workspace_locks", None)
    if lock_mgr is not None:
        try:
            locks = [f"{lk.target}({lk.mode})" for lk in lock_mgr.list_locks()]
        except Exception:
            logger.warning("No se pudieron leer los workspace locks", exc_info=True)
            locks = []
    return {"active_jobs": active_jobs, "locks": locks}


def open_workspace(handler, body: dict, logger: logging.Logger) -> dict:
    raw_path = str(body.get("path", "")).strip()
    if not raw_path:
        raise ValueError("path requerido")
    if ".." in raw_path.replace("\\", "/").split("/"):
        raise ValueError("path traversal no permitido")
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = (handler._project_root() / candidate).resolve()
    else:
        candidate = candidate.resolve()
    if not candidate.exists() or not candidate.is_dir():
        raise ValueError("el path no existe o no es un directorio")
    from nexo.active_repos import default_active_repo_registry

    blocked = default_active_repo_registry().check_project_open(candidate)
    if blocked:
        raise ValueError(blocked)

    active = active_runtime_work(handler, logger)
    force = optional_bool(body, "force", default=False)
    if (active["active_jobs"] or active["locks"]) and not force:
        return {
            "workspace_root": str(candidate),
            "opened": False,
            "deferred": True,
            "conflict": True,
            "reason": "hay misiones activas o locks; reapertura diferida para no corromper el workspace",
            "active": active,
            "hint": "espera a que terminen, cancelalas, o reintenta con force=true bajo tu responsabilidad",
        }

    reloaded = reload_engine_for(handler, candidate)
    result = {
        "workspace_root": str(candidate),
        "opened": True,
        "hot_reloaded": reloaded,
        "active_at_open": active,
    }
    if not reloaded:
        result["note"] = (
            "workspace_root actualizado; el engine no estaba cableado para hot-reload, "
            "se reinicializa en el siguiente arranque"
        )
    return result


def reload_engine_for(handler, candidate: Path) -> bool:
    owner = engine_owner_for(handler)
    engine = handler.engine
    if engine is None:
        owner.set_workspace_root(candidate)
        return False
    # Construir primero: si falla, engine, runtime, raiz y tick siguen siendo los de A.
    try:
        from dataclasses import replace as _replace

        from nexo.core import ChatbotEngine

        new_settings = _replace(engine.settings, workspace_path=candidate)
        new_engine = ChatbotEngine._create_for_project(
            new_settings,
            candidate,
            resume_jobs=False,
            refresh_inventory=False,
        )
        owner.adopt_engine(new_engine, candidate)
    except Exception as exc:
        raise ValueError(f"no se pudo reinicializar el engine: {exc}") from exc
    inventory = getattr(new_engine, "inventory", None)
    refresh = getattr(inventory, "refresh", None)
    if callable(refresh):
        # Inventory.refresh() is protected by ProjectInventory's RLock. Keep
        # it out of the HTTP critical path because atomic fsyncs can be slow on
        # Windows, while the new engine can already serve the workspace.
        threading.Thread(
            target=refresh,
            name="nexo-inventory-refresh",
            daemon=True,
        ).start()
    return True
