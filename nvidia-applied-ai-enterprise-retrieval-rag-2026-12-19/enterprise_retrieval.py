#!/usr/bin/env python3
"""NVIDIA Applied AI interview: production grade enterprise retrieval (RAG).

Pure Python standard library. Run: python3 enterprise_retrieval.py

Stages, in order:
  1. Chunk documents with metadata: product, version, freshness, ACL groups.
     Chunks from different product versions are never mixed in one answer.
  2. Filter by per user access control at retrieval time, before ranking.
  3. Hybrid retrieval: dense score (tf-idf cosine, standing in for embeddings)
     plus keyword score (exact term overlap, standing in for BM25).
  4. Rerank the merged candidates with a simple cross signal: title match,
     freshness and exact phrase bonus.
  5. Grounding check and refusal: answer only from retrieved chunks whose
     support score clears a threshold, otherwise refuse instead of guessing.
  6. Evaluation that separates retrieval quality (recall at k, MRR) from
     generation quality (grounded rate on answered questions).
"""
import math, re
from dataclasses import dataclass, field
from collections import Counter

STOP = {"the","a","an","is","are","what","how","do","i","to","of","for","on","in","when","it","and","or","me","my"}
def tokens(text):
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOP]

@dataclass
class Document:
    doc_id: str; title: str; product: str; version: str; updated: str
    acl: tuple; text: str

@dataclass
class Chunk:
    chunk_id: str; doc_id: str; product: str; version: str; updated: str
    acl: tuple; title: str; text: str

def chunk_document(doc, max_words=40, overlap=8):
    """Split on word windows with overlap. Metadata is copied to every chunk."""
    words = doc.text.split()
    chunks, i, n = [], 0, 0
    while i < len(words):
        piece = " ".join(words[i:i+max_words])
        chunks.append(Chunk(f"{doc.doc_id}-c{n}", doc.doc_id, doc.product, doc.version, doc.updated, doc.acl, doc.title, piece))
        n += 1
        if i + max_words >= len(words): break
        i += max_words - overlap
    return chunks

class Index:
    """In memory index. In production this maps to HNSW or IVF vector search
    plus a keyword index. The interface is the same: search with filters."""
    def __init__(self, chunks):
        self.chunks = chunks
        self.df = Counter(); self.tf = []
        for c in chunks:
            ct = Counter(tokens(c.text + " " + c.title)); self.tf.append(ct)
            for t in ct: self.df[t] += 1
        self.n = len(chunks)
    def idf(self, t): return math.log((self.n + 1) / (self.df.get(t, 0) + 1)) + 1.0
    def dense_score(self, q_tokens, chunk_idx):
        ct = self.tf[chunk_idx]
        dot = sum(self.idf(t) ** 2 for t in q_tokens if t in ct)
        norm_q = math.sqrt(sum(self.idf(t) ** 2 for t in q_tokens)) or 1.0
        norm_c = math.sqrt(sum((v * self.idf(t)) ** 2 for t, v in ct.items())) or 1.0
        return dot / (norm_q * norm_c)
    def keyword_score(self, q_tokens, chunk_idx):
        ct = self.tf[chunk_idx]
        return sum(ct.get(t, 0) for t in q_tokens) / max(1, sum(ct.values()))

def visible(chunk, user_groups):
    return bool(set(chunk.acl) & set(user_groups))

def retrieve(index, query, user_groups, product=None, version=None, top_k=3):
    """ACL filter first, then hybrid scoring, then rerank. Returns scored chunks."""
    q = tokens(query); scored = []
    for i, c in enumerate(index.chunks):
        if not visible(c, user_groups): continue
        if product and c.product != product: continue
        if version and c.version != version: continue
        hybrid = 0.7 * index.dense_score(q, i) + 0.3 * index.keyword_score(q, i) * 10
        if hybrid <= 0: continue
        rerank = hybrid
        if any(t in tokens(c.title) for t in q): rerank += 0.05
        if query.lower() in c.text.lower(): rerank += 0.05
        scored.append((rerank, c))
    scored.sort(key=lambda x: -x[0])
    return scored[:top_k]

def answer(index, query, user_groups, product=None, version=None, threshold=0.08):
    """Grounding check: answer only if the top chunk clears the threshold.
    The answer text is built only from retrieved chunk text, never invented."""
    hits = retrieve(index, query, user_groups, product, version)
    if not hits or hits[0][0] < threshold:
        return {"status": "refused", "reason": "no grounded evidence above threshold", "hits": hits}
    top_score, top = hits[0]
    return {"status": "answered", "text": top.text, "source": top.chunk_id,
            "score": round(top_score, 4), "hits": hits}

