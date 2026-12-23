from __future__ import annotations

import json
import sys
from pathlib import Path

from nexo.test_runner.models import DetectedFramework, TestFramework


class TestFrameworkDetector:
    """Detects the project's test framework and recommended commands.

    Detection order favors what the repo actually configures. pytest is the
    official runner for Nexo when the repo advertises pytest; a plain external
    tests/ tree falls back to stdlib unittest so the runner stays portable.
    """

    def detect(self, project_root: Path) -> DetectedFramework:
        root = Path(project_root)

        package_json = root / "package.json"
        if package_json.is_file():
            node = self._detect_node(root, package_json)
            if node is not None:
                return node

        if (root / "manage.py").is_file():
            return DetectedFramework(
                framework=TestFramework.DJANGO,
                default_command=(sys.executable, "manage.py", "test"),
                focused_command_template=(sys.executable, "manage.py", "test", "{target}"),
                tests_dir="",
                confidence=0.9,
                reason="manage.py presente: proyecto Django",
            )

        pytest_signals = [
            (root / "pytest.ini").is_file(),
            (root / "pyproject.toml").is_file() and "pytest" in self._read(root / "pyproject.toml"),
            (root / "setup.cfg").is_file() and "[tool:pytest]" in self._read(root / "setup.cfg"),
            (root / "conftest.py").is_file(),
            (root / "tests" / "conftest.py").is_file(),
        ]
        tests_dir = "tests" if (root / "tests").is_dir() else ""
        if any(pytest_signals):
            return DetectedFramework(
                framework=TestFramework.PYTEST,
                default_command=(sys.executable, "-m", "pytest", "-q"),
                focused_command_template=(sys.executable, "-m", "pytest", "{target}", "-q"),
                tests_dir=tests_dir,
                confidence=0.92,
                reason="señal de pytest en configuracion del repo",
            )

        if (root / "tests").is_dir():
            return DetectedFramework(
                framework=TestFramework.UNITTEST,
                default_command=(sys.executable, "-m", "unittest", "discover", "-s", "tests"),
                focused_command_template=(sys.executable, "-m", "unittest", "{target}"),
                tests_dir="tests",
                confidence=0.7,
                reason="carpeta tests/ sin configuracion explicita: fallback stdlib unittest",
            )

        return DetectedFramework(
            framework=TestFramework.UNKNOWN,
            default_command=(),
            focused_command_template=(),
            tests_dir="",
            confidence=0.0,
            reason="no se detecto framework de tests local",
        )

    def _detect_node(self, root: Path, package_json: Path) -> DetectedFramework | None:
        try:
            data = json.loads(package_json.read_text(encoding="utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError):
            return None
        scripts = data.get("scripts", {}) if isinstance(data, dict) else {}
        deps = {}
        for key in ("dependencies", "devDependencies"):
            section = data.get(key, {}) if isinstance(data, dict) else {}
            if isinstance(section, dict):
                deps.update(section)
        if "@angular/core" in deps or "ng" in str(scripts.get("test", "")):
            return DetectedFramework(
                framework=TestFramework.ANGULAR,
                default_command=("ng", "test", "--watch=false"),
                focused_command_template=("ng", "test", "--include={target}", "--watch=false"),
                tests_dir="src",
                confidence=0.85,
                reason="@angular/core o script ng test",
            )
        if "vitest" in deps or "vitest" in str(scripts.get("test", "")):
            return DetectedFramework(
                framework=TestFramework.VITEST,
                default_command=("npm", "run", "test"),
                focused_command_template=("npm", "run", "test", "--", "{target}"),
                tests_dir="",
                confidence=0.85,
                reason="vitest en dependencias o script test",
            )
        if "jest" in deps or "jest" in str(scripts.get("test", "")):
            return DetectedFramework(
                framework=TestFramework.JEST,
                default_command=("npm", "test"),
                focused_command_template=("npm", "test", "--", "{target}"),
                tests_dir="",
                confidence=0.85,
                reason="jest en dependencias o script test",
            )
        if "test" in scripts:
            return DetectedFramework(
                framework=TestFramework.JEST,
                default_command=("npm", "test"),
                focused_command_template=("npm", "test", "--", "{target}"),
                tests_dir="",
                confidence=0.4,
                reason="script npm test generico",
            )
        return None

    @staticmethod
    def _read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
