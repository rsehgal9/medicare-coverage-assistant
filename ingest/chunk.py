"""Turn an NCDDocument into Chunks. Sizing only: structure already arrives from parse as heading_path.

1. Trivial blocks are dropped: every paragraph is a placeholder ("N/A", "Not applicable.",
   "CED page") or a "(This NCD last reviewed ...)" note.
2. A block under min_chars merges with an adjacent sibling (same parent heading): the next
   one where it qualifies, otherwise the previous. The merged chunk's heading_path is the
   parent's path, and each part's own heading stays in the text as a line. Merges never
   cross a top-level section, so a top-level section with no sibling stands alone, however
   short (a 75-character Cross Reference is a valid chunk).
3. A block with a non-covered heading anywhere in its path never merges, whatever its size:
   covered and non-covered text must never share a chunk. The floor is waived for it.
4. Blocks over max_chars split at paragraph boundaries, each piece after the first starting
   with the last ~overlap characters of the previous one. Pieces keep the block's heading_path.

A retired NCD skips all of this and becomes one pointer chunk: its text is the retirement
note, its title goes in the embed-time prefix, and superseded_by is in the metadata. Short
fragments are dominated by the title prefix when embedded, so fragmenting a retired NCD let
it fill several top-k places with no current policy in them.

text is always policy wording (body paragraphs and the policy's own headings); the
embed-time prefix is built separately by embed_text().
"""
import logging
import re
import sys
from dataclasses import dataclass

import config
from ingest.parse import NCDDocument

log = logging.getLogger(__name__)

_NON_COVERED = re.compile(r"\bnon-?\s*cover(?:ed|age)?\b|\bnot covered\b", re.I)
_PLACEHOLDER = re.compile(r"^(?:n/?a|not applicable|none|ced page)\.?$|^\(this ncd last reviewed [^)]*\)$", re.I)


@dataclass
class Chunk:
    text: str
    ncd_id: str
    ncd_internal_id: str
    title: str
    heading_path: list[str]
    is_retired: bool
    superseded_by: str | None
    effective_date: str | None
    version: str
    url: str
    chunk_index: int
    provenance: str  # "whole", "merged", "split" or "merged+split": for debugging retrieval misses


def embed_text(chunk: Chunk) -> str:
    """The string that gets embedded: '<title> — <heading path>: <text>'."""
    path = " > ".join(chunk.heading_path)
    return f"{chunk.title} — {path}: {chunk.text}" if path else f"{chunk.title}: {chunk.text}"


def _common_prefix(paths: list[list[str]]) -> list[str]:
    prefix = []
    for level in zip(*paths):
        if any(h != level[0] for h in level):
            break
        prefix.append(level[0])
    return prefix


class _Block:
    """One or more consecutive sibling parse sections, as (heading_path, body) parts."""

    def __init__(self, parts: list[tuple[list[str], str]]):
        self.parts = parts
        self.path = _common_prefix([p for p, _ in parts])
        self.parent = parts[0][0][:-1]  # siblings share it; [] for a top-level section
        self.non_covered = any(_NON_COVERED.search(h) for p, _ in parts for h in p)
        self.text = self._render()

    def _render(self) -> str:
        paras, prev = [], self.path
        for path, body in self.parts:
            # Emit the headings where this part's path departs from the previous part's.
            depth = len(self.path)
            while depth < min(len(prev), len(path)) and prev[depth] == path[depth]:
                depth += 1
            paras += path[depth:]
            paras.append(body)
            prev = path
        return "\n\n".join(paras)


def _is_trivial(body: str) -> bool:
    return all(_PLACEHOLDER.match(p.strip()) for p in body.split("\n\n"))


def _mergeable(a: _Block, b: _Block) -> bool:
    return a.parent == b.parent and bool(a.parent) and not a.non_covered and not b.non_covered


