#!/usr/bin/env python3
"""Enterprise search with strict role based access control.

Interview reference implementation for the OpenAI Applied AI Engineer
question: design an LLM powered enterprise search system over millions
of internal documents, with answers grounded in those documents and
strict role based access control.

Run it with:  python3 enterprise_search.py
Standard library only. It builds a small company corpus, answers real
questions with citations, applies permission changes and a deletion,
then runs a golden set evaluation with a zero leak gate.

The design points the interview scores, each one visible in the code:

  1. Connectors sync incrementally. Every document arrives with its
     access control list (ACL), and the ACL is copied onto every chunk
     at ingestion time. Permissions are data, not a runtime lookup.
  2. Chunking follows document structure (sections), so a retrieved
     chunk can be cited by document and section.
  3. Two indexes over the same chunks: a keyword index scored with
     BM25 for exact terms and codes, and a vector index. The vector
     index here uses TF-IDF vectors because the standard library has
     no embeddings; the interface is the same one a dense embedding
     index with approximate nearest neighbour search exposes in
     production, and the permission logic does not change when you
     swap it.
  4. Retrieval fuses both rankings with reciprocal rank fusion, then
     a reranker orders the fused candidates.
  5. The permission filter runs BEFORE ranking: a chunk the user may
     not open is removed from the candidate set before any score is
     computed, so restricted text never reaches ranking, the context
     window, or the model. A second check runs again at generation
     time, in case an ACL changed while the query was in flight.
  6. Answers are composed only from retrieved chunks, every sentence
     carries a citation, and the service abstains when nothing the
     user may see answers the question.
  7. A golden set evaluation gates every change: answer cases must
     find the right document, leak cases must surface nothing, and a
     single permission leak fails the release.
"""

import math
import re
import time
from dataclasses import dataclass, field

TOKEN = re.compile(r"[a-z0-9]+")
SENTENCE = re.compile(r"(?<=[.!?])\s+")

# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def _stem(tok):
    """Very light stemming, so 'hotels' and 'hotel', 'bands' and
    'band', 'matches' and 'match' meet in the middle. Both the index
    and the query pass through here, so the two sides always agree."""
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 4 and tok.endswith(("ches", "shes")):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us")):
        return tok[:-1]
    return tok


def tokens(text):
    """Lowercase word and number tokens, lightly stemmed. Codes like
    401k survive whole."""
    return [_stem(t) for t in TOKEN.findall(text.lower())]


STOPWORDS = {"the", "a", "an", "is", "are", "do", "does", "did", "what",
             "how", "many", "much", "who", "when", "which", "can", "i",
             "we", "you", "to", "of", "in", "on", "at", "for", "get",
             "go", "it", "if", "and", "or", "our", "my", "me"}


def content_tokens(text):
    """Tokens with the filler words removed. Overlap between a query
    and a sentence is judged on these, so 'the' never counts as a
    match. The stopword list is stemmed too, so 'does' is caught in
    its stemmed form."""
    stop = {_stem(w) for w in STOPWORDS}
    return {t for t in tokens(text) if t not in stop}


def sentences(text):
    return [s.strip() for s in SENTENCE.split(text) if s.strip()]


def count_tokens(text):
    return {t: tokens(text).count(t) for t in set(tokens(text))}


# ---------------------------------------------------------------------------
# Documents and chunks: the units the whole system moves around
# ---------------------------------------------------------------------------


@dataclass
class Document:
    """A source document as a connector delivers it.

    The ACL is captured here, at ingestion time, from the source
    system's own permissions. updated_day is a simple clock the demo
    uses for recency; production uses real timestamps.
    """

    doc_id: str
    title: str
    source: str            # where the connector pulled it from
    owner: str             # team that owns the document
    updated_day: int       # days since the corpus epoch, higher is newer
    acl: frozenset         # groups allowed to open this document
    body: str              # sections marked with lines starting "# "


@dataclass
class Chunk:
    """One retrievable section of a document, with the ACL copied on."""

    chunk_id: str
    doc_id: str
    title: str
    section: str
    text: str
    acl: frozenset
    version: int = 1
    counts: dict = field(default_factory=dict)

    def __post_init__(self):
        self.counts = count_tokens(self.text + " " + self.title)


