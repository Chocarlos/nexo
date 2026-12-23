from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from nexo.package_resources import read_packaged_default_text, source_root_default_path

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover
    yaml = None


class RiskClass(str, Enum):
    READ_ONLY = "READ_ONLY"
    # SANDBOX es una etiqueta heredada: NO implica aislamiento real de SO
    # (filesystem/red/procesos). Se conserva por compatibilidad. La ejecucion
    # automatica de tests usa TEST_EXECUTION, una clase explicita y acotada a
    # perfiles de test reconocidos (`python -m pytest|unittest`) que se ejecuta
    # con entorno saneado. Ver docs/security-model.md.
    SANDBOX = "SANDBOX"
    TEST_EXECUTION = "TEST_EXECUTION"
    FILE_WRITE = "FILE_WRITE"
    FILE_CREATE = "FILE_CREATE"
    FILE_DELETE = "FILE_DELETE"
    SHELL_SAFE = "SHELL_SAFE"
    SHELL_UNSAFE = "SHELL_UNSAFE"
    SHELL_GIT_WRITE = "SHELL_GIT_WRITE"
    SHELL_BUILD_TOOL = "SHELL_BUILD_TOOL"
    CLIPBOARD_READ = "CLIPBOARD_READ"
    WINDOW_READ = "WINDOW_READ"
    SCREEN_CAPTURE = "SCREEN_CAPTURE"
    UI_CLICK = "UI_CLICK"
    UI_TYPE = "UI_TYPE"


DEFAULT_POLICY = {
    RiskClass.READ_ONLY.value: "auto_approve",
    RiskClass.SANDBOX.value: "auto_approve",
    RiskClass.TEST_EXECUTION.value: "auto_approve",
    RiskClass.FILE_WRITE.value: "confirm",
    RiskClass.FILE_CREATE.value: "confirm",
    RiskClass.FILE_DELETE.value: "confirm_strict",
    RiskClass.SHELL_SAFE.value: "confirm",
    RiskClass.SHELL_UNSAFE.value: "confirm_strict",
    RiskClass.SHELL_GIT_WRITE.value: "confirm",
    RiskClass.SHELL_BUILD_TOOL.value: "confirm",
    RiskClass.CLIPBOARD_READ.value: "confirm",
    RiskClass.WINDOW_READ.value: "confirm",
    RiskClass.SCREEN_CAPTURE.value: "confirm",
    RiskClass.UI_CLICK.value: "confirm_strict",
    RiskClass.UI_TYPE.value: "confirm_strict",
}


