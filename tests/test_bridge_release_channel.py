"""Bridge del canal de actualizaciones: sesion HTTP inyectada, sin red real ni instalador ejecutado."""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import requests

from nexo.bridge import protocol
from nexo.bridge.default_handlers import default_request_handlers, registered_features
from nexo.bridge.handlers import RequestContext
from nexo.bridge.handlers import release_channel as channel_handler
from nexo.http_handlers.http_action_grants import HttpActionGrantStore
from nexo.updater import GitHubReleaseChannel

REPO = "owner/nexo"
DATA = b"installer fixture: never execute"
NAME = "Nexo Desktop-1.2.0-x64.exe"
SHA = hashlib.sha256(DATA).hexdigest()
BASE = f"https://github.com/{REPO}/releases/download/v1.2.0/"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
INSTALLER = BASE + quote(NAME)
SUMS = BASE + "SHA256SUMS.txt"
RESULT_KEYS = {
    "operation",
    "status",
    "reason",
    "candidate",
    "destination",
    "download",
    "approval_id",
    "confirmation_token",
    "expires_at",
}


class Reply:
    def __init__(self, body=b"", *, status=200, headers=None):
        self.body = body
        self.status_code = status
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, chunk_size):
        yield self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"fixture {self.status_code}", response=self)

    def close(self):
        self.closed = True


def release_payload(**changes):
    payload = {
        "tag_name": "v1.2.0",
        "draft": False,
        "prerelease": False,
        "assets": [
            {"name": NAME, "browser_download_url": INSTALLER, "size": len(DATA), "digest": "sha256:" + SHA},
            {"name": "SHA256SUMS.txt", "browser_download_url": SUMS},
        ],
    }
    payload.update(changes)
    return payload


class Site:
    """Doble de GitHub: metadatos, SHA256SUMS e instalador servidos por URL exacta."""

    def __init__(self, *, payload=None, sums=None, binary=None, failures=None):
        self.routes = {
            LATEST: Reply(json.dumps(payload or release_payload()).encode()),
            SUMS: Reply(sums if sums is not None else f"{SHA}  {NAME}\n".encode()),
            INSTALLER: binary or Reply(DATA),
        }
        self.failures = failures or {}
        self.urls: list[str] = []

    def get(self, url, **_kwargs):
        self.urls.append(url)
        if url in self.failures:
            raise self.failures[url]
        return self.routes[url]


class Harness:
    def __init__(self, tmp_path, monkeypatch, *, inline=True):
        self.site = Site()
        self.emitted: list[dict] = []
        self.created = 0
        monkeypatch.setattr(channel_handler, "_GRANTS", HttpActionGrantStore(ttl_seconds=300, max_grants=8))
        monkeypatch.setattr(channel_handler, "_HELD", {})
        monkeypatch.setattr(channel_handler, "_BUSY", set())
        if inline:
            monkeypatch.setattr(channel_handler, "_start", lambda task: task())
        monkeypatch.setattr(channel_handler, "_new_channel", self._channel)
        self.downloads = tmp_path / "downloads"
        self.downloads.mkdir()

        def no_session():
            raise AssertionError("el canal de actualizaciones no necesita la sesion ni crea el engine")

        self.context = RequestContext("release.channel", "conv-a", "req-1", self.emitted.append, no_session, no_session)

    def _channel(self, repository):
        self.created += 1
        return GitHubReleaseChannel(repository, session=self.site)

    def call(self, operation, **fields):
        self.emitted.clear()
        channel_handler.handle(self.context, {"type": "release.channel", "operation": operation, **fields})
        assert len(self.emitted) == 1
        event = self.emitted[0]
        assert event["type"] == "release.channel.result"
        assert event["id"] == "req-1" and event["conversation_id"] == "conv-a"
        assert set(event["result"]) == RESULT_KEYS
        return event["result"]

    def check(self, **overrides):
        fields = {"repository": REPO, "target": "windows-x64", "current_version": "1.0.0", **overrides}
        return self.call("check", **fields)

    def prepare(self, directory=None):
        return self.call("prepare_download", output_dir=str(directory or self.downloads))

    def approve(self, plan, **overrides):
        fields = {
            "approval_id": plan["approval_id"],
            "confirmation_token": plan["confirmation_token"],
            "approved": True,
            **overrides,
        }
        return self.call("download", **fields)


@pytest.fixture
def harness(tmp_path, monkeypatch):
    return Harness(tmp_path, monkeypatch)


