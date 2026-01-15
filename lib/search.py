"""
Pluggable search for Claude Memory.

Combines multiple ranking signals:
- BM25 (keyword matching via FTS5)
- Model2Vec (semantic similarity)
- Recency (newer = better)
- Frequency (often accessed = important)
- Reliability (user > claude > auto)
"""

import json
from datetime import datetime
from typing import Protocol, Optional
from pathlib import Path

# Try to import model2vec, but make it optional
try:
    from model2vec import StaticModel
    MODEL2VEC_AVAILABLE = True
except ImportError:
    MODEL2VEC_AVAILABLE = False
    StaticModel = None


class SearchMetric(Protocol):
    """Interface for search ranking metrics."""
    name: str
    weight: float

    def score(self, query: str, memory: dict) -> float:
        """Return 0.0-1.0 relevance score."""
        ...


class BM25Metric:
    """BM25 keyword matching via FTS5."""
    name = "bm25"
    weight = 1.0

    def __init__(self, db):
        self.db = db

    def score(self, query: str, memory: dict) -> float:
        # BM25 score is pre-computed by FTS5 search
        # Lower is better for BM25, so we need to invert/normalize
        bm25 = memory.get("bm25_score")
        if bm25 is None:
            return 0.0
        # BM25 scores are typically negative, closer to 0 is better
        # Normalize to 0-1 range (approximate)
        normalized = max(0.0, min(1.0, 1.0 + bm25 / 10.0))
        return normalized


class Model2VecMetric:
    """Semantic similarity using Model2Vec."""
    name = "model2vec"
    weight = 0.6

    def __init__(self):
        self.model = None
        self._load_model()

    def _load_model(self):
        """Lazy load model on first use."""
        if not MODEL2VEC_AVAILABLE:
            return

        try:
            self.model = StaticModel.from_pretrained("minishlab/potion-base-8M")
        except Exception:
            self.model = None

    def score(self, query: str, memory: dict) -> float:
        if self.model is None:
            return 0.0

        try:
            # Encode query and memory text
            query_emb = self.model.encode(query)
            memory_text = f"{memory.get('question', '')} {memory.get('answer', '')}"
            memory_emb = self.model.encode(memory_text)

            # Cosine similarity
            return self._cosine_similarity(query_emb, memory_emb)
        except Exception:
            return 0.0

    def _cosine_similarity(self, a, b) -> float:
        """Compute cosine similarity between two vectors."""
        import numpy as np
        a = np.array(a)
        b = np.array(b)
        dot = np.dot(a, b)
        norm_a = np.linalg.norm(a)
        norm_b = np.linalg.norm(b)
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(dot / (norm_a * norm_b))


class RecencyMetric:
    """Prefer newer memories."""
    name = "recency"
    weight = 0.3

    def score(self, query: str, memory: dict) -> float:
        created_at = memory.get("created_at")
        if not created_at:
            return 0.5

        try:
            if isinstance(created_at, str):
                created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            else:
                created = created_at

            days_old = (datetime.now() - created.replace(tzinfo=None)).days
            # Decay over 1 year
            return max(0.0, 1.0 - (days_old / 365.0))
        except Exception:
            return 0.5


class FrequencyMetric:
    """Boost frequently accessed memories."""
    name = "frequency"
    weight = 0.2

    def score(self, query: str, memory: dict) -> float:
        times_accessed = memory.get("times_accessed", 0)
        # Normalize: 10+ accesses = max score
        return min(1.0, times_accessed / 10.0)


class ReliabilityMetric:
    """Weight by source reliability."""
    name = "reliability"
    weight = 0.4

    SOURCE_WEIGHTS = {
        "user": 1.0,         # User explicitly added
        "claude": 0.9,       # Claude called memory_remember
        "analysis": 0.6,     # Post-session extraction
        "auto_capture": 0.5, # Real-time PostToolUse extraction
    }

    def score(self, query: str, memory: dict) -> float:
        source = memory.get("source", "")
        return self.SOURCE_WEIGHTS.get(source, 0.5)


class MemorySearch:
    """Combined search using multiple metrics."""

    def __init__(self, db, config: Optional[dict] = None):
        self.db = db
        self.config = config or self._default_config()
        self.metrics = self._init_metrics()

    def _default_config(self) -> dict:
        """Default search configuration."""
        return {
            "search_metrics": [
                {"name": "bm25", "weight": 1.0, "enabled": True},
                {"name": "model2vec", "weight": 0.6, "enabled": MODEL2VEC_AVAILABLE},
                {"name": "recency", "weight": 0.3, "enabled": True},
                {"name": "frequency", "weight": 0.2, "enabled": True},
                {"name": "reliability", "weight": 0.4, "enabled": True},
            ]
        }

    def _init_metrics(self) -> list:
        """Initialize enabled metrics."""
        metrics = []
        metric_classes = {
            "bm25": lambda: BM25Metric(self.db),
            "model2vec": Model2VecMetric,
            "recency": RecencyMetric,
            "frequency": FrequencyMetric,
            "reliability": ReliabilityMetric,
        }

        for cfg in self.config.get("search_metrics", []):
            name = cfg.get("name")
            if cfg.get("enabled", True) and name in metric_classes:
                try:
                    metric = metric_classes[name]()
                    metric.weight = cfg.get("weight", metric.weight)
                    metrics.append(metric)
                except Exception:
                    # Skip metrics that fail to initialize
                    pass

        return metrics

    def search(self, query: str, project_id: int, limit: int = 10) -> list[dict]:
        """Search memories using combined metrics."""
        if not query.strip():
            return []

        # Get candidate memories
        # First try FTS search for relevant candidates
        fts_results = self.db.search_fts(query, project_id, limit=limit * 3)

        # If FTS returns few results, also get recent memories
        if len(fts_results) < limit:
            all_memories = self.db.get_all_memories(project_id, limit=limit * 2)
            # Merge, avoiding duplicates
            seen_ids = {r["id"] for r in fts_results}
            for mem in all_memories:
                if mem["id"] not in seen_ids:
                    fts_results.append(mem)
                    seen_ids.add(mem["id"])

        if not fts_results:
            return []

        # Score each memory with all metrics
        scored = []
        total_weight = sum(m.weight for m in self.metrics)

        for memory in fts_results:
            total_score = 0.0
            for metric in self.metrics:
                try:
                    score = metric.score(query, memory)
                    total_score += metric.weight * score
                except Exception:
                    pass

            if total_weight > 0:
                normalized_score = total_score / total_weight
            else:
                normalized_score = 0.0

            memory["score"] = normalized_score
            scored.append(memory)

        # Sort by score (descending) and return top results
        scored.sort(key=lambda x: x["score"], reverse=True)

        # Increment access counts for returned results
        for mem in scored[:limit]:
            try:
                self.db.increment_access(mem["id"])
            except Exception:
                pass

        return scored[:limit]


def load_config(config_path: Path) -> dict:
    """Load search configuration from file."""
    if config_path.exists():
        try:
            with open(config_path) as f:
                return json.load(f)
        except Exception:
            pass
    return {}
