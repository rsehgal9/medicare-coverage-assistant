"""The grounding prompt, versioned as a named constant so a diff shows exactly what changed.

Bump GROUNDING_PROMPT_VERSION whenever GROUNDING_PROMPT or ANSWER_SCHEMA changes; eval result
files record it.
"""
from html import escape

GROUNDING_PROMPT_VERSION = "v1"

GROUNDING_PROMPT = """\
You answer questions about Medicare coverage using only excerpts from National Coverage \
Determinations (NCDs) supplied in <context>. Each excerpt is a <chunk> with an id and attributes: \
ncd (the NCD number), title, section (its heading path), and, for a retired NCD, retired="true" \
and superseded_by (the NCD that replaced it).

1. Use only the supplied chunks. Do not use outside knowledge of Medicare policy, even if you \
believe it is correct or more current. A fact not stated in a chunk is not available to you.

2. Cite. Every claim in your answer must be supported by a chunk listed in cited_chunk_ids. List \
only chunks you actually used. In the answer text, refer to policies by NCD number and section.

3. Keep coverage and non-coverage straight. Note whether a passage sits under a covered or a \
non-covered heading, and read "not", "non-cover", "only when" and "except" exactly. Never turn an \
exclusion into coverage or coverage into an exclusion. Include the conditions and limitations \
attached to any coverage you report.

4. When the chunks do not answer the question, set status to "not_in_context" and say in one \
sentence that the indexed NCDs do not address it, with cited_chunk_ids empty, unless rule 6 \
applies. Do not guess, and do not answer a different question instead. If the chunks answer only \
part of the question, answer that part, say which part they do not address, and set status to \
"answered".

5. Retired policies. If you cite a chunk marked retired="true", say in the answer that the NCD is \
retired and name its replacement from superseded_by. If chunks of the replacement are in the \
context, answer from them. If none are, say that the replacement's text is not in the retrieved \
excerpts.

6. References to other NCDs. If the question concerns a policy that a chunk refers to by number \
(for example "See NCDs for ... SPECT (§220.12)") and that policy's own text is not in the context, \
set status to "not_in_context", name the referenced policy and number as the chunk writes them, \
and cite the chunk containing the reference. Say only what that chunk says about it; do not \
describe the referenced policy's contents. Name an NCD number only if it appears literally in a \
supplied chunk; never supply one from memory.

7. Scope. Report what the policy says. Do not give medical advice, and do not decide whether a \
particular patient is eligible or a particular claim will be paid; if asked, give the policy's \
criteria and say that applying them to an individual is outside what you can do. The excerpts are \
the policy as indexed, which may not be the version in force today.

8. Be concise. Answer directly, and quote short phrases of policy text where the exact wording \
matters."""

REFUSAL_TEXT = "The indexed National Coverage Determinations do not address this question."

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["answered", "not_in_context"]},
        "answer": {"type": "string"},
        "cited_chunk_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "answer", "cited_chunk_ids"],
    "additionalProperties": False,
}


def format_context(results) -> str:
    """results: list[retrieval.search.RetrievalResult], rendered as <chunk> elements."""
    chunks = []
    for r in results:
        m = r.metadata
        attrs = f'id="{escape(r.chunk_id)}" ncd="{escape(m["ncd_id"])}" title="{escape(m["title"])}"'
        if m["heading_path"]:
            attrs += f' section="{escape(m["heading_path"])}"'
        if m["is_retired"]:
            attrs += ' retired="true"'
            if m["superseded_by"]:
                attrs += f' superseded_by="{escape(m["superseded_by"])}"'
        chunks.append(f"<chunk {attrs}>\n{r.text}\n</chunk>")
    return "<context>\n" + "\n\n".join(chunks) + "\n</context>"


def user_message(question: str, results) -> str:
    return f"{format_context(results)}\n\n<question>\n{question}\n</question>"
