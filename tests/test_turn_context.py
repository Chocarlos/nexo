from __future__ import annotations

from nexo.contracts import ReasoningEffort
from nexo.models import ModelProfile
from nexo.turn_context import (
    approx_message_tokens,
    available_input_budget,
    drop_oldest_history_pair,
    enforce_prompt_budget,
    trim_prefixed_message,
)


def _profile(**overrides: object) -> ModelProfile:
    base: dict[str, object] = {
        "provider": "ollama",
        "model": "llama3",
        "max_context_tokens": 4000,
        "reserved_reasoning_tokens": 300,
        "max_output_tokens": 300,
    }
    base.update(overrides)
    return ModelProfile(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# approx_message_tokens
# ---------------------------------------------------------------------------


def test_approx_tokens_counts_at_least_one_per_message() -> None:
    # Mensajes vacios siguen costando 1 token (piso por mensaje).
    messages = [{"role": "system", "content": ""}, {"role": "user", "content": ""}]
    assert approx_message_tokens(messages) == 2


def test_approx_tokens_scales_with_content_length() -> None:
    messages = [{"role": "user", "content": "x" * 40}]
    # ceil(40/4) == 10
    assert approx_message_tokens(messages) == 10


def test_approx_tokens_handles_missing_content_key() -> None:
    assert approx_message_tokens([{"role": "user"}]) == 1


# ---------------------------------------------------------------------------
# available_input_budget
# ---------------------------------------------------------------------------


def test_available_budget_returns_total_when_context_unbounded() -> None:
    profile = _profile(max_context_tokens=0)
    budget = available_input_budget(
        profile,
        budget_reasoning_tokens=100,
        budget_output_tokens=100,
        max_total_prompt_tokens=5000,
    )
    assert budget == 5000


def test_available_budget_subtracts_reasoning_and_output() -> None:
    profile = _profile(max_context_tokens=4000)
    budget = available_input_budget(
        profile,
        budget_reasoning_tokens=500,
        budget_output_tokens=500,
        max_total_prompt_tokens=10000,
    )
    # min(10000, 4000 - 500 - 500) == 3000
    assert budget == 3000


def test_available_budget_never_below_floor() -> None:
    profile = _profile(max_context_tokens=600)
    budget = available_input_budget(
        profile,
        budget_reasoning_tokens=500,
        budget_output_tokens=500,
        max_total_prompt_tokens=10000,
    )
    # 600 - 1000 negativo -> piso de 400
    assert budget == 400


# ---------------------------------------------------------------------------
# trim_prefixed_message
# ---------------------------------------------------------------------------


def test_trim_prefixed_no_match_returns_false() -> None:
    messages = [{"role": "system", "content": "otra cosa"}]
    assert trim_prefixed_message(messages, "Contexto tecnico activo:") is False
    assert messages[0]["content"] == "otra cosa"


def test_trim_prefixed_short_body_not_trimmed() -> None:
    prefix = "Contexto tecnico activo:"
    messages = [{"role": "system", "content": prefix + " corto"}]
    assert trim_prefixed_message(messages, prefix) is False


def test_trim_prefixed_long_body_is_trimmed() -> None:
    prefix = "Contexto tecnico activo:"
    body = "a" * 2000
    messages = [{"role": "system", "content": f"{prefix}{body}"}]
    assert trim_prefixed_message(messages, prefix) is True
    new_content = messages[0]["content"]
    assert new_content.startswith(prefix)
    assert "[contexto ajustado por presupuesto]" in new_content
    assert len(new_content) < len(f"{prefix}{body}")


# ---------------------------------------------------------------------------
# drop_oldest_history_pair
# ---------------------------------------------------------------------------


def test_drop_oldest_history_no_history_returns_false() -> None:
    messages = [{"role": "system", "content": "s1"}, {"role": "system", "content": "s2"}]
    assert drop_oldest_history_pair(messages) is False
    assert len(messages) == 2


def test_drop_oldest_history_removes_first_pair() -> None:
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    assert drop_oldest_history_pair(messages) is True
    # Se eliminan el primer user y su respuesta; el system se conserva.
    assert [m["content"] for m in messages] == ["s", "u2"]


def test_drop_oldest_history_preserves_single_current_user_message() -> None:
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    assert drop_oldest_history_pair(messages) is False
    assert [m["content"] for m in messages] == ["s", "u"]


def test_drop_oldest_history_preserves_current_user_when_pair_is_incomplete() -> None:
    messages = [
        {"role": "system", "content": "s"},
        {"role": "assistant", "content": "old"},
        {"role": "user", "content": "current"},
    ]
    assert drop_oldest_history_pair(messages) is True
    assert [m["content"] for m in messages] == ["s", "current"]


# ---------------------------------------------------------------------------
# enforce_prompt_budget
# ---------------------------------------------------------------------------


def test_enforce_budget_keeps_small_prompt_untouched() -> None:
    profile = _profile(max_context_tokens=4000)
    messages = [{"role": "system", "content": "corto"}, {"role": "user", "content": "hola"}]
    budgeted, prompt_tokens, limit, reasoning = enforce_prompt_budget(
        messages,
        profile,
        ReasoningEffort.MEDIUM,
        max_total_prompt_tokens=4000,
    )
    assert [m["content"] for m in budgeted] == ["corto", "hola"]
    assert prompt_tokens <= limit
    assert reasoning >= 0
    # No muta la lista original.
    assert messages[0]["content"] == "corto"


def test_enforce_budget_trims_until_within_limit() -> None:
    profile = _profile(max_context_tokens=0)
    messages = [
        {"role": "system", "content": "Contexto tecnico activo:" + ("a" * 4000)},
        {"role": "system", "content": "Resumen acumulado de la sesion y del proyecto:" + ("b" * 4000)},
        {"role": "user", "content": "c" * 4000},
        {"role": "assistant", "content": "d" * 4000},
        {"role": "user", "content": "pregunta final " * 50},
    ]
    budgeted, prompt_tokens, limit, _ = enforce_prompt_budget(
        messages,
        profile,
        ReasoningEffort.MEDIUM,
        max_total_prompt_tokens=300,
    )
    assert limit == 300  # contexto ilimitado -> usa el target global tal cual
    assert prompt_tokens <= limit


def test_enforce_budget_truncates_largest_when_no_other_lever() -> None:
    # Un unico mensaje grande sin prefijos reconocidos ni historial: se trunca.
    profile = _profile(max_context_tokens=0)
    messages = [{"role": "system", "content": "z" * 8000}]
    budgeted, prompt_tokens, limit, _ = enforce_prompt_budget(
        messages,
        profile,
        ReasoningEffort.LOW,
        max_total_prompt_tokens=200,
    )
    assert "[contenido ajustado por presupuesto global]" in budgeted[0]["content"]
    assert len(budgeted[0]["content"]) < 8000


def test_enforce_budget_does_not_drop_only_user_message() -> None:
    profile = _profile(max_context_tokens=450, reserved_reasoning_tokens=0, max_output_tokens=0)
    messages = [{"role": "system", "content": "s" * 2000}, {"role": "user", "content": "current request"}]

    budgeted, _, _, _ = enforce_prompt_budget(
        messages,
        profile,
        ReasoningEffort.LOW,
        max_total_prompt_tokens=200,
    )

    assert any(message.get("role") == "user" and message.get("content") == "current request" for message in budgeted)


def test_enforce_budget_truncates_final_user_when_it_is_only_remaining_overage() -> None:
    profile = _profile(max_context_tokens=0)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u" * 20000}]

    budgeted, prompt_tokens, limit, _ = enforce_prompt_budget(
        messages,
        profile,
        ReasoningEffort.LOW,
        max_total_prompt_tokens=400,
    )

    assert prompt_tokens <= limit
    user_messages = [message for message in budgeted if message.get("role") == "user"]
    assert len(user_messages) == 1
    assert "[contenido ajustado por presupuesto global]" in user_messages[0]["content"]
    assert len(user_messages[0]["content"]) < 20000
