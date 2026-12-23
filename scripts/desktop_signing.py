"""Windows signing and Authenticode verification helpers for Nexo Desktop."""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_DIR = REPO_ROOT / "desktop"
RELEASE_DIR = DESKTOP_DIR / "release"
TIMESTAMP_SERVER = "http://timestamp.digicert.com"
INSTALLER_PATTERN = "Nexo Desktop-*-*.exe"
NATIVE_SIGN_EXTS = (".exe", ".dll", ".node")
DEFAULT_REVOCATION_POLICY = "chain"
VERIFY_THUMBPRINT_ENV = "NEXO_WIN_EXPECTED_CERT_SHA1"
VERIFY_PUBLISHER_ENV = "NEXO_WIN_EXPECTED_PUBLISHER"
VERIFY_REVOCATION_ENV = "NEXO_WIN_VERIFY_REVOCATION"

WTD_UI_NONE = 2
WTD_REVOKE_NONE = 0
WTD_REVOKE_WHOLECHAIN = 1
WTD_CHOICE_FILE = 1
WTD_STATEACTION_VERIFY = 1
WTD_STATEACTION_CLOSE = 2
WTD_DISABLE_MD2_MD4 = 0x00000010
WTD_CACHE_ONLY_URL_RETRIEVAL = 0x00001000

_VERIFY_MESSAGES = {
    0x800B0004: ("Untrusted", "el sujeto no es confiable"),
    0x800B0100: ("NotSigned", "el archivo no tiene firma Authenticode"),
    0x800B0101: ("Expired", "certificado expirado"),
    0x800B0109: ("UntrustedRoot", "raiz de certificado no confiable"),
    0x800B0111: ("Distrusted", "certificado explicitamente no confiable"),
    0x80096010: ("BadDigest", "hash/firma invalida"),
}


@dataclass(frozen=True)
class SignatureStatus:
    path: Path
    status: str
    message: str = ""
    subject: str = ""
    thumbprint: str = ""

    @property
    def valid(self) -> bool:
        return self.status == "Valid"


class SigningError(RuntimeError):
    """Raised when a required signing step cannot be completed."""


@dataclass(frozen=True)
class VerificationPolicy:
    """Expected signer identity and revocation requirements for release gates."""

    expected_thumbprints: tuple[str, ...] = ()
    expected_publishers: tuple[str, ...] = ()
    revocation: str = DEFAULT_REVOCATION_POLICY

    @classmethod
    def from_env(
        cls,
        *,
        expected_thumbprints: Sequence[str] | None = None,
        expected_publishers: Sequence[str] | None = None,
        revocation: str | None = None,
    ) -> VerificationPolicy:
        thumbprint_values = (
            _env_values(VERIFY_THUMBPRINT_ENV, "NEXO_WIN_CERT_SHA1")
            if expected_thumbprints is None
            else _split_config_values(expected_thumbprints)
        )
        publisher_values = (
            _env_values(VERIFY_PUBLISHER_ENV, "NEXO_WIN_CERT_SUBJECT_NAME")
            if expected_publishers is None
            else _split_config_values(expected_publishers)
        )
        revocation_value = _env(VERIFY_REVOCATION_ENV) if revocation is None else revocation
        return cls(
            expected_thumbprints=tuple(
                normalized
                for value in thumbprint_values
                if (normalized := _normalize_thumbprint(value))
            ),
            expected_publishers=tuple(value.strip() for value in publisher_values if value.strip()),
            revocation=_normalize_revocation_policy(revocation_value),
        )

    @property
    def requires_identity(self) -> bool:
        return bool(self.expected_thumbprints or self.expected_publishers)


@dataclass(frozen=True)
class SigningReadiness:
    ready: bool
    status: str
    message: str
    signtool: str = ""
    identity_source: str = ""
    expected_identity: str = ""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _split_config_values(values: Sequence[str]) -> tuple[str, ...]:
    parts: list[str] = []
    for value in values:
        parts.extend(part.strip() for part in value.replace(";", ",").split(","))
    return tuple(part for part in parts if part)


def _env_values(*names: str) -> tuple[str, ...]:
    for name in names:
        value = _env(name)
        if value:
            return _split_config_values((value,))
    return ()


