# Google System Design: YouTube-Scale Video Platform

Reported, representative interview question (not leaked): design a YouTube-scale video platform for about a billion daily users, with resumable multipart upload straight to object storage so video bytes never pass through API servers, chunking at keyframes, a parallel transcoding DAG with leases and idempotent jobs publishing low resolution first, CDN playback with adaptive bitrate manifests and signed URLs under 2 seconds to first frame, and view counting from an event log off the hot path.

Run: python3 youtube_video_platform.py (stdlib only, ends with ALL TESTS PASSED; output in expected_output.txt)

PDF: interview-google-system-design-youtube-video-platform-2026-12-13.pdf (mini ebook, in this folder once uploaded)
