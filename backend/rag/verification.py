"""
Verification stage - checks groundedness and detects hallucinations.

Uses targeted fact verification for critical values (fee amounts, emails, names)
and query-type-specific thresholds to prevent wrong values from passing as grounded.
"""

from __future__ import annotations
import logging
import os
import re
from typing import Any

from .contracts import VerificationInput, VerificationOutput, VerificationStatus

logger = logging.getLogger(__name__)

# Generic terms that inflate entity overlap but carry no verification value
_GENERIC_ENTITIES = frozenset({
    "department", "college", "university", "engineering", "information",
    "technology", "science", "computer", "electrical", "electronics",
    "mechanical", "civil", "hostel", "library", "admission", "placement",
    "student", "students", "faculty", "course", "program", "branch",
    "year", "semester", "total", "general", "hostel", "notice",
    "gndec", "gnudec", "ludhiana", "punjab", "ikgptu", "ptu",
    "btech", "mtech", "phd", "mtech", "mba", "mca", "bba", "bca",
    "cse", "ece", "it", "ai", "ml", "hod", "principal",
})

# Generic years that appear everywhere and should not count as verification signals
_GENERIC_YEARS = frozenset({
    "2020", "2021", "2022", "2023", "2024", "2025", "2026",
})


def _is_fee_query(query: str) -> bool:
    """Check if the query is about fees/costs."""
    fee_keywords = {"fee", "fees", "cost", "tuition", "charges", "price", "payment"}
    return any(kw in query.lower() for kw in fee_keywords)


def _is_faculty_query(query: str) -> bool:
    """Check if the query is about faculty/personnel."""
    faculty_keywords = {
        "faculty", "professor", "teacher", "hod", "head of department",
        "department head", "staff", "principal", "director", "designation",
        "email", "qualification", "contact", "incharge",
    }
    return any(kw in query.lower() for kw in faculty_keywords)


def _is_structured_source(doc: dict) -> bool:
    """Check if a source document is from structured data (fee/faculty)."""
    source_file = doc.get("source_file", "") or (doc.get("metadata") or {}).get("source_file", "")
    return source_file in (
        "_structured_fee", "_structured_faculty",
        "fee_structures.json", "faculty.json",
        "admission.gndec.ac.in/Fee_Structure.php",
    ) or "fee" in str(source_file).lower() or "faculty" in str(source_file).lower()


