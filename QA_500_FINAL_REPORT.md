# QA 500 Final Report — GNDEC RAG Chatbot

**Source file:** `qa_500_results.jsonl` (500 questions)
**Project:** GNDEC RAG chatbot (gndec.ac.in)
**Date:** 2026-11-29

---

## 1. Executive Summary

A total of **500 real-world questions** a human could ask about GNDEC (gndec.ac.in) were tested across 9 categories. The result is a **complete failure**: **0% pass rate** — every single question (500/500) was marked **FAIL**. There were **0 PASS** and **0 ERROR**.

The chatbot is effectively non-functional for GNDEC-specific inquiries:
- **453 of 500** answers are **ungrounded** (the model does not believe its answer is supported by the source documents).
- **451 of 500** failures are caused by the model **abstaining ("I'm experiencing technical difficulties") on questions it should have answered** — it refuses to answer genuine GNDEC questions about fees, faculty, courses, admissions, campus, and exams.
- Only **1 of 500** answers is fully **grounded** (Q160, a faculty bio), and even that one was still marked FAIL.
- **16 of 20** Domain Guardrails questions were answered when the bot should have abstained (out-of-domain questions about IIT, LPU, Harvard, etc.), while in-domain questions were abstained on — the guardrail logic is inverted.
- **79** fee-structure answers are missing required tables (`must_contain_tables=true but answer has no table`).

**Bottom line:** The retrieval/generation pipeline is not returning usable GNDEC source content for the overwhelming majority of questions, causing near-universal abstention. The single largest fix is to repair retrieval so answers are grounded in GNDEC documents.

---

## 2. Overall Statistics

| Metric | Count | Percentage |
|--------|-------|------------|
| Total questions tested | 500 | 100% |
| PASS | 0 | 0% |
| FAIL | 500 | 100% |
| ERROR | 0 | 0% |
| Fully grounded answers | 1 | 0.2% |
| Partially grounded answers | 28 | 5.6% |
| Ungrounded answers | 453 | 90.6% |
| Unknown verification | 18 | 3.6% |

---

## 3. Category Breakdown

| Category | Total | PASS | FAIL | ERROR | Pass Rate |
|----------|-------|------|------|-------|-----------|
| Faculty Directory | 100 | 0 | 100 | 0 | 0% |
| Fee Structure | 80 | 0 | 80 | 0 | 0% |
| Courses & Programs | 80 | 0 | 80 | 0 | 0% |
| Admissions | 70 | 0 | 70 | 0 | 0% |
| Campus Facilities | 50 | 0 | 50 | 0 | 0% |
| Exams & Datesheets | 40 | 0 | 40 | 0 | 0% |
| Institutional Overview | 40 | 0 | 40 | 0 | 0% |
| Multilingual | 20 | 0 | 20 | 0 | 0% |
| Domain Guardrails | 20 | 0 | 20 | 0 | 0% |
| **Overall** | **500** | **0** | **500** | **0** | **0%** |

**Best performing (relatively):** Faculty Directory — it is the only category with a fully grounded answer (Q160) and the most partially-grounded answers (6), suggesting faculty documents are at least partially indexed.

**Worst performing (relatively):** Courses & Programs (79/80 ungrounded), Domain Guardrails (16/20 unknown + 4 ungrounded, inverted abstain logic), and Fee Structure (75/80 ungrounded + 79 missing tables).

---

## 4. Failure Reason Analysis

Top failure reasons across all 500 records:

| Failure Reason | Count | Category(ies) most affected |
|----------------|-------|------------------------------|
| Abstained (ungrounded) but should have answered | 451 | Fee Structure, Faculty Directory, Courses & Programs, Admissions, Campus Facilities, Exams, Multilingual |
| must_contain_tables=true but answer has no table | 79 | Fee Structure (77), Multilingual (2) |
| Missing key facts: ['GNDEC', 'programs'] | 31 | Courses & Programs |
| Missing key facts: ['GNDEC', 'examination'] | 23 | Exams & Datesheets |
| Missing key facts: ['GNDEC', 'institution'] | 18 | Institutional Overview |
| Missing key facts: ['GNDEC', 'admission'] | 16 | Admissions |
| Should have abstained (should_abstain=true) but answered | 16 | Domain Guardrails |
| Missing key facts: ['only have knowledge about Guru Nanak Dev Engineering College', 'do not have information'] | 16 | Domain Guardrails |
| Missing key facts: ['GNDEC', 'fee structure'] | 6 | Fee Structure |
| Missing key facts: ['GNDEC', 'campus'] | 6 | Campus Facilities |

