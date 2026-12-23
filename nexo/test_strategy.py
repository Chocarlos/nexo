from __future__ import annotations

from collections.abc import Mapping

# ---------------------------------------------------------------------------
# Phased execution tiers (consumed by scripts/test_phases.py and CI)
#
# phase1: fast feedback — contracts, config, safety and security-critical
#         units. Target: under ~1 minute.
# phase2: integration, runtime and component tests.
# full:   the entire suite via pytest (official close-out command);
#         phases are accelerators, never a replacement for full coverage.
# ---------------------------------------------------------------------------

PHASE1_TEST_MODULES: tuple[str, ...] = (
    "tests.test_contracts",
    "tests.test_config",
    "tests.test_models",
    "tests.test_storage",
    "tests.test_session",
    "tests.test_activity",
    "tests.test_redaction",
    "tests.test_redaction_hardening",
    "tests.test_security_core_debts",
    "tests.test_zip_limits_real_packages",
    "tests.test_credentials",
    "tests.test_keys_command",
    "tests.test_risk_policy",
    "tests.test_safety_monitor",
    "tests.test_shell_runner_security",
    "tests.test_intent_classifier",
    "tests.test_action_contracts",
    "tests.test_jobs",
    "tests.test_router",
    "tests.test_test_strategy",
    "tests.test_test_phases",
)

PHASE2_TEST_MODULES: tuple[str, ...] = (
    "tests.test_agent_runtime",
    "tests.test_agent_loop",
    "tests.test_response_cycle",
    "tests.test_pipeline",
    "tests.test_http_server",
    "tests.test_core_server_endpoints",
    "tests.test_daemon_mode",
    "tests.test_dashboard",
    "tests.test_dashboard_observability",
    "tests.test_builtin_commands",
    "tests.test_commands",
    "tests.test_model_caller",
    "tests.test_model_selection",
    "tests.test_workspace_locks_advanced",
    "tests.test_integrations",
    "tests.test_event_bus",
    "tests.test_event_bus_extended",
    "tests.test_model_doctor_status",
)

# Directories discovered in phase2 in addition to the explicit modules.
PHASE2_TEST_DISCOVER_DIRS: tuple[str, ...] = ("tests/integration",)

# Security/contract-critical modules pinned to phase1: el rebalanceo por
# tiempos nunca los mueve fuera del tier rapido (guardan regresiones de fuga
# de secretos, riesgo y contratos).
PHASE1_PINNED_MODULES: tuple[str, ...] = (
    "tests.test_contracts",
    "tests.test_redaction",
    "tests.test_redaction_hardening",
    "tests.test_security_core_debts",
    "tests.test_zip_limits_real_packages",
    "tests.test_credentials",
    "tests.test_keys_command",
    "tests.test_risk_policy",
    "tests.test_safety_monitor",
    "tests.test_shell_runner_security",
    "tests.test_action_contracts",
    "tests.test_test_strategy",
    "tests.test_test_phases",
)

# Presupuesto de phase1: el tier rapido debe quedar por debajo de ~1 minuto.
PHASE1_TARGET_SECONDS: float = 60.0


def rebalance_phases(
    timings: Mapping[str, object],
    *,
    phase1: tuple[str, ...] = PHASE1_TEST_MODULES,
    phase2: tuple[str, ...] = PHASE2_TEST_MODULES,
    pinned: tuple[str, ...] = PHASE1_PINNED_MODULES,
    phase1_target_seconds: float = PHASE1_TARGET_SECONDS,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Reequilibra phase1/phase2 con tiempos por modulo cacheados.

    Reglas (solo degradacion, conservadoras a proposito):
    - los modulos pinneados (seguridad/contratos) permanecen siempre en phase1,
      aunque por si solos excedan el presupuesto;
    - los modulos de phase1 sin tiempo conocido no se mueven (sin datos no hay
      decision);
    - los restantes se conservan en phase1 de mas rapido a mas lento mientras
      quede presupuesto; el exceso pasa a phase2;
    - phase2 nunca se promociona a phase1: su contenido es integracion/runtime
      por definicion, no solo "tests lentos";
    - la union de salida es exactamente la union de entrada y el orden relativo
      original se preserva (resultado determinista).
    """
    clean: dict[str, float] = {}
    for name, value in timings.items():
        try:
            seconds = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if seconds >= 0:
            clean[str(name)] = seconds

    pinned_set = set(pinned)
    keep: set[str] = {module for module in phase1 if module in pinned_set or module not in clean}
    used = sum(clean.get(module, 0.0) for module in phase1 if module in pinned_set)
    candidates = sorted(
        (module for module in phase1 if module not in pinned_set and module in clean),
        key=lambda module: (clean[module], module),
    )
    for module in candidates:
        if used + clean[module] <= phase1_target_seconds:
            keep.add(module)
            used += clean[module]

    new_phase1 = tuple(module for module in phase1 if module in keep)
    demoted = tuple(module for module in phase1 if module not in keep)
    return new_phase1, tuple(phase2) + demoted
