from __future__ import annotations

import ctypes
import json
import os
import shutil
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from nexo.execution_isolation import run_bounded_subprocess
from nexo.llm_providers.base import ModelRequest, ProviderError
from nexo.models import is_cloud_egress_profile


@dataclass(frozen=True)
class BenchmarkTaskSpec:
    """Tarea declarativa de benchmark para evaluar sintaxis, esquema y semántica."""

    task_id: str
    prompt: str
    required_keys: tuple[str, ...] = ("summary", "risk")
    schema: dict[str, object] | None = None
    allowed_risks: tuple[str, ...] = ()


@dataclass(frozen=True)
class BenchmarkAliasResult:
    alias: str
    provider: str
    available: bool
    status: str
    latency_ms: int = 0
    first_token_ms: int | None = None
    ttft_status: str = "unknown"
    tokens_per_second: float = 0.0
    prompt_tokens: int = 0
    output_tokens: int = 0
    counters_status: dict[str, str] | None = None
    json_valid_rate: float = 0.0
    schema_valid_rate: float = 0.0
    semantic_valid_rate: float = 0.0
    capabilities: tuple[str, ...] = ()
    max_context_tokens: int = 0
    task_results: dict[str, dict[str, object]] | None = None
    errors: tuple[str, ...] = ()
    recommended_for: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "alias": self.alias,
            "provider": self.provider,
            "available": self.available,
            "status": self.status,
            "latency_ms": self.latency_ms,
            "first_token_ms": self.first_token_ms,
            "ttft_status": self.ttft_status,
            "tokens_per_second": self.tokens_per_second,
            "prompt_tokens": self.prompt_tokens,
            "output_tokens": self.output_tokens,
            "counters_status": dict(self.counters_status)
            if isinstance(self.counters_status, dict)
            else {
                "first_token_ms": self.ttft_status,
                "prompt_tokens": "measured" if self.prompt_tokens > 0 else "unknown",
                "output_tokens": "measured" if self.output_tokens > 0 else "unknown",
                "tokens_per_second": "measured" if self.tokens_per_second > 0 else "unknown",
            },
            "json_valid_rate": self.json_valid_rate,
            "schema_valid_rate": self.schema_valid_rate,
            "semantic_valid_rate": self.semantic_valid_rate,
            "capabilities": list(self.capabilities),
            "max_context_tokens": self.max_context_tokens,
            "errors": list(self.errors),
            "recommended_for": list(self.recommended_for),
        }
        if self.task_results:
            payload["task_results"] = dict(self.task_results)
        return payload


