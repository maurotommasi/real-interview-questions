#!/usr/bin/env python3
"""Production multilingual translation serving, in miniature.

Pure Python standard library. A deterministic teaching model of the
Google Translate style system from the interview question:

  language detection, protected segmentation, per pair routing,
  segment cache, batching by pair and deadline, streaming conversation
  partials, an asynchronous document path, per pair quality gates,
  versioned rollback, a stated degradation order, and refusal of
  unverified high consequence translation.

The translation itself is a small word table for a few pairs. That is
deliberate: the lesson is the serving system around the model, and a
word table makes every number in the demo reproducible.
Run: python3 translate_serving.py
"""
import re
import sys
from collections import defaultdict

# ---------------------------------------------------------------- scale
LANGUAGES = 104            # more than 100 languages in the real system
DIRECTED_PAIRS = 11500     # about 11,500 directed pairs
REQUESTS_PER_DAY = 1_000_000_000
PEAK_RPS = 35_000
P95_BUDGET_MS = 200

# ------------------------------------------------------- language detect
SCRIPT_RANGES = [
    ("ar", 0x0600, 0x06FF), ("zh", 0x4E00, 0x9FFF), ("ja_kana", 0x3040, 0x30FF),
    ("ko", 0xAC00, 0xD7AF), ("ru", 0x0400, 0x04FF), ("hi", 0x0900, 0x097F),
]
STOPWORDS = {
    "en": {"the", "is", "and", "you", "please", "thank", "this", "not"},
    "es": {"el", "la", "es", "y", "por", "gracias", "este", "no"},
    "fr": {"le", "la", "est", "et", "vous", "merci", "ce", "ne"},
    "de": {"der", "die", "ist", "und", "sie", "danke", "das", "nicht"},
    "pt": {"o", "a", "e", "voce", "obrigado", "este", "nao"},
    "it": {"il", "lo", "e", "lei", "grazie", "questo", "non"},
}


def detect_language(text, hint=None):
    """Return (language, confidence). Script first, stopwords second."""
    if hint:
        return hint, 1.0
    counts = defaultdict(int)
    for ch in text:
        for lang, lo, hi in SCRIPT_RANGES:
            if lo <= ord(ch) <= hi:
                counts[lang] += 1
    if counts:
        lang, n = max(counts.items(), key=lambda kv: kv[1])
        return ("ja" if lang == "ja_kana" else lang), round(min(1.0, 0.9 + 0.1 * n / max(1, len(text))), 3)
    words = re.findall(r"[a-z]+", text.lower())
    scores = {lang: sum(1 for w in words if w in sw) for lang, sw in STOPWORDS.items()}
    best, score = max(scores.items(), key=lambda kv: kv[1])
    if score == 0:
        return "en", 0.40
    return best, round(min(1.0, 0.55 + 0.15 * score), 3)


# ------------------------------------------------- protected segmentation
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?\s?(?:mg|ml|kg|%|USD|EUR)?")
TAG_RE = re.compile(r"<[^>]+>")
NEGATIONS = {"not", "no", "never", "nunca", "ne", "nicht", "nao", "non", "pas"}


class Protector:
    """Replace fragile spans with placeholders, restore them after."""

    def __init__(self, names=(), terminology=None):
        self.names = sorted(names, key=len, reverse=True)
        self.terminology = terminology or {}

    def protect(self, text):
        saved = {}

        def stash(kind, value):
            i = len(saved)
            key = f"__{kind}{chr(97 + i // 26)}{chr(97 + i % 26)}__"
            saved[key] = value
            return key

        out = TAG_RE.sub(lambda m: " " + stash("TAG", m.group(0)) + " ", text)
        out = NUMBER_RE.sub(lambda m: " " + stash("NUM", m.group(0)) + " ", out)
        for name in self.names:
            out = out.replace(name, " " + stash("NAME", name) + " ")
        for term in sorted(self.terminology, key=len, reverse=True):
            if term in out:
                out = out.replace(term, " " + stash("TERM", term) + " ")
        tokens = []
        for tok in out.split():
            if tok.lower().strip(".,!") in NEGATIONS:
                tokens.append(stash("NEG", tok))
            else:
                tokens.append(tok)
        return " ".join(tokens), saved

    def restore(self, text, saved):
        for key, value in saved.items():
            text = text.replace(key, value)
        return re.sub(r"\s+", " ", text).strip()


def segment(text, max_words=12):
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    segs = []
    for part in parts:
        words = part.split()
        for i in range(0, max(1, len(words)), max_words):
            segs.append(" ".join(words[i:i + max_words]))
    return [s for s in segs if s]


