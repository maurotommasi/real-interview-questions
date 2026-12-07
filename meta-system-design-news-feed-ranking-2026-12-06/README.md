# Meta System Design Interview: News Feed Ranking (2026-12-06)

A reported, representative Meta system design interview question, solved in full as a teaching mini ebook. Not a leaked or exact confidential question.

The question: design a personalised News Feed ranking system for about a billion daily users. Candidate generation from the social graph, a multi-stage ranking pipeline returning 50 items inside a 200 ms p99 budget, hybrid fan-out that survives a celebrity post going viral (hot key problem), and cache invalidation on unfollow and post delete.

## Contents

- `interview-meta-system-design-news-feed-2026-12-06.pdf`: the mini ebook. Six phase architecture with a colour per phase, step by step teaching, the data model, the code explained twice, a worked example, follow-up questions, common mistakes, a scoring rubric and a production checklist.
- `news_feed.py`: the complete runnable program. Standard library only.

## Run the code

```bash
python3 news_feed.py
```

The demo builds a small social graph with one celebrity author, publishes posts, ranks a feed with per-stage timings, then unfollows an author and deletes the viral post so you can watch cache invalidation work.

## Sources

- Coding Interview, Meta System Design Interview Questions: https://www.codinginterview.com/guide/meta-system-design-interview-questions/
- Screna AI, Meta Interview Questions: https://www.screna.ai/interview-questions/meta/page/30
- AlgoMaster, Design Personalized News Feed: https://algomaster.io/learn/ml-system-design/design-personalized-news-feed

By Mauro Tommasi, Senior AI and Cloud Engineer. Follow along on LinkedIn: linkedin.com/in/maurotommasi
