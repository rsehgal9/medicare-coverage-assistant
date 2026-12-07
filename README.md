# Medicare Coverage Policy Assistant

A retrieval-augmented generation system that answers questions about Medicare
coverage from National Coverage Determinations, with section-level citations —
or declines when the documents don't address the question.

## What it does

Medicare's coverage rules are spread across hundreds of separate policy
documents. Asking a general-purpose model produces fluent, unsourced, sometimes
invented answers, which in a billing or care context is actively harmful. This
system retrieves the governing passage first, answers only from it, and cites the
document and section it came from.

**Corpus:** 16 diagnostic imaging NCDs, 90 chunks. Two further imaging NCDs are
deliberately held out to test refusal behaviour.

## Example

**Q: Is FDG PET covered for lung cancer?**

> Yes. NCD 220.6.2 (FDG PET for Lung Cancer) is retired: it was removed from the NCD Manual
> and replaced by NCD 220.6.17 effective April 3, 2009. The answer below comes from NCD
> 220.6.17.
>
> Under the NCD 220.6.17 coverage synopsis (Indications and Limitations of Coverage > 4),
> effective for claims with dates of service on and after June 11, 2013:
> - Non-small cell lung cancer: "Cover" for initial treatment strategy and "Cover" for
>   subsequent treatment strategy.
> - Small cell lung cancer: "Cover" for initial treatment strategy and "Cover" for
>   subsequent treatment strategy.
>
> There is a limit on scans for subsequent treatment (section 3.B.2). Three FDG PET scans
> are nationally covered to guide subsequent anti-tumor treatment strategy after initial
> anti-cancer therapy is completed. Coverage of more than three such scans is determined by
> the local Medicare Administrative Contractors.
>
> Also effective June 11, 2013, CMS ended the National Oncologic PET Registry (NOPR)
> prospective data-collection requirement under Coverage with Evidence Development (CED) for
> all oncologic uses of FDG PET (section A.1).

Cited: 220.6.2 (retired pointer); 220.6.17 §4 Synopsis of Coverage; 220.6.17 §3.B.2
Subsequent Anti-Tumor Treatment Strategy, Nationally Covered Indications; 220.6.17 §A.1
Framework. Each citation links to the NCD on cms.gov.

## Results

Eleven questions, with expected answers taken from the policy text by hand, not
generated. Nine were written **before** the generation layer was built, so the
prompt could not be fitted to them. The expected answers for q8 (retired-policy
handling) and q9 (SPECT, a partial answer) were finalised after early runs, as
noted in `eval/questions.yaml`.

| Metric | Result |
|---|---|
| Retrieval recall@5 | 9 / 9 |
| Refusal accuracy | 11 / 11 |
| Grounding issues | 0 / 11 |
| Answer correctness | 10 / 11 correct, 1 partial (scored by hand against policy text) |
| Errors | 0 |
| Tokens | 33,658 total, ~3,060 per query |

Correctness 10/11. The one partial was q1: the answer gave two of three coverage
requirements and omitted that medical and scientific literature must support use of a
scan for the condition, because chunk 220.1#0 was not retrieved. Generation was faithful
to what it received — this is a retrieval miss, not a generation error. Recall@5 scored
it a hit regardless, since other chunks from 220.1 were retrieved, which is the clearest
demonstration of the document-level recall limitation described below.

Model: Claude Opus 5.5 at effort `medium`. The run is published as
[eval/results_published/2026-12-07.json](eval/results_published/2026-12-07.json). It contains
the run configuration (generation model, embedding model, k, chunking parameters, similarity
threshold, collection count, commit), the metrics, and, per question, the expected and
generated answers, citations, retrieved chunk IDs and scores, token usage, and the hand score.
Scoring notes are in [docs/evaluation.md](docs/evaluation.md) and
[eval/scores.yaml](eval/scores.yaml).

Raw result files (`eval/results/`) are not committed, for the same AMA licensing reason as the
corpus: any run's answers can quote policy text, and policy text can include CPT codes. The
published copy lists retrieved chunks by ID and score only, and was scanned for CPT and HCPCS
code patterns before committing; none were found.

### The threshold finding

**No similarity threshold separates answerable from unanswerable questions.**

