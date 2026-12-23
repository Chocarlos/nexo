from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nexo.llm_providers.base import ModelRequest, ProviderError
from nexo.llm_providers.llamacpp_provider import LlamaCppProvider


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke test opcional para llama.cpp.")
    parser.add_argument("--endpoint", default="http://127.0.0.1:8080")
    parser.add_argument("--model", default="smoke-model")
    args = parser.parse_args(argv)

    provider = LlamaCppProvider(
        alias="local_cpp",
        model=args.model,
        base_url=args.endpoint,
        timeout_seconds=20,
    )
    health = provider.healthcheck()
    if not health.available:
        print("SMOKE_SKIPPED")
        print(health.error or "llama.cpp no respondio")
        return 0

    try:
        response = provider.generate(
            ModelRequest(
                alias="local_cpp",
                model=args.model,
                messages=[
                    {
                        "role": "user",
                        "content": "Responde en JSON con {\"ok\": true, \"backend\": \"llamacpp\"}.",
                    }
                ],
                max_output_tokens=128,
                json_mode=True,
            )
        )
    except ProviderError as exc:
        print("SMOKE_FAILED")
        print(str(exc))
        return 1

    print("SMOKE_OK")
    print(response.content.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
