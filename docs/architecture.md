# Architecture

The Medicare Coverage Policy Assistant answers questions about CMS National Coverage
Determinations (NCDs) from a local index of their text. It cites the NCD and section behind
every claim, and says so when the indexed NCDs don't cover a question.

```
CMS Coverage API ─► fetch ─► parse ─► chunk ─► embed ─► Chroma (data/chroma)
                                                            │
question ─────────────────────────────────────────► retrieve (top k)
                                                            │
                                         threshold check ─► generate (Claude) ─► grounding checks ─► answer + citations
```

Offline (`python -m ingest.run_ingest`): fetch, parse, chunk and embed the corpus. Online
(`python cli.py "question"`): retrieve, then answer or refuse. Every tunable value lives in
`config.py`, so each eval result records exactly what produced it.

## Corpus

`config.NCD_IDS` lists 16 NCDs. Fifteen are active imaging policies: CT and low-dose CT lung
screening, MRI, mammography, ultrasound, five PET policies, digital subtraction angiography,
thermography, transillumination, portable X-ray, and image-guided breast biopsy. The
sixteenth is retired NCD 220.6.2 (FDG PET for Lung Cancer), included on purpose to test that
answers name its replacement, 220.6.17.

Two real imaging NCDs are held out (`config.HOLDOUT_IDS`: 220.6.9 and 220.12). Questions about
them are plausible Medicare questions the index cannot answer, so they test refusal. An
assert in `config.py` stops a holdout from being listed in the corpus, and `index_chunks`
raises if one reaches the collection.

Out of scope: Local Coverage Determinations (LCDs), patient data, and a web UI.

## Pipeline

### Fetch (`ingest/fetch.py`)

The CMS Coverage API serves NCDs without a key. It addresses each NCD by an internal
`document_id` (176), while people cite the display ID (220.1). Fetch resolves display IDs
through the NCD list report and saves each API response byte for byte as
`data/raw/ncd_<id>.json`. No transformation happens here, so a parsing change never needs a
refetch.

### Parse (`ingest/parse.py`)

The API already splits an NCD into fields, and those become the top-level sections: Item/Service
Description, Indications and Limitations of Coverage, Reasons for Denial, Other, and Cross
Reference. Two fields are left out on purpose. `revision_history` describes past changes, and
retrieving it would put superseded policy into answers. `ama_statement` is licensing
boilerplate.

Field HTML is entity-escaped twice; parse unescapes it twice and renders it to typed blocks
(bold-only paragraph, list item, plain paragraph). It keeps list labels (a., i., 1.) because
policy text refers back to them ("the criteria in C.2").

Sub-headings inside a field are detected and nested:

- A bold-only paragraph is a heading.
- A plain paragraph is a heading if it starts with a label (C., 2., B.1.), is under 150
  characters, and has no sentence punctuation. Detection leans toward missing a heading, not
  inventing one.
- Levels: letter (C.) 1, number (2.) 2, compound (B.1.) 3, unlabeled bold 4.
- An empty heading with no children is demoted to text.

Every block gets a `heading_path`, e.g. `Indications and Limitations of Coverage > C. Approved
Models of CT Equipment > 1. Criteria for Approval`, so chunking never has to infer structure.

Parse also records each NCD's version, effective date (ISO, or `None` when the API gives prose
such as "longstanding NCD"; a date is never inferred), the public CMS URL for citations, and
retirement. The API marks a retired NCD only in its title ("- RETIRED"), so `superseded_by`
comes from the retirement sentence in the text ("replaced with section 220.6.17").

### Chunk (`ingest/chunk.py`)

Chunks follow the section structure; sizing is the only job left (max 1,200 characters, min 200,
overlap 100):

1. **Drop** trivial blocks: placeholders ("N/A", "CED page") and "(This NCD last reviewed …)"
   notes.
2. **Merge** a block under the minimum with an adjacent sibling under the same parent heading,
   never across a top-level section. A small top-level section with no sibling stands alone.
