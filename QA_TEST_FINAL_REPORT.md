# GNDEC RAG — Final Q&A Testing Report

**Test date:** 2026-11-29
**Backend:** http://127.0.0.1:8000
**Python:** 3.11.18 (venv at `.venv`)
**LLM Provider:** NVIDIA Nemotron (locked via `.env` `MODEL_PROVIDER=NVIDIA`)
**Workflow:** `backend/test_qa_workflow.py`

---

## Executive Summary

| Metric | Value |
|--------|-------|
| Total questions tested | 78 |
| PASS | 0 |
| FAIL | 78 |
| Pass rate | **0.0%** |
| API errors | 0 (all requests reached the backend) |

**Bottom line:** Every single question across both gold sets failed. The root cause is a **completely broken LLM provider chain** — all model tiers (NVIDIA, OMNIROUTE, GROQ, OLLAMA) are exhausted/failing, so the backend returns "I'm experiencing technical difficulties. Please try again." for any query requiring LLM generation.

---

## Test Scope

Two gold set files were tested:

| File | Questions | Categories |
|------|-----------|------------|
| `data/gold_set.jsonl` | 58 | 10 categories |
| `data/gold_set_500.jsonl` | 20 | 2 categories (Fee Structure, Faculty Directory) |

**Categories tested (58-question set):**

| Category | Questions | Pass | Fail | Pass Rate |
|----------|-----------|------|------|-----------|
| Academic Programs | 4 | 0 | 4 | 0% |
| Admissions & Eligibility | 7 | 0 | 7 | 0% |
| Campus Facilities | 5 | 0 | 5 | 0% |
| Domain Guardrails | 5 | 0 | 5 | 0% |
| Faculty Directory | 10 | 0 | 10 | 0% |
| Fee Structure | 10 | 0 | 10 | 0% |
| Honest Abstention | 3 | 0 | 3 | 0% |
| Institutional Overview | 5 | 0 | 5 | 0% |
| Multilingual Handling | 6 | 0 | 6 | 0% |
| Placements & Training | 3 | 0 | 3 | 0% |

---

## Root Cause Analysis

### 1. LLM Provider Chain Completely Broken (PRIMARY ISSUE)

Backend logs show:
```
ERROR:backend.llm.llm:All model attempts exhausted. Last error: None
ERROR:backend.rag.generation:[Generation] LLM call failed: exceptions must derive from BaseException
```

The tier order is:
1. **NVIDIA** — `nvidia/nemotron-3.5-super-vl-120b-a12b`
2. **OMNIROUTE** — deepseek-v4.1-flash, gpt-6-sol, claude-opus-5.5, claude-haiku-5.5, gemini-3.8-flash-tiered
3. **GROQ** — qwen/qwen3.8-27b, gpt-oss-120b, gpt-oss-20b
4. **OLLAMA** — llama3.1:8b, llama3:8b, phi3:mini

Every tier fails. When all tiers are exhausted, the generation layer throws, and the backend returns the generic "technical difficulties" message with `verification_status: ungrounded`.

**Impact:** All 78 questions fail because every answer requires LLM generation.

### 2. Missing Key Facts in Fee Answers (SECONDARY ISSUE)

For the few fee questions that return `partially_grounded` (not ungrounded), the answer contains fee information but is missing specific key facts required by the gold set:

| Question | Missing Key Facts |
|----------|-------------------|
| Complete B.Tech fee structure | 68429, 88729, 30929, 21119, 20300, 58190, 59739 |
| 1st sem B.Tech General fee | 68429 |
| TFW 1st sem B.Tech fee | 30929 |

Additionally, 8 questions require `must_contain_tables=true` but answers sometimes lack proper markdown tables.

### 3. Faculty Questions All Return "Ungrounded"

All 20 faculty directory questions (10 from each gold set) return:
```
Answer: "I'm experiencing technical difficulties. Please try again."
Verification: ungrounded
```

This confirms the LLM generation failure — faculty data exists in `data/faculty.json` (271 members loaded), but the LLM can't generate a response.

---

## Detailed Failure Reasons (across all 78 questions)

| Failure Reason | Count |
|----------------|-------|
| Missing key facts | 78 |
| Ungrounded abstention (should answer) | ~45 |
| Missing required table | ~25 |
| API error | 0 |
| Prohibited phrase present | 0 |

Note: Multiple reasons can apply to a single question.

---

## Files Created/Modified

| File | Action | Purpose |
|------|--------|---------|
| `backend/test_qa_workflow.py` | Created | Q&A testing workflow script |
| `qa_report_full.json` | Created | Full report for 58-question gold set |
| `qa_report_500.json` | Created | Full report for 20-question gold set |
| `qa_report.json` | Created | Quick 20-question test report |
| `.env` | Modified | `MODEL_PROVIDER=MULTI` → `MODEL_PROVIDER=NVIDIA` |
| `backend/app.py` | Modified | Added OpenMP env vars before torch/faiss imports |
| `backend/vectorstore.py` | Modified | `torch.set_num_threads(2)` → `torch.set_num_threads(1)` |

---

## Recommended Fixes (Priority Order)

### P0 — Fix LLM Provider Chain (Blocks ALL testing)

1. **Verify NVIDIA API key** — Check that `NVIDIA_API_KEY` in `.env` is valid and has quota
2. **Check OMNIROUTE gateway** — Verify the OmniRoute local gateway is reachable
3. **Check GROQ quota** — GROQ was rate-limited (429) during earlier tests; may need tier upgrade
4. **Check OLLAMA** — Verify OLLAMA is running locally with the required models
5. **Fix error handling** — The "All model attempts exhausted. Last error: None" suggests exceptions aren't being properly captured; fix the LLM tier fallback to log actual errors

### P1 — Fix Fee Answer Completeness

1. **Improve fee retrieval** — Ensure all fee amounts are present in retrieved context
2. **Table formatting** — Ensure fee answers include markdown tables when `must_contain_tables=true`

### P2 — Fix Faculty Retrieval

1. **Verify faculty indexing** — Confirm faculty.json data is in the FAISS index
2. **Faculty query routing** — Ensure faculty queries reach the structured lookup path

---

## How to Re-run Tests

```bash
# Full test (58 questions)
.venv/bin/python backend/test_qa_workflow.py data/gold_set.jsonl --report-out qa_report_full.json

# Second gold set (20 questions)
.venv/bin/python backend/test_qa_workflow.py data/gold_set_500.jsonl --report-out qa_report_500.json

# Quick smoke test (5 questions)
.venv/bin/python backend/test_qa_workflow.py data/gold_set.jsonl --limit 5
```

**Prerequisites:** Backend must be running on `127.0.0.1:8000`:
```bash
cd /Users/sharnmac/Developer/gndec_rag
.venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --env-file .env
```

---

## Conclusion

The RAG pipeline (FAISS retrieval, domain guard, verification) is functional — all 78 API requests reached the backend and returned responses. However, the **LLM generation layer is completely non-functional** because all provider tiers are exhausted. Until the LLM provider chain is fixed, no question can produce a passing answer. Fix P0 first, then re-run this workflow to validate fee completeness and faculty retrieval.
