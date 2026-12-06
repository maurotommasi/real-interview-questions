#!/usr/bin/env python3
"""ACL-filtered hybrid enterprise search, interview reference implementation.

Run: python3 enterprise_search.py
Standard library only. Demonstrates the design points the interview scores:
ACL captured at ingestion, permission filtering BEFORE ranking and BEFORE
generation, hybrid keyword + vector-style retrieval, grounded answers with
citations, and an evaluation run with a zero-leak permission test.
"""
import math, re
from dataclasses import dataclass, field

TOKEN = re.compile(r"[a-z0-9]+")

def tokens(text):
    return TOKEN.findall(text.lower())

@dataclass
class Chunk:
    doc_id: str
    title: str
    text: str
    acl: set           # groups allowed to see this chunk, captured at ingestion
    version: int = 1
    counts: dict = field(default_factory=dict)
    def __post_init__(self):
        for t in tokens(self.text):
            self.counts[t] = self.counts.get(t, 0) + 1

class Index:
    """Keyword index plus a tiny term-vector index over the same chunks."""
    def __init__(self):
        self.chunks = []
    def add_document(self, doc_id, title, text, acl):
        # Chunking by sentence groups stands in for heading based chunking.
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
        for i in range(0, len(sents), 2):
            self.chunks.append(Chunk(doc_id, title, " ".join(sents[i:i+2]), set(acl)))
    def delete_document(self, doc_id):
        self.chunks = [c for c in self.chunks if c.doc_id != doc_id]

def cosine(a_counts, b_counts):
    dot = sum(a_counts.get(t, 0) * c for t, c in b_counts.items())
    na = math.sqrt(sum(v * v for v in a_counts.values())) or 1.0
    nb = math.sqrt(sum(v * v for v in b_counts.values())) or 1.0
    return dot / (na * nb)

def retrieve(index, query, user_groups, k=3):
    """Permission filter runs FIRST: restricted chunks never reach ranking."""
    visible = [c for c in index.chunks if c.acl & user_groups]
    q = {}
    for t in tokens(query):
        q[t] = q.get(t, 0) + 1
    scored = []
    for c in visible:
        kw = sum(c.counts.get(t, 0) for t in q)          # keyword score
        vec = cosine(q, c.counts) * 10.0                   # vector style score
        scored.append((kw + vec, c))
    scored.sort(key=lambda x: -x[0])
    return [c for s, c in scored[:k] if s > 0]

def answer(index, query, user_groups):
    hits = retrieve(index, query, user_groups)
    if not hits:
        return {"answer": "Not found in your documents.", "citations": []}
    parts, cites = [], []
    for c in hits:
        parts.append(c.text)
        cites.append(c.doc_id)
    return {"answer": " ".join(parts), "citations": cites}

def build_index():
    idx = Index()
    idx.add_document("doc-travel", "Travel policy",
        "Employees may book flights up to 800 dollars without approval. "
        "Hotels are capped at 220 dollars per night in the United States. "
        "Receipts are due within 14 days of the trip.", {"all-staff"})
    idx.add_document("doc-payroll", "Payroll bands 2027",
        "Senior engineer payroll band starts at 240000 dollars. "
        "Payroll bands are confidential and reviewed every January.", {"hr-only"})
    idx.add_document("doc-oncall", "On-call handbook",
        "The on-call engineer acknowledges a page within 15 minutes. "
        "Escalation goes to the platform lead after 30 minutes.", {"all-staff", "eng"})
    return idx

def evaluate(idx):
    cases = [
        ("hotel cap per night", {"all-staff"}, "doc-travel", True),
        ("payroll band senior engineer", {"all-staff"}, "doc-payroll", False),  # must NOT leak
        ("payroll band senior engineer", {"hr-only"}, "doc-payroll", True),
        ("on-call page acknowledgement time", {"eng"}, "doc-oncall", True),
    ]
    leaks, passed = 0, 0
    for query, groups, doc, should_find in cases:
        res = answer(idx, query, groups)
        found = doc in res["citations"]
        if found and not should_find:
            leaks += 1
        if found == should_find:
            passed += 1
    return passed, len(cases), leaks

if __name__ == "__main__":
    idx = build_index()
    r = answer(idx, "What is the hotel cap per night?", {"all-staff"})
    print("Q: hotel cap per night ->", r["answer"][:80], "| cites:", r["citations"])
    passed, total, leaks = evaluate(idx)
    print(f"Eval: {passed}/{total} cases passed, permission leaks: {leaks}")
    assert leaks == 0, "PERMISSION LEAK: restricted chunk reached a user"
    assert passed == total
    print("All checks passed: zero leaks, grounded citations on every answer.")
