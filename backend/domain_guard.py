import os
import re
import logging

logger = logging.getLogger(__name__)

OUT_OF_DOMAIN_SIMILARITY_THRESHOLD = float(os.getenv("DOMAIN_GUARD_THRESHOLD", "0.38"))

GREETINGS = {
    "hi", "hello", "hey", "namaste", "sat sri akal", "good morning",
    "good evening", "good afternoon", "salam", "who are you", "help",
    "kidan", "kidaan", "sasrikal", "namaskar"
}

GNDEC_KEYWORDS = {
    "gndec", "gne", "guru nanak dev engineering", "gndec.ac.in", "gne ludhiana", "gndec ludhiana"
}

COLLEGE_KEYWORDS = {
    "gndec", "gne", "college", "clg", "campus", "hostel", "mess", "fee", "fees", "admission",
    "admissions", "exam", "exams", "roll", "rollno", "result", "results", "syllabus", "scheme",
    "faculty", "teacher", "teachers", "professor", "prof", "hod", "principal", "director",
    "placement", "placements", "tnp", "package", "company", "branch", "cse", "ece", "civil",
    "mech", "mechanical", "it", "electrical", "ee", "production", "pe", "btech", "mtech",
    "bca", "mca", "mba", "bvoc", "barch", "phd", "semester", "sem", "attendance", "holiday",
    "holidays", "timing", "bus", "library", "sports", "canteen", "scholarship", "pms", "tfw",
    "sc/st", "reappear", "backlog", "degree", "ptu", "ikgptu", "curriculum", "credits",
    "kado", "kinni", "kithe", "dakhla", "admit", "form", "contact", "email", "phone",
    "address", "location", "uniform", "dress", "gurdwara", "punjabi", "hindi", "course", "courses",
    "event", "events", "fest", "fests", "festival", "festivals", "apex", "causmic", "genesis", "anand utsav",
    "workshop", "workshops", "seminar", "seminars", "conference", "hackathon", "fdp"
}

# Gurmukhi / Devanagari college terms — checked as substrings since the ASCII
# tokenizer in step 3 extracts nothing from non-Latin scripts.
NON_LATIN_COLLEGE_KEYWORDS = {
    # Gurmukhi
    "ਕਾਲਜ", "ਕਾਲਿਜ", "ਦਾਖਲਾ", "ਦਾਖ਼ਲਾ", "ਯੋਗਤਾ", "ਫੀਸ", "ਫ਼ੀਸ", "ਹੋਸਟਲ", "ਪ੍ਰੋਗਰਾਮ",
    "ਕੋਰਸ", "ਫੈਕਲਟੀ", "ਪ੍ਰੋਫੈਸਰ", "ਪਲੇਸਮੈਂਟ", "ਪ੍ਰੀਖਿਆ", "ਨਤੀਜਾ", "ਸਕਾਲਰਸ਼ਿਪ",
    # Devanagari
    "कॉलेज", "कालेज", "दाखला", "दाखिला", "प्रवेश", "योग्यता", "फीस", "फ़ीस", "हॉस्टल",
    "प्रोग्राम", "कोर्स", "फैकल्टी", "प्रोफेसर", "प्लेसमेंट", "परीक्षा", "नतीजा", "छात्रवृत्ति",
}

