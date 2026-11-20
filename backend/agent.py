# backend/agent.py
import json
import asyncio
import logging
import os
import re
from typing import List, Dict, Any, Tuple, Iterable, AsyncGenerator, Optional
from urllib.parse import urlparse

try:
    from langchain.memory import ConversationBufferWindowMemory
except (ImportError, ModuleNotFoundError):
    from langchain_classic.memory import ConversationBufferWindowMemory
from langchain_community.chat_message_histories import RedisChatMessageHistory, ChatMessageHistory
from openai import AsyncOpenAI
import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

from .vectorstore import get_retriever, encode_query
from .llm.llm import call_model_async, call_model_async_stream as call_model_stream
from .chat_store import save_message
from .db import REDIS_URL, SESSION_TTL
from .domain_guard import is_out_of_domain, GREETING_SENTINEL
from .cache import global_semantic_cache
from .verify import check_sensitive_or_unanswerable, verify_groundedness, strip_scrape_leaks, ABSTENTION_MESSAGE

# Import the new RAG pipeline
from .rag import answer_query, create_default_pipeline
from .rag.contracts import PipelineContext, VerificationStatus


# --- Constants & globals ---

API_KEY = os.getenv("API_KEY")

WARNING_TEXT = (
    "I'm here to help with factual questions about GNDEC college. "
    "Please keep your queries respectful and on-topic. "
    "If you have concerns about this response, contact the admin."
)

OOD_TEXT = (
    "I am the official information assistant strictly for Guru Nanak Dev Engineering College (GNDEC), Ludhiana. "
    "I can only answer questions about GNDEC college. "
    "I only have knowledge about GNDEC. For inquiries regarding other institutions (such as GNDU, GNDPC, or other colleges), please refer to their respective official websites."
)

GREETING_TEXT = "Hello! How can I help you with GNDEC today?"

# --- Memory (keep existing for backward compatibility with other components) ---
# Use OrderedDict for LRU eviction (max 1000 sessions)
from collections import OrderedDict

_memory_store: "OrderedDict[str, ConversationBufferWindowMemory]" = OrderedDict()
_MAX_MEMORY_SESSIONS = 1000


def format_source_item(doc: dict, index: int = 1) -> dict:
    """Format a retrieved document into a comprehensive source item with visible file names."""
    meta = doc.get("metadata", {}) or {}
    source_file = (
        doc.get("source_file")
        or meta.get("source_file")
        or ("web_search" if meta.get("is_live") else "knowledge_base.json")
    )
    url = meta.get("url") or doc.get("url") or meta.get("doc_url") or doc.get("doc_url") or ""

    # Clean display file name
    file_name = source_file
    if source_file in ("_structured_faculty", "faculty"):
        file_name = "faculty.json"
    elif source_file in ("_structured_fee", "fee"):
        file_name = "fee_structures.json"
    elif source_file in ("_structured_principal", "_structured_fdp"):
        file_name = "external_facts.json"
    elif source_file in ("_structured_admission", "admission"):
        file_name = "admission_process.json"
    elif source_file in ("_structured_courses", "courses"):
        file_name = "courses_offered.json"
    elif source_file == "web_search":
        file_name = "Live Web (gndec.ac.in)"
        if url:
            try:
                from urllib.parse import urlparse
                parsed = urlparse(url)
                file_name = f"web: {parsed.netloc}{parsed.path[:30]}"
            except Exception:
                file_name = "Live Web (gndec.ac.in)"
    elif "/" in source_file and not source_file.startswith("http"):
        file_name = source_file.split("/")[-1]
    elif not file_name or file_name == "unknown":
        file_name = "knowledge_base.json"

    question = (
        doc.get("question")
        or meta.get("question")
        or meta.get("title")
        or doc.get("title")
        or ""
    )
    section = doc.get("section") or meta.get("section") or ""
    doc_url = url or (f"https://{source_file}" if source_file and not source_file.endswith(".json") and "." in source_file else "")

    return {
        "index": index,
        "source_file": source_file,
        "file_name": file_name,
        "question": question,
        "section": section,
        "doc_url": doc_url,
        "content": doc.get("content", ""),
        "metadata": meta,
    }


# ── File / document request detection ────────────────────────────────────────
# Matches queries like "give me the syllabus PDF", "send the brochure",
# "share the fee structure document", "I want the timetable file", etc.
FILE_REQUEST_PATTERNS = [
    r"\b(give|send|share|provide|download|get)\s+(me\s+)?(the\s+)?(this\s+|that\s+)?(file|document|doc|pdf|brochure|syllabus|prospectus|circular|notice|form|report|link)\b",
    r"\b(file|document|pdf|link|url)\s+(link|url|download)\b",
    r"\b(can\s+i|could\s+i|may\s+i)\s+(get|have|download|see|view)\s+(the\s+)?(file|document|pdf|brochure|syllabus|fee\s+structure|admission\s+form)\b",
    r"\bwhere\s+(can\s+i|to)\s+(find|get|download)\s+(the\s+)?(syllabus|brochure|fee\s+structure|admission\s+form|notice|circular|document|file)\b",
    r"\b(link|url)\s+(for|of)\s+(the\s+)?(syllabus|brochure|fee|admission|notice|circular|document|file|pdf)\b",
    r"\b(give|provide|send)\s+(me\s+)?(this\s+)?(file|document|pdf|doc|image|photo|picture)\b",
    r"\battach\s+(the\s+)?(file|document|pdf)\b",
    r"\b(download|get)\s+(the\s+)?(fee\s+structure|admission\s+form|document|file|pdf|brochure|syllabus|prospectus|circular|notice|information\s+brochure)\b",
    r"\b\w+\s+(ki\s+)?(pdf|file|document)\b",  # Punjabi/Hinglish: "syllabus ki pdf do"
    r"\b\w+\s+(ka|ki|ke)\s+(link|pdf|file)\b",   # Hinglish: "brochure ka link chahiye"
    r"\b(form|report|rules?|data|guidelines?|minutes?|policy|policies)\s+(download|file|pdf|link|document)?\b",  # "admission form", "placement report", "hostel rules pdf"
    r"\b(admission|application|scholarship|hostel|placement|training|exam|bos|phd|library)\s+(form|report|rules?|data|guidelines?|minutes?|policy|circular|notice|pdf|document|link)\b",
    r"\b(brochure|prospectus|syllabus|datesheet|fee\s+structure|result|marksheet|question\s+paper)\b.*\b(file|pdf|link|download|document)\b",
    # Timetable is handled specially: only explicit file-intent queries (e.g. "CSE timetable file",
    # "timetable PDF", "download timetable") are treated as file requests. Generic "give me timetable"
    # queries are routed to the syllabus/timetable index by is_file_request() instead.
    r"\b(give\s+me|send\s+me|provide|download|share)\s+(me\s+)?(the\s+|a\s+|an\s+)?(cse|ece|me|mech|ce|civil|ee|it|arch)?\s*(timetable|time\s+table)\b",
    r"\b(timetable|time\s+table)\s+(file|pdf|document|download)\b",
    r"\b(file|pdf|document|download)\s+(of\s+)?(the\s+)?(cse|ece|me|mech|ce|civil|ee|it|arch)?\s*(timetable|time\s+table)\b",
]