# ---------------------------------------------------------------- routing
PAIR_RESOURCE = {"en-es": "high", "es-en": "high", "en-fr": "high",
                 "en-de": "high", "en-pt": "medium", "en-sw": "low",
                 "sw-en": "low", "en-yo": "low"}
TIER_FOR = {"high": "small", "medium": "medium", "low": "large"}


def route(src, dst, domain="general", risk="low"):
    pair = f"{src}-{dst}"
    resource = PAIR_RESOURCE.get(pair, "medium")
    if domain in ("medical", "legal"):
        return {"pair": pair, "tier": "verified", "resource": resource,
                "gate": "human_verified_required"}
    tier = TIER_FOR[resource]
    gate = "hard_gate" if resource == "low" else "sampled_gate"
    return {"pair": pair, "tier": tier, "resource": resource, "gate": gate}


# ------------------------------------------------------------- fake models
LEXICON = {
    ("en", "es"): {"hello": "hola", "thank": "gracias", "you": "usted",
                   "the": "el", "meeting": "reunion", "is": "es",
                   "tomorrow": "manana", "take": "tome", "twice": "dos veces",
                   "daily": "al dia", "doctor": "medico"},
    ("es", "en"): {"hola": "hello", "gracias": "thank you", "el": "the",
                   "reunion": "meeting", "es": "is", "manana": "tomorrow"},
    ("en", "fr"): {"hello": "bonjour", "thank": "merci", "you": "vous",
                   "the": "le", "meeting": "reunion", "is": "est"},
    ("en", "sw"): {"hello": "jambo", "thank": "asante", "you": "wewe",
                   "the": "", "meeting": "mkutano", "is": "ni"},
}
MODEL_VERSIONS = {"small": "small-v14", "medium": "medium-v9",
                  "large": "large-v6", "verified": "verified-v3"}


def translate_tokens(text, src, dst):
    lex = LEXICON.get((src, dst), {})
    out = []
    for tok in text.split():
        low = tok.lower().strip(".,!")
        punct = tok[len(tok.rstrip(".,!")):] if tok.rstrip(".,!") != tok else ""
        word = lex.get(low)
        if word and tok[:1].isupper():
            word = word.capitalize()
        out.append(word + punct if word else tok)
    return " ".join(x for x in out if x)


# ------------------------------------------------------------------ cache
class SegmentCache:
    def __init__(self):
        self.store = {}
        self.hits = 0
        self.misses = 0

    def get(self, key):
        if key in self.store:
            self.hits += 1
            return self.store[key]
        self.misses += 1
        return None

    def put(self, key, value):
        self.store[key] = value


# ---------------------------------------------------------------- serving
class Translator:
    def __init__(self):
        self.cache = SegmentCache()
        self.model_calls = 0
        self.segments_served = 0
        self.registry = dict(MODEL_VERSIONS)
        self.previous = {}

    def translate_segment(self, seg, src, dst, decision):
        key = (seg, src, dst, self.registry[decision["tier"]])
        hit = self.cache.get(key)
        if hit is not None:
            self.segments_served += 1
            return hit, True
        self.model_calls += 1
        self.segments_served += 1
        result = translate_tokens(seg, src, dst)
        self.cache.put(key, result)
        return result, False

    def translate(self, text, dst, src=None, domain="general", risk="low",
                  names=(), terminology=None, verified=False):
        src, conf = detect_language(text, hint=src)
        decision = route(src, dst, domain, risk)
        if decision["gate"] == "human_verified_required" and not verified:
            return {"status": "refused_unverified", "src": src,
                    "confidence": conf, "decision": decision,
                    "reason": "high consequence content needs a verified "
                              "translation before it is returned"}
        protector = Protector(names, terminology)
        outputs, protected_total = [], 0
        for seg in segment(text):
            protected, saved = protector.protect(seg)
            protected_total += len(saved)
            done, _ = self.translate_segment(protected, src, dst, decision)
            outputs.append(protector.restore(done, saved))
        return {"status": "ok", "src": src, "confidence": conf,
                "decision": decision, "protected_spans": protected_total,
                "text": " ".join(outputs)}


# ---------------------------------------------------------------- batching
def make_batches(requests, max_batch=8):
    """Group segments by (pair, tier) and deadline window of 20 ms."""
    groups = defaultdict(list)
    for req in requests:
        window = req["deadline_ms"] // 20
        groups[(req["pair"], req["tier"], window)].append(req)
    batches = []
    for key in sorted(groups):
        items = groups[key]
        for i in range(0, len(items), max_batch):
            batches.append({"key": key, "size": len(items[i:i + max_batch])})
    return batches