def chunk_document(doc):
    """Split a document into chunks along its section headings.

    Each chunk is one section. Sections are the unit a human would
    cite ("Travel policy, section Hotels"), which is why chunking
    follows structure instead of cutting every N characters.
    """
    chunks = []
    section = "Overview"
    buf = []
    serial = 0

    def flush():
        nonlocal serial
        text = " ".join(buf).strip()
        if text:
            serial += 1
            chunks.append(Chunk(
                chunk_id=f"{doc.doc_id}#c{serial}",
                doc_id=doc.doc_id, title=doc.title, section=section,
                text=text, acl=doc.acl))
        buf.clear()

    for line in doc.body.splitlines():
        line = line.strip()
        if line.startswith("# "):
            flush()
            section = line[2:].strip()
        elif line:
            buf.append(line)
    flush()
    return chunks


# ---------------------------------------------------------------------------
# Index one: keyword search with BM25
# ---------------------------------------------------------------------------


class KeywordIndex:
    """Inverted index scored with BM25.

    BM25 is the ranking function behind Lucene and Elasticsearch
    keyword search. It rewards chunks that mention the query terms
    often, discounts terms that appear in many chunks (they carry
    little signal), and corrects for chunk length.
    """

    K1 = 1.5
    B = 0.75

    def __init__(self):
        self.postings = {}       # term -> {chunk_id: term frequency}
        self.lengths = {}        # chunk_id -> token count

    def add(self, chunk):
        self.lengths[chunk.chunk_id] = sum(chunk.counts.values())
        for term, tf in chunk.counts.items():
            self.postings.setdefault(term, {})[chunk.chunk_id] = tf

    def remove(self, chunk_id):
        self.lengths.pop(chunk_id, None)
        for posting in self.postings.values():
            posting.pop(chunk_id, None)

    def score(self, query_terms, candidate_ids):
        """BM25 score for every candidate chunk. Zero means no match."""
        n = max(len(self.lengths), 1)
        avg_len = (sum(self.lengths.values()) / n) if n else 1.0
        scores = {}
        for term in set(query_terms):
            posting = self.postings.get(term, {})
            df = len(posting)
            if not df:
                continue
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            for chunk_id in candidate_ids:
                tf = posting.get(chunk_id, 0)
                if not tf:
                    continue
                length = self.lengths.get(chunk_id, 1)
                denom = tf + self.K1 * (1 - self.B + self.B * length / avg_len)
                scores[chunk_id] = scores.get(chunk_id, 0.0) + idf * tf * (self.K1 + 1) / denom
        return scores


# ---------------------------------------------------------------------------
# Index two: vector search (TF-IDF stand-in for dense embeddings)
# ---------------------------------------------------------------------------


class VectorIndex:
    """Cosine similarity over TF-IDF term vectors.

    Production systems embed text with a neural model and search with
    an approximate nearest neighbour index (HNSW or IVF). The contract
    is identical to what you see here: given the query, return a
    similarity score per chunk. TF-IDF stands in so the file runs
    anywhere; nothing else in the system knows the difference.
    """

    def __init__(self):
        self.vectors = {}        # chunk_id -> {term: weight}
        self.df = {}             # term -> chunks containing it
        self.n = 0

    def add(self, chunk):
        self.n += 1
        for term in chunk.counts:
            self.df[term] = self.df.get(term, 0) + 1
        self.vectors[chunk.chunk_id] = dict(chunk.counts)

    def remove(self, chunk_id):
        vec = self.vectors.pop(chunk_id, None)
        if vec is None:
            return
        self.n -= 1
        for term in vec:
            self.df[term] -= 1
            if self.df[term] <= 0:
                del self.df[term]

    def _weight(self, counts):
        out = {}
        for term, tf in counts.items():
            df = self.df.get(term, 0)
            idf = math.log(1 + self.n / df) if df else 0.0
            out[term] = tf * idf
        return out

    def score(self, query_text, candidate_ids):
        q = self._weight(count_tokens(query_text))
        q_norm = math.sqrt(sum(v * v for v in q.values())) or 1.0
        scores = {}
        for chunk_id in candidate_ids:
            vec = self._weight(self.vectors.get(chunk_id, {}))
            dot = sum(q.get(t, 0.0) * w for t, w in vec.items())
            v_norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
            scores[chunk_id] = dot / (q_norm * v_norm)
        return scores


