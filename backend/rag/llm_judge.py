"""
LLM-as-Judge evaluation for GNDEC RAG answers.

Implements RAGAS-style metrics using the LLM as a judge:
- Faithfulness: Are all claims in the answer supported by retrieved context?
- Answer Relevance: Does the answer actually address the user's question?
- Context Precision: Is all retrieved context relevant to the question?

These are used as additional scoring dimensions alongside key-fact matching
in the QA test workflow (backend/test_qa_workflow.py).
"""

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def _extract_json_block(text: str) -> Optional[Dict[str, Any]]:
    """Extract a JSON object from LLM output that may contain extra text."""
    import re
    # Try to find JSON code blocks first: ```json ... ```
    match = re.search(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', text, re.IGNORECASE)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # Try to find a JSON block anywhere
    match = re.search(r'\{[\s\S]*\}', text)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass

    # Try to find key-value pairs if JSON parsing fails
    result = {}
    for field in ["faithfulness", "answer_relevance", "context_precision"]:
        match = re.search(rf'"{field}"\s*:\s*([0-9.]+)', text)
        if match:
            try:
                result[field] = float(match.group(1))
            except ValueError:
                pass

    if result:
        return result

    return None


async def llm_judge_score(
    query: str,
    answer: str,
    sources: List[Dict[str, Any]],
    call_model_async,
    max_tokens: int = 1024,
) -> Dict[str, Any]:
    """
    Score an answer using LLM-as-judge with three RAGAS-inspired metrics.

    Returns a dict with:
      - faithfulness: float 0..1 (claims supported by sources)
      - answer_relevance: float 0..1 (answer addresses the question)
      - context_precision: float 0..1 (fraction of sources actually used)
      - overall_score: float 0..1 (average of the three)
      - passed: bool (overall_score >= 0.7)
      - reasons: list of human-readable explanations
    """
    # Build source context for the judge
    source_texts = []
    for i, src in enumerate(sources[:10], 1):  # Limit to top 10 sources for prompt size
        source_texts.append(f"[Source {i}] {src.get('content', '')[:300]}")

    source_text = "\n\n".join(source_texts) if source_texts else "No sources provided."

async def llm_judge_score(
    query: str,
    answer: str,
    sources: List[Dict[str, Any]],
    call_model_async,
    max_tokens: int = 512,
) -> Dict[str, Any]:
    """
    Score an answer using LLM-as-judge with three RAGAS-inspired metrics.

    Returns a dict with:
      - faithfulness: float 0..1 (claims supported by sources)
      - answer_relevance: float 0..1 (answer addresses the question)
      - context_precision: float 0..1 (fraction of sources actually used)
      - overall_score: float 0..1 (average of the three)
      - passed: bool (overall_score >= 0.7)
      - reasons: list of human-readable explanations
    """
    # Build source context for the judge
    source_texts = []
    for i, src in enumerate(sources[:10], 1):  # Limit to top 10 sources for prompt size
        source_texts.append(f"[Source {i}] {src.get('content', '')[:300]}")

    source_text = "\n\n".join(source_texts) if source_texts else "No sources provided."

    judge_prompt = f"""Rate this answer 0.0-1.0 on three dimensions.

QUERY: {query}

ANSWER: {answer}

SOURCES:
{source_text}

Rate:
- faithfulness: How well is the answer supported by sources? (0-1)
- answer_relevance: Does the answer address the user's question? (0-1)
- context_precision: Are sources relevant to the question? (0-1)

Output format:
faithfulness: X.X
answer_relevance: X.X
context_precision: X.X"""

    try:
        result = await call_model_async(
            prompt=judge_prompt,
            max_tokens=max_tokens,
            temperature=0.0,  # Deterministic judging
        )
    except Exception as e:
        logger.error(f"LLM judge call failed: {e}")
        return {
            "faithfulness": 0.5,
            "answer_relevance": 0.5,
            "context_precision": 0.5,
            "overall_score": 0.5,
            "passed": False,
            "reasons": [f"LLM judge call failed: {str(e)}"],
        }

    # Parse key:value lines from the response
    result = _parse_judge_text(result)

    faithfulness = float(result.get("faithfulness", 0.5))
    answer_relevance = float(result.get("answer_relevance", 0.5))
    context_precision = float(result.get("context_precision", 0.5))
    issues = result.get("issues", [])

    # Clamp to [0, 1]
    faithfulness = max(0.0, min(1.0, faithfulness))
    answer_relevance = max(0.0, min(1.0, answer_relevance))
    context_precision = max(0.0, min(1.0, context_precision))

    overall_score = (faithfulness + answer_relevance + context_precision) / 3.0

    return {
        "faithfulness": round(faithfulness, 3),
        "answer_relevance": round(answer_relevance, 3),
        "context_precision": round(context_precision, 3),
        "overall_score": round(overall_score, 3),
        "passed": overall_score >= 0.7,
        "reasons": issues if isinstance(issues, list) else [str(issues)],
    }


def _parse_judge_text(text: str) -> Dict[str, Any]:
    """Parse key:value lines from LLM judge output."""
    import re
    result = {}
    for field in ["faithfulness", "answer_relevance", "context_precision"]:
        match = re.search(rf'{field}\s*:\s*([0-9.]+)', text, re.IGNORECASE)
        if match:
            try:
                result[field] = float(match.group(1))
            except ValueError:
                pass
    return result


async def score_answer_with_llm_judge(
    query: str,
    answer: str,
    sources: List[Dict[str, Any]],
    call_model_async,
    threshold: float = 0.7,
) -> Tuple[bool, List[str], Dict[str, Any]]:
    """
    Score answer using LLM-as-judge.
    Returns (passed, reasons, checks) compatible with test_qa_workflow.score_answer format.
    """
    result = await llm_judge_score(query, answer, sources, call_model_async)

    reasons: List[str] = []
    checks: Dict[str, Any] = {
        "faithfulness": result["faithfulness"],
        "answer_relevance": result["answer_relevance"],
        "context_precision": result["context_precision"],
        "overall_score": result["overall_score"],
    }

    if not result["passed"]:
        reasons.append(f"LLM judge score {result['overall_score']} below threshold {threshold}")
        reasons.extend(result.get("reasons", []))

    passed = result["passed"]
    return passed, reasons, checks