EXTERNAL_INSTITUTIONS_PATTERNS = [
    r"\b(iit|iits|nit|nits|iiit|iiits|bits|bits pilani|tiet|lpu|lovely professional|cu gharuan|chandigarh university|cgc|cgc landran|cgc jhanjeri|sliet|mrsptu|panjab university|pu chd|delhi university|du|jnu|bhu|amu|dtu|nsut|pec|pec chandigarh|iim|aiims|harvard|mit|stanford|oxford|cambridge)\b",
    r"\b(thapar\s+(?:university|institute|college|patiala|tiet|campus|admission|cutoff|fees?|placements?)|chitkara\s+(?:university|campus|admission|cutoff|fees?)|amity\s+(?:university|campus|admission|cutoff|fees?))\b",
    r"\b(iit\s+(bombay|delhi|madras|kanpur|kharagpur|roorkee|guwahati|hyderabad|indore|varanasi|ropar|patna|gandhinagar|bhubaneswar))\b",
    r"\b(nit\s+(jalandhar|kurukshetra|trichy|surathkal|warangal|calicut|warangal|silchar|hamirpur|durgapur))\b",
    # Guru Nanak Dev University (GNDU) & Constituent/Affiliated Colleges & Regional Campuses
    r"\b(gndu|guru nanak dev university|g\.n\.d\.u)\b",
    r"\b(?:gndu|guru nanak dev university)\s+(?:college|campus|constituent|regional campus|rc|amritsar|jalandhar|gurdaspur|sathiala|firozpur|muktsar)\b",
    r"\b(?:gndu|guru nanak dev university)\s+(?:college\s+)?(?:at\s+|in\s+)?(nakodar|narot jaimal singh|pathankot|patti|phillaur|sujjanpur|verka|chung|muktsar|jalandhar|gurdaspur|sathiala)\b",
    r"\b(gndu\s+college\s+(?:nakodar|narot jaimal singh|pathankot|patti|phillaur|sujjanpur|verka|chung|muktsar|jalandhar))\b",
    r"\b(?:constituent\s+colleges?\s+of\s+gndu|affiliated\s+to\s+gndu|gndu\s+affiliated)\b",
    # Guru Nanak Dev Polytechnic College (GNDPC), Ludhiana
    r"\b(gndpc|guru nanak dev polytechnic|gnd polytechnic|polytechnic college ludhiana|gndec polytechnic)\b",
    # Other Notable Engineering, Technology & Professional Institutes named after Guru Nanak
    r"\b(guru nanak dev institute of technology|gndit)\b",
    r"\b(guru nanak institute of engineering\s*(?:&|and)\s*technology|gniet)\b",
    r"\b(guru nanak institute of technology|gnit)\b",
    r"\b(guru nanak institute of management|gnim)\b",
    r"\b(guru nanak college of education)\b",
    # Arts, Science, Commerce & Khalsa Colleges named after Guru Nanak / Guru Nanak Dev
    r"\b(?:sri\s+)?guru nanak dev khalsa college\b|\bsgnd\s*khalsa\b",
    r"\b(guru nanak khalsa college|gnkc|ggn khalsa|ggnkc)\b",
    r"\b(guru nanak college\s+(?:of\s+)?(?:chennai|firozpur|budhlada|moga|muktsar|killianwali|batala|yamuna nagar|yamunanagar|dhanbad))\b",
    r"\b(guru nanak\s+(?:dental|ayurvedic|medical|nursing|pharmacy)\s+college)\b",
    r"\bguru nanak (?:dev )?(?:university|polytechnic|degree college|institute of management|college of education|institute of technology|khalsa college)\b",
]
EXTERNAL_INSTITUTION_REGEX = re.compile("|".join(EXTERNAL_INSTITUTIONS_PATTERNS), flags=re.IGNORECASE)
GNDEC_REGEX = re.compile(r"\b(gndec|gne|guru nanak dev engineering college|guru nanak dev engg college|gne ludhiana|gndec ludhiana|here|our college)\b", flags=re.IGNORECASE)

OOD_PATTERNS = [
    # NOTE: keep comma separators — patterns are joined with "|" (no separator), so
    # a missing comma would concatenate these two patterns into one broken regex.
    r"\b(prime minister|president of|capital of|capital city|weather in|crypto|cryptocurrency|bitcoin|ethereum|stock|stocks|stock price|stock market|share price|shares|market cap|ipl|cricket|football match|olympics|fifa world cup)\b",
    # "who won" + sport/event anywhere in the query, e.g. "who won IPL 2025", "who won the world cup"
    r"\bwho won\b.*\b(ipl|cricket|fifa|olympics|world cup|match|final|trophy)\b",
    # Coding requests, e.g. "write a python program", "tell me python program", "show me a java script"
    r"\b(write|create|implement|debug|code|generate|give me|show me|tell me)\b.*?\b(program|scripts?|code|algorithm|function|class|method|loop|quicksort|sorting|binary search|bubble sort|merge sort|linked list|binary tree|stack|queue|sql query|html|css|javascript|python|c\+\+|java|cpp)\b",
    r"\b(solve (this|the|an|a)?\s*equation|math problem|differentiate|integrate|calculate derivative|theory of relativity|albert einstein|quantum mechanics|quantum entanglement|quantum computing|speed of light|black hole|photosynthesis|mitochondria|gravitation|thermodynamics|nuclear fission|periodic table)\b",
    r"\b\d+[xX]\s*[\^\*]\s*\d+\s*[+-]\s*\d+[xX]\s*[+-]\s*\d+\s*=\s*0\b",   # polynomial equation like 4x^2 + 12x + 9 = 0
    r"\b(x\s*[\^\*]\s*2|x\s*\*\s*x|x\s*2)\s*[+-]\s*\d+[xX]\s*[+-]\s*\d+\s*=\s*0\b",  # x^2 equation
    r"\b(movie review|recipe for|lyrics of|translate to french|translate to spanish|who won the match|write an essay|tell me a joke|tell me a story)\b"
]
OOD_REGEX = re.compile("|".join(OOD_PATTERNS), flags=re.IGNORECASE)