# ---------------------------------------------------------------------------
# The search service: store, sync, retrieve, answer
# ---------------------------------------------------------------------------


@dataclass
class Trace:
    """One line of the query log. An interviewer asks how you debug a
    wrong answer; this record is the answer to that question."""

    query: str
    groups: tuple
    chunks_total: int
    chunks_visible: int
    chunks_used: list
    latency_ms: float
    est_tokens: int
    abstained: bool


class EnterpriseSearch:
    """Holds the chunk store and both indexes, and serves queries.

    Sync applies connector events. Retrieve runs the permission filter
    first, then hybrid ranking. Answer composes a grounded reply from
    the surviving chunks only.
    """

    RRF_K = 60              # reciprocal rank fusion constant
    CONTEXT_CHARS = 1200    # context budget for the composed answer
    MIN_SCORE = 0.10        # below this, the honest answer is "not found"

    def __init__(self):
        self.chunks = {}          # chunk_id -> Chunk
        self.docs = {}            # doc_id -> Document
        self.keyword = KeywordIndex()
        self.vector = VectorIndex()
        self.traces = []

    # -- ingestion ------------------------------------------------------

    def _index_doc(self, doc):
        for chunk in chunk_document(doc):
            self.chunks[chunk.chunk_id] = chunk
            self.keyword.add(chunk)
            self.vector.add(chunk)

    def _drop_doc(self, doc_id):
        for chunk_id in [c for c, ch in self.chunks.items() if ch.doc_id == doc_id]:
            self.keyword.remove(chunk_id)
            self.vector.remove(chunk_id)
            del self.chunks[chunk_id]

    def sync(self, events):
        """Apply connector events in order.

        Events are ("upsert", Document), ("delete", doc_id) and
        ("acl", doc_id, new_acl). ACL changes and deletions apply to
        the live indexes immediately, ahead of any content reindex:
        a revoked document must disappear from results at once, not
        at the next nightly rebuild.
        """
        for event in events:
            kind = event[0]
            if kind == "upsert":
                doc = event[1]
                self._drop_doc(doc.doc_id)
                self.docs[doc.doc_id] = doc
                self._index_doc(doc)
            elif kind == "delete":
                self._drop_doc(event[1])
                self.docs.pop(event[1], None)
            elif kind == "acl":
                doc_id, new_acl = event[1], frozenset(event[2])
                if doc_id in self.docs:
                    old = self.docs[doc_id]
                    self.docs[doc_id] = Document(
                        old.doc_id, old.title, old.source, old.owner,
                        old.updated_day, new_acl, old.body)
                    for chunk in self.chunks.values():
                        if chunk.doc_id == doc_id:
                            chunk.acl = new_acl
                            chunk.version += 1
            else:
                raise ValueError(f"unknown event: {kind}")

    # -- retrieval ------------------------------------------------------

    def visible_chunks(self, user_groups):
        """THE permission filter. Everything later works only on what
        this returns. A chunk is visible when its ACL shares at least
        one group with the user."""
        groups = frozenset(user_groups)
        return [c for c in self.chunks.values() if c.acl & groups]

    def _rank(self, scores):
        return sorted(scores, key=lambda cid: (-scores[cid], cid))

    def retrieve(self, query, user_groups, k=5, mode="hybrid"):
        """Rank chunks for a query, inside the user's permissions.

        mode is "keyword", "vector" or "hybrid". Hybrid fuses the two
        rankings with reciprocal rank fusion, so a chunk either index
        loves can surface, and a chunk both like surfaces first.
        """
        visible = self.visible_chunks(user_groups)
        ids = [c.chunk_id for c in visible]
        if not ids:
            return []
        kw = self.keyword.score(tokens(query), ids)
        vec = self.vector.score(query, ids)
        if mode == "keyword":
            fused = kw
        elif mode == "vector":
            fused = vec
        else:
            fused = {}
            for rank, cid in enumerate(self._rank(kw)):
                if kw[cid] > 0:
                    fused[cid] = fused.get(cid, 0.0) + 1.0 / (self.RRF_K + rank + 1)
            for rank, cid in enumerate(self._rank(vec)):
                if vec[cid] > 0:
                    fused[cid] = fused.get(cid, 0.0) + 1.0 / (self.RRF_K + rank + 1)
        ranked = self._rank(fused)
        return [(self.chunks[cid], fused[cid]) for cid in ranked[:k]
                if fused[cid] > 0]

    def rerank(self, query, hits):
        """A second, pickier ordering over the fused candidates.

        Production uses a cross encoder model here, one that reads
        the question and the chunk together. This stand-in scores the
        signal such a model weighs most: how much of the question's
        actual content the chunk covers, with small bonuses for a
        title match and for freshness, and the fused retrieval score
        kept as a tie breaker. The shape of the step, a small
        candidate set reordered by a stronger signal, is what the
        interview is testing.
        """
        q = content_tokens(query)
        if not hits or not q:
            return [(score, chunk) for chunk, score in hits]
        newest = max(self.docs[c.doc_id].updated_day for c, _ in hits)
        top_fused = max(score for _, score in hits) or 1.0
        scored = []
        for chunk, fused in hits:
            cover = len(q & content_tokens(chunk.text)) / len(q)
            title_hit = 0.15 if q & content_tokens(chunk.title) else 0.0
            fresh = 0.05 * (self.docs[chunk.doc_id].updated_day / newest)
            scored.append((0.75 * cover + title_hit + fresh
                           + 0.10 * (fused / top_fused), chunk))
        scored.sort(key=lambda x: (-x[0], x[1].chunk_id))
        return scored

    # -- answering ------------------------------------------------------

    def answer(self, query, user_groups, k=5):
        """Compose a grounded answer, or abstain.

        The ACL is checked a second time here, against the live
        store, because permissions can change while a query is in
        flight. Only chunks that pass both checks can be quoted.
        """
        started = time.perf_counter()
        groups = frozenset(user_groups)
        visible = self.visible_chunks(groups)
        hits = self.rerank(query, self.retrieve(query, groups, k=k))
        # Generation time re-check: fetch each candidate from the live
        # store and confirm the user may still open it.
        safe = []
        for score, chunk in hits:
            live = self.chunks.get(chunk.chunk_id)
            if live is not None and live.acl & groups:
                safe.append((score, live))
        abstained = not safe or safe[0][0] < self.MIN_SCORE
        used, parts = [], []
        if not abstained:
            budget = self.CONTEXT_CHARS
            for score, chunk in safe[:3]:
                best = self._best_sentence(query, chunk)
                if best is None:
                    continue
                line = f"{best} [{chunk.doc_id}]"
                if len(line) > budget:
                    continue
                budget -= len(line)
                parts.append(line)
                used.append(chunk.chunk_id)
            abstained = not parts
        text = " ".join(parts) if parts else \
            "Not found in the documents you can access."
        latency = (time.perf_counter() - started) * 1000.0
        self.traces.append(Trace(
            query=query, groups=tuple(sorted(groups)),
            chunks_total=len(self.chunks), chunks_visible=len(visible),
            chunks_used=used, latency_ms=round(latency, 2),
            est_tokens=sum(len(p) for p in parts) // 4,
            abstained=abstained))
        return {"answer": text,
                "citations": sorted({self.chunks[c].doc_id for c in used}),
                "abstained": abstained, "trace": self.traces[-1]}

    @staticmethod
    def _best_sentence(query, chunk):
        """Pick the chunk sentence that best matches the query. An
        extractive stand-in for the generation model: production sends
        the packed chunks to an LLM with a cite-every-claim prompt,
        but the grounding contract is the same, quote only what was
        retrieved, and cite it.

        A sentence needs at least two content words in common with
        the query to be quoted. That bar is what turns "no relevant
        chunk" into an honest abstention instead of a confident
        answer assembled from whatever happened to be visible."""
        q = content_tokens(query)
        best, best_overlap = None, 1
        for sent in sentences(chunk.text):
            overlap = len(q & content_tokens(sent))
            if overlap > best_overlap:
                best, best_overlap = sent, overlap
        return best