3. **Never merge non-covered text.** A block with a non-covered heading anywhere in its path
   never shares a chunk, whatever its size, so a retrieved chunk can't mix coverage with an
   exclusion.
4. **Split** blocks over the maximum at paragraph boundaries, each piece after the first
   starting with the last ~100 characters of the previous one.

A retired NCD is indexed as **one pointer chunk**: the retirement note as text, the title in
the embedding prefix, `superseded_by` in metadata. Chunked normally, its short fragments took
the top four places for a lung cancer question and pushed out the current policy (see
[evaluation.md](evaluation.md), "Short chunks are dominated by their title prefix").

The corpus produces 90 chunks.

### Embed (`ingest/embed.py`)

Each chunk is embedded as `<title> — <heading path>: <text>` with `all-MiniLM-L6-v2`, run
locally (normalised, cosine space). Embeddings carry the context; the stored document is the
raw chunk text, so citations quote the policy, not the prefix.

The store is a local Chroma collection (`data/chroma`, collection `ncd_chunks`). Chunk IDs are
`<ncd_id>#<chunk_index>`. Re-indexing an NCD deletes its old chunks first, so a re-chunk that
yields fewer chunks leaves nothing stale, and `run_ingest` drops any NCD no longer in the corpus.

### Retrieve (`retrieval/search.py`)

`retrieve(question, k=5)` embeds the question with the same model and returns the top k chunks
by cosine similarity, with their metadata and scores. There is no reranking, hybrid search, or
filtering by default. It is a thin wrapper over the collection.

### Generate (`generate/`)

`answer(question, results)` either refuses before calling the model, or sends the chunks to
Claude (`claude-opus-5-5`, effort `medium`) with the grounding prompt and gets back structured
JSON: `status` (`answered` or `not_in_context`), `answer`, and `cited_chunk_ids`.

- The grounding prompt is a versioned constant (`GROUNDING_PROMPT_VERSION`), and eval results
  record the version.
- Chunks are passed as `<chunk>` elements carrying their ID, NCD number, title, section, and
  retired/superseded_by attributes.
- Citations (NCD, title, section, URL, retired status) are built from retrieval metadata, never
  from model text. The model returns chunk IDs only.
- Automated grounding checks run on every answer.

Refusal paths, the prompt rules, and the checks are described in [guardrails.md](guardrails.md).

`answer_with_retry` retries rate limits, overload, 5xx errors, timeouts and dropped connections
with exponential backoff. Requests time out after 120 s.

### Interfaces

- `cli.py`: one question, or an interactive prompt. Prints the answer, numbered sources with
  CMS links, any grounding warnings, and a scope footer. `--show-chunks` and `--json` for
  inspection.
- `eval/run_eval.py`: runs `eval/questions.yaml` and writes a dated result file (see
  [evaluation.md](evaluation.md)).

## Key decisions

| Decision | Why |
|---|---|
| Sections from API fields, sub-headings from markup | The API already gives structure; inferring it from text would add errors |
| Heading path in the embedding, raw text in the store | Context helps retrieval; citations must quote policy wording |
| Never merge covered with non-covered text | The worst error here is reporting an exclusion as coverage |
| Retired NCD as one pointer chunk | Fragments outranked current policy (measured) |
| Holdout NCDs | Plausible questions the index can't answer, to test refusal honestly |
| Local embeddings and store | No API cost or data leaving the machine for indexing; reproducible scores |
| Citations from metadata, model returns IDs only | A model can't invent a citation; unsupplied IDs are dropped and flagged |
| Similarity threshold only for off-topic queries | On-topic unanswerable questions score like answerable ones (measured) |
| `revision_history` excluded | It describes superseded policy |

## Not built

Hybrid (keyword plus vector) retrieval, reranking, LCDs, a web UI, and handling of patient
data are out of scope. Known gaps, such as document-level recall and short chunks drawn toward
their title, are in [evaluation.md](evaluation.md).
