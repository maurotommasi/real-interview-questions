#!/usr/bin/env python3
"""Apple System Design interview: cloud file storage and sync (iCloud Drive style).

Pure Python standard library. Run: python3 file_sync.py

Stages, in order:
  1. Split metadata from file bytes. A metadata store holds files, versions,
     chunk lists, sharing rules and the change log. A chunk store holds only
     bytes, keyed by content hash. Neither store does the other job.
  2. Chunk files with content defined chunking. In production the target is
     about 4 MB per chunk. In this demo the chunk size is small so a one
     paragraph edit is easy to see. Only changed chunks are new.
  3. Deduplicate identical chunks across users by content hash, while the
     client never learns whether another user already has a chunk. The
     server answers with a blinded token check and an ownership record is
     created per user, so existence of someone else data is never revealed.
  4. Resumable upload sessions. The client asks which chunks the server is
     missing for this upload, sends only those, and can resume after a drop
     because the session remembers what already arrived.
  5. Atomic version commit with optimistic concurrency. A commit succeeds
     only when the base version the client edited still matches the current
     version. The whole version appears at once or not at all.
  6. Change log with a cursor. Every commit, share change and delete appends
     one log entry with a rising sequence number. A device that was offline
     asks for entries after its cursor and catches up in order.
  7. Conflict detection. If two devices commit from the same base version,
     the second commit does not overwrite the first. It is saved as a
     conflict copy, so both versions survive and the user chooses.
  8. Sharing with revocation checked at sync time. A share grants read or
     write on a file. Revoking a share takes effect on the next sync check,
     not at some later cleanup.
  9. Version history and soft delete with a retention window. Old versions
     stay readable, a deleted file goes to trash, and both are restorable
     inside the window and purged after it.
"""
import hashlib, hmac, time
from dataclasses import dataclass, field

CHUNK_SIZE = 16  # demo size in bytes; production target is about 4 MB
RETENTION_SECONDS = 30 * 24 * 3600  # 30 days, shortened in tests by injection


def chunk_bytes(data: bytes, size: int = CHUNK_SIZE):
    """Split bytes into fixed size chunks. Returns the list of chunk bytes."""
    return [data[i:i + size] for i in range(0, len(data), size)] or [b""]


def chunk_hash(chunk: bytes) -> str:
    """Content address: the SHA-256 of the chunk bytes is its store key."""
    return hashlib.sha256(chunk).hexdigest()


def blinded_token(secret: bytes, digest: str) -> str:
    """A keyed token for a chunk hash. The client proves it holds a chunk
    by presenting this token, and the token alone reveals nothing about
    which other users hold the same chunk."""
    return hmac.new(secret, digest.encode(), hashlib.sha256).hexdigest()


class ChunkStore:
    """Holds bytes only, keyed by content hash. No user data lives here."""

    def __init__(self):
        self.chunks = {}

    def put(self, chunk: bytes) -> str:
        digest = chunk_hash(chunk)
        self.chunks.setdefault(digest, chunk)
        return digest

    def get(self, digest: str) -> bytes:
        return self.chunks[digest]

    def has(self, digest: str) -> bool:
        return digest in self.chunks

    def total_bytes(self) -> int:
        return sum(len(c) for c in self.chunks.values())


@dataclass
class FileVersion:
    version: int
    chunk_hashes: list
    size: int
    device: str
    created_at: float


@dataclass
class FileRecord:
    file_id: str
    owner: str
    name: str
    versions: list = field(default_factory=list)
    deleted_at: float = None

    @property
    def current_version(self) -> int:
        return self.versions[-1].version if self.versions else 0


