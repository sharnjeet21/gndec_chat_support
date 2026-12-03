"""
Retrieval execution stage - retrieves documents for sub-queries using vector store,
keyword search, and SerpAPI live web search fallback.

Web search is triggered automatically when:
  1. FAISS/BM25 returns fewer documents than SERP_FALLBACK_THRESHOLD (default: 2)
  2. The query contains live-data keywords like 'latest', 'recent', '2025', 'notice', etc.

All thresholds and keys are read from .env — nothing is hardcoded.
"""

from __future__ import annotations
import asyncio
import logging
import re
from typing import Any

from .contracts import RetrievalInput, RetrievalOutput, RetrievalResult, RetrievalSource

logger = logging.getLogger(__name__)


def _generate_query_variants(query: str) -> list[str]:
    """Generate 3-4 query variants for multi-query retrieval (RAG-Fusion).
    Uses keyword expansion and paraphrasing to improve recall for multilingual queries."""
    variants = [query]
    q_lower = query.lower()

    # Punjabi/Hindi transliteration hints for common GNDEC terms
    transliteration_map = {
        "fees": ["फीस", "ਫ਼ੀਸ", "fee", "cost", "charges"],
        "hod": ["head of department", "department head", " principal", "director"],
        "admission": ["admission process", "eligibility", "quota", "counseling"],
        "btech": ["b.tech", "bachelor of technology", "engineering"],
        "mba": ["master of business administration"],
        "mca": ["master of computer applications"],
        "phd": ["ph.d", "doctorate", "doctoral"],
        "placement": ["placement cell", "training and placement", "tnp"],
        "hostel": ["hostel accommodation", "boys hostel", "girls hostel"],
        "library": ["central library", "e-resources", "books"],
    }

    for key, alts in transliteration_map.items():
        if key in q_lower:
            for alt in alts[:2]:  # limit to 2 alts per key to avoid explosion
                variant = q_lower.replace(key, alt)
                if variant != q_lower and variant not in variants:
                    variants.append(variant)

    # Add step-back variant (broader question)
    if any(kw in q_lower for kw in ["fee", "fees", "tuition"]):
        variants.append("fee structure all programs GNDEC")
    if any(kw in q_lower for kw in ["hod", "head", "professor"]):
        variants.append("HOD department head GNDEC faculty")
    if any(kw in q_lower for kw in ["admission", "eligibility"]):
        variants.append("admission process eligibility GNDEC")

    # Deduplicate and limit
    seen = set()
    result = []
    for v in variants:
        if v not in seen:
            seen.add(v)
            result.append(v)
    return result[:6]  # cap at 6 variants for performance


def _generate_hyde_document(query: str) -> str:
    """Generate a hypothetical answer document (HyDE) for retrieval.
    Uses keyword-based hypothetical content without LLM call to avoid latency."""
    q_lower = query.lower()
    parts = [f"GNDEC information about: {query}\n"]

    if any(kw in q_lower for kw in ["fee", "fees", "tuition", "cost"]):
        parts.append("Fee structure details including semester fees, hostel fees, TFW, PMS scholarship amounts.")
    if any(kw in q_lower for kw in ["hod", "head of department", "professor"]):
        parts.append("HOD names, designations, emails, department faculty directory.")
    if any(kw in q_lower for kw in ["admission", "eligibility"]):
        parts.append("Admission process, eligibility criteria, quotas, entrance exams, counseling.")
    if any(kw in q_lower for kw in ["btech", "b.tech", "course", "program"]):
        parts.append("B.Tech branches, courses offered, program details.")
    if any(kw in q_lower for kw in ["hostel", "accommodation"]):
        parts.append("Hostel facilities, rooms, mess, accommodation details.")
    if any(kw in q_lower for kw in ["library", "books", "e-resources"]):
        parts.append("Central library, books, journals, e-resources, reading room.")
    if any(kw in q_lower for kw in ["placement", "tnp", "training"]):
        parts.append("Training and placement cell, companies, placements, internships.")
    if any(kw in q_lower for kw in ["autonomous", "affiliated", "naac", "accreditation"]):
        parts.append("Autonomous status, university affiliation, NAAC accreditation, establishment.")

    if len(parts) == 1:
        parts.append(f"Information about {query} at Guru Nanak Dev Engineering College Ludhiana.")

    return "\n".join(parts)


