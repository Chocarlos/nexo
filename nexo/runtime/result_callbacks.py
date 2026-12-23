"""Guards comunes para resultados tardios y mutaciones cross-runtime."""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any, TypeVar, cast

from nexo.jobs import AgentJob, JobStatus

LOGGER = logging.getLogger(__name__)
F = TypeVar("F", bound=Callable[..., object])
_TERMINAL_STATUSES = frozenset(
    {
        JobStatus.COMPLETED.value,
        JobStatus.FAILED.value,
        JobStatus.BLOCKED.value,
        JobStatus.CANCELLED.value,
    }
)
_HUMAN_DECISION_STATUSES = frozenset(
    {
        JobStatus.AWAITING_APPROVAL.value,
        JobStatus.AWAITING_USER_DECISION.value,
    }
)


def store_synchronized(method: F) -> F:
    """Protege un read-modify-write también entre procesos/runtimes."""

    @functools.wraps(method)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        with self.job_store.mutation_guard():
            return method(self, *args, **kwargs)

    return cast(F, wrapper)


def guard_result_callback(
    job: AgentJob,
    *,
    callback_name: str,
    approval_confirmed: bool = False,
) -> bool:
    """Evita reanimar/mutar jobs esperando humano o ya terminales."""

    if (
        approval_confirmed
        and callback_name == "patch"
        and job.status == JobStatus.AWAITING_APPROVAL.value
        and job.pending_patch
    ):
        return True
    if job.status in _HUMAN_DECISION_STATUSES:
        raise ValueError(f"El job espera una decision humana; el {callback_name} no puede reanudarlo ni cerrarlo.")
    if job.status in _TERMINAL_STATUSES:
        LOGGER.warning(
            "%s: callback tardio ignorado para job terminal %s (status=%s)",
            callback_name,
            job.job_id,
            job.status,
        )
        return False
    return True
