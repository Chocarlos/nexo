from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PublicCommandDescriptor:
    """Descripcion estable de un comando visible en superficies de usuario."""

    name: str
    description: str
    usage: str
    arguments: tuple[str, ...]
    keywords: tuple[str, ...]
    available: bool = True

    def to_dict(self) -> dict[str, object]:
        """Devuelve un payload nuevo, JSON-compatible y con claves estables."""

        return {
            "name": self.name,
            "description": self.description,
            "usage": self.usage,
            "arguments": list(self.arguments),
            "keywords": list(self.keywords),
            "available": self.available,
        }


PUBLIC_COMMAND_CATALOG: tuple[PublicCommandDescriptor, ...] = (
    PublicCommandDescriptor(
        "/status", "Ver el estado operativo actual.", "/status", (), ("estado", "progreso", "mision")
    ),
    PublicCommandDescriptor(
        "/model",
        "Ver o configurar el backend de modelo.",
        "/model [status|doctor|benchmark|set|advanced]",
        ("accion", "opciones"),
        ("modelo", "backend", "perfil"),
    ),
    PublicCommandDescriptor(
        "/cancel", "Cancelar la mision o accion pendiente.", "/cancel", (), ("cancelar", "detener")
    ),
    PublicCommandDescriptor(
        "/resume",
        "Reanudar una mision bloqueada sin aprobar acciones pendientes.",
        "/resume <job_id>",
        ("job_id",),
        ("reanudar", "continuar", "mision"),
    ),
    PublicCommandDescriptor(
        "/approve",
        "Aprobar una accion sensible pendiente.",
        "/approve [id] [token]",
        ("id", "token"),
        ("aprobar", "confirmar", "approval"),
    ),
    PublicCommandDescriptor(
        "/deny",
        "Rechazar la aprobacion pendiente.",
        "/deny",
        (),
        ("rechazar", "denegar", "approval"),
    ),
    PublicCommandDescriptor(
        "/effort",
        "Ajustar la intensidad del siguiente turno.",
        "/effort [none|low|medium|high|xhigh]",
        ("nivel",),
        ("esfuerzo", "razonamiento", "intensidad"),
    ),
    PublicCommandDescriptor(
        "/permissions",
        "Ver o cambiar el permiso de la conversacion.",
        "/permissions [ask|accept_edits|automatic]",
        ("modo",),
        ("permisos", "ediciones", "automatico"),
    ),
    PublicCommandDescriptor(
        "/web",
        "Ver o cambiar el permiso de red de la conversacion (web tools).",
        "/web [off|docs|todo]",
        ("nivel",),
        ("red", "internet", "web", "documentacion", "busqueda"),
    ),
    PublicCommandDescriptor(
        "/working-directories",
        "Ver las carpetas activas de la conversacion.",
        "/working-directories",
        (),
        ("carpetas", "workspace", "directorios"),
    ),
    PublicCommandDescriptor(
        "/add-working-directory",
        "Anadir una carpeta de trabajo sin abrir proyecto.",
        "/add-working-directory <ruta>",
        ("ruta",),
        ("carpeta", "workspace", "anadir"),
    ),
    PublicCommandDescriptor(
        "/open-as-project",
        "Abrir una carpeta como proyecto activo.",
        "/open-as-project <ruta>",
        ("ruta",),
        ("proyecto", "abrir", "rag"),
    ),
    PublicCommandDescriptor(
        "/roots", "Enumerar volumenes locales disponibles.", "/roots", (), ("volumenes", "discos", "raices")
    ),
    PublicCommandDescriptor(
        "/search-files",
        "Buscar archivos sin cambiar de proyecto.",
        "/search-files <consulta>",
        ("consulta",),
        ("buscar", "archivos", "filesystem"),
    ),
    PublicCommandDescriptor(
        "/read-file",
        "Leer o extraer un archivo autorizado.",
        "/read-file <ruta>",
        ("ruta",),
        ("leer", "archivo", "extraer"),
    ),
    PublicCommandDescriptor(
        "/cancel-search",
        "Cancelar una busqueda de archivos activa.",
        "/cancel-search <id>",
        ("id",),
        ("cancelar", "busqueda", "archivos"),
    ),
    PublicCommandDescriptor(
        "/doctor",
        "Ejecutar el diagnostico tecnico local.",
        "/doctor [--json]",
        ("opciones",),
        ("diagnostico", "salud", "checks"),
    ),
    PublicCommandDescriptor(
        "/tool",
        "Ejecutar una herramienta publica gobernada.",
        "/tool <nombre> [JSON]",
        ("nombre", "json"),
        ("herramienta", "tools", "ejecutar"),
    ),
    PublicCommandDescriptor(
        "/approve-tool",
        "Aprobar una previsualizacion exacta de herramienta.",
        "/approve-tool <id> [token]",
        ("id", "token"),
        ("aprobar", "herramienta", "preview"),
    ),
    PublicCommandDescriptor(
        "/deny-tool",
        "Rechazar una previsualizacion de herramienta.",
        "/deny-tool <id>",
        ("id",),
        ("rechazar", "herramienta", "preview"),
    ),
    PublicCommandDescriptor(
        "/tools",
        "Ver el estado del registro de herramientas.",
        "/tools status",
        ("accion",),
        ("herramientas", "estado", "doctor"),
    ),
    PublicCommandDescriptor(
        "/init", "Crear NEXO.md sin sobrescribir uno existente.", "/init", (), ("inicializar", "instrucciones")
    ),
    PublicCommandDescriptor(
        "/help", "Mostrar el catalogo de comandos publicos.", "/help", (), ("ayuda", "comandos", "catalogo")
    ),
    PublicCommandDescriptor(
        "/dream-status",
        "Ver el scheduler y la consolidacion autonoma.",
        "/dream-status",
        (),
        ("dream", "scheduler", "consolidacion"),
    ),
    PublicCommandDescriptor(
        "/keys",
        "Gestionar credenciales cloud de forma segura.",
        "/keys [set|test|delete] [nombre]",
        ("accion", "nombre"),
        ("credenciales", "claves", "cloud"),
    ),
    PublicCommandDescriptor(
        "/license",
        "Ver o importar la licencia local-first.",
        "/license [status|activation|import|clear]",
        ("accion", "valor"),
        ("licencia", "activacion", "edicion"),
    ),
    PublicCommandDescriptor(
        "/plugins",
        "Descubrir plugins locales sin ejecutarlos.",
        "/plugins",
        (),
        ("plugins", "extensiones", "catalogo"),
    ),
    PublicCommandDescriptor(
        "/skill",
        "Activar una Skill manual para los turnos siguientes.",
        "/skill <id|off>",
        ("id",),
        ("skill", "habilidad", "tools"),
    ),
    PublicCommandDescriptor(
        "/skills",
        "Descubrir y verificar Skills declarativas.",
        "/skills [list|info|verify|enable|disable|install|remove] [id|ruta]",
        ("accion", "id"),
        ("skills", "habilidades", "extensiones", "agente"),
    ),
    PublicCommandDescriptor(
        "/extras",
        "Instalar, consultar y retirar extras opcionales con integridad verificable.",
        "/extras [list|install|verify|remove|rollback] [id|ruta]",
        ("accion", "id"),
        ("extras", "componentes", "runtime", "integridad"),
    ),
    PublicCommandDescriptor(
        "/worktrees",
        "Listar o preparar worktrees Git gobernados.",
        "/worktrees [list|create|remove] [opciones]",
        ("accion", "opciones"),
        ("git", "worktree", "ramas"),
    ),
    PublicCommandDescriptor(
        "/mission",
        "Crear o consultar misiones locales.",
        "/mission <accion> [opciones]",
        ("accion", "opciones"),
        ("mision", "job", "subagents"),
    ),
    PublicCommandDescriptor(
        "/mcp",
        "Conectar tools externas y gestionar aprobaciones MCP del host.",
        "/mcp [servers|connect|disconnect|call|approvals|approve|deny] [servidor|tool|id] [JSON]",
        ("accion", "id"),
        ("mcp", "aprobaciones", "host"),
    ),
    PublicCommandDescriptor(
        "/proc",
        "Gestionar procesos locales de larga vida.",
        "/proc [start|list|status|logs|stop] [valor]",
        ("accion", "valor"),
        ("procesos", "background", "logs"),
    ),
    PublicCommandDescriptor(
        "/compact",
        "Compactar la conversacion en un resumen estructurado (objetivo, archivos, decisiones, errores).",
        "/compact [foco]",
        ("foco",),
        ("compactar", "resumen", "contexto", "memoria"),
    ),
    # WIRING:P3
    PublicCommandDescriptor(
        "/hooks",
        "Registrar, listar, aprobar y revocar hooks gobernados por SHA-256.",
        "/hooks [list|register|approve|reapprove|revoke|status] [opciones]",
        ("accion", "opciones"),
        ("hooks", "sha256", "seguridad", "gobierno"),
    ),
    # WIRING:P8
    PublicCommandDescriptor(
        "/thread",
        "Listar, crear, mensajear e inspeccionar hilos secundarios aislados por proyecto.",
        "/thread [list|spawn|send|inbox] [opciones]",
        ("accion", "opciones"),
        ("hilos", "threads", "intercom", "delegacion"),
    ),
)


def public_command_names() -> frozenset[str]:
    """Nombres reconocidos por clasificacion y despacho, disponibles o no."""

    return frozenset(command.name for command in PUBLIC_COMMAND_CATALOG)


def serialize_public_commands() -> list[dict[str, object]]:
    """Serializa el catalogo sin depender de bridge, HTTP ni renderer."""

    return [command.to_dict() for command in PUBLIC_COMMAND_CATALOG]


def render_public_command_help() -> str:
    """Renderiza la seccion CLI desde la misma fuente que ``commands.list``."""

    return "\n".join(
        f"- {command.usage}  {command.description}" for command in PUBLIC_COMMAND_CATALOG if command.available
    )


_names = tuple(command.name for command in PUBLIC_COMMAND_CATALOG)
if len(_names) != len(set(_names)):  # pragma: no cover - invariante de importacion
    raise RuntimeError("El catalogo de comandos publicos contiene nombres duplicados")
if any(not name.startswith("/") for name in _names):  # pragma: no cover - invariante de importacion
    raise RuntimeError("Todo comando publico debe comenzar con '/'")
