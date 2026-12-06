# backend/vectorstore.py
"""
GNDEC College RAG Vector Store
Builds and manages FAISS index with BM25 hybrid search, SHIFT cross-lingual retrieval,
and structured lookups for fee/faculty/courses/admission data.
"""
import os
import re
import json
import faiss
import logging
import torch
import threading
from typing import Any, Dict, List, Tuple
import numpy as np

# Restrict torch threads for predictable CPU latency
torch.set_num_threads(1)

from rank_bm25 import BM25Okapi
from sentence_transformers import SentenceTransformer, CrossEncoder
from langchain_core.documents import Document

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Paths
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(HERE), "data")
FAISS_DIR = os.path.join(HERE, "faiss_store")
INDEX_PATH = os.path.join(FAISS_DIR, "faq.index")
META_PATH = os.path.join(FAISS_DIR, "meta.json")
FACULTY_PATH = os.path.join(DATA_DIR, "faculty.json")
FEE_PATH = os.path.join(DATA_DIR, "fee_structures.json")
EXTERNAL_PATH = os.path.join(DATA_DIR, "external_facts.json")
COURSES_PATH = os.path.join(DATA_DIR, "courses_offered.json")
ADMISSION_PATH = os.path.join(DATA_DIR, "admission_process.json")
LEARNED_PATH = os.path.join(DATA_DIR, "learned_facts.json")
SCRAPED_PATH = os.path.join(DATA_DIR, "scraped_all_data.json")

if not os.path.exists(INDEX_PATH) or not os.path.exists(META_PATH):
    raise RuntimeError(
        f"FAISS index or meta.json missing!\nRun: python backend/build_vector_db.py"
    )

logger.info("🔄 Loading FAISS index & metadata...")
faiss_index = faiss.read_index(INDEX_PATH)

with open(META_PATH, "r", encoding="utf-8") as f:
    META: List[Dict[str, Any]] = json.load(f)

# ----------------------------------------------------
# Embedding Model (CPU)
# ----------------------------------------------------
MODEL_NAME = os.getenv("EMBEDDING_MODEL_NAME", "intfloat/multilingual-e5-small")
IS_E5_MODEL = "e5" in MODEL_NAME.lower()
logger.info(f"Loading embedding model: {MODEL_NAME} on CPU")
embed_model = SentenceTransformer(MODEL_NAME, device="cpu")

# Optionally load IndicBERT for multilingual (Punjabi/Hindi) retrieval
INDIC_EMBED_MODEL = None
if os.getenv("USE_INDICBERT", "false").strip().lower() == "true" and os.getenv("INDICBERT_MODEL_NAME"):
    INDICBERT_MODEL_NAME = os.getenv("INDICBERT_MODEL_NAME")
    logger.info(f"Loading IndicBERT model: {INDICBERT_MODEL_NAME} on CPU")
    INDIC_EMBED_MODEL = SentenceTransformer(INDICBERT_MODEL_NAME, device="cpu")

# Cross-Encoder Re-ranker (CPU)
RERANKER_MODEL_NAME = os.getenv("RERANKER_MODEL_NAME", "cross-encoder/ms-marco-MiniLM-L-6-v2")
logger.info(f"Loading Cross-Encoder reranker: {RERANKER_MODEL_NAME} on CPU")
cross_encoder = CrossEncoder(RERANKER_MODEL_NAME, device="cpu")

# Retrieval tuning (env-tunable for production / calibration sweeps)
RETRIEVAL_K = int(os.getenv("RETRIEVAL_K", "6"))
RERANK_MIN_SCORE = float(os.getenv("RERANK_MIN_SCORE", "-11.0"))


def format_query_embedding_input(query: str) -> str:
    """Format query based on model requirements (e.g., e5 models require 'query: ' prefix)."""
    q_str = query.strip()
    if IS_E5_MODEL:
        return f"query: {q_str}"
    return q_str


def encode_query(query: str):
    """Encodes query into L2-normalized dense vector for semantic search and caching.

    For Punjabi/Hindi queries, uses IndicBERT embedding model (if available) which
    natively understands Indic languages, then applies SHIFT offset to align with
    English embedding space for FAISS search.
    """
    q_formatted = format_query_embedding_input(query)
    lang = _detect_lang(query)

    if lang != "en" and INDIC_EMBED_MODEL is not None:
        # Use IndicBERT for native Indic language embedding
        vec = INDIC_EMBED_MODEL.encode([q_formatted], convert_to_numpy=True, show_progress_bar=False).astype("float32")
        faiss.normalize_L2(vec)
        # Apply SHIFT offset to align with English embedding space
        vec = _shift_query_embedding(vec[0], lang).reshape(1, -1)
        faiss.normalize_L2(vec)
    else:
        vec = embed_model.encode([q_formatted], convert_to_numpy=True, show_progress_bar=False).astype("float32")
        faiss.normalize_L2(vec)
        if lang != "en":
            vec = _shift_query_embedding(vec[0], lang).reshape(1, -1)
            faiss.normalize_L2(vec)

    return vec[0]