GREETING_SENTINEL = "GREETING"


def is_out_of_domain(query: str) -> bool | str:
    """
    Returns True if the query is strictly out of domain (unrelated to GNDEC).
    Returns "GREETING" sentinel if the query is a simple greeting.
    Uses a hybrid approach:
    1. Conversational greetings allow-list (returns GREETING_SENTINEL)
    2. Explicit non-college intent reject-list (coding, external institutions)
    3. College terminology allow-list (multilingual/slang aware)
    4. FAISS dense semantic similarity threshold fallback
    """
    if not query or not query.strip():
        return False

    q_lower = query.lower().strip()

    # 1. Greetings / conversational starters
    if any(q_lower == g or q_lower.startswith(g + " ") for g in GREETINGS):
        return GREETING_SENTINEL

    # 2. Definite out-of-domain patterns (coding, global politics, recipes)
    if OOD_REGEX.search(q_lower):
        logger.info(f"[DOMAIN GUARD] query={query!r} matched explicit out-of-domain pattern.")
        return True

    # 2b. External institutions without GNDEC context
    if EXTERNAL_INSTITUTION_REGEX.search(q_lower) and not GNDEC_REGEX.search(q_lower):
        logger.info(f"[DOMAIN GUARD] query={query!r} matched external institution without GNDEC context.")
        return True

    # 3. Explicit college domain terms / regional college terms
    tokens = set(re.findall(r"[a-zA-Z0-9]+", q_lower))
    if any(k in tokens for k in COLLEGE_KEYWORDS) or any((" " in k or "-" in k) and k in q_lower for k in COLLEGE_KEYWORDS):
        return False

    # 3b. Non-Latin (Gurmukhi/Devanagari) college terms — substring match
    if any(k in query for k in NON_LATIN_COLLEGE_KEYWORDS):
        return False

    # 4. Dense semantic similarity fallback (faiss_index is IndexFlatIP -> Inner Product = Cosine Similarity)
    # Must use the same query-side prefix as indexing (e5 needs "query: "), or the cosine is meaningless.
    try:
        import faiss as _faiss
        from .vectorstore import embed_model, faiss_index, META, format_query_embedding_input
        vec = embed_model.encode([format_query_embedding_input(query)], convert_to_numpy=True).astype("float32")
        _faiss.normalize_L2(vec)
        scores, ids = faiss_index.search(vec, 1)

        cosine_sim = float(scores[0][0])
        idx = int(ids[0][0])

        if idx >= 0 and idx < len(META):
            nearest_q = META[idx].get("question", "")
            blocked = cosine_sim < OUT_OF_DOMAIN_SIMILARITY_THRESHOLD
            logger.info(
                f"[DOMAIN GUARD] query={query!r} | nearest={nearest_q!r} | "
                f"Cosine={cosine_sim:.4f} | threshold={OUT_OF_DOMAIN_SIMILARITY_THRESHOLD} | "
                f"blocked={blocked}"
            )
            return blocked
        else:
            logger.info(f"[DOMAIN GUARD] query={query!r} | no neighbor found | blocked=True")
            return True
    except Exception as e:
        logger.warning(f"Domain guard semantic check failed for query '{query}': {e}")
        return True

    return False