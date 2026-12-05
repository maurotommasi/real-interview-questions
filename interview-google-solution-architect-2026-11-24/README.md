# Google, Solution Architect, interview code, 2026-11-24

Design a multi region AI inference platform. Complete runnable code, Python standard library only.

Run: python3 run_demo.py

Verified run: r1 served by us-east at 0.018, r2 failed over to us-west at 0.020, r3 and r4 no route inside a 50 ms budget (us-west removed after two errors in a row), r5 budget blocked, spent 0.038 by acme, 8 route events. Full output in expected_output.txt.
