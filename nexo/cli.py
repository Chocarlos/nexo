"""CLI `nexo` (antes main.py en la raiz; movida al paquete en F2.11).

Entry point del wheel: `nexo = "nexo.cli:main"`; tambien ejecutable como
`python -m nexo.cli`.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

from nexo import __version__
from nexo.cli_status import read_status, render_status_text
from nexo.stdio_encoding import force_utf8
from nexo.terminal_theme import colors_enabled, current_theme, paint

if TYPE_CHECKING:
    from nexo.config import Settings
    from nexo.core import ChatbotEngine
    from nexo.doctor import DoctorCheck, DoctorRunner

_LAZY_EXPORTS = {
    "ChatbotEngine": ("nexo.core", "ChatbotEngine"),
    "build_diagnostic_runtime": ("nexo.app_factory", "build_diagnostic_runtime"),
    "Settings": ("nexo.config", "Settings"),
    "ConversationScopeStore": ("nexo.conversation_scope", "ConversationScopeStore"),
    "CLI_CONVERSATION_ID": ("nexo.conversation_scope", "CLI_CONVERSATION_ID"),
    "DoctorCheck": ("nexo.doctor", "DoctorCheck"),
    "DoctorRunner": ("nexo.doctor", "DoctorRunner"),
    "prefetch_ollama_tags": ("nexo.doctor", "prefetch_ollama_tags"),
    "CLEAR_LICENSE_TOKEN": ("nexo.licensing", "CLEAR_LICENSE_TOKEN"),
    "default_license_service": ("nexo.licensing", "default_license_service"),
    "LlamaCppProvider": ("nexo.llm_providers.llamacpp_provider", "LlamaCppProvider"),
    "create_nexo_instructions": ("nexo.project_instructions", "create_nexo_instructions"),
    "instruction_priority_text": ("nexo.project_instructions", "instruction_priority_text"),
}


def __getattr__(name: str) -> Any:
    """Conserva exports legacy sin cargar el engine al pedir ayuda o version."""
    try:
        module_name, attribute = _LAZY_EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(name) from exc
    value = getattr(import_module(module_name), attribute)
    globals()[name] = value
    return value


def _cli_dependency(name: str) -> Any:
    # Respetar tambien las dependencias sustituidas por callers/tests.
    return globals()[name] if name in globals() else __getattr__(name)


CLI_VERSION = __version__
_RUN_USAGE = "Uso: nexo run [--daemon] [--tick-interval N] [--http-port N]"
_UI_USAGE = "Uso: nexo ui [--continue | --new | --conversation ID | --demo]"
_DOCTOR_USAGE = "Uso: nexo doctor [--json] [--strict]"
_PRODUCT_CHECK_USAGE = "Uso: nexo product-check [--json] [--strict] [--out DIR]"
_BETA_CHECK_USAGE = "Uso: nexo beta-check [--json] [--strict] [--out DIR]"
_DEMO_USAGE = "Uso: nexo demo [--json] [--out DIR] [--decision approve|reject]"
_SKILLS_USAGE = "Uso: nexo skills [list|info|verify|enable|disable|install|remove] [id|ruta] [--workspace DIR] [--sha256 HEX] [--json]"
_EXTRAS_USAGE = (
    "Uso: nexo extras [list|install|verify|remove|rollback] [id|ruta] [--workspace DIR] [--sha256 HEX] [--json]"
)
_UPDATE_USAGE = "Uso: nexo update [check|apply|rollback] --archive ZIP --manifest JSON [--install-root DIR]"
_UI_RETIRED_FLAGS: dict[str, str] = {
    "--resume": "El flag --resume fue retirado; usa --continue (ultima conversacion) o --conversation <id>.",
    "--session": "El flag --session fue retirado; usa --conversation <id>.",
    "--session-id": "El flag --session-id fue retirado; usa --conversation <id>.",
    "--classic": "La TUI clasica fue retirada; usa nexo ui o nexo exec.",
    "--no-tui": "El modo sin Textual fue retirado; usa nexo exec.",
    "--no-bridge": "El camino sin bridge fue retirado; usa nexo ui o nexo exec.",
}
_RUN_RETIRED_FLAGS: dict[str, str] = {
    "--classic": "La TUI clasica fue retirada; usa nexo ui o nexo exec.",
    "--no-tui": "El modo sin Textual fue retirado; usa nexo exec.",
    "--no-bridge": "El camino sin bridge fue retirado; usa nexo ui o nexo exec.",
    "--resume": "El flag --resume fue retirado; usa nexo ui --continue o nexo ui --conversation <id>.",
}
_CLI_COMMANDS = frozenset(
    {
        "doctor",
        "product-check",
        "beta-check",
        "demo",
        "init",
        "license",
        "repos",
        "skills",
        "extras",
        "update",
        "status",
        "run",
        "ui",
        "sessions",
        "approvals",
        "missions",
        "project",
        "bridge",
        "exec",
    }
)


def _create_cli_engine() -> ChatbotEngine:
    return _cli_dependency("ChatbotEngine").create_for_conversation(
        conversation_id=_cli_dependency("CLI_CONVERSATION_ID")
    )


def _prompt_choice(question: str, options: list[tuple[str, str]]) -> str:
    print(question)
    for key, label in options:
        print(f"[{key}] {label}")
    valid = {key for key, _ in options}
    while True:
        answer = input("> ").strip()
        if answer in valid:
            return answer
        print(paint("Opcion invalida. Intenta de nuevo.", current_theme().bad, enabled=_cli_color()))


def _cli_color(stream: Any = None) -> bool:
    """Color semantico CLI: TTY + sin NO_COLOR (y sin el legacy NEXO_NO_ANSI)."""
    if os.getenv("NEXO_NO_ANSI", "").strip():
        return False
    return colors_enabled(stream)


def _print_doctor_progress(check: DoctorCheck, *, color: bool | None = None) -> None:
    use_color = _cli_color(sys.stderr) if color is None else color
    theme = current_theme()
    marker_color = {"OK": theme.ok, "WARN": theme.warn, "FAIL": theme.bad}.get(check.status, theme.dim)
    marker = paint(f"[{check.status}]", marker_color, bold=True, enabled=use_color)
    print(f"  {marker} {check.name}", file=sys.stderr, flush=True)


def _build_doctor_runner(settings: Settings) -> DoctorRunner:
    # La sonda /api/tags (timeout de red si Ollama esta apagado) se lanza ya y se
    # solapa con la composicion del runtime; el runner consume su resultado.
    requests_get = _cli_dependency("prefetch_ollama_tags")(settings.ollama_base_url)
    try:
        conversation_scope = _cli_dependency("ConversationScopeStore")().get_or_create(
            _cli_dependency("CLI_CONVERSATION_ID")
        )
    except (OSError, ValueError):
        conversation_scope = None
    try:
        runtime = _cli_dependency("build_diagnostic_runtime")(settings)
    except Exception:
        workspace = Path(settings.workspace_path).resolve()
        return _cli_dependency("DoctorRunner")(
            workspace=workspace,
            data_dir=(workspace / settings.data_dir_name).resolve(),
            ollama_base_url=settings.ollama_base_url,
            ollama_model=settings.ollama_model,
            requests_get=requests_get,
            conversation_scope=conversation_scope,
        )
    profile = runtime.project_context.profile
    return _cli_dependency("DoctorRunner")(
        workspace=profile.root_path,
        data_dir=profile.data_dir,
        ollama_base_url=settings.ollama_base_url,
        ollama_model=settings.ollama_model,
        requests_get=requests_get,
        model_registry=runtime.model_registry,
        provider_registry=runtime.provider_registry,
        selection_snapshot=runtime.selection_snapshot,
        tool_registry=runtime.tool_registry,
        tool_evidence_ledger=runtime.tool_evidence_ledger,
        graph_snapshot=runtime.graph_snapshot,
        conversation_scope=conversation_scope,
    )


def _run_model_setup() -> int:
    engine = _cli_dependency("ChatbotEngine").create()
    manager = getattr(engine, "model_config_manager", None)
    if manager is None:
        print(paint("No pude inicializar el configurador de modelos.", current_theme().bad, enabled=_cli_color()))
        return 1

    choice = _prompt_choice(
        "Que motor quieres usar?",
        [
            ("1", "Automatico recomendado"),
            ("2", "Ollama"),
            ("3", "llama.cpp"),
            ("4", "OpenAI-compatible"),
        ],
    )
    if choice == "1":
        manager.update_selection(mode="auto")
        registry = manager.load_registry()
        engine._reload_model_registry(registry)
        print("Configuracion guardada en user_models.yaml.")
        print("Backend activo: automatico.")
        print("Ejecuta /doctor para validar.")
        return 0

    if choice == "2":
        manager.update_selection(mode="manual", default_backend="local_default")
        registry = manager.load_registry()
        engine._reload_model_registry(registry)
        print("Configuracion guardada en user_models.yaml.")
        print("Backend activo: local_default.")
        print("Ejecuta /doctor para validar.")
        return 0

    if choice == "3":
        server_choice = _prompt_choice(
            "Ya tienes llama.cpp server corriendo?",
            [
                ("1", "Si"),
                ("2", "No, quiero instrucciones"),
                ("3", "Detectar automaticamente"),
            ],
        )
        if server_choice == "2":
            print("Instrucciones:")
            print("- Inicia tu servidor llama.cpp manualmente, por ejemplo en http://127.0.0.1:8080")
            print("- Luego vuelve a ejecutar este setup o usa /model set backend local_cpp")
            return 0
        default_endpoint = "http://127.0.0.1:8080"
        endpoint = input(f"Endpoint [{default_endpoint}]: ").strip() or default_endpoint
        if server_choice == "3":
            health = _cli_dependency("LlamaCppProvider")(
                alias="local_cpp", model="probe", base_url=endpoint
            ).healthcheck()
            if health.available:
                print(f"Deteccion OK: llama.cpp responde en {endpoint}.")
            else:
                print(
                    "Deteccion incompleta: no hubo respuesta de llama.cpp. "
                    "Guardare la configuracion igual para que puedas validarla con /doctor."
                )
        profile_choice = _prompt_choice(
            "Perfil:",
            [
                ("1", "Bajo consumo"),
                ("2", "Balanceado"),
                ("3", "Maximo rendimiento"),
                ("4", "Personalizado"),
            ],
        )
        profile_map = {
            "1": "low_resource",
            "2": "balanced",
            "3": "performance",
            "4": "custom",
        }
        manager.update_profile(
            "local_cpp",
            {
                "enabled": True,
                "provider": "llamacpp",
                "base_url": endpoint,
                "performance_profile": profile_map[profile_choice],
            },
        )
        manager.update_selection(mode="manual", default_backend="local_cpp")
        registry = manager.load_registry()
        engine._reload_model_registry(registry)
        print("Configuracion guardada en user_models.yaml.")
        print("Backend activo: local_cpp.")
        print("Ejecuta /doctor para validar.")
        return 0

    from nexo.cloud_license_gate import cloud_profiles_block_reason

    block_reason = cloud_profiles_block_reason()
    if block_reason:
        print(f"No se configura el perfil cloud: cloud_profiles requiere licencia ({block_reason}).")
        return 1

    default_base_url = (
        input("Base URL OpenAI-compatible [https://api.openai.com/v1]: ").strip() or "https://api.openai.com/v1"
    )
    default_model = input("Modelo [gpt-4.1-mini]: ").strip() or "gpt-4.1-mini"
    manager.update_profile(
        "cloud_fallback",
        {
            "enabled": True,
            "provider": "openai_compatible",
            "base_url": default_base_url,
            "model": default_model,
        },
    )
    manager.update_selection(mode="manual", default_backend="cloud_fallback", allow_runtime_switching=True)
    registry = manager.load_registry()
    engine._reload_model_registry(registry)
    print("Configuracion guardada en user_models.yaml.")
    print("Backend activo: cloud_fallback.")
    print("Recuerda exportar la credencial requerida antes de usarlo.")
    print("Politica local-first: cloud_fallback seguira bloqueado hasta habilitar NEXO_ALLOW_CLOUD_FALLBACK=1.")
    print("Si quieres evitar confirmacion por turno, configura NEXO_ASK_BEFORE_CLOUD=0 conscientemente.")
    print("Ejecuta /doctor para validar.")
    return 0


def _validate_command_args(
    command: str,
    argv: list[str],
    *,
    switches: frozenset[str] = frozenset(),
    value_options: frozenset[str] = frozenset(),
) -> None:
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in switches:
            index += 1
            continue
        if arg in value_options:
            _required_option_value(argv, index, arg, allow_negative_number=False)
            index += 2
            continue
        matched_option = next((option for option in value_options if arg.startswith(f"{option}=")), "")
        if matched_option:
            if not arg.partition("=")[2]:
                raise ValueError(f"{matched_option} requiere un valor.")
            index += 1
            continue
        if arg.startswith("-"):
            raise ValueError(f"Opcion no reconocida para nexo {command}: {arg}.")
        raise ValueError(f"nexo {command} no acepta argumentos posicionales: {arg}.")


def _cli_usage_error(message: str, usage: str) -> NoReturn:
    print(paint(message, current_theme().bad, bold=True, enabled=_cli_color()))
    print(usage)
    raise SystemExit(2)


def _print_cli_help() -> None:
    """Ayuda general: color semantico solo con TTY (pipes y tests reciben plano)."""
    use_color = _cli_color()
    if not use_color:
        print(_cli_help_text())
        return
    theme = current_theme()
    in_commands = False
    for line in _cli_help_text().splitlines():
        if line.endswith(":"):
            in_commands = line == "Comandos:"
            print(paint(line, theme.accent, bold=True))
            continue
        if line == "Nexo CLI":
            print(paint(line, theme.accent, bold=True))
            continue
        if in_commands and line.startswith("  ") and not line.startswith("    "):
            token, _, rest = line.strip().partition(" ")
            if token.startswith("--"):
                print(line)
            else:
                print(f"  {paint(token, theme.accent)} {rest}".rstrip())
            continue
        print(line)


def _required_option_value(argv: list[str], index: int, option: str, *, allow_negative_number: bool) -> str:
    if index + 1 >= len(argv):
        raise ValueError(f"{option} requiere un valor.")
    value = argv[index + 1]
    if value.startswith("-") and not (allow_negative_number and value.lstrip("+-").isdigit()):
        raise ValueError(f"{option} requiere un valor, no una opcion: {value}.")
    return value


def _parse_int_option(option: str, value: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{option} debe ser un entero: {value}.") from None


def _parse_http_port(value: str) -> int:
    port = _parse_int_option("--http-port", value)
    if not 0 <= port <= 65535:
        raise ValueError(f"--http-port debe estar entre 0 y 65535; recibido {port}.")
    return port


def _parse_tick_interval(value: str) -> int:
    interval = _parse_int_option("--tick-interval", value)
    if interval <= 0:
        raise ValueError(f"--tick-interval debe ser mayor que 0; recibido {interval}.")
    return interval


def _parse_daemon_args(argv: list[str]) -> tuple[bool, int, int | None]:
    """Return (daemon_mode, tick_interval_seconds, http_port_or_None)."""
    daemon = "--daemon" in argv
    tick_interval = 30
    http_port: int | None = None
    tick_interval_explicit = False

    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--daemon":
            i += 1
            continue
        if arg == "--tick-interval":
            value = _required_option_value(argv, i, "--tick-interval", allow_negative_number=True)
            tick_interval = _parse_tick_interval(value)
            tick_interval_explicit = True
            i += 2
            continue
        if arg.startswith("--tick-interval="):
            value = arg.partition("=")[2]
            if not value:
                raise ValueError("--tick-interval requiere un valor.")
            tick_interval = _parse_tick_interval(value)
            tick_interval_explicit = True
            i += 1
            continue
        if arg == "--http-port":
            value = _required_option_value(argv, i, "--http-port", allow_negative_number=True)
            http_port = _parse_http_port(value)
            i += 2
            continue
        if arg.startswith("--http-port="):
            value = arg.partition("=")[2]
            if not value:
                raise ValueError("--http-port requiere un valor.")
            http_port = _parse_http_port(value)
            i += 1
            continue
        if arg in _RUN_RETIRED_FLAGS:
            raise ValueError(_RUN_RETIRED_FLAGS[arg])
        if arg.startswith("-"):
            raise ValueError(f"Opcion no reconocida para nexo run: {arg}.")
        raise ValueError(f"nexo run no acepta argumentos posicionales: {arg}.")

    if tick_interval_explicit and not daemon:
        raise ValueError("--tick-interval requiere --daemon; sin daemon el intervalo no tiene efecto.")

    return daemon, tick_interval, http_port


class _ActiveEngineProxy:
    """Delega en el engine ACTIVO del servidor HTTP, no en el inicial (A09).

    ``workspace/open`` sustituye el engine del servidor HTTP; el daemon, que se
    arranca antes, debe ticar siempre el vigente. Sin servidor HTTP (o sin
    propietario) delega en el engine inicial.
    """

    def __init__(self, initial: Any, http_server_getter: Callable[[], Any]) -> None:
        self._initial = initial
        self._http_server_getter = http_server_getter

    def _current(self) -> Any:
        owner = getattr(self._http_server_getter(), "nexo_engine_owner", None)
        engine = owner.engine if owner is not None else None
        return engine if engine is not None else self._initial

    def __getattr__(self, name: str) -> Any:
        return getattr(self._current(), name)


def _start_daemon_thread(
    engine: ChatbotEngine,
    interval: int,
    stop_event: threading.Event,
) -> threading.Thread:
    def _loop() -> None:
        while not stop_event.is_set():
            try:
                tick = getattr(engine, "background_tick", None)
                if callable(tick):
                    tick()
                else:
                    runtime = getattr(engine, "agent_runtime", None)
                    if runtime is not None and hasattr(runtime, "tick"):
                        runtime.tick()
            except Exception as exc:
                logger = getattr(engine, "activity_logger", None)
                message = f"Daemon tick fallo: {type(exc).__name__}: {exc}"
                if logger is not None and hasattr(logger, "warning"):
                    logger.warning(message)
                else:
                    try:
                        from nexo.redaction import redact_sensitive_text

                        message = redact_sensitive_text(message)
                    except Exception:
                        message = f"Daemon tick fallo: {type(exc).__name__}"
                    print(f"[daemon] {message}", file=sys.stderr)
            stop_event.wait(interval)

    thread = threading.Thread(target=_loop, daemon=True, name="nexo-daemon-tick")
    thread.start()
    return thread


def _cli_help_text() -> str:
    return "\n".join(
        [
            "Nexo CLI",
            "",
            "Uso:",
            "  nexo [comando] [opciones]",
            "  python -m nexo.cli [comando] [opciones]",
            "",
            "Comandos:",
            "  doctor [--json] [--strict]    Diagnostica entorno y backends.",
            "  product-check [--json] [--strict] [--out DIR]",
            "                                Gate reproducible de producto local-first.",
            "  beta-check [--json] [--strict] [--out DIR]",
            "                                Alias heredado de product-check.",
            "  demo [--json] [--out DIR] [--decision approve|reject]",
            "                                Demo end-to-end offline con fixture local.",
            "  init                          Crea NEXO.md si no existe.",
            "  license [status|activation|import|clear]",
            "                                Gestiona la licencia local-first.",
            "  repos [list|register <ruta>]",
            "                                Lista o registra repositorios activos.",
            "  skills [list|info|verify|enable|disable|install|remove] [id|ruta] [--workspace DIR] [--sha256 HEX] [--json]",
            "                                Catalogo y estado de Skills declarativas.",
            "  extras [list|install|verify|remove|rollback] [id|ruta] [--workspace DIR] [--sha256 HEX] [--json]",
            "                                Instala y verifica bundles opcionales.",
            "  update [check|apply|rollback] Verifica/aplica releases locales con checksum y rollback.",
            '  exec "<objetivo>" [--workspace DIR] [--mode MODO] [--effort NIVEL] [--permission P] [--conversation ID] [--timeout S] [--json]',
            "                                Un turno sin interaccion; salida 0 ok, 1 fallo, 2 aprobacion, 3 uso/entorno.",
            "  sessions <list|show|new|rename|archive|restore|delete> [--data-root DIR] [--json]",
            "                                Gestiona conversaciones sin interfaz (nexo.sessions/1).",
            "  approvals <list|show|approve|reject> [id] [--token-stdin] [--data-root DIR] [--json]",
            "                                Bandeja y decisiones humanas de aprobacion (nexo.approvals/1).",
            "  missions <list|show|report|resume|cancel> [id] [--data-root DIR] [--json]",
            "                                Catalogo, informes y control de misiones (nexo.missions/1).",
            "  project [export|import]       Exporta o importa configuracion portable de proyecto.",
            "  status [--json]               Muestra estado runtime (texto legible; --json para JSON).",
            "  run                           Cara terminal Textual; --daemon/--http-port alojan servicios sin entrada.",
            "  ui [--continue | --new | --conversation ID | --demo]",
            "                                Cara terminal unificada (Textual; extra [tui]).",
            "  bridge [--workspace RUTA] [--working-directory RUTA] [--data-root DIR] [--conversation-id ID]",
            "                                Sidecar stdio interno de Desktop (no interactivo).",
            "",
            "Opciones:",
            "  --daemon                      Activa tick de runtime en segundo plano.",
            "  --tick-interval <segundos>    Intervalo del daemon.",
            "  --http-port <puerto>          Sirve la API HTTP local.",
            "  --setup-model                 Asistente interactivo de modelos.",
            "  -h, --help                    Muestra esta ayuda.",
            "  -V, --version                 Muestra version.",
        ]
    )


def _cli_version_text() -> str:
    return f"nexo-agent {CLI_VERSION}"


def _cli_option_value(args: list[str], name: str) -> str:
    for index, item in enumerate(args):
        if item == name and index + 1 < len(args):
            return args[index + 1]
        prefix = f"{name}="
        if item.startswith(prefix):
            return item[len(prefix) :]
    return ""


def _cli_option_path(args: list[str], name: str) -> Path | None:
    value = _cli_option_value(args, name)
    return Path(value).resolve() if value else None


def _run_license_cli(args: list[str]) -> int:
    from nexo.commands.license_commands import license_usage, render_activation_request, render_license_status

    flags = {item for item in args if item.startswith("-")}
    positional = [item for item in args if not item.startswith("-")]
    action = positional[0].lower() if positional else "status"
    usage = license_usage().replace("/license", "nexo license")

    def usage_error(message: str) -> int:
        if "--json" in flags:
            print(json.dumps({"error": message}, ensure_ascii=False, indent=2))
        else:
            print(message)
        return 2

    unknown_flags = sorted(flags - {"--json"})
    if unknown_flags:
        return usage_error(f"Opcion no reconocida para nexo license: {unknown_flags[0]}. {usage}")
    max_positionals = {"status": 1, "activation": 1, "fingerprint": 1, "import": 2, "clear": 2}
    if action in max_positionals and len(positional) > max_positionals[action]:
        return usage_error(f"nexo license {action} recibio argumentos extra. {usage}")

    service = _cli_dependency("default_license_service")()
    try:
        if action == "status":
            payload = service.status().to_dict()
            if "--json" in flags:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(render_license_status(payload, color=_cli_color()))
            return 0
        if action in {"activation", "fingerprint"}:
            payload = service.activation_request()
            if "--json" in flags:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(render_activation_request(payload, color=_cli_color()))
            return 0
        if action == "import":
            if len(positional) < 2:
                message = "Uso: nexo license import <ruta-al-archivo-json> [--json]"
                if "--json" in flags:
                    print(json.dumps({"error": message}, ensure_ascii=False, indent=2))
                else:
                    print(message)
                return 2
            raw_license = Path(positional[1]).expanduser().read_text(encoding="utf-8")
            payload = service.import_license_text(raw_license).to_dict()
            if "--json" in flags:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print("Licencia importada.")
                print(render_license_status(payload, color=_cli_color()))
            return 0
        if action == "clear":
            token = positional[1] if len(positional) > 1 else ""
            payload = service.clear_license(token)
            if "--json" in flags:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print("Licencia local limpiada." if payload.get("cleared") else "No habia licencia local.")
            return 0
        message = usage
        if "--json" in flags:
            print(json.dumps({"error": message}, ensure_ascii=False, indent=2))
        else:
            print(message)
            print(f"Para limpiar: nexo license clear {_cli_dependency('CLEAR_LICENSE_TOKEN')}")
        return 2
    except FileNotFoundError as exc:
        message = f"No encontre el archivo de licencia: {exc.filename}"
    except OSError as exc:
        message = f"No pude leer/escribir la licencia: {exc}"
    except ValueError as exc:
        message = str(exc)
    if "--json" in flags:
        print(json.dumps({"error": message}, ensure_ascii=False, indent=2))
    else:
        print(paint(f"Licencia rechazada: {message}", current_theme().bad, bold=True, enabled=_cli_color()))
    return 1


def _run_skills_cli(args: list[str]) -> int:
    """Expose the same static, governed Skills catalog as the CLI and HTTP API."""
    from nexo.skills import SkillStateStore, discover_skill_catalog, load_skill

    flags = {item for item in args if item.startswith("-")}
    # Cada flag se valida por separado: antes un --workspace/--sha256 presente
    # hacia aceptar en silencio cualquier otra opcion desconocida.
    unknown_flags = sorted(item for item in flags if item.split("=", 1)[0] not in {"--json", "--workspace", "--sha256"})
    if unknown_flags:
        print(f"Opcion no reconocida para nexo skills: {unknown_flags[0]}. {_SKILLS_USAGE}")
        return 2
    workspace_value = _cli_option_value(args, "--workspace")
    workspace = (
        Path(workspace_value).expanduser().resolve()
        if workspace_value
        else Path(_cli_dependency("Settings")().workspace_path).resolve()
    )
    positional: list[str] = []
    index = 0
    while index < len(args):
        item = args[index]
        if item in {"--workspace", "--sha256"}:
            index += 2
            continue
        if item.startswith("--workspace=") or item.startswith("--sha256="):
            index += 1
            continue
        if not item.startswith("-"):
            positional.append(item)
        index += 1
    action = positional[0].lower() if positional else "list"
    skill_id = positional[1] if len(positional) > 1 else ""
    if action not in {"list", "info", "verify", "enable", "disable", "install", "remove"} or len(positional) > 2:
        print(_SKILLS_USAGE)
        return 2
    catalog = discover_skill_catalog(workspace)
    state_store = SkillStateStore(workspace)
    if action in {"info", "verify", "enable", "disable", "install", "remove"} and not skill_id:
        print(f"La accion {action} requiere un id de Skill. {_SKILLS_USAGE}")
        return 2
    try:
        if action == "install":
            from nexo.skills import SkillInstaller

            payload = SkillInstaller(workspace).install(
                Path(skill_id), expected_sha256=_cli_option_value(args, "--sha256")
            )
        elif action == "remove":
            from nexo.skills import SkillInstaller

            SkillInstaller(workspace).remove(skill_id)
            payload = {"id": skill_id, "removed": True}
        elif action in {"info", "verify"}:
            record = load_skill(workspace, skill_id)
            payload = record.to_dict(workspace=workspace)
        elif action in {"enable", "disable"}:
            load_skill(workspace, skill_id)
            enabled = action == "enable"
            state_store.set_enabled(skill_id, enabled)
            payload = {"id": skill_id, "enabled": enabled}
        else:
            entries = []
            for entry in catalog.get("entries", []) or []:
                item = dict(entry)
                item["enabled"] = state_store.enabled(
                    str(item.get("id", "")), source=str(item.get("source", "builtin"))
                )
                entries.append(item)
            payload = {**catalog, "entries": entries}
    except (KeyError, OSError, ValueError) as exc:
        payload = {"error": str(exc)}
        if "--json" not in flags:
            print(f"Operacion de Skills rechazada: {exc}")
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1
    if "--json" in flags:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif action == "list":
        print("Skills disponibles")
        for entry in payload.get("entries", []) or []:
            print(
                f"- {entry.get('id', '')} {entry.get('version', '')} "
                f"[{entry.get('status', 'unknown')}; {'enabled' if entry.get('enabled') else 'disabled'}] "
                f"{entry.get('description', '')}"
            )
    elif action == "info":
        print(f"{payload.get('name', '')} ({payload.get('id', '')}) {payload.get('version', '')}")
        print(f"- origen: {payload.get('source', '')}")
        print(f"- digest: {payload.get('digest_sha256', '')}")
        print(f"- tools: {', '.join(payload.get('tools', []) or []) or 'ninguna'}")
    elif action == "verify":
        print(f"Skill verificada: {payload.get('id', skill_id)} ({payload.get('digest_sha256', '')})")
    elif action == "install":
        print(f"Skill instalada y verificada: {payload.get('id', skill_id)} ({payload.get('digest_sha256', '')})")
    elif action == "remove":
        print(f"Skill de workspace eliminada: {skill_id}.")
    else:
        print(f"Skill {skill_id} {'habilitada' if action == 'enable' else 'deshabilitada'}.")
    return 0


def _run_extras_cli(args: list[str]) -> int:
    """Manage optional bundles without importing or executing their payloads."""
    from nexo.extras import ExtraManager

    flags = {item for item in args if item.startswith("-")}
    allowed = {"--json", "--workspace", "--sha256"}
    unknown = [item for item in flags if item.split("=", 1)[0] not in allowed]
    if unknown:
        print(f"Opcion no reconocida para nexo extras: {unknown[0]}. {_EXTRAS_USAGE}")
        return 2
    workspace_value = _cli_option_value(args, "--workspace")
    workspace = (
        Path(workspace_value).expanduser().resolve()
        if workspace_value
        else Path(_cli_dependency("Settings")().workspace_path).resolve()
    )
    positional: list[str] = []
    index = 0
    while index < len(args):
        item = args[index]
        if item in {"--workspace", "--sha256"}:
            index += 2
            continue
        if item.startswith("--workspace=") or item.startswith("--sha256="):
            index += 1
            continue
        if not item.startswith("-"):
            positional.append(item)
        index += 1
    action = positional[0].lower() if positional else "list"
    value = positional[1] if len(positional) > 1 else ""
    if action not in {"list", "install", "verify", "remove", "rollback"} or len(positional) > 2:
        print(_EXTRAS_USAGE)
        return 2
    if action != "list" and not value:
        print(f"La accion {action} requiere un id o ruta. {_EXTRAS_USAGE}")
        return 2
    manager = ExtraManager(workspace)
    try:
        if action == "install":
            record = manager.install(Path(value), expected_sha256=_cli_option_value(args, "--sha256"))
            payload: dict[str, object] = {"status": "installed", **record.to_dict(workspace=workspace)}
        elif action == "verify":
            record = manager.verify(value)
            payload = {**record.to_dict(workspace=workspace), "status": "verified"}
        elif action in {"remove", "rollback"}:
            if action == "rollback":
                manager.rollback(value)
            else:
                manager.remove(value)
            payload = {"id": value, "status": "rolled_back" if action == "rollback" else "removed"}
        else:
            payload = {
                "schema": "nexo.extra_catalog",
                "entries": [record.to_dict(workspace=workspace) for record in manager.list_installed()],
            }
    except (FileExistsError, KeyError, OSError, ValueError) as exc:
        if "--json" in flags:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"Operacion de extras rechazada: {exc}")
        return 1
    if "--json" in flags:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif action == "list":
        print("Extras instalados")
        entries = payload.get("entries", [])
        if not isinstance(entries, list) or not entries:
            entries = []
            print("- Ningun extra instalado.")
        for entry in entries:
            print(
                f"- {entry.get('id', '')} {entry.get('version', '')} [{entry.get('status', '')}] {entry.get('description', '')}"
            )
    elif action == "install":
        print(f"Extra instalado y verificado: {payload.get('id', value)} ({payload.get('archive_sha256', '')}).")
    elif action == "verify":
        print(f"Extra verificado: {payload.get('id', value)} ({payload.get('tree_sha256', '')}).")
    else:
        print(f"Extra {'revertido' if action == 'rollback' else 'eliminado'}: {value}.")
    return 0


def _run_update_cli(args: list[str]) -> int:
    from nexo.updater import ReleaseUpdater

    allowed_flags = {"--archive", "--manifest", "--install-root", "--allow-unsigned", "--json"}
    unknown = [
        item
        for item in args
        if item.startswith("-") and not item.startswith(tuple(f"{flag}=" for flag in allowed_flags))
    ]
    unknown = [item for item in unknown if item not in allowed_flags]
    if unknown:
        print(f"Opcion no reconocida para nexo update: {unknown[0]}. {_UPDATE_USAGE}")
        return 2
    positional: list[str] = []
    index = 0
    option_names = {"--archive", "--manifest", "--install-root"}
    while index < len(args):
        item = args[index]
        if item in option_names:
            if index + 1 >= len(args) or args[index + 1].startswith("-"):
                print(f"{item} requiere un valor. {_UPDATE_USAGE}")
                return 2
            index += 2
            continue
        if any(item.startswith(f"{flag}=") for flag in option_names):
            if not item.partition("=")[2]:
                print(f"{item.partition('=')[0]} requiere un valor. {_UPDATE_USAGE}")
                return 2
            index += 1
            continue
        if not item.startswith("-"):
            positional.append(item)
        index += 1
    action = positional[0].lower() if positional else "check"
    if action not in {"check", "apply", "rollback"} or len(positional) > 2:
        print(_UPDATE_USAGE)
        return 2
    archive_value = _cli_option_value(args, "--archive")
    manifest_value = _cli_option_value(args, "--manifest")
    install_value = _cli_option_value(args, "--install-root")
    if action != "rollback" and (not archive_value or not manifest_value):
        print(f"check/apply requieren --archive y --manifest. {_UPDATE_USAGE}")
        return 2
    install_root = Path(install_value).expanduser().resolve() if install_value else Path.cwd().resolve()
    updater = ReleaseUpdater(install_root, current_version=CLI_VERSION)
    try:
        if action == "rollback":
            if len(positional) < 2 or not positional[1]:
                print(f"rollback requiere la version objetivo. {_UPDATE_USAGE}")
                return 2
            updater.rollback(positional[1])
            payload: dict[str, object] = {"status": "rolled_back", "version": positional[1]}
        else:
            check = updater.inspect(Path(archive_value), Path(manifest_value))
            payload = check.to_dict()
            if action == "apply":
                allow_unsigned = (
                    "--allow-unsigned" in args
                    and os.environ.get("NEXO_EXPERIMENTAL_UNSIGNED_UPDATES", "0").strip() == "1"
                )
                updater.apply(
                    Path(archive_value),
                    Path(manifest_value),
                    allow_unsigned_experimental=allow_unsigned,
                )
                payload["status"] = "applied"
            else:
                payload["status"] = "verified"
    except (KeyError, OSError, ValueError) as exc:
        if "--json" in args:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"Update rechazado: {exc}")
        return 1
    if "--json" in args:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Update {payload.get('status', 'ok')}: {payload.get('version', '')}")
    return 0


def _ui_help_text() -> str:
    return "\n".join(
        [
            _UI_USAGE,
            "",
            "Abre la cara terminal unificada (Textual; extra [tui]).",
            "",
            "Opciones (mutuamente excluyentes):",
            "  --continue                  Reabre la ultima conversacion activa en el chat.",
            "  --new                       Crea una conversacion nueva al arrancar.",
            "  --conversation ID           Abre una conversacion especifica al arrancar.",
            "  --demo                      Activa el modo sintetico aislado (NEXO_TUI_DEMO=1).",
            "  -h, --help                  Muestra esta ayuda.",
            "",
            "Codigos de salida: 0 al cerrar la TUI, 2 error de uso o sin TTY/[tui].",
        ]
    )


def _resolve_continue_conversation_id() -> str:
    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_scope import ConversationScopeStore
    from nexo.platform_paths import default_nexo_data_dir
    from nexo.terminal.lifecycle import TerminalLifecycleAdapter

    data_root = default_nexo_data_dir().expanduser().resolve()
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    adapter = TerminalLifecycleAdapter(catalog, data_root / "terminal")
    active = adapter.get_active_conversation_id()
    if active:
        return active
    rows = catalog.list(include_archived=False)
    if rows:
        return max(rows, key=lambda row: row.updated_at).conversation_id
    _cli_usage_error("No hay conversaciones previas para continuar. Usa 'nexo ui --new'.", _UI_USAGE)


def _run_ui_cli(args: list[str]) -> int:
    if any(item in {"-h", "--help"} for item in args):
        print(_ui_help_text())
        return 0
    for item in args:
        flag = item.split("=", 1)[0]
        if flag in _UI_RETIRED_FLAGS:
            _cli_usage_error(_UI_RETIRED_FLAGS[flag], _UI_USAGE)
    try:
        _validate_command_args(
            "ui",
            args,
            switches=frozenset({"--continue", "--new", "--demo"}),
            value_options=frozenset({"--conversation"}),
        )
    except ValueError as exc:
        _cli_usage_error(str(exc), _UI_USAGE)

    use_continue = "--continue" in args
    use_new = "--new" in args
    use_demo = "--demo" in args
    conversation_values: list[str] = []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--conversation":
            conversation_values.append(args[index + 1])
            index += 2
            continue
        if item.startswith("--conversation="):
            conversation_values.append(item.partition("=")[2])
        index += 1
    if len(conversation_values) > 1:
        _cli_usage_error("--conversation solo puede indicarse una vez.", _UI_USAGE)
    modes_selected = sum((use_continue, use_new, bool(conversation_values), use_demo))
    if modes_selected > 1:
        _cli_usage_error(
            "Las opciones --continue, --new, --conversation y --demo son mutuamente excluyentes.",
            _UI_USAGE,
        )

    from nexo.terminal_face import run_terminal_face

    if use_demo:
        previous = os.environ.get("NEXO_TUI_DEMO")
        os.environ["NEXO_TUI_DEMO"] = "1"
        try:
            return run_terminal_face()
        finally:
            if previous is None:
                os.environ.pop("NEXO_TUI_DEMO", None)
            else:
                os.environ["NEXO_TUI_DEMO"] = previous
    if use_new:
        return run_terminal_face(new=True)
    if conversation_values:
        from nexo.conversation_scope import validate_conversation_id

        try:
            conv_id = validate_conversation_id(conversation_values[0])
        except ValueError as exc:
            _cli_usage_error(str(exc), _UI_USAGE)
        return run_terminal_face(conversation=conv_id)
    if use_continue:
        return run_terminal_face(conversation=_resolve_continue_conversation_id())
    return run_terminal_face()


def main(argv: list[str] | None = None) -> None:
    # UTF-8 en stdout/stderr aunque vayan a un pipe o a un archivo: en Windows el
    # default es la pagina ANSI y las salidas --json dejarian de ser UTF-8.
    force_utf8(sys.stdout)
    force_utf8(sys.stderr)
    argv = list(sys.argv[1:] if argv is None else argv)
    daemon_args: tuple[bool, int, int | None] | None = None
    if argv and argv[0] in {"-h", "--help", "help"}:
        if len(argv) > 1:
            _cli_usage_error("La ayuda general no acepta argumentos adicionales.", "Uso: nexo --help")
        _print_cli_help()
        raise SystemExit(0)
    if argv and argv[0] in {"-V", "--version", "version"}:
        if len(argv) > 1:
            _cli_usage_error("La version no acepta argumentos adicionales.", "Uso: nexo --version")
        print(paint(_cli_version_text(), current_theme().accent, bold=True, enabled=_cli_color()))
        raise SystemExit(0)
    if "--setup-model" in argv and argv != ["--setup-model"]:
        _cli_usage_error("--setup-model no se combina con otros comandos u opciones.", "Uso: nexo --setup-model")
    if "--setup-model" in argv:
        raise SystemExit(_run_model_setup())
    if argv and not argv[0].startswith("-") and argv[0] not in _CLI_COMMANDS:
        _cli_usage_error(f"Comando desconocido: {argv[0]}.", "Usa 'nexo --help' para ver los comandos disponibles.")
    if argv and argv[0] in _CLI_COMMANDS:
        command = argv[0]
        if command == "doctor":
            try:
                _validate_command_args(command, argv[1:], switches=frozenset({"--json", "--strict"}))
            except ValueError as exc:
                _cli_usage_error(str(exc), _DOCTOR_USAGE)
            flags = set(argv[1:])
            # Progreso inmediato por stderr (stdout queda limpio para --json):
            # construir el runtime de diagnostico y algunos checks tardan.
            print(
                paint(
                    "nexo doctor: preparando diagnostico...",
                    current_theme().dim,
                    enabled=_cli_color(sys.stderr),
                ),
                file=sys.stderr,
                flush=True,
            )
            settings = _cli_dependency("Settings")()
            report = _build_doctor_runner(settings).run(on_check=_print_doctor_progress)
            if "--json" in flags:
                print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(report.render(color=_cli_color()))
            raise SystemExit(report.exit_code_for(strict="--strict" in flags))
        if command in {"product-check", "beta-check"}:
            from nexo.beta_readiness import nexo_distribution_root, run_beta_check, run_product_check

            usage = _PRODUCT_CHECK_USAGE if command == "product-check" else _BETA_CHECK_USAGE
            try:
                _validate_command_args(
                    command,
                    argv[1:],
                    switches=frozenset({"--json", "--strict"}),
                    value_options=frozenset({"--out"}),
                )
            except ValueError as exc:
                _cli_usage_error(str(exc), usage)
            flags = set(argv[1:])
            settings = _cli_dependency("Settings")()
            workspace_root = Path(settings.workspace_path).resolve()
            distribution_root = nexo_distribution_root().resolve()
            out_dir = _cli_option_path(argv[1:], "--out")
            doctor_report = _build_doctor_runner(settings).run()
            runner = run_product_check if command == "product-check" else run_beta_check
            strict = "--strict" in flags or command == "product-check"
            report = runner(
                project_root=workspace_root,
                data_dir=(workspace_root / settings.data_dir_name).resolve(),
                out_dir=out_dir,
                doctor_report=doctor_report,
                nexo_root=distribution_root,
                strict_exit_code=strict,
            )
            if "--json" in flags:
                print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(report.render_markdown())
            raise SystemExit(report.exit_code_for(strict=strict))
        if command == "demo":
            from nexo.beta_readiness import run_demo

            try:
                _validate_command_args(
                    command,
                    argv[1:],
                    switches=frozenset({"--json"}),
                    value_options=frozenset({"--out", "--decision"}),
                )
            except ValueError as exc:
                _cli_usage_error(str(exc), _DEMO_USAGE)
            flags = set(argv[1:])
            settings = _cli_dependency("Settings")()
            out_dir = _cli_option_path(argv[1:], "--out")
            decision = _cli_option_value(argv[1:], "--decision") or "approve"
            try:
                report = run_demo(project_root=Path(settings.workspace_path), out_dir=out_dir, decision=decision)
            except ValueError as exc:
                message = f"{exc}. {_DEMO_USAGE}"
                if "--json" in flags:
                    print(json.dumps({"error": message}, ensure_ascii=False, indent=2))
                else:
                    print(message)
                raise SystemExit(2) from None
            if "--json" in flags:
                print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(report.render_markdown())
            # El exit code refleja que el FLUJO demo ejecuto, no la decision:
            # --decision reject es una demostracion exitosa del camino de
            # rechazo (job cancelled, fixture intacto) y tambien sale 0. Para
            # asertar la rama en CI usa --json (.decision / .payload.job.status);
            # un fallo real del flujo levanta excepcion y sale distinto de 0.
            raise SystemExit(0)
        if command == "init":
            if len(argv) > 1:
                _cli_usage_error(f"nexo init no acepta argumentos: {' '.join(argv[1:])}.", "Uso: nexo init")
            settings = _cli_dependency("Settings")()
            try:
                target = _cli_dependency("create_nexo_instructions")(Path(settings.workspace_path))
            except FileExistsError as exc:
                print(exc)
                print(f"Prioridad de instrucciones: {_cli_dependency('instruction_priority_text')()}")
                raise SystemExit(1) from None
            print(f"NEXO.md creado: {target}")
            print(f"Prioridad de instrucciones: {_cli_dependency('instruction_priority_text')()}")
            raise SystemExit(0)
        if command == "license":
            raise SystemExit(_run_license_cli(argv[1:]))
        if command == "skills":
            raise SystemExit(_run_skills_cli(argv[1:]))
        if command == "extras":
            raise SystemExit(_run_extras_cli(argv[1:]))
        if command == "update":
            raise SystemExit(_run_update_cli(argv[1:]))
        if command == "status":
            if argv[1:] and argv[1:] != ["--json"]:
                _cli_usage_error(
                    f"nexo status solo acepta --json: {' '.join(argv[1:])}.",
                    "Uso: nexo status [--json]",
                )
            # NX-21: status es solo-consulta; no reconcilia ni muta jobs. Consulta la
            # conversacion que usan run/ui (cli-default) y dice cual es (NEXO-sv7.4).
            as_json = "--json" in argv[1:]
            payload, model_runtime = read_status(include_model=not as_json)
            # Pista (no URL garantizada): el server puede no estar activo o usar
            # otro puerto (--http-port). Ver NEXO-AUDIT-025.
            payload.setdefault("dashboard_url_hint", "http://127.0.0.1:7654/dashboard")
            payload.setdefault("dashboard_url_hint_status", "unverified")
            payload.setdefault(
                "dashboard_url_hint_note",
                "El dashboard requiere iniciar Nexo con --http-port 7654; el puerto no se sondea desde status.",
            )
            if as_json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(
                    render_status_text(
                        payload,
                        model_runtime=model_runtime,
                        color=_cli_color(),
                    )
                )
            raise SystemExit(0)
        if command == "repos":
            if not argv[1:]:
                _cli_usage_error("nexo repos requiere 'list' o 'register <path>'.", "Uso: nexo repos [list|register]")
            sub = argv[1]
            from nexo.active_repos import default_active_repo_registry

            registry = default_active_repo_registry()
            if sub == "list":
                repos = registry.active_repos()
                print(f"Repositorios activos ({len(repos)}):")
                for r in repos:
                    print(f"  - {r}")
                raise SystemExit(0)
            elif sub == "register":
                if len(argv) < 3:
                    _cli_usage_error("nexo repos register requiere una ruta.", "Uso: nexo repos register <path>")
                ok, msg = registry.register(argv[2])
                print(msg)
                raise SystemExit(0 if ok else 1)
            else:
                _cli_usage_error(f"Comando '{sub}' desconocido.", "Uso: nexo repos [list|register]")
        if command == "ui":
            raise SystemExit(_run_ui_cli(argv[1:]))
        if command == "sessions":
            from nexo.cli_sessions import run_sessions_cli

            raise SystemExit(run_sessions_cli(argv[1:]))
        if command == "approvals":
            from nexo.cli_approvals import run_approvals_cli

            raise SystemExit(run_approvals_cli(argv[1:]))
        if command == "missions":
            from nexo.cli_missions import run_missions_cli

            raise SystemExit(run_missions_cli(argv[1:]))
        if command == "project":
            from nexo.project_portability import run_project_cli

            raise SystemExit(run_project_cli(argv[1:]))
        if command == "exec":
            # Un turno sin interaccion con salida estable (JSON nexo.exec/1); ver nexo/cli_exec.py.
            from nexo.cli_exec import run_exec_cli

            raise SystemExit(run_exec_cli(argv[1:]))
        if command == "bridge":
            # Sidecar stdio (NDJSON) de la app de escritorio. Construye el engine
            # y sirve el protocolo por stdout; ver nexo/bridge/__init__.py.
            from nexo.bridge import run_stdio_bridge

            raise SystemExit(run_stdio_bridge(argv[1:]))
        # Los flags de run pasan al parser de daemon/HTTP.
        argv = argv[1:]
        try:
            daemon_args = _parse_daemon_args(argv)
        except ValueError as exc:
            print(exc)
            print(_RUN_USAGE)
            raise SystemExit(2) from None
    if daemon_args is None:
        try:
            daemon_args = _parse_daemon_args(argv)
        except ValueError as exc:
            print(exc)
            print(_RUN_USAGE)
            raise SystemExit(2) from None
    daemon, tick_interval, http_port = daemon_args

    if _should_run_headless(daemon, http_port):
        _run_service_host(daemon, tick_interval, http_port)
        return

    # El engine se crea en segundo plano dentro de Textual (primer frame inmediato).
    if sys.stdout.isatty() and sys.stdin.isatty():
        from nexo.terminal_face import run_terminal_face, should_auto_launch_terminal_face

        if should_auto_launch_terminal_face():
            raise SystemExit(run_terminal_face())

    print(
        "nexo run necesita una terminal interactiva con el extra [tui] (textual): "
        "instala nexo[tui]; para conversar usa nexo ui; "
        "para un turno sin interfaz usa nexo exec.",
        file=sys.stderr,
    )
    raise SystemExit(2)


def _run_service_host(daemon: bool, tick_interval: int, http_port: int | None) -> None:
    """Aloja daemon/HTTP sin leer entrada y cierra sus recursos al terminar."""
    engine = _create_cli_engine()
    stop_event = threading.Event()
    http_server = None

    try:
        # El grafo sigue construyendose en background para el daemon y la API.
        code_graph = getattr(engine, "code_graph", None)
        if code_graph is not None:
            code_graph.ensure_build_started()
        if daemon:
            _start_daemon_thread(
                cast("ChatbotEngine", _ActiveEngineProxy(engine, lambda: http_server)),
                tick_interval,
                stop_event,
            )
            settings = engine.settings
            print(f"{settings.bot_name}: Modo daemon activo (tick cada {tick_interval}s).")

        if http_port is not None:
            import os

            from nexo.http_server import generate_ephemeral_token, start_server

            settings = engine.settings
            # Seguro por defecto: sin NEXO_HTTP_TOKEN generamos un token efimero para
            # que la API local no quede abierta a cualquier proceso del equipo.
            env_token = os.getenv("NEXO_HTTP_TOKEN", "").strip()
            session_token = "" if env_token else generate_ephemeral_token()
            try:
                http_server = start_server(
                    engine.agent_runtime,
                    port=http_port,
                    engine=engine,
                    auth_token=session_token,
                )
            except OSError as exc:
                # WinError 10048 / EADDRINUSE: escenario operativo comun (instancia
                # previa viva u otro proceso en el puerto); merece error accionable,
                # no un traceback crudo.
                print(
                    f"{settings.bot_name}: no se pudo abrir el puerto {http_port} "
                    f"({exc}). Usa --http-port <otro puerto> o deten la instancia "
                    "previa de Nexo que lo este ocupando.",
                    file=sys.stderr,
                )
                raise SystemExit(2) from None
            server_address = getattr(http_server, "server_address", None)
            bound_port = (
                int(server_address[1]) if isinstance(server_address, tuple) and len(server_address) > 1 else http_port
            )
            print(f"{settings.bot_name}: HTTP API escuchando en 127.0.0.1:{bound_port}.")
            # UX: la Console web es la mejor superficie operativa; anunciarla en el
            # arranque para que no quede indescubrible (antes solo se imprimia la API).
            print(
                f"{settings.bot_name}: Console web en http://127.0.0.1:{bound_port}/console "
                "(dashboard read-only en /dashboard)."
            )
            if env_token:
                print(f"{settings.bot_name}: autenticacion HTTP via NEXO_HTTP_TOKEN.")
            else:
                print(
                    f"{settings.bot_name}: token de sesion HTTP (cabecera "
                    f"'Authorization: Bearer <token>' o 'X-Nexo-Token'):\n  {session_token}\n"
                    "  Exporta NEXO_HTTP_TOKEN para fijar uno estable."
                )

        print(f"{engine.settings.bot_name}: para conversar usa nexo ui en otra terminal.")
        _run_headless_wait(stop_event, engine.settings.bot_name)
    finally:
        stop_event.set()
        # NX-05: apagado fail-closed de procesos de fondo (/proc) para no dejar
        # dev servers/watchers huerfanos tras el cierre del runtime.
        try:
            from nexo.commands.proc_commands import stop_all_managers

            stopped = stop_all_managers()
            if stopped:
                print(f"Procesos de fondo detenidos: {stopped}")
        except Exception:  # noqa: BLE001 - el apagado nunca debe romper por esto
            pass
        if http_server is not None:
            _stop_http_server(http_server)
        close = getattr(engine, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - no ocultar el motivo original del cierre
                print("No se pudieron cerrar todas las conexiones MCP.", file=sys.stderr)


def _stop_http_server(server: Any) -> None:
    """Detiene el servidor HTTP y libera socket y tick worker (shutdown + server_close)."""
    try:
        server.shutdown()
    finally:
        server.server_close()


def _should_run_headless(daemon: bool, http_port: int | None) -> bool:
    """Daemon y HTTP siempre se alojan sin entrada, incluso con TTY."""
    return daemon or http_port is not None


def _run_headless_wait(stop_event: threading.Event, bot_name: str) -> None:
    """Mantiene vivo el proceso sin REPL hasta Ctrl+C/SIGTERM o stop_event."""
    import signal

    def _request_stop(signum: int, frame: object) -> None:
        del signum, frame
        stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _request_stop)
        except (ValueError, OSError, RuntimeError):
            # Fuera del main thread no se pueden registrar handlers; Ctrl+C
            # sigue funcionando via KeyboardInterrupt.
            continue
    print(f"{bot_name}: modo headless activo (sin REPL). Detener con Ctrl+C o SIGTERM.")
    while not stop_event.is_set():
        stop_event.wait(1.0)


if __name__ == "__main__":
    main()