def _merge_small(blocks: list[_Block], min_chars: int) -> list[_Block]:
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if len(b.text) >= min_chars or b.non_covered:
            i += 1
        elif i + 1 < len(blocks) and _mergeable(b, blocks[i + 1]):
            blocks[i : i + 2] = [_Block(b.parts + blocks[i + 1].parts)]  # re-check at i
        elif i > 0 and _mergeable(blocks[i - 1], b):
            blocks[i - 1 : i + 1] = [_Block(blocks[i - 1].parts + b.parts)]  # i is now the next block
        else:
            i += 1  # no eligible sibling: stands alone under the floor
    return blocks


def _tail(text: str, n: int) -> str:
    """The last ~n characters of text, starting at a word boundary."""
    if len(text) <= n:
        return text
    tail = text[-n:]
    if not text[-n - 1].isspace():
        tail = tail.split(" ", 1)[1] if " " in tail else tail
    return tail.strip()


def _split(text: str, max_chars: int, min_chars: int, overlap: int) -> list[str]:
    paras = text.split("\n\n")
    groups: list[list[str]] = [[]]
    for p in paras:
        budget = max_chars if len(groups) == 1 else max_chars - overlap - 2
        if groups[-1] and len("\n\n".join(groups[-1] + [p])) > budget:
            groups.append([])
        groups[-1].append(p)
    # A short last piece would be a standalone chunk under the floor: fold it back.
    if len(groups) > 1 and len("\n\n".join(groups[-1])) < min_chars:
        last = groups.pop()
        groups[-1] += last

    pieces = ["\n\n".join(groups[0])]
    for g in groups[1:]:
        pieces.append(_tail(pieces[-1], overlap) + "\n\n" + "\n\n".join(g))
    return pieces


def _retired_chunk(doc: NCDDocument) -> Chunk:
    return Chunk(
        text=doc.retirement_note_raw or doc.title,
        ncd_id=doc.ncd_id,
        ncd_internal_id=doc.ncd_internal_id,
        title=doc.title,
        heading_path=[],
        is_retired=True,
        superseded_by=doc.superseded_by,
        effective_date=doc.effective_date,
        version=doc.version,
        url=doc.url,
        chunk_index=0,
        provenance="retired",
    )


def chunk_document(doc: NCDDocument, max_chars: int = 1200, min_chars: int = 200, overlap: int = 100) -> list[Chunk]:
    if doc.is_retired:
        return [_retired_chunk(doc)]

    kept = []
    for s in doc.sections:
        if _is_trivial(s.body):
            log.info("NCD %s dropped trivial block %r: %r", doc.ncd_id, " > ".join(s.heading_path), s.body)
        else:
            kept.append(_Block([(s.heading_path, s.body)]))
    blocks = _merge_small(kept, min_chars)

    chunks = []
    for block in blocks:
        pieces = [block.text] if len(block.text) <= max_chars else _split(block.text, max_chars, min_chars, overlap)
        provenance = "+".join(
            [name for name, hit in (("merged", len(block.parts) > 1), ("split", len(pieces) > 1)) if hit]
        ) or "whole"
        for text in pieces:
            chunks.append(Chunk(
                text=text,
                ncd_id=doc.ncd_id,
                ncd_internal_id=doc.ncd_internal_id,
                title=doc.title,
                heading_path=block.path,
                is_retired=doc.is_retired,
                superseded_by=doc.superseded_by,
                effective_date=doc.effective_date,
                version=doc.version,
                url=doc.url,
                chunk_index=len(chunks),
                provenance=provenance,
            ))
    return chunks


if __name__ == "__main__":
    # python -m ingest.chunk 220.1
    from ingest.parse import parse_ncd

    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    doc = parse_ncd(config.RAW_DIR / f"ncd_{sys.argv[1]}.json")
    for c in chunk_document(doc, config.CHUNK_MAX_CHARS, config.CHUNK_MIN_CHARS, config.CHUNK_OVERLAP):
        print(f"[{c.chunk_index}] {len(c.text):>5} chars  {c.provenance:<12} {' > '.join(c.heading_path)}")
