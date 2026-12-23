from __future__ import annotations

from nexo.prompt_cache import GUIDANCE_MARKER

DEFAULT_MODE = "programacion"

MODE_PROMPTS: dict[str, str] = {
    "programacion": (
        "Modo actual: programacion. Prioriza implementaciones correctas, diseño modular, "
        "mejoras de arquitectura, pruebas y explicaciones practicas para desarrollo."
    ),
    "depuracion": (
        "Modo actual: depuracion. Prioriza analisis de causa raiz, lectura cuidadosa de errores, "
        "hipotesis verificables, pasos de reproduccion y soluciones concretas."
    ),
    "explicacion": (
        "Modo actual: explicacion. Prioriza claridad pedagogica, ejemplos breves y contexto tecnico "
        "para que el usuario entienda por que ocurre algo."
    ),
    "revision": (
        "Modo actual: revision. Prioriza riesgos, bugs, regresiones potenciales, deuda tecnica, "
        "faltantes de pruebas y comentarios accionables."
    ),
}


def is_valid_mode(value: str) -> bool:
    return value in MODE_PROMPTS


def available_modes() -> list[str]:
    return list(MODE_PROMPTS)


def _project_section(project_name: str, project_root: str) -> str:
    return f"Proyecto activo: {project_name}. Ruta base del proyecto: {project_root}."


_SPECIALIZATION_SECTION = (
    "Especializacion: programacion, debugging, arquitectura, refactorizacion, "
    "pruebas, optimizacion, documentacion tecnica y diagnostico de instalacion, "
    "dependencias, rutas, variables de entorno y versiones."
)
_SECURITY_SECTION = (
    "Seguridad: nunca sugieras ni ejecutes acciones peligrosas sin advertirlo. "
    "Si una accion local requiere cuidado, propone primero una verificacion segura."
)


def build_system_prompt(
    *,
    base_prompt: str,
    mode: str,
    project_name: str,
    project_root: str,
    extra_guidance: str | None = None,
) -> str:
    """Prompt de sistema monolitico (layout `head`): todo en un unico mensaje, dinamico incluido."""
    mode_prompt = MODE_PROMPTS.get(mode, MODE_PROMPTS[DEFAULT_MODE])
    sections = [
        base_prompt,
        mode_prompt,
        _project_section(project_name, project_root),
        _SPECIALIZATION_SECTION,
        _SECURITY_SECTION,
    ]
    if extra_guidance:
        sections.append(extra_guidance)
    return "\n\n".join(sections)


def build_static_system_prompt(
    *,
    base_prompt: str,
    project_name: str,
    project_root: str,
    project_guidance: str = "",
    tool_definitions: str = "",
) -> str:
    """Bloque 0 del layout `tail`: NO depende del turno (ni del modo, ni del input, ni del effort).

    Lleva solo lo inmutable en la sesion: base, proyecto, especializacion, seguridad, instrucciones de
    proyecto y (cuando existan) las definiciones de tools. Lo que cambia por turno va en
    `build_turn_guidance`, al final del historial.
    """
    sections = [
        base_prompt,
        _project_section(project_name, project_root),
        _SPECIALIZATION_SECTION,
        _SECURITY_SECTION,
    ]
    for extra in (project_guidance, tool_definitions):
        if extra:
            sections.append(extra)
    return "\n\n".join(sections)


def build_turn_guidance(*, mode: str, extra_guidance: str | None = None) -> str:
    """Guia dinamica del turno (modo + guidance por input/effort/skills), mensaje `Guia del turno:`."""
    mode_prompt = MODE_PROMPTS.get(mode, MODE_PROMPTS[DEFAULT_MODE])
    sections = [f"{GUIDANCE_MARKER}\n{mode_prompt}"]
    if extra_guidance:
        sections.append(extra_guidance)
    return "\n\n".join(sections)
