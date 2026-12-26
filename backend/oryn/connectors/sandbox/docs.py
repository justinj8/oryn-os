import re

from sqlalchemy import select

from oryn.connectors.base import DocHit
from oryn.connectors.sandbox._common import SandboxBase
from oryn.models import SbDocument

_STOP = {"the", "a", "an", "is", "are", "what", "your", "my", "of", "to", "do", "you", "for", "and", "in", "how", "i"}


def _terms(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in _STOP and len(w) > 1}


PASSAGE = 600


def passage(body: str, terms: set[str]) -> str:
    """The part of an article that best matches the question: whole sentences around the most of its words."""
    body = body.strip()
    if len(body) <= PASSAGE:
        return body
    starts = [0, *(m.end() for m in re.finditer(r"(?<=[.!?])\s+|\n+", body))]

    def cut(start: int) -> str:
        if len(body) - start <= PASSAGE:
            return body[start:]
        ends = [e for e in starts if start < e <= start + PASSAGE]
        return body[start : ends[-1] if ends else start + PASSAGE]

    # Begin where the most different words of the question follow; of those, as near to the first as possible.
    best = max(starts, key=lambda i: (len(terms & _terms(cut(i))), -_first(cut(i), terms), -i))
    found = cut(best)
    return ("…" if best else "") + found.strip() + ("…" if best + len(found) < len(body) else "")


def _first(text: str, terms: set[str]) -> int:
    """How far into the text the first matching word is."""
    return next((m.start() for m in re.finditer(r"[a-z0-9]+", text.lower()) if m.group() in terms), len(text))


class SandboxDocs(SandboxBase):
    async def search(self, query: str, k: int = 3) -> list[DocHit]:
        await self.faults.maybe_fail("docs.search")
        q = _terms(query)
        docs = (await self.s.execute(select(SbDocument))).scalars().all()
        scored: list[DocHit] = []
        for d in docs:
            title_t, body_t = _terms(d.title), _terms(d.body)
            score = 2.0 * len(q & title_t) + len(q & body_t)
            if score > 0:
                scored.append(DocHit(id=d.id, title=d.title, snippet=passage(d.body, q), score=score))
        scored.sort(key=lambda h: -h.score)
        return scored[:k]