| Question | Top-1 score | Expected |
|---|---|---|
| q5 B-scan atherosclerotic narrowing | 0.871 | answerable |
| q8 FDG PET lung cancer | 0.783 | answerable |
| q2 other tests before CT | 0.759 | answerable |
| q4 screening mammogram interval | 0.745 | answerable |
| q7 ultrasound not on Category I or II | 0.730 | answerable |
| q3 screening mammogram at 32 | 0.728 | answerable |
| q1 CT payment requirements | 0.726 | answerable |
| q6 coronary CTA | 0.710 | answerable |
| **q10 FDG PET refractory seizures** | **0.688** | **refuse** |
| q9 SPECT | 0.599 | answerable |
| q11 rotator cuff treatment | 0.259 | refuse |

The seizures holdout scored above an answerable question (q9) and within 0.022 of another
(q6). Any threshold high enough to refuse it would also refuse q9. All five of its retrieved
chunks came from 220.6.13, a neighbouring FDG PET policy: the retriever found the closest
policy *on the topic*, which is what it is built to do. Similarity measures topical
proximity, not answer presence.

So refusal is handled by two mechanisms doing two different jobs:

- **The similarity threshold (0.45)** guards clearly off-topic queries. q11 sits
  at 0.259 with wide margins either side. This is a cheap pre-model check that
  avoids an API call. With one off-topic example it is weakly constrained — a
  guard, not a tuned parameter. A rerun of q11 with the threshold set refused it
  before the model was called.
- **The model's grounding instruction** handles on-topic-but-unanswerable
  queries, which the score cannot distinguish. It refused q10 correctly despite
  its high similarity.

Both refusals were correct, and q10's could not have been achieved by
thresholding alone.

## Architecture

Two pipelines running at different times.

**Indexing** (once, offline): fetch → parse → chunk → embed → Chroma
**Query** (per question): embed question → retrieve top-5 → similarity threshold →
assemble context → generate with citations, or refuse

Generation can never exceed retrieval: if the governing passage isn't retrieved,
no prompt recovers it. The evaluation therefore scores retrieval and generation
separately.

**Stack:** Python, `all-MiniLM-L6-v2` (sentence-transformers), Chroma, Claude Opus 5.5
(Anthropic API).

More detail: [docs/architecture.md](docs/architecture.md) and
[docs/guardrails.md](docs/guardrails.md).

## Design decisions

**Structural chunking.** NCDs are authored in named sections and question types
map onto them, so chunks follow the document's own headings rather than a fixed
character count. Sub-headings are detected two ways — bold-only paragraphs and
labelled short paragraphs (`B.1.`, `C.1`) — because one NCD uses the second form
only. Without that rule, 220.6.17's covered and non-covered cancer indications
sat in a single undivided 3,535-character block. Paragraph splitting is a
fallback for units still over 1,200 characters.

**Full heading paths.** Each chunk carries every heading above it, not just the
nearest. "1. Contraindications" read alone is meaningless; read under
"C. Contraindications and Nationally Non-Covered Indications" it inverts.
Negation is the primary weakness of embedding search, and the parent heading is
where the negation lives.

**The covered/non-covered boundary is inviolable.** A minimum-chunk-size floor
exists to avoid near-empty chunks, but it never merges non-covered text into
covered text regardless of size. That distinction is the primary semantic axis of
this corpus, and a non-covered block absorbed into covered text is the one error
this system cannot afford.

**Retired NCDs are indexed as single pointer chunks.** A retired policy is a
pointer, not a policy. Fragmented, it took four of five retrieval slots on a
question its replacement should have answered.

**Refusal is a first-class outcome**, in three layers: the similarity threshold,
the grounding instruction, and a citation check in code that flags answers with
no citations, cited IDs that were never supplied, retired citations without their
replacement named, and NCD numbers appearing in an answer but in no supplied chunk.

## Limitations

**Prefix dominance on short chunks.** The embedded string prepends title and
heading path, which dominates very short chunks. Measured in both directions: a
43-character retired fragment scored 0.851 against 0.679 for the best chunk of
the current policy on the same question; and a cross-reference naming §220.12
ranked 59th of 90 for a SPECT query, most likely because its parent document's
title pulled it toward cardiac PET, so the referral rule could not fire. The same
property helps when title and query align and hurts when they don't. Fix:
length-weight the prefix, or add a reranker.

