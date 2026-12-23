"""Pruebas de LspManager.hover con Python, TypeScript, CodeGraph y degradacion offline (I9.2)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend, GraphConfig
from nexo.lsp.capabilities import LspCapabilityDetector
from nexo.lsp.manager import LspManager
from nexo.risk_policy import ProjectRiskPolicy


def test_hover_python_and_typescript_offline_ast_and_graph(tmp_path: Path) -> None:
    py_file = tmp_path / "mod.py"
    py_file.write_text(
        'def suma(a: int, b: int) -> int:\n    """Suma dos enteros y devuelve el total."""\n    return a + b\n\nx = suma(1, 2)\n',
        encoding="utf-8",
    )
    ts_file = tmp_path / "util.ts"
    ts_file.write_text(
        "/** Formatea el nombre del usuario para mostrar. */\n"
        "export function formatUser(name: string): string {\n"
        "  return name.trim();\n"
        "}\n",
        encoding="utf-8",
    )

    inventory = SimpleNamespace(
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=tmp_path)),
        snapshot=SimpleNamespace(
            files=[SimpleNamespace(path="mod.py", content_hash=""), SimpleNamespace(path="util.ts", content_hash="")]
        ),
    )
    graph = CodeKnowledgeGraph(
        backend=DictGraphBackend(),
        config=GraphConfig(backend_pref="dict"),
        inventory=inventory,  # type: ignore[arg-type]
    )
    graph.build_from_inventory()
    detector = LspCapabilityDetector(which=lambda _name: None)
    manager = LspManager(tmp_path, detector=detector, code_graph=graph)

    py_def = manager.hover("mod.py", 1, 5)
    assert py_def.available is True
    assert py_def.kind == "hover"
    assert isinstance(py_def.payload, tuple) and len(py_def.payload) == 1
    assert "def suma(a: int, b: int) -> int" in py_def.payload[0]["signature"]
    assert "Suma dos enteros" in py_def.payload[0]["documentation"]
    assert "ast" in py_def.payload[0]["source"]
    assert py_def.to_dict()["payload"][0]["symbol"] == "suma"  # type: ignore[index]

    # Hover sobre llamada `suma` en linea 5 tambien resuelve la definicion
    py_call = manager.hover("mod.py", 5, 5)
    assert py_call.available is True
    assert py_call.payload[0]["symbol"] == "suma"

    ts_res = manager.hover("util.ts", 2, 18)
    assert ts_res.available is True
    assert isinstance(ts_res.payload, tuple) and len(ts_res.payload) == 1
    assert "function formatUser(name: string): string" in ts_res.payload[0]["signature"]
    assert "Formatea el nombre" in ts_res.payload[0]["documentation"]
    assert "ts-analyzer" in ts_res.payload[0]["source"]


def test_hover_uses_injected_lsp_provider_and_respects_unsupported_or_missing(tmp_path: Path) -> None:
    (tmp_path / "data.bin").write_bytes(b"\x00\x01\x02")
    (tmp_path / "empty.py").write_text("# solo comentarios\n", encoding="utf-8")

    class _FakeLspHover:
        def get_hover(self, target: Path, rel: str, line: int, column: int) -> dict[str, object] | None:
            del target, line, column
            if rel == "srv.py":
                return {
                    "symbol": "compute",
                    "kind": "function",
                    "signature": "def compute() -> float",
                    "documentation": "Calculo desde servidor LSP.",
                    "source": "lsp:pyright",
                }
            return None

    (tmp_path / "srv.py").write_text("def compute():\n    return 1.0\n", encoding="utf-8")
    manager = LspManager(
        tmp_path,
        detector=LspCapabilityDetector(which=lambda _name: None),
        hover_provider=_FakeLspHover(),
    )

    lsp_hit = manager.hover("srv.py", 1, 5)
    assert lsp_hit.available is True
    assert lsp_hit.payload[0]["source"] == "lsp:pyright"

    unsupported = manager.hover("data.bin", 1, 1)
    assert unsupported.available is False
    assert unsupported.payload == ()
    assert "no soportado" in unsupported.fallback_reason.lower()

    no_symbol = manager.hover("empty.py", 1, 2)
    assert no_symbol.available is False
    assert no_symbol.fallback_reason


def test_hover_does_not_escape_workspace_or_run_untrusted_host_binary(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text('def ok() -> None:\n    """Seguro."""\n    return None\n', encoding="utf-8")
    called: list[str] = []

    def _which(name: str) -> str | None:
        called.append(name)
        return None

    manager = LspManager(
        tmp_path,
        detector=LspCapabilityDetector(which=_which),
        risk_policy=ProjectRiskPolicy.load(tmp_path, risk_profile="untrusted"),
    )
    escape = manager.hover("../outside.py", 1, 1)
    assert escape.available is False
    local = manager.hover("app.py", 1, 5)
    assert local.available is True
