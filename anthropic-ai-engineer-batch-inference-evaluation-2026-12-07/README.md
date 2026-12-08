# Anthropic AI Engineer Interview: Batch Inference and Evaluation Platform (2026-12-07)

A reported, representative Anthropic AI Engineer interview question, solved in full as a teaching mini ebook. Not a leaked or exact confidential question.

The question: design a production batch inference and evaluation platform that runs hundreds of model variants against the same benchmark and safety suites: batch inference onto GPU pools, schedule and prioritise jobs, aggregate results so variants are compared on identical data, recover from failed or partial runs, and block a variant that regresses on safety evaluations from moving forward.

## Contents

- `interview-anthropic-ai-engineer-batch-inference-2026-12-07.pdf`: the mini ebook. Six phase architecture with a colour per phase, step by step teaching, the data model, the code explained twice, a worked example, follow-up questions, common mistakes, a scoring rubric and a production checklist.
- `batch_eval.py`: the complete runnable program. Standard library only. Priority scheduling with aging, a GPU pool with memory fit checks, deterministic batch inference, SHA-256 suite fingerprinting, checkpoint and resume for failed jobs, and a safety gate with a per category floor and drop tolerance.

## Run the code

```bash
python3 batch_eval.py
```

The demo builds three suites and four variants, schedules twelve jobs by priority, kills one worker mid run, resumes from checkpoints, aggregates a comparison table, and applies the safety gate: the strong candidate is allowed, the risky variant is blocked with written reasons.

## Sources

- Aced, Anthropic Interview Questions, Process and Experiences: https://www.aced.io/companies/anthropic
- Codemia, Anthropic Interview Process for Software Engineers: http://codemia.io/guides/anthropic-software-engineer
- TrueInterview, Anthropic AI Engineer Interview Process: https://trueinterview.io/study/anthropic-ai-engineer-interview-process

By Mauro Tommasi, Senior AI and Cloud Engineer. Follow along on LinkedIn: linkedin.com/in/maurotommasi