def test_feature_is_advertised_only_with_the_registered_handler():
    registry = default_request_handlers()
    assert registered_features(registry, None)["release_channel"] == 1
    assert "release_channel" not in registered_features({}, None)
    assert "release.channel" in protocol.REQUEST_TYPES and "release.channel" not in protocol.CORE_REQUEST_TYPES
    assert "release.channel.result" in protocol.EVENT_TYPES
    assert "release.channel.result" not in protocol.CORE_EVENT_TYPES


def test_no_network_until_the_user_checks_and_download_is_a_separate_step(harness):
    assert harness.site.urls == [] and harness.created == 0
    result = harness.check()
    assert result["status"] == "available"
    # Metadatos y SHA256SUMS; el instalador no se pide en la comprobacion.
    assert harness.site.urls == [LATEST, SUMS]
    candidate = result["candidate"]
    assert candidate == {
        "repository": REPO,
        "version": "1.2.0",
        "release_url": f"https://github.com/{REPO}/releases/tag/v1.2.0",
        "asset_name": NAME,
        "size": len(DATA),
        "sha256": SHA,
        "target": "windows-x64",
    }
    assert "download_url" not in json.dumps(result)
    assert result["approval_id"] is None and result["download"] is None


@pytest.mark.parametrize("current", ["1.2.0", "1.3.0"])
def test_same_or_newer_installation_reports_no_news(harness, current):
    result = harness.check(current_version=current)
    assert (result["status"], result["candidate"], result["reason"]) == ("current", None, None)
    assert harness.site.urls == [LATEST]


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"repository": "no-es-un-repo"}, "invalid_repository"),
        ({"repository": "../owner/nexo"}, "invalid_repository"),
        ({"target": "plan9-x64"}, "unsupported_target"),
        ({"current_version": "viejo"}, "invalid_version"),
        ({"package_format": "deb"}, "unsupported_format"),
        ({"target": "linux-x64", "package_format": "rpm"}, "unsupported_format"),
    ],
)
def test_invalid_inputs_fail_closed_before_any_network(harness, overrides, reason):
    result = harness.check(**overrides)
    assert (result["status"], result["reason"], result["candidate"]) == ("failed", reason, None)
    assert harness.site.urls == []


def test_full_flow_downloads_to_the_chosen_folder_and_returns_path_and_hash(harness):
    keep = harness.downloads / "license.json"
    keep.write_bytes(b"keep")
    harness.check()
    plan = harness.prepare()
    assert plan["status"] == "approval_required"
    assert plan["destination"] == str(harness.downloads)
    assert plan["confirmation_token"] == "download 1.2.0"
    assert plan["approval_id"] and plan["expires_at"]
    assert harness.site.urls == [LATEST, SUMS]  # preparar tampoco descarga
    done = harness.approve(plan)
    assert done["status"] == "downloaded"
    path = harness.downloads / NAME
    assert done["download"] == {"path": str(path), "sha256": SHA, "size": len(DATA)}
    assert path.read_bytes() == DATA
    assert keep.read_bytes() == b"keep"
    assert sorted(item.name for item in harness.downloads.iterdir()) == sorted([NAME, "license.json"])
    assert harness.site.urls == [LATEST, SUMS, INSTALLER]
    # La oferta se consume: repetir la descarga exige comprobar de nuevo.
    assert harness.prepare()["reason"] == "no_candidate"