FILE_EXTENSIONS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                   ".png", ".jpg", ".jpeg", ".gif", ".html", ".htm", ".txt", ".zip")

FILE_REQUEST_RE = re.compile("|".join(FILE_REQUEST_PATTERNS), re.IGNORECASE)

# Pre-built index of all known GNDEC file links (built from scraped datasets)
_FILE_INDEX_PATH = os.path.join(os.path.dirname(__file__), "data", "file_index.json")
_file_index_cache: Optional[List[dict]] = None

# Curated syllabus links: 1st year → appsc.gndec.ac.in, other branches → their dept sites
_SYLLABUS_INDEX_PATH = os.path.join(os.path.dirname(__file__), "data", "syllabus_index.json")
_syllabus_index_cache: Optional[List[dict]] = None

# Branch aliases detected from query → syllabus_index "branch" key
BRANCH_ALIASES = {
    "cse": "cse", "computer": "cse", "cs": "cse",
    "ece": "ece", "electronics": "ece", "communication": "ece", "ec": "ece",
    "me": "me", "mech": "me", "mechanical": "me", "production": "me", "rai": "me",
    "ce": "ce", "civil": "ce",
    "ee": "ee", "electrical": "ee",
    "it": "it", "information technology": "it",
    "mba": "mba", "bba": "mba",
    "mca": "mca", "bca": "mca", "computer applications": "mca",
    "arch": "arch", "architecture": "arch",
    "1st year": "1st-year", "first year": "1st-year", "first yr": "1st-year", "1st yr": "1st-year",
    "fy": "1st-year", "sem 1": "1st-year", "sem 2": "1st-year", "semester 1": "1st-year", "semester 2": "1st-year",
    "all branches": "1st-year", "common": "1st-year",
}


def _load_syllabus_index() -> List[dict]:
    """Load (and cache) the curated syllabus link index."""
    global _syllabus_index_cache
    if _syllabus_index_cache is not None:
        return _syllabus_index_cache
    try:
        if os.path.exists(_SYLLABUS_INDEX_PATH):
            with open(_SYLLABUS_INDEX_PATH, "r", encoding="utf-8") as f:
                _syllabus_index_cache = json.load(f)
        else:
            _syllabus_index_cache = []
    except Exception as e:
        logging.warning(f"Could not load syllabus index: {e}")
        _syllabus_index_cache = []
    return _syllabus_index_cache


def is_syllabus_request(query: str) -> bool:
    """True if the query is asking for a syllabus/study scheme (any year/branch)."""
    q = query.lower()
    return bool(re.search(r"\b(syllabus|syllabi|study\s+scheme|scheme|curriculum|course\s+scheme|timetable|time\s+table)\b", q))


def _detect_branch(query: str) -> Optional[str]:
    q = query.lower()
    best, best_len = None, 0
    for alias, branch in BRANCH_ALIASES.items():
        if len(alias) >= 2 and re.search(rf"\b{re.escape(alias)}\b", q) and len(alias) > best_len:
            best, best_len = branch, len(alias)
    return best


def _detect_year(query: str) -> Optional[str]:
    m = re.search(r"\b(19|20)\d{2}\b", query.lower())
    return m.group(0) if m else None


def _is_first_year(query: str) -> bool:
    q = query.lower()
    return bool(re.search(r"\b(1st|first|1)\s*(year|yr|sem|semester)\b|\bsem\s*[12]\b|\bfirst\s+year\b|\ball\s+branches\b|\bcommon\b", q))


def search_syllabus_links(query: str, limit: int = 6) -> List[dict]:
    """
    Return curated syllabus links for the query.
    Rule: 1st year / all-branch syllabus → appsc.gndec.ac.in links.
          Other branches/years → that branch's dept website links.
    """
    idx = _load_syllabus_index()
    if not idx:
        return []
    q_lower = query.lower()
    branch = _detect_branch(query)
    year = _detect_year(query)
    first_year = _is_first_year(query)

    results = []
    for e in idx:
        score = e.get("priority", 0)
        e_branch = e.get("branch", "")
        e_year = e.get("year", "all")

        # 1st-year request → only 1st-year entries
        if first_year:
            if e_branch != "1st-year":
                continue
            if year and e_year not in ("all", year):
                score -= 20
        # Branch-specific request
        elif branch:
            if e_branch == "1st-year":
                score -= 5  # still show as fallback but lower
            elif e_branch == branch:
                score += 20
            else:
                continue  # wrong branch
            if year and e_year not in ("all", year):
                score -= 10
        # Generic syllabus request (no branch, no year) → show 1st-year page + all branch pages
        else:
            pass

        results.append({**e, "score": score})

    results.sort(key=lambda x: -x.get("score", 0))
    return results[:limit]


