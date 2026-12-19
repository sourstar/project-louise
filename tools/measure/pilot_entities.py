"""THE PILOT'S ENTITIES ACROSS CHUNKS AND BOOKS (the operator, 2026-12-02,
"9. Do it but monitor the effort", pieces b, c and d).

(b) ONE SENSE PER DISCOURSE (Gale, Church & Yarowsky, 1992: a word keeps
one sense within a text), measured in SHADOW: every mention is still searched
and linked; each chunk counts where the book's earlier link of the same name
(`fts.name_key`) agrees, disagrees, or would have linked what the model left
unlinked, and the seconds reusing it would have saved (the chunk's search
and link seconds shared over its items). Only a QID is remembered, never a
"none". Turning it on is the operator's decision on these numbers.

(c) POTENTIAL ENTITIES — what the books name that Wikidata does not hold, or
not by that name — written down at three trust levels, each mention kept
(chunk, offsets, description):
  1 "placed": an item placed in the passage and left unlinked;
  2 "not in passage": an item whose label the passage does not hold (the
    extraction's, dropped from the statements, kept here);
  3 "implied": an item the passage implies without naming it (a compound's
    kind, an event's class) and left unlinked.
A name (`fts.name_key`) and a type are one entity within a book; its level
is its most trusted mention's.

(d) GROUPS BY GUTENBERG'S OWN SUBJECTS: books sharing an LCSH heading (its
main term, before " -- ") or an LCC class are one group, and a group's
potential entities met in more than one of its books are merged — resolved
in a SECOND PASS over the finished books, sorted, so the result does not
depend on the order the books were read. No model call: the first cut,
by name and type; asking the model which merge is right is the next step,
measured on these counts.

Only the books' own catalogue entries and texts are read (CLAUDE.md, the
fundamental rule). Every output is under the run's folder.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

POTENTIAL_FILE = "potential.json"
GROUPS_FILE = "groups.json"
LEVELS = ("placed", "not in passage", "implied")


def _key(surface: str) -> str:
    from app.store import fts
    return fts.name_key(surface)


# ---- (b) one sense per book, in shadow -----------------------------------------

def one_sense(sense: dict[str, str], items: list[dict], calls: list[dict], search_s: float) -> dict:
    """One chunk against the book's earlier links (`sense`, name -> QID,
    updated here with the chunk's new names)."""
    searched = [i for i in items if not i.get("before") and i.get("surface")]
    per_search = search_s / len(searched) if searched else 0.0
    linking = [c for c in calls if c.get("step") in {"link", "link+pick"} and "s" in c]
    n = sum(c.get("items", 0) for c in linking)
    per_link = sum(c["s"] for c in linking) / n if n else 0.0
    out = {"known": 0, "agree": 0, "disagree": 0, "would_link": 0, "s_saved": 0.0}
    fresh: dict[str, str] = {}
    for it in searched:
        k = _key(it["surface"])
        if k in sense:
            out["known"] += 1
            q = it.get("qid")
            out["agree" if q == sense[k] else "would_link" if q is None else "disagree"] += 1
            out["s_saved"] += per_search + per_link
        elif it.get("qid") and k:
            fresh.setdefault(k, it["qid"])
    sense.update(fresh)
    out["s_saved"] = round(out["s_saved"], 3)
    return out


# ---- (c) potential entities ----------------------------------------------------

