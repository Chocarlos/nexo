from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from email.message import Message
from email.parser import Parser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _read_with_normalized_line_endings(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")


@contextmanager
def _chdir(path: Path):
    previous = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def _clean_build_cache() -> None:
    target = (PROJECT_ROOT / "build").resolve()
    if not target.exists():
        return
    if target.name != "build" or PROJECT_ROOT.resolve() not in target.parents:
        raise RuntimeError(f"build cache fuera del workspace esperado: {target}")
    shutil.rmtree(target)


def _load_pyproject() -> dict[str, object]:
    text = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    try:
        import tomllib

        return tomllib.loads(text)
    except ModuleNotFoundError:
        from setuptools.config.pyprojecttoml import read_configuration

        return read_configuration(str(PROJECT_ROOT / "pyproject.toml"))


def _nested_dict(payload: dict[str, object], *keys: str) -> dict[str, object]:
    current: object = payload
    for key in keys:
        if not isinstance(current, dict):
            return {}
        current = current.get(key, {})
    return dict(current) if isinstance(current, dict) else {}


def _normalize_extra(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _normalize_distribution_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(requirement: str) -> str:
    return re.split(r"\s|;|<|>|=|!|~|\[", requirement, maxsplit=1)[0].strip()


def _pyproject_optional_dependencies() -> dict[str, set[str]]:
    pyproject = _load_pyproject()
    optional = _nested_dict(pyproject, "project", "optional-dependencies")
    return {
        _normalize_extra(str(extra)): {_normalize_distribution_name(_requirement_name(str(req))) for req in deps}
        for extra, deps in optional.items()
        if isinstance(deps, list)
    }


def _pyproject_package_data_files() -> set[str]:
    pyproject = _load_pyproject()
    package_data = _nested_dict(pyproject, "tool", "setuptools", "package-data")
    expected: set[str] = set()
    for package, patterns in package_data.items():
        if not isinstance(patterns, list):
            continue
        package_dir = PROJECT_ROOT / str(package).replace(".", "/")
        for pattern in patterns:
            for match in package_dir.glob(str(pattern)):
                if match.is_file():
                    expected.add(match.relative_to(PROJECT_ROOT).as_posix())
    return expected


def _metadata_from_wheel(wheel: Path) -> Message:
    with zipfile.ZipFile(wheel) as zf:
        metadata_name = next(name for name in zf.namelist() if name.endswith(".dist-info/METADATA"))
        return Parser().parsestr(zf.read(metadata_name).decode("utf-8"))


def _metadata_from_sdist(sdist: Path) -> Message:
    with tarfile.open(sdist) as tf:
        pkg_info = next(
            member
            for member in tf.getmembers()
            if member.name.endswith("/PKG-INFO") and len(Path(member.name).parts) == 2
        )
        extracted = tf.extractfile(pkg_info)
        if extracted is None:
            raise AssertionError("PKG-INFO ausente en sdist")
        return Parser().parsestr(extracted.read().decode("utf-8"))


def _requirements_by_extra(metadata: Message) -> dict[str, set[str]]:
    by_extra: dict[str, set[str]] = {}
    for raw in metadata.get_all("Requires-Dist", []):
        match = re.search(r'extra\s*==\s*["\']([^"\']+)["\']', raw)
        if match is None:
            continue
        extra = _normalize_extra(match.group(1))
        by_extra.setdefault(extra, set()).add(_normalize_distribution_name(_requirement_name(raw)))
    return by_extra


def _wheel_record_files(wheel: Path) -> set[str]:
    with zipfile.ZipFile(wheel) as zf:
        record_name = next(name for name in zf.namelist() if name.endswith(".dist-info/RECORD"))
        rows = csv.reader(zf.read(record_name).decode("utf-8").splitlines())
        return {row[0] for row in rows if row}


def _sdist_sources_files(sdist: Path) -> set[str]:
    with tarfile.open(sdist) as tf:
        sources = next(member for member in tf.getmembers() if member.name.endswith(".egg-info/SOURCES.txt"))
        extracted = tf.extractfile(sources)
        if extracted is None:
            raise AssertionError("SOURCES.txt ausente en sdist")
        return {line.strip() for line in extracted.read().decode("utf-8").splitlines() if line.strip()}


def _venv_python(venv_dir: Path) -> Path:
    scripts = "Scripts" if os.name == "nt" else "bin"
    executable = "python.exe" if os.name == "nt" else "python"
    return venv_dir / scripts / executable


def _venv_script(venv_dir: Path, name: str) -> Path:
    scripts = "Scripts" if os.name == "nt" else "bin"
    suffix = ".exe" if os.name == "nt" else ""
    return venv_dir / scripts / f"{name}{suffix}"


class PackagedDefaultsParityTests(unittest.TestCase):
    def test_packaged_defaults_files_exist(self) -> None:
        expected = (
            PROJECT_ROOT / "nexo" / "defaults" / "__init__.py",
            PROJECT_ROOT / "nexo" / "defaults" / "models.yaml",
            PROJECT_ROOT / "nexo" / "defaults" / "risk_policy.default.yaml",
        )

        for path in expected:
            with self.subTest(path=path.relative_to(PROJECT_ROOT).as_posix()):
                self.assertTrue(path.is_file())

    def test_packaged_defaults_match_root_defaults(self) -> None:
        pairs = (
            ("models.yaml", "nexo/defaults/models.yaml"),
            ("risk_policy.default.yaml", "nexo/defaults/risk_policy.default.yaml"),
        )

        for root_default, packaged_default in pairs:
            with self.subTest(default=root_default):
                root_path = PROJECT_ROOT / root_default
                packaged_path = PROJECT_ROOT / packaged_default
                self.assertEqual(
                    _read_with_normalized_line_endings(packaged_path),
                    _read_with_normalized_line_endings(root_path),
                )


class SdistSelfConsistencyTests(unittest.TestCase):
    """RegresiÃ³n del hallazgo "sdist no autoconsistente" (auditorÃ­a 2026-06-26).

    El sdist no debe incluir la QA interna (tests/) ni utillaje de desarrollo
    (benchmarks/, scripts/, ...): setuptools los auto-incluÃ­a parcialmente y la
    colecciÃ³n desde el paquete fallaba por recursos ausentes. MANIFEST.in los
    poda. Construye el sdist de verdad y verifica el resultado.
    """

    def _build_sdist(self, out_dir: str) -> Path:
        from setuptools import build_meta

        with _chdir(PROJECT_ROOT):
            _clean_build_cache()
            name = build_meta.build_sdist(out_dir)
        return Path(out_dir) / name

    def test_sdist_excludes_internal_tests_and_dev_tooling(self) -> None:
        with tempfile.TemporaryDirectory() as out:
            sdist = self._build_sdist(out)
            with tarfile.open(sdist) as tf:
                rel = [m.name.split("/", 1)[1] for m in tf.getmembers() if "/" in m.name]

        leaked_tests = [m for m in rel if m.startswith("tests/")]
        leaked_dev = [m for m in rel if m.startswith(("benchmarks/", "scripts/", "pruebas-nexo/"))]
        self.assertEqual(leaked_tests, [], f"el sdist no debe incluir tests internos: {leaked_tests[:5]}")
        self.assertEqual(leaked_dev, [], f"el sdist no debe incluir utillaje dev: {leaked_dev[:5]}")

    def test_sdist_includes_product_and_runtime_data(self) -> None:
        with tempfile.TemporaryDirectory() as out:
            sdist = self._build_sdist(out)
            with tarfile.open(sdist) as tf:
                rel = [m.name.split("/", 1)[1] for m in tf.getmembers() if "/" in m.name]

        self.assertFalse(any(n.startswith("chatbot/") for n in rel))
        self.assertIn("pyproject.toml", rel)
        self.assertIn("risk_policy.default.yaml", rel)
        self.assertIn("models.yaml", rel)
        self.assertTrue(any(m.startswith("nexo/") for m in rel), "el sdist debe incluir el paquete nexo")


class WheelContentTests(unittest.TestCase):
    def _build_wheel(self, out_dir: str) -> Path:
        from setuptools import build_meta

        with _chdir(PROJECT_ROOT):
            _clean_build_cache()
            name = build_meta.build_wheel(out_dir)
        return Path(out_dir) / name

    def test_wheel_ships_product_and_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as out:
            wheel = self._build_wheel(out)
            with zipfile.ZipFile(wheel) as zf:
                names = zf.namelist()
                entry_points = next((n for n in names if n.endswith("entry_points.txt")), "")
                entry_text = zf.read(entry_points).decode("utf-8") if entry_points else ""

        self.assertFalse(any(n.startswith("chatbot/") for n in names))
        self.assertIn("nexo/cli.py", names)
        self.assertTrue(any(n.startswith("nexo/") for n in names))
        self.assertIn("nexo/defaults/models.yaml", names)
        self.assertIn("nexo/defaults/risk_policy.default.yaml", names)
        # El wheel NO empaqueta tests internos.
        self.assertFalse(any(n.startswith("tests/") for n in names))
        # La CLI `nexo` queda registrada como entry point.
        self.assertIn("nexo", entry_text)
        self.assertIn("nexo=nexo.cli:main", entry_text.replace(" ", ""))


_PACKAGE_BUILD_TIMEOUT_SECONDS = 300


class BuiltMetadataFreshnessTests(unittest.TestCase):
    def _build_sdist(self, out_dir: str) -> Path:
        return self._build_artifact(out_dir, "--sdist", "*.tar.gz")

    def _build_wheel(self, out_dir: str) -> Path:
        return self._build_artifact(out_dir, "--wheel", "*.whl")

    def _build_artifact(self, out_dir: str, artifact_arg: str, pattern: str) -> Path:
        _clean_build_cache()
        completed = subprocess.run(
            [sys.executable, "-m", "build", artifact_arg, "--no-isolation", "--outdir", out_dir],
            cwd=PROJECT_ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=_PACKAGE_BUILD_TIMEOUT_SECONDS,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr + completed.stdout)
        artifacts = sorted(Path(out_dir).glob(pattern), key=lambda path: path.stat().st_mtime)
        if not artifacts:
            raise AssertionError(f"python -m build no genero artefactos {pattern}")
        return artifacts[-1]

    def test_wheel_and_sdist_metadata_match_pyproject_extras(self) -> None:
        expected = _pyproject_optional_dependencies()

        with tempfile.TemporaryDirectory() as out:
            wheel = self._build_wheel(out)
            sdist = self._build_sdist(out)
            wheel_metadata = _metadata_from_wheel(wheel)
            sdist_metadata = _metadata_from_sdist(sdist)
            license_files = {"LICENSE", "LICENSE-MIT", "LICENSE-APACHE"}
            with zipfile.ZipFile(wheel) as archive:
                for filename in license_files:
                    member = next(
                        name for name in archive.namelist() if name.endswith(f".dist-info/licenses/{filename}")
                    )
                    self.assertEqual(archive.read(member), (PROJECT_ROOT / filename).read_bytes())
            with tarfile.open(sdist) as archive:
                prefix = archive.getmembers()[0].name.split("/")[0]
                for filename in license_files:
                    member = archive.extractfile(f"{prefix}/{filename}")
                    self.assertIsNotNone(member, f"sdist sin {filename}")
                    self.assertEqual(member.read(), (PROJECT_ROOT / filename).read_bytes())

        for label, metadata in (("wheel", wheel_metadata), ("sdist", sdist_metadata)):
            with self.subTest(artifact=label):
                self.assertEqual(metadata["License-Expression"], "MIT OR Apache-2.0")
                self.assertEqual(set(metadata.get_all("License-File", [])), license_files)
                provided = {_normalize_extra(extra) for extra in metadata.get_all("Provides-Extra", [])}
                self.assertEqual(provided, set(expected), f"{label} stale vs pyproject optional-dependencies")

                actual_requirements = _requirements_by_extra(metadata)
                self.assertEqual(
                    actual_requirements,
                    expected,
                    f"{label} Requires-Dist extra markers stale vs pyproject optional-dependencies",
                )

    def test_wheel_record_and_sdist_sources_match_pyproject_package_data(self) -> None:
        expected = _pyproject_package_data_files()
        self.assertTrue(expected, "pyproject package-data no declara archivos verificables")

        with tempfile.TemporaryDirectory() as out:
            wheel = self._build_wheel(out)
            sdist = self._build_sdist(out)
            wheel_files = _wheel_record_files(wheel)
            sdist_sources = _sdist_sources_files(sdist)

        self.assertLessEqual(expected, wheel_files, "wheel RECORD no contiene todo el package-data de pyproject")
        self.assertLessEqual(expected, sdist_sources, "sdist SOURCES.txt no contiene todo el package-data de pyproject")

    def test_installed_wheel_product_check_smoke_uses_packaged_metadata(self) -> None:
        with tempfile.TemporaryDirectory(dir=PROJECT_ROOT) as out:
            root = Path(out)
            wheel = self._build_wheel(out)
            venv_dir = root / "venv"
            workspace = root / "workspace"
            report_dir = root / "product-check"
            workspace.mkdir()

            subprocess.run(
                [sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)],
                cwd=PROJECT_ROOT,
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
            venv_python = _venv_python(venv_dir)
            # sysconfig "purelib" es el site-packages real en Windows y POSIX;
            # site.getsitepackages()[0] en Windows es la raiz del venv.
            active_site = Path(sysconfig.get_paths()["purelib"])
            target_site_result = subprocess.run(
                [str(venv_python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            target_site = Path(target_site_result.stdout.strip())
            (target_site / "nexo-test-dependencies.pth").write_text(
                str(active_site) + "\n",
                encoding="utf-8",
            )
            subprocess.run(
                [
                    str(venv_python),
                    "-m",
                    "pip",
                    "install",
                    "--disable-pip-version-check",
                    "--force-reinstall",
                    "--no-deps",
                    str(wheel),
                ],
                cwd=workspace,
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )

            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            env["CHATBOT_WORKSPACE"] = str(workspace)
            env["NEXO_ALLOW_CLOUD_FALLBACK"] = "0"
            env["NEXO_ASK_BEFORE_CLOUD"] = "1"
            env["NEXO_SANDBOX_PROVIDER"] = "none"
            env["NEXO_DATA_HOME"] = str(root / "nexo-data")
            env["PYTHONUTF8"] = "1"
            command = _venv_script(venv_dir, "nexo")
            version = subprocess.run(
                [str(command), "--version"],
                cwd=workspace,
                env=env,
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            project = _nested_dict(_load_pyproject(), "project")
            self.assertIn(f"{project['name']} {project['version']}", version.stdout)

            doctor = subprocess.run(
                [str(command), "doctor", "--json"],
                cwd=workspace,
                env=env,
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
            doctor_payload = json.loads(doctor.stdout)
            self.assertEqual(doctor_payload["status"], "OK")
            doctor_checks = {str(check["name"]): check for check in doctor_payload["checks"]}
            # Ollama puede estar levantado en una maquina dev y apagado en la CI.
            self.assertIn(doctor_checks["ollama"]["status"], {"OK", "WARN"})

            for module in ("nexo.cli", "nexo.mcp_server"):
                with self.subTest(module=module):
                    help_result = subprocess.run(
                        [str(venv_python), "-m", module, "--help"],
                        cwd=workspace,
                        env=env,
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertTrue(help_result.stdout.strip(), help_result.stderr)

            completed = subprocess.run(
                [str(command), "product-check", "--json", "--out", str(report_dir)],
                cwd=workspace,
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=120,
            )

        self.assertTrue(completed.stdout.strip(), completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(completed.returncode, payload["exit_code"], completed.stderr + completed.stdout)
        self.assertEqual(payload["strict_exit_code"], payload["exit_code"])
        checks = {str(check["name"]): check for check in payload["checks"]}
        self.assertEqual(payload["name"], "nexo.product_check")
        self.assertEqual(checks["packaging"]["status"], "PASS", json.dumps(checks["packaging"], indent=2))
        self.assertIn("paquete instalado nexo-agent", str(checks["packaging"]["message"]))

    def test_installed_wheel_enforces_packaged_license_keys(self) -> None:
        # No muta el arbol del repo: las llaves se inyectan en el paquete ya
        # instalado del venv temporal, que es lo que lee importlib.resources.
        with tempfile.TemporaryDirectory() as out:
            root = Path(out)
            wheel = self._build_wheel(out)
            venv_dir = root / "venv"
            workspace = root / "workspace"
            workspace.mkdir()

            subprocess.run(
                [sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)],
                cwd=PROJECT_ROOT,
                check=True,
                capture_output=True,
                timeout=120,
            )
            venv_python = _venv_python(venv_dir)

            active_site = Path(sysconfig.get_paths()["purelib"])
            target_site_result = subprocess.run(
                [str(venv_python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            target_site = Path(target_site_result.stdout.strip())
            (target_site / "nexo-test-dependencies.pth").write_text(
                str(active_site) + "\n",
                encoding="utf-8",
            )
            subprocess.run(
                [
                    str(venv_python),
                    "-m",
                    "pip",
                    "install",
                    "--disable-pip-version-check",
                    "--force-reinstall",
                    "--no-deps",
                    str(wheel),
                ],
                cwd=workspace,
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
            installed_keys = target_site / "nexo" / "license_public_keys.json"
            self.assertTrue(installed_keys.is_file(), "el wheel debe empaquetar license_public_keys.json")
            installed_keys.write_text('{"test-key": "ZHVtbXlLZXk="}', encoding="utf-8")

            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            env.pop("NEXO_LICENSE_ENFORCEMENT", None)
            env["CHATBOT_WORKSPACE"] = str(workspace)
            license_path = workspace / "license.json"
            env["NEXO_LICENSE_FILE"] = str(license_path)

            cmd_py = [
                str(venv_python),
                "-c",
                "import json, nexo, nexo.licensing as lic; "
                "gate=lic.LicenseGate(); print(nexo.__file__); "
                "print(json.dumps({'enforced': gate.enforced, 'free': gate.check_feature('cli')[0], "
                "'paid': gate.check_feature('advanced_reports')[0], 'unknown': gate.check_feature('unknown')[0]}))",
            ]

            def run_probe() -> list[str]:
                result = subprocess.run(
                    cmd_py, cwd=workspace, env=env, text=True, capture_output=True, check=True, timeout=60
                )
                return result.stdout.strip().splitlines()

            # 1. Enforcement ON por defecto porque el paquete instalado trae llaves
            module_file, status = run_probe()
            self.assertEqual(Path(module_file).resolve().parent, installed_keys.resolve().parent)
            self.assertEqual(json.loads(status), {"enforced": True, "free": True, "paid": False, "unknown": False})

            # Una licencia corrupta conserva el fail-closed de pago y el acceso Free.
            license_path.write_text("invalid-json", encoding="utf-8")
            self.assertEqual(json.loads(run_probe()[1]), json.loads(status))

            # 2. NEXO_LICENSE_ENFORCEMENT explicito tiene prioridad
            env["NEXO_LICENSE_ENFORCEMENT"] = "0"
            self.assertEqual(
                json.loads(run_probe()[1]), {"enforced": False, "free": True, "paid": True, "unknown": True}
            )


if __name__ == "__main__":
    unittest.main()
