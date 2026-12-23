"""Shared pytest configuration and short-path isolation fixtures for E2E Gateway suites."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.e2e_gateway.helpers import REPO_ROOT, build_isolated_env


def pytest_configure(config: pytest.Config) -> None:
    for name, desc in (
        ("e2e_tier1", "Opaque-box E2E Tier 1: single-feature happy paths (F01-F25)"),
        ("e2e_tier2", "Opaque-box E2E Tier 2: negative/boundary/security paths (F01-F25)"),
        ("e2e_tier3", "Opaque-box E2E Tier 3: pairwise cross-feature interactions"),
        ("e2e_tier4", "Opaque-box E2E Tier 4: real-world multi-step end-to-end workflows"),
    ):
        config.addinivalue_line("markers", f"{name}: {desc}")


@dataclass(frozen=True)
class E2EEnv:
    """Isolated short-path workspace, data-root, profile directories, and environment."""

    repo_root: Path
    workspace: Path
    data_root: Path
    home_dir: Path
    appdata_dir: Path
    localappdata_dir: Path
    xdg_data_dir: Path
    xdg_config_dir: Path
    base_env: dict[str, str]

    def env_with(self, **overrides: str | None) -> dict[str, str | None]:
        merged: dict[str, str | None] = dict(self.base_env)
        merged.update(overrides)
        return merged


@pytest.fixture
def e2e_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> E2EEnv:
    """Create short-path isolated workspace/profile directories and isolate in-process env."""
    workspace = tmp_path / "w"
    data_root = tmp_path / "d"
    home_dir = tmp_path / "h"
    appdata_dir = home_dir / "a"
    localappdata_dir = home_dir / "l"
    xdg_data_dir = home_dir / "s"
    xdg_config_dir = home_dir / "c"
    for path in (workspace, data_root, home_dir, appdata_dir, localappdata_dir, xdg_data_dir, xdg_config_dir):
        path.mkdir(parents=True, exist_ok=True)

    base_env = build_isolated_env(
        cwd=workspace,
        data_root=data_root,
        home_dir=home_dir,
        appdata_dir=appdata_dir,
        localappdata_dir=localappdata_dir,
        xdg_data_dir=xdg_data_dir,
        xdg_config_dir=xdg_config_dir,
    )

    import os

    for key in tuple(os.environ):
        if key.startswith("CHATBOT_") or key in {
            "NEXO_DATA_DIR",
            "NEXO_MODELS_FILE",
            "NEXO_HTTP_TOKEN",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "DEEPSEEK_API_KEY",
            "GEMINI_API_KEY",
            "OPENROUTER_API_KEY",
            "XAI_API_KEY",
        }:
            monkeypatch.delenv(key, raising=False)
    for key, value in base_env.items():
        monkeypatch.setenv(key, value)

    return E2EEnv(
        repo_root=REPO_ROOT,
        workspace=workspace,
        data_root=data_root,
        home_dir=home_dir,
        appdata_dir=appdata_dir,
        localappdata_dir=localappdata_dir,
        xdg_data_dir=xdg_data_dir,
        xdg_config_dir=xdg_config_dir,
        base_env=base_env,
    )
