from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from enum import Enum

from nexo.command_catalog import public_command_names
from nexo.deep_investigation import has_deep_investigation_signal
from nexo.mission_mode import MissionMode, infer_mission_mode


class IntentKind(str, Enum):
    SIMPLE_ANSWER = "simple_answer"
    ASSISTED_ANALYSIS = "assisted_analysis"
    AUTONOMOUS_MISSION = "autonomous_mission"
    APPROVAL_RESPONSE = "approval_response"
    CONTROL_REQUEST = "control_request"


PUBLIC_CONTROL_COMMANDS = public_command_names()


@dataclass(frozen=True)
class IntentClassification:
    kind: IntentKind
    confidence: float
    reason: str = ""
    mode_hint: str = ""
    reasoning_effort: str = "medium"
    autonomy_level: str = "safe_auto"
    requires_tools: bool = False
    expected_actions: tuple[str, ...] = ()
    risk_hint: str = ""
    explanation: str = ""
    mission_mode: str = ""

    @property
    def effective_mode(self) -> str:
        return self.mode_hint


class IntentClassifier:
    """Classifies natural user input before command/routing orchestration."""

    _approval_markers = {
        "apruebo",
        "aprobado",
        "confirmo",
        "si, continua",
        "sí, continua",
        "si continua",
        "sí continua",
        "si, ejecutalo",
        "sí, ejecutalo",
        "si, ejecútalo",
        "sí, ejecútalo",
        "continua",
        "continúa",
    }
    _cancel_markers = {"cancela", "cancelar", "deten", "detenlo", "para", "stop"}
    _status_markers = {
        "como va",
        "cómo va",
        "que estas haciendo",
        "qué estas haciendo",
        "que estás haciendo",
        "qué estás haciendo",
        "que falta",
        "qué falta",
        "estado",
        "status",
        "aprobaciones pendientes",
        "que aprobaciones hay",
        "qué aprobaciones hay",
    }

    _init_markers = {
        "inicializa instrucciones",
        "inicializa nexo",
        "crea nexo.md",
        "crear nexo.md",
        "genera nexo.md",
        "init nexo",
    }

    _autonomous_markers = (
        "corrige",
        "arregla",
        "soluciona",
        "repara",
        "implementa",
        "crea",
        "genera",
        "modifica",
        "aplica",
        "deja",
        "hazlo",
        "cierra",
        "encuentra bugs",
        "fix",
        "repair",
        "implement",
        "create",
    )
    _completion_markers = (
        "tests pasando",
        "corre tests",
        "ejecuta tests",
        "valida",
        "funcionando",
        "completo",
        "lo necesario",
        "sin estar encima",
        "no quiero estar encima",
        "hasta que pase",
    )
    _analysis_markers = (
        "revisa",
        "analiza",
        "audita",
        "dime si",
        "riesgos",
        "diagnostica",
        "verifica",
        "evalua",
        "evalúa",
    )
    _explanation_markers = (
        "explica",
        "explicame",
        "explícame",
        "que es",
        "qué es",
        "que hace",
        "qué hace",
        "resume",
    )
    _filesystem_action_markers = (
        "lee",
        "leer",
        "abre",
        "abrir",
        "muestra",
        "mostrar",
        "lista",
        "listar",
        "busca",
        "buscar",
        "buscame",
        "búscame",
        "encuentra",
        "localiza",
    )
    _filesystem_target_markers = (
        "archivo",
        "archivos",
        "carpeta",
        "directorio",
        "folder",
        "repo",
        "repositorio",
        "pc",
        "computadora",
        "ordenador",
        "equipo",
        "disco",
        "unidad",
        "mis archivos",
        ".py",
        ".js",
        ".ts",
        ".json",
        ".md",
        ".toml",
        ".yaml",
        ".yml",
        "\\",
        "/",
    )
    # Encuadre didactico/interrogativo: una pregunta conceptual sobre COMO
    # leer/listar/buscar archivos no es una orden operacional. Sin esta
    # distincion, el evidence gate bloquea turnos conversacionales legitimos
    # (expected_actions sin herramienta ejecutada -> context_read critico).
    _conceptual_lead_markers = (
        "como ",
        "cual ",
        "cuales ",
        "que ",
        "por que ",
        "cuando ",
        "para que ",
    )
    _conceptual_phrase_markers = (
        "explica",
        "expliques",
        "explicame",
        "dime como",
        "muestrame como",
        "ensename",
        "ejemplo de como",
        "como puedo",
        "como se ",
        "como hago",
        "como funciona",
        "mejor forma de",
        "que libreria",
        "que herramienta",
    )
    _concrete_file_extensions = (
        ".py",
        ".js",
        ".ts",
        ".json",
        ".md",
        ".toml",
        ".yaml",
        ".yml",
        ".txt",
        ".csv",
        ".ini",
        ".cfg",
        ".log",
        ".sh",
        ".ps1",
        ".xml",
        ".html",
        ".css",
        ".sql",
        ".rs",
        ".go",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".rb",
        ".php",
    )

    def classify(self, user_input: str) -> IntentClassification:
        text = user_input.strip()
        lowered = normalize_user_text(text)
        if not lowered:
            return IntentClassification(IntentKind.SIMPLE_ANSWER, 0.4, "entrada vacia", reasoning_effort="low")

        command = lowered.split(maxsplit=1)[0]
        if command in PUBLIC_CONTROL_COMMANDS:
            return IntentClassification(
                IntentKind.CONTROL_REQUEST,
                1.0,
                "comando de control minimo",
                "control",
                "low",
                "assisted",
                False,
                (),
                "low",
                "control publico",
            )

        if lowered.startswith("/") and command not in PUBLIC_CONTROL_COMMANDS:
            return IntentClassification(
                IntentKind.SIMPLE_ANSWER,
                0.75,
                "comando legacy fuera del flujo principal",
                "control",
                "low",
                "assisted",
                False,
                (),
                "low",
                "legacy redirect",
            )

        if lowered in self._approval_markers or lowered in self._cancel_markers:
            return IntentClassification(
                IntentKind.APPROVAL_RESPONSE,
                0.92,
                "respuesta de aprobacion/cancelacion",
                "control",
                "low",
                "assisted",
                True,
                ("approve_or_cancel",),
                "medium",
                "control contextual",
            )

        if lowered in self._status_markers or _has_any(lowered, self._status_markers):
            return IntentClassification(
                IntentKind.CONTROL_REQUEST,
                0.88,
                "consulta natural de estado",
                "control",
                "low",
                "assisted",
                False,
                ("status",),
                "low",
                "estado operativo",
            )

        if _has_any(lowered, self._init_markers):
            return IntentClassification(
                IntentKind.CONTROL_REQUEST,
                0.9,
                "inicializacion de instrucciones",
                "control",
                "low",
                "assisted",
                True,
                ("init",),
                "low",
                "crear NEXO.md",
            )

        if self._looks_like_filesystem_operation(lowered):
            expected_actions = self._filesystem_expected_actions(lowered)
            mode = self._mode_hint(lowered) or "programacion"
            return IntentClassification(
                IntentKind.ASSISTED_ANALYSIS,
                0.88,
                "solicitud operacional de lectura/busqueda local",
                mode,
                "medium",
                "assisted",
                True,
                expected_actions,
                "normal",
                "filesystem local con evidencia requerida",
                infer_mission_mode(lowered, mode_hint=mode, autonomous=False, expected_actions=expected_actions).value,
            )

        if self._looks_like_explanation(lowered):
            return IntentClassification(
                IntentKind.SIMPLE_ANSWER,
                0.82,
                "solicitud explicativa",
                "explicacion",
                "low",
                "assisted",
                False,
                (),
                "low",
                "explicacion sin herramientas obligatorias",
            )

        autonomous_score = self._score(lowered, self._autonomous_markers)
        completion_score = self._score(lowered, self._completion_markers)
        analysis_score = self._score(lowered, self._analysis_markers)
        has_code_target = bool(
            re.search(r"\b(modulo|archivo|bug|traceback|tests?|feature|fase|repo|runtime|jobs?)\b", lowered)
        )

        if autonomous_score and (completion_score or has_code_target or analysis_score):
            mode = self._mode_hint(lowered)
            effort = (
                "xhigh"
                if has_deep_investigation_signal(lowered)
                or _has_any(lowered, ("repo", "fase", "arquitectura", "riesgo", "sensible"))
                else "high"
            )
            expected_actions = self._expected_actions(lowered)
            return IntentClassification(
                IntentKind.AUTONOMOUS_MISSION,
                min(0.98, 0.72 + 0.08 * autonomous_score + 0.05 * completion_score),
                "accion natural con objetivo operativo",
                mode,
                effort,
                "high_auto" if effort == "xhigh" else "safe_auto",
                True,
                expected_actions,
                "sensitive" if _has_any(lowered, (".env", "workflow", "deploy", "credencial", "secreto")) else "normal",
                "objetivo operativo con acciones internas",
                infer_mission_mode(lowered, mode_hint=mode, autonomous=True, expected_actions=expected_actions).value,
            )

        if analysis_score:
            expected_actions = ("retrieve_context", "read_file")
            mode = self._mode_hint(lowered) or "revision"
            return IntentClassification(
                IntentKind.ASSISTED_ANALYSIS,
                min(0.9, 0.62 + 0.08 * analysis_score),
                "analisis sin orden explicita de modificar",
                mode,
                "xhigh" if has_deep_investigation_signal(lowered) else "medium",
                "assisted",
                True,
                expected_actions,
                "normal",
                "analisis asistido con evidencia local",
                infer_mission_mode(lowered, mode_hint=mode, autonomous=False, expected_actions=expected_actions).value,
            )

        return IntentClassification(
            IntentKind.SIMPLE_ANSWER,
            0.7,
            "consulta conversacional",
            "explicacion",
            "low",
            "assisted",
            False,
            (),
            "low",
            "respuesta simple",
        )

    def _looks_like_explanation(self, lowered: str) -> bool:
        if not _has_any(lowered, self._explanation_markers):
            return False
        return not _has_any(lowered, self._autonomous_markers)

    @staticmethod
    def _score(lowered: str, markers: tuple[str, ...]) -> int:
        return sum(1 for marker in markers if marker in lowered)

    @staticmethod
    def _mode_hint(lowered: str) -> str:
        if _has_any(lowered, ("arregla", "corrige", "traceback", "error", "bug", "fix")):
            return "depuracion"
        if _has_any(lowered, ("crea", "genera", "implementa", "modulo", "feature")):
            return "programacion"
        if _has_any(lowered, ("revisa", "riesgo", "audita", "evalua", "evalúa")):
            return "revision"
        if _has_any(lowered, ("explica", "que hace", "qué hace")):
            return "explicacion"
        return ""

    @staticmethod
    def _expected_actions(lowered: str) -> tuple[str, ...]:
        actions = ["inspect_project", "retrieve_context"]
        actions.extend(IntentClassifier._filesystem_expected_actions(lowered, include_base=False))
        if _has_any(lowered, ("test", "tests", "prueba", "valid")):
            actions.append("run_tests")
        if _has_any(lowered, ("corrige", "arregla", "implementa", "crea", "modifica", "patch")):
            actions.extend(["propose_patch", "apply_patch", "verify_patch"])
        return tuple(dict.fromkeys(actions))

    @classmethod
    def _looks_like_filesystem_operation(cls, lowered: str) -> bool:
        if not _has_any(lowered, cls._filesystem_action_markers):
            return False
        if not (
            _has_any(lowered, cls._filesystem_target_markers)
            or bool(re.search(r"\b[A-Za-z0-9_./\\-]+\.[A-Za-z0-9]{1,8}\b", lowered))
        ):
            return False
        if cls._conceptual_framing(lowered) and not cls._has_concrete_path_token(lowered):
            if cls._has_trailing_imperative_clause(lowered):
                # Pregunta + orden explicita ("que archivos hay? listalos",
                # "como funciona esto? leelo"): la clausula tras el "?" es
                # operacional aunque el encuadre inicial sea interrogativo.
                return True
            # Pregunta didactica sin ruta concreta ("como leer un archivo en
            # python?"): explicar no requiere herramientas obligatorias.
            return False
        return True

    @classmethod
    def _conceptual_framing(cls, lowered: str) -> bool:
        # La puntuacion inicial espanola sobrevive a normalize_user_text
        # (U+00BF/U+00A1 no son combining): "¿como..." debe encuadrar igual
        # que "como...".
        lead = lowered.lstrip("¿¡\"'( ")
        return lead.startswith(cls._conceptual_lead_markers) or _has_any(lowered, cls._conceptual_phrase_markers)

    @classmethod
    def _has_trailing_imperative_clause(cls, lowered: str) -> bool:
        tail = lowered.partition("?")[2].strip()
        return bool(tail) and _has_any(tail, cls._filesystem_action_markers)

    @classmethod
    def _has_concrete_path_token(cls, lowered: str) -> bool:
        # Ruta con separador (nexo/core.py, carpeta\sub) o nombre de archivo
        # con extension conocida (README.md); "os.walk" o "python 3.12" no
        # cuentan como objetivo concreto de filesystem.
        if re.search(r"\b[\w.-]+[/\\][\w.-]+", lowered):
            return True
        for match in re.finditer(r"\b[A-Za-z0-9_./\\-]+\.[A-Za-z0-9]{1,8}\b", lowered):
            if match.group(0).endswith(cls._concrete_file_extensions):
                return True
        return False

    @classmethod
    def _filesystem_expected_actions(cls, lowered: str, *, include_base: bool = True) -> tuple[str, ...]:
        actions: list[str] = ["inspect_project"] if include_base else []
        search_requested = _has_any(
            lowered,
            ("busca", "buscar", "buscame", "búscame", "encuentra", "localiza"),
        )
        repository_search = _has_any(lowered, ("repo", "repositorio"))
        if _has_any(lowered, ("lista", "listar", "carpeta", "directorio", "folder")):
            actions.append("list_dir")
        explicit_read = _has_any(lowered, ("lee", "leer", "abre", "abrir", "muestra", "mostrar"))
        if explicit_read or (not search_requested and re.search(r"\b[A-Za-z0-9_./\\-]+\.[A-Za-z0-9]{1,8}\b", lowered)):
            actions.append("read_file")
        if repository_search:
            actions.extend(["retrieve_context", "search_repo"])
        elif search_requested:
            actions.append("search_files")
        if not any(
            action in actions for action in ("read_file", "list_dir", "retrieve_context", "search_repo", "search_files")
        ):
            actions.append("retrieve_context")
        return tuple(dict.fromkeys(actions))


def normalize_user_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.strip().lower())
    without_accents = "".join(char for char in normalized if not unicodedata.combining(char))
    return " ".join(without_accents.split())


def _normalize(text: str) -> str:
    return normalize_user_text(text)


def _has_any(text: str, markers: tuple[str, ...] | set[str]) -> bool:
    return any(marker in text for marker in markers)


def classify_for_mission_mode(
    classifier: IntentClassifier, text: str, mission_mode: str | None
) -> IntentClassification:
    """Seleccion explicita del modo; los comandos/aprobaciones conservan su ruta."""
    intent = classifier.classify(text)
    if mission_mode is None:
        return intent
    mode = MissionMode.from_value(mission_mode)
    if text.lstrip().startswith("/") or intent.kind in {IntentKind.CONTROL_REQUEST, IntentKind.APPROVAL_RESPONSE}:
        return intent
    return replace(
        intent,
        mission_mode=mode.value,
        kind=(IntentKind.AUTONOMOUS_MISSION if mode == MissionMode.AUTONOMOUS else IntentKind.ASSISTED_ANALYSIS),
    )
