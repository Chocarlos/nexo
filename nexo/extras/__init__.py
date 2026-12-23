"""Optional, integrity-checked runtime extras."""

from nexo.extras.availability import OptionalExtraUnavailable, require_extra
from nexo.extras.catalog import EXTRA_CATALOG, ExtraCatalogEntry, catalog_entry
from nexo.extras.manager import ExtraManager, ExtraManifest, ExtraRecord

__all__ = [
    "EXTRA_CATALOG",
    "ExtraCatalogEntry",
    "ExtraManager",
    "ExtraManifest",
    "ExtraRecord",
    "OptionalExtraUnavailable",
    "catalog_entry",
    "require_extra",
]
