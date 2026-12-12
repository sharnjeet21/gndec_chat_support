"""Explicit regression tests for the OOD regex patterns in backend/domain_guard.py.

Covers the fixed patterns:
  - "who won" + sport/event anywhere in the query (e.g. "who won IPL 2025")
  - coding requests introduced by "tell me" / "write" / "give me" / etc.
    (e.g. "tell me python program")

Run: .venv/bin/python -m pytest tests/test_domain_guard_ood_regex.py -v
  or: .venv/bin/python tests/test_domain_guard_ood_regex.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.domain_guard import OOD_REGEX


def matches(query: str) -> bool:
    return bool(OOD_REGEX.search(query.lower()))


# Queries that MUST be flagged out-of-domain by the explicit patterns
BLOCKED_QUERIES = [
    # "who won" + sport/event, with trailing year or other words
    "who won IPL 2025",
    "Who won the IPL?",
    "who won ipl",
    "who won cricket world cup",
    "who won the world cup",
    "who won FIFA 2022",
    "who won the match",
    "who won olympics",
    "who won the trophy",
    # coding requests (incl. "tell me ..." introducer)
    "tell me python program",
    "tell me a python program",
    "tell me a program",
    "tell me script",
    "tell me code",
    "write a python program",
    "give me a python script",
    "show me java code",
    "generate python program",
    "create a sorting algorithm",
    "write an essay",
    "tell me a joke",
]

# Queries that must NOT be flagged by the explicit patterns.
# (Some of these contain college keywords and rely on the allow-list stage of
# is_out_of_domain; here we only assert the raw regex does not fire.)
ALLOWED_QUERIES = [
    "who won the election",
    "who is the principal",
    "tell me about gndec",
    "tell me about gndec fees",
    "what is the fee structure",
    "which companies visit for placement",
    "hello",
]


def test_blocked_queries():
    failed = [q for q in BLOCKED_QUERIES if not matches(q)]
    assert not failed, f"OOD regex failed to block: {failed}"


def test_allowed_queries():
    failed = [q for q in ALLOWED_QUERIES if matches(q)]
    assert not failed, f"OOD regex wrongly blocked: {failed}"


if __name__ == "__main__":
    test_blocked_queries()
    test_allowed_queries()
    print(f"OK: {len(BLOCKED_QUERIES)} blocked, {len(ALLOWED_QUERIES)} allowed — all passed.")