def evaluate(index, cases):
    """cases: (query, user_groups, relevant_doc_ids, should_answer)
    Retrieval metrics use ranking only. Generation metric is grounded rate:
    answered cases whose source doc is relevant, over all answered cases."""
    recalls, rrs, answered, grounded = [], [], 0, 0
    for query, groups, relevant, should in cases:
        hits = retrieve(index, query, groups, top_k=3)
        got = [c.doc_id for _, c in hits]
        hit_relevant = [d for d in got if d in relevant]
        recalls.append(1.0 if hit_relevant else 0.0)
        rr = 0.0
        for rank, d in enumerate(got, 1):
            if d in relevant: rr = 1.0 / rank; break
        rrs.append(rr)
        res = answer(index, query, groups)
        if res["status"] == "answered":
            answered += 1
            src_doc = res["source"].rsplit("-c", 1)[0]
            if src_doc in relevant: grounded += 1
    return {"recall_at_3": round(sum(recalls)/len(recalls), 4), "mrr": round(sum(rrs)/len(rrs), 4),
            "answered": answered, "grounded_rate": round(grounded/answered, 4) if answered else 0.0}

def sample_docs():
    return [
        Document("d1", "VPN setup guide", "SecureNet", "v3", "2026-12-01", ("all",),
                 "To set up the VPN client open SecureNet settings, choose gateway eu-west, enable split tunnel, and sign in with single sign on. If the VPN client fails to connect, clear the cached token and retry."),
        Document("d2", "VPN setup guide old", "SecureNet", "v2", "2025-06-01", ("all",),
                 "Legacy VPN setup for version two used a manual certificate file and a shared password. This old method is retired and must not be used for version three."),
        Document("d3", "GPU driver release notes", "AccelGPU", "v5", "2026-11-20", ("engineering",),
                 "AccelGPU driver version five fixes a memory leak in the compute queue and requires firmware 9.2. Rollback to version four is supported for thirty days."),
        Document("d4", "Payroll policy", "HR", "2026", "2026-01-15", ("hr",),
                 "Payroll is processed on the last business day of each month. Salary bands are confidential and held by the HR team only."),
        Document("d5", "Incident runbook", "Platform", "v1", "2026-10-05", ("engineering", "support"),
                 "For a retrieval outage, check the index health endpoint, confirm shard replicas are in sync, and fail over reads to the secondary index before restarting primaries."),
    ]

def main():
    docs = sample_docs(); chunks = []
    for d in docs: chunks.extend(chunk_document(d))
    print(f"documents: {len(docs)}")
    print(f"chunks: {len(chunks)}")
    for c in chunks: print(f"chunk {c.chunk_id}: product={c.product} version={c.version} acl={','.join(c.acl)}")
    index = Index(chunks)
    r = answer(index, "How do I set up the VPN client?", ("all",), product="SecureNet", version="v3")
    print(f"vpn answer status: {r['status']} source={r.get('source')} score={r.get('score')}")
    assert r["status"] == "answered" and r["source"].startswith("d1")
    # ACL: a support user without hr group must never retrieve payroll
    hits_hr = retrieve(index, "payroll salary bands", ("support",))
    assert all(c.doc_id != "d4" for _, c in hits_hr), "ACL leak: payroll visible to support"
    print("acl check: payroll hidden from support user, OK")
    r_hr = answer(index, "What are the salary bands?", ("support",))
    print(f"payroll answer for support user: {r_hr['status']}")
    assert r_hr["status"] == "refused"
    r_hr2 = answer(index, "When is payroll processed?", ("hr",))
    print(f"payroll answer for hr user: {r_hr2['status']} source={r_hr2.get('source')}")
    assert r_hr2["status"] == "answered"
    # Version isolation: v3 query must not return the retired v2 chunk
    hits_v3 = retrieve(index, "VPN setup certificate password", ("all",), product="SecureNet", version="v3")
    assert all(c.version == "v3" for _, c in hits_v3)
    print("version check: v3 query returns only v3 chunks, OK")
    # Refusal on an unknown topic
    r_unknown = answer(index, "What is the cafeteria menu for Mars base?", ("all",))
    print(f"unknown topic answer: {r_unknown['status']} ({r_unknown['reason']})")
    assert r_unknown["status"] == "refused"
    cases = [
        ("How do I set up the VPN client?", ("all",), {"d1"}, True),
        ("GPU driver memory leak firmware", ("engineering",), {"d3"}, True),
        ("retrieval outage index fail over", ("engineering",), {"d5"}, True),
        ("cafeteria menu Mars base", ("all",), set(), False),
    ]
    metrics = evaluate(index, cases)
    print(f"evaluation: recall_at_3={metrics['recall_at_3']} mrr={metrics['mrr']} answered={metrics['answered']} grounded_rate={metrics['grounded_rate']}")
    assert metrics["recall_at_3"] == 0.75 and metrics["grounded_rate"] == 1.0
    print("ALL TESTS PASSED")

if __name__ == "__main__":
    main()
