"""Offline natural-language → workflow compiler.

A small, documented phrase grammar (not an LLM). Every sentence either compiles into a step or
policy, or comes back as a warning — nothing is silently dropped. With ``LLM_PROVIDER=anthropic``
the builder uses Claude instead (``drafts.py``) and validates the result with the same schema.

Supported phrases:
  trigger    When a new lead|ticket|call|email|message arrives/comes in/is received
             When an invoice is overdue · Every Monday|day|week
  agent      have|ask|let the sales|support|scheduling|reporting|ops agent <goal>
  condition  If the lead is (not) qualified, <step>[, otherwise <step>]
             If the customer is a VIP, … · If the budget|amount is over|under $N, …
  policy     Ask a manager|admin|owner before offering discounts over N%
             Ask a manager before issuing refunds over $N
  approval   Get a manager's|admin's|owner's approval [before …]
  wait       Wait N minutes|hours|days|weeks
  notify     Send|email|text them a <template> (nurture email, appointment reminder, payment reminder, …)
  failure    If the <role> agent|it fails|gets stuck|can't finish, ask a manager|try again [once|twice|N times]
             [, then ask a manager]|skip it|stop · If anything fails, … (the workflow-wide default)
  limit      Spend at most $N per run · Keep each run under $N
  model      … have the sales agent qualify the lead using grok-4.7 (any catalog model id)
"""

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from oryn.llm.catalog import resolve
from oryn.models import agent_key_from
from oryn.workflows.dsl import WorkflowDefinition, validate_definition

EVENT_NAMES = {
    "lead.created": "New lead",
    "ticket.created": "New ticket",
    "invoice.overdue": "Overdue invoice",
    "call.received": "New call",
    "email.received": "New email",
    "message.received": "New message",
    "schedule.weekly": "Weekly schedule",
    "schedule.daily": "Daily schedule",
}
NOUN_EVENTS = {
    "lead": "lead.created",
    "ticket": "ticket.created",
    "invoice": "invoice.overdue",
    "call": "call.received",
    "email": "email.received",
    "message": "message.received",
}
ROLES = {
    "sales": "sales",
    "support": "support",
    "scheduling": "scheduler",
    "scheduler": "scheduler",
    "reporting": "reporting",
    "ops": "ops",
    "operations": "ops",
    "billing": "ops",
}
APPROVER = {"manager": "operator", "admin": "admin", "owner": "owner"}
UNITS = {"minute": 60, "hour": 3600, "day": 86400, "week": 604800}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