# Map common query keywords to file-index categories
FILE_CATEGORY_KEYWORDS = {
    "brochure": "brochure", "prospectus": "brochure", "information brochure": "brochure",
    "syllabus": "syllabus", "scheme": "syllabus", "curriculum": "syllabus", "study scheme": "syllabus",
    "timetable": "timetable", "time table": "timetable", "datesheet": "timetable", "date sheet": "timetable",
    "fee": "fee", "fees": "fee", "fee structure": "fee",
    "admission": "admission", "eligibility": "admission", "counselling": "admission", "checklist": "admission",
    "notice": "notice", "circular": "notice", "notification": "notice",
    "placement": "placement", "recruit": "placement", "tnp": "placement",
    "result": "result", "marksheet": "result",
    "exam": "exam", "question paper": "exam", "mse": "exam",
    "library": "library", "book bank": "library", "opac": "library",
    "hostel": "hostel", "mess": "hostel",
    "bos": "bos", "board of studies": "bos",
    "phd": "phd", "thesis": "phd", "synopsis": "phd", "research": "phd",
    "scholarship": "scholarship", "stipen": "scholarship",
}


def _load_file_index() -> List[dict]:
    """Load (and cache) the pre-built index of downloadable GNDEC files."""
    global _file_index_cache
    if _file_index_cache is not None:
        return _file_index_cache
    try:
        if os.path.exists(_FILE_INDEX_PATH):
            with open(_FILE_INDEX_PATH, "r", encoding="utf-8") as f:
                _file_index_cache = json.load(f)
        else:
            _file_index_cache = []
    except Exception as e:
        logging.warning(f"Could not load file index: {e}")
        _file_index_cache = []
    return _file_index_cache


def _detect_file_category(query: str) -> Optional[str]:
    """Detect which file category the user is asking for from the query text."""
    q = query.lower()
    best = None
    best_len = 0
    for kw, cat in FILE_CATEGORY_KEYWORDS.items():
        if kw in q and len(kw) > best_len:
            best, best_len = cat, len(kw)
    return best


def search_file_index(query: str, limit: int = 10) -> List[dict]:
    """
    Search the pre-built file index for files matching the query.
    Returns ranked list of {url, file_name, file_type, category, section}.
    """
    idx = _load_file_index()
    if not idx:
        return []
    q_lower = query.lower()
    cat = _detect_file_category(query)
    q_words = {w for w in re.findall(r"[a-z]{3,}", q_lower)
               if w not in {"give", "send", "file", "this", "that", "with", "from", "want", "need", "please", "link", "download", "document", "pdf", "doc"}}
    # Detect department/branch from query
    dept_match = None
    for dept in ("cse", "ece", "mech", "mechanical", "civil", "electrical", "electronics", "it", "mba", "mca", "bca", "bba", "arch", "btech", "mtech"):
        if re.search(rf"\b{dept}\b", q_lower):
            dept_match = dept
            break
    # Detect year/batch (e.g. 2024, 2018)
    year_match = re.search(r"\b(20\d{2})\b", q_lower)

    results = []
    for e in idx:
        score = 0
        name_lower = e.get("file_name", "").lower()
        url_lower = e.get("url", "").lower()
        sec_lower = e.get("section", "").lower()
        blob = name_lower + " " + url_lower + " " + sec_lower

        # Strong: category match
        if cat and e.get("category") == cat:
            score += 15
        # Strong: exact phrase from query appears in file name
        for w in q_words:
            if len(w) >= 4 and w in name_lower:
                score += 5
            elif w in blob:
                score += 1
        # Department match
        if dept_match:
            d = dept_match
            aliases = {"mech": ["mech", "me ", "_me_", "production"], "mechanical": ["mech", "me ", "_me_"],
                       "civil": ["civil", "ce_", "_ce_"], "electrical": ["ee ", "_ee_", "electrical"],
                       "electronics": ["ece", "electronics"], "it": ["information technology", "_it_"],
                       "btech": ["b.tech", "btech", "ug"], "mtech": ["m.tech", "mtech", "pg"],
                       "arch": ["b.arch", "arch"], "cse": ["cse", "computer"]}
            if any(a in blob for a in aliases.get(d, [d])):
                score += 8
        # Year match
        if year_match and year_match.group(1) in blob:
            score += 4
        # Prefer real files; prefer main gndec.ac.in domain
        if e.get("file_type") in ("PDF", "Word", "Excel", "PowerPoint"):
            score += 2
        if "gndec.ac.in/sites/default/files" in url_lower:
            score += 1
        # Penalize clearly off-topic files
        if cat in ("syllabus", "brochure", "fee", "admission", "timetable"):
            for bad in ("feedback", "alumni", "attendance", "brochures and", "minutes", "meeting", "report guidelines"):
                if bad in name_lower:
                    score -= 10
        # Boost exact category name in filename
        if cat and cat in name_lower.replace("_", " ").replace("-", " "):
            score += 6
        if score > 0:
            results.append({**e, "score": score})

    results.sort(key=lambda x: -x.get("score", 0))
    # If category was detected, prefer category matches first
    if cat:
        results.sort(key=lambda x: (0 if x.get("category") == cat else 1, -x.get("score", 0)))
    return results[:limit]


