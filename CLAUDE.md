# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

GNDEC Tech Support Agent — a multilingual RAG chatbot for Guru Nanak Dev Engineering College (Ludhiana). Frontend: React + Vite. Backend: FastAPI. Retrieval: FAISS (semantic) + BM25 (keyword) hybrid with SerpAPI live web search fallback. LLM providers: GROQ (primary), OMNIROUTE, NVIDIA, OLLAMA (fallback).

## Commands

**Backend (default working directory is repo root):**
- Start server: `.venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --env-file .env`
- Rebuild vector index: `.venv/bin/python backend/build_vector_db.py`
- Run Q&A test workflow: `.venv/bin/python backend/test_qa_workflow.py [gold_set_file] [--limit N] [--report-out path]`
  - Default gold set: `data/gold_set.jsonl`
  - Example single run: `.venv/bin/python backend/test_qa_workflow.py data/gold_set.jsonl --limit 10 --report-out /tmp/report.json`

**Frontend:**
- `cd frontend && npm run dev` (React + Vite)

**Health check:** `curl http://127.0.0.1:8000/health`

**Smoke test API:** `curl -s -X GET "http://127.0.0.1:8000/api/ask?phone=test&session_id=smoke&q=<query>&lang=en" -H "X-API-KEY: naman@1234"`

## Architecture

**Request flow** (`backend/app.py` → `backend/agent.py` → `backend/rag/pipeline.py`):
1. **Policy stage** (`backend/rag/policy.py`): denies sensitive queries, blocks off-topic institutions (GNDU, GNDPC, IIT, etc.), allows GNDEC queries.
2. **Resolution stage** (`backend/rag/resolution.py`): picks SINGLE_HOP, MULTI_HOP, CACHED, DOMAIN_REDIRECT, or ABSTAIN strategy based on query patterns.
3. **Retrieval stage** (`backend/rag/retrieval.py`): FAISS + BM25 hybrid search, then SerpAPI web search if fewer than `SERP_FALLBACK_THRESHOLD` results or query matches live-data keywords.
4. **Generation stage** (`backend/rag/generation.py`): LLM generates answer from retrieved context using system prompt in `SYSTEM_PROMPT`.
5. **Verification stage** (`backend/rag/verification.py`): checks answer groundedness against sources (entity/number overlap, citations, abstention phrases).
6. **Persistence stage**: saves grounded answers to cache/learned facts.

**Direct structured lookups** (bypass LLM generation) for fee and faculty queries — in `backend/agent.py`:
- `build_direct_fee_response()` / `build_direct_faculty_response()` — used when sources contain `_structured_fee` / `_structured_faculty` records.
- Structured data loaded at startup from `data/faculty.json`, `data/fee_structures.json`, `data/courses_offered.json`, `data/admission_process.json` (see `backend/vectorstore.py` lines 47–90).

**Vector store** (`backend/vectorstore.py`): loads FAISS index from `backend/faiss_store/`, builds BM25 index from `META`. Dynamic indexing via `add_to_vector_db()` persists new facts to `data/learned_facts.json`.

**Domain guard** (`backend/domain_guard.py`): similarity-based out-of-domain check with threshold `DOMAIN_GUARD_THRESHOLD` (default 0.38). `GNDEC_KEYWORDS` and `COLLEGE_KEYWORDS` sets determine GNDEC relevance.

**LLM tiering** (`backend/llm/llm.py`): `_get_model_tiers()` builds provider+model list from `PROVIDER_PRIORITY`/`GROQ_MODEL_PRIORITY` env vars. Rate-limited models go on cooldown (`_mark_model_cooldown`). GROQ free tier has strict TPD/OTPM limits — expect 429s under load.

## Key Data Files

- `data/gold_set.jsonl` — 58 verified Q&A pairs with `query`/`ground_truth` fields, 10 categories.
- `data/test_500_questions.jsonl` — 500-question test set used by `test_qa_workflow.py`.
- `data/faculty.json` — 271 faculty records (department, name, designation, email, etc.).
- `data/fee_structures.json` — fee Q&A pairs.
- `data/courses_offered.json`, `data/admission_process.json`, `data/notices.json`, `data/tnp_data.json`, `data/datesheets.json` — structured Q&A.
- `data/train_pairs.jsonl`, `data/val_pairs.jsonl` — retrieval pairs (anchor/positive/source).

## Important Notes

- GROQ free-tier rate limits (200k TPD daily, 1000 OTPM) cause widespread 429s; the test workflow will show near-100% failure if rate limits are exhausted. Upgrade GROQ tier or switch `MODEL_PROVIDER` in `.env` for full test runs.
- The backend must be running on port 8000 before running the Q&A test workflow.
- Frontend is at `frontend/` — not part of backend test workflow.
- `backend/test_qa_workflow.py` scores answers against ground truth: key facts must be present, `must_contain_tables` must be satisfied, prohibited phrases absent, abstention correct when `should_abstain=true`.
- The `.env` file contains API keys — never commit it.
- Vector index lives in `backend/faiss_store/` — rebuild with `build_vector_db.py` after changing source data.

## Scoring Criteria (from QA_500_FINAL_REPORT.md)

Common failure modes to watch for:
- **Mass abstention (ungrounded)**: model says "I'm experiencing technical difficulties" because retrieval returned no sources → fix retrieval (FAISS/BM25) or structured data lookup.
- **Missing tables**: fee questions require `must_contain_tables=true` — answers must include Markdown tables.
- **Missing key facts**: specific values (fee amounts like 68429, 88729, HOD names, emails, program counts) must appear in answers.
- **Inverted guardrail logic**: out-of-domain questions answered when they should be abstained on, and vice versa.
