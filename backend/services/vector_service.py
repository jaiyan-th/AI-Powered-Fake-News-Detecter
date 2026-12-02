"""
Enhanced Semantic Vector Search Service
Implements token-aware passage chunking (250-350 tokens with overlap), FastEmbed dense vectors,
cosine similarity scoring with credibility-tier weighting, and rich chunk metadata preservation.
"""

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List

import numpy as np

from backend.services.embedding_service import EmbeddingService

logger = logging.getLogger("news_verification.vector_service")

CREDIBILITY_BOOSTS = {
    "WIRE_AND_PRIMARY_AGENCY": 0.06,
    "INSTITUTIONAL_OFFICIAL": 0.06,
    "MAJOR_INTERNATIONAL_BROADCASTER": 0.05,
    "NATIONAL_REPUTABLE_BROADCASTER": 0.04,
    "ESTABLISHED_NEWS_ORGANIZATION": 0.03,
    "REGIONAL_ESTABLISHED": 0.02,
    "STANDARD_NEWS": 0.0,
    "GENERAL_WEB_SOURCE": 0.0,
    "UNKNOWN_OR_UNTIERED": -0.02,
    "USER_GENERATED_OR_SOCIAL": -0.05,
}


class VectorSearchService:
    def __init__(self, embedding_service: EmbeddingService):
        self.embedding_service = embedding_service
        self._store: Dict[str, List[Dict[str, Any]]] = {}

    def is_available(self) -> bool:
        """In-memory vector search engine is always available."""
        return True

    def search(self, verification_id, articles, query_text, top_k):
        """Use a request-scoped index and release its vectors after retrieval."""
        try:
            self.index_evidence(verification_id, articles, query_text=query_text)
            return self.retrieve_relevant_evidence(query_text, verification_id, top_k)
        finally:
            self._store.pop(verification_id, None)

    def _split_into_chunks(
        self, text: str, target_words: int = 220, overlap_words: int = 40
    ) -> List[str]:
        """
        Split article text into overlapping token-aware passages (~250-320 tokens)
        respecting sentence boundaries and FastEmbed's 512-token limit.
        """
        if not text:
            return []

        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if len(s.strip()) >= 20]
        if not sentences:
            clean = text.strip()
            return [clean[:1200]] if len(clean) >= 20 else []

        chunks: List[str] = []
        current_sents: List[str] = []
        current_words = 0

        for sent in sentences:
            sent_words = len(sent.split())
            if current_sents and (current_words + sent_words) > target_words:
                chunks.append(" ".join(current_sents)[:1400])
                # Build overlap tail from recent sentences
                overlap_sents: List[str] = []
                overlap_count = 0
                for prev in reversed(current_sents):
                    pw = len(prev.split())
                    if overlap_count + pw > overlap_words:
                        break
                    overlap_sents.insert(0, prev)
                    overlap_count += pw
                current_sents = overlap_sents
                current_words = overlap_count

            current_sents.append(sent)
            current_words += sent_words
            if len(chunks) >= 6:
                break

        if current_sents and len(chunks) < 6:
            chunks.append(" ".join(current_sents)[:1400])

        return chunks

    def index_evidence(self, verification_id: str, articles: List[Dict[str, Any]], query_text: str = "") -> int:
        """
        Embed and index normalized articles with two-stage re-ranking:
        1. Fast batch headline similarity re-ranking across ALL retrieved articles.
        2. Token-aware passage chunk embedding for the top relevant newsrooms.
        """
        if not articles:
            return 0

        now_iso = datetime.now(timezone.utc).isoformat()
        if verification_id not in self._store:
            self._store[verification_id] = []

        if query_text and len(articles) > 1:
            q_vec = np.array(self.embedding_service.embed_text(query_text), dtype=np.float32)
            q_norm = np.linalg.norm(q_vec)
            titles = [a.get("title", "") for a in articles]
            title_embeddings = self.embedding_service.embed_batch(titles)

            scored_candidates = []
            for art, t_emb in zip(articles, title_embeddings):
                t_arr = np.array(t_emb, dtype=np.float32)
                t_norm = np.linalg.norm(t_arr)
                sim = float(np.dot(q_vec, t_arr) / (q_norm * t_norm)) if (q_norm > 0 and t_norm > 0) else 0.0
                tier = art.get("credibility_tier", "")
                boost = 0.05 if tier in ("WIRE_AND_PRIMARY_AGENCY", "ESTABLISHED_NEWS_ORGANIZATION", "INSTITUTIONAL_OFFICIAL") else 0.0
                scored_candidates.append((sim + boost, art))

            scored_candidates.sort(key=lambda x: x[0], reverse=True)
            target_articles = [item[1] for item in scored_candidates[:20]]
        else:
            target_articles = articles[:20]

        all_texts_to_embed: List[str] = []
        chunk_map: List[tuple[int, int, str]] = []

        for art_idx, art in enumerate(target_articles):
            title = (art.get("title") or "").strip()
            content = (art.get("content") or "").strip()
            passages = self._split_into_chunks(content)
            chunks = [title] + passages if title else passages

            for chunk_idx, chunk in enumerate(chunks):
                all_texts_to_embed.append(chunk)
                chunk_map.append((art_idx, chunk_idx, chunk))

        embeddings = self.embedding_service.embed_batch(all_texts_to_embed)

        article_chunks: Dict[int, List[Dict[str, Any]]] = {}
        for (art_idx, chunk_idx, chunk_text), emb in zip(chunk_map, embeddings):
            article_chunks.setdefault(art_idx, []).append({
                "chunk_index": chunk_idx,
                "text": chunk_text,
                "vector": emb,
            })

        for art_idx, art in enumerate(target_articles):
            chunks = article_chunks.get(art_idx, [])
            if not chunks:
                continue

            self._store[verification_id].append({
                "chunks": chunks,
                "payload": {
                    "verification_id": verification_id,
                    "article_id": art.get("article_id"),
                    "source_name": art.get("source_name"),
                    "domain": art.get("domain"),
                    "title": art.get("title"),
                    "url": art.get("url"),
                    "canonical_url": art.get("canonical_url") or art.get("url"),
                    "published_at": art.get("published_at"),
                    "retrieved_at": art.get("retrieved_at") or now_iso,
                    "indexed_at": now_iso,
                    "extraction_method": art.get("extraction_method", "search_snippet"),
                    "extraction_status": art.get("extraction_status", "SNIPPET_ONLY"),
                    "evidence_quality": art.get("evidence_quality", "SNIPPET_ONLY"),
                    "credibility_tier": art.get("credibility_tier", "STANDARD_NEWS"),
                    "credibility_label": art.get("credibility_label", "Standard News"),
                    "search_provider": art.get("search_provider", "web"),
                },
            })

        logger.info(f"Indexed {len(target_articles)} articles ({len(all_texts_to_embed)} chunks) for '{verification_id}'")
        return len(target_articles)

    def retrieve_relevant_evidence(
        self,
        query_text: str,
        verification_id: str,
        top_k: int = 6,
    ) -> List[Dict[str, Any]]:
        """Perform passage-level cosine similarity retrieval with credibility weighting."""
        stored_articles = self._store.get(verification_id, [])
        if not stored_articles:
            logger.warning(f"No indexed evidence found for verification '{verification_id}'")
            return []

        q_vec = np.array(self.embedding_service.embed_text(query_text), dtype=np.float32)
        q_norm = np.linalg.norm(q_vec)
        if q_norm == 0:
            return []

        scored_articles = []
        for item in stored_articles:
            payload = item["payload"]
            tier = payload.get("credibility_tier", "STANDARD_NEWS")
            credibility_boost = CREDIBILITY_BOOSTS.get(tier, 0.0)

            best_chunk_text = payload.get("title", "")
            best_chunk_idx = 0
            best_sim = 0.0

            for chunk in item["chunks"]:
                c_vec = np.array(chunk["vector"], dtype=np.float32)
                c_norm = np.linalg.norm(c_vec)
                if c_norm > 0:
                    sim = float(np.dot(q_vec, c_vec) / (q_norm * c_norm))
                    if sim > best_sim:
                        best_sim = sim
                        best_chunk_text = chunk["text"]
                        best_chunk_idx = chunk.get("chunk_index", 0)

            weighted_score = max(0.0, min(1.0, best_sim + credibility_boost))
            scored_articles.append({
                **payload,
                "chunk_index": best_chunk_idx,
                "evidence_snippet": best_chunk_text,
                "content_snippet": best_chunk_text,
                "raw_similarity": round(best_sim, 4),
                "relevance_score": round(weighted_score, 4),
            })

        filtered = [a for a in scored_articles if a["raw_similarity"] >= 0.25]
        results = filtered or scored_articles

        def rank_key(item):
            tier = item.get("credibility_tier", "")
            is_reputable = tier in ("WIRE_AND_PRIMARY_AGENCY", "ESTABLISHED_NEWS_ORGANIZATION", "INSTITUTIONAL_OFFICIAL")
            return (1 if is_reputable else 0, item["relevance_score"])

        results.sort(key=rank_key, reverse=True)
        results = results[:top_k]
        top_score = results[0]["relevance_score"] if results else "N/A"
        logger.info(f"Retrieved {len(results)} high-precision evidence passages (top score: {top_score})")
        return results
