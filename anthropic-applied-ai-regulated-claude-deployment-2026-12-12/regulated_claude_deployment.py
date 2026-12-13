#!/usr/bin/env python3
"""Regulated Claude deployment, simulated in pure Python stdlib.

A production Claude deployment for a regulated enterprise customer:
answer questions and run a long workflow over a 200-page document set.
Retrieval instead of full-context stuffing, an MCP-style tool registry
with an allowlist, checkpointed idempotent workflow steps that resume
after a timeout, a PII and compliance guard, and an evaluation harness
that proves the answer on page 200 is right.

Run: python3 regulated_claude_deployment.py
No packages. Deterministic: no clock, no randomness, no network.
"""
import hashlib, re

PAGE200_FACT = "The retention period for audit logs is seven years."
PII_PATTERNS = [r"\b\d{3}-\d{2}-\d{4}\b", r"\b[\w.]+@[\w.]+\.\w+\b"]

def make_pages():
    pages = {}
    for n in range(1, 201):
        pages[n] = f"Page {n}: standard operating procedure section {n}."
    pages[200] = f"Page 200: {PAGE200_FACT} All other sections follow."
    pages[42] = "Page 42: contact the owner at jane.doe@example.com for access."
    return pages

def chunk_pages(pages, size=1):
    chunks = []
    for n in sorted(pages):
        chunks.append({"chunk_id": f"p{n}", "page": n, "text": pages[n]})
    return chunks

class Index:
    def __init__(self, chunks):
        self.chunks = chunks
    def retrieve(self, query, k=3):
        words = set(query.lower().split())
        scored = []
        for c in self.chunks:
            score = sum(1 for w in words if w in c["text"].lower())
            if score:
                scored.append((score, c))
        scored.sort(key=lambda t: (-t[0], t[1]["page"]))
        return [c for _, c in scored[:k]]

class ToolRegistry:
    """MCP-style registry: only allowlisted tools can be called."""
    def __init__(self):
        self.tools = {}
        self.calls = []
    def register(self, name, fn, allowed=True):
        self.tools[name] = (fn, allowed)
    def call(self, name, **kw):
        if name not in self.tools:
            raise PermissionError(f"tool not registered: {name}")
        fn, allowed = self.tools[name]
        if not allowed:
            raise PermissionError(f"tool not allowlisted: {name}")
        self.calls.append(name)
        return fn(**kw)

def redact(text):
    out = text
    for pat in PII_PATTERNS:
        out = re.sub(pat, "[REDACTED]", out)
    return out

def guard(text):
    return redact(text) == text

class CheckpointStore:
    def __init__(self):
        self.done = {}
    def save(self, step, key, result):
        self.done[(step, key)] = result
    def get(self, step, key):
        return self.done.get((step, key))

def step_key(name, payload):
    return hashlib.sha256((name + "|" + payload).encode()).hexdigest()[:12]

class Workflow:
    """Each step is idempotent: same key, same result, run once in effect."""
    def __init__(self, store, registry, index):
        self.store, self.registry, self.index = store, registry, index
        self.executed = 0
    def run_step(self, name, payload, fn):
        key = step_key(name, payload)
        prior = self.store.get(name, key)
        if prior is not None:
            return prior, "resumed"
        result = fn()
        self.executed += 1
        self.store.save(name, key, result)
        return result, "executed"
    def answer(self, question):
        chunks = self.registry.call("retrieve", query=question)
        context = " ".join(c["text"] for c in chunks)
        return redact(context), [c["page"] for c in chunks]

def build_system():
    pages = make_pages()
    index = Index(chunk_pages(pages))
    reg = ToolRegistry()
    reg.register("retrieve", lambda query: index.retrieve(query))
    reg.register("delete_all", lambda: None, allowed=False)
    return pages, index, reg

def main():
    out = []
    pages, index, reg = build_system()
    out.append(f"pages indexed: 200 chunks: 200")

    # Test 1: retrieval finds page 200 without stuffing all pages
    hits = index.retrieve("retention period audit logs seven years")
    assert hits and hits[0]["page"] == 200, hits
    out.append(f"retrieval top hit page: {hits[0]['page']} hits: {len(hits)}")

    # Test 2: allowlist blocks a non-allowlisted tool
    blocked = False
    try:
        reg.call("delete_all")
    except PermissionError:
        blocked = True
    assert blocked
    out.append("allowlist blocked delete_all: True")

    # Test 3: PII guard redacts an email on page 42
    raw = pages[42]
    assert not guard(raw) and guard(redact(raw))
    out.append(f"pii redacted on page 42: {'jane.doe@example.com' not in redact(raw)}")

    # Test 4: checkpointed workflow resumes after a simulated timeout
    store = CheckpointStore()
    wf = Workflow(store, reg, index)
    steps = ["scope", "retrieve", "draft", "verify", "deliver"]
    first = [wf.run_step(s, "docset-v1", lambda s=s: f"{s}-done")[1] for s in steps[:3]]
    # simulated timeout: process stops, a new workflow object resumes
    wf2 = Workflow(store, reg, index)
    second = [wf2.run_step(s, "docset-v1", lambda s=s: f"{s}-done")[1] for s in steps]
    assert first == ["executed"] * 3
    assert second[:3] == ["resumed"] * 3 and second[3:] == ["executed"] * 2
    assert wf2.executed == 2
    out.append(f"resume after timeout: resumed {second.count('resumed')} executed {wf2.executed}")

    # Test 5: idempotent step, same payload runs the work once
    store2 = CheckpointStore()
    wf3 = Workflow(store2, reg, index)
    a = wf3.run_step("verify", "q1", lambda: "ok")
    b = wf3.run_step("verify", "q1", lambda: "ok")
    assert a[0] == b[0] == "ok" and wf3.executed == 1
    out.append("idempotent step executed once: True")

    # Test 6: evaluation harness proves the page 200 answer
    wf4 = Workflow(CheckpointStore(), reg, index)
    answer, used = wf4.answer("What is the retention period for audit logs?")
    passed = PAGE200_FACT in answer and 200 in used
    assert passed
    score = 1.0 if passed else 0.0
    out.append(f"eval page200 fact correct: {passed} score: {score} pages used: {used}")

    out.append("ALL TESTS PASSED")
    text = "\n".join(out) + "\n"
    print(text, end="")
    with open("expected_output.txt", "w", encoding="utf-8") as fh:
        fh.write(text)

if __name__ == "__main__":
    main()
