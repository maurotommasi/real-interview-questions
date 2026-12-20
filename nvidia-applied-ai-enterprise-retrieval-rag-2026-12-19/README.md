# NVIDIA Applied AI Engineer: Enterprise Retrieval System

Reported, representative interview question (not leaked): design a production grade retrieval system for an enterprise customer that answers support and engineering questions from millions of internal documents with sub second retrieval latency, with grounding and hallucination prevention, chunking and metadata so product, version and freshness are never mixed, HNSW against IVF tuning for recall against latency, dense plus keyword hybrid retrieval with reranking, per user access control at retrieval time, context management, evaluation that separates retrieval quality from generation quality, and a clear rule for refusing instead of guessing.

## Code

`enterprise_retrieval.py` is pure Python standard library. Run it:

```
python3 enterprise_retrieval.py
```

It chunks documents with metadata, filters by access groups at retrieval time, scores with a hybrid dense (tf-idf cosine) plus keyword method, reranks, answers only from retrieved text above a support threshold, refuses otherwise, and evaluates retrieval (recall at 3, MRR) separately from generation (grounded rate). Expected output is in `expected_output.txt`. The program ends with ALL TESTS PASSED.

The full mini ebook PDF for this piece is `interview-nvidia-applied-ai-enterprise-retrieval-rag-2026-12-19.pdf` in this folder.
