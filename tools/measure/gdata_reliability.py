"""A FACT'S RELIABILITY, RAISED BY EACH INDEPENDENT CHECK (the operator,
2026-12-07: "For this kind of collection it is better to find less but
correct than find more but mostly wrong. Add a reliability tag that grows
when the entry is checked. The general idea is that the community will
contribute not only to the machine made extraction but also to the
subsequent review either with future better models or by hand").

A statement (one gutenberg-data fact) keeps the CHECKS made of it, each
attributed the way the step-sister's descriptions are (the operator,
2026-12-06: made by a model or a person, and its id):

    {"by": {"kind": "model" | "person", "id": "<weights sha256 | a person's id>"},
     "verdict": "right" | "wrong" | "unsure", "part": "<what is wrong>", "at": "<ISO time>"}

and its LEVEL is computed from them, never stored apart, so the same checks
always give the same level:

    0 extracted         made by a model, nothing checked
    1 auto-checked      passed Wikidata's own constraints (the pilot's A)
    2 model-confirmed   an independent model said right (not the extractor's weights)
    3 person-confirmed  a person said right
    4 people-confirmed  two or more people said right

A wrong verdict never deletes: the fact is DISPUTED, shown labelled, while
the wrong verdicts of the deciding tier (people where any person checked,
else models) are at least as many as its right ones. A later check can
settle it either way. Each reviewer counts once (its latest verdict); the
extractor's own weights confirm nothing; "unsure" is kept and counts for
neither side.

THE STANDARDS, written down (CLAUDE.md, "do not reinvent the wheel"):
- a check is a W3C Web Annotation with motivation `oa:assessing`, its
  creator a `prov:Agent` (W3C PROV-O) — the shape a check takes when it
  travels between peers;
- a disputed fact is Wikidata's own "deprecated rank" with a reason
  (P2241), kept rather than removed.
Adopting the Web Annotation JSON-LD form whole is for the annotations
format (09 §9.5), when this leaves the pilot: docs/notes/gutenberg-data-reliability.md.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass

LEVELS = {0: "extracted", 1: "auto-checked", 2: "model-confirmed", 3: "person-confirmed",
          4: "people-confirmed"}
VERDICTS = ("right", "wrong", "unsure")
KINDS = ("model", "person")


def statement_key(chunk: dict, st: dict, items: dict[str, dict]) -> str:
    """A fact's identity across runs and models: the chunk's text hash, each
    end as its item (or its words where unlinked, or the literal), the
    property (or the relation's own words). Two models stating the same fact
    of the same passage share it, so a check made once counts for both."""
    def end(ref: str | None) -> str:
        it = items.get(str(ref)) if ref is not None else None
        if it is None:
            return f"value:{st.get('value')}" if ref is None else f"ref:{ref}"
        return it.get("qid") or f"words:{str(it.get('surface') or '').strip().casefold()}"
    prop = st.get("property_resolved") or st.get("property") or \
        f"words:{str(st.get('relation') or st.get('property_label') or '').strip().casefold()}"
    body = json.dumps([chunk.get("text_hash"), end(st.get("subject")), prop,
                       end(st.get("object")) if st.get("object") is not None else end(None)],
                      ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class Reliability:
    level: int
    disputed: bool
    checks: int

    @property
    def tag(self) -> str:
        return LEVELS[self.level] + (", disputed" if self.disputed else "")


def valid(check: dict) -> bool:
    by = check.get("by") or {}
    return by.get("kind") in KINDS and bool(by.get("id")) and check.get("verdict") in VERDICTS


def reliability(auto_ok: bool | None, checks: Iterable[dict], extractor: str | None = None) -> Reliability:
    """The level from the automatic verdict (True: passed A) and the checks,
    as the module's docstring says. `extractor`: the weights that made the
    fact, whose own checks confirm nothing."""
    latest: dict[tuple[str, str], str] = {}
    for c in sorted((c for c in checks if valid(c)), key=lambda c: str(c.get("at") or "")):
        by = c["by"]
        if by["kind"] == "model" and extractor and by["id"] == extractor:
            continue
        latest[(by["kind"], by["id"])] = c["verdict"]
    count = {(k, v): 0 for k in KINDS for v in VERDICTS}
    for (kind, _), v in latest.items():
        count[(kind, v)] += 1
    p_right, p_wrong = count[("person", "right")], count[("person", "wrong")]
    m_right, m_wrong = count[("model", "right")], count[("model", "wrong")]
    if p_right or p_wrong:
        disputed = p_wrong >= max(1, p_right)
    else:
        disputed = m_wrong >= max(1, m_right)
    if p_right >= 2 and not disputed:
        level = 4
    elif p_right >= 1 and not disputed:
        level = 3
    elif m_right >= 1 and not disputed and not p_wrong:
        level = 2
    elif auto_ok:
        level = 1
    else:
        level = 0
    return Reliability(level, disputed, len(latest))


def read_checks(path) -> dict[str, list[dict]]:
    """A checks file (JSON lines, each a check with its statement's `key`):
    {key: [check, …]}, the lines that are not checks skipped."""
    got: dict[str, list[dict]] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            c = json.loads(line)
            if c.get("key") and valid(c):
                got.setdefault(c["key"], []).append(c)
    return got
