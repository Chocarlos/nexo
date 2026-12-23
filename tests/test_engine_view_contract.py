"""NX-15: contrato EngineView + acceso fail-closed del engine en los handlers.

Antes los handlers hacian getattr(engine, "attr", None): un rename del engine
degradaba a payload vacio en silencio. Ahora un engine PRESENTE que no declara
un atributo esperado levanta (contrato roto), mientras que engine=None (workspace
cerrado) sigue siendo un estado legitimo que degrada.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.http_handlers.engine_view import EngineView, require_engine_attr
from nexo.http_handlers.payloads import HttpPayloadMixin

_ENGINE_ATTRS = (
    "model_registry",
    "tool_registry",
    "model_caller",
    "model_config_manager",
    "patcher",
    "code_graph",
    "settings",
    "agent_runtime",
)


class RequireEngineAttrTests(unittest.TestCase):
    def test_none_engine_returns_none(self) -> None:
        self.assertIsNone(require_engine_attr(None, "model_registry"))

    def test_present_attr_is_returned(self) -> None:
        engine = SimpleNamespace(model_registry="R")
        self.assertEqual(require_engine_attr(engine, "model_registry"), "R")

    def test_present_but_none_returns_none(self) -> None:
        engine = SimpleNamespace(model_registry=None)
        self.assertIsNone(require_engine_attr(engine, "model_registry"))

    def test_missing_attr_fails_closed(self) -> None:
        engine = SimpleNamespace()  # engine presente pero sin el atributo
        with self.assertRaises(RuntimeError):
            require_engine_attr(engine, "model_registry")


class _Handler(HttpPayloadMixin):
    """Handler minimo para ejercer los accessors del mixin."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.runtime = None
        self.workspace_root = None
        self.model_registry = "handler-registry-fallback"
        self.tool_registry = None
        self.model_routing_policy = None


class HandlerEngineAccessTests(unittest.TestCase):
    def test_missing_engine_attr_raises_in_accessor(self) -> None:
        handler = _Handler(SimpleNamespace())  # engine presente, sin patcher/registry
        with self.assertRaises(RuntimeError):
            handler._active_risk_policy()
        with self.assertRaises(RuntimeError):
            handler._model_registry()

    def test_none_engine_degrades_to_handler_fallback(self) -> None:
        handler = _Handler(None)  # workspace cerrado: estado legitimo
        self.assertEqual(handler._model_registry(), "handler-registry-fallback")
        self.assertIsNone(handler._model_caller())


class EngineViewProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"engview-{uuid4().hex}"
        (self.root / ".git").mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_real_engine_satisfies_engine_view(self) -> None:
        engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)
        self.assertIsInstance(engine, EngineView)
        for attr in _ENGINE_ATTRS:
            self.assertTrue(hasattr(engine, attr), f"el engine real no expone {attr!r}")

    def test_partial_fake_is_not_engine_view(self) -> None:
        self.assertNotIsInstance(SimpleNamespace(model_registry=1), EngineView)


if __name__ == "__main__":
    unittest.main()