R_TRIGGER = re.compile(
    r"^(?:when|whenever)\s+(?:a\s+|an\s+)?(?:new\s+)?(?P<noun>lead|ticket|invoice|call|email|message)s?\s+"
    r"(?:arrives|comes in|is created|is overdue|becomes overdue|is received|is submitted|is opened)\b"
    r"[,\s]*(?P<rest>.*)$",
    re.I,
)
R_SCHEDULE = re.compile(
    r"^every\s+(?P<period>" + "|".join(WEEKDAYS) + r"|day|morning|weekday|week)\b[,\s]*(?P<rest>.*)$", re.I
)
# An agent's name is a word or a few ("the collections agent", "the front desk agent").
AGENT_NAME = r"[a-z][\w'&-]*(?:\s+[a-z][\w'&-]*){0,3}?"
R_AGENT = re.compile(
    r"^(?:have|ask|let|get)\s+the\s+(?P<role>" + AGENT_NAME + r")\s+agent\s+(?:to\s+)?(?P<goal>.+)$", re.I
)
R_IF = re.compile(
    r"^if\s+(?P<cond>.+?),\s*(?:then\s+)?(?P<then>.+?)(?:,?\s*(?:otherwise|else)\s*,?\s*(?P<else>.+))?$", re.I
)
R_DISCOUNT = re.compile(
    r"^ask\s+(?:a|an|the)\s+(?:manager|admin|owner)\s+before\s+(?:offering|giving|applying)\s+"
    r"(?:any\s+)?discounts?\s+(?:over|above|of more than|greater than)\s+(?P<n>\d+(?:\.\d+)?)\s*%$",
    re.I,
)
R_REFUND = re.compile(
    r"^ask\s+(?:a|an|the)\s+(?:manager|admin|owner)\s+before\s+(?:issuing|giving|approving|processing)\s+"
    r"(?:any\s+)?refunds?\s+(?:over|above|of more than|greater than)\s+\$?(?P<n>\d+(?:\.\d+)?)$",
    re.I,
)
R_APPROVAL = re.compile(
    r"^(?:get|require|request)\s+(?:a\s+|an\s+)?(?P<who>manager|admin|owner)(?:'s)?\s+approval"
    r"(?:\s+before\s+(?P<before>.+))?$",
    re.I,
)
R_WAIT = re.compile(r"^wait\s+(?:for\s+)?(?P<n>\d+)\s+(?P<unit>minute|hour|day|week)s?$", re.I)
R_NOTIFY = re.compile(
    r"^(?P<verb>send|email|text)\s+(?:them|the customer|the lead|the contact)?\s*(?:a\s+|an\s+)?"
    r"(?P<what>.+?)$",
    re.I,
)
R_FAILURE = re.compile(
    r"^if\s+(?:(?:the\s+)?(?P<role>" + AGENT_NAME + r")\s+agent|(?P<it>it|that|this step)|(?P<any>anything))\s+"
    r"(?:fails|gets stuck|is stuck|can'?t finish|cannot finish|escalates|goes wrong)\s*,?\s*(?P<action>.+)$",
    re.I,
)
R_USING = re.compile(r",?\s+(?:using|with|on)\s+(?P<model>(?:open/)?[a-z][\w.:-]*\d[\w.:-]*)$", re.I)
R_RETRY = re.compile(r"^(?:try again|retry(?: it)?)(?:\s+(?P<count>once|twice|(?P<n>\d)\s+times))?$", re.I)
R_ASK = re.compile(r"^ask\s+(?:a|an|the)\s+(?P<who>manager|admin|owner)(?:\s+what to do)?$", re.I)
R_SKIP = re.compile(r"^(?:skip it|skip the step|skip that step|move on|carry on|continue)$", re.I)
R_STOP = re.compile(r"^(?:stop|stop the run|end the run|give up)$", re.I)
R_LIMIT = re.compile(
    r"^(?:spend at most|don'?t spend more than|do not spend more than|keep (?:each|every|the) run under|"
    r"cap (?:each|every) run at)\s+\$?(?P<n>\d+(?:\.\d+)?)(?:\s+(?:per|a|each)\s+run)?$",
    re.I,
)
R_COND_QUAL = re.compile(r"^(?:the\s+)?(?:lead|it|they|customer|deal)\s+(?:is|are)\s+(?P<neg>not\s+)?qualified$", re.I)
R_COND_VIP = re.compile(r"^(?:the\s+)?(?:customer|lead|they|it|contact)\s+(?:is|are)\s+(?:a\s+)?vip$", re.I)
R_COND_NUM = re.compile(
    r"^(?:the\s+)?(?P<field>budget|amount|deal value|deal size)\s+is\s+(?P<op>over|above|more than|"
    r"greater than|under|below|less than)\s+\$?(?P<n>\d+(?:\.\d+)?)$",
    re.I,
)


class ClauseMatch(BaseModel):
    text: str
    rule: str | None
    step_id: str | None = None


class DraftResult(BaseModel):
    definition: WorkflowDefinition | None
    warnings: list[str] = []
    errors: list[str] = []
    clauses: list[ClauseMatch] = []