def is_file_request(query: str) -> bool:
    """Return True if the user is asking for a downloadable file/link."""
    q_lower = query.lower()
    # If the query mentions "timetable" but NOT "syllabus", route to the
    # syllabus/timetable index rather than the general file index.
    if re.search(r"\btimetable\b|\btime\s+table\b", q_lower) and not re.search(r"\bsyllabus\b", q_lower):
        return True
    if FILE_REQUEST_RE.search(query):
        return True
    # Syllabus/study-scheme requests are always treated as file requests
    if is_syllabus_request(query):
        return True
    return False


def _file_type_label(url: str) -> str:
    """Human-readable label for a file URL based on its extension."""
    path = urlparse(url).path.lower()
    for ext, label in [(".pdf", "PDF"), (".docx", "Word document"), (".doc", "Word document"),
                        (".xlsx", "Excel sheet"), (".xls", "Excel sheet"),
                        (".pptx", "PowerPoint"), (".ppt", "PowerPoint"),
                        (".png", "Image"), (".jpg", "Image"), (".jpeg", "Image"),
                        (".gif", "Image"), (".html", "Web page"), (".htm", "Web page"),
                        (".zip", "ZIP archive"), (".txt", "Text file")]:
        if path.endswith(ext):
            return label
    return "Document"


def extract_file_links(sources: List[dict], query: str = "") -> List[dict]:
    """
    Pull downloadable file links out of retrieved sources.
    Returns list of {"url", "file_name", "file_type", "section"} sorted by relevance.
    """
    seen = set()
    links: List[dict] = []
    q_lower = (query or "").lower()
    # Keywords from the query to rank matches (e.g. "syllabus", "brochure", "fee")
    q_keywords = {w for w in re.findall(r"[a-z]{4,}", q_lower)
                  if w not in {"give", "send", "file", "this", "that", "with", "from", "want", "need"}}

    for src in sources:
        candidates = []
        for key in ("doc_url", "url"):
            u = src.get(key) or ""
            if u:
                candidates.append(u)
        meta = src.get("metadata", {}) or {}
        for key in ("url", "doc_url", "source_url", "link"):
            u = meta.get(key) or ""
            if u:
                candidates.append(u)
        content = src.get("content", "") or ""
        # Also scan content for embedded URLs pointing at files
        for m in re.finditer(r'https?://[^\s"\'<>]+', content):
            candidates.append(m.group(0).rstrip(").,;"))

        section = src.get("section", "") or ""
        file_name = src.get("file_name", "") or ""
        for url in candidates:
            url = url.strip().strip('"').strip("'")
            # Fix malformed "https://https://" URLs from data
            if url.lower().startswith("https://https://"):
                url = url[8:]
            elif url.lower().startswith("http://http://"):
                url = url[7:]
            if not url.lower().startswith(("http://", "https://")):
                continue
            if url in seen:
                continue
            path = urlparse(url).path.lower()
            is_file = any(path.endswith(ext) for ext in FILE_EXTENSIONS)
            is_page = path.endswith((".html", ".htm")) or "/node/" in url or "?q=" in url
            if not (is_file or is_page):
                continue
            seen.add(url)
            # Relevance score: does the URL/section mention query keywords?
            score = 0
            url_lower = url.lower()
            sec_lower = (section + " " + file_name).lower()
            for kw in q_keywords:
                if kw in url_lower:
                    score += 3
                if kw in sec_lower:
                    score += 1
            links.append({
                "url": url,
                "file_name": path.split("/")[-1] or urlparse(url).netloc,
                "file_type": _file_type_label(url) if is_file else "Web page",
                "section": section,
                "is_file": is_file,
                "score": score,
            })

    links.sort(key=lambda x: (-x["score"], not x["is_file"]))
    return links


def build_file_links_answer(query: str, sources: List[dict], lang: str = "en") -> Optional[str]:
    """
    If the user asked for a file and we found downloadable links in the sources,
    build a formatted answer listing them. Returns None if no links found.
    """
    links = extract_file_links(sources, query)
    if not links:
        return None

    top = links[:5]
    lines = []
    if any(ord(c) > 0x0C00 for c in query):
        lines.append("📎sko fájl/link:")
    else:
        lines.append("📎 Here are the file(s)/link(s) I found:")
    lines.append("")
    for i, l in enumerate(top, 1):
        icon = "📄" if l.get("is_file", True) else "🔗"
        label = l.get("file_type", "Document")
        lines.append(f"{i}. {icon} **{l['file_name']}** ({label})")
        lines.append(f"   {l['url']}")
        if l.get("section"):
            lines.append(f"   _Section: {l['section']}_")
        lines.append("")
    if len(links) > 5:
        lines.append(f"_...and {len(links) - 5} more link(s) available._")
    lines.append("")
    lines.append("Tap/click the link to open or download the file.")
    return "\n".join(lines)


def build_file_answer_from_index(query: str, lang: str = "en", limit: int = 10) -> Optional[str]:
    """
    When the user asks for a file, search the pre-built GNDEC file index
    and build a formatted answer with direct download links.
    Syllabus requests use the curated syllabus index (1st year → appsc, branches → dept sites).
    Returns None if nothing relevant found.
    """
    if is_syllabus_request(query):
        results = search_syllabus_links(query, limit=8)
    else:
        results = search_file_index(query, limit=limit)
    if not results:
        return None
    lines = []
    if any(ord(c) > 0x0C00 for c in query):
        lines.append("📎sko fájl/link:")
    else:
        lines.append("📎 Here are the file(s)/link(s) I found:")
    lines.append("")
    for i, e in enumerate(results[:8], 1):
        icon = "📄" if e.get("file_type") not in ("Web page",) else "🔗"
        lines.append(f"{i}. {icon} **{e['file_name']}** ({e.get('file_type', 'Document')})")
        lines.append(f"   {e['url']}")
        if e.get("note"):
            lines.append(f"   _{e['note']}_")
        lines.append("")
    if len(results) > 8:
        lines.append(f"_...and {len(results) - 8} more._")
    lines.append("Tap/click to open or download.")
    return "\n".join(lines)