# --------------------------------------------------------------- streaming
def stream_conversation(turns):
    """Emit partials per chunk. An interruption discards stale partials."""
    events = []
    for turn in turns:
        partials = []
        for i, chunk in enumerate(turn["chunks"]):
            if turn.get("interrupt_at") == i:
                events.append({"turn": turn["id"], "event": "interrupted",
                               "discarded_partials": len(partials)})
                partials = []
                break
            partials.append(chunk)
            events.append({"turn": turn["id"], "event": "partial",
                           "text": chunk})
        else:
            events.append({"turn": turn["id"], "event": "final",
                           "text": turn["final"]})
    return events


def detect_code_switch(text):
    langs = set()
    for chunk in re.split(r"[,;]", text):
        lang, conf = detect_language(chunk.strip())
        if conf >= 0.55:
            langs.add(lang)
    return sorted(langs)


# --------------------------------------------------------------- documents
def translate_document(blocks, translator, dst):
    """Asynchronous path: translate out of order, return in layout order."""
    done = {}
    for block in reversed(blocks):  # workers finish in reverse here
        r = translator.translate(block["text"], dst, src="en")
        done[block["id"]] = r["text"]
    return [{"id": b["id"], "kind": b["kind"], "text": done[b["id"]]}
            for b in blocks]


# ------------------------------------------------------------ quality gate
CANARY = {"en-es": 0.94, "en-fr": 0.92, "en-pt": 0.88, "en-sw": 0.71, "en-yo": 0.63}


def quality_gate(pair, auto_score, human_score, resource):
    threshold = 0.80 if resource == "low" else 0.85
    human_min = 4.0 if resource == "low" else 3.8
    passed = auto_score >= threshold and human_score >= human_min
    return {"pair": pair, "auto": auto_score, "human": human_score,
            "threshold": threshold, "passed": passed,
            "action": "serve" if passed else "hold_and_route_to_large_with_review"}


def check_model(tier, version, canary_score, floor=0.85):
    if canary_score < floor:
        return {"tier": tier, "bad_version": version, "action": "rollback"}
    return {"tier": tier, "bad_version": None, "action": "keep"}


DEGRADATION_ORDER = [
    "1_queue_documents_first",
    "2_shorten_conversation_context",
    "3_fallback_smaller_model_for_low_risk_text",
    "4_refuse_unverified_high_consequence_content",
]


