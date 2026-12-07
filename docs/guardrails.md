# Guardrails

What keeps answers grounded in the indexed policy text, when the system refuses, and what the
guardrails do not cover. Measured behaviour is in [evaluation.md](evaluation.md); the
pipeline is in [architecture.md](architecture.md).

## The failure modes

| Failure | Guardrail |
|---|---|
| Answering an off-topic question | Similarity threshold, before the model is called |
| Answering an on-topic question the index can't answer | Grounding prompt: `not_in_context` |
| Stating policy that isn't in the retrieved text | Grounding prompt; citations required; automated checks |
| Inventing or misattributing a citation | Citations built from retrieval metadata; unsupplied IDs dropped and flagged |
| Reporting an exclusion as coverage, or the reverse | Chunking never mixes covered and non-covered text; prompt rule 3 |
| Answering from a retired policy | Retired pointer chunk; prompt rule 5; automated check |
| Giving medical advice or an eligibility decision | Prompt rule 7; CLI footer |
| Leaking an unanswerable holdout into the index | Config assert; `index_chunks` raises |

## Refusal: four levers

Every refusal records which lever fired (`Answer.refused_by`), so the eval can count each one.
Refusals without a model answer return a fixed text: "The indexed National Coverage
Determinations do not address this question." A model refusal returns the model's own
one-sentence explanation. When a chunk references the missing NCD, it names that NCD and cites
the chunk (prompt rule 6).

| `refused_by` | When | Model called? |
|---|---|---|
| `no_results` | Retrieval returned nothing | No |
| `threshold` | Top-1 similarity below `SIMILARITY_THRESHOLD` (0.45) | No |
| `model` | The model returns `status: not_in_context` | Yes |
| `safety_classifier` | The API declines the request (`stop_reason: refusal`) after any fallback | Yes |

**Two mechanisms, because there are two kinds of unanswerable question.** An off-topic question
scores far below anything in the corpus (rotator cuff treatment: 0.259), so a threshold refuses
it cheaply. An on-topic question about a policy that isn't indexed scores like an answerable
one: the refractory-seizures holdout scored 0.688, above the answerable SPECT question (0.599).
No threshold can separate them, so those are left to the model's grounding instruction. The
threshold sits at 0.45, between the off-topic question and the lowest answerable one. Both
mechanisms have been exercised (evaluation.md, Results).

**Safety classifier.** Requests use server-side refusal fallbacks (`fallbacks: "default"`): if
the API's safety classifier declines a request, it is retried on a fallback model in the same
call. Only a refusal from the whole chain counts as `safety_classifier`. Token usage records
which model actually answered.

## The grounding prompt

`generate/prompts.py`, `GROUNDING_PROMPT` (version recorded in every eval result). It is sent
as the system prompt, with the retrieved chunks as `<chunk>` elements carrying their ID, NCD
number, title, section, and retired status. Its rules:

1. **Context only.** Use only the supplied chunks. No outside knowledge of Medicare policy, even
   if it seems correct or more current.
2. **Cite.** Every claim must be supported by a chunk in `cited_chunk_ids`; refer to policies by
   NCD number and section.
3. **Coverage versus non-coverage.** Note whether text sits under a covered or non-covered
   heading; read "not", "non-cover", "only when" and "except" exactly; keep conditions and
   limitations attached to any coverage reported.
4. **Refuse when the chunks don't answer.** Set `not_in_context` and say so in one sentence. If
   the chunks answer part of the question, answer that part and say which part they don't
   address.
5. **Retired policies.** When citing a retired chunk, say it is retired and name the replacement.
   Answer from the replacement's chunks if present, or say they weren't retrieved.
6. **References to other NCDs.** If the question is about a policy a chunk refers to by number
   but whose text isn't supplied, refuse, name the policy as the chunk writes it, and cite that
   chunk. Name an NCD number only if it appears literally in a chunk.
7. **Scope.** Report what the policy says. No medical advice; no decision on whether a particular
   patient is eligible or a claim will be paid. The text is the policy as indexed and may not be
   the version in force.
8. **Be concise.** Quote short phrases where exact wording matters.

## Structured output and citations

The model's response is constrained to a JSON schema: `status` (`answered` or
`not_in_context`), `answer`, and `cited_chunk_ids`. The model never writes a citation itself:
each cited ID is looked up in the retrieval results, and the citation (NCD number, title,
section, CMS URL, retired status, replacement) comes from that chunk's metadata. An ID that
wasn't supplied is dropped from the citations and flagged.

## Automated grounding checks

Run on every generated answer (`generate/answer.py`, `_grounding_issues`). An empty list means
no issue was found; the eval counts answers with any issue, and the CLI prints a warning.

1. **Unsupplied citation:** a cited chunk ID that wasn't in the retrieved set.
2. **Uncited answer:** status `answered` with no valid citation.
3. **Unsupported NCD number:** an NCD number in the answer that is neither a retrieved NCD nor
   written in a retrieved chunk. This catches policy numbers supplied from memory.
4. **Retired without replacement:** a cited retired chunk whose replacement NCD the answer
   doesn't name.

## Chunking and indexing safeguards

- **Covered and non-covered text never share a chunk.** A block under a non-covered heading
  never merges, whatever its size.
- **Merges stay within a parent heading** and never cross a top-level section.
- **A retired NCD is one pointer chunk** naming its replacement, so it can't fill the top k
  with superseded fragments.
- **Revision history is not indexed**, so superseded policy wording isn't retrievable.
- **Stored text is raw policy wording.** The title and heading prefix used for embedding is never
  shown or quoted.
- **Holdouts never reach the index:** an assert in `config.py` and a check in `index_chunks`.

## Scope and data handling

- The CLI ends every answer with: "Policy text as indexed, which may not be the version in
  force today. Not medical advice or a coverage decision for any individual."
- No patient data is collected or stored. Each question and its retrieved NCD excerpts are
  sent to the Claude API; the full corpus, the embeddings, and the index stay local.
  Off-topic questions refused by the threshold are never sent.
- NCD text can contain AMA-licensed CPT codes and descriptions, so the corpus (`data/`) and
  raw eval outputs (`eval/results/`, which quote it) are never committed. `ingest/fetch.py`
  rebuilds the corpus from the CMS API. A published eval run is committed only as a trimmed
  copy (`eval/results_published/`), with retrieved chunks listed by ID and scanned for CPT and
  HCPCS code patterns first.
- API credentials come from the environment (`ANTHROPIC_API_KEY`) or `ant auth login`, never
  from files in the repository.

## What the guardrails don't catch

- **Claims are not checked against the text.** The automated checks look at citations and NCD
  numbers, not at whether a sentence is faithful to the chunk it cites. Dates and quoted
  wording were checked by hand in the eval.
- **Inference beyond the text.** In the eval, answers added "about once a year" for an
  11-month rule, and applied general CT rules to CTA, which the NCD doesn't say. Both were
  scored correct, with notes; neither was flagged.
- **Retrieval misses look like complete answers.** When the chunk holding part of the answer
  isn't retrieved, the model answers from what it has, without knowing anything is missing
  (q1 in the eval).
- **Contradictions in the source.** NCD 220.4 gives two answers on screening mammography. The
  guardrails don't detect this; the model reported it in one eval answer, unprompted.
- **Currency.** The index is a snapshot. Answers say the text may not be the version in force;
  they can't say whether it is.
- **The threshold is set from 11 questions.** It sits between 0.259 and 0.599. A question
  scoring between those values hasn't been tested.