def get_file_links_for_query(query: str, sources: Optional[List[dict]] = None, limit: int = 10) -> List[dict]:
    """
    Unified entry point: return the best file links for a query.
    Syllabus requests → curated syllabus index. Other file requests → general file index,
    falling back to links extracted from retrieval sources.
    """
    if is_syllabus_request(query):
        res = search_syllabus_links(query, limit=limit)
        if res:
            return res
    idx_results = search_file_index(query, limit=limit)
    if idx_results:
        return idx_results
    if sources:
        return extract_file_links(sources, query)[:limit]
    return []


def _get_memory(phone: str, session_id: str) -> ConversationBufferWindowMemory:
    """Retrieve or create a ConversationBufferWindowMemory for the session.

    Uses LRU eviction: if the store reaches _MAX_MEMORY_SESSIONS, the least
    recently used session is dropped first.
    """
    key = f"{phone}:{session_id}"

    # If key already exists, move it to end (most recently used) and return it
    if key in _memory_store:
        _memory_store.move_to_end(key)
        return _memory_store[key]

    # Create new session memory
    try:
        history = RedisChatMessageHistory(
            session_id=key,
            url=REDIS_URL,
            ttl=SESSION_TTL,
        )
    except Exception as e:
        logging.warning(f"Redis unavailable, using in-memory history: {e}")
        history = ChatMessageHistory()

    memory = ConversationBufferWindowMemory(
        k=10,
        chat_memory=history,
        return_messages=True,
        memory_key="chat_history",
        input_key="input",
    )

    # Evict oldest entries if we're at capacity
    while len(_memory_store) >= _MAX_MEMORY_SESSIONS:
        _, evicted_key = _memory_store.popitem(last=False)
        logging.info(f"[LRU] Evicted session {evicted_key} from memory store")

    _memory_store[key] = memory
    return memory


# --- Helper functions for backward compatibility ---

async def check_toxicity(text: str) -> Tuple[bool, str]:
    """Simple rule-based toxicity check (legacy)."""
    toxic_patterns = [
        r"\b(hate|stupid|idiot|dumb|fuck|shit|bitch|asshole|bastard|nigger|faggot|retard|kill yourself|kys|go die)\b",
    ]
    for pattern in toxic_patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return True, "Content violates safety guidelines"
    return False, ""


async def detect_followup(query: str, phone: str, session_id: str) -> dict:
    """Detect if a query is a follow-up to a previous query."""
    memory = _get_memory(phone, session_id)
    chat_history = memory.chat_memory.messages

    if not chat_history:
        return {"is_followup": False, "previous_query": "", "context": ""}

    user_messages = [msg for msg in chat_history if msg.type == "human"]
    if not user_messages:
        return {"is_followup": False, "previous_query": "", "context": ""}

    last_query = user_messages[-1].content

    followup_indicators = [
        "what about", "how about", "and", "also", "more", "else", "other",
        "tell me more", "details", "specific", "expand", "elaborate",
        "who else", "what else", "where else", "when else",
        "it", "this", "that", "these", "those", "its", "their",
    ]

    query_lower = query.lower()
    is_followup = any(indicator in query_lower for indicator in followup_indicators)

    return {
        "is_followup": is_followup,
        "previous_query": last_query if is_followup else "",
        "context": last_query if is_followup else ""
    }


def is_direct_fee_query(query: str, sources: List[dict]) -> bool:
    """Check if query is a direct fee query that can be answered from structured data."""
    fee_keywords = ["fee", "fees", "cost", "tuition", "charges", "price"]
    query_lower = query.lower()

    has_fee_keyword = any(kw in query_lower for kw in fee_keywords)
    # Accept structured fee sources under any recognized fee source file name
    fee_source_files = {"_structured_fee", "fee_structures.json", "admission.gndec.ac.in/Fee_Structure.php"}
    has_structured_fee = any(
        s.get("source_file") in fee_source_files
        or "fee" in str(s.get("source_file", "")).lower()
        for s in sources
    )

    return has_fee_keyword and has_structured_fee


def is_direct_faculty_query(query: str, sources: List[dict]) -> bool:
    """Check if query is a direct faculty query that can be answered from structured data."""
    faculty_keywords = ["faculty", "professor", "teacher", "hod", "head", "department head",
                        "staff", "principal", "director", "designation", "email",
                        "dr ", "mr ", "ms ", "qualification", "department"]
    query_lower = query.lower()

    has_faculty_keyword = any(kw in query_lower for kw in faculty_keywords)
    faculty_source_files = {"_structured_faculty", "faculty.json", "gndec.ac.in/about-us/principal-desk"}
    has_structured_faculty = any(
        s.get("source_file") in faculty_source_files
        or "faculty" in str(s.get("source_file", "")).lower()
        or "principal-desk" in str(s.get("source_file", "")).lower()
        for s in sources
    )

    return has_faculty_keyword and has_structured_faculty


def build_direct_fee_response(sources: List[dict], lang: str) -> str:
    """Build a direct response from structured fee data."""
    if not sources:
        return "I do not have specific fee information available."

    parts = ["**GNDEC Fee Structure**\n"]
    for src in sources:
        answer = src.get("answer", "")
        question = src.get("question", "")
        if answer:
            parts.append(f"**{question}**\n{answer}\n")

    return "\n".join(parts)


def build_direct_faculty_response(sources: List[dict], lang: str) -> str:
    """Build a direct response from structured faculty data."""
    if not sources:
        return "I do not have specific faculty information available."

    parts = ["**GNDEC Faculty Information**\n"]
    for src in sources:
        answer = src.get("answer", "")
        question = src.get("question", "")
        if answer:
            parts.append(f"**{question}**\n{answer}\n")

    return "\n".join(parts)


