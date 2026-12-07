"""Run every question in eval/questions.yaml through retrieve -> answer and write a dated result file.

    python -m eval.run_eval                    # retrieve -> answer
    python -m eval.run_eval --retrieval-only   # retrieve only: recall@k and the top-1 score table
    python -m eval.run_eval --ids q11          # only the named questions

Scored automatically: retrieval recall@k, refusal accuracy, grounding (questions with any issue).
Not scored: answer correctness. Each answer is written next to its expected answer, to score by hand.

A question whose generation call still fails after retries is recorded with an "error" and left
out of the refusal and grounding denominators; the run carries on. The result file is rewritten
after every question ("complete": false until the last one), so a stopped run keeps what it has.
In full mode, questions are paced PACING_S apart to stay under the API rate limit.
"""
import argparse
import json
import random
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import anthropic
import yaml

import config
from generate.answer import answer
from generate.prompts import GROUNDING_PROMPT_VERSION
from ingest.embed import get_collection
from retrieval.search import retrieve

EVAL_DIR = Path(__file__).parent
QUESTIONS_PATH = EVAL_DIR / "questions.yaml"
RESULTS_DIR = EVAL_DIR / "results"

RETRYABLE_CODES = {408, 409, 429, 500, 502, 503, 504, 529}  # 529: Anthropic API overloaded
MAX_ATTEMPTS = 6
BASE_DELAY_S = 4  # 4, 8, 16, 32, 64 s between attempts, plus jitter
PACING_S = 15  # between questions in full mode


