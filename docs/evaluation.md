# Evaluation

## Results

Run `2026-12-07_165824`: 11 questions from `eval/questions.yaml`, `claude-opus-5-5` at effort
`medium`, `all-MiniLM-L6-v2`, k = 5, chunks 1,200 / 200 / 100, 90 chunks indexed, grounding prompt
v1, commit 3b437ef plus uncommitted generate and eval code. A trimmed copy of the run, scanned
for CPT and HCPCS codes, is in `eval/results_published/2026-12-07.json`; raw run outputs are not
committed. Scores are in `eval/scores.yaml`.

| Metric | Result |
|---|---|
| Retrieval recall@5 (document level) | 9 / 9 |
| Refusal accuracy | 11 / 11 |
| Questions with grounding issues | 0 / 11 |
| Correctness, answered questions (hand-scored) | 8 correct, 1 partial, 0 wrong (of 9) |
| Errors | 0 |
| Tokens | 33,658 total, about 3,060 per question |

**Correctness** was scored by hand against the expected answers. Each answer's claims were checked
against the expected answer and its additions against the cited chunks; the proposed scores were
reviewed and accepted. Every date the answers quote appears in a cited chunk.

- q1 is partial: the answer gives two of the three requirements. The missing one ("medical and
  scientific literature and opinion support the effective use of a scan") is in 220.1#0, which
  was not retrieved. This is a retrieval miss that document-level recall scores as a hit.
- Scored correct, with notes: q3 applies the age rule to the person in the question ("A
  32-year-old woman falls under this exclusion"); q4 adds "about once a year", an inference not
  in the policy text; q6 applies NCD 220.1's general CT rules to CTA, which the NCD does not say.
- q4 reported the 220.4 screening contradiction (see Corpus observations) without being asked.

**Refusals: two failure modes, two mechanisms.** The similarity threshold (0.45) guards
off-topic questions: q11 (rotator cuff treatment) scored 0.259. With the threshold set, a rerun
of q11 refused before the model was called (`refused_by: threshold`, no tokens). The main run
predates the threshold, so there q11 was refused by the model. On-topic questions the corpus
cannot answer score like answerable ones: q10 (FDG PET for refractory seizures, a holdout)
scored 0.688, above q9 (0.599), which is answerable. No threshold could refuse q10 without
refusing q9. The model refused q10 on its grounding instruction instead.

**Cost.** About 3,060 tokens per question on average, 33,658 in all, including q11's
3,585-token model call that the threshold now skips. Thinking tokens were 0 on 9 of 11
questions, and about 245 each on q9 and q10.

## Findings

### Short chunks are dominated by their title prefix

Each chunk is embedded as `<title> — <heading path>: <text>`. In a short chunk the prefix is
most of the string, so the chunk embeds as its title rather than its content.

Observed with `all-MiniLM-L6-v2`, k = 5, on the question "Is FDG PET covered for lung cancer?",
when retired NCD 220.6.2 (*FDG PET for Lung Cancer*) was chunked like any other document into
four fragments of 31 to 124 characters:

| Chunk | Text | Score |
|---|---|---|
| 220.6.2#1 (retired) | "220.6.2 - FDG PET for Lung Cancer (RETIRED)", 43 chars | 0.851 |
| 220.6.2#3 (retired) | "See NCD for PET Scans (§220.6).", 31 chars | 0.846 |
| 220.6.2#2 (retired) | the retirement sentence, 124 chars | 0.834 |
| 220.6.2#0 (retired) | "(Replaced with Section 220.6.17)", 32 chars | 0.790 |
| 220.6.17#7 (current) | coverage synopsis table, 1,022 chars | 0.679 |

The retired fragments took the top four places. The 31-character cross-reference says nothing
about lung cancer and still scored 0.846, so the score came from the title. The best chunk of
the current policy, 220.6.17, ranked fifth at 0.679. Its covered and non-covered indication
chunks scored 0.519 and 0.528, outside the top 5.

**Mitigation.** A retired NCD is now indexed as a single pointer chunk: the retirement note as
text, the title in the prefix, `superseded_by` in metadata. After the change, on the same question:

| Rank | Chunk | Score |
|---|---|---|
| 1 | 220.6.2#0 (retired pointer) | 0.783 |
| 2 | 220.6.17#7 | 0.679 |
| 3 | 220.6.17#6 | 0.628 |
| 4 | 220.6.17#1 | 0.627 |
| 5 | 220.6.17#2 | 0.619 |

The retired pointer still ranks first, but it names its replacement, and four of five places now
hold current policy.

**Remaining.** The mechanism is general: any short chunk is pulled toward its title. Short
standalone chunks remain in the index (Cross References of 23 to 104 characters, small
non-covered blocks). Candidate fixes: weight the prefix by chunk length, embed the prefix
separately from the text, or rerank a larger candidate set.

## Metric limitations

### Recall is measured at document level

`recall@k` counts a hit when any chunk from the question's `expected_ncd` appears in the top k.
It can pass while the chunk containing the answer is absent. In the retrieval-only run of
2026-12-07 (k = 5, all 9 answerable questions hit):

- q3 ("screening mammogram for a 32-year-old"): the answer ("under age 35") is in 220.4#1, which
  ranked third. It was retrieved, but the hit was scored on the NCD, not on that chunk.
- q9 ("Does Medicare cover SPECT imaging?"): the hit came from 220.6.8#1. Neither chunk that
  cross-references SPECT (§220.12), 220.6.8#2 and 220.6.1#3, was in the top 5.
- q1 ("What does Medicare require before it will pay for a CT scan?"): one of the three expected
  requirements is in 220.1#0, which was not retrieved, and the generated answer omits it. This is
  the one case in the full run where the gap cost correctness (q1 scored partial).

Chunk-level recall would require listing expected chunk IDs per question. Those IDs come from
the chunker, so a chunking change would mean relisting them.

## Corpus observations

### 220.4 Mammograms contradicts itself on screening

NCD 220.4 (version 1, effective 05/15/1978) gives two answers to whether screening mammography
is covered, both under *Indications and Limitations of Coverage*:

- 220.4#1: "For an asymptomatic woman over age 39, payment may be made for a screening mammography
  performed after at least 11 months have passed following the month in which the last
  screening mammography was performed."
- 220.4#2: "Use of mammograms in routine screening of: (1) asymptomatic women aged 50 and over, and
  (2) asymptomatic women aged 40 or over whose mothers or sisters have had the disease, is
  considered medically appropriate, but would not be covered for Medicare purposes."

The NCD text doesn't say which passage takes precedence. The chunker split the section between
these two passages, so a retrieval that returns only one of the chunks gives only one side.

**Not used as an eval question.** For a screening question about this NCD, the expected answer
depends on how you read the policy. Scoring correctness against it would score the system against
our own interpretation, not against the source. The defensible behaviour is to report both
passages and cite both chunks. That's a qualitative check, not a scored item.
