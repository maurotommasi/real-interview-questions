# Apple System Design Interview: Cloud File Storage and Sync

Reported, representative interview question (not a leaked or exact confidential question): design a cloud file storage and sync service like iCloud Drive or Dropbox for hundreds of millions of users.

## What the code does

`file_sync.py` is a complete, runnable, pure standard library Python model of the sync service:

- Metadata store kept separate from the chunk store (bytes keyed by SHA-256 content hash)
- Content addressed chunking: a one paragraph edit creates only a few new chunks (demo chunk size 16 bytes, production target about 4 MB)
- Deduplication of identical chunks across users, with a blinded token check so the reply never leaks that another user already has a file
- Resumable upload sessions: only missing chunks are sent, and a dropped upload resumes where it stopped
- Atomic version commit with optimistic concurrency (base version check)
- Change log with a cursor, so an offline device catches up in order
- Conflict detection: a second commit from the same base version becomes a conflict copy, preserving both versions
- Sharing with read and write levels, checked at sync time, so revocation stops the next download
- Version history and soft delete with a 30 day retention window, restore inside the window, purge after it

## Run it

```bash
python3 file_sync.py
```

Python 3.10 or newer, no dependencies. The program runs its own checks and ends with `ALL TESTS PASSED`. Compare the output with `expected_output.txt`.

Key printed results: version 1 commit for a 74 byte file; a one paragraph edit changes 2 of 6 chunks and commits as version 2; an identical file from a second user adds 0 bytes to the chunk store (146 bytes before and after); an upload dropped after 1 of 16 chunks resumes and commits; two offline edits from one base version produce one commit and one conflict copy; the change log holds 7 ordered entries; a revoked share returns forbidden on the next download; a deleted file restores inside the window and is purged after it.

## The mini ebook

The full solution, step by step, with the six phase draw.io architecture, the code explained twice (business and engineering), a data chapter, a worked example and a scoring rubric, is in the PDF in this folder once uploaded: `interview-apple-system-design-file-sync-2026-12-20.pdf`.

By Eng. Mauro Tommasi. Follow along on LinkedIn: linkedin.com/in/maurotommasi
