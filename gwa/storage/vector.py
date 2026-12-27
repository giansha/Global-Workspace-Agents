"""Hybrid NumPy cosine vector search + FTS5 trigram / short-CJK LIKE fallback."""

from __future__ import annotations

import numpy as np

from gwa.storage.db import StateStore
from gwa.storage.models import Episode


class MemoryRetriever:
    """Retrieves relevant episodes using SQLite-stored embedding BLOBs or FTS5/LIKE."""

    def __init__(self, store: StateStore) -> None:
        self.store = store

    def search(
        self,
        query: str,
        query_embedding: list[float] | None = None,
        top_k: int = 5,
        min_score: float = 0.25,
    ) -> list[Episode]:
        """Search episodes by cosine similarity when embeddings exist, else FTS5/LIKE.

        For text fallback, queries shorter than 3 characters bypass FTS5 ``trigram``
        (which returns zero rows for 1–2 char CJK terms like ``"量子"``) and query
        SQL ``LIKE`` directly. Queries of 3+ characters use FTS5 ``trigram`` with
        ``LIKE`` fallback if FTS returns no rows.
        """
        if top_k <= 0:
            return []

        if query_embedding is not None and len(query_embedding) > 0:
            q_vec = np.asarray(query_embedding, dtype=np.float32)
            if q_vec.ndim == 1 and q_vec.size > 0:
                q_norm = float(np.linalg.norm(q_vec))
                if q_norm == 0.0:
                    return []

                expected_bytes = q_vec.size * 4  # float32 = 4 bytes
                candidates = self.store.fetch_episodes_with_embeddings()
                matched_episodes: list[Episode] = []
                vectors: list[np.ndarray] = []
                for ep, blob in candidates:
                    if len(blob) != expected_bytes:
                        continue
                    vectors.append(np.frombuffer(blob, dtype=np.float32))
                    matched_episodes.append(ep)

                if vectors:
                    matrix = np.vstack(vectors)
                    norms = np.linalg.norm(matrix, axis=1)
                    valid = norms > 0.0
                    if not np.any(valid):
                        return []
                    scores = np.zeros(len(vectors), dtype=np.float32)
                    scores[valid] = (matrix[valid] @ (q_vec / q_norm)) / norms[valid]

                    ranked_indices = np.argsort(-scores)
                    results: list[Episode] = []
                    for idx in ranked_indices:
                        score = float(scores[idx])
                        if score < min_score:
                            break
                        ep = matched_episodes[int(idx)]
                        ep.score = score
                        results.append(ep)
                        if len(results) >= top_k:
                            break
                    return results

        cleaned = query.strip()
        if not cleaned:
            return []

        if len(cleaned) < 3:
            return self.store.search_episodes_like(cleaned, limit=top_k)

        hits = self.store.search_episodes_fts(cleaned, limit=top_k)
        if hits:
            return hits
        return self.store.search_episodes_like(cleaned, limit=top_k)
