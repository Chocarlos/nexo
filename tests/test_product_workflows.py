import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflows():
    return {p.stem: yaml.safe_load(p.read_text(encoding="utf-8")) for p in (ROOT / ".github/workflows").glob("*.yml")}


def test_workflows_parse_and_pin_actions_with_least_privilege():
    for data in workflows().values():
        assert "jobs" in data and ("on" in data or True in data)
        assert data["permissions"] == {"contents": "read"}
        for job in data["jobs"].values():
            for step in job.get("steps", []):
                if "uses" in step:
                    assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", step["uses"])


def test_release_is_manual_only_and_cannot_publish():
    release = workflows()["release"]
    assert set(release.get("on", release.get(True))) == {"workflow_dispatch"}
    text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "SHA256SUMS.txt" in text
    assert "contents: write" not in text
    assert "pypa/gh-action-pypi-publish" not in text
    assert "gh release create" not in text


def test_release_desktop_signed_isolates_signing_secrets_and_avoids_duplicate_unpacked_uploads():
    release = workflows()["release"]
    private_secrets = {
        "NEXO_WIN_CSC_LINK",
        "NEXO_WIN_CSC_KEY_PASSWORD",
        "NEXO_WIN_CERT_SHA1",
        "NEXO_WIN_CERT_SUBJECT_NAME",
    }
    expected_secrets = {"NEXO_WIN_EXPECTED_CERT_SHA1", "NEXO_WIN_EXPECTED_PUBLISHER"}
    all_secret_refs = private_secrets | expected_secrets

    desktop_signed = release["jobs"]["desktop-signed"]
    job_env = desktop_signed.get("env") or {}
    job_env_text = " ".join(f"{k}={v}" for k, v in job_env.items())
    for secret in all_secret_refs:
        assert secret not in job_env_text, f"secret {secret} filtrado a env de job desktop-signed"

    signing_steps = 0
    for step in desktop_signed["steps"]:
        step_env = step.get("env") or {}
        step_env_text = " ".join(f"{k}={v}" for k, v in step_env.items())
        run_cmd = step.get("run", "")
        uses = step.get("uses", "")
        has_private = any(secret in step_env_text for secret in private_secrets)
        if has_private:
            signing_steps += 1
            assert "desktop_signing.py" in run_cmd, step.get("name")
            for forbidden in ("pip install", "npm ci", "build_desktop_dist.py", "electron-builder", "smoke_desktop"):
                assert forbidden not in run_cmd, step.get("name")
        else:
            for key in (
                "WIN_CSC_LINK",
                "CSC_LINK",
                "WIN_CSC_KEY_PASSWORD",
                "CSC_KEY_PASSWORD",
                "NEXO_WIN_CERT_SHA1",
                "NEXO_WIN_CERT_SUBJECT_NAME",
            ):
                assert key not in step_env, (step.get("name"), key)
        if (
            uses.startswith("actions/upload-artifact")
            or "smoke_desktop" in run_cmd
            or "pip install" in run_cmd
            or "npm ci" in run_cmd
        ):
            for secret in private_secrets:
                assert secret not in step_env_text, (step.get("name"), secret)

    assert signing_steps == 2

    for job_name in ("unsigned-windows", "desktop-signed", "packaging"):
        uploads = [
            s
            for s in release["jobs"][job_name]["steps"]
            if str(s.get("uses", "")).startswith("actions/upload-artifact")
        ]
        assert len(uploads) == 1
        assert uploads[0]["with"]["retention-days"] == 7
        if job_name != "packaging":
            assert "-unpacked/**" in str(uploads[0]["with"]["path"])


def test_license_job_installs_extra_and_rejects_skips():
    job = workflows()["tests"]["jobs"]["license"]
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert '".[dev,license]"' in commands
    assert "scripts/check_license_ci.py" in commands


def test_codeql_covers_both_runtime_languages():
    job = workflows()["codeql"]["jobs"]["analyze"]
    assert set(job["strategy"]["matrix"]["language"]) == {"python", "javascript-typescript"}
    assert job["permissions"]["security-events"] == "write"
