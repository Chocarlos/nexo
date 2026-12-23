from __future__ import annotations

from dataclasses import dataclass

from nexo.commands.base import CommandContext, CommandPlugin, CommandResult
from nexo.input_normalization import strip_input_prefix_markers
from nexo.intent_classifier import PUBLIC_CONTROL_COMMANDS

LEGACY_COMMAND_MESSAGES = {
    "/project": "Ya no necesitas usar /project. Dime que quieres saber del proyecto y lo inspeccionare internamente.",
    "/inventory": "Ya no necesitas usar /inventory. Actualizare e inspeccionare el inventario cuando el objetivo lo requiera.",
    "/refresh-index": "Ya no necesitas usar /refresh-index. Refrescare el indice local cuando sea necesario.",
    "/where": "Ya no necesitas usar /where. Dime que quieres encontrar y usare retrieval internamente.",
    "/open": "Ya no necesitas abrir archivos manualmente. Indica que quieres revisar o corregir, y leere los archivos necesarios.",
    "/list": "Ya no necesitas listar carpetas manualmente. Dime que contexto necesitas y explorare el proyecto.",
    "/tail": "Ya no necesitas usar /tail. Pide revisar logs o archivos y leere el fragmento relevante.",
    "/run": "Ya no necesitas ejecutar tests o comandos manualmente para una tarea. Si el objetivo requiere validacion, los ejecutare internamente.",
    "/patch": "Ya no necesitas usar /patch. Si hay cambios seguros, los aplicare automaticamente; si son sensibles, pedire aprobacion.",
    "/apply": "Ya no necesitas usar /apply. Los patches seguros se aplican con snapshot, verificacion y rollback.",
    "/task": "Ya no necesitas usar /task. Usa /status para ver el estado compacto.",
    "/jobs": "Ya no necesitas inspeccionar jobs manualmente. Usa /status para ver la mision activa.",
    "/job": "Ya no necesitas inspeccionar jobs manualmente. Usa /status para ver la mision activa.",
    "/tick": "Ya no necesitas avanzar el runtime manualmente. Nexo avanza misiones internamente.",
    "/approvals": "Ya no necesitas listar aprobaciones con /approvals. Usa /status o /approve cuando haya una accion sensible pendiente.",
    "/cancel-job": "Ya no necesitas cancelar jobs por id. Usa /cancel para detener la mision o aprobacion activa.",
    "/analyze-deep": "Ya no necesitas usar /analyze-deep. Pedire o ejecutare analisis profundo cuando el objetivo lo requiera.",
    "/generate": "Ya no necesitas usar /generate. Escribe 'crea', 'genera' o 'implementa' con lenguaje natural.",
    "/mode": "Ya no necesitas usar /mode. Inferire si la tarea es programacion, depuracion, revision o explicacion.",
    "/clear-context": "Ya no necesitas limpiar contexto manualmente para el flujo normal. Describe el nuevo objetivo directamente.",
    "/repair": "Ya no necesitas usar /repair. Si una validacion falla, intentare reparar dentro del ciclo autonomo.",
    "/failures": "Ya no necesitas usar /failures. Usa /status para ver bloqueos o fallos relevantes.",
    "/research": "Ya no necesitas comandos de research. Pide el informe o investigacion en lenguaje natural.",
    "/research-continue": "Ya no necesitas comandos de research. Pide continuar la investigacion en lenguaje natural.",
    "/research-close": "Ya no necesitas comandos de research. Pide cerrar o resumir la investigacion en lenguaje natural.",
    "/research-to-tasks": "Ya no necesitas comandos de research. Pide convertir hallazgos en tareas en lenguaje natural.",
    "/report": "Ya no necesitas /report. Pide el reporte que necesitas en lenguaje natural.",
    "/changelog": "Ya no necesitas /changelog. Pide el changelog en lenguaje natural.",
    "/client-summary": "Ya no necesitas /client-summary. Pide el resumen para cliente en lenguaje natural.",
    "/technical-summary": "Ya no necesitas /technical-summary. Pide el resumen tecnico en lenguaje natural.",
    "/postmortem": "Ya no necesitas /postmortem. Pide el postmortem en lenguaje natural.",
    "/read-clipboard": "La observacion local es sensible. Pide el objetivo y solicitare aprobacion si necesito leer el portapapeles.",
    "/read-window-title": "La observacion local es sensible. Pide el objetivo y solicitare aprobacion si necesito observar la ventana.",
    "/screenshot": "La captura de pantalla es sensible. Pide el objetivo y solicitare aprobacion si necesito capturar pantalla.",
    "/bench": "Ya no necesitas /bench para el flujo normal. Pide evaluar rendimiento o regresiones en lenguaje natural.",
    "/system-card": "Ya no necesitas /system-card. Usa /doctor para diagnostico tecnico.",
    "/export-session": "Ya no necesitas /export-session en el flujo normal. Pide un resumen exportable en lenguaje natural.",
    "/show-reasoning": "Ya no necesitas /show-reasoning para operar Nexo. Usa /effort si quieres ajustar intensidad.",
    "/ui": "El comando /ui se retiro. Usa `nexo ui` para la interfaz de terminal, F4 para ver los logs y /status o /doctor para el estado y el diagnostico.",
    "/reset": "El reinicio completo de memoria queda fuera de la superficie normal. Describe el mantenimiento que necesitas en lenguaje natural.",
}


@dataclass
class LegacyRedirectPlugin(CommandPlugin):
    def handle(self, user_input: str, context: CommandContext) -> CommandResult:
        normalized = _normalize(user_input)
        name = _command_name(normalized)
        if not name or name in PUBLIC_CONTROL_COMMANDS:
            return CommandResult(handled=False)
        return CommandResult(
            handled=True,
            user_message=legacy_guidance(normalized),
            memory_note="Se oriento al usuario fuera de comandos retirados.",
        )


def legacy_guidance(normalized: str) -> str:
    name = _command_name(normalized)
    return LEGACY_COMMAND_MESSAGES.get(
        name,
        "Ese comando ya no forma parte de la interfaz normal. Describe el objetivo en lenguaje natural y Nexo elegira las herramientas internas.",
    )


def _command_name(normalized: str) -> str:
    return normalized.split(maxsplit=1)[0] if normalized.startswith("/") else ""


def _normalize(text: str) -> str:
    return " ".join(strip_input_prefix_markers(text).lower().strip().split())
