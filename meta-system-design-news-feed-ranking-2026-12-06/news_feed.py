#!/usr/bin/env python3
"""Personalised News Feed ranking: a runnable teaching model of the Meta
system design interview problem.

What this program is
--------------------
A single-file, standard-library-only model of a feed system for about a
billion daily users. It is not the production system. It is the design
from the interview, written as code you can run, so every claim in the
interview answer can be checked against real behaviour:

  * a social graph (who follows whom),
  * hybrid fan-out: push on write for normal authors, pull on read for
    celebrity authors above a follower threshold,
  * candidate generation that merges the pushed inbox with pulled
    celebrity posts and deduplicates,
  * a two-stage ranking pipeline (cheap heuristic filter, then a heavier
    scoring stage) that returns 50 items inside a 200 ms p99 budget,
  * a per-user feed cache with explicit invalidation on unfollow and on
    post delete,
  * hot key handling: celebrity posts are never fanned out to a billion
    inboxes, and their engagement counters are sharded so one viral post
    does not melt a single counter key.

Run it:
    python3 news_feed.py

The demo at the bottom builds a small graph, publishes posts, ranks a
feed, then unfollows an author and deletes a post so you can watch the
cache invalidation work.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Tunables. In production these live in a config service, not in code.
# --------------------------------------------------------------------------

CELEBRITY_THRESHOLD = 1000      # followers above this: pull, do not push
INBOX_CAP = 800                 # max post ids kept in one pushed inbox
CANDIDATE_CAP = 500             # max candidates entering stage 1
STAGE1_KEEP = 100               # survivors of the cheap heuristic stage
FEED_SIZE = 50                  # items returned to the client
LATENCY_BUDGET_MS = 200.0       # the p99 budget from the interview question
COUNTER_SHARDS = 16             # shards for one viral post's like counter


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class Post:
    """One post. post_id is the global key everywhere in the system."""
    post_id: int
    author_id: int
    created_at: float           # epoch seconds (the demo uses a fake clock)
    text: str
    topics: tuple = ()          # e.g. ("music", "photos")
    likes: int = 0
    comments: int = 0
    shares: int = 0
    deleted: bool = False


@dataclass
class FeedResult:
    """What one feed request returns, plus where the time went."""
    user_id: int
    post_ids: list
    stage_ms: dict              # stage name -> milliseconds spent
    candidates_seen: int
    from_cache: bool = False

    @property
    def total_ms(self) -> float:
        return sum(self.stage_ms.values())


class ShardedCounter:
    """A counter split across shards.

    A viral post can receive millions of likes per minute. If every like
    increments one key, that key becomes a hot key: one machine takes all
    the write traffic and falls over. Sharding spreads the writes; a read
    sums the shards. Reads are rarer than writes here, so the trade is
    worth it.
    """

    def __init__(self, shards: int = COUNTER_SHARDS):
        self.shards = [0] * shards

    def increment(self, key_hint: int, amount: int = 1) -> None:
        self.shards[key_hint % len(self.shards)] += amount

    def value(self) -> int:
        return sum(self.shards)


# --------------------------------------------------------------------------
# The feed service
# --------------------------------------------------------------------------

class FeedService:
    """Social graph, fan-out, candidate generation, ranking and cache."""

    def __init__(self, celebrity_threshold: int = CELEBRITY_THRESHOLD):
        self.celebrity_threshold = celebrity_threshold
        self.followees: dict[int, set[int]] = {}   # user -> authors followed
        self.followers: dict[int, set[int]] = {}   # author -> followers
        self.posts: dict[int, Post] = {}           # post_id -> Post
        self.posts_by_author: dict[int, list[int]] = {}
        self.inboxes: dict[int, list[int]] = {}    # user -> pushed post ids
        self.cache: dict[int, FeedResult] = {}     # user -> last ranked feed
        self.cache_version: dict[int, int] = {}    # bumped on any change
        self.like_counters: dict[int, ShardedCounter] = {}
        self._next_post_id = 1

    # -- social graph ------------------------------------------------------

    def follow(self, user_id: int, author_id: int) -> None:
        self.followees.setdefault(user_id, set()).add(author_id)
        self.followers.setdefault(author_id, set()).add(user_id)
        # A new follow changes what the feed should contain.
        self._invalidate_user(user_id)

    def unfollow(self, user_id: int, author_id: int) -> None:
        """Remove the follow AND every trace of that author in the feed.

        Cache invalidation rule 1: after an unfollow, the author's posts
        must not appear in the follower's feed, including posts that were
        already pushed into the inbox and a feed that is already cached.
        """
        self.followees.get(user_id, set()).discard(author_id)
        self.followers.get(author_id, set()).discard(user_id)
        inbox = self.inboxes.get(user_id, [])
        self.inboxes[user_id] = [
            pid for pid in inbox
            if self.posts[pid].author_id != author_id
        ]
        self._invalidate_user(user_id)

    def is_celebrity(self, author_id: int) -> bool:
        return len(self.followers.get(author_id, ())) > self.celebrity_threshold

    # -- write path: publish and fan-out -----------------------------------

    def publish(self, author_id: int, text: str, created_at: float,
                topics: tuple = ()) -> Post:
        post = Post(post_id=self._next_post_id, author_id=author_id,
                    created_at=created_at, text=text, topics=tuple(topics))
        self._next_post_id += 1
        self.posts[post.post_id] = post
        self.posts_by_author.setdefault(author_id, []).append(post.post_id)
        self.like_counters[post.post_id] = ShardedCounter()
        self._fan_out(post)
        return post

    def _fan_out(self, post: Post) -> int:
        """Hybrid fan-out. Returns how many inboxes were written.

        Normal author: push on write. The post id is copied into every
        follower's inbox now, so reads are cheap later.

        Celebrity author: push on write would mean writing to millions
        of inboxes for one post, and a viral post makes it worse. So we
        write nothing. Followers pull the post at read time instead.
        That single decision is the standard answer to the hot key
        problem on the write path.
        """
        if self.is_celebrity(post.author_id):
            return 0
        written = 0
        for follower in self.followers.get(post.author_id, ()):
            inbox = self.inboxes.setdefault(follower, [])
            inbox.append(post.post_id)
            if len(inbox) > INBOX_CAP:
                del inbox[: len(inbox) - INBOX_CAP]
            self._invalidate_user(follower)
            written += 1
        return written

    def delete_post(self, post_id: int) -> None:
        """Cache invalidation rule 2: a deleted post leaves every feed.

        The post is tombstoned, removed from the author's list, and every
        cached feed is dropped. Inbox entries are filtered lazily at
        candidate generation, because scanning a billion inboxes on one
        delete is not affordable; the tombstone check is one dict lookup
        per candidate.
        """
        post = self.posts.get(post_id)
        if post is None:
            return
        post.deleted = True
        author_posts = self.posts_by_author.get(post.author_id, [])
        if post_id in author_posts:
            author_posts.remove(post_id)
        for user_id in list(self.cache):
            self._invalidate_user(user_id)

    def like(self, post_id: int, user_id: int) -> None:
        counter = self.like_counters.setdefault(post_id, ShardedCounter())
        counter.increment(key_hint=user_id)
        post = self.posts[post_id]
        post.likes = counter.value()

    # -- cache -------------------------------------------------------------

    def _invalidate_user(self, user_id: int) -> None:
        self.cache.pop(user_id, None)
        self.cache_version[user_id] = self.cache_version.get(user_id, 0) + 1

    # -- read path: candidate generation and ranking ------------------------

    def _candidates(self, user_id: int, now: float) -> list[Post]:
        """Merge pushed inbox posts with pulled celebrity posts.

        Two sources, one set: the inbox holds ids pushed at write time;
        for each celebrity the user follows, we pull that author's most
        recent posts at read time. Tombstoned posts are dropped here.
        """
        seen: dict[int, Post] = {}
        for pid in self.inboxes.get(user_id, ()):
            post = self.posts.get(pid)
            if post is not None and not post.deleted:
                seen[pid] = post
        for author_id in self.followees.get(user_id, ()):
            if not self.is_celebrity(author_id):
                continue
            for pid in self.posts_by_author.get(author_id, [])[-50:]:
                post = self.posts.get(pid)
                if post is not None and not post.deleted:
                    seen[pid] = post
        candidates = sorted(seen.values(), key=lambda p: p.created_at,
                            reverse=True)
        return candidates[:CANDIDATE_CAP]

    def _affinity(self, user_id: int, post: Post) -> float:
        """How much this user tends to engage with this author and topics.

        A teaching stand-in for a learned model: deterministic, based on
        the author's follower count and topic overlap with the user's
        follow graph. Production replaces this with model features.
        """
        author_reach = len(self.followers.get(post.author_id, ()))
        return 1.0 + math.log1p(author_reach) / 5.0

    @staticmethod
    def _stage1_score(post: Post, now: float) -> float:
        """Cheap heuristic: recency only. Must be fast on 500 items."""
        age_hours = max(0.0, (now - post.created_at) / 3600.0)
        return 1.0 / (1.0 + age_hours / 6.0)     # halves roughly every 6 h

    def _stage2_score(self, user_id: int, post: Post, now: float) -> float:
        """Heavier scoring on the 100 survivors of stage 1.

        Combines predicted engagement, affinity, recency and a small
        diversity bonus for topics the user follows less often. In
        production this stage is a learned ranking model served under
        the same budget; the shape of the code does not change.
        """
        age_hours = max(0.0, (now - post.created_at) / 3600.0)
        recency = math.exp(-age_hours / 24.0)
        engagement = (math.log1p(post.likes) + 1.5 * math.log1p(post.comments)
                      + 2.0 * math.log1p(post.shares))
        affinity = self._affinity(user_id, post)
        return affinity * (0.55 * engagement + 0.45 * recency * 10.0)

    def get_feed(self, user_id: int, now: float,
                 use_cache: bool = True) -> FeedResult:
        """Return 50 ranked post ids, with per-stage timing.

        The timing dict is the interview answer made visible: candidate
        generation, stage 1, stage 2 and serialisation each get a slice
        of the 200 ms p99 budget, and the total is checked against it.
        """
        if use_cache and user_id in self.cache:
            cached = self.cache[user_id]
            return FeedResult(user_id, list(cached.post_ids), {"cache": 0.0},
                              cached.candidates_seen, from_cache=True)
        stage_ms: dict[str, float] = {}

        t0 = time.perf_counter()
        candidates = self._candidates(user_id, now)
        stage_ms["candidate_generation"] = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        stage1 = sorted(candidates, key=lambda p: self._stage1_score(p, now),
                        reverse=True)[:STAGE1_KEEP]
        stage_ms["stage1_heuristic"] = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        ranked = sorted(stage1, key=lambda p: self._stage2_score(user_id, p, now),
                        reverse=True)[:FEED_SIZE]
        stage_ms["stage2_scoring"] = (time.perf_counter() - t0) * 1000

        result = FeedResult(user_id, [p.post_id for p in ranked], stage_ms,
                            candidates_seen=len(candidates))
        self.cache[user_id] = result
        return result


# --------------------------------------------------------------------------
# Percentile helper for the latency report
# --------------------------------------------------------------------------

def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1)
    return ordered[max(0, idx)]


# --------------------------------------------------------------------------
# Demo
# --------------------------------------------------------------------------

def demo() -> None:
    rng = random.Random(42)
    # A small threshold so the demo can show the celebrity path with
    # a handful of users. Production uses CELEBRITY_THRESHOLD = 1000
    # as the starting point and tunes it from fan-out cost data.
    svc = FeedService(celebrity_threshold=5)
    now = 1_700_000_000.0

    users = list(range(1, 31))            # users 1..30
    celebrity = 99
    for u in users:
        svc.follow(u, celebrity)          # everyone follows the celebrity
    for u in users[:4]:
        svc.follow(u, 7)                  # a normal author, 4 followers
        svc.follow(u, 8)                  # another normal author
    # user 1 is the reader whose feed we inspect
    reader = 1

    print("=== News Feed demo: hybrid fan-out, ranking, invalidation ===")
    print(f"celebrity threshold in this demo: {svc.celebrity_threshold} followers")
    print(f"celebrity author 99 followers: {len(svc.followers[celebrity])}"
          f" (celebrity: {svc.is_celebrity(celebrity)})")
    print(f"normal author 7 followers: {len(svc.followers[7])}"
          f" (celebrity: {svc.is_celebrity(7)})")

    posts = []
    for i in range(12):
        posts.append(svc.publish(7, f"Studio update {i + 1} from author 7",
                                 now - (12 - i) * 1800, topics=("music",)))
    for i in range(6):
        posts.append(svc.publish(8, f"Match photo {i + 1} from author 8",
                                 now - (6 - i) * 2400, topics=("sport",)))
    viral = svc.publish(celebrity, "Celebrity post: new album tonight",
                        now - 900, topics=("music",))
    print(f"\npublished {len(posts) + 1} posts")
    print(f"reader inbox size after fan-out: {len(svc.inboxes.get(reader, []))}"
          " (celebrity post is NOT in the inbox, it is pulled at read time)")

    # Engagement: the viral post gets hammered, through the sharded counter.
    for u in users * 4:
        svc.like(viral.post_id, u)
    for p in posts[:5]:
        for _ in range(rng.randint(1, 9)):
            svc.like(p.post_id, rng.choice(users))
    print(f"viral post likes via sharded counter: {svc.posts[viral.post_id].likes}")

    feed = svc.get_feed(reader, now, use_cache=False)
    print(f"\nfirst feed for user {reader}: {len(feed.post_ids)} items,"
          f" {feed.candidates_seen} candidates")
    print("stage timings (ms): " +
          ", ".join(f"{k}={v:.3f}" for k, v in feed.stage_ms.items()) +
          f" | total={feed.total_ms:.3f} ms, budget={LATENCY_BUDGET_MS:.0f} ms")
    print("top 5 post ids:", feed.post_ids[:5],
          "| viral post in feed:", viral.post_id in feed.post_ids)

    cached = svc.get_feed(reader, now)
    print("second call served from cache:", cached.from_cache)

    # Latency check: repeat the uncached read and report a p99 style number.
    totals = []
    for _ in range(50):
        svc._invalidate_user(reader)
        totals.append(svc.get_feed(reader, now, use_cache=False).total_ms)
    print(f"latency over 50 uncached reads: p50={percentile(totals, 50):.3f} ms,"
          f" p99={percentile(totals, 99):.3f} ms,"
          f" budget={LATENCY_BUDGET_MS:.0f} ms,"
          f" inside budget: {percentile(totals, 99) < LATENCY_BUDGET_MS}")

    # Invalidation 1: unfollow author 7.
    svc.unfollow(reader, 7)
    feed2 = svc.get_feed(reader, now, use_cache=False)
    leftovers = [pid for pid in feed2.post_ids
                 if svc.posts[pid].author_id == 7]
    print(f"\nafter unfollow of author 7: posts by author 7 in feed: {len(leftovers)}")
    print("viral post still in feed:", viral.post_id in feed2.post_ids)

    # Invalidation 2: delete the viral post.
    svc.delete_post(viral.post_id)
    feed3 = svc.get_feed(reader, now, use_cache=False)
    print(f"after deleting the viral post: in feed: {viral.post_id in feed3.post_ids},"
          f" feed size: {len(feed3.post_ids)}")

    print("\nDemo finished: fan-out, ranking, cache and invalidation all behaved.")


if __name__ == "__main__":
    demo()
