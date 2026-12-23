"""Registro de paridad TUI/bridge; planned no significa recorrido implementado.

Cada request debe tener una entrada explicita, incluso durante la migracion.
Fase indica la superficie final; bead puede adelantarla al bloque A (.10).
La fase vacia de los implementados identifica el spike de F0 (.1).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ParityStatus = Literal["implemented", "planned", "exempt"]
ParityPhase = Literal["", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8"]


@dataclass(frozen=True)
class BridgeParityEntry:
    """Estado comprobable de un request y responsabilidad de su entrega."""

    request_type: str
    status: ParityStatus
    phase: ParityPhase
    bead: str
    note: str


BRIDGE_PARITY: tuple[BridgeParityEntry, ...] = (
    BridgeParityEntry(
        "recovery.decide",
        "implemented",
        "F1",
        "NEXO-7d6.13",
        "El aviso de trabajo interrumpido envia la decision explicita del usuario.",
    ),
    BridgeParityEntry(
        "approval.action",
        "implemented",
        "F4",
        "NEXO-7d6.10",
        "A2a abre y decide pendientes MCP desde la tarjeta inline del chat.",
    ),
    BridgeParityEntry(
        "approval.get",
        "implemented",
        "F4",
        "NEXO-7d6.5",
        "Detalle de Bandeja; diff y token provienen de la solicitud presentada por el bridge.",
    ),
    BridgeParityEntry(
        "approval.list",
        "implemented",
        "F4",
        "NEXO-7d6.10",
        "A2a refresca la bandeja al arrancar, tras turnos y estados awaiting_approval.",
    ),
    BridgeParityEntry(
        "approve",
        "implemented",
        "F4",
        "NEXO-7d6.10",
        "A2a envia la decision de job con turn_id, job_id y token tecleado si aplica.",
    ),
    BridgeParityEntry(
        "attachment.cancel",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "S8: el panel de adjuntos cancela la copia en curso con el operation_id publicado por el bridge.",
    ),
    BridgeParityEntry(
        "attachment.extraction",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "S8: 'Texto' en el panel de adjuntos consulta la extraccion y la muestra inerte.",
    ),
    BridgeParityEntry(
        "attachment.extraction.update",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "S8: el editor de extraccion guarda la correccion con expected_revision (CAS); el conflicto se muestra honesto.",
    ),
    BridgeParityEntry(
        "attachment.open",
        "exempt",
        "F3",
        "NEXO-7d6.4",
        "El bridge de produccion carece de un visor autorizado; la TUI permite leer el texto extraido.",
    ),
    BridgeParityEntry(
        "attachment.remove",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "S8: 'Quitar' con confirmacion retira el adjunto del lote de la conversacion.",
    ),
    BridgeParityEntry(
        "attachment.reveal",
        "exempt",
        "F3",
        "NEXO-7d6.4",
        "El bridge no devuelve rutas privadas y carece de un revelador autorizado.",
    ),
    BridgeParityEntry(
        "attachment.stage",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "S8: /attach y el chip 'adjuntos N' abren el panel; Enter stagea la ruta con autocompletado.",
    ),
    BridgeParityEntry(
        "attachment.thumbnail",
        "exempt",
        "",
        "",
        "F3 muestra metadatos y texto extraido, sin miniaturas de imagen base64.",
    ),
    BridgeParityEntry(
        "cancel",
        "implemented",
        "",
        "NEXO-7d6.1",
        "TerminalBridgeClient.cancel envia REQ_CANCEL; BridgeTurnsMixin lo llama.",
    ),
    BridgeParityEntry(
        "chat",
        "implemented",
        "",
        "NEXO-7d6.1",
        "TerminalBridgeClient.chat envia REQ_CHAT; BridgeTurnsMixin lo llama.",
    ),
    BridgeParityEntry(
        "cloud.policy.get",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Ajustes consulta politica de nube por proyecto.",
    ),
    BridgeParityEntry(
        "cloud.policy.set",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Ajustes edita politica cloud con confirmacion tecleada al ampliar egreso.",
    ),
    BridgeParityEntry(
        "commands.list",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "Catalogo publico para autocompletado de /comandos.",
    ),
    BridgeParityEntry(
        "conversation.activate",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "Seleccionar conversacion con puntero propio de terminal.",
    ),
    BridgeParityEntry(
        "conversation.archive",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "Archivar desde el selector de conversaciones.",
    ),
    BridgeParityEntry(
        "conversation.create",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "Crear conversacion mediante /new o selector.",
    ),
    BridgeParityEntry(
        "conversation.delete", "implemented", "F3", "NEXO-7d6.4", "Borrar conversacion con confirmacion."
    ),
    BridgeParityEntry(
        "conversation.get",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "Cargar scope e historial de la conversacion.",
    ),
    BridgeParityEntry(
        "conversation.history.get", "implemented", "F3", "NEXO-7d6.4", "Reabrir historial visual paginado."
    ),
    BridgeParityEntry(
        "conversation.list",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "Selector de sesiones mediante Ctrl+O y /sessions.",
    ),
    BridgeParityEntry(
        "conversation.rename",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "Renombrar conversacion desde el selector.",
    ),
    BridgeParityEntry(
        "conversation.restore", "implemented", "F3", "NEXO-7d6.4", "Restaurar conversaciones archivadas."
    ),
    BridgeParityEntry(
        "credentials.delete",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Modelos y Ajustes eliminan credencial guardada tras confirmacion explicita.",
    ),
    BridgeParityEntry(
        "credentials.list",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Modelos y Ajustes listan aliases y estado seguro sin revelar valores.",
    ),
    BridgeParityEntry(
        "credentials.set",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "CredentialSecretModal guarda secretos enmascarados sin tocar chat/logs.",
    ),
    BridgeParityEntry(
        "diagnostics.action",
        "implemented",
        "F5",
        "NEXO-7d6.6",
        "Mantenimiento gobernado (licencias y actualizaciones) con token tecleado.",
    ),
    BridgeParityEntry(
        "diagnostics.get",
        "implemented",
        "F5",
        "NEXO-7d6.6",
        "Pantalla Diagnostico: entorno del runtime desde la paleta o F5.",
    ),
    BridgeParityEntry(
        "diagnostics.run",
        "implemented",
        "F5",
        "NEXO-7d6.6",
        "Doctor y chequeo de producto con progreso en vivo y cancelacion honesta.",
    ),
    BridgeParityEntry(
        "effort.set", "implemented", "F3", "NEXO-7d6.4", "Chip de esfuerzo del compositor por conversacion."
    ),
    BridgeParityEntry(
        "graph.ask",
        "implemented",
        "F6",
        "NEXO-7d6.7.2",
        "Preguntar al grafo desde su vista de texto; respuesta Markdown inerte y cancelable.",
    ),
    BridgeParityEntry(
        "graph.get",
        "implemented",
        "F6",
        "NEXO-7d6.7.2",
        "Listado paginado de nodos del grafo; nunca el grafo completo.",
    ),
    BridgeParityEntry(
        "graph.impact",
        "implemented",
        "F6",
        "NEXO-7d6.7.2",
        "Impacto del nodo seleccionado en listas agrupadas.",
    ),
    BridgeParityEntry(
        "graph.rebuild",
        "implemented",
        "F6",
        "NEXO-7d6.7.2",
        "Reconstruccion confirmada con progreso por fases y cancelacion de la espera.",
    ),
    BridgeParityEntry(
        "graph.subgraph",
        "implemented",
        "F6",
        "NEXO-7d6.7.2",
        "Subgrafo como listado de relaciones, sin lienzo grafico.",
    ),
    BridgeParityEntry(
        "hello",
        "implemented",
        "",
        "NEXO-7d6.1",
        "TerminalBridgeClient._run envia REQ_HELLO a multiplexer.handle al arrancar.",
    ),
    BridgeParityEntry(
        "isolation.get",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Ajustes consulta estado y preferencias de aislamiento.",
    ),
    BridgeParityEntry(
        "isolation.set",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Ajustes actualiza aislamiento con confirmacion si reduce seguridad.",
    ),
    BridgeParityEntry(
        "library.action.commit",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Confirmar accion de Biblioteca con grant de un uso.",
    ),
    BridgeParityEntry(
        "library.action.prepare",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Preparar accion de Biblioteca y su aprobacion.",
    ),
    BridgeParityEntry("library.get", "implemented", "F6", "NEXO-7d6.7", "Catalogo de skills, plugins, MCP y comandos."),
    BridgeParityEntry("library.skill.set", "implemented", "F6", "NEXO-7d6.7", "Configurar skills desde Biblioteca."),
    BridgeParityEntry("memory.action", "implemented", "F6", "NEXO-7d6.7", "Acciones de memoria desde su pantalla."),
    BridgeParityEntry("memory.get", "implemented", "F6", "NEXO-7d6.7", "Consultar memoria desde su pantalla."),
    BridgeParityEntry("mission.cancel", "implemented", "F5", "NEXO-7d6.6", "Cancelar mision desde catalogo o detalle."),
    BridgeParityEntry("mission.get", "implemented", "F5", "NEXO-7d6.6", "Panel de contexto con etapa y pasos reales."),
    BridgeParityEntry("mission.list", "implemented", "F5", "NEXO-7d6.6", "Catalogo navegable de misiones."),
    BridgeParityEntry("mission.report.get", "implemented", "F5", "NEXO-7d6.6", "Informe de mision desde su detalle."),
    BridgeParityEntry(
        "mission.resume",
        "implemented",
        "F5",
        "NEXO-7d6.6",
        "Reanudar desde el catalogo; conductor activado antes en A3 (.10).",
    ),
    BridgeParityEntry(
        "mission.subagents.get",
        "implemented",
        "F5",
        "NEXO-7d6.6",
        "Subagentes de la mision desde su detalle.",
    ),
    BridgeParityEntry(
        "mode.get",
        "implemented",
        "F3",
        "NEXO-7d6.4",
        "Consultar modo de respuesta para el chip del compositor.",
    ),
    BridgeParityEntry(
        "mode.set", "implemented", "F3", "NEXO-7d6.4", "Seleccionar modo de respuesta desde el compositor."
    ),
    BridgeParityEntry(
        "model.action",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Modelos ejecuta status, connection, download, benchmark y fallback con confirmacion estricta.",
    ),
    BridgeParityEntry(
        "model.list",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Modelos y Ajustes consultan el catalogo por conversacion.",
    ),
    BridgeParityEntry(
        "model.set",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Modelos selecciona modelo o auto por conversacion.",
    ),
    BridgeParityEntry(
        "observability.get",
        "implemented",
        "F5",
        "NEXO-7d6.6",
        "Pantalla Actividad: registro, ejecuciones, red, bloqueos y metricas.",
    ),
    BridgeParityEntry(
        "parallelism.set",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Ajustes configura el limite de paralelismo (1..8).",
    ),
    BridgeParityEntry(
        "patch.list",
        "implemented",
        "F4",
        "NEXO-7d6.5",
        "Consulta de parches observados y cliente reutilizable por Revision.",
    ),
    BridgeParityEntry(
        "permission.set",
        "implemented",
        "F4",
        "NEXO-7d6.5",
        "Dialogo de permisos con confirmacion explicita y estado del bridge.",
    ),
    BridgeParityEntry(
        "proc.list", "implemented", "F5", "NEXO-7d6.6", "Procesos de la conversacion en el panel de contexto."
    ),
    BridgeParityEntry("proc.subscribe", "implemented", "F5", "NEXO-7d6.6", "Logs en vivo de procesos."),
    BridgeParityEntry(
        "proc.unsubscribe",
        "implemented",
        "F5",
        "NEXO-7d6.6",
        "Retirar suscripcion al salir de la vista de procesos.",
    ),
    BridgeParityEntry(
        "project.open",
        "implemented",
        "F4",
        "NEXO-7d6.5",
        "Dialogo de proyecto con grant vinculado a carpeta y conversacion.",
    ),
    BridgeParityEntry(
        "reject",
        "implemented",
        "F4",
        "NEXO-7d6.10",
        "A2a envia el rechazo de job con la identidad original del evento approval.",
    ),
    BridgeParityEntry(
        "release.channel",
        "implemented",
        "F6",
        "NEXO-7d6.7",
        "Ajustes consulta canal GitHub y descarga verificada con token tecleado.",
    ),
    BridgeParityEntry(
        "review.get",
        "implemented",
        "F4",
        "NEXO-7d6.5",
        "Pantalla Revision consulta cambios por grupo, puntos y worktrees.",
    ),
    BridgeParityEntry(
        "review.worktree.remove",
        "implemented",
        "F4",
        "NEXO-7d6.5",
        "Borrado gobernado en Revision: plan, token tecleado y resultado honesto.",
    ),
    BridgeParityEntry(
        "search.cancel",
        "exempt",
        "F3",
        "NEXO-7d6.4",
        "Las sugerencias locales son efimeras y no crean search_id ni cursor del bridge.",
    ),
    BridgeParityEntry(
        "shutdown",
        "implemented",
        "F1",
        "NEXO-7d6.2",
        "Cierre por request con espera del cliente y checkpoint del turno cancelado.",
    ),
    BridgeParityEntry("status", "implemented", "F1", "NEXO-7d6.2", "Snapshot del mismo runtime y conversacion activa."),
    BridgeParityEntry(
        "tool.run",
        "implemented",
        "F4",
        "NEXO-7d6.5",
        "Herramientas de lectura y pruebas en la paleta; flujo de aprobacion del bridge.",
    ),
    BridgeParityEntry(
        "working_directory.add",
        "implemented",
        "F4",
        "NEXO-7d6.5",
        "Dialogo de carpeta con grant vinculado a carpeta y conversacion.",
    ),
)
