from __future__ import annotations

import json
import os
import platform
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

from nexo.archive_paths import (
    ZipExtractionLimits,
    copy_zip_member_bounded,
    safe_archive_member,
    validate_zip_member_count,
    zip_stream_size,
)
from nexo.archive_snapshot import archive_snapshot
from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")
DEFAULT_RELEASE_ZIP_LIMITS = ZipExtractionLimits(
    max_members=10_000,
    max_member_bytes=128 * 1024 * 1024,
    max_total_bytes=768 * 1024 * 1024,
    max_ratio=100,
)


def _win_fs_path(path: Path) -> Path:
    if os.name != "nt":
        return path
    raw = str(path)
    if raw.startswith("\\\\?\\"):
        return path
    normalized = os.path.abspath(raw)
    if len(normalized) < 180:
        return path
    if normalized.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + normalized.lstrip("\\"))
    return Path("\\\\?\\" + normalized)


def _host_platform() -> str:
    value = platform.system().lower()
    return {"darwin": "macos", "windows": "windows"}.get(value, value)


def _host_architecture() -> str:
    value = platform.machine().lower()
    return {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(value, value)


def _safe_member(name: str) -> Path:
    return safe_archive_member(name)


def _signature_payload(manifest: ReleaseManifest) -> dict[str, object]:
    return {
        "product": manifest.product,
        "version": manifest.version,
        "channel": manifest.channel,
        "archive_sha256": manifest.archive_sha256,
        "platforms": list(manifest.platforms),
        "architectures": list(manifest.architectures),
    }


def _version_tuple(version: str) -> tuple[int, int, int]:
    match = _VERSION_RE.fullmatch(version.strip())
    if not match:
        raise ValueError("version de release invalida")
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


@dataclass(frozen=True)
class ReleaseManifest:
    product: str
    version: str
    channel: str
    archive_sha256: str
    platforms: tuple[str, ...]
    architectures: tuple[str, ...]
    signed: bool = False
    key_id: str = ""
    signature: str = ""

    @classmethod
    def from_object(cls, payload: object) -> ReleaseManifest:
        if not isinstance(payload, dict):
            raise ValueError("manifest de release invalido")

        def values(key: str) -> tuple[str, ...]:
            raw = payload.get(key, ["any"])
            if isinstance(raw, str):
                raw = [raw]
            if not isinstance(raw, list):
                raise ValueError(f"{key} debe ser una lista")
            return tuple(str(item).strip().lower() for item in raw if str(item).strip())

        manifest = cls(
            product=str(payload.get("product", "")).strip(),
            version=str(payload.get("version", "")).strip(),
            channel=str(payload.get("channel", "stable")).strip().lower(),
            archive_sha256=str(payload.get("archive_sha256", "")).strip().lower(),
            platforms=values("platforms"),
            architectures=values("architectures"),
            signed=bool(payload.get("signed", False)),
            key_id=str(payload.get("key_id", "")).strip(),
            signature=str(payload.get("signature", "")).strip(),
        )
        manifest.validate()
        return manifest

    def validate(self) -> None:
        if not _ID_RE.fullmatch(self.product):
            raise ValueError("product de release invalido")
        _version_tuple(self.version)
        if self.channel not in {"stable", "experimental"}:
            raise ValueError("channel de release invalido")
        if not re.fullmatch(r"[0-9a-f]{64}", self.archive_sha256):
            raise ValueError("archive_sha256 requerido e invalido")
        if not self.platforms or not all(item in {"windows", "macos", "linux", "any"} for item in self.platforms):
            raise ValueError("platforms de release incompatibles")
        if not self.architectures or not all(item in {"x64", "arm64", "any"} for item in self.architectures):
            raise ValueError("architectures de release incompatibles")
        if self.signed and (not self.key_id or not self.signature):
            raise ValueError("release firmado requiere key_id y signature")

    def compatible(self) -> bool:
        return (_host_platform() in self.platforms or "any" in self.platforms) and (
            _host_architecture() in self.architectures or "any" in self.architectures
        )


@dataclass(frozen=True)
class UpdateCheck:
    manifest: ReleaseManifest
    archive_sha256: str
    signature_status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "product": self.manifest.product,
            "version": self.manifest.version,
            "channel": self.manifest.channel,
            "archive_sha256": self.archive_sha256,
            "signature_status": self.signature_status,
            "compatible": self.manifest.compatible(),
        }


