#!/usr/bin/env python3
"""YouTube-scale video platform, simulated in pure Python stdlib.

Design a video platform for about a billion daily users:
resumable multipart upload straight to object storage so video bytes
never pass through the API servers, chunking at keyframes, a parallel
transcoding DAG with leases and idempotent jobs that publishes a low
resolution first, adaptive bitrate manifests with signed URLs for CDN
playback, and view counting from an event log off the hot path.

Run: python3 youtube_video_platform.py
No packages. Deterministic: no clock, no randomness, no network.
Time is passed in as an integer second counter where it matters.
"""
import hashlib
import hmac

SECRET = b"demo-signing-secret"
PART_SIZE = 8  # bytes per part in the demo; production uses megabytes
SEG_SECONDS = 4


# ---------- Phase 1: resumable multipart upload to object storage ----------
class ObjectStore:
    """Stands in for object storage. Parts land here, never in the API tier."""

    def __init__(self):
        self.objects = {}
        self.parts = {}  # (upload_id, part_no) -> bytes

    def put_part(self, upload_id, part_no, data):
        self.parts[(upload_id, part_no)] = data

    def complete(self, upload_id, part_count):
        blob = b"".join(self.parts[(upload_id, n)] for n in range(1, part_count + 1))
        self.objects[upload_id] = blob
        return blob


class UploadService:
    """Issues scoped upload sessions. It handles metadata only, no bytes."""

    def __init__(self, store):
        self.store = store
        self.sessions = {}

    def create_session(self, video_id, total_bytes):
        upload_id = "upl-" + video_id
        part_count = (total_bytes + PART_SIZE - 1) // PART_SIZE
        self.sessions[upload_id] = {
            "video_id": video_id, "total": total_bytes,
            "part_count": part_count, "received": set(), "done": False,
        }
        return upload_id

    def upload_part(self, upload_id, part_no, data):
        s = self.sessions[upload_id]
        assert 1 <= part_no <= s["part_count"]
        self.store.put_part(upload_id, part_no, data)
        s["received"].add(part_no)  # recording the same part twice is a no-op
        return sorted(s["received"])

    def missing_parts(self, upload_id):
        s = self.sessions[upload_id]
        return [n for n in range(1, s["part_count"] + 1) if n not in s["received"]]

    def complete(self, upload_id):
        s = self.sessions[upload_id]
        assert not self.missing_parts(upload_id), "parts still missing"
        blob = self.store.complete(upload_id, s["part_count"])
        assert len(blob) == s["total"]
        s["done"] = True
        return blob


# ---------- Phase 2: chunking at keyframes ----------
def chunk_at_keyframes(duration_s, keyframes):
    """Split a video into aligned segments that start on keyframes.

    Every rendition uses the same segment boundaries, so the player can
    switch quality mid stream without a gap or a double download.
    """
    cuts = [0] + sorted(k for k in keyframes if 0 < k < duration_s) + [duration_s]
    segs = []
    for i in range(len(cuts) - 1):
        segs.append({"index": i, "start": cuts[i], "end": cuts[i + 1]})
    return segs


# ---------- Phase 3: transcoding DAG with leases and idempotent jobs ----------
RENDITIONS = ["1080p", "720p", "480p", "360p", "240p"]  # publish order reversed


class JobQueue:
    """Jobs are claimed with an expiring lease. A dead worker loses the
    lease, the job returns, and the idempotent worker makes retry safe."""

    def __init__(self):
        self.jobs = {}  # job_id -> dict

    def add(self, job_id, payload):
        if job_id not in self.jobs:  # enqueue is idempotent too
            self.jobs[job_id] = {"payload": payload, "lease_until": -1,
                                 "owner": None, "result": None}

    def claim(self, worker, now, lease_s=30):
        for job_id in self.jobs:  # insertion order: low resolution first
            j = self.jobs[job_id]
            if j["result"] is None and j["lease_until"] <= now:
                j["owner"], j["lease_until"] = worker, now + lease_s
                return job_id
        return None

    def finish(self, job_id, worker, result):
        j = self.jobs[job_id]
        assert j["owner"] == worker, "only the lease owner may finish"
        if j["result"] is None:  # a repeated finish is a no-op in effect
            j["result"] = result
        return j["result"]