def potential(book: dict) -> list[dict]:
    """A book's potential entities, one per name and type, each mention kept."""
    found: dict[tuple[str, str], dict] = {}

    def add(surface, typ, level, mention):
        k = (_key(surface), str(typ or ""))
        if not k[0]:
            return
        e = found.setdefault(k, {"name": surface, "type": typ, "level": level, "mentions": []})
        if LEVELS.index(level) < LEVELS.index(e["level"]):
            e["level"] = level
        e["mentions"].append({"level": level, **mention})
    for ch in book.get("chunks") or []:
        for it in ch.get("items") or []:
            if it.get("qid") or it.get("before"):
                continue
            level = "implied" if it.get("implied") else "placed" if it.get("start") is not None else None
            if level:
                add(it["surface"], it.get("type"), level,
                    {"chunk_id": ch["chunk_id"], "start": it.get("start"), "end": it.get("end"),
                     "description": it.get("description")})
        for it in ch.get("unplaced") or []:
            add(it["label"], it.get("type"), "not in passage",
                {"chunk_id": ch["chunk_id"], "start": None, "end": None, "description": it.get("description")})
    return sorted(found.values(), key=lambda e: (LEVELS.index(e["level"]), _key(e["name"]), str(e["type"] or "")))


def write_potential(out: Path, paths: list[Path]) -> dict:
    """OUT/potential.json: every book's potential entities, and the counts."""
    t0 = time.monotonic()
    books = {str(p.relative_to(out)): potential(json.loads(p.read_text(encoding="utf-8"))) for p in paths}
    counts = {lv: {"entities": 0, "mentions": 0} for lv in LEVELS}
    for ents in books.values():
        for e in ents:
            counts[e["level"]]["entities"] += 1
            counts[e["level"]]["mentions"] += len(e["mentions"])
    doc = {"levels": counts, "books": books}
    path = out / POTENTIAL_FILE
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return {**doc, "seconds": round(time.monotonic() - t0, 3), "bytes": path.stat().st_size}


# ---- (d) groups by Gutenberg's subjects, the second pass -----------------------

def subjects_of(record: dict) -> dict:
    """The book's own headings (LCSH) and classes (LCC), from its record."""
    by = (record.get("extra") or {}).get("subjects_by_scheme") or {}
    return {"LCSH": list(by.get("LCSH") or record.get("subjects") or []), "LCC": list(by.get("LCC") or [])}


def group_keys(subjects: dict | None) -> list[str]:
    """A book's groups: each LCSH heading's main term, each LCC class."""
    s = subjects or {}
    keys = {f"LCSH: {str(h).split(' -- ')[0].strip()}" for h in s.get("LCSH") or [] if str(h).strip()}
    keys |= {f"LCC: {str(c).strip()}" for c in s.get("LCC") or [] if str(c).strip()}
    return sorted(keys)


def write_groups(out: Path, paths: list[Path]) -> dict:
    """OUT/groups.json: the groups of two books or more, each with the
    potential entities met in more than one of its books."""
    t0 = time.monotonic()
    books = {str(p.relative_to(out)): json.loads(p.read_text(encoding="utf-8")) for p in paths}
    members: dict[str, list[str]] = {}
    for rel, b in sorted(books.items()):
        for g in group_keys(b.get("subjects")):
            members.setdefault(g, []).append(rel)
    ents = {rel: potential(b) for rel, b in books.items()}
    groups = []
    for g, rels in sorted(members.items()):
        if len(rels) < 2:
            continue
        merged: dict[tuple[str, str], dict] = {}
        for rel in rels:
            for e in ents[rel]:
                k = (_key(e["name"]), str(e["type"] or ""))
                m = merged.setdefault(k, {"name": e["name"], "type": e["type"], "level": e["level"], "books": [],
                                          "mentions": 0})
                m["books"].append(rel)
                m["mentions"] += len(e["mentions"])
                if LEVELS.index(e["level"]) < LEVELS.index(m["level"]):
                    m["level"] = e["level"]
        shared = sorted((m for m in merged.values() if len(m["books"]) > 1),
                        key=lambda m: (-len(m["books"]), _key(m["name"])))
        groups.append({"group": g, "books": rels, "shared_entities": shared})
    doc = {"groups": groups, "books_without_subjects": sorted(r for r, b in books.items() if not b.get("subjects"))}
    path = out / GROUPS_FILE
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return {**doc, "seconds": round(time.monotonic() - t0, 3), "bytes": path.stat().st_size}