def _normalize_thumbprint(value: str) -> str:
    return "".join(char for char in value if char.isalnum()).upper()


def _normalize_revocation_policy(value: str | None) -> str:
    raw = (value or DEFAULT_REVOCATION_POLICY).strip().casefold()
    if raw in {"", "chain", "wholechain", "whole-chain", "strict", "true", "1"}:
        return "chain"
    if raw in {"offline", "cache", "cache-only", "cache_only"}:
        return "offline"
    if raw in {"none", "disabled", "disable", "false", "0"}:
        return "none"
    raise SigningError(
        f"{VERIFY_REVOCATION_ENV} invalido: {value!r}. Usa chain, offline/cache-only o none."
    )


def _revocation_flags(policy: str) -> tuple[int, int]:
    normalized = _normalize_revocation_policy(policy)
    if normalized == "none":
        return WTD_REVOKE_NONE, WTD_DISABLE_MD2_MD4
    if normalized == "offline":
        return WTD_REVOKE_WHOLECHAIN, WTD_DISABLE_MD2_MD4 | WTD_CACHE_ONLY_URL_RETRIEVAL
    return WTD_REVOKE_WHOLECHAIN, WTD_DISABLE_MD2_MD4


def _merge_signature_identity(status: SignatureStatus, metadata: SignatureStatus) -> SignatureStatus:
    return SignatureStatus(
        path=status.path,
        status=status.status,
        message=status.message,
        subject=metadata.subject or status.subject,
        thumbprint=metadata.thumbprint or status.thumbprint,
    )


def _apply_verification_policy(status: SignatureStatus, policy: VerificationPolicy) -> SignatureStatus:
    if not status.valid:
        return status
    if not policy.requires_identity:
        return SignatureStatus(
            path=status.path,
            status="ExpectedSignerMissing",
            message=(
                "firma Authenticode valida pero no hay identidad esperada configurada; "
                f"define {VERIFY_THUMBPRINT_ENV} o {VERIFY_PUBLISHER_ENV} "
                "(tambien se aceptan NEXO_WIN_CERT_SHA1/NEXO_WIN_CERT_SUBJECT_NAME al firmar)"
            ),
            subject=status.subject,
            thumbprint=status.thumbprint,
        )
    if policy.expected_thumbprints:
        expected_thumbprints = tuple(_normalize_thumbprint(value) for value in policy.expected_thumbprints)
        actual = _normalize_thumbprint(status.thumbprint)
        if not actual:
            return SignatureStatus(
                path=status.path,
                status="SignerIdentityUnavailable",
                message="no se pudo leer el thumbprint del certificado firmante",
                subject=status.subject,
                thumbprint=status.thumbprint,
            )
        if actual not in expected_thumbprints:
            expected = ", ".join(expected_thumbprints)
            return SignatureStatus(
                path=status.path,
                status="UnexpectedSigner",
                message=f"thumbprint Authenticode inesperado: {actual}; esperado: {expected}",
                subject=status.subject,
                thumbprint=status.thumbprint,
            )
    if policy.expected_publishers:
        actual_subject = status.subject.strip()
        if not actual_subject:
            return SignatureStatus(
                path=status.path,
                status="SignerIdentityUnavailable",
                message="no se pudo leer el publisher/subject del certificado firmante",
                subject=status.subject,
                thumbprint=status.thumbprint,
            )
        actual_folded = actual_subject.casefold()
        if not any(expected.casefold() in actual_folded for expected in policy.expected_publishers):
            expected = " | ".join(policy.expected_publishers)
            return SignatureStatus(
                path=status.path,
                status="UnexpectedSigner",
                message=f"publisher Authenticode inesperado: {actual_subject}; esperado: {expected}",
                subject=status.subject,
                thumbprint=status.thumbprint,
            )
    return status


def is_windows() -> bool:
    return sys.platform.startswith("win")


def find_signtool() -> Path | None:
    configured = os.environ.get("NEXO_SIGNTOOL_EXE") or os.environ.get("SIGNTOOL_EXE")
    if configured:
        path = Path(configured)
        return path if path.exists() else None
    found = shutil.which("signtool.exe")
    if found:
        return Path(found)
    kits_root = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    candidates = sorted(kits_root.glob(r"*\x64\signtool.exe"), reverse=True)
    return candidates[0] if candidates else None


