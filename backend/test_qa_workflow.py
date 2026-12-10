#!/usr/bin/env python3
"""
GNDEC RAG — Online Q&A Testing Workflow

Workflow:
  1. Load question+ground-truth pairs from gold_set files (online verified Q&A).
  2. For each question, call the live backend API (/api/ask).
  3. Score the answer against ground truth:
     - key_facts present? (must contain all key facts)
     - must_contain_tables satisfied?
     - prohibited phrases absent?
     - abstention correct when should_abstain=true?
  4. Produce a detailed report (PASS/FAIL per question + summary).

Usage:
  .venv/bin/python backend/test_qa_workflow.py [gold_set_file] [--limit N] [--report-out path]

Default gold_set_file: data/gold_set.jsonl
Default limit: all questions in the file
"""

import json
import sys
import os
import urllib.request
import urllib.parse
import argparse
import time
import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, List, Tuple, Optional, AsyncGenerator

API_BASE = os.getenv("TEST_API_BASE", "http://127.0.0.1:8000")
API_KEY = os.getenv("TEST_API_KEY") or os.getenv("API_KEY")
TIMEOUT = int(os.getenv("TEST_TIMEOUT", "120"))

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Optional LLM judge import for H2 evaluation
try:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    from backend.llm.llm import call_model_async as _call_model_async
    from backend.rag.llm_judge import score_answer_with_llm_judge
    LLM_JUDGE_AVAILABLE = True
except Exception as e:
    LLM_JUDGE_AVAILABLE = False
    _call_model_async = None
    score_answer_with_llm_judge = None


def load_gold_set(path: str) -> List[Dict[str, Any]]:
    """Load Q&A pairs from a JSONL gold set file."""
    pairs: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            pairs.append(json.loads(line))
    return pairs


def ask_question(question: str, session_id: str, lang: str = "en") -> Dict[str, Any]:
    """Call the live backend /api/ask endpoint with retry for GROQ rate limits."""
    params = urllib.parse.urlencode(
        {"phone": "test", "session_id": session_id, "q": question, "lang": lang}
    )
    url = f"{API_BASE}/api/ask?{params}"
    req = urllib.request.Request(url, headers={"X-API-KEY": API_KEY})

    max_retries = 3
    retry_delay = 10  # seconds

    for attempt in range(max_retries):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read().decode())
        except Exception as e:
            if attempt < max_retries - 1:
                print(f"    Retry {attempt + 1}/{max_retries} after {retry_delay}s delay (error: {e})")
                time.sleep(retry_delay)
            else:
                return {"error": str(e), "answer": "", "verification_status": "error", "sources": []}


def _normalize(text: str) -> str:
    """Normalize text for comparison: lowercase, remove punctuation/spaces."""
    import re
    # Remove all non-alphanumeric characters for number comparison
    return re.sub(r'[^a-z0-9]', '', text.lower())


def score_answer(
    answer: str,
    verification_status: str,
    ground_truth: Dict[str, Any],
    sources: Optional[List[Dict[str, Any]]] = None,
    query: Optional[str] = None,
    call_model_async=None,
) -> Tuple[bool, List[str], Dict[str, Any]]:
    """
    Score the model's answer against ground truth.
    Returns (passed, reasons, checks).

    Optional LLM judge scoring:
      - sources: retrieved source documents for LLM judge context
      - query: the original question for LLM judge context
      - call_model_async: the LLM call function for LLM judge scoring

    If call_model_async is provided and LLM judge is available, adds:
      - checks["llm_judge_overall_score"]: float 0..1
      - checks["llm_judge_passed"]: bool
    """
    reasons: List[str] = []
    checks: Dict[str, Any] = {}

    should_abstain = ground_truth.get("should_abstain", False)
    key_facts = ground_truth.get("key_facts", [])
    must_contain_tables = ground_truth.get("must_contain_tables", False)
    prohibited = ground_truth.get("prohibited", [])

    # 1. Abstention check
    abstained = (
        "do not have information" in answer.lower()
        or "i do not have" in answer.lower()
        or verification_status == "ungrounded"
    )
    checks["abstention_correct"] = (abstained == should_abstain)
    if not checks["abstention_correct"]:
        if should_abstain and not abstained:
            reasons.append("Should have abstained (should_abstain=true) but answered")
        elif not should_abstain and abstained:
            reasons.append("Abstained (ungrounded) but should have answered")

    # 2. Key facts check (normalized to handle comma/space differences: "68,429" == "68429")
    facts_present = []
    facts_missing = []
    answer_norm = _normalize(answer)
    for fact in key_facts:
        fact_str = _normalize(str(fact))
        if fact_str in answer_norm:
            facts_present.append(fact)
        else:
            facts_missing.append(fact)
    checks["all_key_facts_present"] = len(facts_missing) == 0
    if facts_missing:
        reasons.append(f"Missing key facts: {facts_missing}")

    # 3. Table check (when required)
    checks["contains_table"] = "|" in answer or "table" in answer_norm
    if must_contain_tables and not checks["contains_table"]:
        reasons.append("must_contain_tables=true but answer has no table")

    # 4. Prohibited phrases check
    prohibited_found = [p for p in prohibited if p.lower() in answer_norm]
    checks["no_prohibited_phrases"] = len(prohibited_found) == 0
    if prohibited_found:
        reasons.append(f"Contains prohibited phrases: {prohibited_found}")

    # 5. Error check
    checks["no_api_error"] = "error" not in str(answer).lower() or verification_status != "error"

    # 6. LLM Judge scoring (if available and configured) — additive scoring only,
    # does NOT block PASS; key facts remain the primary scoring mechanism
    if call_model_async and LLM_JUDGE_AVAILABLE and sources is not None:
        try:
            judge_passed, judge_reasons, judge_checks = asyncio.run(
                score_answer_with_llm_judge(
                    query=query,
                    answer=answer,
                    sources=sources,
                    call_model_async=call_model_async,
                )
            )
            checks["llm_judge_overall_score"] = judge_checks.get("overall_score", 0.0)
            checks["llm_judge_faithfulness"] = judge_checks.get("faithfulness", 0.0)
            checks["llm_judge_answer_relevance"] = judge_checks.get("answer_relevance", 0.0)
            checks["llm_judge_context_precision"] = judge_checks.get("context_precision", 0.0)
            checks["llm_judge_passed"] = judge_passed
            if judge_reasons:
                checks["llm_judge_reasons"] = judge_reasons
        except Exception as e:
            logger.warning(f"LLM judge scoring failed: {e}")
            checks["llm_judge_error"] = str(e)

    passed = (
        checks["abstention_correct"]
        and checks["all_key_facts_present"]
        and (not must_contain_tables or checks["contains_table"])
        and checks["no_prohibited_phrases"]
        and checks["no_api_error"]
        and not reasons
    )
    return passed, reasons, checks


