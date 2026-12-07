"""AN UNLINKED OBJECT, the gutenberg-data pilot's step of 2026-12-03 (the
operator, own word "I agree, do it", fix 2, on München's hand judgment of the
ab2e08de rerun: #216 «… per l'imperatore» kept as P1393 "proxy" with
"imperatore" as its object, a common noun linked to nothing). A statement's
object that no QID was chosen for is NAMED from the passage — one of the
chunk's linked items, by one call for the chunk — or the statement WAITS:
kept, its object as the passage wrote it, counted apart. It is never kept as
a bare noun, and never dropped: "Nothing drops statements before that
measurement".

THE REFINEMENT (the operator, 2026-12-03, "Refine or discard unlinked
objects fix"; München's choice, REFINE, on the d34c673c rerun: 97 asked,
2 named, 95 waiting, most of them proper names the linker never linked). The
question now says what each object IS:
  * a TITLE OR COMMON NOUN («l'imperatore», «la città») is named as one of
    the chunk's linked items, or it waits, as before;
  * a PROPER NAME of its own is kept as a NEW ENTITY (`new_entity`), and does
    not wait. It is not searched again: the linker searched every item of the
    passage, with the period and kind removal, before it linked this one to
    nothing (gutenberg_data_pilot.one_chunk), so a second search would repeat
    the first and find what it found.
report.md counts the outcomes apart: titles named, titles waiting, new
entities, and the objects not in the passage.

THE KIND AND THE ITEM, TWO ANSWERS (the operator, 2026-12-04, "A", on
München's 8-chunk run of ffb09ddf: 13 of the 15 proper names asked were
answered "none" and waited). One word had to say both what the object is
and which item it is, and "none" — no listed item — won over "name". Each
object is now answered twice: its KIND (a name, or a title or common noun)
and its ITEM (a listed id, or "none"). A listed item names it whatever its
kind; a name with no item is a new entity; a title with no item waits.

What is asked about: the object as the passage gave it. That is the
statement's object, or its subject where a reversed pick swapped the ends,
whose item has no QID. One question per OBJECT, with every statement that
has it. Two kinds are left alone:
  * an EVENT item (THE EVENT FORM, the operator, 2026-12-02), which the form
    makes from the passage's own words;
  * an item the passage does not place (an implied class), which waits at
    once, since nothing in the passage can name it.
What may name a title: a linked item of the chunk or of the one before it,
never the statement's other end. The question is asked even where no item is
linked, since a proper name needs none.

THE STANDARD, written down: this is coreference resolution, a common noun
resolved to the named mention it co-refers with, and the mention's kind
(a name or a nominal, as ACE and OntoNotes annotate mentions: NAM / NOM). The
tools that do it (Stanford CoreNLP's coreference, spaCy's coreferee,
fastcoref, LingMess) are English-first or need a model per language. The
pilot's own chat model already reads every language the pilot reads, so one
call per chunk does it. A coreference model would pay once every mention of
a chunk is resolved before the link, not only the objects left unlinked.
"""
from __future__ import annotations

import json
from collections.abc import Callable

OBJECT_OF = (
    "Some statements have an object that no item was linked to. For each object, give two answers from the "
    "passage. \"kind\": \"name\" where the passage calls it by a proper name (a person, a place, a work called by "
    "its own name), \"title\" where it calls it by a title or a common noun (\"l'imperatore\", \"la città\"). "
    "\"item\": the id of the listed item it is, where the passage says so (\"l'imperatore\" for the emperor the "
    "passage names, or another name of a listed item), else \"none\"; a proper name no listed item is takes "
    "\"none\". Answer with one JSON object mapping each object id to its two answers: "
    '{"o1": {"kind": "title", "item": "e3"}, "o2": {"kind": "name", "item": "none"}, '
    '"o3": {"kind": "title", "item": "none"}}.')