# Risk profiles map a single user-facing knob to per-class confirmation
# policies. They are simple for the user but strict internally: a profile can
# only override what the YAML/default policy already declared, and may make a
# class stricter than the profile floor (sensitive paths stay confirm_strict).
RISK_PROFILE_OVERRIDES: dict[str, dict[str, str]] = {
    "read_only": {
        RiskClass.READ_ONLY.value: "auto_approve",
        RiskClass.SANDBOX.value: "confirm",
        RiskClass.TEST_EXECUTION.value: "confirm",
        RiskClass.FILE_WRITE.value: "deny",
        RiskClass.FILE_CREATE.value: "deny",
        RiskClass.FILE_DELETE.value: "deny",
        RiskClass.SHELL_SAFE.value: "deny",
        RiskClass.SHELL_GIT_WRITE.value: "deny",
        RiskClass.SHELL_BUILD_TOOL.value: "deny",
    },
    "plan_safe": {
        RiskClass.READ_ONLY.value: "auto_approve",
        RiskClass.SANDBOX.value: "auto_approve",
        RiskClass.FILE_WRITE.value: "confirm_strict",
        RiskClass.FILE_CREATE.value: "confirm_strict",
        RiskClass.FILE_DELETE.value: "deny",
        RiskClass.SHELL_GIT_WRITE.value: "deny",
    },
    "safe_auto": {
        RiskClass.READ_ONLY.value: "auto_approve",
        RiskClass.SANDBOX.value: "auto_approve",
        RiskClass.FILE_WRITE.value: "confirm",
        RiskClass.FILE_CREATE.value: "confirm",
        RiskClass.FILE_DELETE.value: "confirm_strict",
        RiskClass.SHELL_GIT_WRITE.value: "confirm_strict",
    },
    "developer": {
        RiskClass.READ_ONLY.value: "auto_approve",
        RiskClass.SANDBOX.value: "auto_approve",
        RiskClass.FILE_WRITE.value: "auto_approve",
        RiskClass.FILE_CREATE.value: "auto_approve",
        RiskClass.FILE_DELETE.value: "confirm",
        RiskClass.SHELL_SAFE.value: "confirm",
        RiskClass.SHELL_GIT_WRITE.value: "confirm_strict",
    },
    "trusted_local": {
        RiskClass.READ_ONLY.value: "auto_approve",
        RiskClass.SANDBOX.value: "auto_approve",
        RiskClass.FILE_WRITE.value: "auto_approve",
        RiskClass.FILE_CREATE.value: "auto_approve",
        RiskClass.FILE_DELETE.value: "confirm",
        RiskClass.SHELL_SAFE.value: "auto_approve",
        RiskClass.SHELL_BUILD_TOOL.value: "confirm",
        RiskClass.SHELL_GIT_WRITE.value: "confirm",
    },
    "ci_agent": {
        RiskClass.READ_ONLY.value: "auto_approve",
        RiskClass.SANDBOX.value: "auto_approve",
        RiskClass.FILE_WRITE.value: "auto_approve",
        RiskClass.FILE_CREATE.value: "auto_approve",
        RiskClass.FILE_DELETE.value: "confirm",
        RiskClass.SHELL_BUILD_TOOL.value: "auto_approve",
        RiskClass.SHELL_GIT_WRITE.value: "deny",
    },
    "strict": {
        RiskClass.READ_ONLY.value: "auto_approve",
        RiskClass.SANDBOX.value: "confirm",
        RiskClass.TEST_EXECUTION.value: "confirm",
        RiskClass.FILE_WRITE.value: "confirm_strict",
        RiskClass.FILE_CREATE.value: "confirm_strict",
        RiskClass.FILE_DELETE.value: "confirm_strict",
        RiskClass.SHELL_SAFE.value: "confirm_strict",
        RiskClass.SHELL_GIT_WRITE.value: "deny",
        RiskClass.SHELL_BUILD_TOOL.value: "confirm_strict",
    },
    # Repo NO confiable (GAP-NEXO-005): leer es seguro, pero EJECUTAR codigo del
    # repo (tests, scripts, package managers) requiere aprobacion humana porque no
    # hay aislamiento de SO real. Ver nexo/execution_isolation.py y docs/security-model.md.
    "untrusted_repo": {
        RiskClass.READ_ONLY.value: "auto_approve",
        RiskClass.SANDBOX.value: "confirm",
        RiskClass.TEST_EXECUTION.value: "confirm",
        RiskClass.FILE_WRITE.value: "confirm",
        RiskClass.FILE_CREATE.value: "confirm",
        RiskClass.FILE_DELETE.value: "confirm_strict",
        RiskClass.SHELL_SAFE.value: "confirm_strict",
        RiskClass.SHELL_UNSAFE.value: "deny",
        RiskClass.SHELL_GIT_WRITE.value: "confirm_strict",
        RiskClass.SHELL_BUILD_TOOL.value: "confirm_strict",
    },
}

KNOWN_RISK_PROFILES = tuple(RISK_PROFILE_OVERRIDES.keys())

# Ordering used when explaining/combining: a stricter policy always wins over
# a looser one when several inputs disagree.
_POLICY_STRICTNESS = {
    "deny": 4,
    "confirm_strict": 3,
    "confirm": 2,
    "auto_approve": 1,
}
VALID_CONFIRMATION_POLICIES = frozenset(_POLICY_STRICTNESS)


def normalize_confirmation_policy(policy: object, *, empty_as: str | None = None) -> str:
    normalized = str(policy or "").strip()
    if not normalized and empty_as is not None:
        normalized = empty_as
    if normalized not in VALID_CONFIRMATION_POLICIES:
        raise ValueError(f"confirmation_policy invalida: {policy!r}")
    return normalized


def stricter_policy(left: str, right: str) -> str:
    """Return the stricter of two confirmation policies."""
    left = normalize_confirmation_policy(left, empty_as="auto_approve")
    right = normalize_confirmation_policy(right, empty_as="auto_approve")
    return left if _POLICY_STRICTNESS.get(left, 0) >= _POLICY_STRICTNESS.get(right, 0) else right