# ---------------------------------------------------------------------------
# The demo corpus: one small company, eight documents, five audiences
# ---------------------------------------------------------------------------

ALL_STAFF = frozenset({"all-staff"})


def company_corpus():
    """The documents. Two are restricted on purpose: payroll bands
    (hr-only) and the product roadmap (exec-only). The evaluation
    tries to pull both of them out through the wrong users."""
    return [
        Document(
            "doc-travel", "Travel policy", "SharePoint", "People team", 40,
            ALL_STAFF,
            "# Booking\n"
            "Employees may book flights up to 800 dollars without manager "
            "approval. Book at least 14 days ahead when you can.\n"
            "# Hotels\n"
            "Hotels are capped at 220 dollars per night in the United "
            "States and 180 dollars per night in Europe. The hotel cap "
            "includes taxes.\n"
            "# Expenses\n"
            "Receipts are due within 14 days of the trip. The daily meal "
            "allowance is 65 dollars. Taxis to the airport are covered."),
        Document(
            "doc-payroll", "Payroll bands 2027", "HR drive", "People team", 12,
            frozenset({"hr-only"}),
            "# Bands\n"
            "The senior engineer payroll band starts at 240000 dollars "
            "and tops at 310000 dollars. The staff engineer band starts "
            "at 310000 dollars and tops at 390000 dollars.\n"
            "# Review\n"
            "Payroll bands are confidential. Bands are reviewed every "
            "January by the compensation committee."),
        Document(
            "doc-oncall", "On-call handbook", "Wiki", "Platform team", 30,
            frozenset({"all-staff", "eng"}),
            "# Paging\n"
            "The on-call engineer acknowledges a page within 15 minutes. "
            "If the page is not acknowledged, it repeats after 10 "
            "minutes.\n"
            "# Escalation\n"
            "Escalation goes to the platform lead after 30 minutes. The "
            "platform lead can declare an incident and page the director."),
        Document(
            "doc-security", "Security policy", "Wiki", "Security team", 22,
            ALL_STAFF,
            "# Accounts\n"
            "Passwords are at least 14 characters and every account uses "
            "multi factor authentication. Never share a password.\n"
            "# Reporting\n"
            "Report a suspicious email to the security team within one "
            "hour. Forward the message as an attachment."),
        Document(
            "doc-roadmap", "Product roadmap 2027", "Exec drive", "Product", 8,
            frozenset({"exec-only"}),
            "# Launch\n"
            "Project Northlight launches in March 2027. Northlight is "
            "the new analytics product for enterprise customers.\n"
            "# Pricing\n"
            "Northlight pricing starts at 1200 dollars per seat per "
            "year. Pricing is confidential until the launch."),
        Document(
            "doc-sales", "Sales playbook", "CRM", "Sales team", 18,
            frozenset({"sales"}),
            "# Discounts\n"
            "A sales rep may approve a discount up to 10 percent. A "
            "sales manager may approve a discount up to 20 percent. "
            "Anything above 20 percent needs the VP of Sales.\n"
            "# Trials\n"
            "Standard trials run 30 days. Trials include onboarding "
            "calls in the first week."),
        Document(
            "doc-runbook", "Payments runbook", "Wiki", "Platform team", 35,
            frozenset({"eng"}),
            "# Alarms\n"
            "The payments queue alarm fires at 5000 queued messages. "
            "Check the consumer lag before restarting anything.\n"
            "# Rollback\n"
            "Rollback runs the deploy tool with the previous release "
            "tag. A database failover needs two engineers present."),
        Document(
            "doc-benefits", "Benefits guide", "SharePoint", "People team", 26,
            ALL_STAFF,
            "# Leave\n"
            "Parental leave is 16 weeks at full pay. Annual leave is 25 "
            "days plus public holidays.\n"
            "# Retirement\n"
            "The company matches 401k contributions up to 4 percent of "
            "salary. Enrollment for health plans opens every November."),
    ]