def build_direct_response(sources: List[dict], lang: str) -> str:
    """Build a direct response from structured sources of any category."""
    if not sources:
        return "I do not have specific information available."

    parts = ["**GNDEC Information**\n"]
    for src in sources:
        answer = src.get("answer", "")
        question = src.get("question", "")
        source_file = src.get("source_file", "")
        if answer:
            parts.append(f"**{question}**\n{answer}\n")

    return "\n".join(parts)


def _build_extractive_answer(query: str, sources: List[dict], lang: str = "en") -> str:
    """Build a simple extractive answer from retrieved sources when LLM is unavailable.
    Concatenates full source content (no truncation) to preserve all key facts,
    tables, emails, phone numbers, and fee amounts."""
    if not sources:
        return ""

    query_lower = query.lower()
    is_fee_query = any(kw in query_lower for kw in ["fee", "fees", "tuition", "cost", "charges", "price"])

    parts = []
    seen_content = set()

    for src in sources:
        content = src.get("content", "")
        if not content or content in seen_content:
            continue
        seen_content.add(content)

        question = src.get("question", "")
        source_file = src.get("source_file", "unknown")

        if is_fee_query and ("|" in content or "Sr No" in content):
            # Preserve table content for fee queries
            parts.append(f"**{question}** (from {source_file})\n{content}\n")
        else:
            # Include full content without truncation to preserve key facts
            parts.append(f"**{question}**\n{content}\n")

    if not parts:
        return ""

    answer = "\n".join(parts)

    # Add GNDEC attribution
    answer = f"Based on GNDEC records:\n\n{answer}"

    return answer


async def build_prompt(query: str, phone: str, session_id: str, lang: str) -> Tuple[str, List[dict], ConversationBufferWindowMemory]:
    """Build the RAG prompt with context and memory (legacy function for backward compat)."""
    memory = _get_memory(phone, session_id)

    # Get conversation history
    history = memory.chat_memory.messages[-10:]  # Last 10 messages
    history_str = "\n".join([
        f"User: {msg.content}" if msg.type == "human" else f"Assistant: {msg.content}"
        for msg in history
    ])

    # Get retrieval context
    from .vectorstore import get_retriever
    retriever = get_retriever()
    docs = await asyncio.to_thread(retriever, query)

    sources = []
    context_parts = []
    for i, doc in enumerate(docs, 1):
        if hasattr(doc, 'page_content'):
            content = doc.page_content
            metadata = doc.metadata
        elif isinstance(doc, dict):
            content = doc.get("content", doc.get("page_content", ""))
            metadata = doc.get("metadata", {})
        else:
            content = str(doc)
            metadata = {}

        context_parts.append(f"[{i}] {content}")
        sources.append({
            "source_file": metadata.get("source", "unknown"),
            "content": content[:500],
            "metadata": metadata,
        })

    context = "\n\n".join(context_parts) if context_parts else "No relevant context found."

    # Build prompt
    prompt = f"""You are the official GNDEC (Guru Nanak Dev Engineering College, Ludhiana) information assistant.

MANDATORY RULES:
1. Answer ONLY using the provided GNDEC knowledge context. NEVER use external knowledge.
2. NO conversational filler, greetings, or pleasantries. Start directly with the factual answer.
3. Be comprehensive: include all specific details, facilities, statistics, numbers, library volumes, hostel amenities, course outlines, and contact numbers present in the context.
4. If asked for a list of courses/programs, provide a clean bulleted list of the program/branch names.
5. NO GENERAL KNOWLEDGE OR CODING: If asked to write code or solve homework, refuse: "I can't answer this, I only have knowledge about GNDEC college."
6. INSTITUTIONAL IDENTITY: You are exclusively the assistant for Guru Nanak Dev Engineering College (GNDEC), Ludhiana. You MUST REFUSE queries about other institutions or colleges named after Guru Nanak Dev (including GNDU Amritsar, GNDPC Ludhiana, GNDIT Delhi, GNIET Nagpur, GNIT, Sri Guru Nanak Dev Khalsa College, Guru Nanak Khalsa College, etc.) and clarify that you only serve GNDEC Ludhiana.
7. Cite sources inline using brackets based on the document numbers provided in context (e.g., [1]).
8. If the retrieved knowledge does not contain the answer, state: "I do not have information about that." and suggest checking gndec.ac.in.
9. NEVER generate offensive or discriminatory language.
10. DO NOT mix multiple languages in a single response.

Tone: Direct, factual, precise, and professional.

Conversation History:
{history_str if history_str else "No previous conversation."}

Context Documents:
{context}

User Query: {query}

Answer:"""

    return prompt, sources, memory


# --- Main API functions (refactored to use RAG pipeline) ---

def _resolve_fallback_answer(
    query: str, answer: str, sources: List[Dict[str, Any]], lang: str
) -> Tuple[str, Optional[str]]:
    """Strip LLM unavailable markers and fall back to structured/extractive answers."""
    if answer == "[LLM_UNAVAILABLE]" or "technical difficulties" in answer:
        answer = ""

    fallback_status: Optional[str] = None
    if not answer and sources:
        if any("fee" in s.get("source_file", "") or "fee_structures" in s.get("source_file", "") for s in sources):
            answer = build_direct_fee_response(sources, lang)
        elif any("faculty" in s.get("source_file", "") for s in sources):
            answer = build_direct_faculty_response(sources, lang)
        else:
            answer = _build_extractive_answer(query, sources, lang)

        if answer:
            fallback_status = "partially_grounded"

    if not answer:
        answer = "I'm experiencing technical difficulties. Please try again."
        fallback_status = "ungrounded"

    return answer, fallback_status


