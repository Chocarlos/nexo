from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexo.storage import atomic_write_json

TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./-]{1,40}")
_IMPORT_NOT_TRIED = object()
_sentence_transformer_class: object | None = _IMPORT_NOT_TRIED
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class EmbeddingStatus:
    backend: str
    model_name: str
    available: bool
    detail: str = ""


class BaseEmbeddingBackend:
    name = "base"

    def encode(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError


class HashEmbeddingBackend(BaseEmbeddingBackend):
    name = "hash"

    def __init__(self, *, dimensions: int = 128) -> None:
        self.dimensions = dimensions

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [self._encode_one(text) for text in texts]

    def _encode_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for token in TOKEN_RE.findall(text.lower()):
            digest = hashlib.md5(token.encode("utf-8")).hexdigest()
            index = int(digest[:8], 16) % self.dimensions
            vector[index] += 1.0
        return _normalize(vector)


class SentenceTransformerBackend(BaseEmbeddingBackend):
    name = "sentence-transformers"

    def __init__(self, model_name: str, *, cache_dir: Path | None = None, allow_download: bool = False) -> None:
        sentence_transformer_cls = _try_import_sentence_transformers()
        if sentence_transformer_cls is None:
            raise ModuleNotFoundError("sentence-transformers no esta instalado.")
        self.model_name = model_name
        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("SENTENCE_TRANSFORMERS_HOME", str(cache_dir))
        # Local-first (NEXO-AUDIT-010): por defecto cache-only/offline. Descargar el
        # modelo del hub remoto es egress de red y debe ser opt-in explicito
        # (allow_download / EMBEDDING_ALLOW_DOWNLOAD); sin cache local el constructor
        # levanta excepcion y LocalEmbeddingStore cae al backend hash (sin red).
        self.model = sentence_transformer_cls(model_name, local_files_only=not allow_download)

    def encode(self, texts: list[str]) -> list[list[float]]:
        raw_vectors = self.model.encode(texts, normalize_embeddings=True)
        return [list(map(float, vector)) for vector in raw_vectors]


class LocalEmbeddingStore:
    def __init__(
        self,
        *,
        embeddings_dir: Path,
        cache_dir: Path | None = None,
        model_name: str,
        enabled: bool,
        max_chars: int,
        allow_download: bool = False,
    ) -> None:
        self.embeddings_dir = embeddings_dir
        self.cache_dir = cache_dir
        self.model_name = model_name
        self.enabled = enabled
        self.max_chars = max_chars
        # Local-first (NEXO-AUDIT-010): cache-only por defecto; descarga opt-in.
        self.allow_download = allow_download
        self.embeddings_dir.mkdir(parents=True, exist_ok=True)
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._query_cache: dict[str, list[float]] = {}
        self._backend_cache: dict[str, BaseEmbeddingBackend] = {}
        self._status_cache: dict[str, EmbeddingStatus] = {}

    def similarity(self, *, query: str, cache_key: str, text: str) -> float:
        if not self.enabled:
            return 0.0
        normalized_text = text.strip()
        if not normalized_text:
            return 0.0
        query_vector = self._query_vector(query)
        content_vector = self._content_vector(cache_key, normalized_text)
        if not query_vector or not content_vector:
            return 0.0
        return _cosine_similarity(query_vector, content_vector)

    def status(self) -> EmbeddingStatus:
        if not self.enabled:
            return EmbeddingStatus(backend="disabled", model_name=self.model_name, available=False)
        return self._backend_status()

    def _query_vector(self, query: str) -> list[float]:
        cache_key = hashlib.md5(query.encode("utf-8")).hexdigest()
        if cache_key not in self._query_cache:
            self._query_cache[cache_key] = self._backend().encode([self._clip(query)])[0]
        return self._query_cache[cache_key]

    def _content_vector(self, cache_key: str, text: str) -> list[float]:
        backend = self._backend()
        fingerprint = hashlib.md5(self._clip(text).encode("utf-8")).hexdigest()
        target = self.embeddings_dir / f"{hashlib.md5(f'{self.model_name}:{cache_key}'.encode()).hexdigest()}.json"
        if target.exists():
            try:
                payload = json.loads(target.read_text(encoding="utf-8", errors="replace"))
                if (
                    isinstance(payload, dict)
                    and payload.get("model_name") == self.model_name
                    and payload.get("backend") == backend.name
                    and payload.get("content_hash") == fingerprint
                    and isinstance(payload.get("vector"), list)
                ):
                    return [float(value) for value in payload["vector"]]
            except (OSError, TypeError, ValueError):
                LOGGER.warning("Cache de embeddings corrupto ignorado: %s", target.name)

        vector = backend.encode([self._clip(text)])[0]
        payload = {
            "cache_key": cache_key,
            "model_name": self.model_name,
            "content_hash": fingerprint,
            "backend": backend.name,
            "vector": vector,
        }
        atomic_write_json(target, payload, indent=None)
        return vector

    def _backend(self) -> BaseEmbeddingBackend:
        if self.model_name in self._backend_cache:
            return self._backend_cache[self.model_name]
        try:
            backend = SentenceTransformerBackend(
                self.model_name, cache_dir=self.cache_dir, allow_download=self.allow_download
            )
            status = EmbeddingStatus(
                backend=backend.name,
                model_name=self.model_name,
                available=True,
                detail="backend semantico activo",
            )
        except Exception as exc:  # pragma: no cover - depende del entorno local
            backend = HashEmbeddingBackend()
            status = EmbeddingStatus(
                backend=backend.name,
                model_name=self.model_name,
                available=True,
                detail=f"fallback hash activado: {exc}",
            )
        self._backend_cache[self.model_name] = backend
        self._status_cache[self.model_name] = status
        return backend

    def _backend_status(self) -> EmbeddingStatus:
        if self.model_name not in self._status_cache:
            self._backend()
        return self._status_cache[self.model_name]

    def _clip(self, text: str) -> str:
        return text[: self.max_chars]


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0:
        return vector
    return [value / norm for value in vector]


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot_product = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(value * value for value in left))
    norm_right = math.sqrt(sum(value * value for value in right))
    if norm_left <= 0 or norm_right <= 0:
        return 0.0
    return max(-1.0, min(1.0, dot_product / (norm_left * norm_right + 1e-9)))


def _try_import_sentence_transformers() -> Any:
    global _sentence_transformer_class
    if sys.version_info < (3, 11):
        raise RuntimeError("El extra semantic requiere Python 3.11 o posterior.")
    if _sentence_transformer_class is _IMPORT_NOT_TRIED:
        try:
            from sentence_transformers import SentenceTransformer
        except ModuleNotFoundError:  # pragma: no cover - depende del entorno
            _sentence_transformer_class = None
        else:  # pragma: no cover - depende del entorno
            _sentence_transformer_class = SentenceTransformer
    return _sentence_transformer_class