@dataclass
class _State:
    trigger: str | None = None
    approval: dict[str, float] = field(default_factory=dict)
    on_failure: dict[str, Any] | None = None
    limits: dict[str, float] = field(default_factory=dict)
    entries: list[Any] = field(default_factory=list)  # dict step | ("cond", cond_step, then_step, else_step)
    ids: set[str] = field(default_factory=set)
    clauses: list[ClauseMatch] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    agents: dict[str, str] = field(default_factory=dict)  # what people call each agent -> its key

    def agent(self, words: str) -> str:
        """The key of the agent these words name: the workspace's own agents first, then the built-in words."""
        w = " ".join(words.lower().split())
        if w in self.agents:
            return self.agents[w]
        if w in ROLES:
            return ROLES[w]
        key = agent_key_from(w)
        if self.agents:
            known = ", ".join(sorted(set(self.agents.values())))
            self.warnings.append(f"There's no {w} agent yet. Make one on the Agents page, or use one of: {known}.")
        return key

    def uid(self, base: str) -> str:
        i, cand = 1, base
        while cand in self.ids:
            i += 1
            cand = f"{base}_{i}"
        self.ids.add(cand)
        return cand


def _clean(s: str) -> str:
    return s.strip().strip(".!?;,").strip()


def _num(s: str) -> float | int:
    f = float(s)
    return int(f) if f.is_integer() else f


def _template(what: str) -> str:
    w = what.lower()
    if any(k in w for k in ("nurture", "welcome", "resources")):
        return "nurture"
    if "reminder" in w and "appointment" in w:
        return "appointment_reminder"
    if "reminder" in w and ("payment" in w or "invoice" in w):
        return "payment_reminder"
    if "thank" in w:
        return "thank_you"
    if "follow" in w or "reminder" in w:
        return "follow_up"
    return re.sub(r"[^a-z0-9]+", "_", w).strip("_")[:40] or "follow_up"


def _step(st: _State, text: str) -> dict | None:
    """Compile one action clause into a step dict (or apply a policy). Returns None if not a step."""
    t = _clean(text)
    if m := R_AGENT.match(t):
        role = st.agent(m["role"])
        goal = _clean(m["goal"])
        model = None
        if u := R_USING.search(goal):
            model, goal = u["model"], _clean(goal[: u.start()])
            if resolve(model) is None:
                st.warnings.append(f"Unknown model '{model}' — the agent's own model will be used.")
                model = None
        sid = st.uid(role)
        st.clauses.append(ClauseMatch(text=t, rule="agent", step_id=sid))
        step = {"id": sid, "type": "agent", "role": role, "goal": goal[:1].upper() + goal[1:]}
        return step | ({"model": model} if model else {})
    if m := R_DISCOUNT.match(t):
        st.approval["discount_pct_over"] = float(m["n"])
        st.clauses.append(ClauseMatch(text=t, rule="policy"))
        return None
    if m := R_REFUND.match(t):
        st.approval["refund_usd_over"] = float(m["n"])
        st.clauses.append(ClauseMatch(text=t, rule="policy"))
        return None
    if m := R_APPROVAL.match(t):
        who = m["who"].lower()
        desc = f"{who.title()} approval" + (f" before {_clean(m['before'])}" if m["before"] else "")
        sid = st.uid("approval")
        st.clauses.append(ClauseMatch(text=t, rule="approval", step_id=sid))
        return {"id": sid, "type": "approval", "description": desc, "min_role": APPROVER[who]}
    if m := R_WAIT.match(t):
        sid = st.uid("wait")
        st.clauses.append(ClauseMatch(text=t, rule="wait", step_id=sid))
        return {"id": sid, "type": "wait", "seconds": int(m["n"]) * UNITS[m["unit"].lower()]}
    if m := R_NOTIFY.match(t):
        what = _clean(m["what"])
        channel = "sms" if m["verb"].lower() == "text" or re.search(r"\b(text|sms)\b", what, re.I) else "email"
        what = re.sub(r"\s+(?:by\s+)?(?:email|text|sms)$", "", what, flags=re.I)
        sid = st.uid(f"notify_{channel}")
        st.clauses.append(ClauseMatch(text=t, rule="notify", step_id=sid))
        return {"id": sid, "type": "notify", "channel": channel, "template": _template(what)}
    st.clauses.append(ClauseMatch(text=t, rule=None))
    st.warnings.append(f"Didn't understand: '{t}' — it was not added.")
    return None


