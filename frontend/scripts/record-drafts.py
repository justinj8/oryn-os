"""Records how the real system drafts workflows and agents from some sentences, for the demo's copy to be tested against.

Run it after changing backend/oryn/builder or agents/{drafting,templates}.py, then make
src/demo/{phrases,asked,grammar,explain}.ts or src/demo/drafting.ts agree:

    cd backend && .venv/bin/python ../frontend/scripts/record-drafts.py

The sentences are the ones already in the two files; add one as {"text": "…"} and run this to fill in the rest.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from oryn.agents.drafting import draft_offline  # noqa: E402
from oryn.builder.explain import explain  # noqa: E402
from oryn.builder.grammar import compile_offline  # noqa: E402

TESTS = Path(__file__).parents[1] / "src/demo/__tests__"
AGENTS = [["sales", "Sales"], ["support", "Support"], ["scheduler", "Scheduler"], ["reporting", "Reporting"]]
AGENTS += [["ops", "Billing ops"]]
TZ = "America/New_York"


def answer(case: dict) -> dict:
    agents = case.get("agents", AGENTS)
    me = case.get("me", "dana@northwind.test")
    d = compile_offline(case["text"], [(k, n) for k, n in agents], me)
    names = dict(agents)
    readable = d.definition is not None and not d.errors
    return {
        "text": case["text"],
        **({"agents": agents} if agents != AGENTS else {}),
        **({"me": me} if me != "dana@northwind.test" else {}),
        "draft": json.loads(d.model_dump_json(by_alias=True)),
        "explanation": explain(d.definition, names, TZ) if readable else [],
    }


def agent(case: dict) -> dict:
    d = draft_offline(case["text"], set())
    return {"text": case["text"], "result": json.loads(d.model_dump_json())}


for name, read in (("drafts.json", answer), ("agent-drafts.json", agent)):
    cases = [read(c) for c in json.loads((TESTS / name).read_text())]
    (TESTS / name).write_text("[\n" + ",\n".join(json.dumps(c, ensure_ascii=False) for c in cases) + "\n]\n")
    print(f"{len(cases)} sentences read into {name}")
