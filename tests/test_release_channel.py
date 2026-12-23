from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from unittest.mock import Mock
from urllib.parse import quote

import pytest
import requests

from nexo.updater import GitHubReleaseChannel, release_channel_main

REPO = "owner/nexo"
DATA = b"installer fixture: never execute"
NAME = "Nexo Desktop-1.2.0-x64.exe"
SHA = hashlib.sha256(DATA).hexdigest()
BASE = f"https://github.com/{REPO}/releases/download/v1.2.0/"


@pytest.fixture
def download_dir(tmp_path):
    path = tmp_path / "downloads-isolated"
    path.mkdir()
    return path


class Response:
    def __init__(self, data=b"", *, status=200, headers=None, chunks=None):
        self.data = data
        self.status_code = status
        self.headers = headers or {}
        self.chunks = chunks
        self.closed = False

    def iter_content(self, chunk_size):
        yield from self.chunks if self.chunks is not None else [self.data]

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError("network fixture")

    def close(self):
        self.closed = True


def payload():
    return {
        "tag_name": "v1.2.0",
        "draft": False,
        "prerelease": False,
        "assets": [
            {"name": NAME, "browser_download_url": BASE + quote(NAME), "size": len(DATA), "digest": "sha256:" + SHA},
            {"name": "SHA256SUMS.txt", "browser_download_url": BASE + "SHA256SUMS.txt"},
        ],
    }


def channel(meta=None, sums=None, binary=None):
    responses = [
        Response(json.dumps(meta if meta is not None else payload()).encode()),
        Response(sums if sums is not None else f"{SHA}  {NAME}\n".encode()),
        binary or Response(DATA),
    ]
    session = Mock()
    session.get.side_effect = responses
    return GitHubReleaseChannel(REPO, session=session), session, responses


def test_explicit_check_and_download_preserve_existing_data(download_dir):
    target = download_dir / "downloads"
    target.mkdir()
    sentinel = download_dir / "license.json"
    sentinel.write_bytes(b"keep")
    client, session, responses = channel()
    assert session.get.call_count == 0  # No network on construction/import.
    offer = client.check("1.0.0", "windows-x64")
    assert offer is not None and offer.sha256 == SHA
    assert offer.to_dict()["target"] == "windows-x64"
    assert session.get.call_count == 2  # Installer not fetched by a check.
    assert session.get.call_args_list[0].kwargs["headers"]["Accept"] == "application/vnd.github+json"
    assert session.get.call_args_list[1].kwargs["headers"]["Accept"] == "application/octet-stream"
    path = client.download(offer, target)
    assert path.read_bytes() == DATA
    assert sentinel.read_bytes() == b"keep"
    assert list(target.iterdir()) == [path]
    assert all(r.closed for r in responses)
    assert all(call.kwargs["allow_redirects"] is False for call in session.get.call_args_list)


@pytest.mark.parametrize("version", ["1.2.0", "1.3.0"])
def test_same_or_older_release_is_not_an_update(version):
    client, session, _ = channel()
    assert client.check(version, "windows-x64") is None
    assert session.get.call_count == 1


@pytest.mark.parametrize(
    "change",
    [
        {"draft": True},
        {"prerelease": True},
        {"tag_name": "v1.2.0-rc.1"},
        {"tag_name": "v01.2.0"},
        {"tag_name": "../../1.2.0"},
        {"assets": []},
    ],
)
def test_rejects_unstable_invalid_and_missing_assets(change):
    meta = payload()
    meta.update(change)
    client, _, _ = channel(meta=meta)
    with pytest.raises(ValueError):
        client.check("1.0.0", "windows-x64")


@pytest.mark.parametrize(
    "sums",
    [
        b"",
        f"{'0' * 64}  other.exe\n".encode(),
        f"{SHA}  {NAME}\n{SHA}  {NAME}\n".encode(),
        f"{'0' * 64}  {NAME}\n".encode(),
    ],
)
def test_checksum_required_unique_and_consistent(sums):
    client, _, _ = channel(sums=sums)
    with pytest.raises(ValueError):
        client.check("1.0.0", "windows-x64")


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.invalid/file",
        "http://github.com/file",
        "https://github.com.evil.invalid/file",
        "https://github.com:444/file",
        "https://user:pass@github.com/file",
        "https://github.com/owner/other/releases/download/v1.2.0/" + quote(NAME),
    ],
)
def test_asset_origin_cannot_escape_repository(url):
    meta = payload()
    meta["assets"][0]["browser_download_url"] = url
    client, session, _ = channel(meta=meta)
    with pytest.raises(ValueError):
        client.check("1.0.0", "windows-x64")
    assert session.get.call_count == 1


def test_redirect_to_untrusted_host_is_rejected_before_request():
    session = Mock()
    first = Response(status=302, headers={"Location": "http://127.0.0.1/secrets"})
    session.get.return_value = first
    client = GitHubReleaseChannel(REPO, session=session)
    with pytest.raises(ValueError):
        client.check("1.0.0", "windows-x64")
    assert first.closed and session.get.call_count == 1


