from __future__ import annotations

from math import ceil

from nexo.contracts import ReasoningEffort
from nexo.models import ModelProfile


def enforce_prompt_budget(
    messages: list[dict[str, str]],
    model_profile: ModelProfile,
    reasoning_effort: ReasoningEffort,
    *,
    max_total_prompt_tokens: int,
) -> tuple[list[dict[str, str]], int, int, int]:
    budgeted = [dict(message) for message in messages]
    budget_reasoning_tokens = model_profile.reasoning_budget_tokens(reasoning_effort)
    budget_output_tokens = model_profile.output_budget_tokens()
    limit = available_input_budget(
        model_profile,
        budget_reasoning_tokens=budget_reasoning_tokens,
        budget_output_tokens=budget_output_tokens,
        max_total_prompt_tokens=max_total_prompt_tokens,
    )
    while approx_message_tokens(budgeted) > limit:
        if trim_prefixed_message(budgeted, "Contexto tecnico activo:"):
            continue
        if trim_prefixed_message(budgeted, "Resumen acumulado de la sesion y del proyecto:"):
            continue
        if drop_oldest_history_pair(budgeted):
            continue
        last_user_index = max(
            (index for index, message in enumerate(budgeted) if message.get("role") == "user"),
            default=-1,
        )
        if truncate_largest_message(budgeted, exclude_index=last_user_index):
            continue
        if truncate_largest_message(budgeted):
            continue
        break
    prompt_tokens = approx_message_tokens(budgeted)
    return budgeted, prompt_tokens, limit, budget_reasoning_tokens


def available_input_budget(
    model_profile: ModelProfile,
    *,
    budget_reasoning_tokens: int,
    budget_output_tokens: int,
    max_total_prompt_tokens: int,
) -> int:
    if model_profile.max_context_tokens <= 0:
        return max_total_prompt_tokens
    available = model_profile.max_context_tokens - budget_reasoning_tokens - budget_output_tokens
    return max(400, min(max_total_prompt_tokens, available))


def trim_prefixed_message(messages: list[dict[str, str]], prefix: str) -> bool:
    for message in messages:
        content = message.get("content", "")
        if not content.startswith(prefix):
            continue
        body = content[len(prefix) :].strip()
        if len(body) <= 900:
            continue
        new_body = body[: max(700, int(len(body) * 0.8))]
        message["content"] = f"{prefix}\n{new_body}\n\n[contexto ajustado por presupuesto]"
        return True
    return False


def drop_oldest_history_pair(messages: list[dict[str, str]]) -> bool:
    last_user_index = max(
        (index for index, message in enumerate(messages) if message.get("role") == "user"),
        default=-1,
    )
    first_history_index = next(
        (
            index
            for index, message in enumerate(messages)
            if message.get("role") != "system" and index < last_user_index
        ),
        -1,
    )
    if first_history_index < 0:
        return False
    remove_until = min(last_user_index, first_history_index + 2)
    if remove_until <= first_history_index:
        return False
    del messages[first_history_index:remove_until]
    return True


def truncate_largest_message(messages: list[dict[str, str]], *, exclude_index: int | None = None) -> bool:
    candidate_indices = [
        index
        for index, message in enumerate(messages)
        if index != exclude_index and len(message.get("content", "")) > 0
    ]
    if not candidate_indices:
        return False
    largest_index = max(candidate_indices, key=lambda index: len(messages[index].get("content", "")))
    content = messages[largest_index].get("content", "")
    target_chars = max(400, min(int(len(content) * 0.7), len(content) - 50))
    if target_chars >= len(content):
        target_chars = max(300, len(content) - 200)
    if target_chars <= 0:
        return False
    adjusted = f"{content[:target_chars]}\n\n[contenido ajustado por presupuesto global]"
    if len(adjusted) >= len(content):
        adjusted = "[contenido ajustado por presupuesto global]"
    if len(adjusted) >= len(content):
        return False
    messages[largest_index]["content"] = adjusted
    return True


def approx_message_tokens(messages: list[dict[str, str]]) -> int:
    return sum(max(1, ceil(len(message.get("content", "")) / 4)) for message in messages)