def _powershell_authenticode(path: Path) -> SignatureStatus:
    command = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        (
            "& { param([string]$Target) "
            "Import-Module Microsoft.PowerShell.Security; "
            "$sig = Get-AuthenticodeSignature -LiteralPath $Target; "
            "[pscustomobject]@{"
            "Status=[string]$sig.Status;"
            "StatusMessage=[string]$sig.StatusMessage;"
            "Subject=[string]$sig.SignerCertificate.Subject;"
            "Thumbprint=[string]$sig.SignerCertificate.Thumbprint"
            "} | ConvertTo-Json -Compress }"
        ),
        str(path),
    ]
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    if completed.returncode != 0:
        return SignatureStatus(path=path, status="ERROR", message=(completed.stderr or completed.stdout).strip())
    try:
        payload = json.loads((completed.stdout or "{}").strip())
    except json.JSONDecodeError as exc:
        return SignatureStatus(path=path, status="ERROR", message=f"PowerShell Authenticode JSON invalido: {exc}")
    return SignatureStatus(
        path=path,
        status=str(payload.get("Status") or ""),
        message=str(payload.get("StatusMessage") or ""),
        subject=str(payload.get("Subject") or ""),
        thumbprint=str(payload.get("Thumbprint") or ""),
    )


class _GUID(ctypes.Structure):
    _fields_ = (
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    )


class _WINTRUST_FILE_INFO(ctypes.Structure):
    _fields_ = (
        ("cbStruct", ctypes.c_ulong),
        ("pcwszFilePath", ctypes.c_wchar_p),
        ("hFile", ctypes.c_void_p),
        ("pgKnownSubject", ctypes.c_void_p),
    )


class _WINTRUST_DATA(ctypes.Structure):
    _fields_ = (
        ("cbStruct", ctypes.c_ulong),
        ("pPolicyCallbackData", ctypes.c_void_p),
        ("pSIPClientData", ctypes.c_void_p),
        ("dwUIChoice", ctypes.c_ulong),
        ("fdwRevocationChecks", ctypes.c_ulong),
        ("dwUnionChoice", ctypes.c_ulong),
        ("pFile", ctypes.c_void_p),
        ("dwStateAction", ctypes.c_ulong),
        ("hWVTStateData", ctypes.c_void_p),
        ("pwszURLReference", ctypes.c_wchar_p),
        ("dwProvFlags", ctypes.c_ulong),
        ("dwUIContext", ctypes.c_ulong),
    )


def _winverifytrust_authenticode(path: Path, *, revocation: str = DEFAULT_REVOCATION_POLICY) -> SignatureStatus:
    revocation_checks, provider_flags = _revocation_flags(revocation)
    action = _GUID(
        0x00AAC56B,
        0xCD44,
        0x11D0,
        (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
    )
    file_info = _WINTRUST_FILE_INFO(
        ctypes.sizeof(_WINTRUST_FILE_INFO),
        str(path),
        None,
        None,
    )
    data = _WINTRUST_DATA(
        ctypes.sizeof(_WINTRUST_DATA),
        None,
        None,
        WTD_UI_NONE,
        revocation_checks,
        WTD_CHOICE_FILE,
        ctypes.cast(ctypes.pointer(file_info), ctypes.c_void_p),
        WTD_STATEACTION_VERIFY,
        None,
        None,
        provider_flags,
        0,
    )
    wintrust = ctypes.windll.wintrust
    wintrust.WinVerifyTrust.argtypes = (ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(_WINTRUST_DATA))
    wintrust.WinVerifyTrust.restype = ctypes.c_long
    result = int(wintrust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(data))) & 0xFFFFFFFF
    data.dwStateAction = WTD_STATEACTION_CLOSE
    wintrust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(data))
    if result == 0:
        return SignatureStatus(path=path, status="Valid", message=f"firma Authenticode valida; revocation={revocation}")
    status, message = _VERIFY_MESSAGES.get(result, ("Invalid", f"WinVerifyTrust=0x{result:08X}"))
    return SignatureStatus(path=path, status=status, message=message)


