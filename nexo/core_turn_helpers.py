from __future__ import annotations

from typing import Any


def job_affected_paths_from_interpretation(interpretation: Any) -> tuple[str, ...]:
    paths: list[str] = []
    for group in (interpretation.target_paths, interpretation.reference_paths, interpretation.output_paths):
        for path in group:
            if path and path not in paths:
                paths.append(path)
    return tuple(paths)


def job_affected_paths_from_cycle(
    interpretation: Any,
    pipeline_run: Any | None,
    pending_patch: Any | None,
) -> tuple[str, ...]:
    paths = list(job_affected_paths_from_interpretation(interpretation))
    if pipeline_run:
        for group in (
            pipeline_run.plan.read_targets,
            pipeline_run.executed_read_targets,
            pipeline_run.interpretation.output_paths,
        ):
            for path in group:
                if path and path not in paths:
                    paths.append(path)
    if pending_patch:
        for path in pending_patch.paths:
            if path and path not in paths:
                paths.append(path)
    return tuple(paths)
