from nexo.commands.base import CommandContext, CommandResult
from nexo.model_benchmark import render_benchmark_summary, run_backend_benchmark


def handle_model_benchmark(context: CommandContext) -> CommandResult:
    if not context.provider_registry:
        return CommandResult(handled=True, user_message="Registry de providers no disponible.")
    output_path = context.provider_registry.benchmark_path(data_dir=context.project_context.profile.data_dir)
    allow_cloud = bool(context.model_caller and context.model_caller._cloud_fallback_allowed_for_attempt())
    payload = run_backend_benchmark(
        providers=context.provider_registry,
        registry=context.model_registry,
        output_path=output_path,
        allow_cloud=allow_cloud,
    )
    return CommandResult(
        handled=True,
        user_message=render_benchmark_summary(payload),
        memory_note="Se ejecutó el benchmark local de backends.",
    )
