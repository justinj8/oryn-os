"""Records how the real workflow builder reads some sentences, for the demo's copy of it to be tested against.

Run it after changing backend/oryn/builder, then make src/demo/{phrases,grammar,explain}.ts agree:

    cd backend && .venv/bin/python ../frontend/scripts/record-drafts.py

The sentences are the ones already in the file; add one as {"text": "…"} and run this to fill in the rest.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from oryn.builder.explain import explain  # noqa: E402
from oryn.builder.grammar import compile_offline  # noqa: E402

FILE = Path(__file__).parents[1] / "src/demo/__tests__/drafts.json"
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


cases = [answer(c) for c in json.loads(FILE.read_text())]
FILE.write_text("[\n" + ",\n".join(json.dumps(c, ensure_ascii=False) for c in cases) + "\n]\n")
print(f"{len(cases)} sentences read")
