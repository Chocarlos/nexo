"""Execution isolation providers for SafeShellRunner (GAP-NEXO-005).

Nexo is local-first and security-first: it must never claim a sandbox it cannot
actually use. ``ExecutionIsolation.detect()`` therefore reports real isolation
only when a provider can be executed without pulling images or relying on a
best-effort wrapper.

Supported providers (tiers, strongest first):
- ``container`` / ``docker`` / ``podman``: real when the engine exists and the
  configured image is already available locally. Network is disabled at runtime.
- ``wsl2``: real only when the distro has bubblewrap and the probe can create its
  namespaces; Nexo then runs commands inside bubblewrap through ``wsl.exe`` so the
  Windows drives are not visible and the network is off. Without bubblewrap WSL2
  only shares the Windows disks and egress, so it is reported but never trusted.
- ``bwrap`` (kind ``os``, Linux): bubblewrap on the host, same profile as WSL2.
- ``none``: no OS-level isolation, honest fallback.
- ``vm``: reserved future provider, always non-real for now.

Windows Job Objects (``nexo.os_sandbox``) bound processes and kill orphans but do
not isolate the filesystem or the network, so they are not a tier.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast
from uuid import uuid4

from nexo import os_sandbox
from nexo.data_paths import DATA_DIR_NAMES, explicit_data_dir_name
from nexo.shell_runner_helpers import is_current_python_executable as _is_current_python_executable

DEFAULT_CONTAINER_IMAGE = "python:3.12-slim"
SANDBOX_PROVIDER_ENV = "NEXO_SANDBOX_PROVIDER"
SANDBOX_IMAGE_ENV = "NEXO_SANDBOX_IMAGE"
SANDBOX_MODE_ENV = "NEXO_SANDBOX_MODE"
SANDBOX_SESSION_ENV = "NEXO_SANDBOX_SESSION"
SANDBOX_HOST_ON_APPROVAL_ENV = "NEXO_SANDBOX_HOST_ON_APPROVAL"
SANDBOX_MEMORY_ENV = "NEXO_SANDBOX_MEMORY"
SANDBOX_CPUS_ENV = "NEXO_SANDBOX_CPUS"
SANDBOX_PIDS_LIMIT_ENV = "NEXO_SANDBOX_PIDS_LIMIT"
CONTAINER_WORKSPACE = "/workspace"

# Cuando se aisla lo que lanza el agente (Ola 6):
# - untrusted_only (defecto): solo los repos con perfil `untrusted_repo`.
# - auto: siempre que haya un tier real disponible; sin el, un repo de confianza
#   sigue corriendo en el host.
# - strict: trata TODO repo como `untrusted_repo` respecto al aislamiento: corre en
#   el tier real y, sin el, el agente no ejecuta nada sin aprobacion (fail-closed).
SANDBOX_MODES: tuple[str, ...] = ("untrusted_only", "auto", "strict")
DEFAULT_SANDBOX_MODE = "untrusted_only"

# Como corre el contenedor: `oneshot` (un contenedor por comando) o `persistent`
# (un contenedor de sesion por raiz y `exec` por comando; ver nexo.sandbox_session).
SESSION_MODES: tuple[str, ...] = ("oneshot", "persistent")
DEFAULT_SESSION_MODE = "oneshot"

# Limites del contenedor: un test colgado o una bomba de procesos no debe agotar
# la maquina del usuario. Valores invalidos caen al defecto en vez de abortar.
DEFAULT_SANDBOX_MEMORY = "2g"
DEFAULT_SANDBOX_CPUS = "2"
DEFAULT_SANDBOX_PIDS_LIMIT = 256
_MEMORY_RE = re.compile(r"^[1-9]\d*[bkmg]?$", re.IGNORECASE)
_CPUS_RE = re.compile(r"^(?:0\.\d+|[1-9]\d*(?:\.\d+)?)$")
_PIDS_LIMIT_RANGE = range(16, 32769)
# Vida maxima de un contenedor de sesion (s): tope de seguridad si Nexo no lo cierra.
SESSION_MAX_SECONDS = 6 * 3600

_NO_PROVIDER_VALUES = {"", "none", "off", "false", "0", "disabled"}
_CONTAINER_PROVIDER_VALUES = {"container", "docker", "podman"}
_WRAPPER_KINDS = frozenset({"wsl2", "os"})

WhichFn = Callable[[str], str | None]
ProbeFn = Callable[[Sequence[str]], bool]


# wsl.exe arranca la distro si esta parada (WSL2 la apaga al quedar inactiva): ese primer sondeo
# tarda mas que cualquier otro y, con el limite corto, se tomaria por "no hay bubblewrap".
_PROBE_TIMEOUT = 4
_WSL_PROBE_TIMEOUT = 25


def _default_probe(args: Sequence[str]) -> bool:
    launcher = args[0].replace("\\", "/").rsplit("/", 1)[-1].lower() if args else ""
    try:
        proc = subprocess.run(
            list(args),
            # Captura en binario: herramientas Windows como wsl.exe emiten UTF-16LE y fallan si text=True decodifica UTF-8.
            capture_output=True,
            timeout=_WSL_PROBE_TIMEOUT if launcher in {"wsl", "wsl.exe"} else _PROBE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def run_bounded_subprocess(
    argv: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    cwd: Path | str | None = None,
    timeout: float = 3.0,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes] | None:
    """Ejecuta un subproceso acotado de solo lectura/consulta centralizado."""
    try:
        return subprocess.run(
            list(argv),
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            cwd=str(cwd) if cwd is not None else None,
            env=dict(env) if env is not None else None,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _default_which(name: str) -> str | None:
    return shutil.which(name)


def new_container_name() -> str:
    """Nombre unico para un contenedor de Nexo (permite retirarlo por nombre)."""
    return f"nexo-{uuid4().hex[:16]}"


def sandbox_mode(environ: Mapping[str, str] | None = None) -> str:
    """Modo de sandbox vigente; un valor ausente o desconocido cae al defecto."""
    env = os.environ if environ is None else environ
    raw = str(env.get(SANDBOX_MODE_ENV, "")).strip().lower()
    return raw if raw in SANDBOX_MODES else DEFAULT_SANDBOX_MODE


def sandbox_host_on_approval(environ: Mapping[str, str] | None = None) -> bool:
    """True si el usuario eligio que lo que aprueba a mano corra en su equipo aunque haya tier.

    Solo afecta a lo que un humano aprobo de forma explicita: lo auto-aprobado sigue
    dentro del tier. Por defecto es False.
    """
    env = os.environ if environ is None else environ
    return str(env.get(SANDBOX_HOST_ON_APPROVAL_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def isolation_wanted(risk_profile: str, environ: Mapping[str, str] | None = None) -> bool:
    """True si, con un tier real disponible, lo que lanza el agente debe correr dentro."""
    return risk_profile == "untrusted_repo" or sandbox_mode(environ) in {"auto", "strict"}


def isolation_required(risk_profile: str, environ: Mapping[str, str] | None = None) -> bool:
    """True si lo que lanza el agente solo puede correr dentro de un tier real (fail-closed)."""
    return risk_profile == "untrusted_repo" or sandbox_mode(environ) == "strict"


_UNSET = object()

# Los consumidores detectan el tier de forma perezosa. Este cerrojo serializa los sondeos y deja que gane el primero:
# dos sondeos concurrentes podrian discrepar (uno agota el tiempo y devuelve «sin tier») y una misma operacion leeria
# un tier al decidir la aprobacion y otro al envolver el comando.
DETECTION_LOCK = threading.Lock()


def known_isolation(runner: object) -> ExecutionIsolation | None:
    """Tier que un runner ya conoce (inyectado o detectado), sin forzar la deteccion.

    Detectarlo puede arrancar WSL2 (hasta 25 s con la distro parada). Los servicios que heredan el
    aislamiento del runner (LspManager, MCP saliente, RunCommandService) reciben None cuando aun no
    se ha necesitado y lo detectan al primer uso. Un runner sin `isolation_if_known` (un doble de
    prueba) cae a su atributo `isolation`.
    """
    known = getattr(runner, "isolation_if_known", _UNSET)
    found = getattr(runner, "isolation", None) if known is _UNSET else known
    return cast("ExecutionIsolation | None", found)


def sandbox_session_mode(environ: Mapping[str, str] | None = None) -> str:
    """Modo de sesion vigente; un valor ausente o desconocido cae al defecto."""
    env = os.environ if environ is None else environ
    raw = str(env.get(SANDBOX_SESSION_ENV, "")).strip().lower()
    return raw if raw in SESSION_MODES else DEFAULT_SESSION_MODE


def is_valid_memory(value: str) -> bool:
    return bool(_MEMORY_RE.match(str(value).strip()))


def is_valid_cpus(value: str) -> bool:
    return bool(_CPUS_RE.match(str(value).strip()))


def is_valid_pids_limit(value: object) -> bool:
    text = str(value).strip()
    return text.isascii() and text.isdigit() and int(text) in _PIDS_LIMIT_RANGE


class SandboxLimits(TypedDict):
    memory: str
    cpus: str
    pids_limit: int


def sandbox_limits(environ: Mapping[str, str] | None = None) -> SandboxLimits:
    """Limites de memoria, CPU y procesos del contenedor (validados)."""
    env = os.environ if environ is None else environ
    memory = str(env.get(SANDBOX_MEMORY_ENV, "")).strip().lower()
    cpus = str(env.get(SANDBOX_CPUS_ENV, "")).strip()
    raw_pids = str(env.get(SANDBOX_PIDS_LIMIT_ENV, "")).strip()
    return {
        "memory": memory if is_valid_memory(memory) else DEFAULT_SANDBOX_MEMORY,
        "cpus": cpus if is_valid_cpus(cpus) else DEFAULT_SANDBOX_CPUS,
        "pids_limit": int(raw_pids) if is_valid_pids_limit(raw_pids) else DEFAULT_SANDBOX_PIDS_LIMIT,
    }


@dataclass(frozen=True)
class ExecutionIsolation:
    kind: str = "none"
    fs_isolated: bool = False
    net_isolated: bool = False
    proc_limited: bool = False
    provider: str = "none"
    available: bool = False
    executable: str = ""
    image: str = ""
    reason: str = ""
    memory: str = DEFAULT_SANDBOX_MEMORY
    cpus: str = DEFAULT_SANDBOX_CPUS
    pids_limit: int = DEFAULT_SANDBOX_PIDS_LIMIT
    # True solo cuando Nexo sondeo un wrapper que impone filesystem y red para este
    # provider (bubblewrap en WSL2 o en Linux). Sin esto wsl2/os son solo informativos.
    wrapper_ready: bool = False

    @property
    def is_real(self) -> bool:
        # "Aislamiento real" exige al menos FS + red aislados. Un grupo de
        # procesos POSIX limita hijos, pero NO aisla FS/red.
        return self.fs_isolated and self.net_isolated

    @property
    def can_execute_untrusted(self) -> bool:
        # wsl2/os se reportan siempre, pero solo ejecutan codigo no confiable si hay
        # un wrapper sondeado que impone montajes, entorno y red; si no, fail-closed.
        if not (self.is_real and self.available):
            return False
        return self.kind == "container" or (self.kind in _WRAPPER_KINDS and self.wrapper_ready)

    @classmethod
    def detect(
        cls,
        *,
        environ: Mapping[str, str] | None = None,
        which: WhichFn | None = None,
        probe: ProbeFn | None = None,
        system: str | None = None,
    ) -> ExecutionIsolation:
        env = os.environ if environ is None else environ
        find = which or _default_which
        run_probe = probe or _default_probe
        desired = str(env.get(SANDBOX_PROVIDER_ENV, "auto")).strip().lower()
        image = str(env.get(SANDBOX_IMAGE_ENV, DEFAULT_CONTAINER_IMAGE)).strip() or DEFAULT_CONTAINER_IMAGE
        system_name = (system or platform.system()).lower()
        limits = sandbox_limits(env)

        if desired in _NO_PROVIDER_VALUES:
            return cls(reason="sandbox deshabilitado por configuracion")
        if desired == "vm":
            return cls(kind="vm", provider="vm", reason="provider vm reservado para futuro; no disponible")
        if desired == "wsl2":
            return _detect_wsl2(which=find, probe=run_probe, force=True, limits=limits)
        if desired == "bwrap":
            return _detect_bwrap(which=find, probe=run_probe, system=system_name, force=True, limits=limits)
        if desired in _CONTAINER_PROVIDER_VALUES:
            engines = (desired,) if desired in {"docker", "podman"} else ("docker", "podman")
            return _detect_container(
                engines=engines, image=image, which=find, probe=run_probe, force=True, limits=limits
            )
        if desired not in {"auto"}:
            return cls(reason=f"provider de sandbox desconocido: {desired}")

        # Auto, del tier mas fuerte al mas debil: contenedor, luego WSL2 con
        # bubblewrap (Windows) o bubblewrap nativo (Linux); si ninguno es real se
        # informa el mejor disponible y, si no hay nada, none.
        container = _detect_container(
            engines=("docker", "podman"), image=image, which=find, probe=run_probe, force=False, limits=limits
        )
        if container.can_execute_untrusted:
            return container
        native: ExecutionIsolation | None = None
        if "windows" in system_name:
            native = _detect_wsl2(which=find, probe=run_probe, force=False, limits=limits)
        elif "linux" in system_name:
            native = _detect_bwrap(which=find, probe=run_probe, system=system_name, force=False, limits=limits)
        if native is not None and native.can_execute_untrusted:
            return native
        if native is not None and native.available:
            return native
        if container.available:
            return container
        return cls(reason="no se detecto un tier de aislamiento real (contenedor local, WSL2 o bubblewrap)")

    def warning(self) -> str:
        if self.is_real:
            return ""
        detail = f" ({self.reason})" if self.reason else ""
        return (
            "Aislamiento de ejecucion no disponible o no-real: no se aisla "
            "filesystem/red a nivel de SO para codigo no confiable. Ejecutar "
            "codigo de un repo no confiable requiere workspace de confianza o "
            f"aprobacion explicita (perfil untrusted_repo).{detail}"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "provider": self.provider,
            "available": self.available,
            "executable": self.executable,
            "image": self.image,
            "fs_isolated": self.fs_isolated,
            "net_isolated": self.net_isolated,
            "proc_limited": self.proc_limited,
            "is_real": self.is_real,
            "can_execute_untrusted": self.can_execute_untrusted,
            "wrapper_ready": self.wrapper_ready,
            "memory": self.memory,
            "cpus": self.cpus,
            "pids_limit": self.pids_limit,
            "reason": self.reason,
            "warning": self.warning(),
        }

    def force_remove(self, name: str) -> None:
        """Retira un contenedor por nombre (`rm -f`), best-effort.

        Matar el cliente `docker run` no detiene el contenedor: tras un timeout,
        una cancelacion o `/proc stop` hay que retirarlo explicitamente.
        """
        if self.kind != "container" or not name:
            return
        try:
            subprocess.run(
                [self.executable or self.provider, "rm", "-f", name],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return

    def container_flags(self, root: Path) -> list[str]:
        """Flags comunes de `docker run`: aislamiento, limites, montajes y entorno efimero."""
        return [
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            str(self.pids_limit),
            "--memory",
            self.memory,
            "--cpus",
            self.cpus,
            "--volume",
            f"{root}:{CONTAINER_WORKSPACE}:rw",
            *_protected_mounts(root),
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=256m",
            "--env",
            "HOME=/tmp/nexo-home",
            "--env",
            "TMPDIR=/tmp",
            "--env",
            "TEMP=/tmp",
            "--env",
            "PIP_CACHE_DIR=/tmp/pip-cache",
            "--env",
            "NPM_CONFIG_CACHE=/tmp/npm-cache",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
        ]

    def container_workdir(self, cwd: Path, project_root: Path) -> str:
        """Ruta de `cwd` dentro del contenedor; falla si queda fuera del workspace."""
        try:
            rel_cwd = cwd.resolve().relative_to(project_root.resolve())
        except ValueError as exc:
            raise ValueError("cwd fuera del workspace; no se puede montar el sandbox.") from exc
        return CONTAINER_WORKSPACE if str(rel_cwd) == "." else f"{CONTAINER_WORKSPACE}/{rel_cwd.as_posix()}"

    def session_start_command(self, project_root: Path, name: str) -> list[str]:
        """`run -d` de un contenedor de sesion que solo espera comandos `exec`.

        Mismo endurecimiento y montajes que `wrap_command`. `sleep` acotado: si Nexo
        muere sin cerrar la sesion, el contenedor se retira solo (`--rm`).
        """
        return [
            self.executable or self.provider,
            "run",
            "-d",
            "--rm",
            "--init",
            "--workdir",
            CONTAINER_WORKSPACE,
            *self.container_flags(project_root.resolve()),
            "--name",
            name,
            self.image or DEFAULT_CONTAINER_IMAGE,
            "sleep",
            str(SESSION_MAX_SECONDS),
        ]

    def exec_command(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        project_root: Path,
        name: str,
        extra_env: Mapping[str, str] | None = None,
    ) -> list[str]:
        """`exec` de ``argv`` dentro de la sesion ``name`` (ver `SandboxSession`)."""
        root = project_root.resolve()
        return [
            self.executable or self.provider,
            "exec",
            "--workdir",
            self.container_workdir(cwd, root),
            *_env_flags(_allowed_env(extra_env)),
            name,
            *_containerize_argv(argv, project_root=root),
        ]

    def wrap_command(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        project_root: Path,
        extra_env: Mapping[str, str] | None = None,
        cidfile: Path | None = None,
        name: str = "",
        interactive: bool = False,
    ) -> list[str]:
        """Return the provider command that runs ``argv`` inside isolation.

        Without a real, executable tier the argv is returned unchanged: callers
        decide beforehand (``can_execute_untrusted``) whether running is allowed.
        ``cidfile`` and ``name`` only apply to containers. ``interactive`` keeps
        the container stdin open (``docker run -i``) for long-lived stdio
        processes (p. ej. servidores MCP); wsl2 y bwrap reenvian stdio de forma
        nativa y lo ignoran.
        """
        if not self.can_execute_untrusted:
            return list(argv)
        root = project_root.resolve()
        workdir = self.container_workdir(cwd, root)  # valida que cwd quede dentro del workspace
        env = _allowed_env(extra_env)
        if self.kind == "wsl2":
            return os_sandbox.wsl_command(
                self.executable,
                argv,
                cwd=cwd.resolve(),
                project_root=root,
                protected=_protected_paths(root),
                extra_env=env,
            )
        if self.kind == "os":
            return os_sandbox.bwrap_command(
                argv,
                cwd=cwd.resolve().as_posix(),
                project_root=root.as_posix(),
                protected=[path.as_posix() for path in _protected_paths(root)],
                extra_env=env,
                bwrap=self.executable or "bwrap",
            )
        wrapped = [
            self.executable or self.provider,
            "run",
            *(["-i"] if interactive else []),
            "--rm",
            "--workdir",
            workdir,
            *self.container_flags(root),
        ]
        if cidfile is not None:
            wrapped.extend(["--cidfile", str(cidfile)])
        if name:
            wrapped.extend(["--name", name])
        wrapped.extend(_env_flags(env))
        return [*wrapped, self.image or DEFAULT_CONTAINER_IMAGE, *_containerize_argv(argv, project_root=root)]


def _detect_container(
    *,
    engines: Sequence[str],
    image: str,
    which: WhichFn,
    probe: ProbeFn,
    force: bool,
    limits: SandboxLimits,
) -> ExecutionIsolation:
    missing: list[str] = []
    for engine in engines:
        executable = which(engine)
        if not executable:
            missing.append(engine)
            continue
        if not probe((executable, "image", "inspect", image)):
            return ExecutionIsolation(
                kind="container",
                provider=engine,
                available=False,
                executable=executable,
                image=image,
                reason=(f"{engine} detectado, pero la imagen local {image!r} no existe; Nexo no hace pull automatico"),
                **limits,
            )
        return ExecutionIsolation(
            kind="container",
            provider=engine,
            available=True,
            executable=executable,
            image=image,
            fs_isolated=True,
            net_isolated=True,
            proc_limited=True,
            reason="provider container listo; red deshabilitada con --network none",
            **limits,
        )
    reason = "no se detecto Docker/Podman" if missing else "provider container no disponible"
    if force:
        reason = f"provider container solicitado, pero {reason}"
    return ExecutionIsolation(
        kind="container" if force else "none", provider="container", image=image, reason=reason, **limits
    )


def _detect_wsl2(*, which: WhichFn, probe: ProbeFn, force: bool, limits: SandboxLimits) -> ExecutionIsolation:
    executable = which("wsl.exe") or which("wsl")
    if not executable:
        return ExecutionIsolation(
            kind="wsl2" if force else "none",
            provider="wsl2",
            reason="WSL2 no detectado",
            **limits,
        )
    has_wsl = probe((executable, "--status")) or probe((executable, "--list", "--quiet"))
    if not has_wsl:
        return ExecutionIsolation(
            kind="wsl2",
            provider="wsl2",
            executable=executable,
            available=False,
            reason="wsl.exe existe, pero no hay distro/estado WSL usable",
            **limits,
        )
    launcher = (executable, "--exec")
    if not probe((*launcher, "bwrap", "--version")):
        # Sin bubblewrap, WSL2 solo comparte los discos de Windows y la red: no se confia.
        return ExecutionIsolation(
            kind="wsl2",
            provider="wsl2",
            executable=executable,
            available=True,
            proc_limited=True,
            reason=(
                "WSL2 detectado, pero la distro no tiene bubblewrap: sin el, las unidades de Windows "
                "quedan visibles y hay red. Instalalo con `sudo apt install bubblewrap`"
            ),
            **limits,
        )
    if not probe(tuple(os_sandbox.bwrap_probe_command("bwrap", prefix=launcher))):
        return ExecutionIsolation(
            kind="wsl2",
            provider="wsl2",
            executable=executable,
            available=True,
            proc_limited=True,
            reason="WSL2 tiene bubblewrap, pero no puede crear namespaces de usuario en esta distro",
            **limits,
        )
    return ExecutionIsolation(
        kind="wsl2",
        provider="wsl2",
        executable=executable,
        available=True,
        fs_isolated=True,
        net_isolated=True,
        proc_limited=True,
        wrapper_ready=True,
        reason="WSL2 con bubblewrap: solo el workspace es visible y la red esta deshabilitada",
        **limits,
    )


def _detect_bwrap(
    *, which: WhichFn, probe: ProbeFn, system: str, force: bool, limits: SandboxLimits
) -> ExecutionIsolation:
    if "linux" not in system:
        return ExecutionIsolation(
            kind="os" if force else "none",
            provider="bwrap",
            reason="bubblewrap solo existe en Linux",
            **limits,
        )
    executable = which("bwrap")
    if not executable:
        return ExecutionIsolation(
            kind="os" if force else "none",
            provider="bwrap",
            reason="bubblewrap no esta instalado (`sudo apt install bubblewrap`)",
            **limits,
        )
    if not probe(tuple(os_sandbox.bwrap_probe_command(executable))):
        return ExecutionIsolation(
            kind="os",
            provider="bwrap",
            executable=executable,
            available=False,
            reason="bubblewrap esta instalado, pero no puede crear namespaces de usuario sin privilegios",
            **limits,
        )
    return ExecutionIsolation(
        kind="os",
        provider="bwrap",
        executable=executable,
        available=True,
        fs_isolated=True,
        net_isolated=True,
        proc_limited=True,
        wrapper_ready=True,
        reason="bubblewrap: solo el workspace es visible y la red esta deshabilitada",
        **limits,
    )


def _allowed_env(extra_env: Mapping[str, str] | None) -> dict[str, str]:
    """Variables extra permitidas dentro del sandbox: nunca claves con aspecto de secreto."""
    return {
        clean_key: str(value)
        for key, value in (extra_env or {}).items()
        if (clean_key := str(key).strip()) and _container_env_key_allowed(clean_key)
    }


def _env_flags(env: Mapping[str, str]) -> list[str]:
    flags: list[str] = []
    for key, value in sorted(env.items()):
        flags.extend(["--env", f"{key}={value}"])
    return flags


def _protected_paths(root: Path) -> list[Path]:
    """Rutas que el codigo aislado no debe reescribir (se montan en solo lectura).

    Un hook de git, la config del repo o el estado de Nexo (aprobaciones, jobs)
    escritos desde el sandbox se ejecutarian o se creerian en el host. Solo se
    devuelven las que existen: el motor crearia en el host las que faltan.
    """
    names = [*DATA_DIR_NAMES]
    explicit = explicit_data_dir_name()
    if explicit and explicit not in names:
        names.append(explicit)
    candidates = [root / ".git" / "hooks", root / ".git" / "config", *(root / name for name in names)]
    protected: list[Path] = []
    for path in candidates:
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            continue  # NEXO_DATA_DIR absoluto fuera del workspace: el sandbox no lo ve
        if ".." not in parts and path.exists():
            protected.append(path)
    return protected


def _protected_mounts(root: Path) -> list[str]:
    mounts: list[str] = []
    for path in _protected_paths(root):
        relative = "/".join(path.relative_to(root).parts)
        mounts.extend(["--volume", f"{path}:{CONTAINER_WORKSPACE}/{relative}:ro"])
    return mounts


def _containerize_argv(argv: Sequence[str], *, project_root: Path) -> list[str]:
    out: list[str] = []
    for index, item in enumerate(argv):
        text = str(item)
        if index == 0 and (
            _is_current_python_executable(text) or _basename(text) in {"python", "python.exe", "py", "py.exe"}
        ):
            out.append("python")
            continue
        out.append(_map_workspace_path_arg(text, project_root=project_root))
    return out


def _map_workspace_path_arg(value: str, *, project_root: Path) -> str:
    candidate = Path(value)
    if not candidate.is_absolute():
        return value
    try:
        rel = candidate.resolve(strict=False).relative_to(project_root.resolve())
    except (OSError, ValueError):
        return value
    return f"{CONTAINER_WORKSPACE}/{rel.as_posix()}"


def _basename(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _container_env_key_allowed(key: str) -> bool:
    upper = key.upper()
    blocked = ("TOKEN", "SECRET", "KEY", "PASSWORD", "PASSWD", "CREDENTIAL", "API", "AUTH", "PRIVATE")
    return not any(marker in upper for marker in blocked)