async def execute(input_: RetrievalInput) -> RetrievalOutput:
    """
    Execute retrieval for all sub-queries.

    Pipeline:
      1. FAISS + BM25 hybrid search (always)
      2. SerpAPI live web search (conditional — low FAISS count or live-data keywords)
      3. Deduplicate and merge results
    """
    from ..vectorstore import retrieve as vector_retrieve
    from ..web_search import search_gndec, should_trigger_web_search

    all_results: list[RetrievalResult] = []
    combined_docs: list[dict[str, Any]] = []
    seen_contents: set[str] = set()

    # Use the first sub-query as the primary query for web-search trigger decision
    primary_query = input_.sub_queries[0] if input_.sub_queries else ""

    # Start SerpAPI search concurrently if always-on or triggered by live keywords
    web_search_task: Optional[asyncio.Task] = None
    if should_trigger_web_search(primary_query, 0):
        logger.info(f"[Retrieval] Launching concurrent SerpAPI search for: {primary_query!r}")
        web_search_task = asyncio.create_task(search_gndec(primary_query))

    for sub_query in input_.sub_queries:
        try:
            # ── Stage 1: Multi-Query Retrieval (RAG-Fusion) ────────────────────
            # Generate query variants + HyDE hypothetical document to improve recall
            query_variants = _generate_query_variants(sub_query)
            hyde_doc = _generate_hyde_document(sub_query)

            # Retrieve for original query + top 2 variants + HyDE doc (cap for performance)
            retrieve_queries = [sub_query] + query_variants[1:3] + [hyde_doc]
            # Deduplicate while preserving order
            seen_q = set()
            retrieve_queries = [q for q in retrieve_queries if not (q in seen_q or seen_q.add(q))]

            all_sub_docs: list = []
            for rq in retrieve_queries:
                docs = await asyncio.to_thread(vector_retrieve, rq, k=input_.top_k)
                all_sub_docs.extend(docs)

            documents = []
            for doc in all_sub_docs:
                doc_dict = {
                    "content": doc.page_content,
                    "metadata": doc.metadata,
                    "source_file": doc.metadata.get("source_file", "unknown"),
                }
                documents.append(doc_dict)

                content_hash = doc.page_content[:200]
                if content_hash not in seen_contents:
                    seen_contents.add(content_hash)
                    combined_docs.append(doc_dict)

            result = RetrievalResult(
                query=sub_query,
                documents=documents,
                source=RetrievalSource.HYBRID,
                scores=[doc.metadata.get("score", 0.0) for doc in docs],
                metadata={"retrieval_method": "vector_hybrid"},
            )
            all_results.append(result)

        except Exception as e:
            logger.error(f"[Retrieval] Failed for query '{sub_query}': {e}")
            all_results.append(RetrievalResult(
                query=sub_query,
                documents=[],
                source=RetrievalSource.HYBRID,
                metadata={"error": str(e)},
            ))

    # ── Stage 2: Gather or Trigger SerpAPI Live Web Search ──────────────────
    web_docs: list[dict] = []
    if web_search_task:
        try:
            web_docs = await web_search_task
        except Exception as e:
            logger.error(f"[Retrieval] Concurrent SerpAPI search failed: {e}")
    elif should_trigger_web_search(primary_query, len(combined_docs)):
        # Fallback if FAISS doc count was below threshold
        try:
            logger.info(f"[Retrieval] Triggering SerpAPI fallback for: {primary_query!r}")
            web_docs = await search_gndec(primary_query)
        except Exception as e:
            logger.error(f"[Retrieval] SerpAPI fallback failed: {e}")

    faiss_doc_count = len(combined_docs)
    if web_docs:
        web_added = 0
        for doc in web_docs:
            content_hash = doc["content"][:200]
            if content_hash not in seen_contents:
                seen_contents.add(content_hash)
                combined_docs.append(doc)
                web_added += 1

        logger.info(f"[Retrieval] Added {web_added} live SerpAPI web search results to context")
        all_results.append(RetrievalResult(
            query=primary_query,
            documents=web_docs,
            source=RetrievalSource.HYBRID,
            metadata={"retrieval_method": "serpapi_web_search", "web_results": len(web_docs)},
        ))

        # Dynamically store newly retrieved web data into local vector DB for future queries
        try:
            from ..vectorstore import add_to_vector_db
            items_to_store = []
            for wd in web_docs:
                title = wd.get("title", "").strip()
                content = wd.get("content", "").strip()
                question = f"{primary_query} - {title}".strip(" -") if title else primary_query
                items_to_store.append({
                    "question": question,
                    "answer": content,
                    "section": "Web Search (GNDEC)",
                    "source_file": wd.get("url") or "gndec.ac.in",
                    "url": wd.get("url", ""),
                    "metadata": wd.get("metadata", {}),
                })
            asyncio.create_task(asyncio.to_thread(add_to_vector_db, items_to_store))
        except Exception as e:
            logger.warning(f"[Retrieval] Could not queue web results for vector DB indexing: {e}")

    return RetrievalOutput(
        results=all_results,
        combined_documents=combined_docs,
        total_retrieved=len(combined_docs),
        metadata={
            "sub_query_count": len(input_.sub_queries),
            "faiss_docs": faiss_doc_count,
            "web_search_triggered": len(combined_docs) > faiss_doc_count,
        },
    )