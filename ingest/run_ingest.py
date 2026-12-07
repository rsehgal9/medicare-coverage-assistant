"""Pipeline entry point: fetch -> parse -> chunk -> embed over config.NCD_IDS.

python -m ingest.run_ingest [--force-fetch]
"""
import sys

import config
from ingest.chunk import chunk_document
from ingest.embed import get_collection, index_chunks
from ingest.fetch import fetch_ncds
from ingest.parse import parse_ncd


def run(force_fetch: bool = False) -> None:
    paths = fetch_ncds(config.NCD_IDS, config.RAW_DIR, force=force_fetch)

    chunks = []
    for path in paths:
        doc = parse_ncd(path)
        chunks += chunk_document(doc, config.CHUNK_MAX_CHARS, config.CHUNK_MIN_CHARS, config.CHUNK_OVERLAP)

    collection = get_collection()
    # The collection mirrors the corpus: drop NCDs no longer in NCD_IDS (holdouts included).
    collection.delete(where={"ncd_id": {"$nin": config.NCD_IDS}})
    index_chunks(chunks, collection)

    print(f"documents: {len(paths)}  chunks indexed: {len(chunks)}  collection count: {collection.count()}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    run(force_fetch="--force-fetch" in sys.argv)