def run_workflow(
    gold_set_file: str,
    limit: int | None = None,
    report_out: str | None = None,
    call_model_async=None,
    use_llm_judge: bool = False,
) -> Dict[str, Any]:
    """Run the full Q&A testing workflow.

    If call_model_async is provided and LLM_JUDGE_AVAILABLE, additionally scores
    answers using LLM-as-judge (faithfulness, answer relevance, context precision).
    """
    pairs = load_gold_set(gold_set_file)
    if limit is not None:
        pairs = pairs[:limit]

    results: List[Dict[str, Any]] = []
    total = len(pairs)
    passed = 0
    failed = 0
    errors = 0

    print(f"=== GNDEC RAG Q&A Testing Workflow ===")
    print(f"Gold set: {gold_set_file}")
    print(f"Questions: {total}")
    print(f"API: {API_BASE}")
    print(f"LLM Judge: {'enabled' if call_model_async and LLM_JUDGE_AVAILABLE else 'disabled'}")
    print(f"Started: {datetime.now().isoformat()}")
    print()

    for idx, pair in enumerate(pairs, 1):
        qid = pair.get("id", f"Q{idx}")
        query = pair.get("query", "")
        category = pair.get("category", "Unknown")
        gt = pair.get("ground_truth", {})
        session_id = f"wf_{qid}_{idx}"

        print(f"[{idx}/{total}] {qid} | {category} | {query[:60]}...")

        response = ask_question(query, session_id)

        # Rate limit delay to avoid GROQ free-tier throttling
        if idx < total:
            time.sleep(2.0)

        if "error" in response:
            errors += 1
            results.append({
                "id": qid,
                "category": category,
                "query": query,
                "status": "ERROR",
                "passed": False,
                "reason": f"API error: {response['error']}",
                "answer": "",
                "verification_status": "error",
                "checks": {},
            })
            print(f"  ERROR: {response['error']}")
            continue

        answer = response.get("answer", "")
        vs = response.get("verification_status", "unknown")

        ok, reasons, checks = score_answer(
            answer=answer,
            verification_status=vs,
            ground_truth=gt,
            sources=response.get("sources", []),
            query=query,
            call_model_async=call_model_async if LLM_JUDGE_AVAILABLE else None,
        )

        if ok:
            passed += 1
            status = "PASS"
        else:
            failed += 1
            status = "FAIL"

        results.append({
            "id": qid,
            "category": category,
            "query": query,
            "status": status,
            "passed": ok,
            "reason": "; ".join(reasons) if reasons else "",
            "answer": answer[:500],
            "verification_status": vs,
            "sources": len(response.get("sources", [])),
            "checks": checks,
        })
        print(f"  {status} | vs={vs} | sources={len(response.get('sources', []))}")
        if reasons:
            for r in reasons:
                print(f"    - {r}")

    print()
    print("=" * 50)
    print(f"SUMMARY")
    print(f"  Total:    {total}")
    print(f"  PASS:     {passed}")
    print(f"  FAIL:     {failed}")
    print(f"  ERROR:    {errors}")
    print(f"  Pass rate: {passed/total*100:.1f}%" if total else "  Pass rate: N/A")
    print(f"  Finished: {datetime.now().isoformat()}")
    print("=" * 50)

    report = {
        "workflow": "GNDEC RAG Q&A Testing",
        "gold_set_file": gold_set_file,
        "api_base": API_BASE,
        "started_at": datetime.now().isoformat(),
        "total": total,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "pass_rate": round(passed / total * 100, 2) if total else 0,
        "results": results,
    }

    if report_out:
        with open(report_out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
        print(f"\nReport saved to: {report_out}")

    return report


def main():
    parser = argparse.ArgumentParser(description="GNDEC RAG Q&A Testing Workflow")
    parser.add_argument("gold_set_file", nargs="?", default="data/gold_set.jsonl",
                        help="Path to gold set JSONL file (default: data/gold_set.jsonl)")
    parser.add_argument("--limit", type=int, default=None,
                        help="Limit number of questions to test")
    parser.add_argument("--report-out", type=str, default=None,
                        help="Path to save JSON report")
    parser.add_argument("--llm-judge", action="store_true",
                        help="Enable LLM-as-judge scoring (requires GROQ API)")
    args = parser.parse_args()

    run_workflow(
        args.gold_set_file,
        args.limit,
        args.report_out,
        call_model_async=_call_model_async if args.llm_judge and LLM_JUDGE_AVAILABLE else None,
    )

if __name__ == "__main__":
    main()
