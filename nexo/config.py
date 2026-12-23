from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from nexo.code_graph_contracts import GraphConfig
from nexo.data_paths import env_value, explicit_data_dir_name, resolve_data_dir_name

DEFAULT_SYSTEM_PROMPT = (
    "Eres un asistente local tecnico, util, claro y conversacional. "
    "Respondes en espanol salvo que el usuario pida otro idioma. "
    "Si una tarea depende del sistema local, explicas brevemente el resultado. "
    "No inventes acciones ejecutadas: solo confirma acciones del sistema cuando el backend las haya realizado. "
    "Piensa como un copiloto de desarrollo especializado en proyectos reales."
)

RISK_SURFACE_THRESHOLD = 0.6


def _split_csv(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _split_csv_env(name: str) -> tuple[str, ...]:
    return _split_csv(os.getenv(name, ""))


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    workspace_path: Path = field(default_factory=lambda: Path(env_value("WORKSPACE") or os.getcwd()))
    # "" = resolver contra workspace_path en __post_init__ (.chatbot_data heredada
    # si ya existe; si no, .nexo_data). NEXO_DATA_DIR/CHATBOT_DATA_DIR lo fijan.
    data_dir_name: str = field(default_factory=lambda: explicit_data_dir_name() or "")
    models_file: Path = field(default_factory=lambda: Path(env_value("MODELS_FILE") or "models.yaml"))
    ollama_base_url: str = field(default_factory=lambda: os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"))
    ollama_model: str = field(default_factory=lambda: os.getenv("OLLAMA_MODEL", "llama3"))
    max_history_messages: int = field(default_factory=lambda: _int_env("MAX_HISTORY_MESSAGES", 10))
    summary_max_chars: int = field(default_factory=lambda: _int_env("SUMMARY_MAX_CHARS", 2500))
    max_file_read_chars: int = field(default_factory=lambda: _int_env("MAX_FILE_READ_CHARS", 6000))
    max_command_output_chars: int = field(default_factory=lambda: _int_env("MAX_COMMAND_OUTPUT_CHARS", 4000))
    max_index_file_chars: int = field(default_factory=lambda: _int_env("MAX_INDEX_FILE_CHARS", 18000))
    max_context_chunks: int = field(default_factory=lambda: _int_env("MAX_CONTEXT_CHUNKS", 6))
    max_context_chars: int = field(default_factory=lambda: _int_env("MAX_CONTEXT_CHARS", 14000))
    max_context_tokens: int = field(default_factory=lambda: _int_env("MAX_CONTEXT_TOKENS", 7000))
    max_total_prompt_tokens: int = field(default_factory=lambda: _int_env("MAX_TOTAL_PROMPT_TOKENS", 7800))
    embeddings_enabled: bool = field(default_factory=lambda: os.getenv("EMBEDDINGS_ENABLED", "1") != "0")
    embedding_model_name: str = field(
        default_factory=lambda: os.getenv("EMBEDDING_MODEL_NAME", "sentence-transformers/all-MiniLM-L6-v2")
    )
    max_embedding_chars: int = field(default_factory=lambda: _int_env("MAX_EMBEDDING_CHARS", 2400))
    # Local-first (NEXO-AUDIT-010): el backend semantico es cache-only/offline por
    # defecto. Descargar el modelo del hub remoto es egress de red y queda como
    # opt-in explicito; sin cache local se cae al backend hash (sin red).
    embedding_allow_download: bool = field(default_factory=lambda: os.getenv("EMBEDDING_ALLOW_DOWNLOAD", "0") == "1")
    max_scan_depth: int = field(default_factory=lambda: _int_env("MAX_SCAN_DEPTH", 8))
    max_self_revision_attempts: int = field(default_factory=lambda: _int_env("MAX_SELF_REVISION_ATTEMPTS", 2))
    reflection_interval_turns: int = field(default_factory=lambda: _int_env("REFLECTION_INTERVAL_TURNS", 5))
    dream_interval_turns: int = field(default_factory=lambda: _int_env("DREAM_INTERVAL_TURNS", 10))
    dream_interval_seconds: int = field(default_factory=lambda: _int_env("DREAM_INTERVAL_SECONDS", 14400))
    dream_min_turns_before_idle: int = field(default_factory=lambda: _int_env("DREAM_MIN_TURNS_BEFORE_IDLE", 3))
    bot_name: str = field(default_factory=lambda: os.getenv("BOT_NAME", "Nexo"))
    system_prompt: str = field(default_factory=lambda: os.getenv("SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT))
    request_timeout_seconds: int = field(default_factory=lambda: _int_env("OLLAMA_TIMEOUT_SECONDS", 120))
    ollama_num_ctx: int = field(default_factory=lambda: _int_env("NEXO_OLLAMA_NUM_CTX", 0))
    command_timeout_seconds: int = field(default_factory=lambda: _int_env("COMMAND_TIMEOUT_SECONDS", 20))
    deep_analysis_timeout_seconds: int = field(default_factory=lambda: _int_env("DEEP_ANALYSIS_TIMEOUT_SECONDS", 6))
    command_plugin_specs: tuple[str, ...] = field(
        default_factory=lambda: _split_csv(env_value("COMMAND_PLUGINS", "") or "")
    )
    command_workspace_plugins_enabled: bool = field(
        default_factory=lambda: env_value("ENABLE_WORKSPACE_PLUGINS", "0") == "1"
    )
    risk_profile: str = field(default_factory=lambda: os.getenv("NEXO_RISK_PROFILE", "").strip().lower())
    model_privacy_mode: str = field(
        default_factory=lambda: os.getenv("NEXO_MODEL_PRIVACY_MODE", "local_first").strip().lower()
    )
    # Egress cloud: solo los nombres NEXO_* (los unicos que existieron). Un alias
    # CHATBOT_* nunca abre la nube ni quita la confirmacion: falla cerrado.
    allow_cloud_fallback: bool = field(default_factory=lambda: os.getenv("NEXO_ALLOW_CLOUD_FALLBACK", "0") == "1")
    ask_before_cloud: bool = field(default_factory=lambda: os.getenv("NEXO_ASK_BEFORE_CLOUD", "1") != "0")
    # Root privado para callers con scope que no usan ConversationScopeStore.
    project_cloud_data_root: Path | None = None
    # Ola D: `tail` = prompt estatico + historial + contexto/guia dinamicos al final (prefijo cacheable);
    # `head` = layout previo (todo en mensajes system iniciales) para backends con plantillas de chat
    # que no admiten mensajes system despues del primero.
    prompt_layout: str = field(default_factory=lambda: os.getenv("NEXO_PROMPT_LAYOUT", "tail").strip().lower())
    # Buscador de web_search (bloque 3c): `none` | `searxng` (URL propia en web_search_url) | `brave`
    # (clave BRAVE_SEARCH_API_KEY en el entorno o en el almacen de credenciales, nunca aqui).
    web_search_backend: str = field(
        default_factory=lambda: os.getenv("NEXO_WEB_SEARCH_BACKEND", "none").strip().lower()
    )
    web_search_url: str = field(default_factory=lambda: os.getenv("NEXO_WEB_SEARCH_URL", "").strip())
    subagent_default_concurrency: int = field(default_factory=lambda: _int_env("NEXO_SUBAGENT_CONCURRENCY", 3))
    subagent_max_tasks_per_turn: int = field(default_factory=lambda: _int_env("NEXO_SUBAGENT_MAX_TASKS_PER_TURN", 12))

    def __post_init__(self) -> None:
        if self.web_search_backend not in {"none", "searxng", "brave"}:
            # Un valor de entorno invalido no debe romper el arranque: web_search queda sin buscador.
            object.__setattr__(self, "web_search_backend", "none")
        if self.prompt_layout not in {"tail", "head"}:
            # Un valor de entorno invalido no debe romper el arranque: vuelve al default.
            object.__setattr__(self, "prompt_layout", "tail")
        if self.subagent_default_concurrency < 1:
            object.__setattr__(self, "subagent_default_concurrency", 3)
        if self.subagent_max_tasks_per_turn < 1:
            object.__setattr__(self, "subagent_max_tasks_per_turn", 12)
        if not self.data_dir_name:
            object.__setattr__(self, "data_dir_name", resolve_data_dir_name(Path(self.workspace_path)))


def load_graph_config() -> GraphConfig:
    """Carga la GraphConfig del graph layer desde variables de entorno.

    Defaults identicos a los del contrato congelado (code_graph_contracts.GraphConfig):
    grafo ON por defecto, GraphRAG OFF (opt-in). El grafo es siempre opcional y con
    fallback, asi que un valor mal formado no debe romper el arranque: ante un entero
    invalido se cae al default en lugar de propagar el error.
    """

    def _float_env(name: str, default: float) -> float:
        raw = os.getenv(name)
        if raw is None or not raw.strip():
            return default
        try:
            return float(raw.strip())
        except ValueError:
            return default

    return GraphConfig(
        enabled=os.getenv("NEXO_GRAPH_ENABLED", "1") != "0",
        backend_pref=(os.getenv("NEXO_GRAPH_BACKEND", "networkx").strip().lower() or "networkx"),
        max_nodes=_int_env("NEXO_GRAPH_MAX_NODES", 50_000),
        impact_risk_threshold=_float_env("NEXO_GRAPH_IMPACT_RISK_THRESHOLD", 0.6),
        impact_critical_dependents=_int_env("NEXO_GRAPH_IMPACT_CRITICAL_DEPENDENTS", 10),
        graphrag_enabled=os.getenv("NEXO_GRAPHRAG_ENABLED", "0") == "1",
        graphrag_summarize_in_dream=os.getenv("NEXO_GRAPHRAG_SUMMARIZE_IN_DREAM", "1") != "0",
        subgraph_export_cap=_int_env("NEXO_GRAPH_SUBGRAPH_EXPORT_CAP", 50),
    )
