"""Embed chunks and store them in Chroma.

What gets embedded is embed_text(chunk): title + heading path + text. What gets stored as
the document is the raw chunk text, so citations quote the policy, not the prefix.

Chunk IDs are "<ncd_id>#<chunk_index>", stable for a given parse and chunking. Before a
document's chunks are upserted, everything already stored for that NCD is deleted, so a
re-chunk that produces fewer chunks leaves no stale ones behind.
"""
import chromadb
from sentence_transformers import SentenceTransformer

import config
from ingest.chunk import Chunk, embed_text

_model: SentenceTransformer | None = None


def get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        _model = SentenceTransformer(config.EMBED_MODEL)
    return _model


def get_collection():
    client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
    # Cosine space: distance = 1 - cosine similarity, so a score is 1 - distance.
    # We supply embeddings ourselves, so Chroma gets no embedding function of its own.
    return client.get_or_create_collection(
        name=config.COLLECTION_NAME,
        metadata={"hnsw:space": "cosine", "embed_model": config.EMBED_MODEL},
        embedding_function=None,
    )


def chunk_id(chunk: Chunk) -> str:
    return f"{chunk.ncd_id}#{chunk.chunk_index}"


def _metadata(chunk: Chunk) -> dict:
    # Chroma metadata values must be scalars: the path is joined, and None is stored as "".
    return {
        "ncd_id": chunk.ncd_id,
        "ncd_internal_id": chunk.ncd_internal_id,
        "title": chunk.title,
        "heading_path": " > ".join(chunk.heading_path),
        "is_retired": chunk.is_retired,
        "superseded_by": chunk.superseded_by or "",
        "effective_date": chunk.effective_date or "",
        "version": chunk.version,
        "url": chunk.url,
        "chunk_index": chunk.chunk_index,
        "provenance": chunk.provenance,
    }


def index_chunks(chunks: list[Chunk], collection) -> None:
    held_out = {c.ncd_id for c in chunks} & set(config.HOLDOUT_IDS)
    if held_out:
        raise ValueError(f"holdout NCDs must never be indexed: {sorted(held_out)}")

    for ncd_id in sorted({c.ncd_id for c in chunks}):
        collection.delete(where={"ncd_id": ncd_id})

    embeddings = get_model().encode([embed_text(c) for c in chunks], normalize_embeddings=True)
    collection.upsert(
        ids=[chunk_id(c) for c in chunks],
        embeddings=embeddings.tolist(),
        documents=[c.text for c in chunks],
        metadatas=[_metadata(c) for c in chunks],
    )