def test_flow_never_launches_anything(harness, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("el canal no debe ejecutar el instalador")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr("os.system", forbidden)
    harness.check()
    assert harness.approve(harness.prepare())["status"] == "downloaded"


def test_download_requires_a_retained_candidate_and_a_prior_destination(harness):
    assert harness.prepare()["reason"] == "no_candidate"
    assert (
        harness.call("download", approval_id="x", confirmation_token="download 1.2.0", approved=True)["reason"]
        == "no_candidate"
    )
    harness.check()
    result = harness.call("download", approval_id="hgrant_invented", confirmation_token="download 1.2.0", approved=True)
    assert (result["status"], result["reason"]) == ("failed", "approval_invalid")
    assert harness.site.urls == [LATEST, SUMS]


def test_wrong_confirmation_does_not_burn_the_approval(harness):
    harness.check()
    plan = harness.prepare()
    assert harness.approve(plan, confirmation_token="download 9.9.9")["reason"] == "approval_invalid"
    assert harness.approve(plan, approval_id="hgrant_otro")["reason"] == "approval_invalid"
    # El token se compara sin importar mayusculas ni espacios, como la confirmacion escrita del renderer.
    assert harness.approve(plan, confirmation_token="  DOWNLOAD   1.2.0 ")["status"] == "downloaded"


def test_decline_consumes_the_approval_without_downloading(harness):
    harness.check()
    plan = harness.prepare()
    declined = harness.approve(plan, approved=False)
    assert declined["status"] == "cancelled" and declined["candidate"]["version"] == "1.2.0"
    assert INSTALLER not in harness.site.urls
    assert harness.approve(plan)["reason"] == "approval_invalid"
    assert list(harness.downloads.iterdir()) == []


def test_new_check_or_new_folder_invalidates_a_previous_approval(harness, tmp_path):
    harness.check()
    first = harness.prepare()
    other = tmp_path / "otra"
    other.mkdir()
    second = harness.prepare(other)
    assert harness.approve(first)["reason"] == "approval_invalid"
    harness.check()  # una comprobacion nueva sustituye al candidato y a su aprobacion
    assert harness.approve(second)["reason"] == "approval_invalid"
    assert INSTALLER not in harness.site.urls


def test_failed_check_forgets_the_previous_candidate(harness):
    harness.check()
    harness.site.failures[LATEST] = requests.ConnectionError("sin red")
    assert harness.check()["reason"] == "network_unreachable"
    assert harness.prepare()["reason"] == "no_candidate"


@pytest.mark.parametrize(
    "folder",
    ["relativa/carpeta", "", "\\\\servidor\\recurso\\carpeta", "//servidor/recurso", "C:\\no\\existe\\nexo-descargas"],
)
def test_destination_must_be_an_existing_absolute_local_directory(harness, folder):
    harness.check()
    result = harness.call("prepare_download", output_dir=folder)
    assert (result["status"], result["reason"]) == ("failed", "invalid_destination")


def test_destination_rejects_a_file_an_existing_installer_and_no_space(harness, monkeypatch, tmp_path):
    harness.check()
    a_file = tmp_path / "archivo.txt"
    a_file.write_text("x")
    assert harness.prepare(a_file)["reason"] == "invalid_destination"
    (harness.downloads / NAME).write_bytes(b"previo")
    assert harness.prepare()["reason"] == "destination_exists"
    assert (harness.downloads / NAME).read_bytes() == b"previo"
    (harness.downloads / NAME).unlink()
    monkeypatch.setattr(channel_handler.shutil, "disk_usage", lambda _path: SimpleNamespace(free=len(DATA)))
    assert harness.prepare()["reason"] == "insufficient_space"


def test_destination_rejects_links_and_reparse_points(harness, monkeypatch):
    harness.check()
    real = channel_handler.is_link_or_reparse_point
    monkeypatch.setattr(
        channel_handler, "is_link_or_reparse_point", lambda item: item == harness.downloads or real(item)
    )
    assert harness.prepare()["reason"] == "destination_link"


def test_held_candidate_expires(harness):
    harness.check()
    channel_handler._HELD["conv-a"].created -= channel_handler._HELD_TTL_SECONDS + 1
    assert harness.prepare()["reason"] == "no_candidate"


def test_checksum_mismatch_discards_the_download(harness):
    harness.check()
    plan = harness.prepare()
    harness.site.routes[INSTALLER] = Reply(b"x" * len(DATA))
    result = harness.approve(plan)
    assert (result["status"], result["reason"], result["download"]) == ("failed", "checksum_mismatch", None)
    assert list(harness.downloads.iterdir()) == []
    # Tras un fallo hay que elegir carpeta y aprobar de nuevo.
    assert harness.approve(plan)["reason"] == "approval_invalid"


def test_destination_appearing_after_approval_is_never_overwritten(harness):
    harness.check()
    plan = harness.prepare()
    (harness.downloads / NAME).write_bytes(b"creado despues")
    result = harness.approve(plan)
    assert (result["status"], result["reason"]) == ("failed", "destination_exists")
    assert (harness.downloads / NAME).read_bytes() == b"creado despues"
    assert [item.name for item in harness.downloads.iterdir()] == [NAME]


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        (lambda site: site.routes.update({LATEST: Reply(status=404)}), "repository_not_found"),
        (lambda site: site.routes.update({LATEST: Reply(status=403)}), "rate_limited"),
        (lambda site: site.routes.update({LATEST: Reply(status=429)}), "rate_limited"),
        (lambda site: site.routes.update({LATEST: Reply(status=503)}), "server_error"),
        (lambda site: site.routes.update({LATEST: Reply(status=400)}), "http_rejected"),
        (lambda site: site.failures.update({LATEST: requests.Timeout("lento")}), "network_unreachable"),
        (
            lambda site: site.routes.update({LATEST: Reply(json.dumps(release_payload(draft=True)).encode())}),
            "no_stable_release",
        ),
        (
            lambda site: site.routes.update({LATEST: Reply(json.dumps(release_payload(assets=[])).encode())}),
            "asset_missing",
        ),
        (lambda site: site.routes.update({SUMS: Reply(b"")}), "checksum_missing"),
        (lambda site: site.routes.update({SUMS: Reply(f"{'0' * 64}  {NAME}\n".encode())}), "checksum_mismatch"),
        (lambda site: site.routes.update({LATEST: Reply(b"no es json")}), "release_rejected"),
        (
            lambda site: site.routes.update({LATEST: Reply(b"x", headers={"Content-Length": str(2**30)})}),
            "download_limit",
        ),
    ],
)
def test_channel_failures_become_stable_reasons_without_leaking_detail(harness, setup, reason):
    setup(harness.site)
    result = harness.check()
    assert (result["status"], result["reason"], result["candidate"]) == ("failed", reason, None)
    assert "fixture" not in json.dumps(result) and "sin red" not in json.dumps(result)


