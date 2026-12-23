#!/usr/bin/env python
"""Smoke-test isolated wheel installation outside checkout with stripped PYTHONPATH."""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import venv
from pathlib import Path
from typing import Any


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class _FakeOllamaHandler(http.server.BaseHTTPRequestHandler):
    model_name = "nexo-wheel-smoke"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        if self.path.rstrip("/") == "/api/tags":
            payload = {"models": [{"name": self.model_name, "capabilities": ["completion", "tools"]}]}
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or 0)
        _ = self.rfile.read(length) if length > 0 else b""
        if self.path.rstrip("/") == "/api/show":
            body = json.dumps({"capabilities": ["completion", "tools"], "details": {"parameter_size": "4B"}}).encode(
                "utf-8"
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.rstrip("/") == "/api/chat":
            body = json.dumps(
                {
                    "model": self.model_name,
                    "done": True,
                    "message": {
                        "role": "assistant",
                        "content": "Read-only inspection complete: README.md describes Nexo.",
                    },
                    "prompt_eval_count": 32,
                    "eval_count": 14,
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _clean_env(ollama_url: str, data_root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["OLLAMA_BASE_URL"] = ollama_url
    env["OLLAMA_MODEL"] = _FakeOllamaHandler.model_name
    env["NEXO_DATA_DIR"] = str(data_root)
    return env


def _venv_exe(venv_dir: Path, name: str) -> Path:
    scripts = "Scripts" if os.name == "nt" else "bin"
    suffix = ".exe" if os.name == "nt" else ""
    return venv_dir / scripts / f"{name}{suffix}"


def run_offline_wheel_target_smoke(*, wheel_path: Path, expected_version: str = "1.0.0") -> dict[str, object]:
    """Install wheel with --no-deps into an outside target dir and verify version/doctor/exec cleanly."""
    import site

    work_root = Path(tempfile.mkdtemp(prefix="nexo-whl-target-"))
    server = _ThreadedHTTPServer(("127.0.0.1", 0), _FakeOllamaHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        target_dir = work_root / "wheel_site"
        outside_ws = work_root / "outside_project"
        data_root = work_root / "data_root"
        target_dir.mkdir(parents=True)
        outside_ws.mkdir(parents=True)
        (outside_ws / ".git").mkdir()
        (outside_ws / "README.md").write_text("# Wheel Probe Workspace\n", encoding="utf-8")
        data_root.mkdir(parents=True)
        readme_sha_before = sha256_file(outside_ws / "README.md")

        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--quiet",
                "--no-deps",
                "--no-index",
                "--target",
                str(target_dir),
                str(wheel_path.resolve()),
            ],
            cwd=outside_ws,
            check=True,
        )

        # Keep third-party dependencies from current interpreter site-packages while shadowing any editable nexo install
        deps_sites = json.dumps([str(target_dir), *[p for p in site.getsitepackages() if Path(p).exists()]])
        env = _clean_env(f"http://127.0.0.1:{port}", data_root)

        def _invoke(cli_args: list[str]) -> subprocess.CompletedProcess[str]:
            runner_code = (
                "import json, pathlib, sys; "
                "sys.path[:] = json.loads(sys.argv[1]) + sys.path; "
                "import nexo, nexo.cli; "
                "target = pathlib.Path(sys.argv[2]).resolve(); "
                "assert pathlib.Path(nexo.__file__).resolve().is_relative_to(target), nexo.__file__; "
                "sys.argv = ['nexo', *json.loads(sys.argv[3])]; "
                "raise SystemExit(nexo.cli.main(sys.argv[1:]))"
            )
            return subprocess.run(
                [sys.executable, "-E", "-s", "-B", "-c", runner_code, deps_sites, str(target_dir), json.dumps(cli_args)],
                cwd=outside_ws,
                env=env,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )

        ver_proc = _invoke(["--version"])
        if ver_proc.returncode != 0 or expected_version not in ver_proc.stdout:
            raise RuntimeError(f"wheel --version failed: {ver_proc.stdout} {ver_proc.stderr}")

        doc_proc = _invoke(["doctor", "--json"])
        doc_payload: dict[str, Any] = json.loads(doc_proc.stdout)
        check_names = {c.get("name") for c in doc_payload.get("checks", ()) if isinstance(c, dict)}
        if "hardware_resources" not in check_names or doc_payload.get("status") == "FAIL":
            raise RuntimeError(f"wheel doctor failed: {doc_payload}")

        exec_proc = _invoke(
            [
                "exec",
                "Inspect README.md read-only",
                "--workspace",
                str(outside_ws),
                "--mode",
                "explicacion",
                "--permission",
                "ask",
                "--model",
                f"ollama:{_FakeOllamaHandler.model_name}",
                "--data-root",
                str(data_root),
                "--timeout",
                "20",
                "--json",
            ]
        )
        if exec_proc.returncode != 0:
            raise RuntimeError(f"wheel exec failed ({exec_proc.returncode}): {exec_proc.stdout} {exec_proc.stderr}")
        exec_payload: dict[str, Any] = json.loads(exec_proc.stdout)
        if exec_payload.get("schema") != "nexo.exec/1" or exec_payload.get("status") != "completed":
            raise RuntimeError(f"unexpected wheel exec payload: {exec_payload}")
        if sha256_file(outside_ws / "README.md") != readme_sha_before:
            raise RuntimeError("read-only wheel exec altered README.md")

        return {
            "platform": sys.platform,
            "version_output": ver_proc.stdout.strip(),
            "wheel_sha256": sha256_file(wheel_path),
            "doctor_status": doc_payload.get("status"),
            "exec_schema": exec_payload.get("schema"),
            "exec_status": exec_payload.get("status"),
        }
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(work_root, ignore_errors=True)


def run_isolated_smoke(
    *,
    wheel_path: Path | None = None,
    nexo_executable: Path | None = None,
    expected_version: str = "1.0.0",
    no_build_deps: bool = False,
) -> dict[str, object]:
    """Install wheel into a fresh outside-checkout virtualenv (or probe binary) and verify version/doctor/exec."""
    work_root = Path(tempfile.mkdtemp(prefix="nexo-wheel-smoke-"))
    server = _ThreadedHTTPServer(("127.0.0.1", 0), _FakeOllamaHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        outside_ws = work_root / "outside_project"
        outside_ws.mkdir(parents=True)
        (outside_ws / ".git").mkdir()
        (outside_ws / "README.md").write_text("# Synthetic Probe Workspace\n", encoding="utf-8")
        readme_sha_before = sha256_file(outside_ws / "README.md")
        data_root = work_root / "data_root"
        data_root.mkdir(parents=True)

        wheel_sha = sha256_file(wheel_path) if wheel_path is not None and wheel_path.is_file() else ""
        nexo_cmd: str
        if nexo_executable is not None:
            nexo_cmd = str(nexo_executable)
        elif wheel_path is not None:
            venv_dir = work_root / "isolated_venv"
            venv.create(venv_dir, with_pip=True, system_site_packages=False)
            pip_exe = _venv_exe(venv_dir, "pip")
            install_cmd = [str(pip_exe), "install", "--quiet"]
            if no_build_deps:
                install_cmd.append("--no-deps")
            install_cmd.append(str(wheel_path.resolve()))
            subprocess.run(install_cmd, cwd=outside_ws, check=True)
            nexo_cmd = str(_venv_exe(venv_dir, "nexo"))
        else:
            raise ValueError("Specify wheel_path or nexo_executable")

        env = _clean_env(f"http://127.0.0.1:{port}", data_root)

        ver_proc = subprocess.run(
            [nexo_cmd, "--version"],
            cwd=outside_ws,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if ver_proc.returncode != 0 or expected_version not in ver_proc.stdout:
            raise RuntimeError(f"version probe failed ({ver_proc.returncode}): {ver_proc.stdout} {ver_proc.stderr}")

        doc_proc = subprocess.run(
            [nexo_cmd, "doctor", "--json"],
            cwd=outside_ws,
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        doc_payload: dict[str, Any] = json.loads(doc_proc.stdout)
        check_names = {c.get("name") for c in doc_payload.get("checks", ()) if isinstance(c, dict)}
        if "hardware_resources" not in check_names or doc_payload.get("status") == "FAIL":
            raise RuntimeError(f"doctor probe failed: {doc_payload}")

        exec_proc = subprocess.run(
            [
                nexo_cmd,
                "exec",
                "Inspect README.md read-only",
                "--workspace",
                str(outside_ws),
                "--mode",
                "explicacion",
                "--permission",
                "ask",
                "--model",
                f"ollama:{_FakeOllamaHandler.model_name}",
                "--data-root",
                str(data_root),
                "--timeout",
                "20",
                "--json",
            ],
            cwd=outside_ws,
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if exec_proc.returncode != 0:
            raise RuntimeError(f"exec probe failed ({exec_proc.returncode}): {exec_proc.stdout} {exec_proc.stderr}")
        exec_payload: dict[str, Any] = json.loads(exec_proc.stdout)
        if exec_payload.get("schema") != "nexo.exec/1" or exec_payload.get("status") != "completed":
            raise RuntimeError(f"unexpected exec payload: {exec_payload}")
        if sha256_file(outside_ws / "README.md") != readme_sha_before:
            raise RuntimeError("read-only exec smoke unexpectedly altered README.md")

        return {
            "platform": sys.platform,
            "version_output": ver_proc.stdout.strip(),
            "wheel_sha256": wheel_sha,
            "doctor_status": doc_payload.get("status"),
            "exec_schema": exec_payload.get("schema"),
            "exec_status": exec_payload.get("status"),
        }
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(work_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test isolated Nexo wheel outside repo checkout.")
    parser.add_argument("--wheel", type=Path, required=True, help="Path to built .whl package.")
    parser.add_argument("--expected-version", default="1.0.0", help="Expected version string.")
    parser.add_argument("--no-deps", action="store_true", help="Pass --no-deps to pip install.")
    args = parser.parse_args([] if argv is None else list(argv))

    receipt = run_isolated_smoke(
        wheel_path=args.wheel,
        expected_version=args.expected_version,
        no_build_deps=bool(args.no_deps),
    )
    print(json.dumps(receipt, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
