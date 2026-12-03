"""AN UNLINKED OBJECT, the gutenberg-data pilot's step of 2026-12-03 (the
operator, own word "I agree, do it", fix 2, on München's hand judgment of the
ab2e08de rerun: #216 «… per l'imperatore» kept as P1393 "proxy" with
"imperatore" as its object, a common noun linked to nothing). A statement's
object that no QID was chosen for is NAMED from the passage — one of the
chunk's linked items, by one call for the chunk — or the statement WAITS:
kept, its object as the passage wrote it, counted apart. It is never kept as
a bare noun, and never dropped: "Nothing drops statements before that
measurement".

What is asked about: the object as the passage gave it. That is the
statement's object, or its subject where a reversed pick swapped the ends,
whose item has no QID. Two kinds are left alone:
  * an EVENT item (THE EVENT FORM, the operator, 2026-12-02), which the form
    makes from the passage's own words;
  * an item the passage does not place (an implied class), which waits at
    once, since nothing in the passage can name it.
What may answer: a linked item of the chunk or of the one before it, never
the statement's other end.

THE STANDARD, written down: this is coreference resolution, a common noun
resolved to the named mention it co-refers with. The tools that do it
(Stanford CoreNLP's coreference, spaCy's coreferee, fastcoref, LingMess) are
English-first or need a model per language. The pilot's own chat model
already reads every language the pilot reads, so one call per chunk does it.
A coreference model would pay once every mention of a chunk is resolved
before the link, not only the objects left unlinked.
"""
from __future__ import annotations

import json
from collections.abc import Callable

OBJECT_OF = (
    "Some statements have an object the passage does not name: a common noun or a title (\"l'imperatore\", "
    "\"the king\", \"la città\"). For each, choose the item of the passage it refers to, among the listed items "
    "only, from the passage; \"none\" where the passage does not say who or what it is. Answer with one JSON "
    'object mapping each statement id to an item id or "none": {"o1": "e3", "o2": "none"}.')
#: why a statement waits
NOT_NAMED = "its object is linked to nothing and the passage names no item it is"
NOT_PLACED = "its object is linked to nothing and is not in the passage to be named from it"
REFUSED = "its object is linked to nothing and the question was refused"


def end_of(st: dict) -> str:
    """The key holding the object as the passage gave it: "subject" where a
    reversed pick swapped the ends."""
    return "subject" if (st.get("reversed") or {}).get("how") == "swapped" else "object"


def resolve(text: str, statements: list[dict], items: dict[str, dict], *,
            ask: Callable[[list[dict]], object], calls: list[dict],
            sentence: Callable[[str, int], list[int]], parse: Callable[[str], dict]) -> dict:
    """Every statement's unlinked object named or waiting, as above; the
    chunk's counts: {"asked", "named", "waits"}. `sentence`: the offsets of
    the sentence around an offset; `parse`: the answer's JSON object."""
    counts = {"asked": 0, "named": 0, "waits": 0}
    todo: list[tuple[dict, str, str]] = []
    for st in statements:
        key = end_of(st)
        oid = st.get(key)
        it = items.get(oid) if oid is not None else None
        if it is None or st.get("somevalue") or it.get("qid") or str(it.get("type")) == "event":
            continue
        if it.get("start") is None and not it.get("before"):
            st["waits"] = {"object": it.get("surface"), "why": NOT_PLACED}
            counts["waits"] += 1
            continue
        todo.append((st, key, oid))
    if not todo:
        return counts
    linked = {iid: it for iid, it in items.items() if it.get("qid")}
    other = {"subject": "object", "object": "subject"}
    chosen: dict = {}
    if linked:
        shown_items = {iid: {"label": it["surface"], **({"description": it["description"]}
                                                       if it.get("description") else {})}
                       for iid, it in linked.items()}
        shown_sts = {}
        for n, (st, key, oid) in enumerate(todo, 1):
            it = items[oid]
            at = sentence(text, it["start"]) if it.get("start") is not None else None
            shown_sts[f"o{n}"] = {"subject": (items.get(st.get(other[key])) or {}).get("surface"),
                                  "relation": st.get("property_label") or st.get("relation"),
                                  "object": it["surface"], **({"sentence": text[at[0]:at[1]]} if at else {})}
        counts["asked"] = len(todo)
        try:
            got = ask([{"role": "system", "content": OBJECT_OF},
                       {"role": "user", "content": f"Passage:\n{text}\n\nItems:\n{json.dumps(shown_items, ensure_ascii=False)}"
                                                   f"\n\nStatements:\n{json.dumps(shown_sts, ensure_ascii=False)}"}])
        except Exception as e:   # the model's server refused it (400): each waits, said; anything else raises
            if getattr(e, "status", None) != 400:
                raise
            calls.append({"step": "name objects", "refused": len(todo), "why": str(getattr(e, "body", e))[:300]})
            for st, _key, oid in todo:
                st["waits"] = {"object": items[oid]["surface"], "why": REFUSED}
                counts["waits"] += 1
            return counts
        calls.append({"step": "name objects", "s": got.seconds, "prompt": got.prompt_tokens,
                      "generated": got.completion_tokens, "statements": len(todo)})
        chosen = parse(got.text)
    for n, (st, key, oid) in enumerate(todo, 1):
        ans = str(chosen.get(f"o{n}") or "").strip()
        if ans in linked and ans != st.get(other[key]):
            st[key] = ans
            st["object_named"] = {"was": items[oid]["surface"], "item": ans, "label": items[ans]["surface"]}
            counts["named"] += 1
        else:
            st["waits"] = {"object": items[oid]["surface"], "why": NOT_NAMED}
            counts["waits"] += 1
    return counts


def summary(books: list[dict]) -> list[str]:
    """report.md's section: the counts, then each object named (what the
    passage wrote, the item it was named as) and each statement that waits,
    for the hand judgment."""
    rows = [(st, {str(it.get("id")): it for it in ch.get("items") or []})
            for b in books for ch in b.get("chunks") or [] for st in ch.get("statements") or []
            if st.get("object_named") or st.get("waits")]
    if not rows:
        return []
    asked = sum(int((ch.get("objects") or {}).get("asked") or 0) for b in books for ch in b.get("chunks") or [])
    named = [(st, its) for st, its in rows if st.get("object_named")]
    waits = [(st, its) for st, its in rows if st.get("waits")]
    lines = ["", "## Unlinked objects (2026-12-03)", "",
             f"Asked: {asked:,}. Named from the passage: {len(named):,}. Waiting: {len(waits):,}."]

    def end(i, its: dict) -> str:
        it = its.get(str(i)) or {}
        return f"{it.get('surface') or i}" + (f" ({it['qid']})" if it.get("qid") else "")
    if named:
        lines += ["", "| subject | property | the passage wrote | named as |", "|---|---|---|---|"]
        for st, its in named:
            x = st["object_named"]
            subj = st.get("object") if end_of(st) == "subject" else st.get("subject")
            lines.append(f"| {end(subj, its)} | {st.get('property_resolved') or st.get('relation')} | {x['was']} | "
                         f"{end(x['item'], its)} |")
    if waits:
        lines += ["", "| subject | property | the object waiting | why |", "|---|---|---|---|"]
        for st, its in waits:
            x = st["waits"]
            subj = st.get("object") if end_of(st) == "subject" else st.get("subject")
            lines.append(f"| {end(subj, its)} | {st.get('property_resolved') or st.get('relation')} | {x['object']} | "
                         f"{x['why']} |")
    return lines