def test_unsupported_release_target_maps_to_its_reason(harness):
    # La comprobacion previa ya filtra el target; el canal sigue siendo la ultima defensa.
    with pytest.raises(ValueError) as caught:
        GitHubReleaseChannel(REPO, session=harness.site).check("1.0.0", "plan9-x64")
    assert channel_handler._reason(caught.value) == "unsupported_target"


def test_a_second_operation_while_busy_is_refused(harness):
    channel_handler._BUSY.add("conv-a")
    assert harness.check()["reason"] == "busy"
    assert harness.site.urls == []
    channel_handler._BUSY.clear()
    assert harness.check()["status"] == "available"


def test_linux_defaults_to_appimage_and_deb_is_an_explicit_option(harness):
    name = "Nexo Desktop-1.2.0-x86_64.AppImage"
    deb = "Nexo Desktop-1.2.0-amd64.deb"
    sums = f"{SHA}  {name}\n{SHA}  {deb}\n".encode()
    assets = [{"name": item, "browser_download_url": BASE + quote(item), "size": len(DATA)} for item in (name, deb)] + [
        {"name": "SHA256SUMS.txt", "browser_download_url": SUMS}
    ]
    harness.site.routes[LATEST] = Reply(json.dumps(release_payload(assets=assets)).encode())
    harness.site.routes[SUMS] = Reply(sums)
    assert harness.check(target="linux-x64")["candidate"]["asset_name"] == name
    assert harness.check(target="linux-x64", package_format="deb")["candidate"]["asset_name"] == deb


@pytest.mark.parametrize(
    "request_fields",
    [
        {
            "operation": "check",
            "repository": REPO,
            "target": "windows-x64",
            "current_version": "1.0.0",
            "download_url": "https://github.com/x",
        },
        {
            "operation": "check",
            "repository": REPO,
            "target": "windows-x64",
            "current_version": "1.0.0",
            "output_dir": "C:\\x",
        },
        {"operation": "check", "repository": REPO, "target": "windows-x64"},
        {"operation": "check", "repository": 7, "target": "windows-x64", "current_version": "1.0.0"},
        {"operation": "prepare_download"},
        {"operation": "prepare_download", "output_dir": "C:\\x", "asset_name": "otro.exe"},
        {"operation": "download", "approval_id": "a", "confirmation_token": "b", "approved": "yes"},
        {
            "operation": "download",
            "approval_id": "a",
            "confirmation_token": "b",
            "approved": True,
            "output_dir": "C:\\x",
        },
        {"operation": "instalar"},
        {"operation": 3},
        {},
    ],
)
def test_malformed_or_renderer_controlled_fields_are_rejected_before_any_work(harness, request_fields):
    with pytest.raises(ValueError):
        channel_handler.handle(harness.context, {"type": "release.channel", **request_fields})
    assert harness.emitted == [] and harness.site.urls == []


def test_work_runs_on_its_own_thread_not_the_reader(monkeypatch, tmp_path):
    harness = Harness(tmp_path, monkeypatch, inline=False)
    seen: list[str] = []
    done = threading.Event()

    def emit(event):
        seen.append(threading.current_thread().name)
        done.set()

    context = RequestContext("release.channel", "conv-a", "req-1", emit, harness.context.scope, harness.context.session)
    channel_handler.handle(
        context,
        {
            "type": "release.channel",
            "operation": "check",
            "repository": REPO,
            "target": "windows-x64",
            "current_version": "1.0.0",
        },
    )
    assert done.wait(10)
    assert seen == ["nexo-release-channel"]
