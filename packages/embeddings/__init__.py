"""Embedding providers behind one interface. The hashing provider is deterministic and local."""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections.abc import Sequence
from functools import lru_cache
from typing import Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.core.config import Settings, SourcePolicy
from packages.llm.interfaces import LLMConfigurationError
from packages.storage.models.analysis import CodeChunkRow, EmbeddingRow

_TOKEN_RE = re.compile(r"[A-Za-z]+|\d+")
_CAMEL_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
_STOP = {
    "the",
    "a",
    "an",
    "of",
    "to",
    "in",
    "is",
    "are",
    "and",
    "or",
    "for",
    "this",
    "that",
    "return",
    "new",
    "public",
    "private",
    "void",
    "static",
    "final",
    "class",
    "import",
    "package",
    "where",
    "which",
    "what",
    "how",
    "does",
    "do",
    "with",
    "by",
    "from",
    "into",
    "handled",
    "implemented",
    "located",
    "find",
    "code",
    "logic",
    "we",
    "it",
}
_SUFFIXES = ("ations", "ation", "ings", "ing", "ers", "er", "ed", "es", "s")


def stem(token: str) -> str:
    """Very light suffix stripping so `processing`, `processed`, `processes` share `process`."""
    if token.endswith(("sses", "xes", "zes", "ches", "shes")) and len(token) >= 6:
        return token[:-2]
    for suffix in _SUFFIXES:
        if suffix == "es":
            continue
        if suffix == "s" and token.endswith(("ss", "us", "is")):
            continue
        if len(token) - len(suffix) >= 4 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


class EmbeddingProvider(Protocol):
    model_name: str
    dimensions: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def tokenize(text: str) -> list[str]:
    """Identifier-aware tokens: splits camelCase/snake_case, lowercases, stems, drops stop words."""
    out: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        parts = _CAMEL_RE.findall(raw) or [raw]
        for p in parts:
            p = p.lower()
            if len(p) > 1 and p not in _STOP:
                out.append(stem(p))
    return out


class HashingEmbeddingProvider:
    """Feature-hashed bag of identifier tokens (plus bigrams), L2-normalized. No network, fully
    reproducible; quality is lexical-semantic rather than neural, which is documented."""

    def __init__(self, dimensions: int = 256) -> None:
        self.dimensions = dimensions
        self.model_name = f"hashing-v1-{dimensions}"
        self._feature_index = lru_cache(maxsize=32768)(self._index)

    def _index(self, token: str) -> tuple[int, float]:
        h = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % self.dimensions
        sign = 1.0 if h[4] & 1 else -1.0
        return idx, sign

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dimensions
            tokens = tokenize(text)
            features = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:], strict=False)]
            for f in features:
                idx, sign = self._feature_index(f)
                vec[idx] += sign
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            vectors.append([round(x / norm, 6) for x in vec])
        return vectors


class OpenAIEmbeddingProvider:
    def __init__(
        self, *, api_key: str, model: str, dimensions: int, base_url: str | None = None, timeout: float = 60.0
    ) -> None:
        if not api_key or not model:
            raise LLMConfigurationError("LLM_API_KEY and EMBEDDING_MODEL are required for openai embeddings")
        self.model_name = model
        self.dimensions = dimensions
        self._url = (base_url or "https://api.openai.com/v1").rstrip("/") + "/embeddings"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._timeout = timeout

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        with httpx.Client(timeout=self._timeout) as client:
            response = client.post(
                self._url,
                headers=self._headers,
                json={"model": self.model_name, "input": list(texts), "dimensions": self.dimensions},
            )
            response.raise_for_status()
            data = sorted(response.json()["data"], key=lambda d: d["index"])
            return [d["embedding"] for d in data]


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_provider == "hashing":
        return HashingEmbeddingProvider(settings.embedding_dimensions)
    if settings.embedding_provider == "openai":
        if settings.llm_source_policy is not SourcePolicy.SOURCE_ALLOWED:
            raise LLMConfigurationError("OpenAI embeddings require LLM_SOURCE_POLICY=SOURCE_ALLOWED")
        return OpenAIEmbeddingProvider(
            api_key=settings.llm_api_key.get_secret_value() if settings.llm_api_key else "",
            model=settings.embedding_model or "",
            dimensions=settings.embedding_dimensions,
            base_url=settings.llm_base_url,
        )
    raise LLMConfigurationError(f"unknown embedding provider {settings.embedding_provider!r}")


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))  # inputs are L2-normalized


def embed_chunks(
    session: Session,
    provider: EmbeddingProvider,
    repository_id: uuid.UUID,
    revision_id: uuid.UUID,
    chunks: list[CodeChunkRow],
    *,
    batch_size: int = 64,
) -> dict[str, int]:
    """Embed chunks, reusing vectors for identical (content_hash, model) from earlier revisions."""
    hashes = list({c.content_hash for c in chunks})
    reusable: dict[str, list] = {}
    for start in range(0, len(hashes), 500):
        batch = hashes[start : start + 500]
        rows = session.execute(
            select(EmbeddingRow.content_hash, EmbeddingRow.vector).where(
                EmbeddingRow.repository_id == repository_id,
                EmbeddingRow.revision_id != revision_id,
                EmbeddingRow.embedding_model == provider.model_name,
                EmbeddingRow.content_hash.in_(batch),
            )
        ).all()
        reusable.update({h: v for h, v in rows})
    to_embed = [c for c in chunks if c.content_hash not in reusable]
    computed: dict[str, list[float]] = {}
    for start in range(0, len(to_embed), batch_size):
        batch = to_embed[start : start + batch_size]
        for c, vec in zip(batch, provider.embed([c.content for c in batch]), strict=True):
            computed[c.content_hash] = vec
    rows_out = []
    for c in chunks:
        vec = reusable.get(c.content_hash) or computed.get(c.content_hash)
        if vec is None:
            continue
        rows_out.append(
            EmbeddingRow(
                code_chunk_id=c.id,
                repository_id=repository_id,
                revision_id=revision_id,
                embedding_model=provider.model_name,
                dimensions=provider.dimensions,
                content_hash=c.content_hash,
                vector=vec,
            )
        )
    session.add_all(rows_out)
    session.flush()
    return {
        "embeddings": len(rows_out),
        "embeddings_reused": len(chunks) - len(to_embed),
        "embeddings_computed": len(to_embed),
    }