#: the answer for a proper name of its own
NAME = "name"
#: why a statement waits
NOT_NAMED = "its object is linked to nothing and the passage names no item it is"
NOT_PLACED = "its object is linked to nothing and is not in the passage to be named from it"
REFUSED = "its object is linked to nothing and the question was refused"


def answer_of(got) -> tuple[str, str]:
    """(kind, item) of one object's answer: {"kind", "item"}, or one word as
    the first form asked it (an item id, "name" or "none")."""
    if isinstance(got, dict):
        return str(got.get("kind") or "").strip().casefold(), str(got.get("item") or "").strip()
    word = str(got or "").strip()
    return (NAME, "none") if word.casefold() == NAME else ("", word)


def undo(statements: list[dict], items: dict[str, dict]) -> None:
    """A saved chunk's statements as they were before this step: each named
    object back to the unlinked item the passage wrote, each new entity and
    each wait unmarked — so the step can be asked again on a saved run with
    no extraction (`gutenberg_data_pilot.objects_again`)."""
    for st in statements:
        st.pop("waits", None)
        st.pop("new_entity", None)
        x = st.pop("object_named", None)
        if x:
            was = next((iid for iid, it in items.items() if not it.get("qid") and it.get("surface") == x["was"]),
                       None)
            if was is not None:
                st[end_of(st)] = was


def end_of(st: dict) -> str:
    """The key holding the object as the passage gave it: "subject" where a
    reversed pick swapped the ends."""
    return "subject" if (st.get("reversed") or {}).get("how") == "swapped" else "object"


def resolve(text: str, statements: list[dict], items: dict[str, dict], *,
            ask: Callable[[list[dict]], object], calls: list[dict],
            sentence: Callable[[str, int], list[int]], parse: Callable[[str], dict]) -> dict:
    """Every statement's unlinked object named, kept as a new entity, or
    waiting, as above; the chunk's counts: {"asked", "named", "new", "waits"},
    in statements. `sentence`: the offsets of the sentence around an offset;
    `parse`: the answer's JSON object."""
    counts = {"asked": 0, "named": 0, "new": 0, "waits": 0}
    todo: dict[str, list[tuple[dict, str]]] = {}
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
        todo.setdefault(oid, []).append((st, key))
    if not todo:
        return counts
    linked = {iid: it for iid, it in items.items() if it.get("qid")}
    other = {"subject": "object", "object": "subject"}
    ids = {f"o{n}": oid for n, oid in enumerate(todo, 1)}
    asked = sum(len(v) for v in todo.values())
    shown_items = {iid: {"label": it["surface"], **({"description": it["description"]}
                                                   if it.get("description") else {})}
                   for iid, it in linked.items()}

    def surface(i) -> str | None:
        return (items.get(i) or {}).get("surface")
    shown = {}
    for o, oid in ids.items():
        it = items[oid]
        at = sentence(text, it["start"]) if it.get("start") is not None else None
        shown[o] = {"object": it["surface"], **({"sentence": text[at[0]:at[1]]} if at else {}),
                    "statements": [{"subject": surface(st.get("subject")),
                                    "relation": st.get("property_label") or st.get("relation"),
                                    "object": surface(st.get("object"))} for st, _key in todo[oid]]}
    counts["asked"] = asked
    try:
        got = ask([{"role": "system", "content": OBJECT_OF},
                   {"role": "user", "content": f"Passage:\n{text}\n\nItems:\n{json.dumps(shown_items, ensure_ascii=False)}"
                                               f"\n\nObjects:\n{json.dumps(shown, ensure_ascii=False)}"}])
    except Exception as e:   # the model's server refused it (400): each waits, said; anything else raises
        if getattr(e, "status", None) != 400:
            raise
        calls.append({"step": "name objects", "refused": asked, "why": str(getattr(e, "body", e))[:300]})
        for oid, sts in todo.items():
            for st, _key in sts:
                st["waits"] = {"object": items[oid]["surface"], "why": REFUSED}
                counts["waits"] += 1
        return counts
    calls.append({"step": "name objects", "s": got.seconds, "prompt": got.prompt_tokens,
                  "generated": got.completion_tokens, "objects": len(todo), "statements": asked})
    chosen = parse(got.text)
    said = {o: answer_of(chosen.get(o)) for o in ids}
    # each object with the answers it got, so a wait can be read for its cause
    # (München's partial of 1faf1b61: 74 of 78 still waiting, names among them)
    calls[-1]["answers"] = [[items[oid]["surface"], *said[o]] for o, oid in ids.items()]
    for o, oid in ids.items():
        kind, ans = said[o]
        was = items[oid]["surface"]
        for st, key in todo[oid]:
            if ans in linked and ans != st.get(other[key]):
                st[key] = ans
                st["object_named"] = {"was": was, "item": ans, "label": items[ans]["surface"]}
                counts["named"] += 1
            elif kind == NAME and ans not in linked:   # a name said to be the other end: it waits
                st["new_entity"] = {"object": was, "item": oid}
                counts["new"] += 1
            else:
                st["waits"] = {"object": was, "why": NOT_NAMED}
                counts["waits"] += 1
    return counts


