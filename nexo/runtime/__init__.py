from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nexo.runtime.approvals import ApprovalGate as ApprovalGate
    from nexo.runtime.approvals import _paths_for_action as _paths_for_action
    from nexo.runtime.approvals import can_auto_approve_action as can_auto_approve_action
    from nexo.runtime.conflicts import DEFAULT_LOCK_CONFLICT_STRATEGY as DEFAULT_LOCK_CONFLICT_STRATEGY
    from nexo.runtime.conflicts import RuntimeConflictMixin as RuntimeConflictMixin
    from nexo.runtime.execution import JobExecutor as JobExecutor
    from nexo.runtime.lifecycle import RuntimeLifecycleMixin as RuntimeLifecycleMixin
    from nexo.runtime.product_state import RuntimeProductStateMixin as RuntimeProductStateMixin
    from nexo.runtime.reporting import RuntimeReportingMixin as RuntimeReportingMixin
    from nexo.runtime.scheduler import RuntimeScheduler as RuntimeScheduler
    from nexo.runtime.state import RuntimeSnapshot as RuntimeSnapshot
    from nexo.runtime.storage import JobStore as JobStore

# Leer un submodulo de datos (por ejemplo state) no carga los ejecutores.
_EXPORTS = {
    "ApprovalGate": "approvals",
    "JobExecutor": "execution",
    "JobStore": "storage",
    "RuntimeScheduler": "scheduler",
    "RuntimeSnapshot": "state",
    "RuntimeConflictMixin": "conflicts",
    "RuntimeReportingMixin": "reporting",
    "RuntimeProductStateMixin": "product_state",
    "RuntimeLifecycleMixin": "lifecycle",
    "DEFAULT_LOCK_CONFLICT_STRATEGY": "conflicts",
    "can_auto_approve_action": "approvals",
    "_paths_for_action": "approvals",
}
__all__ = [
    "ApprovalGate",
    "JobExecutor",
    "JobStore",
    "RuntimeScheduler",
    "RuntimeSnapshot",
    "RuntimeConflictMixin",
    "RuntimeReportingMixin",
    "RuntimeProductStateMixin",
    "RuntimeLifecycleMixin",
    "DEFAULT_LOCK_CONFLICT_STRATEGY",
    "can_auto_approve_action",
    "_paths_for_action",
]


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | _EXPORTS.keys())