def _failure_action(action: str) -> dict[str, Any] | None:
    """'try again twice, then ask a manager' → {"retries": 2, "then": "ask", ...}."""
    policy: dict[str, Any] = {"then": "stop"}
    for part in (p for p in re.split(r",?\s+(?:and\s+)?then\s+|,\s*", _clean(action)) if p):
        part = _clean(part)
        if m := R_RETRY.match(part):
            count = m["count"].lower() if m["count"] else "once"
            policy["retries"] = min(3, {"once": 1, "twice": 2}.get(count) or int(m["n"]))
        elif m := R_ASK.match(part):
            policy |= {"then": "ask", "ask_role": APPROVER[m["who"].lower()]}
        elif R_SKIP.match(part):
            policy["then"] = "skip"
        elif R_STOP.match(part):
            policy["then"] = "stop"
        else:
            return None
    return policy


def _agent_steps(st: _State) -> list[dict]:
    out: list[dict] = []
    for e in st.entries:
        if isinstance(e, dict):
            out.append(e)
        else:
            out += [b for b in (e[2], e[3]) if b]
    return [s for s in out if s.get("type") == "agent"]


def _failure(st: _State, text: str) -> bool:
    """'If the support agent gets stuck, ask a manager.' Returns True if the sentence was handled."""
    t = _clean(text)
    m = R_FAILURE.match(t)
    if not m:
        return False
    policy = _failure_action(m["action"])
    if policy is None:
        st.clauses.append(ClauseMatch(text=t, rule=None))
        st.warnings.append(
            f"Didn't understand what to do when it fails: '{_clean(m['action'])}' — try 'ask a manager', "
            "'try again once', 'skip it' or 'stop'."
        )
        return True
    if m["any"]:
        st.on_failure = policy
        st.clauses.append(ClauseMatch(text=t, rule="on_failure"))
        return True
    agents = _agent_steps(st)
    if m["role"]:
        role = st.agent(m["role"])
        agents = [a for a in agents if a["role"] == role]
    if not agents:
        st.clauses.append(ClauseMatch(text=t, rule=None))
        who = f"the {m['role'].lower()} agent" if m["role"] else "an agent"
        st.warnings.append(f"'{t}' has no earlier step for {who} to apply to, so it was not added.")
        return True
    target = agents[-1]
    target["on_failure"] = policy
    st.clauses.append(ClauseMatch(text=t, rule="on_failure", step_id=target["id"]))
    return True


def _condition(st: _State, text: str) -> bool:
    m = R_IF.match(_clean(text))
    if not m:
        return False
    cond_text = _clean(m["cond"])
    if c := R_COND_QUAL.match(cond_text):
        expr, key = f"blackboard.qualified == {'false' if c['neg'] else 'true'}", "qualified"
    elif R_COND_VIP.match(cond_text):
        expr, key = "blackboard.vip == true", "vip"
    elif c := R_COND_NUM.match(cond_text):
        path = "trigger.budget_usd" if c["field"].lower() == "budget" else "trigger.amount_usd"
        op = ">" if c["op"].lower() in ("over", "above", "more than", "greater than") else "<"
        expr, key = f"{path} {op} {_num(c['n'])}", c["field"].lower().split()[0]
    else:
        st.clauses.append(ClauseMatch(text=_clean(text), rule=None))
        st.warnings.append(f"Didn't understand the condition '{cond_text}' — try 'if the lead is qualified'.")
        return True
    cid = st.uid(f"check_{key}")
    st.clauses.append(ClauseMatch(text=cond_text, rule="condition", step_id=cid))
    then_step = _step(st, m["then"])
    else_step = _step(st, m["else"]) if m["else"] else None
    st.entries.append(("cond", {"id": cid, "type": "condition", "if": expr}, then_step, else_step))
    return True