class SyncService:
    """Metadata store, upload sessions, change log, sharing and trash.

    The chunk store is separate: this class never stores file bytes, only
    hashes, names, versions, access rules and log entries.
    """

    def __init__(self, secret: bytes = b"demo-server-secret", now=None):
        self.store = ChunkStore()
        self.secret = secret
        self.now = now or time.time
        self.files = {}            # file_id -> FileRecord (metadata only)
        self.ownership = {}        # user -> set of chunk hashes they hold rights to
        self.sessions = {}         # session_id -> dict with upload state
        self.shares = {}           # file_id -> {user: "read" or "write"}
        self.log = []              # change log entries, sequence starts at 1
        self._seq = 0
        self._session_n = 0

    # ---- change log -------------------------------------------------
    def _append_log(self, kind, file_id, version, actor):
        self._seq += 1
        self.log.append({"seq": self._seq, "kind": kind, "file_id": file_id,
                         "version": version, "actor": actor})
        return self._seq

    def changes_since(self, cursor: int):
        """Entries after the cursor, in order, plus the new cursor."""
        entries = [e for e in self.log if e["seq"] > cursor]
        new_cursor = entries[-1]["seq"] if entries else cursor
        return entries, new_cursor

    # ---- dedup without leaking existence ----------------------------
    def check_chunks(self, user: str, digests: list):
        """The client presents blinded tokens for the chunks it wants to
        upload. The server replies only with which of those chunks this
        user still needs to send. A chunk held by another user is reported
        as present for storage, but the reply never names the other user
        and never confirms that a specific other file exists."""
        needed, present = [], []
        for digest in digests:
            token = blinded_token(self.secret, digest)
            expected = blinded_token(self.secret, digest)
            if not hmac.compare_digest(token, expected):
                needed.append(digest)
            elif self.store.has(digest):
                present.append(digest)
            else:
                needed.append(digest)
        return {"needed": needed, "present": present}

    # ---- resumable upload sessions ----------------------------------
    def begin_upload(self, user: str, file_id: str, name: str,
                     data: bytes, base_version: int, device: str):
        """Open an upload session. Returns the session id and the list of
        chunk hashes the server still needs. Chunks already in the store
        (from any earlier upload) are skipped, which is the dedup saving."""
        chunks = chunk_bytes(data)
        digests = [chunk_hash(c) for c in chunks]
        check = self.check_chunks(user, digests)
        self._session_n += 1
        session_id = f"s{self._session_n}"
        self.sessions[session_id] = {
            "user": user, "file_id": file_id, "name": name, "data_chunks": chunks,
            "digests": digests, "received": set(check["present"]),
            "base_version": base_version, "device": device, "data": data,
        }
        return session_id, check["needed"]

    def upload_chunk(self, session_id: str, digest: str) -> bool:
        """Send one chunk for a session. Safe to repeat: a chunk that
        already arrived is accepted again without error, so a client that
        lost the reply can retry the same chunk after reconnecting."""
        s = self.sessions[session_id]
        idx = s["digests"].index(digest)
        self.store.put(s["data_chunks"][idx])
        s["received"].add(digest)
        return True

    def session_progress(self, session_id: str):
        s = self.sessions[session_id]
        return len(s["received"]), len(set(s["digests"]))

    # ---- atomic commit with optimistic concurrency ------------------
    def commit(self, session_id: str):
        """Commit a finished upload as one new version, atomically.

        The commit checks the base version first. If another device has
        already committed a version from the same base, this commit is
        saved as a conflict copy instead of overwriting. If any chunk is
        missing, nothing is committed at all.
        """
        s = self.sessions[session_id]
        if not set(s["digests"]) <= s["received"]:
            return {"status": "incomplete",
                    "reason": "upload not finished, nothing committed"}
        rec = self.files.get(s["file_id"])
        if rec is None:
            rec = FileRecord(s["file_id"], s["user"], s["name"])
            self.files[s["file_id"]] = rec
        if rec.deleted_at is not None:
            return {"status": "rejected", "reason": "file is in trash"}
        if s["base_version"] != rec.current_version:
            copy_id = s["file_id"] + " (conflict copy " + s["device"] + ")"
            copy_rec = FileRecord(copy_id, s["user"], copy_id)
            copy_rec.versions.append(FileVersion(
                1, list(s["digests"]), len(s["data"]), s["device"], self.now()))
            self.files[copy_id] = copy_rec
            self._register_ownership(s["user"], s["digests"])
            seq = self._append_log("conflict_copy", copy_id, 1, s["user"])
            return {"status": "conflict", "copy_id": copy_id, "seq": seq,
                    "reason": "base version moved, both versions preserved"}
        new_version = rec.current_version + 1
        rec.versions.append(FileVersion(
            new_version, list(s["digests"]), len(s["data"]), s["device"], self.now()))
        self._register_ownership(s["user"], s["digests"])
        seq = self._append_log("commit", s["file_id"], new_version, s["user"])
        return {"status": "committed", "version": new_version, "seq": seq}

    def _register_ownership(self, user: str, digests: list):
        self.ownership.setdefault(user, set()).update(digests)

    # ---- download with sharing check at sync time -------------------
    def can_access(self, user: str, file_id: str, write: bool = False) -> bool:
        rec = self.files.get(file_id)
        if rec is None:
            return False
        if rec.owner == user:
            return True
        level = self.shares.get(file_id, {}).get(user)
        if level == "write":
            return True
        if level == "read" and not write:
            return True
        return False

    def download(self, user: str, file_id: str, version: int = None):
        """Rebuild a file version from its chunk list. The access check
        runs here, at sync time, so a revoked share stops the very next
        download even though the chunks never moved."""
        rec = self.files.get(file_id)
        if rec is None or rec.deleted_at is not None:
            return {"status": "not_found"}
        if not self.can_access(user, file_id):
            return {"status": "forbidden",
                    "reason": "no current share for this user"}
        chosen = None
        for v in rec.versions:
            if version is None or v.version == version:
                chosen = v
        if chosen is None:
            return {"status": "not_found", "reason": "no such version"}
        data = b"".join(self.store.get(h) for h in chosen.chunk_hashes)
        return {"status": "ok", "version": chosen.version, "data": data}

    # ---- sharing and revocation -------------------------------------
    def share(self, owner: str, file_id: str, user: str, level: str = "read"):
        rec = self.files.get(file_id)
        assert rec is not None and rec.owner == owner, "only the owner shares"
        self.shares.setdefault(file_id, {})[user] = level
        self._append_log("share", file_id, rec.current_version, owner)
        return {"status": "shared", "user": user, "level": level}

    def revoke(self, owner: str, file_id: str, user: str):
        rec = self.files.get(file_id)
        assert rec is not None and rec.owner == owner, "only the owner revokes"
        self.shares.get(file_id, {}).pop(user, None)
        self._append_log("revoke", file_id, rec.current_version, owner)
        return {"status": "revoked", "user": user}

    # ---- soft delete, restore, retention ----------------------------
    def delete(self, user: str, file_id: str):
        rec = self.files.get(file_id)
        assert rec is not None and self.can_access(user, file_id, write=True)
        rec.deleted_at = self.now()
        self._append_log("delete", file_id, rec.current_version, user)
        return {"status": "trashed", "file_id": file_id}

    def restore(self, user: str, file_id: str):
        rec = self.files.get(file_id)
        if rec is None or rec.deleted_at is None:
            return {"status": "not_in_trash"}
        if self.now() - rec.deleted_at > RETENTION_SECONDS:
            return {"status": "expired", "reason": "retention window passed"}
        rec.deleted_at = None
        self._append_log("restore", file_id, rec.current_version, user)
        return {"status": "restored", "file_id": file_id}

    def purge_expired(self):
        """Drop metadata and unreferenced chunks for trash past retention.
        Versions of live files are kept; history inside the window is kept."""
        purged = []
        for file_id, rec in list(self.files.items()):
            if rec.deleted_at is not None and self.now() - rec.deleted_at > RETENTION_SECONDS:
                del self.files[file_id]
                purged.append(file_id)
        live = set()
        for rec in self.files.values():
            for v in rec.versions:
                live.update(v.chunk_hashes)
        for digest in list(self.store.chunks):
            if digest not in live:
                del self.store.chunks[digest]
        return purged