def authenticode_status(path: Path, *, policy: VerificationPolicy | None = None) -> SignatureStatus:
    policy = policy or VerificationPolicy.from_env()
    if not is_windows():
        return SignatureStatus(path=path, status="UNSUPPORTED", message="Authenticode solo se verifica en Windows")
    if not path.exists():
        return SignatureStatus(path=path, status="MISSING", message="archivo no encontrado")
    try:
        status = _winverifytrust_authenticode(path, revocation=policy.revocation)
    except (AttributeError, OSError):
        status = _powershell_authenticode(path)
    else:
        if status.valid and policy.requires_identity:
            metadata = _powershell_authenticode(path)
            if metadata.status == "ERROR":
                return SignatureStatus(
                    path=path,
                    status="SignerIdentityUnavailable",
                    message=f"WinVerifyTrust valido, pero no se pudo leer identidad firmante: {metadata.message}",
                )
            status = _merge_signature_identity(status, metadata)
    return _apply_verification_policy(status, policy)


def _dedupe_paths(paths: list[Path]) -> tuple[Path, ...]:
    seen: set[str] = set()
    deduped: list[Path] = []
    for path in paths:
        key = str(path).casefold() if is_windows() else str(path)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(path)
    return tuple(deduped)


def _installer_artifacts(release_dir: Path) -> tuple[Path, ...]:
    return tuple(path for path in sorted(release_dir.glob(INSTALLER_PATTERN)) if path.is_file())


def _native_artifacts(release_dir: Path) -> tuple[Path, ...]:
    unpacked = release_dir / "win-unpacked"
    artifacts: list[Path] = [
        unpacked / "Nexo Desktop.exe",
        unpacked / "resources" / "bin" / "nexo-bridge.exe",
    ]
    if unpacked.exists():
        artifacts.extend(
            path
            for path in sorted(unpacked.rglob("*"))
            if path.is_file() and path.suffix.lower() in NATIVE_SIGN_EXTS
        )
    return _dedupe_paths(artifacts)


def release_artifacts(release_dir: Path = RELEASE_DIR, *, include_installer: bool = True) -> tuple[Path, ...]:
    artifacts: list[Path] = []
    if include_installer:
        installers = _installer_artifacts(release_dir)
        artifacts.extend(installers or (release_dir / INSTALLER_PATTERN,))
    artifacts.extend(_native_artifacts(release_dir))
    return _dedupe_paths(artifacts)


def verify_release_signatures(
    release_dir: Path = RELEASE_DIR,
    *,
    include_installer: bool = True,
    policy: VerificationPolicy | None = None,
) -> tuple[SignatureStatus, ...]:
    policy = policy or VerificationPolicy.from_env()
    return tuple(
        authenticode_status(path, policy=policy)
        for path in release_artifacts(release_dir, include_installer=include_installer)
    )


def assert_release_signed(
    release_dir: Path = RELEASE_DIR,
    *,
    include_installer: bool = True,
    policy: VerificationPolicy | None = None,
) -> tuple[SignatureStatus, ...]:
    policy = policy or VerificationPolicy.from_env()
    statuses = tuple(
        _apply_verification_policy(status, policy)
        for status in verify_release_signatures(release_dir, include_installer=include_installer, policy=policy)
    )
    invalid = [status for status in statuses if not status.valid]
    if invalid:
        lines = ["release Desktop no firmada o no confiable:"]
        for status in invalid:
            lines.append(f"- {status.path}: {status.status} {status.message}".rstrip())
        raise SigningError("\n".join(lines))
    return statuses


def assert_paths_signed(
    paths: Sequence[Path],
    *,
    policy: VerificationPolicy | None = None,
) -> tuple[SignatureStatus, ...]:
    policy = policy or VerificationPolicy.from_env()
    statuses = tuple(_apply_verification_policy(authenticode_status(path, policy=policy), policy) for path in paths)
    invalid = [status for status in statuses if not status.valid]
    if invalid:
        lines = ["artefactos Desktop no firmados o con identidad no confiable:"]
        for status in invalid:
            lines.append(f"- {status.path}: {status.status} {status.message}".rstrip())
        raise SigningError("\n".join(lines))
    return statuses