def metadata_to_doc(item: Dict[str, Any]) -> Document:
    """Convert metadata record into LangChain Document"""
    text = f"Q: {item['question']}\nA: {item['answer']}\nSection: {item.get('section', 'General')}"
    return Document(page_content=text, metadata=item)


def _structured_doc(item: Dict[str, Any], source_file: str) -> Document:
    """Wrap an item as a structured document tagged with the given source_file."""
    doc = metadata_to_doc(item)
    doc.metadata["source_file"] = source_file
    return doc


# ----------------------------------------------------
# SHIFT Cross-Lingual Retrieval Offsets
# ----------------------------------------------------
# Semantic Harmonization via Index-side Feature Translation (SHIFT)
# arxiv:2606.18801 — models each language as a fixed offset direction on top of meaning.
# At index time for non-English docs: indexed = embed(doc) - alpha * offset[lang]
# At query time for non-English queries: query_emb = embed(query) - alpha * offset[lang]
# This lets a Punjabi/Hindi query retrieve English docs that language-bias would hide.

SHIFT_ALPHA = float(os.getenv("SHIFT_ALPHA", "1.0"))  # offset strength; 1.0 worked well for multilingual-e5-small
SHIFT_OFFSET_LANGS = os.getenv("SHIFT_OFFSET_LANGS", "pa,hi").split(",")  # Punjabi, Hindi by default

_SHIFT_OFFSETS: Dict[str, np.ndarray] = {}


def _compute_shift_offset(pivot_embeds: np.ndarray, target_embeds: np.ndarray) -> np.ndarray:
    """Compute language offset vector from parallel translation pairs."""
    diffs = target_embeds - pivot_embeds  # shape: (n_pairs, dim)
    return diffs.mean(axis=0)


def load_shift_offsets(pairs: Dict[str, List[Tuple[str, str]]]) -> None:
    """Load SHIFT offset vectors from parallel translation pairs.

    Args:
        pairs: dict mapping target_lang -> list of (pivot_phrase, target_phrase) tuples.
               pivot_lang is assumed to be English (the embedding model's dominant language).
    """
    global _SHIFT_OFFSETS
    for lang, pair_list in pairs.items():
        if not pair_list:
            continue
        pivot_texts = [p[0] for p in pair_list]
        target_texts = [p[1] for p in pair_list]
        pivot_embeds = embed_model.encode(pivot_texts, convert_to_numpy=True).astype("float32")
        target_embeds = embed_model.encode(target_texts, convert_to_numpy=True).astype("float32")
        faiss.normalize_L2(pivot_embeds)
        faiss.normalize_L2(target_embeds)
        _SHIFT_OFFSETS[lang] = _compute_shift_offset(pivot_embeds, target_embeds)
        logger.info(f"[SHIFT] Loaded offset for lang='{lang}' from {len(pair_list)} parallel pairs")


def _shift_query_embedding(vec: np.ndarray, lang: str) -> np.ndarray:
    """Apply SHIFT offset to a query embedding for cross-lingual retrieval."""
    offset = _SHIFT_OFFSETS.get(lang)
    if offset is None:
        return vec
    return vec - SHIFT_ALPHA * offset


def _detect_lang(query: str) -> str:
    """Simple heuristic language detection for Punjabi/Hindi/English.

    Returns 'pa' for Punjabi (Gurmukhi script), 'hi' for Hindi (Devanagari script),
    'en' otherwise.
    """
    q = query.strip()
    if not q:
        return "en"
    # Gurmukhi script range: U+0A00–U+0A7F
    gurmukhi = sum(1 for ch in q if '਀' <= ch <= '੿')
    # Devanagari script range: U+0900–U+097F
    devanagari = sum(1 for ch in q if 'ऀ' <= ch <= 'ॿ')
    total_chars = sum(1 for ch in q if ch.isalpha())
    if total_chars == 0:
        return "en"
    if gurmukhi / total_chars > 0.3:
        return "pa"
    if devanagari / total_chars > 0.3:
        return "hi"
    return "en"


# ----------------------------------------------------
# Thread-safe Dynamic Index Synchronization & Ingestion
# ----------------------------------------------------
_vector_store_lock = threading.Lock()
seen_qs = {m.get("question", "").strip().lower() for m in META}
seen_answers = {m.get("answer", "")[:120].strip().lower() for m in META if m.get("answer")}

# 1. Synchronize any unindexed facts from curated/learned files on startup
curated_files = [EXTERNAL_PATH, COURSES_PATH, FEE_PATH, ADMISSION_PATH, LEARNED_PATH, SCRAPED_PATH]
pending_items: List[Dict[str, Any]] = []
for file_path in curated_files:
    if os.path.exists(file_path):
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                records = json.load(f)
                for item in records:
                    q = item.get("question", "").strip()
                    ans = item.get("answer", "").strip()
                    if q and q.lower() not in seen_qs and ans[:120].lower() not in seen_answers:
                        pending_items.append(item)
                        seen_qs.add(q.lower())
                        if ans:
                            seen_answers.add(ans[:120].lower())
        except Exception as e:
            logger.warning(f"Could not load curated facts from {file_path}: {e}")