def _read_ram_mb() -> tuple[int | None, int | None, str]:
    """Lee RAM total y disponible del sistema sin inventar datos ante fallo."""
    if sys.platform == "win32":
        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            try:

                class _MemoryStatusEx(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                stat = _MemoryStatusEx()
                stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
                if windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    return (
                        int(stat.ullTotalPhys // (1024 * 1024)),
                        int(stat.ullAvailPhys // (1024 * 1024)),
                        "measured",
                    )
            except OSError:
                return None, None, "unknown"
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            values: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                key, _, rest = line.partition(":")
                parts = rest.strip().split()
                if parts and parts[0].isdigit():
                    values[key.strip()] = int(parts[0])
            total_kb = values.get("MemTotal")
            avail_kb = values.get("MemAvailable", values.get("MemFree"))
            if total_kb is not None:
                return total_kb // 1024, (avail_kb // 1024 if avail_kb is not None else None), "measured"
        except OSError:
            return None, None, "unknown"
    sysconf = getattr(os, "sysconf", None)
    if callable(sysconf):
        try:
            raw_page = sysconf("SC_PAGE_SIZE")
            raw_pages = sysconf("SC_PHYS_PAGES")
            if isinstance(raw_page, int) and isinstance(raw_pages, int) and raw_page > 0 and raw_pages > 0:
                return (raw_page * raw_pages) // (1024 * 1024), None, "measured"
        except (OSError, ValueError):
            pass
    return None, None, "unknown"


def _read_gpu_vram() -> tuple[list[dict[str, object]], str]:
    """Consulta VRAM local con nvidia-smi de solo lectura; devuelve 'unknown' si no hay."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return [], "unknown"
    completed = run_bounded_subprocess(
        [exe, "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
        timeout=1.5,
    )
    if completed is None or completed.returncode != 0:
        return [], "unknown"
    stdout = completed.stdout.decode("utf-8", errors="replace")
    if not stdout.strip():
        return [], "unknown"
    gpus: list[dict[str, object]] = []
    for raw_line in stdout.splitlines():
        parts = [item.strip() for item in raw_line.split(",")]
        if len(parts) < 3:
            continue
        try:
            total_mb = int(float(parts[1]))
            free_mb = int(float(parts[2]))
        except ValueError:
            continue
        gpus.append({"name": parts[0], "vram_total_mb": total_mb, "vram_free_mb": free_mb})
    return (gpus, "measured") if gpus else ([], "unknown")


def probe_local_hardware() -> dict[str, object]:
    """Recopila capacidades hardware reales del host sin inventar valores no medidos."""
    total_ram_mb, available_ram_mb, ram_status = _read_ram_mb()
    gpus, vram_status = _read_gpu_vram()
    return {
        "platform": sys.platform,
        "cpu_cores": os.cpu_count() or 1,
        "ram_total_mb": total_ram_mb,
        "ram_available_mb": available_ram_mb,
        "ram_status": ram_status,
        "gpus": gpus,
        "vram_status": vram_status,
    }


def _probe_provider_capabilities(provider: object, profile: object) -> tuple[str, ...]:
    caps: list[str] = []
    raw_caps = getattr(provider, "capabilities", None)
    if callable(raw_caps):
        try:
            caps_result = raw_caps()
            if isinstance(caps_result, Iterable):
                for item in caps_result:
                    text = str(item).strip()
                    if text:
                        caps.append(text)
        except Exception:  # noqa: BLE001
            pass
    if callable(getattr(provider, "supports_streaming", None)) and provider.supports_streaming():  # type: ignore[attr-defined]
        caps.append("streaming")
    if callable(getattr(provider, "supports_tools", None)) and provider.supports_tools():  # type: ignore[attr-defined]
        caps.append("tools")
    if callable(getattr(provider, "supports_json_mode", None)) and provider.supports_json_mode():  # type: ignore[attr-defined]
        caps.append("json_mode")
    if is_cloud_egress_profile(profile):  # type: ignore[arg-type]
        caps.append("cloud_egress")
    return tuple(dict.fromkeys(caps))


def _measure_ttft_request(
    provider: object,
    request: ModelRequest,
) -> tuple[object, int | None, str]:
    supports_streaming = getattr(provider, "supports_streaming", None)
    can_stream = callable(supports_streaming) and bool(supports_streaming())
    started = time.perf_counter()
    first_chunk_ms: list[int | None] = [None]
    stream_cb: Callable[[str], None] | None = None
    if can_stream:

        def _on_chunk(chunk: str) -> None:
            if chunk and first_chunk_ms[0] is None:
                first_chunk_ms[0] = max(0, int(round((time.perf_counter() - started) * 1000)))

        stream_cb = _on_chunk
        request = ModelRequest(
            alias=request.alias,
            model=request.model,
            messages=request.messages,
            max_output_tokens=request.max_output_tokens,
            json_mode=request.json_mode,
            stream_callback=stream_cb,
            extra_headers=request.extra_headers,
            extra_payload=request.extra_payload,
            advanced=dict(request.advanced),
            reasoning_effort=request.reasoning_effort,
        )
    response = provider.generate(request)  # type: ignore[attr-defined]
    provider_ttft = getattr(response, "first_token_ms", None)
    measured = first_chunk_ms[0] if first_chunk_ms[0] is not None else provider_ttft
    if isinstance(measured, int) and not isinstance(measured, bool):
        return response, max(0, measured), "measured"
    return response, None, "unknown"


def run_backend_benchmark(
    *,
    providers,
    registry,
    output_path: Path,
    sample_prompt: str = "Responde en JSON con keys summary y risk. Mantén la respuesta breve.",
    allow_cloud: bool = False,
    tasks: Sequence[BenchmarkTaskSpec | dict[str, object]] | None = None,
) -> dict[str, object]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    hardware = probe_local_hardware()
    resolved_tasks = _normalize_benchmark_tasks(tasks, sample_prompt=sample_prompt)
    alias_results: dict[str, BenchmarkAliasResult] = {}
    for alias in registry.aliases():
        profile = registry.resolve(alias)
        max_ctx = int(getattr(profile, "max_context_tokens", 0) or 0)
        # Local-first: NUNCA contactar un backend cloud (ni healthcheck ni generate)
        # salvo opt-in explicito. Sin el gate, `/model benchmark` producia egreso
        # silencioso a la nube si habia API key.
        if is_cloud_egress_profile(profile) and not allow_cloud:
            alias_results[alias] = BenchmarkAliasResult(
                alias=alias,
                provider=profile.provider,
                available=False,
                status="SKIPPED",
                max_context_tokens=max_ctx,
                errors=("omitido por politica local-first (cloud no habilitado)",),
            )
            continue
        provider = providers.get(alias)
        health = providers.health_for_alias(alias)
        if provider is None:
            alias_results[alias] = BenchmarkAliasResult(
                alias=alias,
                provider=profile.provider,
                available=False,
                status="OFF" if not profile.enabled else "UNAVAILABLE",
                max_context_tokens=max_ctx,
                errors=((health.error or profile.runtime_blocker() or "provider no disponible"),),
            )
            continue
        caps = _probe_provider_capabilities(provider, profile)
        if not health.available:
            alias_results[alias] = BenchmarkAliasResult(
                alias=alias,
                provider=profile.provider,
                available=False,
                status="UNAVAILABLE",
                capabilities=caps,
                max_context_tokens=max_ctx,
                errors=((health.error or "healthcheck falló"),),
            )
            continue
        try:
            task_results: dict[str, dict[str, object]] = {}
            latencies: list[int] = []
            ttfts: list[int] = []
            tps_values: list[float] = []
            prompt_tokens_total = 0
            output_tokens_total = 0
            prompt_tokens_measured = False
            output_tokens_measured = False
            json_passes = 0
            schema_passes = 0
            semantic_passes = 0
            for task in resolved_tasks:
                if task.schema is not None:
                    schema_allowed, schema_error = validate_local_json_schema(task.schema)
                    if not schema_allowed:
                        raise ProviderError(schema_error)
                response, ttft_ms, ttft_status = _measure_ttft_request(
                    provider,
                    ModelRequest(
                        alias=alias,
                        model=profile.model,
                        messages=[{"role": "user", "content": task.prompt}],
                        max_output_tokens=min(256, profile.output_budget_tokens()),
                        json_mode=provider.supports_json_mode(),
                        advanced=dict(profile.advanced),
                    ),
                )
                content = str(getattr(response, "content", "") or "").strip()
                json_ok = _looks_like_json(content)
                schema_ok = _valid_benchmark_schema(content, required_keys=task.required_keys, schema=task.schema)
                semantic_ok = _valid_benchmark_semantics(
                    content,
                    required_keys=task.required_keys,
                    allowed_risks=task.allowed_risks,
                )
                latency_ms = int(getattr(response, "latency_ms", 0) or 0)
                p_tokens = int(getattr(response, "prompt_tokens", 0) or 0)
                o_tokens = int(getattr(response, "output_tokens", 0) or 0)
                tps = float(getattr(response, "tokens_per_second", 0.0) or 0.0)
                latencies.append(latency_ms)
                if ttft_ms is not None:
                    ttfts.append(ttft_ms)
                if tps > 0:
                    tps_values.append(tps)
                if p_tokens > 0:
                    prompt_tokens_total += p_tokens
                    prompt_tokens_measured = True
                if o_tokens > 0:
                    output_tokens_total += o_tokens
                    output_tokens_measured = True
                if json_ok:
                    json_passes += 1
                if schema_ok:
                    schema_passes += 1
                if semantic_ok:
                    semantic_passes += 1
                task_results[task.task_id] = {
                    "latency_ms": latency_ms,
                    "first_token_ms": ttft_ms,
                    "ttft_status": ttft_status,
                    "prompt_tokens": p_tokens,
                    "output_tokens": o_tokens,
                    "tokens_per_second": tps,
                    "json_valid": json_ok,
                    "schema_valid": schema_ok,
                    "semantic_valid": semantic_ok,
                    "counters_status": {
                        "first_token_ms": ttft_status,
                        "prompt_tokens": "measured" if p_tokens > 0 else "unknown",
                        "output_tokens": "measured" if o_tokens > 0 else "unknown",
                        "tokens_per_second": "measured" if tps > 0 else "unknown",
                    },
                }
            total_tasks = max(1, len(resolved_tasks))
            avg_ttft = round(sum(ttfts) / len(ttfts)) if ttfts else None
            avg_tps = round(sum(tps_values) / len(tps_values), 3) if tps_values else 0.0
            json_rate = round(json_passes / total_tasks, 3)
            schema_rate = round(schema_passes / total_tasks, 3)
            semantic_rate = round(semantic_passes / total_tasks, 3)
            alias_results[alias] = BenchmarkAliasResult(
                alias=alias,
                provider=profile.provider,
                available=True,
                status="OK",
                latency_ms=round(sum(latencies) / total_tasks) if latencies else 0,
                first_token_ms=avg_ttft,
                ttft_status="measured" if avg_ttft is not None else "unknown",
                tokens_per_second=avg_tps,
                prompt_tokens=prompt_tokens_total,
                output_tokens=output_tokens_total,
                counters_status={
                    "first_token_ms": "measured" if avg_ttft is not None else "unknown",
                    "prompt_tokens": "measured" if prompt_tokens_measured else "unknown",
                    "output_tokens": "measured" if output_tokens_measured else "unknown",
                    "tokens_per_second": "measured" if avg_tps > 0 else "unknown",
                },
                json_valid_rate=json_rate,
                schema_valid_rate=schema_rate,
                semantic_valid_rate=semantic_rate,
                capabilities=caps,
                max_context_tokens=max_ctx,
                task_results=task_results,
                recommended_for=_recommended_tasks(alias, profile.provider, avg_tps, json_rate >= 1.0),
            )
        except ProviderError as exc:
            alias_results[alias] = BenchmarkAliasResult(
                alias=alias,
                provider=profile.provider,
                available=False,
                status="ERROR",
                capabilities=caps,
                max_context_tokens=max_ctx,
                errors=(str(exc),),
            )
    payload: dict[str, object] = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "hardware": hardware,
        "aliases": {alias: result.to_dict() for alias, result in alias_results.items()},
        "recommendations": _benchmark_recommendations(alias_results),
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def render_benchmark_summary(payload: dict[str, object]) -> str:
    aliases = payload.get("aliases", {}) if isinstance(payload, dict) else {}
    recommendations = payload.get("recommendations", {}) if isinstance(payload, dict) else {}
    hardware = payload.get("hardware", {}) if isinstance(payload, dict) else {}
    lines = ["Benchmark de backends locales", ""]
    if isinstance(hardware, dict) and hardware:
        cpu = hardware.get("cpu_cores", "unknown")
        ram_total = hardware.get("ram_total_mb")
        ram_txt = f"{ram_total} MB" if isinstance(ram_total, int) else str(hardware.get("ram_status", "unknown"))
        lines.append(f"Hardware: CPU={cpu} · RAM={ram_txt}")
        lines.append("")
    if isinstance(aliases, dict):
        for alias, raw in aliases.items():
            if not isinstance(raw, dict):
                continue
            lines.append(f"{alias} / {raw.get('provider', 'unknown')}:")
            lines.append(f"- Estado: {raw.get('status', 'UNKNOWN')}")
            ft = raw.get("first_token_ms")
            if isinstance(ft, int) and ft > 0:
                lines.append(f"- First token: {float(ft) / 1000:.1f}s")
            elif raw.get("status") == "OK":
                lines.append(f"- First token: {raw.get('ttft_status', 'unknown')}")
            if raw.get("tokens_per_second"):
                lines.append(f"- Generación: {float(raw.get('tokens_per_second', 0.0)):.1f} tok/s")
            lines.append(f"- JSON válido: {float(raw.get('json_valid_rate', 0.0)):.0%}")
            if raw.get("errors"):
                lines.append(f"- Error: {', '.join(str(item) for item in raw.get('errors', [])[:2])}")
            lines.append("")
    if isinstance(recommendations, dict) and recommendations:
        lines.append("Recomendación:")
        for key, value in recommendations.items():
            lines.append(f"- {key}: {value}")
    return "\n".join(lines).rstrip()


def _benchmark_recommendations(results: dict[str, BenchmarkAliasResult]) -> dict[str, str]:
    return {
        key: value
        for key, value in {
            "quick_chat": _best_alias(results, prefer={"local_fast"}),
            "code_fix": _best_alias(results, prefer={"local_default", "local_cpp"}),
            "long_analysis": _best_alias(results, prefer={"local_cpp", "cloud_fallback", "local_default"}),
        }.items()
        if value
    }


def _best_alias(results: dict[str, BenchmarkAliasResult], *, prefer: set[str]) -> str:
    ranked = [
        (
            result.json_valid_rate
            + result.schema_valid_rate * 0.5
            + result.tokens_per_second / 100.0
            + (0.1 if result.alias in prefer else 0.0),
            result.alias,
        )
        for result in results.values()
        if result.available
    ]
    if not ranked:
        return ""
    ranked.sort(reverse=True)
    return ranked[0][1]


def _recommended_tasks(alias: str, provider: str, tokens_per_second: float, json_valid: bool) -> tuple[str, ...]:
    if alias == "local_fast":
        return ("quick_chat", "lookup")
    if alias == "local_cpp":
        return ("long_analysis", "structured_debug") if json_valid else ("long_analysis",)
    if provider == "ollama" and tokens_per_second >= 10:
        return ("code_fix", "review")
    return ("general",)


def _parse_json_object(content: str) -> dict[str, object] | None:
    stripped = str(content or "").strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            stripped = "\n".join(lines[1:-1]).strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _looks_like_json(content: str) -> bool:
    return _parse_json_object(content) is not None


def _valid_benchmark_schema(
    content: str,
    required_keys: tuple[str, ...] = ("summary", "risk"),
    schema: dict[str, object] | None = None,
) -> bool:
    parsed = _parse_json_object(content)
    if parsed is None:
        return False
    if schema is not None:
        ok, _ = validate_local_json_schema(schema)
        if not ok:
            return False
        schema_req = schema.get("required")
        if isinstance(schema_req, list):
            for key in schema_req:
                if str(key) not in parsed or parsed[str(key)] in (None, ""):
                    return False
        props = schema.get("properties")
        if isinstance(props, dict):
            for key, spec in props.items():
                if key in parsed and isinstance(spec, dict) and spec.get("type") == "string":
                    if not isinstance(parsed[key], str):
                        return False
    return all(key in parsed and parsed[key] not in (None, "") for key in required_keys)


def _valid_benchmark_semantics(
    content: str,
    required_keys: tuple[str, ...] = ("summary", "risk"),
    allowed_risks: tuple[str, ...] = (),
) -> bool:
    parsed = _parse_json_object(content)
    if parsed is None:
        return False
    for key in required_keys:
        val = parsed.get(key)
        if not isinstance(val, str):
            return False
        cleaned = val.strip()
        if not cleaned or cleaned in {"...", "n/a", "placeholder", "<summary>", "<risk>"}:
            return False
    if allowed_risks and "risk" in parsed:
        return str(parsed["risk"]).strip().lower() in {item.lower() for item in allowed_risks}
    return True


def validate_local_json_schema(schema: object) -> tuple[bool, str]:
    """Rechaza referencias $ref remotas o externas al resolver esquemas JSON locales."""
    if not isinstance(schema, dict):
        return False, "esquema JSON invalido"
    stack: list[object] = [schema]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str):
                normalized = ref.strip()
                if normalized and not normalized.startswith("#"):
                    return False, f"referencia remota o externa no permitida en esquema: {normalized}"
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return True, ""


def _normalize_benchmark_tasks(
    tasks: Sequence[BenchmarkTaskSpec | dict[str, object]] | None,
    *,
    sample_prompt: str,
) -> list[BenchmarkTaskSpec]:
    if not tasks:
        return [BenchmarkTaskSpec(task_id="default_json", prompt=sample_prompt)]
    normalized: list[BenchmarkTaskSpec] = []
    for index, raw in enumerate(tasks):
        if isinstance(raw, BenchmarkTaskSpec):
            normalized.append(raw)
            continue
        if isinstance(raw, dict):
            raw_keys = raw.get("required_keys", ("summary", "risk"))
            req_keys = (
                tuple(str(item) for item in raw_keys if str(item).strip())
                if isinstance(raw_keys, (list, tuple))
                else ("summary", "risk")
            )
            raw_risks = raw.get("allowed_risks", ())
            allowed = (
                tuple(str(item) for item in raw_risks if str(item).strip())
                if isinstance(raw_risks, (list, tuple))
                else ()
            )
            raw_schema = raw.get("schema")
            normalized.append(
                BenchmarkTaskSpec(
                    task_id=str(raw.get("task_id") or f"task_{index + 1}"),
                    prompt=str(raw.get("prompt") or sample_prompt),
                    required_keys=req_keys or ("summary", "risk"),
                    schema=raw_schema if isinstance(raw_schema, dict) else None,
                    allowed_risks=allowed,
                )
            )
    return normalized or [BenchmarkTaskSpec(task_id="default_json", prompt=sample_prompt)]
