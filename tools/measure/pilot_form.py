"""THE FORM, the gutenberg-data pilot's property pick as questions decided
by a script — a MEASUREMENT on a saved run (the operator, 2026-12-04, "Try
the form as a measurement on the 8 chunks"; asked first "should the model
decide? Might the model put the pieces of the phrase in a form that we can
score with a script?").

WHY. The hand-known wrong picks of gdata-ffb0-after were mostly properties
chosen by how their label sounds where no Wikidata property states the fact
("main subject" for a clergy and celibacy, "uses" for a person, "recovered
by" for a city taken back): a forced choice among candidates makes "none" an
answer the model has to choose against its habit. Here the model chooses
nothing. It answers, for one statement's sentence, two narrow questions:

1. KIND: is the fact "lasting" (an office, a birthplace, a membership, a
   kinship) or an "episode" (a battle, a capture, an arrest, a meeting)?
2. STATES: for each candidate property, written with the statement's ends as
   its SUBJECT and VALUE (its own `reads`, classes and example — the text
   the pick was told, `pilot_props.offer_shown`), does the sentence state
   it — "yes", "partly", or (not listed) no? A candidate offered the other
   way round names its own SUBJECT and VALUE, swapped, so the direction is
   read in each question.

The script (`decide`) takes the property only where exactly ONE candidate is
a "yes"; none is a "none" (the fact stays a relationship, nothing lost);
several are "several", flagged, never guessed. The KIND is recorded, not
used: how many of the "none" are episodes the event form could hold is what
it measures.

The candidates are the pick's own (the statement's saved `candidates`, its
direction judged again by `pilot_props.offers`) and the core properties it
may take, both kept to the datatype the statement's object needs (an item
takes an item-valued property, a literal any other) — what the pick was told
("a property must take the statement's object") enforced by the script.
The statement's relation phrase is NOT shown: the sentence is the premise
and each candidate the hypothesis, so a label that merely sounds like the
phrase gains nothing.

THE STANDARD, named: relation extraction as textual entailment over label
verbalizations (Sainz, Lopez de Lacalle, Labaka, Barrena, Agirre, "Label
Verbalization and Entailment for Effective Zero- and Few-Shot Relation
Extraction", EMNLP 2021): each relation verbalized with the entity pair, an
entailment model scores it against the sentence, entity-type constraints
prune, and no relation is the answer when none is entailed. Here the chat
model is the entailment judge and Wikidata's own description is the
verbalization. The paper scores every candidate apart; this asks for the
"yes" and "partly" ones only (any other is a no) — one call a statement,
the answer a few tokens. Asking each candidate's word explicitly is the
closer variant, its output some ten times longer: worth it only if the
listed form is shown to skip candidates.

Nothing in a book changes: OUT/form.json holds each statement's answers,
the script's decision beside the pick's, and the score on the scorecard
(`score`, tools/measure/gdata_scorecard.json, the hand-checked statements).
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

FORM = (
    "You read one sentence of a book and a list of candidate Wikidata properties, each written between a "
    "SUBJECT and a VALUE. For each candidate, say whether the sentence itself states it: \"yes\" where it "
    "does, \"partly\" where it states only part of it; any candidate you do not list is a no. A sentence "
    "states a candidate only if it says that relation holds between that SUBJECT and that VALUE, that way "
    "round and with that meaning, not only something its label sounds like. Most often the sentence states "
    "none of them: then \"states\" is empty. Say also whether the fact the sentence states between them is "
    "\"lasting\" (a state that held for a time: an office, a birthplace, a membership, a kinship) or an "
    "\"episode\" (something that happened once: a battle, a capture, an arrest, a meeting). Answer with one "
    'JSON object and nothing else: {"kind": "lasting", "states": {"P19": "yes", "P20": "partly"}}. A '
    "candidate that names its own SUBJECT and VALUE reads with those.")
FORM_FILE = "form.json"
#: the scorecard kept with the tool: the hand-checked statements of the 8 chunks
SCORECARD = Path(__file__).with_name("gdata_scorecard.json")
#: how a statement's property was chosen, where the pick chose it (or chose none)
PICKED = ("from the list", "from the core")
KINDS = ("lasting", "episode")


def pickable(st: dict) -> bool:
    """A statement the pick chose for: not written by a form or a rule."""
    return bool(st.get("relation")) and not st.get("form") and st.get("property_known_by") in (*PICKED, "none")


def picked(st: dict) -> str | None:
    """The pick's property, None where it chose none."""
    return st.get("property") if st.get("property_known_by") in PICKED else None