def summary(books: list[dict]) -> list[str]:
    """report.md's section: the counts, each apart, then each title named (what
    the passage wrote, the item it was named as), each new entity and each
    statement that waits, for the hand judgment."""
    rows = [(st, {str(it.get("id")): it for it in ch.get("items") or []})
            for b in books for ch in b.get("chunks") or [] for st in ch.get("statements") or []
            if st.get("object_named") or st.get("new_entity") or st.get("waits")]
    if not rows:
        return []
    asked = sum(int((ch.get("objects") or {}).get("asked") or 0) for b in books for ch in b.get("chunks") or [])
    named = [(st, its) for st, its in rows if st.get("object_named")]
    new = [(st, its) for st, its in rows if st.get("new_entity")]
    waits = [(st, its) for st, its in rows if st.get("waits")]
    why = [st["waits"]["why"] for st, _its in waits]
    lines = ["", "## Unlinked objects (2026-12-03)", "",
             f"Asked: {asked:,}. Titles named from the passage: {len(named):,}. "
             f"Titles waiting: {why.count(NOT_NAMED):,}. New entities (proper names nothing links): {len(new):,}. "
             f"Not in the passage, waiting: {why.count(NOT_PLACED):,}."
             + (f" Refused, waiting: {why.count(REFUSED):,}." if REFUSED in why else ""),
             "", ("Names linked again: none sought. The linker searched every item of the passage, with the "
                  "period and kind removal, before it linked these to nothing.")]

    def end(i, its: dict) -> str:
        it = its.get(str(i)) or {}
        return f"{it.get('surface') or i}" + (f" ({it['qid']})" if it.get("qid") else "")

    def subject(st: dict, its: dict) -> str:
        return end(st.get("object") if end_of(st) == "subject" else st.get("subject"), its)

    def prop(st: dict) -> str:
        return str(st.get("property_resolved") or st.get("relation"))
    if named:
        lines += ["", "| subject | property | the passage wrote | named as |", "|---|---|---|---|"]
        for st, its in named:
            x = st["object_named"]
            lines.append(f"| {subject(st, its)} | {prop(st)} | {x['was']} | {end(x['item'], its)} |")
    if new:
        lines += ["", "| subject | property | new entity |", "|---|---|---|"]
        lines += [f"| {subject(st, its)} | {prop(st)} | {st['new_entity']['object']} |" for st, its in new]
    if waits:
        lines += ["", "| subject | property | the object waiting | why |", "|---|---|---|---|"]
        for st, its in waits:
            x = st["waits"]
            lines.append(f"| {subject(st, its)} | {prop(st)} | {x['object']} | {x['why']} |")
    return lines
