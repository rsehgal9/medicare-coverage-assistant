# Evaluation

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