async def _answer_core(
    query: str,
    phone: str,
    session_id: str,
    lang: str = "auto",
    stream: bool = False,
) -> AsyncGenerator[Dict[str, Any], None]:
    """
    Shared answer pipeline used by both the sync and streaming endpoints.

    Encapsulates every stage that used to be duplicated between ``answer_sync``
    and ``answer_stream``:

      * domain guard (greeting / out-of-domain fast paths)
      * sensitive / unanswerable abstention
      * semantic-cache lookup (``stream=False`` only — streaming answers are not
        cached, matching the previous behaviour)
      * RAG pipeline execution (``answer_query``)
      * source assembly (retrieval docs, falling back to generation citations)
      * file / link request handling
      * LLM-unavailable fallback resolution (structured → extractive)
      * verification-status resolution
      * in-memory conversation persistence (``stream=True`` only)
      * durable chat-history persistence (both)
      * semantic-cache storage (``stream=False`` only)

    It ``yield``s dictionaries tagged with a ``type`` so each caller can translate
    them into its own wire format:

      * ``{"type": "result", "response": {...}}`` — final structured response
        (sync mode yields exactly one of these and returns).
      * ``{"type": "sources", "sources": [...]}``
      * ``{"type": "file_links", "file_links": [...]}``
      * ``{"type": "content", "delta": str}``
      * ``{"type": "meta", "verification_status": ..., "request_id": ...}``
      * ``{"type": "blocked", "message": str}``
      * ``{"type": "error", "message": str}``

    ``stream`` only changes which chunks are emitted and when persistence/cache
    writes happen; it never changes the answer content, so both endpoints stay
    consistent.
    """
    # ── Input validation & toxicity check (stream-only, per prior behaviour) ──
    if stream:
        if not query or not query.strip():
            yield {"type": "blocked", "message": "Empty query"}
            return
        toxic, _ = await check_toxicity(query)
        if toxic:
            yield {"type": "blocked", "message": WARNING_TEXT}
            return

    try:
        # ── Greeting / out-of-domain fast-path (no LLM/retrieval) ───────────
        try:
            domain_result = await asyncio.to_thread(is_out_of_domain, query)
            if domain_result == GREETING_SENTINEL:
                if stream:
                    yield {"type": "content", "delta": GREETING_TEXT}
                else:
                    yield {"type": "result", "response": {
                        "answer": GREETING_TEXT,
                        "sources": [],
                        "cached": False,
                        "verification_status": "grounded",
                    }}
                return
            if domain_result:
                if stream:
                    yield {"type": "blocked", "message": OOD_TEXT}
                else:
                    yield {"type": "result", "response": {
                        "answer": OOD_TEXT,
                        "sources": [],
                        "cached": False,
                        "verification_status": "ungrounded",
                        "blocked": True,
                    }}
                return
        except Exception as e:
            logging.warning(f"Domain guard check failed for query '{query}': {e}")

        # ── Honest abstention / sensitive-query filter ───────────────────────
        try:
            abstention_answer = check_sensitive_or_unanswerable(query)
            if abstention_answer:
                if stream:
                    yield {"type": "blocked", "message": abstention_answer}
                else:
                    yield {"type": "result", "response": {
                        "answer": abstention_answer,
                        "sources": [],
                        "cached": False,
                        "verification_status": "ungrounded",
                        "blocked": True,
                    }}
                return
        except Exception as e:
            logging.warning(f"Sensitive query check failed for query '{query}': {e}")

        # ── Semantic cache lookup (sync only) ───────────────────────────────
        if not stream:
            try:
                q_vec = encode_query(query)
                cache_hit = global_semantic_cache.lookup(query, q_vec)
                if cache_hit:
                    yield {"type": "result", "response": {
                        "answer": cache_hit.get("answer", ""),
                        "sources": cache_hit.get("sources", []),
                        "cached": True,
                        "verification_status": cache_hit.get("verification_status", "grounded"),
                        "cached_at": cache_hit.get("cached_at"),
                    }}
                    return
            except Exception as e:
                logging.warning(f"Cache lookup failed for query '{query}': {e}")

        # ── Run the RAG pipeline (structured lookups run inside retrieval) ──
        ctx = await answer_query(query, phone, session_id, lang)

        # ── Pipeline errors: fall back to structured/extractive answer ──────
        if ctx.errors:
            sources = []
            if ctx.retrieval and ctx.retrieval.combined_documents:
                sources = [
                    format_source_item(doc, i + 1)
                    for i, doc in enumerate(ctx.retrieval.combined_documents)
                ]
                answer = build_direct_response(sources, lang)
                if not answer:
                    answer = _build_extractive_answer(query, sources, lang)
                if answer:
                    response = {
                        "answer": answer,
                        "sources": sources,
                        "cached": False,
                        "verification_status": "partially_grounded",
                        "error": ctx.errors[-1] if ctx.errors else "LLM unavailable",
                    }
                    if stream:
                        yield {"type": "sources", "sources": sources}
                        yield {"type": "content", "delta": answer}
                    else:
                        yield {"type": "result", "response": response}
                    return
            error_message = ctx.errors[-1] if ctx.errors else "Unknown error"
            if stream:
                yield {"type": "error", "message": "I'm experiencing technical difficulties. Please try again."}
            else:
                yield {"type": "result", "response": {
                    "answer": "I'm experiencing technical difficulties. Please try again.",
                    "sources": sources,
                    "cached": False,
                    "error": error_message,
                }}
            return

        # ── Assemble sources (retrieval docs, else generation citations) ────
        sources = []
        if ctx.retrieval and ctx.retrieval.combined_documents:
            sources = [
                format_source_item(doc, i + 1)
                for i, doc in enumerate(ctx.retrieval.combined_documents)
            ]
        elif ctx.generation and ctx.generation.citations:
            sources = [
                format_source_item(doc, i + 1)
                for i, doc in enumerate(ctx.generation.citations)
            ]

        # ── File / link request handling ────────────────────────────────────
        # For streaming, emit the structured file-links chunk up front (as the
        # sources chunk was); the human-readable link answer is appended to the
        # text below for both modes.
        file_links = None
        if is_file_request(query):
            file_links = get_file_links_for_query(query, sources, limit=10)
            if stream and file_links:
                yield {"type": "sources", "sources": sources}
                yield {"type": "file_links", "file_links": file_links}

        raw_answer = ctx.generation.answer if (ctx.generation and ctx.generation.answer) else ""

        # ── LLM-unavailable fallback resolution (structured → extractive) ───
        answer, fallback_status = _resolve_fallback_answer(query, raw_answer, sources, lang)

        # Append file-link answer to the final answer (both modes)
        if is_file_request(query):
            fla = build_file_answer_from_index(query, lang, limit=10)
            if fla:
                answer = f"{answer}\n\n{fla}" if answer else fla

        # ── Verification status ─────────────────────────────────────────────
        if fallback_status:
            verification_status = fallback_status
        elif answer.startswith("Based on GNDEC records"):
            verification_status = "partially_grounded"
        elif ctx.verification:
            verification_status = ctx.verification.status.value if hasattr(ctx.verification.status, 'value') else str(ctx.verification.status)
        else:
            verification_status = "unknown"

        cached = ctx.metadata.get("cached", False) if ctx.metadata else False

        # ── In-memory conversation memory (stream only, per prior behaviour) ─
        if stream and answer:
            memory = _get_memory(phone, session_id)
            try:
                memory.chat_memory.add_user_message(query)
                memory.chat_memory.add_ai_message(answer)
            except Exception as e:
                logging.warning(f"Memory save failed (non-fatal): {e}")

        # ── Emit answer ──────────────────────────────────────────────────────
        if stream:
            # Send sources first so the client can render citations while the
            # answer streams in. (Skipped when already sent above for file links.)
            if not (is_file_request(query) and file_links):
                yield {"type": "sources", "sources": sources}
            if answer:
                for line in answer.split("\n"):
                    yield {"type": "content", "delta": line + "\n"}
                    await asyncio.sleep(0.002)
            else:
                yield {"type": "content", "delta": "I do not have information about that."}
        else:
            response = {
                "answer": answer,
                "sources": sources,
                "cached": cached,
                "verification_status": verification_status,
                "request_id": ctx.request_id,
            }
            if file_links:
                response["file_links"] = file_links
            yield {"type": "result", "response": response}

        # ── Persist chat history (durable; both modes, non-fatal) ───────────
        if answer:
            try:
                await save_message(phone, session_id, "user", query)
                await save_message(phone, session_id, "assistant", answer)
            except Exception as e:
                logging.warning(f"History persistence failed (non-fatal): {e}")

        # ── Store in semantic cache (sync only) ─────────────────────────────
        if not stream and answer:
            try:
                global_semantic_cache.store(query, None, {
                    "answer": answer,
                    "sources": sources,
                    "cached": False,
                    "verification_status": verification_status,
                })
            except Exception as e:
                logging.warning(f"Cache store failed for query '{query}': {e}")

        if stream:
            yield {"type": "meta", "verification_status": verification_status, "request_id": ctx.request_id}
            logging.info(f"Stream completed successfully (verification: {verification_status})")

    except Exception as e:
        logging.exception(f"answer_core failed for query: {query}")
        if stream:
            yield {"type": "error", "message": "I'm experiencing technical difficulties. Please try again."}
        else:
            yield {"type": "result", "response": {
                "answer": "I'm experiencing technical difficulties. Please try again.",
                "sources": [],
                "cached": False,
                "error": str(e),
            }}