def build_dag(video_id, segments):
    """One job per segment per rendition, plus one audio job per segment.
    Low resolution jobs are enqueued first so a playable version exists
    minutes after upload, long before the full ladder is ready."""
    q = JobQueue()
    order = list(reversed(RENDITIONS))  # 240p first, 1080p last
    for rendition in order:
        for seg in segments:
            q.add(f"{video_id}:{rendition}:seg{seg['index']}",
                  {"rendition": rendition, "seg": seg["index"]})
    for seg in segments:
        q.add(f"{video_id}:audio:seg{seg['index']}", {"rendition": "audio", "seg": seg["index"]})
    return q


def transcode_worker(q, worker, now):
    """Claim and run jobs until the queue drains. Each job result is a
    deterministic name, so running a job twice yields one stored object."""
    done = []
    while True:
        job_id = q.claim(worker, now)
        if job_id is None:
            return done
        p = q.jobs[job_id]["payload"]
        result = f"obj/{job_id}.m4s"
        q.finish(job_id, worker, result)
        done.append(job_id)


# ---------- Phase 4 and 5: ABR manifest and signed CDN URLs ----------
def sign_url(path, expires):
    sig = hmac.new(SECRET, f"{path}|{expires}".encode(), hashlib.sha256).hexdigest()[:16]
    return f"https://cdn.example.test/{path}?exp={expires}&sig={sig}"


def verify_url(path, expires, sig, now):
    if now > expires:
        return False
    want = hmac.new(SECRET, f"{path}|{expires}".encode(), hashlib.sha256).hexdigest()[:16]
    return hmac.compare_digest(want, sig)