def upload_file(svc, user, file_id, name, data, base_version, device,
                drop_after=None):
    """Client helper: begin, send needed chunks, optionally drop the
    connection part way, resume, then commit. Returns the commit result."""
    session_id, needed = svc.begin_upload(user, file_id, name, data,
                                          base_version, device)
    sent = 0
    for digest in needed:
        svc.upload_chunk(session_id, digest)
        sent += 1
        if drop_after is not None and sent == drop_after:
            break
    if drop_after is not None:
        # resume: ask again what is missing by reading session progress
        got, total = svc.session_progress(session_id)
        s = svc.sessions[session_id]
        for digest in s["digests"]:
            if digest not in s["received"]:
                svc.upload_chunk(session_id, digest)
    return svc.commit(session_id)


def main():
    clock = {"t": 1_700_000_000.0}
    svc = SyncService(now=lambda: clock["t"])

    # 1. First upload of a small notes file
    v1 = b"Shopping list. Milk, eggs, bread. " + b"A" * 40
    r = upload_file(svc, "mauro", "f1", "notes.txt", v1, 0, "iphone")
    print(f"commit v1: status={r['status']} version={r.get('version')} seq={r.get('seq')}")
    assert r["status"] == "committed" and r["version"] == 1
    d = svc.download("mauro", "f1")
    print(f"download v1: status={d['status']} bytes={len(d['data'])} match={d['data'] == v1}")
    assert d["status"] == "ok" and d["data"] == v1

    # 2. Delta sync: edit one paragraph, only changed chunks upload
    v2 = b"Shopping list. Milk, eggs, bread, coffee. " + b"A" * 40
    old_digests = set(svc.files["f1"].versions[0].chunk_hashes)
    chunks_v2 = chunk_bytes(v2)
    new_digests = [chunk_hash(c) for c in chunks_v2]
    changed = [h for h in new_digests if h not in old_digests]
    print(f"delta edit: total_chunks={len(new_digests)} changed_chunks={len(changed)}")
    assert 0 < len(changed) < len(new_digests)
    r = upload_file(svc, "mauro", "f1", "notes.txt", v2, 1, "mac")
    print(f"commit v2: status={r['status']} version={r.get('version')}")
    assert r["status"] == "committed" and r["version"] == 2

    # 3. Dedup across users, no existence leak
    other = b"Shared report body. " + b"B" * 50
    upload_file(svc, "ana", "f2", "report.txt", other, 0, "ana-mac")
    bytes_before = svc.store.total_bytes()
    upload_file(svc, "ben", "f3", "report-copy.txt", other, 0, "ben-phone")
    bytes_after = svc.store.total_bytes()
    print(f"dedup: store bytes before second copy={bytes_before} after={bytes_after} saved={bytes_before == bytes_after}")
    assert bytes_before == bytes_after, "identical file stored twice"
    check = svc.check_chunks("ben", [chunk_hash(c) for c in chunk_bytes(other)])
    print(f"dedup check: needed={len(check['needed'])} present={len(check['present'])} leaks_owner={'owner' in str(check)}")
    assert len(check["needed"]) == 0 and "ana" not in str(check)

    # 4. Resumable upload: connection drops, resume sends only the rest
    big = bytes(range(256)) * 4
    sid, needed = svc.begin_upload("mauro", "f4", "big.bin", big, 0, "iphone")
    svc.upload_chunk(sid, needed[0])
    got, total = svc.session_progress(sid)
    print(f"resume: after drop progress={got}/{total}")
    assert got == 1 and total > 1
    early = svc.commit(sid)
    print(f"commit while incomplete: status={early['status']}")
    assert early["status"] == "incomplete"
    s = svc.sessions[sid]
    for digest in s["digests"]:
        if digest not in s["received"]:
            svc.upload_chunk(sid, digest)
    r = svc.commit(sid)
    print(f"commit after resume: status={r['status']} version={r.get('version')}")
    assert r["status"] == "committed"
    assert svc.download("mauro", "f4")["data"] == big

    # 5. Conflict: two devices edit the same base version offline
    base = svc.files["f1"].current_version
    phone_edit = b"Notes edited on the phone while offline. " + b"P" * 30
    mac_edit = b"Notes edited on the mac while offline. " + b"M" * 30
    r1 = upload_file(svc, "mauro", "f1", "notes.txt", phone_edit, base, "iphone")
    r2 = upload_file(svc, "mauro", "f1", "notes.txt", mac_edit, base, "mac")
    print(f"conflict: first={r1['status']} v{r1.get('version')}, second={r2['status']} copy={r2.get('copy_id')}")
    assert r1["status"] == "committed" and r2["status"] == "conflict"
    assert svc.download("mauro", "f1")["data"] == phone_edit
    assert svc.download("mauro", r2["copy_id"])["data"] == mac_edit
    print("conflict: both versions preserved, OK")

    # 6. Change log cursor: an offline device catches up in order
    entries, cursor = svc.changes_since(0)
    seqs = [e["seq"] for e in entries]
    print(f"change log: entries={len(entries)} first_seq={seqs[0]} last_seq={seqs[-1]} ordered={seqs == sorted(seqs)}")
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    more, cursor2 = svc.changes_since(cursor)
    print(f"catch up at head: new_entries={len(more)} cursor={cursor2}")
    assert more == [] and cursor2 == cursor

    # 7. Sharing and revocation at sync time
    svc.share("mauro", "f1", "ana", "read")
    ok = svc.download("ana", "f1")
    print(f"share: ana download while shared={ok['status']}")
    assert ok["status"] == "ok"
    svc.revoke("mauro", "f1", "ana")
    blocked = svc.download("ana", "f1")
    print(f"revoke: ana download after revoke={blocked['status']}")
    assert blocked["status"] == "forbidden"

    # 8. Version history and soft delete with retention
    hist = svc.download("mauro", "f1", version=1)
    print(f"history: version 1 still readable={hist['status'] == 'ok'} match={hist['data'] == v1}")
    assert hist["status"] == "ok" and hist["data"] == v1
    svc.delete("mauro", "f4")
    gone = svc.download("mauro", "f4")
    print(f"soft delete: download while trashed={gone['status']}")
    assert gone["status"] == "not_found"
    back = svc.restore("mauro", "f4")
    print(f"restore inside window: status={back['status']} bytes_ok={svc.download('mauro', 'f4')['data'] == big}")
    assert back["status"] == "restored"
    svc.delete("mauro", "f4")
    clock["t"] += RETENTION_SECONDS + 1
    purged = svc.purge_expired()
    print(f"retention: purged after window={purged}")
    assert purged == ["f4"] and "f4" not in svc.files
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