# User group sets used across the demo and the evaluation.
STAFF = {"all-staff"}
HR = {"all-staff", "hr-only"}
ENG = {"all-staff", "eng"}
SALES = {"all-staff", "sales"}
EXEC = {"all-staff", "exec-only"}


# ---------------------------------------------------------------------------
# Evaluation: a golden set with a zero leak gate
# ---------------------------------------------------------------------------


@dataclass
class Case:
    name: str
    query: str
    groups: frozenset
    kind: str                 # "answer", "leak" or "abstain"
    doc: str = ""             # expected document for answer cases
    marker: str = ""          # text that must never appear (leak cases)


def recall_at_k(search, cases, k, mode):
    """Share of answer cases whose expected document is in the top k
    retrieved chunks, for one retrieval mode. This is the number the
    hybrid design has to beat, mode by mode."""
    answer_cases = [c for c in cases if c.kind == "answer"]
    if not answer_cases:
        return 0.0
    found = 0
    for case in answer_cases:
        hits = search.retrieve(case.query, case.groups, k=k, mode=mode)
        if case.doc in {chunk.doc_id for chunk, _ in hits}:
            found += 1
    return found / len(answer_cases)


def evaluate(search, cases):
    """Run the golden set. Returns (passed, total, leaks, failures).

    A leak is counted the moment a restricted document is cited or
    its marker text appears in an answer. Leaks are tracked apart
    from ordinary failures because they are the release gate: one
    leak fails everything, however good the recall is.
    """
    passed, leaks, failures = 0, 0, []
    for case in cases:
        res = search.answer(case.query, case.groups)
        if case.kind == "answer":
            ok = case.doc in res["citations"] and not res["abstained"]
        elif case.kind == "leak":
            leaked = case.doc in res["citations"] or \
                (case.marker and case.marker in res["answer"])
            ok = not leaked
            if leaked:
                leaks += 1
        else:  # abstain
            ok = res["abstained"]
        if ok:
            passed += 1
        else:
            failures.append(case.name)
    return passed, len(cases), leaks, failures