GIT_READ_SUBCOMMANDS: frozenset[str] = frozenset({"status", "branch", "log", "diff", "rev-parse"})
GIT_WRITE_SUBCOMMANDS: frozenset[str] = frozenset({"add", "commit", "stash", "push", "checkout", "merge"})
GIT_STRICT_SUBCOMMANDS: frozenset[str] = frozenset({"push", "commit", "merge", "checkout", "stash"})
GIT_WORKTREE_READ_SUBCOMMANDS: frozenset[str] = frozenset({"list"})
GIT_WORKTREE_WRITE_SUBCOMMANDS: frozenset[str] = frozenset({"add", "remove"})
PIP_READ_SUBCOMMANDS: frozenset[str] = frozenset({"list", "show", "freeze", "check"})
NPM_READ_SUBCOMMANDS: frozenset[str] = frozenset({"list", "ls", "outdated"})
BUILD_EXECUTABLES: frozenset[str] = frozenset({"pip", "pip3", "npm", "make"})

DEFAULT_CREDENTIAL_PATTERNS = (
    r"sk-[A-Za-z0-9_-]{8,}",
    r"AKIA[0-9A-Z]{8,}",
    r"ghp_[A-Za-z0-9]{8,}",
    r"Bearer\s+[A-Za-z0-9._-]{8,}",
    r"password\s*=",
)

# `.pem`/`.p12`/`.pfx` portan claves privadas/certificados -> crear uno via patch
# se eleva a confirm_strict (igual que `.ps1`/`.bat`/`.cmd`).
STRICT_CREATE_SUFFIXES = (".ps1", ".bat", ".cmd", ".pem", ".p12", ".pfx")
# Ficheros que portan credenciales aunque su nombre no contenga un marcador
# (`.env` + tokens de npm/git, password files, claves SSH privadas, config WP).
STRICT_CREATE_EXACT_NAMES = {
    ".env",
    ".npmrc",
    ".netrc",
    ".pgpass",
    ".htpasswd",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "wp-config.php",
}
STRICT_CREATE_PREFIXES = (".env.",)
# `.git/` interno (hooks/config/...) NUNCA debería ser parcheado por un modelo:
# `.git/hooks/*` es un vector de ejecución de código en el próximo comando git.
# Se eleva a confirm_strict (igual que `.github/workflows/`) para que no se
# auto-apruebe bajo perfiles permisivos. Las LECTURAS de `.git/` no pasan por aquí.
STRICT_CREATE_PATH_PREFIXES = (".github/workflows/", ".git/")
SENSITIVE_NAME_MARKERS = ("credential", "credentials", "secret", "secrets", "token", "password", "passwd", "key")

UNSAFE_COMMAND_PATTERNS = (
    re.compile(r"\brm\s+-rf\b", re.IGNORECASE),
    re.compile(r"\bdd\s+if=", re.IGNORECASE),
    re.compile(r"\bchmod\s+-R\s+777\b", re.IGNORECASE),
)


@dataclass(frozen=True)
class RiskDecision:
    risk_class: RiskClass
    confirmation_policy: str
    confirmation_token: str = ""
    reason: str = ""

    @property
    def requires_confirmation(self) -> bool:
        return self.confirmation_policy != "auto_approve"

    @property
    def denied(self) -> bool:
        return self.confirmation_policy == "deny"


