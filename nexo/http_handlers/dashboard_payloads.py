from __future__ import annotations

from nexo.dashboard import DashboardBuilder, DashboardViewModel
from nexo.metrics import MetricsCollector
from nexo.run_tree import build_run_tree


def dashboard_view(handler):
    return DashboardViewModel.from_runtime(
        handler.runtime,
        project_root=handler._project_root(),
        graph_snapshot=handler._graph_status_payload(),
    )


def observability_payload(handler) -> dict:
    data_dir = handler.runtime.job_store.jobs_dir.parent
    collector = MetricsCollector(data_dir=data_dir)
    metrics = collector.collect()
    return DashboardBuilder(
        runtime=handler.runtime,
        metrics=metrics,
        project_name=data_dir.name,
        project_root=handler._project_root(),
        data_dir=data_dir,
        graph_snapshot=handler._graph_status_payload(),
    ).observability_snapshot()


def run_tree_payload(handler) -> dict:
    return build_run_tree(handler.runtime)