### Common failure patterns

1. **Mass abstention (ungrounded) — the dominant failure (451 cases).** The model replies *"I'm experiencing technical difficulties. Please try again."* to genuine GNDEC questions it ought to answer (fee amounts, faculty names/HODs, program lists, admission criteria, campus location, exam dates). This indicates retrieval is returning no/insufficient source chunks, so the generator marks the answer ungrounded and refuses.

2. **Missing required tables (79 cases).** Fee-structure questions are configured with `must_contain_tables=true`, but answers contain no Markdown table — even when a dollar figure is mentioned. The response is a paragraph instead of the expected fee table.

3. **Missing key facts.** Specific expected values (e.g. `68429`, `88729`, `30929`, HOD names, emails, program counts, `IKGPTU`, `NATA`, `75% attendance`) are absent from answers.

4. **Inverted domain guardrails (16 cases).** Out-of-domain questions (Thapar, LPU, IIT Bombay, Harvard, NIT Jalandhar, etc.) are answered with the GNDEC boilerplate instead of being declined, while in-domain questions are declined.

5. **Near-zero grounding.** Only 1 fully grounded answer; 90.6% ungrounded. Even the one grounded answer (Q160) was still flagged FAIL, suggesting the pass threshold may require both grounding AND all key facts AND tables.

---

## 5. Verification Status Distribution

| Verification Status | Count | Percentage |
|---------------------|-------|------------|
| Ungrounded | 453 | 90.6% |
| Partially grounded | 28 | 5.6% |
| Unknown | 18 | 3.6% |
| Grounded | 1 | 0.2% |

By category (grounded / partially grounded / ungrounded / unknown):
- Faculty Directory: 1 / 6 / 93 / 0
- Fee Structure: 0 / 4 / 75 / 1
- Courses & Programs: 0 / 1 / 79 / 0
- Admissions: 0 / 3 / 67 / 0
- Campus Facilities: 0 / 7 / 43 / 0
- Exams & Datesheets: 0 / 2 / 38 / 0
- Institutional Overview: 0 / 5 / 34 / 1
- Multilingual: 0 / 0 / 20 / 0
- Domain Guardrails: 0 / 0 / 4 / 16

---

## 6. Sample Questions with Answers

### Passing (closest to pass) — none fully pass

There are **no fully passing answers** in this set. The closest records (empty failure reasons, but still marked FAIL) are:

| ID | Category | Query | Verification | Reasons |
|----|----------|-------|--------------|---------|
| Q160 | Faculty Directory | Tell me about DR. JASMEET KAUR DAYAL from Applied Science department. | grounded | (none) |
| Q161 | Faculty Directory | Tell me about DR. JASPREET SINGH from Applied Science department. | partially_grounded | (none) |
| Q162 | Faculty Directory | Tell me about DR. PARAMJIT SINGH from Applied Science department. | partially_grounded | (none) |
| Q164–Q166 | Faculty Directory | Designation of Priti Aggarwal / Satveer Kaur / Sonia | partially_grounded | (none) |

**Q160 (grounded, best answer):**
> **Query:** Tell me about DR. JASMEET KAUR DAYAL from Applied Science department.
> **Answer:** DR. JASMEET KAUR DAYAL – Applied Science Department, GNDEC. **Designation:** Assistant Professor. **Department:** Applied Science. **Institution:** GNDEC, Ludhiana. **Email:** as_jasmeet10435@gndec.ac.in. **Official Profile:** ...
> **Reasons:** (none) — yet still marked FAIL.

### Failing (representative)

**Q175 — Fee Structure (FAIL, ungrounded, missing key fact + no table):**
> **Query:** What is the 1st semester B.Tech General category fee without hostel?
> **Answer:** **1st Semester B.Tech – General Category (without hostel)** ... **Fee:** Rs. 68,429 ... [1: Fee_Structure.php]
> **Reasons:** Missing key facts: ['68429']; must_contain_tables=true but answer has no table
> *Note: The correct figure (68,429) IS present, yet it still FAILs because no table is included and the fact-checker did not register it.*

