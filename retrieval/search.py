"""Find candidate chunks for a question. A thin wrapper over the Chroma collection:
no reranking, and no filtering unless the caller passes filters.

The question is embedded as-is with the same model and normalisation used at index time
(both come from ingest.embed), so scores are cosine similarities comparable across queries.
"""
import sys
from dataclasses import dataclass

import config
from ingest.embed import get_collection, get_model


@dataclass
class RetrievalResult:
    chunk_id: str  # "<ncd_id>#<chunk_index>"
    text: str  # raw policy wording, as stored; quote this, never the embed-time prefix
    metadata: dict  # as stored by ingest.embed: ncd_id, title, heading_path (" > "-joined), url, ...
    score: float  # cosine similarity, 1 - cosine distance; higher is more similar


def retrieve(question: str, k: int = config.TOP_K, filters: dict | None = None) -> list[RetrievalResult]:
    """Top-k chunks for question, highest score first. filters is a Chroma where clause,
    e.g. {"is_retired": False} or {"ncd_id": {"$in": ["220.1", "220.2"]}}."""
    collection = get_collection()
    count = collection.count()
    if count == 0:
        raise RuntimeError("the collection is empty: run python -m ingest.run_ingest first")

    embedding = get_model().encode([question], normalize_embeddings=True).tolist()
    r = collection.query(
        query_embeddings=embedding,
        n_results=min(k, count),
        where=filters,
        include=["documents", "metadatas", "distances"],
    )
    results = [
        RetrievalResult(chunk_id=i, text=doc, metadata=meta, score=1 - dist)
        for i, doc, meta, dist in zip(r["ids"][0], r["documents"][0], r["metadatas"][0], r["distances"][0])
    ]
    return sorted(results, key=lambda x: x.score, reverse=True)


if __name__ == "__main__":
    # python -m retrieval.search "when is a CT scan reasonable and necessary"
    sys.stdout.reconfigure(encoding="utf-8")
    for n, res in enumerate(retrieve(" ".join(sys.argv[1:])), 1):
        print(f"{n}. {res.score:.3f}  {res.chunk_id:<12} {res.metadata['heading_path']}")