def _signing_identity_source(temp_dir: Path) -> tuple[str, str]:
    thumbprint = _env("NEXO_WIN_CERT_SHA1")
    subject = _env("NEXO_WIN_CERT_SUBJECT_NAME")
    if thumbprint:
        return "NEXO_WIN_CERT_SHA1", _normalize_thumbprint(thumbprint)
    if subject:
        return "NEXO_WIN_CERT_SUBJECT_NAME", subject
    if _env("WIN_CSC_LINK") or _env("CSC_LINK"):
        pfx = _pfx_from_env(temp_dir)
        source = "WIN_CSC_LINK" if _env("WIN_CSC_LINK") else "CSC_LINK"
        return source, f"PFX:{pfx.name}"
    if _env("NEXO_WIN_CERT_AUTO_SELECT") == "1":
        return "NEXO_WIN_CERT_AUTO_SELECT", "auto-select"
    raise SigningError(
        "no hay identidad de firma configurada. Define NEXO_WIN_CERT_SHA1, "
        "NEXO_WIN_CERT_SUBJECT_NAME, WIN_CSC_LINK/CSC_LINK o NEXO_WIN_CERT_AUTO_SELECT=1."
    )


def _auto_select_certificate_available() -> bool:
    if not is_windows():
        return False
    command = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        (
            "& { "
            "$cert = @(Get-ChildItem Cert:\\CurrentUser\\My -CodeSigningCert "
            "-ErrorAction SilentlyContinue | Where-Object { $_.HasPrivateKey } | "
            "Select-Object -First 1); "
            "if (-not $cert) { "
            "$cert = @(Get-ChildItem Cert:\\LocalMachine\\My -CodeSigningCert "
            "-ErrorAction SilentlyContinue | Where-Object { $_.HasPrivateKey } | "
            "Select-Object -First 1) "
            "}; "
            "if ($cert) { 'YES' } else { 'NO' } "
            "}"
        ),
    ]
    try:
        completed = subprocess.run(command, check=False, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0 and completed.stdout.strip().upper() == "YES"


def _expected_identity_summary(policy: VerificationPolicy) -> str:
    parts: list[str] = []
    if policy.expected_thumbprints:
        parts.append("thumbprint=" + ",".join(policy.expected_thumbprints))
    if policy.expected_publishers:
        parts.append("publisher=" + "|".join(policy.expected_publishers))
    return "; ".join(parts)


def signing_readiness(policy: VerificationPolicy | None = None) -> SigningReadiness:
    policy = policy or VerificationPolicy.from_env()
    if not is_windows():
        return SigningReadiness(
            ready=False,
            status="UnsupportedPlatform",
            message="la firma Authenticode de Desktop solo se puede validar en Windows",
            expected_identity=_expected_identity_summary(policy),
        )
    signtool = find_signtool()
    if signtool is None:
        return SigningReadiness(
            ready=False,
            status="SignToolMissing",
            message="signtool.exe no encontrado; instala Windows SDK o define NEXO_SIGNTOOL_EXE",
            expected_identity=_expected_identity_summary(policy),
        )
    with tempfile.TemporaryDirectory(prefix="nexo-signing-readiness-") as tmp:
        try:
            identity_source, identity_detail = _signing_identity_source(Path(tmp))
        except SigningError as exc:
            return SigningReadiness(
                ready=False,
                status="SigningIdentityMissing",
                message=str(exc),
                signtool=str(signtool),
                expected_identity=_expected_identity_summary(policy),
            )
    if identity_source == "NEXO_WIN_CERT_AUTO_SELECT" and not _auto_select_certificate_available():
        return SigningReadiness(
            ready=False,
            status="CodeSigningCertificateMissing",
            message=(
                "NEXO_WIN_CERT_AUTO_SELECT=1 esta activo, pero no se encontro ningun "
                "certificado Code Signing con clave privada en CurrentUser\\My o LocalMachine\\My"
            ),
            signtool=str(signtool),
            identity_source=f"{identity_source}:{identity_detail}",
            expected_identity=_expected_identity_summary(policy),
        )
    if not policy.requires_identity:
        return SigningReadiness(
            ready=False,
            status="ExpectedSignerMissing",
            message=(
                "hay identidad para firmar, pero falta una identidad esperada para verificar el release; "
                f"define {VERIFY_THUMBPRINT_ENV} o {VERIFY_PUBLISHER_ENV}"
            ),
            signtool=str(signtool),
            identity_source=f"{identity_source}:{identity_detail}",
            expected_identity=_expected_identity_summary(policy),
        )
    return SigningReadiness(
        ready=True,
        status="Ready",
        message="firma Authenticode lista para build Desktop firmado",
        signtool=str(signtool),
        identity_source=f"{identity_source}:{identity_detail}",
        expected_identity=_expected_identity_summary(policy),
    )


def assert_signing_ready(policy: VerificationPolicy | None = None) -> SigningReadiness:
    readiness = signing_readiness(policy=policy)
    if not readiness.ready:
        raise SigningError(f"{readiness.status}: {readiness.message}")
    return readiness


def _file_uri_to_path(raw: str) -> Path:
    parsed = urlparse(raw)
    if parsed.scheme != "file":
        raise SigningError(f"URI de certificado no soportada: {raw!r}")
    path_text = unquote(parsed.path)
    if is_windows():
        if len(parsed.netloc) == 2 and parsed.netloc[1] == ":":
            path_text = f"{parsed.netloc}{path_text}"
        elif parsed.netloc and parsed.netloc.casefold() != "localhost":
            path_text = f"//{parsed.netloc}{path_text}"
        elif len(path_text) >= 3 and path_text[0] == "/" and path_text[2] == ":":
            path_text = path_text[1:]
    elif parsed.netloc and parsed.netloc != "localhost":
        path_text = f"//{parsed.netloc}{path_text}"
    path = Path(os.path.expandvars(os.path.expanduser(path_text)))
    if not path.exists():
        raise SigningError(f"WIN_CSC_LINK/CSC_LINK apunta a file:// inexistente: {path}")
    return path


def _pfx_from_env(temp_dir: Path) -> Path | None:
    raw = _env("WIN_CSC_LINK") or _env("CSC_LINK")
    if not raw:
        return None
    if raw.startswith("file://"):
        return _file_uri_to_path(raw)
    expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
    if expanded.exists():
        return expanded
    try:
        decoded = base64.b64decode(raw, validate=True)
    except ValueError as exc:
        raise SigningError("WIN_CSC_LINK/CSC_LINK no es ruta existente ni base64 valido") from exc
    pfx = temp_dir / "nexo-codesign.pfx"
    pfx.write_bytes(decoded)
    return pfx


def _signing_identity_args(temp_dir: Path) -> list[str]:
    thumbprint = _env("NEXO_WIN_CERT_SHA1")
    subject = _env("NEXO_WIN_CERT_SUBJECT_NAME")
    auto_select = _env("NEXO_WIN_CERT_AUTO_SELECT") == "1"
    if thumbprint:
        return ["/sha1", thumbprint]
    if subject:
        return ["/n", subject]
    pfx = _pfx_from_env(temp_dir)
    if pfx is not None:
        args = ["/f", str(pfx)]
        password = _env("WIN_CSC_KEY_PASSWORD") or _env("CSC_KEY_PASSWORD")
        if password:
            args.extend(["/p", password])
        return args
    if auto_select:
        return ["/a"]
    raise SigningError(
        "no hay identidad de firma configurada. Define NEXO_WIN_CERT_SHA1, "
        "NEXO_WIN_CERT_SUBJECT_NAME, WIN_CSC_LINK/CSC_LINK o NEXO_WIN_CERT_AUTO_SELECT=1."
    )


def sign_windows_file(path: Path, *, policy: VerificationPolicy | None = None) -> SignatureStatus:
    policy = policy or VerificationPolicy.from_env()
    if not is_windows():
        raise SigningError("la firma Authenticode solo aplica a builds Windows")
    current = authenticode_status(path, policy=policy)
    if current.valid:
        return current
    signtool = find_signtool()
    if signtool is None:
        raise SigningError("signtool.exe no encontrado; instala Windows SDK o define NEXO_SIGNTOOL_EXE")
    with tempfile.TemporaryDirectory(prefix="nexo-signing-") as tmp:
        command = [
            str(signtool),
            "sign",
            "/fd",
            "SHA256",
            "/td",
            "SHA256",
            "/tr",
            _env("NEXO_WIN_TIMESTAMP_SERVER") or TIMESTAMP_SERVER,
            *_signing_identity_args(Path(tmp)),
            str(path),
        ]
        completed = subprocess.run(command, check=False, capture_output=True, text=True)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise SigningError(f"signtool fallo para {path}: {detail}")
    signed = authenticode_status(path, policy=policy)
    if not signed.valid:
        raise SigningError(f"signtool ejecuto pero Authenticode sigue {signed.status}: {signed.message}")
    return signed


def sign_windows_files(paths: tuple[Path, ...], *, policy: VerificationPolicy | None = None) -> tuple[SignatureStatus, ...]:
    policy = policy or VerificationPolicy.from_env()
    return tuple(sign_windows_file(path, policy=policy) for path in paths)


def _print_statuses(statuses: tuple[SignatureStatus, ...], *, policy: VerificationPolicy) -> None:
    if policy.revocation != "chain":
        print(
            "WARNING: revocation policy degraded; "
            f"revocation={policy.revocation} no exige chequeo CRL/OCSP live de toda la cadena"
        )
    for status in statuses:
        suffix = f" ({status.subject})" if status.subject else ""
        if status.valid:
            suffix = f"{suffix} [revocation={policy.revocation}]"
        print(f"{status.status}: {status.path}{suffix}")


def _print_readiness(readiness: SigningReadiness) -> None:
    print(f"{readiness.status}: {readiness.message}")
    if readiness.signtool:
        print(f"signtool={readiness.signtool}")
    if readiness.identity_source:
        print(f"identity={readiness.identity_source}")
    if readiness.expected_identity:
        print(f"expected={readiness.expected_identity}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Firma/verifica artefactos Windows de Nexo Desktop.")
    parser.add_argument("command", choices=("verify", "sign", "readiness"))
    parser.add_argument("--release-dir", type=Path, default=RELEASE_DIR)
    parser.add_argument("--dir", action="store_true", help="verifica solo win-unpacked, sin instalador")
    parser.add_argument(
        "--installer-only",
        action="store_true",
        help="firma o verifica solo el instalador, sin tocar win-unpacked",
    )
    parser.add_argument(
        "--expected-thumbprint",
        action="append",
        help=f"thumbprint SHA1 esperado del publisher; tambien puede venir de {VERIFY_THUMBPRINT_ENV}",
    )
    parser.add_argument(
        "--expected-publisher",
        action="append",
        help=f"publisher/subject esperado; tambien puede venir de {VERIFY_PUBLISHER_ENV}",
    )
    parser.add_argument(
        "--revocation",
        choices=("chain", "offline", "none"),
        help=f"politica WinVerifyTrust; default {DEFAULT_REVOCATION_POLICY} o {VERIFY_REVOCATION_ENV}",
    )
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args(argv)

    if args.dir and args.installer_only:
        parser.error("--dir y --installer-only son mutuamente excluyentes")
    if args.installer_only and args.command == "readiness":
        parser.error("--installer-only solo aplica a sign y verify")
    if args.installer_only and args.paths:
        parser.error("--installer-only no admite rutas posicionales")

    include_installer = not args.dir
    policy = VerificationPolicy.from_env(
        expected_thumbprints=args.expected_thumbprint,
        expected_publishers=args.expected_publisher,
        revocation=args.revocation,
    )
    try:
        if args.command == "readiness":
            readiness = signing_readiness(policy=policy)
            _print_readiness(readiness)
            return 0 if readiness.ready else 2
        if args.command == "verify":
            if args.installer_only:
                installers = _installer_artifacts(args.release_dir)
                if not installers:
                    raise SigningError(f"falta el instalador Windows esperado en {args.release_dir}")
                statuses = assert_paths_signed(installers, policy=policy)
            else:
                statuses = assert_release_signed(args.release_dir, include_installer=include_installer, policy=policy)
        else:
            if args.paths:
                paths = tuple(args.paths)
            elif args.installer_only:
                paths = _installer_artifacts(args.release_dir)
                if not paths:
                    raise SigningError(f"falta el instalador Windows esperado en {args.release_dir}")
            else:
                paths = release_artifacts(args.release_dir, include_installer=include_installer)
            statuses = sign_windows_files(paths, policy=policy)
        _print_statuses(statuses, policy=policy)
        return 0
    except SigningError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
