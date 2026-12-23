"""Contador local de uso para limites comerciales de licencia.

Persiste un contador mensual de exports de reports en ``usage.json``,
junto al artefacto de licencia (``license.json`` / ``installation.json``).
El diseno es fail-open: cualquier corrupcion, shape invalido o error de
E/S degrada a conteo cero (lectura) o a valor en memoria (escritura),
sin bloquear nunca la generacion de reports.

Shape del archivo:
    {"schema": "nexo.license_usage", "version": 1,
     "report_exports": {"month": "2026-07", "count": 3}}

Las claves extra de un archivo valido (objeto JSON) se preservan al
reescribir; si el archivo no es un objeto JSON se reescribe el shape
canonico completo.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from nexo.licensing import default_license_path

USAGE_SCHEMA = "nexo.license_usage"
USAGE_VERSION = 1
USAGE_FILE_NAME = "usage.json"

# Lock de proceso compartido por TODAS las instancias: el runtime puede
# construir mas de un store sobre el mismo usage.json (un ReportGenerator por
# superficie), y un lock por instancia dejaria el check+increment de
# try_reserve_report_export con TOCTOU entre instancias. La concurrencia
# entre PROCESOS queda fuera del threat model (contador best-effort,
# fail-open, honest gating).
_PROCESS_LOCK = threading.RLock()


class LicenseUsageStore:
    """Contador mensual local de exports de reports (thread-safe, fail-open)."""

    def __init__(
        self,
        usage_path: Path | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.usage_path = (
            Path(usage_path) if usage_path is not None else default_license_path().with_name(USAGE_FILE_NAME)
        )
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = _PROCESS_LOCK

    def month_key(self) -> str:
        """Clave "YYYY-MM" del mes actual en UTC segun el clock inyectado."""
        now = self._clock()
        if now.tzinfo is not None:
            now = now.astimezone(timezone.utc)
        return f"{now.year:04d}-{now.month:02d}"

    def report_exports_this_month(self) -> int:
        """Lee el contador del mes actual desde disco; nunca lanza.

        Cualquier error de lectura, corrupcion, shape invalido o mes
        distinto al actual devuelve 0 (fail-open).
        """
        with self._lock:
            return self._count_for_month(self._read_document(), self.month_key())

    def record_report_export(self) -> int:
        """Incrementa el contador del mes actual y persiste de forma atomica.

        Si cambio el mes, el contador se resetea antes de incrementar. La
        escritura usa tmp + replace; ante OSError no crashea y devuelve el
        valor incrementado en memoria (records sucesivos con escritura
        persistentemente rota releen el archivo, por lo que pueden repetir
        valor: consecuencia aceptada del diseno fail-open).
        """
        with self._lock:
            document = self._read_document()
            month = self.month_key()
            count = self._count_for_month(document, month) + 1
            document["schema"] = USAGE_SCHEMA
            document["version"] = USAGE_VERSION
            document["report_exports"] = {"month": month, "count": count}
            self._write_document(document)
            return count

    def try_reserve_report_export(self, limit: int | None) -> tuple[bool, int]:
        """Reserva atomica de un export contra el limite mensual.

        ``limit`` None o negativo significa sin limite (convencion
        enterprise: -1 = ilimitado): incrementa siempre y devuelve
        ``(True, nuevo_count)``. Si el conteo del mes ya alcanzo ``limit``
        devuelve ``(False, count_actual)`` sin incrementar. Si hay margen
        incrementa, persiste y devuelve ``(True, nuevo_count)``. Fail-open
        ante OSError de escritura (igual que ``record_report_export``): la
        reserva se considera concedida con el valor en memoria. Todo ocurre
        bajo ``self._lock`` para que check+increment sea una sola seccion
        critica (cierra el TOCTOU de leer el contador fuera del lock).
        """
        with self._lock:
            document = self._read_document()
            month = self.month_key()
            count = self._count_for_month(document, month)
            if limit is not None and limit >= 0 and count >= limit:
                return False, count
            count += 1
            document["schema"] = USAGE_SCHEMA
            document["version"] = USAGE_VERSION
            document["report_exports"] = {"month": month, "count": count}
            self._write_document(document)
            return True, count

    def _read_document(self) -> dict[str, object]:
        try:
            raw = json.loads(self.usage_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(key): value for key, value in raw.items()}

    @staticmethod
    def _count_for_month(document: dict[str, object], month: str) -> int:
        exports = document.get("report_exports")
        if not isinstance(exports, dict):
            return 0
        if exports.get("month") != month:
            return 0
        count = exports.get("count")
        if isinstance(count, bool) or not isinstance(count, int):
            return 0
        return max(count, 0)

    def _write_document(self, document: dict[str, object]) -> None:
        # Mismo patron atomico que LicenseStore.save_document, pero fail-open:
        # el contador de uso nunca debe bloquear la generacion de reports.
        try:
            self.usage_path.parent.mkdir(parents=True, exist_ok=True)
            rendered = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
            tmp_path = self.usage_path.with_suffix(self.usage_path.suffix + ".tmp")
            tmp_path.write_text(rendered + "\n", encoding="utf-8")
            tmp_path.replace(self.usage_path)
        except OSError:
            pass


def default_license_usage_store() -> LicenseUsageStore:
    """Store de uso en la ruta por defecto (junto a license.json)."""
    return LicenseUsageStore()