def as_extracted(st: dict) -> dict:
    """The statement with the ends the extraction gave it: a pick that took
    a reversed offer swapped them."""
    st = dict(st)
    if (st.get("reversed") or {}).get("how") == "swapped":
        st["subject"], st["object"] = st["object"], st["subject"]
    return st


def takes(st: dict, datatype: str | None) -> bool:
    """Whether a property of `datatype` can take the statement's object: an
    item (or an unknown value) an item-valued property, a literal any other."""
    if datatype is None:
        return True
    item = st.get("object") is not None or bool(st.get("somevalue"))
    return (datatype == "wikibase-item") == item


def candidates(st: dict, items: dict[str, dict], constraints, core_pids) -> list[dict]:
    """The statement's candidates as the form asks them: its own saved
    offers, the way round `pilot_props.offers` judges them again, then the
    core properties it may take — each kept to the object's datatype."""
    from tools.measure import pilot_props
    label = getattr(constraints, "label_of", lambda p: None)
    dtype = getattr(constraints, "datatype_of", lambda p: None)
    own = [{"pid": p, "label": label(p), "datatype": dtype(p)} for p in st.get("candidates") or []]
    core = [{"pid": p, "label": label(p), "datatype": dtype(p)} for p in core_pids]
    offered, excluded, _ = pilot_props.offers(st, own, core, items, constraints)
    out = list(offered)
    out += [c for c in core if c["pid"] not in excluded and all(o["pid"] != c["pid"] for o in out)]
    return [c for c in out if takes(st, c.get("datatype"))]


def names(st: dict, items: dict[str, dict]) -> tuple[str, str]:
    """The statement's SUBJECT and VALUE as the passage names them."""
    def name(i: str) -> str:
        return (items.get(i) or {}).get("surface") or i
    value = ("someone or something" if st.get("somevalue") else
             name(st["object"]) if st.get("object") is not None else str(st.get("value") or ""))
    return name(st["subject"]), value


def question(st: dict, items: dict[str, dict], cands: list[dict], constraints) -> dict:
    """One statement's form: the sentence, its ends, each candidate's text."""
    from tools.measure import pilot_props
    subject, value = names(st, items)
    shown = {}
    for c in cands:
        text = {k: v for k, v in pilot_props.offer_shown(c, constraints).items()
                if k not in ("pid", "reversed", "inverse_of", "takes")}
        if c.get("reversed"):
            text.update(SUBJECT=value, VALUE=subject)
        shown[c["pid"]] = text
    return {"sentence": st["evidence_text"], "SUBJECT": subject, "VALUE": value, "candidates": shown}


def decide(answer: dict, cands: list[dict]) -> dict:
    """The script's decision on the model's answers: exactly one "yes" is
    the property, none is "none", several are "several"; an answer naming a
    property not offered is ignored and counted."""
    kind = str(answer.get("kind") or "").strip().lower()
    states = answer.get("states")
    if not isinstance(states, dict):
        return {"decision": "unread", "kind": kind if kind in KINDS else "unread"}
    offered = {c["pid"]: c for c in cands}
    word = {p: str(w or "").strip().lower() for p, w in states.items()}
    yes = sorted(p for p, w in word.items() if p in offered and w == "yes")
    partly = sorted(p for p, w in word.items() if p in offered and w == "partly")
    out = {"decision": "property" if len(yes) == 1 else "several" if yes else "none",
           "kind": kind if kind in KINDS else "unread", "yes": yes, "partly": partly}
    if len(yes) == 1:
        out["pid"] = yes[0]
        if offered[yes[0]].get("reversed"):
            out["reversed"] = True
    stray = sorted(p for p in word if p not in offered)
    if stray:
        out["not_offered"] = stray
    return out


def outcome(pick: str | None, form: dict) -> str:
    """The form's decision against the pick's."""
    d = form.get("decision")
    if d in ("unread", "several"):
        return d
    got = form.get("pid") if d == "property" else None
    if got == pick:
        return "same" if got else "both none"
    if got and pick:
        return "other property"
    return "form none, pick had one" if pick else "form property, pick had none"