def test_cdn_redirect_is_allowed_and_bounded(download_dir):
    client, session, responses = channel()
    offer = client.check("1.0.0", "windows-x64")
    redirect = Response(
        status=302, headers={"Location": "https://release-assets.githubusercontent.com/asset?sig=fixture"}
    )
    final = Response(DATA)
    session.get.side_effect = [redirect, final]
    assert client.download(offer, download_dir).read_bytes() == DATA
    assert redirect.closed and final.closed


@pytest.mark.parametrize(
    "binary",
    [
        Response(b"tampered"),
        Response(chunks=[DATA, b"extra"]),
        Response(DATA, headers={"Content-Length": str(len(DATA) + 1)}),
    ],
)
def test_bad_download_removes_partial_and_never_publishes(download_dir, binary):
    client, _, _ = channel(binary=binary)
    offer = client.check("1.0.0", "windows-x64")
    with pytest.raises(ValueError):
        client.download(offer, download_dir)
    assert not list(download_dir.iterdir())
    assert binary.closed


def test_existing_installer_is_never_overwritten(download_dir):
    client, _, _ = channel()
    offer = client.check("1.0.0", "windows-x64")
    destination = download_dir / NAME
    destination.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        client.download(offer, download_dir)
    assert destination.read_bytes() == b"original"
    assert list(download_dir.iterdir()) == [destination]


def test_forged_offer_cannot_write_traversal(download_dir):
    client, session, _ = channel()
    offer = client.check("1.0.0", "windows-x64")
    with pytest.raises(ValueError):
        client.download(replace(offer, asset_name="../escape.exe"), download_dir)
    assert session.get.call_count == 2
    assert not list(download_dir.iterdir())


def test_metadata_limit_closes_response():
    client, session, _ = channel()
    client.MAX_METADATA = 4
    response = Response(chunks=[b"123", b"456"])
    session.get.side_effect = [response]
    with pytest.raises(ValueError):
        client.check("1.0.0", "windows-x64")
    assert response.closed


def test_network_failure_during_download_cleans_temp(download_dir):
    client, session, _ = channel()
    offer = client.check("1.0.0", "windows-x64")
    session.get.side_effect = requests.Timeout("fixture")
    with pytest.raises(requests.Timeout):
        client.download(offer, download_dir)
    assert not list(download_dir.iterdir())


def test_cli_calls_production_channel_without_executing_installer(monkeypatch, download_dir, capsys):
    client, _, _ = channel()
    monkeypatch.setattr("nexo.updater.GitHubReleaseChannel", lambda repo: client)
    # argparse needs the target list even when the constructor is replaced.
    monkeypatch.setattr("nexo.updater.GitHubReleaseChannel._TARGETS", client._TARGETS, raising=False)
    code = release_channel_main(
        [
            "download-release",
            "--repository",
            REPO,
            "--target",
            "windows-x64",
            "--current-version",
            "1.0.0",
            "--output-dir",
            str(download_dir),
        ]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "downloaded"
    assert (download_dir / NAME).read_bytes() == DATA


@pytest.mark.parametrize(
    "target,suffix",
    [("linux-x64", ".AppImage"), ("linux-arm64", ".deb"), ("macos-arm64", ".dmg"), ("windows-arm64", ".exe")],
)
def test_native_target_selection(target, suffix):
    architecture = target.rsplit("-", 1)[1]
    if target == "linux-x64":
        architecture = "amd64" if suffix == ".deb" else "x86_64"
    name = f"Nexo Desktop-1.2.0-{architecture}{suffix}"
    meta = payload()
    meta["assets"][0].update(name=name, browser_download_url=BASE + quote(name))
    client, _, _ = channel(meta=meta, sums=f"{SHA}  {name}\n".encode())
    offer = client.check("1.0.0", target, package_format="deb" if suffix == ".deb" else "")
    assert offer.asset_name == name


def test_redirect_loop_stops_and_closes():
    session = Mock()
    response = Response(status=302, headers={"Location": "https://github.com/loop"})
    session.get.return_value = response
    with pytest.raises(ValueError, match="redirecciones"):
        GitHubReleaseChannel(REPO, session=session).check("1.0.0", "windows-x64")
    assert session.get.call_count == 6 and response.closed


def test_linked_output_parent_is_rejected(monkeypatch, download_dir):
    client, session, _ = channel()
    offer = client.check("1.0.0", "windows-x64")
    monkeypatch.setattr("nexo.conversation_paths.is_link_or_reparse_point", lambda p: p == download_dir)
    with pytest.raises(ValueError, match="enlace"):
        client.download(offer, download_dir)
    assert session.get.call_count == 2
    assert not list(download_dir.iterdir())


def test_cli_failure_is_explicit_and_redacts_network_detail(monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise requests.Timeout("do not print provider details")

    monkeypatch.setattr(GitHubReleaseChannel, "check", fail)
    assert (
        release_channel_main(
            ["check-release", "--repository", REPO, "--target", "windows-x64", "--current-version", "1.0.0"]
        )
        == 1
    )
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "failed"
    assert "provider" not in output["error"]
