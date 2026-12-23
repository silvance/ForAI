"""Exact, disk-backed vector search.

One file per index: a row-major float32 matrix of L2-normalised vectors. Rows are only
ever appended. Search is a blocked matrix product over a memory map, so memory use is
bounded by the block size and results are exact and repeatable. See docs/DECISIONS.md D-03.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

_BLOCK_ROWS = 65536


class FlatVectorStore:
    def __init__(self, path: Path, dimensions: int):
        if dimensions <= 0:
            raise ValueError("dimensions must be positive")
        self.path = path
        self.dimensions = dimensions
        self._row_bytes = dimensions * 4

    def count(self) -> int:
        try:
            return self.path.stat().st_size // self._row_bytes
        except FileNotFoundError:
            return 0

    def truncate(self, rows: int) -> None:
        """Drop rows beyond ``rows`` (written but never committed to the database)."""
        if self.path.exists() and self.path.stat().st_size != rows * self._row_bytes:
            with open(self.path, "r+b") as fh:
                fh.truncate(rows * self._row_bytes)

    @staticmethod
    def normalise(vectors: np.ndarray) -> np.ndarray:
        vectors = np.asarray(vectors, dtype=np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return vectors / norms

    def append(self, vectors: np.ndarray) -> int:
        """Append rows durably; returns the index of the first new row."""
        vectors = self.normalise(vectors)
        if vectors.ndim != 2 or vectors.shape[1] != self.dimensions:
            raise ValueError(f"expected vectors of dimension {self.dimensions}, got {vectors.shape}")
        if not np.isfinite(vectors).all():
            raise ValueError("embedding contains non-finite values")
        first = self.count()
        with open(self.path, "ab") as fh:
            fh.write(np.ascontiguousarray(vectors).tobytes())
            fh.flush()
            os.fsync(fh.fileno())
        return first

    def search(self, query: np.ndarray, k: int, rows: np.ndarray | None = None,
               limit_rows: int | None = None) -> list[tuple[int, float]]:
        """Top ``k`` rows by cosine similarity, best first.

        ``rows`` restricts the search to those row numbers; ``limit_rows`` ignores rows at
        or beyond that count (rows not yet committed).
        """
        total = self.count() if limit_rows is None else min(self.count(), limit_rows)
        if total == 0 or k <= 0:
            return []
        q = self.normalise(np.asarray(query, dtype=np.float32).reshape(1, -1))[0]
        if q.shape[0] != self.dimensions:
            raise ValueError("query dimension does not match the index")
        data = np.memmap(self.path, dtype=np.float32, mode="r", shape=(total, self.dimensions))
        best_rows: list[np.ndarray] = []
        best_scores: list[np.ndarray] = []
        try:
            if rows is not None:
                rows = np.asarray(rows, dtype=np.int64)
                rows = np.sort(rows[(rows >= 0) & (rows < total)])
                blocks = (rows[i:i + _BLOCK_ROWS] for i in range(0, len(rows), _BLOCK_ROWS))
                for block in blocks:
                    scores = np.asarray(data[block]) @ q
                    self._keep(block, scores, k, best_rows, best_scores)
            else:
                for start in range(0, total, _BLOCK_ROWS):
                    stop = min(total, start + _BLOCK_ROWS)
                    scores = np.asarray(data[start:stop]) @ q
                    self._keep(np.arange(start, stop, dtype=np.int64), scores, k, best_rows,
                               best_scores)
        finally:
            del data
        if not best_rows:
            return []
        all_rows = np.concatenate(best_rows)
        all_scores = np.concatenate(best_scores)
        # Sort by score descending, then row ascending, so ties are deterministic.
        order = np.lexsort((all_rows, -all_scores))[:k]
        return [(int(all_rows[i]), float(all_scores[i])) for i in order]

    @staticmethod
    def _keep(rows: np.ndarray, scores: np.ndarray, k: int, best_rows: list[np.ndarray],
              best_scores: list[np.ndarray]) -> None:
        if len(scores) > k:
            # Keep every row tied with the k-th best score so results do not depend on
            # how the partition happens to order equal values.
            kth = np.partition(scores, len(scores) - k)[len(scores) - k]
            keep = scores >= kth
            rows, scores = rows[keep], scores[keep]
        best_rows.append(rows)
        best_scores.append(scores)
