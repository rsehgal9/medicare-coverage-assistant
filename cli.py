"""Ask the Medicare Coverage Policy Assistant a question.

    python cli.py "Is FDG PET covered for lung cancer?"
    python cli.py                                  # interactive: one question per line, blank to quit
    python cli.py --show-chunks "..."              # also list retrieved chunks and their scores
    python cli.py --json "..."                     # machine-readable output

Answers come only from the indexed National Coverage Determinations, with a citation for every
source used. When the indexed NCDs don't cover the question, it says so instead of answering.
Needs credentials for the Claude API: ANTHROPIC_API_KEY, or `ant auth login`.
"""
import argparse
import json
import sys
from dataclasses import asdict

import anthropic

import config
from generate.answer import Answer, answer_with_retry
from retrieval.search import retrieve

REFUSAL_REASONS = {
    "no_results": "nothing was retrieved",
    "threshold": "the best match scored below the similarity threshold, so the model was not asked",
    "model": "the retrieved policy text does not answer it",
    "safety_classifier": "the request was declined by the API's safety classifier",
}

FOOTER = ("Policy text as indexed, which may not be the version in force today. "
          "Not medical advice or a coverage decision for any individual.")


def _log_retry(reason: str, delay: float, attempt: int) -> None:
    print(f"  ({reason}; retrying in {delay:.0f}s, attempt {attempt})", file=sys.stderr)


def _print_answer(question: str, a: Answer, results, show_chunks: bool) -> None:
    print(a.text)
    if a.refused:
        detail = REFUSAL_REASONS.get(a.refused_by, a.refused_by)
        if a.refused_by == "threshold":
            detail += f" ({results[0].score:.3f} < {config.SIMILARITY_THRESHOLD})"
        print(f"\nNo answer: {detail}.")

    if a.citations:
        print("\nSources")
        for n, c in enumerate(a.citations, 1):
            retired = f"  [RETIRED, replaced by NCD {c.superseded_by}]" if c.is_retired else ""
            print(f"  [{n}] NCD {c.ncd_id}: {c.title}{retired}")
            if c.heading_path:
                print(f"      {c.heading_path}")
            print(f"      {c.url}")

    if a.grounding_issues:
        print("\nGrounding checks flagged this answer; verify it against the sources:")
        for issue in a.grounding_issues:
            print(f"  - {issue}")

    if show_chunks:
        print("\nRetrieved chunks")
        for r in results:
            print(f"  {r.score:.3f}  {r.chunk_id:<12} {r.metadata['heading_path']}")

    print(f"\n{FOOTER}")


def ask(question: str, show_chunks: bool, as_json: bool) -> int:
    """Answer one question. Returns a process exit code."""
    results = retrieve(question)
    try:
        a, _ = answer_with_retry(question, results, max_attempts=4, on_retry=_log_retry)
    except TypeError as e:
        # The SDK raises a bare TypeError, before sending anything, when no credentials resolve.
        if "authentication method" not in str(e):
            raise
        print("No Claude API credentials found. Run `ant auth login`, or set ANTHROPIC_API_KEY.",
              file=sys.stderr)
        return 2
    except anthropic.AuthenticationError:
        print("The Claude API rejected the credentials (401). Check ANTHROPIC_API_KEY, "
              "or run `ant auth login`.", file=sys.stderr)
        return 2
    except anthropic.AnthropicError as e:
        print(f"The Claude API request failed: {e}", file=sys.stderr)
        return 1

    if as_json:
        print(json.dumps({
            "question": question,
            **asdict(a),
            "retrieved": [{"chunk_id": r.chunk_id, "score": round(r.score, 4)} for r in results],
        }, indent=2, ensure_ascii=False))
    else:
        _print_answer(question, a, results, show_chunks)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask about Medicare National Coverage Determinations.")
    parser.add_argument("question", nargs="*", help="the question; omit for interactive mode")
    parser.add_argument("--show-chunks", action="store_true", help="list retrieved chunks and scores")
    parser.add_argument("--json", action="store_true", help="print the answer as JSON")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    if args.question:
        return ask(" ".join(args.question), args.show_chunks, args.json)

    print("Medicare Coverage Policy Assistant. Ask about the indexed NCDs; a blank line quits.")
    status = 0
    while True:
        try:
            question = input("\nQuestion> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question:
            break
        print()
        status = ask(question, args.show_chunks, args.json)
        if status == 2:  # credentials won't fix themselves between questions
            break
    return status


if __name__ == "__main__":
    sys.exit(main())
