# Microsoft Platform Engineer / SRE Interview: Safe Global Deployment

Reported, representative interview question (not leaked): design a safe global deployment system. Build one signed artifact once, roll out in stages across regions, gate each stage on health signals, SLO burn and error budget, halt and roll back automatically on a regression, keep bad config from shipping with a good binary, then run the live incident when a staged rollout fails in one region at 2am.

## Contents
- deployment_gate.py: complete runnable simulation, pure Python standard library. Signed artifact, config separated from the binary, staged rollout, health and SLO gates, automatic halt and rollback, and the 2am incident timeline.
- expected_output.txt: the exact deterministic output of running the code. It ends with ALL TESTS PASSED.
- The mini ebook PDF is in this same folder on GitHub (uploaded separately).

## Run
python3 deployment_gate.py

Requires Python 3.10 or later. No packages to install.
