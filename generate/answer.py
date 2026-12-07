"""Write a grounded, cited answer from retrieved chunks, or refuse.

Refusal levers, recorded in Answer.refused_by so the eval can count how often each one fired:
  "no_results"        retrieval returned nothing; the model is not called
  "threshold"         top score below config.SIMILARITY_THRESHOLD; the model is not called
                      (skipped while the threshold is None)
  "model"             the model judged the context insufficient (status "not_in_context")
  "safety_classifier" the API declined the request (stop_reason "refusal")

Citations are built from retrieval metadata, never from model text: the model returns chunk IDs
only, and an ID that was not supplied is dropped and reported in grounding_issues.

The client makes one attempt per call; answer_with_retry() adds retries with backoff for
transient API errors (rate limits, overload, 5xx, timeouts, dropped connections).
"""
import json
import random
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import anthropic

import config
from generate.prompts import ANSWER_SCHEMA, GROUNDING_PROMPT, REFUSAL_TEXT, user_message

# An NCD number such as 220.1, 220.6.17 or 20.17, not followed by more digits.
_NCD_NUMBER = re.compile(r"(?<![\d.])\d{2,3}(?:\.\d{1,2}){1,2}(?!\.?\d)")

# Status codes worth retrying. 529: Anthropic API overloaded.
RETRYABLE_CODES = {408, 409, 429, 500, 502, 503, 504, 529}
BASE_DELAY_S = 4  # 4, 8, 16, 32, 64 s between attempts, plus jitter

_client: anthropic.Anthropic | None = None


@dataclass
class Citation:
    chunk_id: str
    ncd_id: str
    title: str
    heading_path: str
    url: str
    is_retired: bool
    superseded_by: str | None


@dataclass
class Answer:
    text: str
    citations: list[Citation]
    refused: bool
    refused_by: str | None = None  # see module docstring
    grounding_issues: list[str] = field(default_factory=list)  # automated checks; empty is good
    usage: dict | None = None  # token counts from the API; None when the model was not called


def _client_() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # ANTHROPIC_API_KEY or an `ant auth login` profile. max_retries=0: callers own retries,
        # so eval/run_eval.py can log and count every attempt.
        _client = anthropic.Anthropic(timeout=config.GENERATION_TIMEOUT_S, max_retries=0)
    return _client


def _usage(response) -> dict:
    u = response.usage
    details = getattr(u, "output_tokens_details", None)
    return {
        "model": response.model,  # differs from GENERATION_MODEL if a refusal fallback served it
        "input_tokens": u.input_tokens,
        "output_tokens": u.output_tokens,  # includes thinking
        "thinking_tokens": getattr(details, "thinking_tokens", None),
        "total_tokens": u.input_tokens + u.output_tokens,
    }


def _citation(r) -> Citation:
    m = r.metadata
    return Citation(
        chunk_id=r.chunk_id,
        ncd_id=m["ncd_id"],
        title=m["title"],
        heading_path=m["heading_path"],
        url=m["url"],
        is_retired=m["is_retired"],
        superseded_by=m["superseded_by"] or None,
    )


def _grounding_issues(text: str, status: str, cited_ids: list[str], results) -> list[str]:
    by_id = {r.chunk_id: r for r in results}
    issues = [f"cited chunk {i} was not supplied" for i in cited_ids if i not in by_id]
    cited = [by_id[i] for i in cited_ids if i in by_id]

    if status == "answered" and not cited:
        issues.append("answered without citing any chunk")

    # Every NCD number in the answer must be a supplied NCD or appear literally in a supplied chunk.
    supplied_ncds = {r.metadata["ncd_id"] for r in results}
    supplied_text = "\n".join(r.text for r in results)
    for number in sorted(set(_NCD_NUMBER.findall(text))):
        if number not in supplied_ncds and number not in supplied_text:
            issues.append(f"answer names NCD {number}, which appears in no supplied chunk")

    for r in cited:
        replacement = r.metadata["superseded_by"]
        if r.metadata["is_retired"] and replacement and replacement not in text:
            issues.append(f"cites retired {r.metadata['ncd_id']} without naming replacement {replacement}")
    return issues


