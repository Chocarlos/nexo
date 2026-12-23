"""Comando de usuario `/thread` para listar, crear, enviar e inspeccionar hilos (P8)."""

from __future__ import annotations

import shlex

from nexo.commands.base import CommandContext, CommandResult
from nexo.conversation_bus import ConversationBusError, current_intercom_binding
from nexo.redaction import redact_sensitive_text


def thread_help() -> str:
    return (
        "Malla entre conversaciones (/thread):\n"
        "- /thread list\n"
        "- /thread spawn [--model ID] [--effort NIVEL] [--mode MODO] [--title TITULO] <objetivo>\n"
        "- /thread send <thread_id> [--model ID] [--effort NIVEL] [--run] <mensaje>\n"
        "- /thread inbox [thread_id]"
    )


def _thread_args(tokens: list[str], options: dict[str, str], toggle: str = "") -> tuple[str, dict[str, str], bool]:
    fields: dict[str, str] = {}
    remaining = iter(tokens)
    enabled = False
    for token in remaining:
        if token == "--":
            return " ".join(remaining), fields, enabled
        if not token.startswith("--"):
            return " ".join((token, *remaining)), fields, enabled
        if toggle and token == toggle:
            enabled = True
            continue
        field = options.get(token)
        value = next(remaining, "") if field else ""
        if field is None or not value or value.startswith("--") or field in fields:
            raise ConversationBusError(f"Opcion invalida para /thread: {token}", code="invalid_thread_command")
        fields[field] = value
    return "", fields, enabled


def handle_thread_command(user_input: str, context: CommandContext) -> CommandResult:
    try:
        tokens = shlex.split(user_input.strip())
    except ValueError as exc:
        return CommandResult(handled=True, user_message=f"Argumentos invalidos para /thread: {exc}")

    if len(tokens) == 1 or tokens[1].lower() in {"help", "-h", "--help"}:
        return CommandResult(handled=True, user_message=thread_help())

    registry = context.tool_registry
    binding = current_intercom_binding(registry)
    if binding is None or registry is None:
        return CommandResult(
            handled=True,
            user_message="El bus entre conversaciones solo esta disponible cuando el runtime/bridge esta activo.",
        )

    action = tokens[1].lower()
    try:
        if action == "list":
            if binding.list_fn is None:
                return CommandResult(handled=True, user_message="Listado de hilos no disponible.")
            data = binding.list_fn()
            threads = data.get("threads", [])
            if not threads:
                return CommandResult(handled=True, user_message="No hay hilos vinculados en este proyecto.")
            lines = [f"Hilos vinculados ({len(threads)}):"]
            for row in threads:
                lines.append(
                    f"- {row.get('thread_id', '')} [{row.get('runtime_status', row.get('status', ''))}] "
                    f"{row.get('title', '')} | modelo={row.get('model_target_id', 'auto')} "
                    f"esfuerzo={row.get('reasoning_effort', '')} bandeja={row.get('unread_inbox_count', 0)}"
                )
            return CommandResult(handled=True, user_message="\n".join(lines))

        if action == "spawn":
            if binding.spawn_fn is None:
                return CommandResult(handled=True, user_message="Creacion de hilos no disponible.")
            objective, options, _ = _thread_args(
                tokens[2:],
                {
                    "--model": "model_target_id",
                    "--effort": "reasoning_effort",
                    "--mode": "mission_mode",
                    "--title": "title",
                },
            )
            if not objective.strip():
                return CommandResult(handled=True, user_message="Uso: /thread spawn [opciones] <objetivo>")
            options.setdefault("title", objective[:80])
            outcome = registry.execute("thread_spawn", _source="command_context", objective=objective, **options)
            if outcome.status != "ok":
                return CommandResult(handled=True, user_message=outcome.output)
            res = outcome.artifacts
            link = res.get("link", {})
            dispatch = res.get("dispatch", {})
            return CommandResult(
                handled=True,
                user_message=f"Hilo secundario creado: {link.get('thread_id', '')} (estado={dispatch.get('status', 'created')})",
            )

        if action == "send":
            if len(tokens) < 4:
                return CommandResult(handled=True, user_message="Uso: /thread send <thread_id> <mensaje>")
            if binding.send_fn is None:
                return CommandResult(handled=True, user_message="Envio intercom no disponible.")
            target_id = tokens[2].strip()
            message, options, run = _thread_args(
                tokens[3:], {"--model": "model_target_id", "--effort": "reasoning_effort"}, "--run"
            )
            if not message.strip():
                return CommandResult(handled=True, user_message="Uso: /thread send <thread_id> [opciones] <mensaje>")
            synchronous = not run and not options
            outcome = registry.execute(
                "thread_send",
                _source="command_context",
                target_thread_id=target_id,
                objective=message,
                wait=synchronous,
                trigger_turn=run or synchronous,
                **options,
            )
            if outcome.status != "ok":
                return CommandResult(handled=True, user_message=outcome.output)
            res = outcome.artifacts
            reply = redact_sensitive_text(str(res.get("reply", "")), 1200)
            status = res.get("status", "delivered_to_inbox")
            text = f"Encargo para {target_id}: {status}."
            if reply:
                text = f"{text}\nRespuesta de {target_id}: {reply}"
            return CommandResult(handled=True, user_message=text)

        if action == "inbox":
            if binding.read_fn is None:
                return CommandResult(handled=True, user_message="Lectura de bandeja no disponible.")
            target_id = tokens[2].strip() if len(tokens) > 2 else ""
            res = binding.read_fn(thread_id=target_id)
            msgs = res.get("messages", [])
            if not msgs:
                return CommandResult(handled=True, user_message=f"Bandeja vacia para {res.get('thread_id', '')}.")
            lines = [f"Bandeja de {res.get('thread_id', '')} ({len(msgs)}):"]
            for item in msgs[:15]:
                payload = item.get("payload", {})
                preview = redact_sensitive_text(payload.get("rendered_message") or payload.get("text") or "", 300)
                lines.append(f"- [{item.get('kind', '')}] de {item.get('source_thread_id', '')}: {preview}")
            return CommandResult(handled=True, user_message="\n".join(lines))

        return CommandResult(handled=True, user_message=thread_help())
    except ConversationBusError as exc:
        return CommandResult(handled=True, user_message=f"Bloqueado en /thread: {redact_sensitive_text(str(exc), 300)}")
    except Exception as exc:  # noqa: BLE001
        return CommandResult(handled=True, user_message=f"Error en /thread: {redact_sensitive_text(str(exc), 300)}")