class ReleaseUpdater:
    """Local release verifier and transactional installer.

    Network discovery is intentionally outside this class. A stable update
    requires a signed manifest; unsigned application is only allowed for an
    explicit experimental opt-in and never by default.
    """

    def __init__(
        self,
        install_root: Path,
        *,
        current_version: str,
        product: str = "nexo-agent",
        limits: ZipExtractionLimits | None = None,
    ) -> None:
        self.install_root = Path(install_root).resolve()
        self.current_version = current_version
        self.product = product
        self.limits = limits or DEFAULT_RELEASE_ZIP_LIMITS
        self.rollback_root = self.install_root.parent / ".nexo-rollback"
        self.rollback_manifest = self.rollback_root / "rollback.json"

    def inspect(self, archive_path: Path, manifest_path: Path) -> UpdateCheck:
        archive = Path(archive_path).resolve()
        manifest_file = Path(manifest_path).resolve()
        if not _win_fs_path(archive).is_file() or archive.suffix.lower() != ".zip":
            raise ValueError("el release debe ser un ZIP existente")
        with archive_snapshot(_win_fs_path(archive)) as (verified_archive, digest):
            return self._inspect_verified(verified_archive, digest, manifest_file)

    def _inspect_verified(
        self,
        archive: BinaryIO,
        digest: str,
        manifest_file: Path,
        *,
        limits: ZipExtractionLimits | None = None,
    ) -> UpdateCheck:
        active_limits = limits or self.limits
        manifest = ReleaseManifest.from_object(json.loads(_win_fs_path(manifest_file).read_text(encoding="utf-8")))
        if manifest.product != self.product:
            raise ValueError("el release pertenece a otro producto")
        if digest != manifest.archive_sha256:
            raise ValueError("sha256 del release no coincide con su manifiesto")
        if not manifest.compatible():
            raise ValueError("el release no es compatible con esta plataforma o arquitectura")
        if _version_tuple(manifest.version) <= _version_tuple(self.current_version):
            raise ValueError("el release no es mas reciente que la version instalada")
        with zipfile.ZipFile(archive) as bundle:
            infolist = bundle.infolist()
            validate_zip_member_count(infolist, active_limits)
            members = [_safe_member(info.filename) for info in infolist]
            if not any(item.parts[:1] == ("payload",) for item in members):
                raise ValueError("el release no contiene payload/")
        if manifest.signed:
            from nexo.licensing import LicenseVerifier

            try:
                LicenseVerifier().verify(
                    {
                        "schema": "nexo.license",
                        "version": "1.0",
                        "algorithm": "ed25519",
                        "key_id": manifest.key_id,
                        "signature": manifest.signature,
                        "payload": _signature_payload(manifest),
                    }
                )
            except (ImportError, KeyError, ValueError) as exc:
                raise ValueError(f"firma del release invalida: {exc}") from exc
            signature_status = "valid"
        else:
            signature_status = "unsigned-experimental"
        return UpdateCheck(manifest=manifest, archive_sha256=digest, signature_status=signature_status)

    def apply(
        self,
        archive_path: Path,
        manifest_path: Path,
        *,
        allow_unsigned_experimental: bool = False,
        limits: ZipExtractionLimits | None = None,
    ) -> UpdateCheck:
        archive = Path(archive_path).resolve()
        archive_fs = _win_fs_path(archive)
        if not archive_fs.is_file() or archive.suffix.lower() != ".zip":
            raise ValueError("el release debe ser un ZIP existente")
        active_limits = limits or self.limits
        with archive_snapshot(archive_fs) as (verified_archive, digest):
            check = self._inspect_verified(
                verified_archive,
                digest,
                Path(manifest_path).resolve(),
                limits=active_limits,
            )
            if not check.manifest.signed and not (
                check.manifest.channel == "experimental" and allow_unsigned_experimental
            ):
                raise ValueError("un release sin firma solo puede aplicarse con opt-in experimental explicito")
            parent_fs = _win_fs_path(self.install_root.parent)
            parent_fs.mkdir(parents=True, exist_ok=True)
            temporary = Path(tempfile.mkdtemp(prefix="nxu-", dir=str(parent_fs)))
            temporary_fs = _win_fs_path(temporary)
            install_fs = _win_fs_path(self.install_root)
            rollback_fs = _win_fs_path(self.rollback_root)
            backup = self.rollback_root / f"{self.current_version}-{check.manifest.version}"
            backup_fs = _win_fs_path(backup)
            try:
                with zipfile.ZipFile(verified_archive) as bundle:
                    infolist = bundle.infolist()
                    validate_zip_member_count(infolist, active_limits)
                    archive_bytes = zip_stream_size(bundle)
                    total_written = 0
                    for info in infolist:
                        safe = _safe_member(info.filename)
                        mode = (info.external_attr >> 16) & 0o170000
                        if mode == 0o120000:
                            raise ValueError("el release no puede contener enlaces simbolicos")
                        if safe.parts[:1] != ("payload",) or info.is_dir():
                            continue
                        destination = _win_fs_path(temporary.joinpath(*safe.parts[1:]))
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        total_written += copy_zip_member_bounded(
                            bundle,
                            info,
                            destination,
                            limits=active_limits,
                            total_written=total_written,
                            archive_bytes=archive_bytes,
                        )
                rollback_fs.mkdir(parents=True, exist_ok=True)
                if backup_fs.exists():
                    raise FileExistsError(f"ya existe un rollback para {check.manifest.version}")
                if install_fs.exists():
                    os.replace(install_fs, backup_fs)
                try:
                    os.replace(temporary_fs, install_fs)
                except Exception:
                    if backup_fs.exists():
                        os.replace(backup_fs, install_fs)
                    raise
                if backup_fs.exists():
                    self._record_backup(check.manifest.version, backup)
            finally:
                shutil.rmtree(temporary_fs, ignore_errors=True)
            return check

    def _read_rollback_entries(self) -> list[dict[str, str]]:
        try:
            payload = json.loads(_win_fs_path(self.rollback_manifest).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        entries = payload.get("entries") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            return []
        return [item for item in entries if isinstance(item, dict)]

    def _write_rollback_entries(self, entries: list[dict[str, str]]) -> None:
        _win_fs_path(self.rollback_root).mkdir(parents=True, exist_ok=True)
        temporary = _win_fs_path(self.rollback_manifest.with_name(self.rollback_manifest.name + ".tmp"))
        temporary.write_text(json.dumps({"entries": entries}, indent=2), encoding="utf-8")
        os.replace(temporary, _win_fs_path(self.rollback_manifest))

    def _record_backup(self, target_version: str, backup: Path) -> None:
        """Persiste que backup restaura la version anterior a target_version (sobrevive reinicios)."""
        entries = [item for item in self._read_rollback_entries() if item.get("to") != target_version]
        entries.append(
            {
                "from": self.current_version,
                "to": target_version,
                "backup": backup.name,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        self._write_rollback_entries(entries)

    def _find_backup(self, version: str) -> Path:
        """Localiza el backup que deshace la actualizacion a version, sin depender de current_version."""
        for item in self._read_rollback_entries():
            if item.get("to") == version and item.get("backup"):
                name = str(item["backup"])
                # rollback.json es un archivo en disco: solo se aceptan nombres simples
                # dentro de rollback_root (nada de rutas absolutas ni "..").
                if Path(name).name != name or name in {".", ".."}:
                    continue
                candidate = self.rollback_root / name
                if _win_fs_path(candidate).is_dir():
                    return candidate
        suffix = f"-{version}"
        matches = []
        rollback_fs = _win_fs_path(self.rollback_root)
        if rollback_fs.is_dir():
            matches = [
                self.rollback_root / path.name
                for path in rollback_fs.iterdir()
                if path.is_dir() and path.name.endswith(suffix) and not path.name.startswith("replaced-")
            ]
        if len(matches) > 1:
            raise KeyError(f"rollback ambiguo para {version}: {len(matches)} backups candidatos")
        if not matches:
            raise KeyError(f"rollback no disponible para {version}")
        return matches[0]

    def rollback(self, version: str) -> None:
        backup = self._find_backup(version)
        backup_fs = _win_fs_path(backup)
        install_fs = _win_fs_path(self.install_root)
        current_backup_fs = _win_fs_path(self.rollback_root / f"replaced-{version}")
        if install_fs.exists():
            os.replace(install_fs, current_backup_fs)
        os.replace(backup_fs, install_fs)
        shutil.rmtree(current_backup_fs, ignore_errors=True)
        self._write_rollback_entries([item for item in self._read_rollback_entries() if item.get("to") != version])


@dataclass(frozen=True)
class ReleaseOffer:
    """A verified installer offer, retained by the host until explicit download."""

    version: str
    release_url: str
    asset_name: str
    download_url: str
    sha256: str
    size: int
    target: str

    def to_dict(self) -> dict[str, object]:
        from dataclasses import asdict

        return asdict(self)


class GitHubReleaseChannel:
    """Opt-in stable release discovery and verified download; never executes installers.

    Constructing this object does no I/O. Every check/download is an explicit
    host action. Checksums establish byte equality, not publisher identity.
    """

    MAX_METADATA = 1024 * 1024
    MAX_INSTALLER = 1024 * 1024 * 1024
    _TARGETS = {
        "windows-x64": ("x64", ".exe"),
        "windows-arm64": ("arm64", ".exe"),
        "macos-x64": ("x64", ".dmg"),
        "macos-arm64": ("arm64", ".dmg"),
        "linux-x64": ("x86_64", ".AppImage"),
        "linux-arm64": ("arm64", ".AppImage"),
    }

    def __init__(self, repository: str, *, session=None) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}", repository):
            raise ValueError("repositorio GitHub invalido")
        self.repository = repository
        self._session = session

    def _http(self, *, destination: str = "", grant: EgressGrant | None = None):
        if is_privacy_strict():
            raise ValueError("canal de releases bloqueado por privacy_strict")
        target = destination or f"https://api.github.com/repos/{self.repository}"
        active = grant or EgressGrant(
            component="web_github",
            destination=target,
            purpose="github_release_channel",
            data_categories=("release_metadata",),
            expires_at=4_102_444_800.0,
        )
        allowed, reason = authorize_component_egress(
            active,
            privacy_strict=is_privacy_strict(),
            category="release_metadata",
            channel="web_github",
            destination=target,
            consume=True,
        )
        if not allowed:
            raise ValueError(f"canal de releases bloqueado ({reason})")
        if self._session is None:
            import requests

            self._session = requests.Session()
            # No ambient credentials, cookies from other sessions or .netrc.
            self._session.trust_env = False
        return self._session

    @staticmethod
    def _allowed_url(url: str) -> None:
        from urllib.parse import urlsplit

        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname
            not in {
                "api.github.com",
                "github.com",
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            }
            or parsed.port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise ValueError("URL de release fuera del canal GitHub permitido")

    def _chunks(self, url: str, *, limit: int, seconds: float = 120):
        from time import monotonic
        from urllib.parse import urljoin

        if is_privacy_strict():
            raise ValueError("canal de releases bloqueado por privacy_strict")
        deadline = monotonic() + seconds
        for _ in range(6):
            self._allowed_url(url)
            response = self._http(destination=url).get(
                url,
                stream=True,
                allow_redirects=False,
                timeout=(5, 30),
                headers={
                    "User-Agent": "Nexo-release-check",
                    "Accept": "application/vnd.github+json"
                    if url.startswith("https://api.github.com/")
                    else "application/octet-stream",
                },
            )
            try:
                if response.status_code in {301, 302, 303, 307, 308}:
                    url = urljoin(url, response.headers.get("Location", ""))
                    continue
                response.raise_for_status()
                length = response.headers.get("Content-Length")
                if length is not None and (not length.isdecimal() or int(length) > limit):
                    raise ValueError("release excede el limite de descarga")
                total = 0
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if monotonic() > deadline:
                        raise ValueError("tiempo de descarga agotado")
                    total += len(chunk)
                    if total > limit:
                        raise ValueError("release excede el limite de descarga")
                    if chunk:
                        yield chunk
                return
            finally:
                response.close()
        raise ValueError("demasiadas redirecciones de release")

    def _read(self, url: str) -> bytes:
        return b"".join(self._chunks(url, limit=self.MAX_METADATA))

    def _asset_url(self, value: object, *, tag: str, name: str) -> str:
        from urllib.parse import unquote, urlsplit

        if not isinstance(value, str):
            raise ValueError("URL de artefacto invalida")
        self._allowed_url(value)
        parsed = urlsplit(value)
        if (
            parsed.hostname != "github.com"
            or parsed.query
            or unquote(parsed.path) != f"/{self.repository}/releases/download/{tag}/{name}"
        ):
            raise ValueError("el artefacto no pertenece al release esperado")
        return value

    def check(self, current_version: str, target: str, *, package_format: str = "") -> ReleaseOffer | None:
        if is_privacy_strict():
            raise ValueError("canal de releases bloqueado por privacy_strict")
        if target not in self._TARGETS:
            raise ValueError("target de release invalido")
        architecture, suffix = self._TARGETS[target]
        if package_format:
            if not target.startswith("linux-") or package_format != "deb":
                raise ValueError("formato de release invalido")
            suffix = ".deb"
            architecture = "amd64" if target == "linux-x64" else "arm64"
        payload = json.loads(self._read(f"https://api.github.com/repos/{self.repository}/releases/latest"))
        if not isinstance(payload, dict) or payload.get("draft") is not False or payload.get("prerelease") is not False:
            raise ValueError("se requiere un release estable publicado")
        tag = payload.get("tag_name")
        if not isinstance(tag, str) or not re.fullmatch(r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", tag):
            raise ValueError("tag estable invalido")
        version = tag.removeprefix("v")
        if _version_tuple(version) <= _version_tuple(current_version):
            return None
        asset_name = f"Nexo Desktop-{version}-{architecture}{suffix}"
        assets = payload.get("assets")
        if not isinstance(assets, list):
            raise ValueError("release sin artefactos")

        def asset(name: str) -> dict:
            found = [item for item in assets if isinstance(item, dict) and item.get("name") == name]
            if len(found) != 1:
                raise ValueError("release sin artefacto unico o sin SHA256SUMS.txt")
            return found[0]

        installer = asset(asset_name)
        sums = asset("SHA256SUMS.txt")
        download_url = self._asset_url(installer.get("browser_download_url"), tag=tag, name=asset_name)
        sums_url = self._asset_url(sums.get("browser_download_url"), tag=tag, name="SHA256SUMS.txt")
        size = installer.get("size")
        if type(size) is not int or not 0 < size <= self.MAX_INSTALLER:
            raise ValueError("tamano de instalador invalido")
        checksums = self._read(sums_url).decode("utf-8-sig")
        matches = []
        for line in checksums.splitlines():
            match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line)
            if match and match.group(2) == asset_name:
                matches.append(match.group(1).lower())
        if len(matches) != 1:
            raise ValueError("SHA-256 del instalador ausente o ambiguo")
        digest = matches[0]
        api_digest = installer.get("digest")
        if api_digest is not None and api_digest != f"sha256:{digest}":
            raise ValueError("SHA-256 de GitHub no coincide con SHA256SUMS.txt")
        return ReleaseOffer(
            version,
            f"https://github.com/{self.repository}/releases/tag/{tag}",
            asset_name,
            download_url,
            digest,
            size,
            target,
        )

    def download(self, offer: ReleaseOffer, output_directory: Path) -> Path:
        import hashlib
        from contextlib import closing
        from urllib.parse import unquote, urlsplit

        from nexo.conversation_paths import is_link_or_reparse_point

        if is_privacy_strict():
            raise ValueError("canal de releases bloqueado por privacy_strict")

        # Revalidate even host-retained offers; never accept an arbitrary renderer URL/path.
        if (
            offer.target not in self._TARGETS
            or not re.fullmatch(r"[0-9a-f]{64}", offer.sha256)
            or type(offer.size) is not int
            or not 0 < offer.size <= self.MAX_INSTALLER
        ):
            raise ValueError("oferta de release invalida")
        architecture, suffix = self._TARGETS[offer.target]
        allowed_names = {f"Nexo Desktop-{offer.version}-{architecture}{suffix}"}
        if offer.target.startswith("linux-"):
            deb_architecture = "amd64" if offer.target == "linux-x64" else "arm64"
            allowed_names.add(f"Nexo Desktop-{offer.version}-{deb_architecture}.deb")
        _version_tuple(offer.version)
        if offer.asset_name not in allowed_names:
            raise ValueError("nombre de instalador invalido")
        parts = unquote(urlsplit(offer.download_url).path).split("/")
        tag = parts[-2] if len(parts) >= 2 else ""
        if tag not in {offer.version, f"v{offer.version}"}:
            raise ValueError("version de artefacto invalida")
        self._asset_url(offer.download_url, tag=tag, name=offer.asset_name)
        directory = Path(os.path.abspath(output_directory.expanduser()))
        if any(is_link_or_reparse_point(item) for item in (directory, *directory.parents)):
            raise ValueError("directorio de descarga con enlace no permitido")
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / offer.asset_name
        temporary = None
        try:
            digest = hashlib.sha256()
            size = 0
            with tempfile.NamedTemporaryFile(prefix=".nexo-download-", dir=directory, delete=False) as stream:
                temporary = Path(stream.name)
                with closing(self._chunks(offer.download_url, limit=offer.size, seconds=1800)) as chunks:
                    for chunk in chunks:
                        stream.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            if size != offer.size or digest.hexdigest() != offer.sha256:
                raise ValueError("SHA-256 o tamano del instalador no coincide; descarga descartada")
            # Atomic no-clobber publication: an existing file/symlink cannot be overwritten.
            os.link(temporary, destination)
            return destination
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def release_channel_main(argv: list[str] | None = None) -> int:
    import argparse

    import requests

    parser = argparse.ArgumentParser(description="Canal opt-in: aviso y descarga SHA-256; no ejecuta instaladores")
    parser.add_argument("action", choices=["check-release", "download-release"])
    parser.add_argument("--repository", required=True, help="owner/repo del canal GitHub elegido")
    parser.add_argument("--target", required=True, choices=sorted(GitHubReleaseChannel._TARGETS))
    parser.add_argument("--current-version", required=True)
    parser.add_argument("--format", default="", choices=["", "deb"])
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args(argv)
    if args.action == "download-release" and args.output_dir is None:
        parser.error("download-release requiere --output-dir")
    try:
        channel = GitHubReleaseChannel(args.repository)
        offer = channel.check(args.current_version, args.target, package_format=args.format)
        result: dict[str, object] = {"status": "current" if offer is None else "available"}
        if offer is not None:
            result.update(offer.to_dict())
            if args.action == "download-release":
                result["path"] = str(channel.download(offer, args.output_dir))
                result["status"] = "downloaded"
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, requests.RequestException):
        print(json.dumps({"status": "failed", "error": "No se pudo verificar el canal o descargar el instalador"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(release_channel_main())
