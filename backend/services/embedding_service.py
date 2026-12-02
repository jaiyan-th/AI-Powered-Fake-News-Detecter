"""
Embedding Service using FastEmbed (ONNX Runtime)
Provides lightweight, high-speed 384-dimensional dense vector embeddings.
Strictly used for semantic retrieval in RAG (NO ML classification).
"""

import logging
from threading import Lock, Thread
from typing import List
import numpy as np
from backend.core.config import settings

logger = logging.getLogger("news_verification.embedding_service")


class EmbeddingService:
    def __init__(self, model_name: str = None):
        self.model_name = model_name or settings.EMBEDDING_MODEL
        self._model = None
        self._initialized = False
        self._warming = False
        self._init_lock = Lock()

    def warm_up_async(self) -> None:
        """Start FastEmbed initialization in a daemon thread so startup/requests never block."""
        if self._initialized or self._warming:
            return
        self._warming = True
        Thread(target=self._lazy_init, daemon=True, name="fastembed-warmup").start()

    def _lazy_init(self, non_blocking: bool = False):
        if self._initialized:
            return
        acquired = self._init_lock.acquire(blocking=not non_blocking)
        if not acquired:
            return
        try:
            if self._initialized:
                return
            try:
                from fastembed import TextEmbedding
                self._model = TextEmbedding(model_name=self.model_name)
                logger.info("FastEmbed embedding model initialized: %s", self.model_name)
            except Exception as exc:
                logger.warning("FastEmbed initialization failed: %s. Fallback vector mode enabled.", exc)
            self._initialized = True
            self._warming = False
        finally:
            self._init_lock.release()

    def _lexical_fallback(self, text: str) -> List[float]:
        import re
        words = set(re.findall(r"\b\w+\b", text.lower()))
        vec = np.zeros(settings.EMBEDDING_DIM, dtype=np.float32)
        for w in words:
            idx = abs(hash(w)) % settings.EMBEDDING_DIM
            vec[idx] += 1.0
        norm = np.linalg.norm(vec)
        return (vec / norm).tolist() if norm > 0 else [0.0] * settings.EMBEDDING_DIM

    def embed_text(self, text: str) -> List[float]:
        """Generate embedding vector for a single string without blocking on warm-up."""
        if not text or not text.strip():
            return [0.0] * settings.EMBEDDING_DIM
        if self._warming and not self._initialized:
            return self._lexical_fallback(text)

        self._lazy_init(non_blocking=True)
        if self._model:
            try:
                embeddings = list(self._model.embed([text]))
                return embeddings[0].tolist()
            except Exception as e:
                logger.error(f"Embedding generation error: {e}")

        return self._lexical_fallback(text)

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """Generate embeddings for a list of strings efficiently."""
        if not texts:
            return []
        if self._warming and not self._initialized:
            return [self._lexical_fallback(t) for t in texts]

        self._lazy_init(non_blocking=True)
        if self._model:
            try:
                embeddings = list(self._model.embed(texts))
                return [emb.tolist() for emb in embeddings]
            except Exception as e:
                logger.error(f"Batch embedding generation error: {e}")

        return [self.embed_text(t) for t in texts]
