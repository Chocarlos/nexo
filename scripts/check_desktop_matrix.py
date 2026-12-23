"""Validate the six native Desktop build targets and packaging surface.

Also emits the GitHub Actions matrix for the ``desktop`` job of
``.github/workflows/tests.yml`` so the runner list has a single source:
targets with ``"ci": "push"`` run on every push/PR; ``"ci": "manual"`` targets
only run through ``workflow_dispatch`` with ``phase=desktop-<id>``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MATRIX_PATH = REPO_ROOT / "desktop" / "target-matrix.json"
CI_MODES = ("push", "manual")
MANUAL_PHASE_PREFIX = "desktop-"


def validate_matrix(path: Path = MATRIX_PATH) -> list[dict[str, str]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    targets = payload.get("targets")
    if payload.get("schema") != "nexo.desktop_target_matrix" or not isinstance(targets, list):
        raise ValueError("matriz Desktop invalida")
    expected = {
        (platform, architecture) for platform in ("windows", "macos", "linux") for architecture in ("x64", "arm64")
    }
    actual = {(item.get("platform"), item.get("architecture")) for item in targets if isinstance(item, dict)}
    if len(targets) != 6 or actual != expected:
        raise ValueError(f"la matriz debe contener exactamente las seis combinaciones: {actual}")
    ids = [item.get("id") for item in targets]
    if len(set(ids)) != len(ids) or any(not item.get("runner") or not item.get("minimum_os") for item in targets):
        raise ValueError("la matriz Desktop requiere ids unicos, runner y minimum_os")
    if any(item.get("ci") not in CI_MODES for item in targets):
        raise ValueError(f"cada target Desktop declara ci en {CI_MODES}")
    config = (REPO_ROOT / "desktop" / "electron-builder.yml").read_text(encoding="utf-8")
    for section in ("win:", "mac:", "linux:"):
        if section not in config:
            raise ValueError(f"electron-builder sin target {section}")
    sidecar = (REPO_ROOT / "scripts" / "build_desktop_sidecar.py").read_text(encoding="utf-8")
    if "resources/bin" not in sidecar or "_platform_dir" not in sidecar:
        raise ValueError("el sidecar no declara un destino por plataforma")
    return targets


def github_matrix(targets: list[dict[str, str]], *, manual_target: str | None = None) -> dict[str, object]:
    """Matrix ``include`` for the desktop job: push targets, or one manual target on demand."""

    if manual_target is None:
        selected = [item for item in targets if item["ci"] == "push"]
    else:
        selected = [item for item in targets if item["id"] == manual_target and item["ci"] == "manual"]
        if not selected:
            raise ValueError(f"{manual_target} no es un target Desktop de CI manual")
    return {
        "include": [
            {
                "target": item["id"],
                "os": item["runner"],
                "platform": item["platform"],
                "architecture": item["architecture"],
            }
            for item in selected
        ]
    }


def manual_target_for_phase(phase: str) -> str | None:
    """``desktop-macos-x64`` -> ``macos-x64``; any other phase -> None (push targets)."""

    if not phase.startswith(MANUAL_PHASE_PREFIX):
        return None
    candidate = phase[len(MANUAL_PHASE_PREFIX) :]
    return candidate if candidate not in {"", "signed"} else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--github-matrix",
        metavar="PHASE",
        nargs="?",
        const="",
        help="imprime matrix=<json> para GITHUB_OUTPUT; PHASE=desktop-<id> selecciona un target manual",
    )
    args = parser.parse_args(argv)
    targets = validate_matrix()
    if args.github_matrix is not None:
        matrix = github_matrix(targets, manual_target=manual_target_for_phase(args.github_matrix))
        print(f"matrix={json.dumps(matrix, separators=(',', ':'))}")
        return 0
    for item in targets:
        print(f"{item['id']}: {item['runner']} ({item['minimum_os']}, CI {item['ci']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