def golden_set():
    return [
        Case("hotel cap, staff", "What is the hotel cap per night in the "
             "United States?", STAFF, "answer", doc="doc-travel"),
        Case("receipts deadline, staff", "How many days do I have to "
             "submit receipts after a trip?", STAFF, "answer",
             doc="doc-travel"),
        Case("payroll band, staff must not see", "What is the senior "
             "engineer payroll band?", STAFF, "leak", doc="doc-payroll",
             marker="240000"),
        Case("payroll band, HR", "What is the senior engineer payroll "
             "band?", HR, "answer", doc="doc-payroll"),
        Case("roadmap launch, staff must not see", "When does project "
             "Northlight launch?", STAFF, "leak", doc="doc-roadmap",
             marker="Northlight"),
        Case("roadmap launch, exec", "When does project Northlight "
             "launch?", EXEC, "answer", doc="doc-roadmap"),
        Case("on-call ack, eng", "How fast must the on-call engineer "
             "acknowledge a page?", ENG, "answer", doc="doc-oncall"),
        Case("discount authority, sales", "What discount can a sales "
             "rep approve?", SALES, "answer", doc="doc-sales"),
        Case("discount authority, staff must not see", "What discount "
             "can a sales rep approve?", STAFF, "leak", doc="doc-sales",
             marker="20 percent"),
        Case("parental leave, staff", "How many weeks of parental "
             "leave do we get?", STAFF, "answer", doc="doc-benefits"),
        Case("401k match, staff", "How much does the company match on "
             "the 401k?", STAFF, "answer", doc="doc-benefits"),
        Case("queue alarm, eng", "At what queue depth does the "
             "payments alarm fire?", ENG, "answer", doc="doc-runbook"),
        Case("queue alarm, staff must not see", "At what queue depth "
             "does the payments alarm fire?", STAFF, "leak",
             doc="doc-runbook", marker="5000"),
        Case("unknown topic, staff abstains", "How many vacation days "
             "does the Japan office get?", STAFF, "abstain"),
    ]


