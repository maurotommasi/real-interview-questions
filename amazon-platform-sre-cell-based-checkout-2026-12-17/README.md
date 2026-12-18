# Amazon Platform / SRE: Cell-Based Checkout Platform (2026-12-17)

Reported / representative interview question (not a leaked or exact confidential question):
design a cell-based platform for a checkout-scale service at Amazon, with a thin cell
router, SLOs and an error budget policy, traffic shifting into proven spare capacity,
single-writer data ownership with a copy, verify, flip move, and a live peak incident run.

- `cell_platform.py` - complete runnable model, Python standard library only.
  Run: `python3 cell_platform.py` - ends with ALL TESTS PASSED.
- `expected_output.txt` - the deterministic output of that run.
- `interview-amazon-platform-sre-cell-based-checkout-2026-12-17.pdf` - the mini ebook
  (added by web upload, because the GitHub connector push is text only).

Key results: 200 customers over 5 cells, 40 per cell; hot cell at 88 percent;
error budget 10,000 errors on 10,000,000 requests at a 99.9 percent SLO;
burn rate 1.8 does not page, burn rate 20.0 pages (line 14.4);
drain of the failing cell moves 40 customers, 0 stuck.