def _sentences(text: str) -> list[str]:
    text = re.sub(r"(\d),(\d{3})\b", r"\1\2", text)  # 5,000 → 5000 so commas only separate clauses
    return [s for s in (p.strip() for p in re.split(r"(?<=[.!?;])\s+|\n+", text)) if _clean(s)]


def agent_words(agents: list[tuple[str, str]]) -> dict[str, str]:
    """What people might call each (key, name) agent: its name, its key, with or without 'agent'."""
    out: dict[str, str] = {}
    for key, name in agents:
        n = " ".join(name.lower().split())
        for w in (key, key.replace("_", " "), n, n.removesuffix(" agent"), n.removeprefix("the ")):
            out.setdefault(w, key)
    return out


def compile_offline(text: str, agents: list[tuple[str, str]] | None = None) -> DraftResult:
    """``agents`` is the workspace's (key, name) list; without it only the built-in role words are known."""
    if not text or not text.strip():
        return DraftResult(
            definition=None, errors=["Describe the workflow in a sentence or two — start with 'When …'."]
        )
    st = _State(agents=agent_words(agents or []))
    for i, sentence in enumerate(_sentences(text)):
        body = _clean(sentence)
        if i == 0 and st.trigger is None:
            m = R_TRIGGER.match(body)
            if m:
                st.trigger = NOUN_EVENTS[m["noun"].lower()]
            elif m := R_SCHEDULE.match(body):
                p = m["period"].lower()
                st.trigger = "schedule.daily" if p in ("day", "morning", "weekday") else "schedule.weekly"
            if st.trigger and m:
                st.clauses.append(ClauseMatch(text=body[: len(body) - len(m["rest"])].strip(" ,"), rule="trigger"))
                body = _clean(m["rest"])
                if not body:
                    continue
        if body.lower().startswith("if ") and (_failure(st, body) or _condition(st, body)):
            continue
        if m := R_LIMIT.match(body):
            st.limits["max_cost_usd"] = float(m["n"])
            st.clauses.append(ClauseMatch(text=body, rule="limit"))
            continue
        for clause in re.split(r",?\s+(?:and\s+)?then\s+", body, flags=re.I):
            if step := _step(st, clause):
                st.entries.append(step)

    if st.trigger is None:
        return DraftResult(
            definition=None,
            clauses=st.clauses,
            warnings=st.warnings,
            errors=["Missing trigger — start with 'When …' (e.g. 'When a new lead arrives') or 'Every …'."],
        )
    steps: list[dict] = []
    for idx, entry in enumerate(st.entries):
        if isinstance(entry, dict):
            steps.append(entry)
            continue
        _, cond, then_step, else_step = entry
        cont = "end"
        for later in st.entries[idx + 1 :]:
            cont = later["id"] if isinstance(later, dict) else later[1]["id"]
            break
        cond["then"] = then_step["id"] if then_step else cont
        cond["else"] = else_step["id"] if else_step else cont
        steps.append(cond)
        for branch in (then_step, else_step):
            if branch:
                steps.append({**branch, "next": cont})
    if not steps:
        return DraftResult(
            definition=None,
            clauses=st.clauses,
            warnings=st.warnings,
            errors=["Trigger found but no steps — add something like 'have the sales agent …'."],
        )
    definition = WorkflowDefinition.model_validate(
        {
            "name": f"{EVENT_NAMES.get(st.trigger, st.trigger)} workflow",
            "trigger": {"event": st.trigger},
            "steps": steps,
            "policies": {
                "approval": st.approval,
                **({"on_failure": st.on_failure} if st.on_failure else {}),
                **({"limits": st.limits} if st.limits else {}),
            },
        }
    )
    return DraftResult(
        definition=definition, warnings=st.warnings, errors=validate_definition(definition), clauses=st.clauses
    )
