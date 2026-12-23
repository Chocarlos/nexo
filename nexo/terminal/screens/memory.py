"""Memoria S14: fuentes reales, identidades de patron y confirmacion humana."""

from __future__ import annotations

import json
from typing import Any

from textual import on
from textual.app import ComposeResult
from textual.widgets import Button

from nexo.terminal.screens.library import CatalogSection
from nexo.terminal.screens.registry import registrar_pantalla


@registrar_pantalla
class MemorySection(CatalogSection):
    section_id = "memory"
    title = "Memoria"
    navigation_number = 7
    categories = (
        ("failures", "Fallos"),
        ("repairs", "Reparaciones"),
        ("preferences", "Preferencias"),
        ("risk", "Riesgo"),
        ("dream", "Sueno"),
        ("index", "Indice"),
    )
    shortcuts = "Tab Riel/Lista/Detalle · Enter Detalle · 7 Memoria"

    def __init__(self) -> None:
        super().__init__()
        self.patterns: list[dict[str, Any]] = []

    def action_buttons(self) -> ComposeResult:
        yield Button("Olvidar", id="memory-forget", disabled=True)
        yield Button("Dream", id="memory-dream", disabled=True)

    def load(self) -> None:
        previous = self.scope
        self._scope()
        if previous != self.scope:
            self.patterns = []
        if self.busy or self.dialog or self.closed or not self.scope:
            return
        self.state("Cargando memoria...")

        def snapshot(event: dict[str, Any]) -> None:
            raw = event.get("memory")
            self.snapshot = raw if isinstance(raw, dict) else {}
            self.show_category()
            self.state(self.notice or "Fuentes de memoria de la conversacion")
            self.enqueue(
                lambda: self.host._bridge.send("memory.action", conversation_id=self.scope, operation="status"),
                "memory.action.result",
                catalog,
            )

        def catalog(event: dict[str, Any]) -> None:
            result = event.get("result", {})
            self.patterns = [dict(row) for row in result.get("patterns", []) if isinstance(row, dict)]
            self.show_category()

        self.enqueue(
            lambda: self.host._bridge.send("memory.get", conversation_id=self.scope), "memory.snapshot", snapshot
        )

    def show_category(self) -> None:
        operational = self.snapshot.get("operational", {})
        if self.category in {"failures", "repairs", "preferences"}:
            if operational.get("available") is not True:
                rows = [{"name": "Fuente operacional no disponible", "available": False}]
            elif self.category == "preferences":
                rows = operational.get("preferences", [])
            else:
                kind = "failure" if self.category == "failures" else "repair"
                key = "signature" if kind == "failure" else "change"
                rows = []
                for item in operational.get(self.category, []):
                    identity = next(
                        (
                            p["id"]
                            for p in self.patterns
                            if p.get("kind") == kind
                            and p.get("module") == item.get("module")
                            and p.get("summary") == item.get(key)
                        ),
                        None,
                    )
                    rows.append({**item, **({"id": identity} if identity else {})})
        elif self.category == "risk":
            rows = self.snapshot.get("risk", [])
        else:
            raw = self.snapshot.get(self.category)
            rows = (
                [{"name": "Fuente disponible" if raw.get("available") is True else "Fuente no disponible", **raw}]
                if isinstance(raw, dict)
                else []
            )
        self.paint_rows([dict(row) for row in rows if isinstance(row, dict)])

    def update_actions(self) -> None:
        super().update_actions()
        row = self.selected()
        blocked = self.busy or self.dialog or not self.scope
        self.query_one("#memory-forget", Button).disabled = (
            blocked or self.category not in {"failures", "repairs"} or not row or not isinstance(row.get("id"), str)
        )
        self.query_one("#memory-dream", Button).disabled = (
            blocked or self.snapshot.get("dream", {}).get("available") is not True
        )

    @on(Button.Pressed, "#memory-forget")
    def forget(self) -> None:
        row = self.selected()
        if row and not self.query_one("#memory-forget", Button).disabled:
            self.perform("forget", str(row["id"]), dict(row))

    @on(Button.Pressed, "#memory-dream")
    def dream(self) -> None:
        if not self.query_one("#memory-dream", Button).disabled:
            self.perform("dream", "", dict(self.snapshot.get("dream", {})))

    def perform(self, operation: str, pattern_id: str, detail: dict[str, Any]) -> None:
        if self.busy or self.dialog:
            return
        scope = self.scope
        fields = {"pattern_id": pattern_id} if operation == "forget" else {}

        def prepared(event: dict[str, Any]) -> None:
            result = event.get("result")
            if (
                not isinstance(result, dict)
                or result.get("status") != "approval_required"
                or result.get("operation") != operation
            ):
                self.state("Confirmacion de memoria no disponible", error=True)
                return
            frozen = json.loads(json.dumps(result))
            plan = {
                **frozen,
                "objetivo": detail,
                "consecuencia": "Se perdera este patron exacto de memoria"
                if operation == "forget"
                else "Dream modificara la memoria aprendida del proyecto",
            }

            def commit(typed: str) -> None:
                self.enqueue(
                    lambda: self.host._bridge.send(
                        "memory.action",
                        conversation_id=scope,
                        operation=operation,
                        **fields,
                        approval_id=frozen["approval_id"],
                        confirmation_token=typed,
                    ),
                    "memory.action.result",
                    self._changed,
                )

            self.confirm_plan("Confirmar operacion de memoria", plan, commit)

        self.enqueue(
            lambda: self.host._bridge.send("memory.action", conversation_id=scope, operation=operation, **fields),
            "memory.action.result",
            prepared,
        )

    def _changed(self, event: dict[str, Any]) -> None:
        result = event.get("result", {})
        if result.get("status") != "ok":
            self.state("Resultado desconocido; actualiza memoria", error=True)
            return
        self.notice = str(result.get("summary", "Operacion confirmada"))
        self.load()