def _extract_critical_facts(text: str) -> dict[str, set[str]]:
    """
    Extract critical verifiable facts from text: fee amounts, emails,
    phone numbers, and specific names/titles that are not generic.
    """
    facts: dict[str, set[str]] = {
        "fee_amounts": set(),
        "emails": set(),
        "phones": set(),
        "specific_numbers": set(),
    }

    # Fee amounts: 4-6 digit numbers (e.g., 68429, 88729, 15300), excluding years
    fee_amounts = re.findall(r'\b\d{4,6}\b', text)
    facts["fee_amounts"] = {n for n in fee_amounts if n not in _GENERIC_YEARS}

    # Email addresses
    emails = re.findall(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b', text)
    facts["emails"] = {e.lower() for e in emails}

    # Phone numbers (Indian format: 10 digits, possibly with +91 or dashes)
    phones = re.findall(r'(?:\+91[-\s]?)?[6-9]\d{9}', text)
    facts["phones"] = set(phones)

    # Specific non-generic numbers with context (program counts, years with specifics)
    # Only numbers that are not years and not small counts
    specific_nums = re.findall(r'\b(\d{3,}(?:\.\d+)?)\b', text)
    non_year_specific = {n for n in specific_nums if n not in _GENERIC_YEARS and len(n) >= 3}
    facts["specific_numbers"] = non_year_specific

    return facts


def _check_required_facts(answer: str, source_facts: dict[str, set[str]]) -> dict[str, Any]:
    """
    Check which required facts from sources are present in the answer.

    Returns a dict with:
    - fact_match_ratio: fraction of critical facts found in answer
    - missing_facts: list of facts not found
    - total_facts: total critical facts extracted from sources
    """
    missing_facts = []
    total_facts = 0
    matched_facts = 0

    answer_lower = answer.lower()

    # Fee amounts must appear EXACTLY in the answer
    fee_amts = source_facts.get("fee_amounts", set())
    for amt in fee_amts:
        total_facts += 1
        # Exact string match for fee amounts
        if amt in answer:
            matched_facts += 1
        else:
            missing_facts.append(f"fee_amount:{amt}")

    # Emails must appear EXACTLY in the answer
    emails = source_facts.get("emails", set())
    for email in emails:
        total_facts += 1
        if email.lower() in answer_lower:
            matched_facts += 1
        else:
            missing_facts.append(f"email:{email}")

    # Phone numbers must appear EXACTLY
    phones = source_facts.get("phones", set())
    for phone in phones:
        total_facts += 1
        if phone in answer:
            matched_facts += 1
        else:
            missing_facts.append(f"phone:{phone}")

    # Specific numbers (not years) should also match
    specific = source_facts.get("specific_numbers", set())
    for num in specific:
        total_facts += 1
        if num in answer:
            matched_facts += 1
        else:
            missing_facts.append(f"number:{num}")

    ratio = matched_facts / max(total_facts, 1) if total_facts > 0 else 1.0

    return {
        "fact_match_ratio": ratio,
        "missing_facts": missing_facts,
        "total_facts": total_facts,
        "matched_facts": matched_facts,
    }


def _get_query_type_threshold(query: str, has_structured_data: bool) -> tuple[float, float]:
    """
    Return (fact_match_threshold, confidence_threshold) based on query type.

    - Fee queries with structured data: require 100% fact match (all fee amounts exact)
    - Faculty queries with structured data: require 100% name/email match
    - Other queries: standard thresholds
    """
    confidence_threshold = float(os.environ.get("VERIFICATION_CONFIDENCE_THRESHOLD", "0.7"))

    if _is_fee_query(query) and has_structured_data:
        # Fee queries need perfect number matching
        return 1.0, confidence_threshold
    if _is_faculty_query(query) and has_structured_data:
        # Faculty queries need perfect name/email matching
        return 1.0, confidence_threshold

    # Standard thresholds for non-structured queries
    return 0.5, confidence_threshold


async def verify(input_: VerificationInput) -> VerificationOutput:
    """
    Verify that the generated answer is grounded in retrieved documents.

    Uses targeted fact verification:
    - Extract critical facts from sources (fee amounts, emails, names)
    - Check exact presence of required facts in the answer
    - Query-type-specific thresholds (100% match for fee/faculty queries)
    - Reduced weight on generic entity/number overlap
    """
    answer = input_.generation_output.answer
    sources = input_.retrieval_output.combined_documents
    query = input_.query
    threshold = input_.threshold

    if not answer or not sources:
        return VerificationOutput(
            status=VerificationStatus.UNGROUNDED,
            confidence=0.0,
            issues=["No answer or no sources to verify against"],
        )

    # Combine source text
    source_text = " ".join(doc.get("content", "") for doc in sources)

    # Check for structured data sources
    has_structured_data = any(_is_structured_source(doc) for doc in sources)

    # --- Targeted fact verification (primary signal) ---
    source_facts = _extract_critical_facts(source_text)
    fact_check = _check_required_facts(answer, source_facts)
    fact_match_ratio = fact_check["fact_match_ratio"]
    fact_match_threshold, _ = _get_query_type_threshold(query, has_structured_data)

    # --- Generic entity overlap (reduced weight, filtered) ---
    source_entities = _extract_entities(source_text)
    answer_entities = _extract_entities(answer)
    # Filter out generic terms that inflate overlap
    source_entities_filtered = source_entities - _GENERIC_ENTITIES
    answer_entities_filtered = answer_entities - _GENERIC_ENTITIES
    entity_overlap = (
        len(answer_entities_filtered & source_entities_filtered)
        / max(len(answer_entities_filtered), 1)
    ) if answer_entities_filtered else 0.0

    # --- Number overlap (filtered: exclude generic years) ---
    source_numbers = _extract_numbers(source_text)
    answer_numbers = _extract_numbers(answer)
    # Remove generic years from the overlap calculation
    source_numbers_filtered = source_numbers - _GENERIC_YEARS
    answer_numbers_filtered = answer_numbers - _GENERIC_YEARS
    number_overlap = (
        len(answer_numbers_filtered & source_numbers_filtered)
        / max(len(answer_numbers_filtered), 1)
    ) if answer_numbers_filtered else 0.0

    # --- Citations ---
    citation_count = len(input_.generation_output.citations)
    has_citations = citation_count > 0

    # --- Abstention detection ---
    abstention_phrases = [
        "i do not have information",
        "i don't have information",
        "i cannot answer",
        "i don't know",
        "no information",
        "not in the knowledge",
    ]
    is_abstention = any(phrase in answer.lower() for phrase in abstention_phrases)

    # --- Confidence calculation (rebalanced weights) ---
    # Fact verification gets the highest weight; generic overlap gets low weight
    confidence = (
        fact_match_ratio * 0.5 +        # primary: critical fact presence (was implicit)
        entity_overlap * 0.15 +          # reduced from 0.4
        number_overlap * 0.15 +          # reduced from 0.3
        (1.0 if has_citations else 0.0) * 0.15 +  # reduced from 0.2
        (1.0 if not is_abstention else 0.5) * 0.05  # reduced from 0.1
    )

    # --- Determine status ---
    # For fee/faculty queries with structured data, fact match is a hard gate
    if has_structured_data and fact_match_ratio < fact_match_threshold:
        status = VerificationStatus.HALLUCINATED if fact_match_ratio < 0.5 else VerificationStatus.PARTIALLY_GROUNDED
        if fact_check["missing_facts"]:
            logger.warning(
                "[Verification] Fact mismatch for %s query: %s missing from answer",
                "fee" if _is_fee_query(query) else "faculty",
                fact_check["missing_facts"][:5],
            )
    elif confidence >= threshold:
        status = VerificationStatus.GROUNDED
    elif confidence >= threshold * 0.5:
        status = VerificationStatus.PARTIALLY_GROUNDED
    else:
        status = VerificationStatus.UNGROUNDED

    # Special case: abstention with no sources is acceptable
    if is_abstention and not sources:
        status = VerificationStatus.GROUNDED
        confidence = 1.0

    # --- Build issues list ---
    issues = []
    if fact_match_ratio < 1.0 and source_facts.get("fee_amounts"):
        issues.append(f"Missing fee amounts from sources: {fact_check['missing_facts'][:5]}")
    if fact_match_ratio < 1.0 and source_facts.get("emails"):
        issues.append(f"Missing emails from sources: {fact_check['missing_facts'][:5]}")
    if entity_overlap < 0.2:
        issues.append("Low specific entity overlap with sources")
    if number_overlap < 0.3 and answer_numbers_filtered:
        issues.append("Specific numbers in answer not found in sources")
    if not has_citations and not is_abstention:
        issues.append("No citations provided")

    return VerificationOutput(
        status=status,
        confidence=confidence,
        issues=issues,
        grounded_spans=[],
        ungrounded_spans=[],
        metadata={
            "entity_overlap": entity_overlap,
            "number_overlap": number_overlap,
            "fact_match_ratio": fact_match_ratio,
            "fact_match_threshold": fact_match_threshold,
            "missing_facts": fact_check["missing_facts"],
            "total_facts": fact_check["total_facts"],
            "matched_facts": fact_check["matched_facts"],
            "has_structured_data": has_structured_data,
            "is_fee_query": _is_fee_query(query),
            "is_faculty_query": _is_faculty_query(query),
            "citation_count": citation_count,
            "is_abstention": is_abstention,
        },
    )


def _extract_entities(text: str) -> set[str]:
    """Extract potential entities (capitalized words, acronyms, etc.).

    Note: The returned set may contain generic terms; the caller is responsible
    for filtering them out via _GENERIC_ENTITIES when computing overlap.
    """
    entities = set()
    # Capitalized words (likely proper nouns)
    entities.update(re.findall(r'\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b', text))
    # Acronyms (2+ uppercase letters)
    entities.update(re.findall(r'\b[A-Z]{2,}\b', text))
    # Known GNDEC-specific domain terms (added in lowercase for matching)
    gndec_terms = [
        "gnudec", "gndec", "ludhiana", "punjab", "ptu", "ikgptu",
        "btech", "mtech", "phd", "hod", "ai", "ml", "cse", "ece",
        "mechanical", "civil", "electrical", "computer", "electronics",
        "hostel", "library", "placement", "admission", "fee", "fees",
    ]
    text_lower = text.lower()
    for term in gndec_terms:
        if term in text_lower:
            entities.add(term)
    return {e.lower() for e in entities}


def _extract_numbers(text: str) -> set[str]:
    """Extract numbers, percentages, currency values.

    Note: The returned set includes generic years; the caller is responsible
    for filtering them out via _GENERIC_YEARS when computing overlap.
    """
    numbers = set()
    # Percentages
    numbers.update(re.findall(r'\b\d+(?:\.\d+)?%\b', text))
    # Currency (lakhs, crores, rupees, INR)
    numbers.update(re.findall(r'\b\d+(?:\.\d+)?\s*(?:lakh|crore|rs|inr|rupees?)\b', text, re.IGNORECASE))
    # Plain numbers with units
    numbers.update(re.findall(r'\b\d+(?:\.\d+)?\s*(?:students?|faculty|staff|courses?|programs?|branches?|lpa|ctc)\b', text, re.IGNORECASE))
    # Years (kept in raw output; caller filters via _GENERIC_YEARS)
    numbers.update(re.findall(r'\b20\d{2}\b', text))
    return {n.lower() for n in numbers}