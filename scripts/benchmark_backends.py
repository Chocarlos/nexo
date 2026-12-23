from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.model_benchmark import render_benchmark_summary, run_backend_benchmark


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark local de backends de modelo de Nexo.")
    parser.add_argument(
        "--workspace",
        default="",
        help="Workspace a usar. Si se omite, usa NEXO_WORKSPACE (o CHATBOT_WORKSPACE) o el directorio actual.",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Ruta de salida JSON. Si se omite, usa la carpeta de datos del workspace (.nexo_data o la heredada .chatbot_data)/<project-id>/benchmarks/model_backends.json.",
    )
    args = parser.parse_args(argv)

    if args.workspace:
        workspace = Path(args.workspace).resolve()
        settings = Settings(workspace_path=workspace)
        engine = ChatbotEngine._create_for_project(settings, workspace)
    else:
        engine = ChatbotEngine.create()

    providers = getattr(engine, "provider_registry", None)
    registry = getattr(engine, "model_registry", None)
    if providers is None or registry is None:
        print("No pude inicializar el runtime de modelos.")
        return 1

    output_path = (
        Path(args.output).resolve()
        if args.output
        else providers.benchmark_path(data_dir=engine.project_context.profile.data_dir)
    )
    payload = run_backend_benchmark(
        providers=providers,
        registry=registry,
        output_path=output_path,
    )
    print(render_benchmark_summary(payload))
    print(f"\nGuardado en: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
