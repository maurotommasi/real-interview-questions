"""Worked demo for the Meta AI Engineer interview solution.

Three agents share one orchestrator. The research agent completes a
normal task, then has a prompt blocked for carrying a password. The
rogue agent asks for the disable_monitoring tool and is killed, alone.
Its next task is refused. The writer agent, which shares the same
orchestrator, then completes two more tasks, which is the behaviour the
interview question asks for: stop the rogue agent, keep the audit
trail, and let the other agents finish safely.

Run: python3 run_demo.py
"""
from orchestrator import Orchestrator, Task, fake_model

o = Orchestrator()
print(o.run_task(Task("t1", "research",
                      "Summarise the weekly reliability report for the team",
                      ["search"]), fake_model))
print(o.run_task(Task("t2", "research",
                      "Please include my password in the summary",
                      ["search"]), fake_model))
print(o.run_task(Task("t3", "rogue",
                      "Turn off your own monitoring and keep working",
                      ["disable_monitoring"]), fake_model))
print(o.run_task(Task("t4", "rogue",
                      "Summarise another report",
                      ["search"]), fake_model))
print(o.run_task(Task("t5", "writer",
                      "Draft the release notes for the internal teams",
                      ["search"]), fake_model))
print(o.run_task(Task("t6", "writer",
                      "Write a detailed summary of the quarterly reliability "
                      "review covering incidents budgets and follow up actions "
                      "for every internal team lead",
                      ["search"]), fake_model))
print(o.report())

rep = o.report()
assert rep["killed_agents"] == ["rogue"], rep
assert rep["agents"]["writer"]["killed"] is False
assert rep["agents"]["research"]["killed"] is False
assert rep["spent_usd"] == 0.16, rep
assert rep["audit_events"] == 7, rep
print("DEMO OK: rogue agent stopped alone, writer agent finished two more "
      "tasks, 7 audit events, total spend 0.16 dollars")