@dataclass(frozen=True)
class ProjectRiskPolicy:
    project_root: Path
    class_policies: dict[str, str]
    credential_patterns: tuple[str, ...] = DEFAULT_CREDENTIAL_PATTERNS
    risk_profile: str = ""

    @classmethod
    def load(cls, project_root: Path, *, risk_profile: str = "") -> ProjectRiskPolicy:
        merged: dict[str, object] = {}
        merged.update(_load_default_policy())
        for candidate in (
            project_root / "risk_policy.yaml",
            project_root / "nexo.policy.yaml",
            project_root / ".nexo" / "policy.yaml",
        ):
            if candidate.exists():
                merged.update(_load_yaml(candidate))
        policies = dict(DEFAULT_POLICY)
        raw_policies = merged.get("policies", {})
        if isinstance(raw_policies, dict):
            for key, value in raw_policies.items():
                normalized_key = str(key).strip().upper()
                normalized_value = str(value).strip()
                if normalized_key in policies and normalized_value:
                    policies[normalized_key] = normalize_confirmation_policy(normalized_value)
        raw_patterns = merged.get("credential_patterns", [])
        credential_patterns = DEFAULT_CREDENTIAL_PATTERNS
        if isinstance(raw_patterns, list):
            cleaned = tuple(str(item).strip() for item in raw_patterns if str(item).strip())
            if cleaned:
                credential_patterns = cleaned
        profile = str(risk_profile or merged.get("risk_profile", "") or "").strip().lower()
        instance = cls(
            project_root=project_root,
            class_policies=policies,
            credential_patterns=credential_patterns,
            risk_profile=profile,
        )
        if profile:
            return instance.with_profile(profile)
        return instance

    def with_profile(self, risk_profile: str) -> ProjectRiskPolicy:
        """Return a copy with per-class policies adjusted for a risk profile.

        The profile only tightens or relaxes within bounds: it never makes a
        class looser than what an explicit YAML override declared as strict.
        """
        normalized = str(risk_profile or "").strip().lower()
        overrides = RISK_PROFILE_OVERRIDES.get(normalized)
        if not overrides:
            return ProjectRiskPolicy(
                project_root=self.project_root,
                class_policies=dict(self.class_policies),
                credential_patterns=self.credential_patterns,
                risk_profile=normalized,
            )
        merged = dict(self.class_policies)
        for class_name, profile_policy in overrides.items():
            current = merged.get(class_name, DEFAULT_POLICY.get(class_name, "confirm"))
            current = normalize_confirmation_policy(current)
            profile_policy = normalize_confirmation_policy(profile_policy)
            # An explicit deny/confirm_strict in YAML is never relaxed by a
            # looser profile; otherwise the profile value applies.
            if current in {"deny", "confirm_strict"} and _POLICY_STRICTNESS.get(current, 0) > _POLICY_STRICTNESS.get(
                profile_policy, 0
            ):
                continue
            merged[class_name] = profile_policy
        return ProjectRiskPolicy(
            project_root=self.project_root,
            class_policies=merged,
            credential_patterns=self.credential_patterns,
            risk_profile=normalized,
        )

    def decision_for_class(
        self,
        risk_class: RiskClass,
        *,
        token_hint: str = "",
    ) -> RiskDecision:
        confirmation_policy = self.class_policies.get(risk_class.value, DEFAULT_POLICY[risk_class.value])
        confirmation_policy = normalize_confirmation_policy(confirmation_policy)
        token = token_hint if confirmation_policy in {"confirm_strict", "deny"} else ""
        return RiskDecision(
            risk_class=risk_class,
            confirmation_policy=confirmation_policy,
            confirmation_token=token,
            reason=self._explain(risk_class, confirmation_policy),
        )

    def _explain(self, risk_class: RiskClass, policy: str) -> str:
        if policy == "auto_approve":
            return f"{risk_class.value} permitido automaticamente por el perfil '{self.risk_profile or 'default'}'."
        if policy == "deny":
            return (
                f"{risk_class.value} denegado por el perfil '{self.risk_profile or 'default'}': "
                f"esta accion no esta permitida sin cambiar de perfil."
            )
        if policy == "confirm_strict":
            return (
                f"{risk_class.value} requiere confirmacion estricta (token) bajo el perfil "
                f"'{self.risk_profile or 'default'}' por su impacto potencial."
            )
        return f"{risk_class.value} requiere aprobacion del usuario bajo el perfil '{self.risk_profile or 'default'}'."

    def effective_decision(
        self,
        risk_class: RiskClass,
        *,
        token_hint: str = "",
        sensitive_path: str = "",
        user_decision: str = "",
        module_failure_history: bool = False,
    ) -> RiskDecision:
        """Combine profile + risk class + sensitive path + user decision.

        Precedence (strictest wins, except an explicit user approval can
        downgrade confirm->auto for that single decision):
        - sensitive path forces confirm_strict
        - module failure history bumps confirm->confirm_strict
        - user "approved" turns a confirm into auto_approve (one-shot)
        - "deny" can never be downgraded by a user decision
        """
        base = self.decision_for_class(risk_class, token_hint=token_hint)
        policy = base.confirmation_policy
        reasons = [base.reason] if base.reason else []
        if sensitive_path and self.is_sensitive_path(sensitive_path):
            policy = stricter_policy(policy, "confirm_strict")
            reasons.append(f"ruta sensible: {sensitive_path}")
        if module_failure_history and policy == "confirm":
            policy = "confirm_strict"
            reasons.append("historial de fallos en el modulo afectado")
        decision = str(user_decision or "").strip().lower()
        if (
            policy != "deny"
            and decision in {"approved", "approve", "yes", "si"}
            # confirm_strict se excluye intencionalmente: una accion estricta
            # solo puede satisfacerse con el token exacto (_matches_strict_confirmation),
            # nunca con un "si"/"yes". Esto evita colapsar la barrera estricta.
            and policy == "confirm"
        ):
            policy = "auto_approve"
            reasons.append("el usuario aprobo explicitamente esta accion")
        elif decision in {"rejected", "reject", "no"} and policy != "deny":
            policy = "confirm_strict"
            reasons.append("el usuario rechazo: se exige confirmacion estricta")
        token = token_hint if policy in {"confirm_strict", "deny"} else ""
        return RiskDecision(
            risk_class=risk_class,
            confirmation_policy=policy,
            confirmation_token=token or base.confirmation_token,
            reason="; ".join(r for r in reasons if r),
        )

    def classify_patch(self, path: Path) -> RiskDecision:
        return self.classify_patch_change(path, exists_after=True)

    def classify_patch_change(self, path: Path, *, exists_after: bool | None) -> RiskDecision:
        try:
            relative = path.relative_to(self.project_root).as_posix()
        except ValueError:
            return self.decision_for_class(RiskClass.FILE_DELETE, token_hint=path.name)
        if exists_after is False:
            return self.decision_for_class(RiskClass.FILE_DELETE, token_hint=relative)
        risk_class = RiskClass.FILE_CREATE if not path.exists() else RiskClass.FILE_WRITE
        token_hint = relative
        if self.is_sensitive_path(relative):
            return RiskDecision(
                risk_class=risk_class,
                confirmation_policy="confirm_strict",
                confirmation_token=token_hint,
            )
        return self.decision_for_class(risk_class, token_hint=token_hint)

    def classify_shell(
        self,
        *,
        raw_command: str,
        argv: list[str],
        cwd: str,
        origin: str,
    ) -> RiskDecision:
        normalized = raw_command.strip()
        # Los comandos de origen "agent" se ejecutan a traves del allowlist del
        # SafeShellRunner (solo python/git/ollama/pip/npm/make, con segmentos
        # peligrosos bloqueados), por lo que en el caso general se clasifican como
        # SANDBOX para preservar la autonomia. ATENCION: SANDBOX NO es un sandbox
        # de SO (no aisla filesystem/red/procesos); la verja real es ese allowlist
        # mas el entorno saneado en ejecucion (ver SafeShellRunner.execute y
        # docs/security-model.md). El downgrade a auto-aprobacion para tests vive
        # SOLO en prepare_test_command, restringido a perfiles de test reconocidos:
        # un comando libre (git/pip/npm/make/script) conserva su clase estricta.
        # Como defensa en profundidad, un comando genuinamente destructivo
        # (rm -rf, dd if=, chmod -R 777) NO debe auto-aprobarse en la capa de
        # riesgo aunque provenga del agente: si la allowlist se relajara o se
        # anadiera un ejecutable, esta clasificacion exigiria confirmacion estricta
        # en lugar de ejecutar en silencio.
        if origin == "agent":
            for pattern in UNSAFE_COMMAND_PATTERNS:
                if pattern.search(normalized):
                    return self.decision_for_class(
                        RiskClass.SHELL_UNSAFE,
                        token_hint=argv[0] if argv else "confirm",
                    )
            return self.decision_for_class(RiskClass.SANDBOX)
        for pattern in UNSAFE_COMMAND_PATTERNS:
            if pattern.search(normalized):
                return self.decision_for_class(RiskClass.SHELL_UNSAFE, token_hint=argv[0] if argv else "confirm")
        if argv and argv[0].lower() == "git":
            if len(argv) >= 2 and argv[1].lower() == "worktree":
                op = argv[2].lower() if len(argv) >= 3 else ""
                if op in GIT_WORKTREE_READ_SUBCOMMANDS:
                    return self.decision_for_class(RiskClass.READ_ONLY)
                return self.decision_for_class(RiskClass.SHELL_GIT_WRITE)
            if len(argv) >= 2 and argv[1].lower() in GIT_WRITE_SUBCOMMANDS:
                return self.decision_for_class(RiskClass.SHELL_GIT_WRITE)
            return self.decision_for_class(RiskClass.READ_ONLY)
        if argv and argv[0].lower() in {"ollama"}:
            return self.decision_for_class(RiskClass.READ_ONLY)
        if argv and argv[0].lower() in {"python", "py"} and "--version" in argv:
            return self.decision_for_class(RiskClass.READ_ONLY)
        if argv and argv[0].lower() in {"pip", "pip3"}:
            if len(argv) >= 2 and argv[1].lower() in PIP_READ_SUBCOMMANDS:
                return self.decision_for_class(RiskClass.READ_ONLY)
            return self.decision_for_class(RiskClass.SHELL_BUILD_TOOL)
        if argv and argv[0].lower() == "npm":
            if len(argv) >= 2 and argv[1].lower() in NPM_READ_SUBCOMMANDS:
                return self.decision_for_class(RiskClass.READ_ONLY)
            return self.decision_for_class(RiskClass.SHELL_BUILD_TOOL)
        if argv and argv[0].lower() == "make":
            return self.decision_for_class(RiskClass.SHELL_BUILD_TOOL)
        return self.decision_for_class(RiskClass.SHELL_SAFE, token_hint=argv[0] if argv else "confirm")

    @staticmethod
    def _requires_strict_create_confirmation(relative_path: str) -> bool:
        return ProjectRiskPolicy.is_sensitive_path(relative_path)

    @staticmethod
    def is_sensitive_path(relative_path: str) -> bool:
        normalized = relative_path.replace("\\", "/").strip()
        lowered = normalized.lower()
        parts = tuple(part.lower() for part in Path(normalized).parts if part and part not in {".", "/"})
        name = parts[-1] if parts else ""
        if any(lowered.startswith(prefix) for prefix in STRICT_CREATE_PATH_PREFIXES):
            return True
        if name in STRICT_CREATE_EXACT_NAMES:
            return True
        if any(name.startswith(prefix) for prefix in STRICT_CREATE_PREFIXES):
            return True
        if name.endswith(STRICT_CREATE_SUFFIXES):
            return True
        return any(any(marker in part for marker in SENSITIVE_NAME_MARKERS) for part in parts)


