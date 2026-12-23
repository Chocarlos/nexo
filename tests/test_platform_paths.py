from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from nexo.platform_paths import default_nexo_data_dir


def test_windows_data_dir_prefers_local_app_data(tmp_path: Path) -> None:
    with (
        patch("nexo.platform_paths.sys.platform", "win32"),
        patch.dict(
            "nexo.platform_paths.os.environ",
            {"LOCALAPPDATA": str(tmp_path / "Local"), "APPDATA": str(tmp_path / "Roaming")},
            clear=True,
        ),
    ):
        assert default_nexo_data_dir() == (tmp_path / "Local" / "Nexo").resolve()


def test_macos_data_dir_uses_application_support(tmp_path: Path) -> None:
    with (
        patch("nexo.platform_paths.sys.platform", "darwin"),
        patch("nexo.platform_paths.Path.home", return_value=tmp_path),
        patch.dict("nexo.platform_paths.os.environ", {}, clear=True),
    ):
        assert default_nexo_data_dir() == (tmp_path / "Library" / "Application Support" / "Nexo").resolve()


def test_linux_data_dir_honors_xdg_data_home(tmp_path: Path) -> None:
    with (
        patch("nexo.platform_paths.sys.platform", "linux"),
        patch.dict("nexo.platform_paths.os.environ", {"XDG_DATA_HOME": str(tmp_path / "xdg")}, clear=True),
    ):
        assert default_nexo_data_dir() == (tmp_path / "xdg" / "nexo").resolve()