async def answer_sync(query: str, phone: str, session_id: str, lang: str = "auto") -> Dict[str, Any]:
    """
    Synchronous answer endpoint - thin wrapper over ``_answer_core``.

    Returns: {"answer": str, "sources": List[dict], "cached": bool, "verification_status": str}
    """
    async for chunk in _answer_core(query, phone, session_id, lang, stream=False):
        if chunk.get("type") == "result":
            return chunk["response"]
    # _answer_core always yields exactly one result chunk; this is a safety net.
    return {
        "answer": "I'm experiencing technical difficulties. Please try again.",
        "sources": [],
        "cached": False,
        "error": "no result produced",
    }


async def answer_stream(query: str, phone: str, session_id: str, lang: str = "auto") -> AsyncGenerator[str, None]:
    """
    Streaming answer endpoint - thin wrapper over ``_answer_core``.

    Translates the shared pipeline chunks into the SSE JSON-chunk wire format.
    """
    async for chunk in _answer_core(query, phone, session_id, lang, stream=True):
        yield json.dumps(chunk) + "\n"


async def clear_redis_session(phone: str, session_ids: Iterable[str]) -> bool:
    """Clears Redis chat history for given session IDs (legacy function)."""
    if not session_ids:
        logging.warning("[clear_redis_session] ⚠️ No session IDs provided")
        return False

    session_ids = list(session_ids)
    logging.info(f"[clear_redis_session] Clearing Redis for {len(session_ids)} session(s)")

    cleared_count = 0
    for session_id in session_ids:
        key = f"{phone}:{session_id}"

        # Clear from local memory store
        if key in _memory_store:
            _memory_store[key].chat_memory.clear()
            del _memory_store[key]
            logging.info(f"[clear_redis_session] Cleared local memory for {key}")
            cleared_count += 1

        # Try to clear from Redis
        try:
            history = RedisChatMessageHistory(
                session_id=key,
                url=REDIS_URL,
                ttl=SESSION_TTL,
            )
            history.clear()
            logging.info(f"[clear_redis_session] Cleared Redis for {key}")
            cleared_count += 1
        except Exception as e:
            logging.warning(f"[clear_redis_session] Failed to clear Redis for {key}: {e}")

    return cleared_count > 0