# -------------------------------------------------------------------- demo
def main():
    t = Translator()
    print("== Scale the design must hold ==")
    print(f"  languages {LANGUAGES}, directed pairs {DIRECTED_PAIRS}, "
          f"requests per day {REQUESTS_PER_DAY}, peak {PEAK_RPS} req/s, "
          f"interactive p95 budget {P95_BUDGET_MS} ms")
    assert DIRECTED_PAIRS == 11500 and PEAK_RPS == 35000

    print("\n== Language detection ==")
    cases = [("Thank you, the meeting is tomorrow", None),
             ("Gracias, la reunion es manana", None),
             ("Merci, la reunion est demain", None),
             ("Der Termin ist morgen, danke", None)]
    detected = []
    for text, hint in cases:
        lang, conf = detect_language(text, hint)
        detected.append(lang)
        print(f"  {text[:34]:34} -> {lang} confidence {conf}")
    assert detected == ["en", "es", "fr", "de"], detected

    print("\n== Protected segmentation: names, numbers, negation, markup ==")
    r = t.translate("Dr Lee, do not take 20 mg. <b>Take</b> the dose twice daily",
                    "es", src="en", names=("Dr Lee",),
                    terminology={"dose": "dose"})
    print(f"  protected spans {r['protected_spans']}, result: {r['text']}")
    assert r["protected_spans"] >= 4 and "20 mg" in r["text"] and "Dr Lee" in r["text"]

    print("\n== Routing by pair, domain and risk ==")
    for src, dst, dom in [("en", "es", "general"), ("en", "pt", "general"),
                          ("en", "sw", "general"), ("en", "es", "medical")]:
        d = route(src, dst, dom)
        print(f"  {d['pair']} domain {dom}: tier {d['tier']}, gate {d['gate']}")
    assert route("en", "es")["tier"] == "small"
    assert route("en", "sw")["tier"] == "large"
    assert route("en", "es", "medical")["tier"] == "verified"

    print("\n== Segment cache: repeated phrases never reach a model ==")
    t2 = Translator()
    phrases = ["Hello", "Thank you", "Hello", "The meeting is tomorrow",
               "Thank you", "Hello", "Thank you"]
    for p in phrases:
        t2.translate(p, "es", src="en")
    total = t2.cache.hits + t2.cache.misses
    print(f"  segments {total}, cache hits {t2.cache.hits}, "
          f"misses {t2.cache.misses}, model calls {t2.model_calls}, "
          f"hit rate {round(100 * t2.cache.hits / total, 1)} percent")
    assert t2.cache.hits == 4 and t2.model_calls == 3

    print("\n== Batching by pair, tier and deadline ==")
    reqs = []
    for i in range(20):
        reqs.append({"pair": "en-es", "tier": "small", "deadline_ms": 40})
    for i in range(9):
        reqs.append({"pair": "en-sw", "tier": "large", "deadline_ms": 180})
    for i in range(5):
        reqs.append({"pair": "en-es", "tier": "small", "deadline_ms": 190})
    batches = make_batches(reqs)
    for b in batches:
        print(f"  batch {b['key']} size {b['size']}")
    print(f"  requests 34, batches {len(batches)}")
    assert len(batches) == 6 and sum(b["size"] for b in batches) == 34

    print("\n== Latency budget for interactive text ==")
    budget = {"detect": 8, "protect": 4, "cache_lookup": 2, "model": 118,
              "restore": 3, "network": 40}
    total_ms = sum(budget.values())
    for k, v in budget.items():
        print(f"  {k}: {v} ms")
    print(f"  total {total_ms} ms, budget {P95_BUDGET_MS} ms, "
          f"headroom {P95_BUDGET_MS - total_ms} ms")
    assert total_ms == 175 and total_ms < P95_BUDGET_MS

    print("\n== Streaming conversation: partials, interruption, code switch ==")
    events = stream_conversation([
        {"id": 1, "chunks": ["Hello", "Hello, the meeting", "Hello, the meeting is"],
         "final": "Hello, the meeting is tomorrow"},
        {"id": 2, "chunks": ["Wait", "Wait, no"], "interrupt_at": 1,
         "final": "discarded"},
        {"id": 3, "chunks": ["Gracias"], "final": "Gracias"}])
    for e in events:
        print(f"  turn {e['turn']} {e['event']}: {e.get('text', e.get('discarded_partials', ''))}")
    switched = detect_code_switch("Thank you, gracias por todo, the meeting is tomorrow")
    print(f"  code switch detected in one turn: {switched}")
    finals = [e for e in events if e["event"] == "final"]
    interrupts = [e for e in events if e["event"] == "interrupted"]
    assert len(finals) == 2 and len(interrupts) == 1
    assert interrupts[0]["discarded_partials"] == 1 and "es" in switched

    print("\n== Document path: layout order preserved ==")
    blocks = [{"id": 1, "kind": "heading", "text": "Hello"},
              {"id": 2, "kind": "paragraph", "text": "Thank you"},
              {"id": 3, "kind": "table_cell", "text": "The meeting is tomorrow"},
              {"id": 4, "kind": "paragraph", "text": "Hello"}]
    doc = translate_document(blocks, Translator(), "es")
    for b in doc:
        print(f"  block {b['id']} {b['kind']}: {b['text']}")
    assert [b["id"] for b in doc] == [1, 2, 3, 4]

    print("\n== Per pair quality gates ==")
    gates = [quality_gate("en-es", CANARY["en-es"], 4.6, "high"),
             quality_gate("en-sw", CANARY["en-sw"], 3.4, "low"),
             quality_gate("en-yo", CANARY["en-yo"], 3.1, "low")]
    for g in gates:
        print(f"  {g['pair']} auto {g['auto']} human {g['human']} "
              f"threshold {g['threshold']} passed {g['passed']} -> {g['action']}")
    assert gates[0]["passed"] and not gates[1]["passed"] and not gates[2]["passed"]

    print("\n== Corrupt model: canary falls, versioned rollback ==")
    reg = dict(MODEL_VERSIONS)
    previous = dict(reg)
    reg["small"] = "small-v15"
    verdict = check_model("small", reg["small"], canary_score=0.61)
    print(f"  new version {reg['small']} canary 0.61 -> {verdict['action']}")
    if verdict["action"] == "rollback":
        reg["small"] = previous["small"]
    print(f"  small tier now on {reg['small']}")
    assert reg["small"] == "small-v14"

    print("\n== Degradation order, stated before it is needed ==")
    for step in DEGRADATION_ORDER:
        print(f"  {step}")
    print("  documents queued, conversation context shortened, low risk text")
    print("  moved to the small tier, high consequence text still refused")

    print("\n== High consequence content: refused when unverified ==")
    bad = t.translate("Take 20 mg twice daily", "es", src="en", domain="medical")
    good = t.translate("Take 20 mg twice daily", "es", src="en",
                       domain="medical", verified=True)
    print(f"  unverified medical: {bad['status']}")
    print(f"  verified medical: {good['status']}, text: {good['text']}")
    assert bad["status"] == "refused_unverified" and good["status"] == "ok"

    print("\nALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
