import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import smoke_desktop_packaged as smoke


def test_explicit_installed_executable_uses_same_composition_contract(tmp_path):
    binary = tmp_path / "Nexo Desktop.AppImage"
    binary.write_bytes(b"fixture")
    with patch.object(smoke, "_run_packaged_app") as run:
        assert smoke.main(["--executable", str(binary), "--timeout", "45"]) == 0
    run.assert_called_once_with(binary.resolve(), timeout=45)


def test_missing_installed_executable_is_failure_without_launch(tmp_path):
    with patch.object(smoke, "_run_packaged_app") as run:
        assert smoke.main(["--executable", str(tmp_path / "missing")]) == 2
    run.assert_not_called()


def test_explicit_executable_and_release_directory_are_exclusive():
    with pytest.raises(SystemExit) as caught:
        smoke.main(["--executable", "app", "--release-dir", "dir"])
    assert caught.value.code == 2