**Recall is measured at document level.** It passes when any chunk from the
expected NCD is in the top 5, so it can pass while the answer-bearing chunk is
absent, as in q1 below. It is coarse, but it is stable across chunking changes,
which is what allows chunking strategies to be compared on the same question set.
Chunk-level recall would be stricter and would couple the eval to a specific
chunker.

**Retrieval missed the chunk that answers q1.** Asked what Medicare requires
before it will pay for a CT scan, the system retrieved five 220.1 chunks on
reasonable-and-necessary review, equipment criteria and mobile units. It missed
220.1#0 (Item/Service Description > A. General), which holds the core coverage
sentence: scans are covered if "medical and scientific literature and opinion
support the effective use of a scan for the condition". That chunk ranked 18th of
90 (0.514, against 0.642 for fifth place), so even k = 10 would not have reached
it. The answer gave two of the three requirements and filled the gap from
the mobile-unit chunks, with nothing to signal that anything was missing. Recall
still scored a hit, and the answer was scored partial. This is the one
correctness loss in the eval, and it is a retrieval failure, not a generation
one.

**No recency logic for superseded versions.** Explicitly retired documents are
handled via an `is_retired` flag parsed from the title, because
`effective_end_date` does not mark retirement in this data. A superseded
*version* of a still-active policy would not be caught.

**Cross-reference resolution.** Policy text refers to labelled items ("see item
b") that may sit in a different chunk — a known hard problem in RAG over
regulatory text.

**List splitting.** Overlap is cut at a character count, so chunks inside long
lists open mid-item and duplicate preceding items. Overlapping on whole list
items would be cleaner.

**The minimum-chunk floor never fires** on this corpus. All 12 regular chunks under
200 characters are blocked by the same-parent rule or the covered/non-covered rule.
Correct in general; documented as unexercised here.

**NCDs only.** Local Coverage Determinations, which account for most Medicare
coverage decisions, are out of scope. The system is silent on local policy.

## Corpus observations

NCD 220.4 contains an apparent internal tension: screening mammography is payable
for women over 39 at 11-month intervals, while routine screening of asymptomatic
women aged 50+ is described as medically appropriate "but would not be covered."
Both chunks can be retrieved for the same question. Not scored, because the
expected answer would be ambiguous. In the eval, the answer to q4 (screening
interval) reported the conflict without being asked.

## Scope and guardrails

- Answers from National Coverage Determinations only, as of the version indexed.
  The index is a snapshot.
- No medical advice, and no rulings on whether a particular patient qualifies.
- **No PHI by construction.** The corpus is published policy text. No patient data
  enters the system and no code path accepts it.

## Data and licensing

Source documents come from the CMS Coverage API. **The corpus is not committed to
this repository**, because coverage policies contain CPT and HCPCS codes and CPT
is AMA-licensed. `ingest/fetch.py` rebuilds it from CMS.

## Running it

```
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt
ant auth login
python -m ingest.run_ingest
python cli.py "Is FDG PET covered for lung cancer?"
python -m eval.run_eval
```

`ant auth login` signs in to the Claude API in the browser. Alternatively, set
`ANTHROPIC_API_KEY` as a user environment variable and open a new terminal. The first
ingest downloads the embedding model. `cli.py` with no question starts an interactive
prompt; `--show-chunks` lists what was retrieved.

## Built with Claude Code

I directed the design decisions above — chunking strategy, heading nesting,
retired-document handling, the refusal architecture and the evaluation set, as well as the implementation, and
used Claude Code for debugging and plumbing. The expected answers
in `eval/questions.yaml` were written by hand from the policy text.

## Next steps

1. Chunk-level recall, and a chunking A/B (structural vs paragraph-only) on the
   same question set
2. Hybrid retrieval (keyword + semantic), which would fix exact-identifier lookup
   such as §220.12
3. Local Coverage Determinations — requires a license-agreement token and
   jurisdiction-aware retrieval
4. Run the same eval against a second model provider to show the pipeline doesn't
   depend on one vendor
5. Deploy to a cloud platform