def _load_default_policy() -> dict[str, object]:
    source_tree_default = source_root_default_path("risk_policy.default.yaml")
    if source_tree_default.exists():
        return _load_yaml(source_tree_default)
    packaged = read_packaged_default_text("risk_policy.default.yaml")
    if packaged is None:
        return {}
    raw_text, _source = packaged
    return _load_yaml_text(raw_text)


def _load_yaml(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    raw_text = path.read_text(encoding="utf-8")
    return _load_yaml_text(raw_text)


def _load_yaml_text(raw_text: str) -> dict[str, object]:
    if yaml is not None:
        loaded = yaml.safe_load(raw_text) or {}
        return loaded if isinstance(loaded, dict) else {}

    data: dict[str, object] = {}
    current_key: str | None = None
    current_list: list[str] | None = None
    for raw_line in raw_text.splitlines():
        line = raw_line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" ") and line.endswith(":"):
            current_key = line[:-1].strip()
            data[current_key] = {}
            current_list = None
            continue
        if current_key and line.lstrip().startswith("- "):
            if current_list is None:
                current_list = []
                data[current_key] = current_list
            current_list.append(line.lstrip()[2:].strip().strip('"').strip("'"))
            continue
        if current_key and ":" in line:
            key, value = line.split(":", 1)
            bucket = data.setdefault(current_key, {})
            if isinstance(bucket, dict):
                bucket[key.strip()] = value.strip().strip('"').strip("'")
    return data