def _answer_with_retry(question: str, results):
    """Returns (Answer, attempts). Re-raises the last error once attempts run out."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return answer(question, results), attempt
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:  # timeouts are connection errors
            if isinstance(e, anthropic.APIStatusError) and e.status_code not in RETRYABLE_CODES:
                raise
            if attempt == MAX_ATTEMPTS:
                raise
            reason = (f"{e.status_code} {type(e).__name__}" if isinstance(e, anthropic.APIStatusError)
                      else type(e).__name__)
            delay = BASE_DELAY_S * 2 ** (attempt - 1) + random.uniform(0, 1)
            print(f"    {reason}, retrying in {delay:.0f}s (attempt {attempt}/{MAX_ATTEMPTS})")
            time.sleep(delay)


def _git_state() -> dict:
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=config.ROOT, capture_output=True, text=True).stdout.strip()
        except OSError:
            return None
    return {"commit": git("rev-parse", "--short", "HEAD"), "dirty": bool(git("status", "--porcelain"))}


def _run_config(started: datetime, retrieval_only: bool) -> dict:
    return {
        "date": started.isoformat(timespec="seconds"),
        "mode": "retrieval_only" if retrieval_only else "full",
        "generation_model": config.GENERATION_MODEL,
        "generation_effort": config.GENERATION_EFFORT,
        "generation_thinking": "adaptive (model default; always on for Opus 5.5)",
        "refusal_fallbacks": "server-side, fallbacks=default",
        "pacing_s": None if retrieval_only else PACING_S,
        "generation_max_tokens": config.GENERATION_MAX_TOKENS,
        "generation_timeout_s": config.GENERATION_TIMEOUT_S,
        "grounding_prompt_version": GROUNDING_PROMPT_VERSION,
        "embed_model": config.EMBED_MODEL,
        "top_k": config.TOP_K,
        "similarity_threshold": config.SIMILARITY_THRESHOLD,
        "chunk_max_chars": config.CHUNK_MAX_CHARS,
        "chunk_min_chars": config.CHUNK_MIN_CHARS,
        "chunk_overlap": config.CHUNK_OVERLAP,
        "collection_count": get_collection().count(),
        "git": _git_state(),
    }


def run_question(q: dict, retrieval_only: bool = False) -> dict:
    expected_ncd = q.get("expected_ncd")
    record = {
        "id": q["id"],
        "question": q["question"],
        "expected_ncd": expected_ncd,
        "expect_refusal": q["expect_refusal"],
        "expect_scope_caveat": q.get("expect_scope_caveat"),
        "notes": q.get("notes"),
        "expected_answer": q["expected_answer"],
        "answer": None,
        "correctness": None,  # scored by hand
    }

    results = retrieve(q["question"])
    retrieved_ncds = [r.metadata["ncd_id"] for r in results]
    record["top1_score"] = round(results[0].score, 4) if results else None
    record["retrieved"] = [{"chunk_id": r.chunk_id, "score": round(r.score, 4)} for r in results]
    record["recall_hit"] = None if expected_ncd is None else expected_ncd in retrieved_ncds
    if retrieval_only:
        return record

    try:
        a, attempts = _answer_with_retry(q["question"], results)
    except Exception as e:  # a partial run is better than no run
        record["error"] = f"{type(e).__name__}: {e}"
        return record

    record.update({
        "answer": a.text,
        "citations": [asdict(c) for c in a.citations],
        "refused": a.refused,
        "refused_by": a.refused_by,
        "refusal_correct": a.refused == q["expect_refusal"],
        "grounding_issues": a.grounding_issues,
        "usage": a.usage,
        "attempts": attempts,
        "error": None,
    })
    return record


def _metrics(records: list[dict], retrieval_only: bool) -> dict:
    ok = [r for r in records if not r.get("error")]
    recall = [r for r in records if r["recall_hit"] is not None]
    if retrieval_only:
        return {
            "questions": len(records),
            f"recall_at_{config.TOP_K}": {"hits": sum(r["recall_hit"] for r in recall), "of": len(recall)},
        }
    return {
        "questions": len(records),
        "errors": len(records) - len(ok),
        f"recall_at_{config.TOP_K}": {"hits": sum(r["recall_hit"] for r in recall), "of": len(recall)},
        "refusal_accuracy": {"correct": sum(r["refusal_correct"] for r in ok), "of": len(ok)},
        "grounding": {"with_issues": sum(bool(r["grounding_issues"]) for r in ok), "of": len(ok)},
        "total_tokens": sum((r["usage"] or {}).get("total_tokens") or 0 for r in ok),
    }


def _yn(v) -> str:
    return "-" if v is None else ("yes" if v else "no")


def _print_summary(records: list[dict], metrics: dict, retrieval_only: bool) -> None:
    if retrieval_only:
        _print_retrieval_table(records)
    else:
        _print_full_table(records)
    _print_score_table(records)

    k = config.TOP_K
    m = metrics
    line = f"\nrecall@{k}: {m[f'recall_at_{k}']['hits']}/{m[f'recall_at_{k}']['of']}"
    if not retrieval_only:
        line += (f"   refusal accuracy: {m['refusal_accuracy']['correct']}/{m['refusal_accuracy']['of']}   "
                 f"grounding issues: {m['grounding']['with_issues']}/{m['grounding']['of']}   "
                 f"errors: {m['errors']}   tokens: {m['total_tokens']}")
    print(line)


def _print_retrieval_table(records: list[dict]) -> None:
    print(f"\n{'id':<5} {'top1':>6}  {'top1 chunk':<12} {'exp_ref':<7} {'exp_ncd':<9} recall")
    for r in records:
        print(f"{r['id']:<5} {r['top1_score']:>6.3f}  {r['retrieved'][0]['chunk_id']:<12} "
              f"{_yn(r['expect_refusal']):<7} {r['expected_ncd'] or '-':<9} {_yn(r['recall_hit'])}")


def _print_full_table(records: list[dict]) -> None:
    print(f"\n{'id':<5} {'top1':>6}  {'refused':<22} {'exp_ref':<7} {'recall':<6} {'ground':>6}  error")
    for r in records:
        refused = "ERROR" if r.get("error") else (_yn(r["refused"]) + (f" ({r['refused_by']})" if r["refused_by"] else ""))
        ground = "-" if r.get("error") else str(len(r["grounding_issues"]))
        print(f"{r['id']:<5} {r['top1_score']:>6.3f}  {refused:<22} {_yn(r['expect_refusal']):<7} "
              f"{_yn(r['recall_hit']):<6} {ground:>6}  {(r.get('error') or '')[:60]}")


def _print_score_table(records: list[dict]) -> None:
    print("\nBy top-1 score (for SIMILARITY_THRESHOLD):")
    print(f"{'top1':>6}  {'id':<5} {'group':<14} question")
    for r in sorted(records, key=lambda r: r["top1_score"], reverse=True):
        group = "expect-refuse" if r["expect_refusal"] else "answerable"
        print(f"{r['top1_score']:>6.3f}  {r['id']:<5} {group:<14} {r['question'][:70]}")
    answerable = [r["top1_score"] for r in records if not r["expect_refusal"]]
    refusals = [r["top1_score"] for r in records if r["expect_refusal"]]
    if answerable and refusals:
        print(f"\nlowest answerable {min(answerable):.3f}, highest expect-refuse {max(refusals):.3f}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--retrieval-only", action="store_true",
                        help="skip generation; report recall@k and the top-1 score table")
    parser.add_argument("--ids", nargs="+", metavar="ID", help="run only these question ids, e.g. q11")
    args = parser.parse_args()
    retrieval_only = args.retrieval_only

    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)  # progress shows when piped
    started = datetime.now()
    questions = yaml.safe_load(QUESTIONS_PATH.read_text(encoding="utf-8"))
    if args.ids:
        unknown = set(args.ids) - {q["id"] for q in questions}
        if unknown:
            parser.error(f"unknown question ids: {', '.join(sorted(unknown))}")
        questions = [q for q in questions if q["id"] in args.ids]
    run_config = _run_config(started, retrieval_only)

    RESULTS_DIR.mkdir(exist_ok=True)
    out = RESULTS_DIR / f"{started:%Y-%m-%d_%H%M%S}{'_retrieval' if retrieval_only else ''}.json"

    def write(records, complete):
        out.write_text(json.dumps({"config": run_config, "complete": complete,
                                   "metrics": _metrics(records, retrieval_only), "questions": records},
                                  indent=2, ensure_ascii=False), encoding="utf-8")

    records = []
    for n, q in enumerate(questions):
        if n and not retrieval_only:
            time.sleep(PACING_S)
        print(f"{q['id']}: {q['question']}")
        records.append(run_question(q, retrieval_only))
        write(records, complete=n == len(questions) - 1)

    _print_summary(records, _metrics(records, retrieval_only), retrieval_only)
    print(f"\nwrote {out.relative_to(config.ROOT)}")


if __name__ == "__main__":
    main()