def _hit(e: dict, r: dict) -> bool:
    """A scorecard statement `e` is the row `r`: the pick's property, and its
    ends' names inside the row's, either way round, case aside."""
    s, o = e["subject"].casefold(), (e.get("object") or "").casefold()
    a, b = r["subject"].casefold(), r["value"].casefold()
    return r["pick"] == e["property"] and ((s in a and o in b) or (s in b and o in a))


def score(card: list[dict], rows: list[dict]) -> list[str]:
    """The scorecard's statements, found among the rows by the pick's
    property and their ends' names (either way round, case aside; an empty
    name matches any): for a WRONG pick, whether the form repeats it; for a
    RIGHT one, whether the form keeps it. A statement found nowhere is
    named, so the card is corrected, never silently skipped."""
    lines = ["| hand-checked statement | hand | pick | form | result |", "|---|---|---|---|---|"]
    tally: Counter = Counter()
    for e in card:
        found = [r for r in rows if _hit(e, r)]
        what = f"{e['subject']} {e['property']} {e.get('object') or '…'}"
        if not found and e["verdict"] == "wrong value":
            # a wrong LINK the event form wrote (guerra P31 battle): no pick
            # made it, so the form is never asked about it
            lines.append(f"| {what} | {e['verdict']} | not picked | — | the value is wrong, not the property: "
                         "not scored |")
            tally["not scored"] += 1
            continue
        if not found:
            lines.append(f"| {what} | {e['verdict']} | not found | — | the card names no statement of this run |")
            tally["not found"] += 1
            continue
        for r in found:
            f = r["form"]
            got = f.get("pid") if f.get("decision") == "property" else f.get("decision")
            if e["verdict"] == "wrong value":
                res = "not scored"
                lines.append(f"| {what} | {e['verdict']} | {r['pick']} | {got} ({f.get('kind')}) | the value is "
                             "wrong, not the property: not scored |")
                tally[res] += 1
                continue
            elif e["verdict"] == "wrong":
                res = "repeated" if got == e["property"] else "not repeated"
            else:
                res = "kept" if got == e["property"] else "lost"
            tally[res] += 1
            lines.append(f"| {what} | {e['verdict']} | {r['pick']} | {got} ({f.get('kind')}) | {res} |")
    return [", ".join(f"{k} {n}" for k, n in sorted(tally.items())) or "nothing scored", "", *lines]


def summary(doc: dict, card: list[dict] | None = None) -> list[str]:
    """The measurement in a few lines: what the script decided against the
    pick, the kind of the facts left with no property, the score, the cost."""
    rows = [r for b in doc["books"].values() for r in b["rows"]]
    asked = [r for r in rows if "form" in r]
    out = Counter(outcome(r["pick"], r["form"]) for r in asked)
    none_kinds = Counter(r["form"].get("kind") for r in asked if r["form"].get("decision") == "none")
    calls = [c for b in doc["books"].values() for c in b["calls"]]
    lines = [
        "## The form (questions decided by a script) against the pick",
        "",
        (f"Statements the pick chose for: {len(rows)}; asked: {len(asked)} "
         f"(no sentence saved: {len(rows) - len(asked)}). "
         f"A property: pick {sum(1 for r in asked if r['pick'])}, "
         f"form {sum(1 for r in asked if r['form'].get('decision') == 'property')}."),
        "",
        "| outcome | statements |", "|---|---|",
        *[f"| {k} | {n} |" for k, n in sorted(out.items(), key=lambda kv: -kv[1])],
        "",
        "Kind of the facts the form left with no property: "
        + (", ".join(f"{k} {n}" for k, n in sorted(none_kinds.items())) or "none"),
        (f"Calls: {len(calls)}, {sum(c['s'] for c in calls):.0f} s, "
         f"{sum(c.get('prompt', 0) for c in calls)} prompt tokens, "
         f"{sum(c.get('generated', 0) for c in calls)} generated."),
    ]
    if card:
        lines += ["", "### Scorecard", "", *score(card, asked)]
    return lines


def load_card(path: Path | None) -> list[dict]:
    """The scorecard's statements ([] where there is no file)."""
    p = path or SCORECARD
    return json.loads(p.read_text(encoding="utf-8"))["statements"] if p.is_file() else []
