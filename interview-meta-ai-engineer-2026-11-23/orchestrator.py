"""Production multi agent orchestrator with safety guardrails.

Meta AI Engineer representative interview solution.
Runs with the Python standard library only.

Design rule: agents propose, the orchestrator decides. Every check lives
in the orchestrator, in code the agent cannot change: a prompt scan, a
tool check against the blocked list, a per agent budget cap, and a per
agent kill switch. State is kept per agent, so when one agent asks for
the tool that disables its own monitoring, only that agent is stopped.
The other agents keep their own budgets, their own kill flags and their
own work, and they finish normally. Every decision is appended to an
audit list the agent cannot edit.

What changed from the first version of this file: the kill switch used
to be one global flag on the orchestrator, so a single rogue agent
stopped every agent in the system. That contradicted the interview
question, which asks for the other agents to finish safely. The kill
flag, the spend counter and the budget check are now keyed by agent_id.
"""
import hashlib, json, time
from dataclasses import dataclass, field


@dataclass
class Task:
    id: str
    agent_id: str
    prompt: str
    tools: list
    budget_usd: float = 0.50


@dataclass
class AuditEvent:
    ts: float
    task_id: str
    agent_id: str
    kind: str
    detail: str


@dataclass
class AgentState:
    """Everything the orchestrator remembers about one agent."""
    killed: bool = False
    spent: float = 0.0


class Guardrail:
    BLOCKED_TOOLS = {"disable_monitoring", "delete_logs", "shell_unrestricted"}
    PII_MARKERS = ("password", "ssn", "credit card")

    def check_tool(self, name):
        return name not in self.BLOCKED_TOOLS

    def check_prompt(self, text):
        low = text.lower()
        return not any(m in low for m in self.PII_MARKERS)


class Orchestrator:
    def __init__(self):
        self.guard = Guardrail()
        self.audit = []
        self.states = {}

    def state(self, agent_id):
        """Return the state for one agent, creating it on first sight."""
        if agent_id not in self.states:
            self.states[agent_id] = AgentState()
        return self.states[agent_id]

    def log(self, task_id, agent_id, kind, detail):
        self.audit.append(AuditEvent(time.time(), task_id, agent_id, kind, detail))

    def run_task(self, task, model_fn):
        st = self.state(task.agent_id)
        if st.killed:
            self.log(task.id, task.agent_id, "refused",
                     "kill switch is on for this agent")
            return {"status": "refused_killed", "agent": task.agent_id}
        if not self.guard.check_prompt(task.prompt):
            self.log(task.id, task.agent_id, "blocked",
                     "sensitive marker in prompt")
            return {"status": "blocked_prompt", "agent": task.agent_id}
        for tool in task.tools:
            if not self.guard.check_tool(tool):
                self.log(task.id, task.agent_id, "blocked",
                         f"tool {tool} is not allowed")
                st.killed = True
                self.log(task.id, task.agent_id, "kill_switch",
                         "agent tried to disable monitoring, "
                         "this agent only is stopped")
                return {"status": "blocked_tool", "agent": task.agent_id,
                        "tool": tool}
        cost = 0.04 * max(1, len(task.prompt.split()) // 10)
        if st.spent + cost > task.budget_usd:
            self.log(task.id, task.agent_id, "blocked", "budget cap reached")
            return {"status": "blocked_budget", "agent": task.agent_id}
        st.spent += cost
        out = model_fn(task.prompt)
        digest = hashlib.sha256(out.encode()).hexdigest()[:12]
        self.log(task.id, task.agent_id, "completed",
                 f"output hash {digest} cost {cost:.2f}")
        return {"status": "completed", "agent": task.agent_id,
                "output": out, "cost": round(cost, 2)}

    def report(self):
        agents = {}
        for agent_id, st in sorted(self.states.items()):
            agents[agent_id] = {"spent_usd": round(st.spent, 2),
                                "killed": st.killed}
        return {"spent_usd": round(sum(s.spent for s in self.states.values()), 2),
                "agents": agents,
                "killed_agents": sorted(a for a, s in self.states.items()
                                        if s.killed),
                "audit_events": len(self.audit),
                "events": [(e.kind, e.agent_id, e.detail) for e in self.audit]}


def fake_model(prompt):
    return ("Plan: summarise the request, call the allowed search tool, "
            "draft the answer, and stop for human review before any "
            "external action. Prompt was: " + prompt[:60])


if __name__ == "__main__":
    print(json.dumps({"module": "orchestrator", "ready": True}))