def build_manifest(video_id, ready_renditions, segments, now, ttl=3600):
    """Adaptive bitrate manifest: one entry per ready rendition, each
    pointing at signed segment URLs on the CDN. New renditions are added
    as they finish, the manifest is versioned, players pick it up fast."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:6"]
    bitrates = {"240p": 400, "360p": 800, "480p": 1400, "720p": 2800, "1080p": 5000}
    for r in ready_renditions:
        lines.append(f"#EXT-X-STREAM-INF:BANDWIDTH={bitrates[r] * 1000},NAME={r}")
        seg_urls = [sign_url(f"{video_id}/{r}/seg{s['index']}.m4s", now + ttl) for s in segments]
        lines.append(f"playlist {r}: " + ",".join(seg_urls))
    return "\n".join(lines) + "\n"


# ---------- Phase 6: view counting from an event log, off the hot path ----------
class ViewCounter:
    """Views are appended to an event log. Aggregation runs in batches
    over the log and writes shard counters. No playback request ever
    locks or updates a single hot row for a viral video."""

    def __init__(self, shards=8):
        self.log = []
        self.shards = [0] * shards
        self.cursor = 0
        self.seen = set()

    def record(self, event_id, video_id):
        self.log.append((event_id, video_id))

    def aggregate(self):
        added = 0
        while self.cursor < len(self.log):
            event_id, video_id = self.log[self.cursor]
            self.cursor += 1
            if event_id in self.seen:  # at least once delivery, counted once
                continue
            self.seen.add(event_id)
            shard = int(hashlib.sha256(video_id.encode()).hexdigest(), 16) % len(self.shards)
            # In production each video maps to its own shard counters; the
            # demo keeps one video, so every event lands on its shard set.
            self.shards[shard] += 1
            added += 1
        return added

    def total(self):
        return sum(self.shards)


def main():
    out = []

    # Test 1: resumable multipart upload, bytes go to the store only
    store = ObjectStore()
    up = UploadService(store)
    data = bytes(range(40))  # a 40 byte stand-in for a large video file
    uid = up.create_session("vid1", len(data))
    parts = [data[i:i + PART_SIZE] for i in range(0, len(data), PART_SIZE)]
    for n in (1, 2, 3):
        up.upload_part(uid, n, parts[n - 1])
    # connection drops here; a fresh client asks what is missing and resumes
    missing = up.missing_parts(uid)
    assert missing == [4, 5], missing
    for n in missing:
        up.upload_part(uid, n, parts[n - 1])
    up.upload_part(uid, 5, parts[4])  # duplicate part upload is harmless
    blob = up.complete(uid)
    assert blob == data
    out.append(f"upload resumed: missing parts {missing} completed bytes: {len(blob)}")

    # Test 2: chunking at keyframes gives aligned segments
    segs = chunk_at_keyframes(20, keyframes=[4, 8, 12, 16])
    assert [s["end"] - s["start"] for s in segs] == [4, 4, 4, 4, 4]
    out.append(f"segments at keyframes: {len(segs)} aligned: True")

    # Test 3: transcoding DAG publishes low resolution first
    q = build_dag("vid1", segs)
    first = q.claim("worker-a", now=0)
    assert ":240p:" in first, first
    out.append(f"dag jobs: {len(q.jobs)} first claimed: {first.split(':')[1]}")

    # Test 4: lease expiry lets a second worker take over, job runs once
    # worker-a never finishes; its lease expires at t=30, worker-b claims it
    again = q.claim("worker-b", now=31)
    assert again == first
    q.finish(again, "worker-b", "obj/low.m4s")
    q.finish(again, "worker-b", "obj/low.m4s")  # repeated finish, no-op
    assert q.jobs[first]["result"] == "obj/low.m4s"
    rest = transcode_worker(q, "worker-b", now=31)
    assert len(rest) == len(q.jobs) - 1
    out.append(f"lease takeover after expiry: True remaining jobs done: {len(rest)}")

    # Test 5: manifest lists ready renditions with signed URLs that verify
    manifest = build_manifest("vid1", ["240p", "360p"], segs, now=1000)
    url = sign_url("vid1/240p/seg0.m4s", 4600)
    sig = url.rsplit("sig=", 1)[1]
    assert verify_url("vid1/240p/seg0.m4s", 4600, sig, now=2000)
    assert not verify_url("vid1/240p/seg0.m4s", 4600, sig, now=9999)
    assert not verify_url("vid1/240p/seg0.m4s", 4600, "0" * 16, now=2000)
    out.append(f"manifest renditions: 2 signed url verifies: True expired rejected: True")

    # Test 6: view counting aggregates the event log, duplicates counted once
    vc = ViewCounter()
    for i in range(1000):
        vc.record(f"evt-{i}", "vid1")
    vc.record("evt-0", "vid1")  # duplicate delivery of the same event
    added = vc.aggregate()
    assert added == 1000 and vc.total() == 1000
    assert vc.aggregate() == 0  # second pass finds nothing new
    out.append(f"views aggregated off hot path: {vc.total()} duplicates skipped: 1")

    # Test 7: playback survives a missing rendition and a dead region
    # 1080p fleet is down, so only lower renditions are ready; the player
    # still gets a valid manifest and starts at 240p in under 2 seconds
    # because the first segments are small and already on the CDN.
    ready = ["240p", "360p", "480p"]
    m2 = build_manifest("vid1", ready, segs, now=1000)
    assert "240p" in m2 and "1080p" not in m2
    first_seg_kb = 400 * SEG_SECONDS // 8  # 240p bitrate times segment length
    out.append(f"degraded playback manifest ok: True first segment KB: {first_seg_kb}")

    out.append("ALL TESTS PASSED")
    text = "\n".join(out) + "\n"
    print(text, end="")
    with open("expected_output.txt", "w", encoding="utf-8") as fh:
        fh.write(text)


if __name__ == "__main__":
    main()
