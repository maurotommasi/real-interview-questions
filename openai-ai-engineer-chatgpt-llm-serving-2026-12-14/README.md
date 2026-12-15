# OpenAI AI Engineer Interview: Design ChatGPT, LLM Serving at Scale

Reported, representative system design question (not leaked or exact): design ChatGPT as a conversational LLM serving platform at scale, with tiered GPU capacity, continuous batching, a KV cache budget, SSE streaming with cancellation and resume, per-model latency-profile autoscaling, and model rollout pinning in-flight conversations.

- `chatgpt_llm_serving.py` - complete runnable model, pure Python standard library, eight self-tests, ends with ALL TESTS PASSED.
- `expected_output.txt` - deterministic expected output.
- `interview-openai-ai-engineer-chatgpt-llm-serving-2026-12-14.pdf` - the mini ebook (added via web upload).

Run: `python3 chatgpt_llm_serving.py`

By Mauro Tommasi, Senior AI and Cloud Engineer. Follow along on LinkedIn: linkedin.com/in/maurotommasi