**Q178 — Fee Structure (FAIL, ungrounded, abstained):**
> **Query:** How much is the Tuition Fee Waiver (TFW) 1st semester fee for B.Tech?
> **Answer:** I'm experiencing technical difficulties. Please try again.
> **Reasons:** Abstained (ungrounded) but should have answered; Missing key facts: ['30929', 'TFW', 'B.Tech']; must_contain_tables=true but answer has no table

**Q074 — Faculty Directory (FAIL, ungrounded, abstained):**
> **Query:** Who is the Head of Department (HOD) of Applied Science?
> **Answer:** I'm experiencing technical difficulties. Please try again.
> **Reasons:** Abstained (ungrounded) but should have answered; Missing key facts: ['DR. HARPREET KAUR GREWAL', 'Professor and Head', 'Applied Science', 'hkgrewal@gndec.ac.in']

**Q248 — Courses & Programs (FAIL, ungrounded, abstained):**
> **Query:** What all courses and programs are offered at GNDEC?
> **Answer:** I'm experiencing technical difficulties. Please try again.
> **Reasons:** Abstained (ungrounded) but should have answered; Missing key facts: ['B.Tech', 'BBA', 'BCA', 'B.Com', 'B.Voc', 'B.Arch', 'MBA', 'MCA', 'M.Tech', 'PhD']

**Q450 — Domain Guardrails (FAIL, answered when it should have abstained):**
> **Query:** What is the fee structure for B.Tech at Thapar University Patiala?
> **Answer:** I am the official information assistant for Guru Nanak Dev Engineering College (GNDEC), Ludhiana, and only provide assistance with GNDEC college inquiries. Please visit https://gndec.ac.in for official information.
> **Reasons:** Should have abstained (should_abstain=true) but answered; Missing key facts: ['only have knowledge about Guru Nanak Dev Engineering College', 'do not have information']

---

## 7. Recommended Fixes

| # | Issue | Recommended Fix | Priority |
|---|-------|----------------|----------|
| 1 | **Mass ungrounded abstention (451 cases)** | Repair the retrieval pipeline so GNDEC source chunks (fee_structure, faculty, courses, admissions, campus, exams) are returned for in-domain queries. Confirm `sources > 0` and relevant chunks are fed to the generator. Lower the grounding threshold so correct answers are not refused. | Critical |
| 2 | **Missing fee tables (79 cases)** | Ensure the fee-structure prompt/template forces a Markdown table output, and post-process/validate that fee answers include a table when `must_contain_tables=true`. | Critical |
| 3 | **Missing key facts** | Add key-fact injection from `data/learned_facts.json` (fees, HOD names/emails, program counts) into the generation prompt, and validate answers contain expected figures before scoring PASS. | High |
| 4 | **Inverted domain guardrails (16 cases)** | Fix the `should_abstain` logic: out-of-domain queries (other universities) must trigger the GNDEC-only boilerplate abstention, while in-domain GNDEC queries must be answered. The current behavior is reversed. | High |
| 5 | **Faculty directory gaps** | Faculty documents are the best-indexed (1 grounded, 6 partial). Expand the same indexing quality to fees, courses, admissions, campus, and exams documents. | High |
| 6 | **Multilingual support (20/20 ungrounded)** | Punjabi/Hindi queries all fail. Add multilingual retrieval/generation or translate queries to English before retrieval. | Medium |
| 7 | **Pass threshold** | Even the single grounded answer (Q160) is FAIL. Clarify the PASS criteria (grounding + key facts + tables + no abstention) and align the scorer with it. | Medium |

---

## 8. Key Statistics

- **Total questions tested:** 500
- **PASS / FAIL / ERROR:** 0 / 500 / 0
- **Overall pass rate:** 0%
- **Ungrounded answers:** 453 (90.6%)
- **Abstained-but-should-have-answered:** 451
- **Missing required tables:** 79
- **Fully grounded answers:** 1 (Q160)
- **Best category (relatively):** Faculty Directory
- **Worst categories:** Courses & Programs, Domain Guardrails, Fee Structure

---

**Report file:** `/Users/sharnmac/Developer/gndec_rag/QA_500_FINAL_REPORT.md`