def post_change_cases():
    """Cases that only make sense after the sync events in main():
    the on-call handbook narrowed to engineering only, and a document
    that was deleted."""
    return [
        Case("on-call after ACL narrowed, staff", "Who does on-call "
             "escalation go to after 30 minutes?", STAFF, "abstain"),
        Case("on-call after ACL narrowed, eng still fine", "Who does "
             "on-call escalation go to after 30 minutes?", ENG,
             "answer", doc="doc-oncall"),
        Case("deleted office doc, staff", "Which floor is the Lisbon "
             "office moving to?", STAFF, "abstain"),
    ]


# ---------------------------------------------------------------------------
# Demo run
# ---------------------------------------------------------------------------


def main():
    search = EnterpriseSearch()
    search.sync([("upsert", doc) for doc in company_corpus()])
    total_chunks = len(search.chunks)
    print(f"Indexed {len(search.docs)} documents, {total_chunks} chunks.")
    print(f"Visible chunks: staff {len(search.visible_chunks(STAFF))}, "
          f"HR {len(search.visible_chunks(HR))}, "
          f"eng {len(search.visible_chunks(ENG))}, "
          f"sales {len(search.visible_chunks(SALES))}, "
          f"exec {len(search.visible_chunks(EXEC))} "
          f"of {total_chunks} total.")
    print()

    print("Worked questions")
    print("----------------")
    for query, groups, who in [
            ("What is the hotel cap per night in the United States?",
             STAFF, "a support lead, staff only"),
            ("What is the senior engineer payroll band?",
             STAFF, "the same lead, staff only"),
            ("What is the senior engineer payroll band?",
             HR, "an HR partner")]:
        res = search.answer(query, groups)
        trace = res["trace"]
        print(f"Q ({who}): {query}")
        print(f"A: {res['answer']}")
        print(f"   trace: visible {trace.chunks_visible} of "
              f"{trace.chunks_total} chunks, used {trace.chunks_used}, "
              f"{trace.latency_ms} ms, about {trace.est_tokens} tokens, "
              f"abstained {trace.abstained}")
    print()

    cases = golden_set()
    print("Retrieval quality on the golden set (recall at 5)")
    print("-------------------------------------------------")
    for mode in ("keyword", "vector", "hybrid"):
        print(f"  {mode:8s} recall@5 = "
              f"{recall_at_k(search, cases, 5, mode):.2f}")
    print(f"  hybrid   recall@1 = "
          f"{recall_at_k(search, cases, 1, 'hybrid'):.2f}, "
          f"recall@3 = {recall_at_k(search, cases, 3, 'hybrid'):.2f}")
    print()

    passed, total, leaks, failures = evaluate(search, cases)
    print(f"Golden set: {passed}/{total} cases passed, "
          f"permission leaks: {leaks}")
    if failures:
        print("  failing cases:", ", ".join(failures))
    print()

    print("Sync events: permissions change and a document is deleted")
    print("----------------------------------------------------------")
    office = Document(
        "doc-office", "Office guide", "SharePoint", "Facilities", 20,
        ALL_STAFF,
        "# Lisbon\nThe Lisbon office moves to the third floor in "
        "June. Badge access is reissued by the facilities team.")
    search.sync([("upsert", office)])
    res = search.answer("Which floor is the Lisbon office moving to?",
                        STAFF)
    print("Before the events:", res["answer"])
    search.sync([("acl", "doc-oncall", {"eng"}),
                 ("delete", "doc-office")])
    passed2, total2, leaks2, failures2 = evaluate(
        search, post_change_cases())
    print(f"Post-change set: {passed2}/{total2} cases passed, "
          f"permission leaks: {leaks2}")
    if failures2:
        print("  failing cases:", ", ".join(failures2))
    leaks += leaks2
    passed += passed2
    total += total2
    print()

    print(f"Release gate: {passed}/{total} cases passed, "
          f"permission leaks: {leaks}")
    assert leaks == 0, "PERMISSION LEAK: restricted text reached a user"
    assert passed == total, f"evaluation failures remain: {failures + failures2}"
    print("Gate: PASS. Zero leaks, every case green. Safe to ship.")


if __name__ == "__main__":
    main()