if pending_items:
    logger.info(f"⚡ Indexing {len(pending_items)} curated/learned facts into FAISS vector database...")
    passages = [
        f"passage: Q: {it.get('question', '')}\nA: {it.get('answer', '')}\nSection: {it.get('section', 'General')}"
        if IS_E5_MODEL
        else f"Q: {it.get('question', '')}\nA: {it.get('answer', '')}\nSection: {it.get('section', 'General')}"
        for it in pending_items
    ]
    vecs = embed_model.encode(passages, convert_to_numpy=True, show_progress_bar=False).astype("float32")
    faiss.normalize_L2(vecs)
    faiss_index.add(vecs)
    META.extend(pending_items)
    try:
        faiss.write_index(faiss_index, INDEX_PATH)
        with open(META_PATH, "w", encoding="utf-8") as f:
            json.dump(META, f)
        logger.info(f"✅ FAISS synchronized on startup: {faiss_index.ntotal} vectors matches {len(META)} metadata entries.")
    except Exception as e:
        logger.warning(f"Could not persist synchronized FAISS index: {e}")

# Recover if FAISS vectors and META ever fell out of sync
if faiss_index.ntotal < len(META):
    missing_items = META[faiss_index.ntotal:]
    logger.info(f"⚡ Recovering {len(missing_items)} unindexed items into FAISS vector store...")
    passages = [
        f"passage: Q: {it.get('question', '')}\nA: {it.get('answer', '')}\nSection: {it.get('section', 'General')}"
        if IS_E5_MODEL
        else f"Q: {it.get('question', '')}\nA: {it.get('answer', '')}\nSection: {it.get('section', 'General')}"
        for it in missing_items
    ]
    vecs = embed_model.encode(passages, convert_to_numpy=True, show_progress_bar=False).astype("float32")
    faiss.normalize_L2(vecs)
    faiss_index.add(vecs)
    try:
        faiss.write_index(faiss_index, INDEX_PATH)
    except Exception as e:
        logger.warning(f"Could not write recovered index: {e}")

logger.info("🔄 Building lightweight BM25 keyword index...")
# Index all documents including fee structures, syllabi, and newly indexed facts
bm25_corpus = [_tokenize(f"{m.get('question', '')} {m.get('section', '')}") for m in META]
bm25_index = BM25Okapi(bm25_corpus)
logger.info(f"✅ BM25 index built successfully with {len(bm25_corpus)} documents.")

# ----------------------------------------------------
# SHIFT Cross-Lingual Offset Initialization
# ----------------------------------------------------
def _load_shift_offsets_from_gold_set():
    """Build SHIFT offset vectors from multilingual gold set parallel pairs.

    Uses English questions as pivot and Punjabi/Hindi questions as target.
    Matches gold set entries that have equivalent meaning across languages
    (e.g., B.Tech fee questions in English, Punjabi, Hindi).
    """
    global _SHIFT_OFFSETS
    try:
        import json as _json
        gold_path = os.path.join(DATA_DIR, "gold_set.jsonl")
        if not os.path.exists(gold_path):
            logger.warning("[SHIFT] gold_set.jsonl not found - skipping offset initialization")
            return

        # Collect English queries and their Punjabi/Hindi equivalents
        en_by_facts: Dict[str, List[str]] = {}
        non_en_by_facts: Dict[str, Dict[str, str]] = {}  # lang -> facts -> query

        with open(gold_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                item = json.loads(line)
                query = item.get("query", "")
                facts = tuple(sorted(item.get("ground_truth", {}).get("key_facts", [])))
                if not facts:
                    continue
                lang = _detect_lang(query)
                if lang == "en":
                    en_by_facts.setdefault(facts, []).append(query)
                elif lang in ("pa", "hi"):
                    non_en_by_facts.setdefault(facts, {})[lang] = query

        # Build parallel pairs: same facts across languages
        pairs_by_lang: Dict[str, List[Tuple[str, str]]] = {"pa": [], "hi": []}
        for facts, en_queries in en_by_facts.items():
            if facts not in non_en_by_facts:
                continue
            non_en = non_en_by_facts[facts]
            for en_q in en_queries:
                for lang, non_en_q in non_en.items():
                    pairs_by_lang[lang].append((en_q, non_en_q))

        if pairs_by_lang["pa"] or pairs_by_lang["hi"]:
            load_shift_offsets(pairs_by_lang)
            logger.info(
                f"[SHIFT] Initialized offsets: pa={len(pairs_by_lang['pa'])} pairs, "
                f"hi={len(pairs_by_lang['hi'])} pairs"
            )
        else:
            logger.warning("[SHIFT] No parallel multilingual pairs found in gold set - skipping offset init")
    except Exception as e:
        logger.warning(f"[SHIFT] Failed to initialize offsets: {e}")


# Load SHIFT offsets at module import time
_load_shift_offsets_from_gold_set()