def answer(question: str, results) -> Answer:
    """results: list[retrieval.search.RetrievalResult], highest score first."""
    if not results:
        return Answer(text=REFUSAL_TEXT, citations=[], refused=True, refused_by="no_results")
    if config.SIMILARITY_THRESHOLD is not None and results[0].score < config.SIMILARITY_THRESHOLD:
        return Answer(text=REFUSAL_TEXT, citations=[], refused=True, refused_by="threshold")

    response = _client_().beta.messages.create(
        model=config.GENERATION_MODEL,
        max_tokens=config.GENERATION_MAX_TOKENS,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # a classifier false positive is retried on Anthropic's recommended model
        output_config={
            "effort": config.GENERATION_EFFORT,
            "format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
        },
        system=GROUNDING_PROMPT,
        messages=[{"role": "user", "content": user_message(question, results)}],
    )

    usage = _usage(response)
    if response.stop_reason == "refusal":
        return Answer(text=REFUSAL_TEXT, citations=[], refused=True, refused_by="safety_classifier", usage=usage)
    if response.stop_reason == "max_tokens":
        raise RuntimeError(f"answer truncated at max_tokens={config.GENERATION_MAX_TOKENS}")

    data = json.loads("".join(b.text for b in response.content if b.type == "text"))
    by_id = {r.chunk_id: r for r in results}
    cited_ids = list(dict.fromkeys(data["cited_chunk_ids"]))  # dedupe, keep order
    refused = data["status"] == "not_in_context"
    return Answer(
        text=data["answer"],
        citations=[_citation(by_id[i]) for i in cited_ids if i in by_id],
        refused=refused,
        refused_by="model" if refused else None,
        grounding_issues=_grounding_issues(data["answer"], data["status"], cited_ids, results),
        usage=usage,
    )


def answer_with_retry(question: str, results, max_attempts: int = 6,
                      on_retry: Callable[[str, float, int], None] | None = None) -> tuple[Answer, int]:
    """answer(), retrying transient API errors with exponential backoff.

    Returns (Answer, attempts used). on_retry(reason, delay_s, attempt) is called before each wait.
    Re-raises a non-transient error at once, and the last transient one when attempts run out.
    """
    for attempt in range(1, max_attempts + 1):
        try:
            return answer(question, results), attempt
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:  # timeouts are connection errors
            if isinstance(e, anthropic.APIStatusError) and e.status_code not in RETRYABLE_CODES:
                raise
            if attempt == max_attempts:
                raise
            reason = (f"{e.status_code} {type(e).__name__}" if isinstance(e, anthropic.APIStatusError)
                      else type(e).__name__)
            delay = BASE_DELAY_S * 2 ** (attempt - 1) + random.uniform(0, 1)
            if on_retry:
                on_retry(reason, delay, attempt)
            time.sleep(delay)
    raise AssertionError("unreachable")


if __name__ == "__main__":
    # python -m generate.answer "Is FDG PET covered for lung cancer?"
    from retrieval.search import retrieve

    sys.stdout.reconfigure(encoding="utf-8")
    q = " ".join(sys.argv[1:])
    a = answer(q, retrieve(q))
    print(("REFUSED (" + a.refused_by + ")\n" if a.refused else "") + a.text)
    for c in a.citations:
        print(f"  [{c.chunk_id}] NCD {c.ncd_id} {c.title} — {c.heading_path or '(whole document)'}"
              f"{'  RETIRED, see ' + c.superseded_by if c.is_retired else ''}\n      {c.url}")
    for issue in a.grounding_issues:
        print(f"  GROUNDING: {issue}")
    print(f"  usage: {a.usage}")
