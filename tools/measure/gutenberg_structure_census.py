"""THE STRUCTURE DETECTOR MEASURED on many books before anything relies on it
(app/plugins/gutenberg/structure.py; the operator, 2026-12-07). Read only.

For each book — the gutenberg-data selection, `--per-lang` per language,
picked by `--seed` — it writes the roles the detector gives and, for a hand
check, every paragraph it did NOT call body (its role and first words), and
the book's first body paragraphs (where a missed title page or contents
shows). OUT/census.json and OUT/census.md: per language, the books with a
title page, a contents, chapter summaries, and the collections with their
authors.

    python -m tools.measure.gutenberg_structure_census --out /root/measure/structure --langs it --per-lang 30
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

#: words of a paragraph shown for the hand check
SHOWN = 120
#: body paragraphs shown from a book's start
FIRST_BODY = 3


def book_census(record: dict) -> dict:
    from app.plugins.gutenberg import notes, structure
    sections = [tuple(x) for x in record.get("sections") or []]
    r = structure.roles(sections, (record.get("extra") or {}).get("marks"))
    found = notes.find([str(t or "") for _, t in sections])
    marked, first_body = [], []
    for s, (h, t) in enumerate(sections):
        for i, p in enumerate(structure.paragraphs(str(t or ""))):
            role = r.paragraphs[s][i]
            if role != "body":
                marked.append({"section": s, "heading": str(h)[:80], "role": role, "text": p[:SHOWN]})
            elif len(first_body) < FIRST_BODY:
                first_body.append({"section": s, "heading": str(h)[:80], "text": p[:SHOWN]})
    return {"uid": record["uid"], "title": record.get("title"), "lang": record.get("lang"),
            "version": structure.VERSION, "counts": r.counts(), "collection": r.collection,
            "authors": list(r.authors), "marked": marked, "first_body": first_body,
            # the footnotes (app/plugins/gutenberg/notes.py): found, put at their
            # markers, and left — a note no marker took, a marker with no note
            "footnotes": {"version": notes.VERSION, **found.counts(),
                          "shown": [{"label": m.label, "note": found.notes[m.note].text[:SHOWN]}
                                    for m in found.markers[:FIRST_BODY]]}}


def summary(books: list[dict]) -> list[str]:
    by: dict[str, list[dict]] = {}
    for b in books:
        by.setdefault(str(b["lang"]), []).append(b)
    lines = ["# gutenberg structure census", "",
             "| lang | books | title page | contents | chapter summaries | bylines | collections | with notes | "
             "notes inlined | notes left | markers left |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for lang, bs in sorted(by.items()):
        def has(role):
            return sum(1 for b in bs if b["counts"].get(role))
        fn = [b.get("footnotes") or {} for b in bs]
        lines.append(f"| {lang} | {len(bs)} | {has('title_page')} | {has('toc')} | {has('argument')} | "
                     f"{has('byline')} | {sum(b['collection'] for b in bs)} | {sum(1 for f in fn if f.get('notes'))} | "
                     f"{sum(f.get('inlined', 0) for f in fn)} | {sum(f.get('notes_left', 0) for f in fn)} | "
                     f"{sum(f.get('markers_left', 0) for f in fn)} |")
    lines += ["", "## Collections", ""]
    lines += [f"- {b['uid']} {b['title']!r}: {', '.join(b['authors'])}" for b in books if b["collection"]] or ["- none"]
    lines += ["", "## Each book: what is not body, and where its body starts", ""]
    for b in books:
        lines += [f"### {b['uid']} {b['title']!r} ({b['lang']})", ""]
        lines += [f"- [{m['role']}] §{m['section']} {m['heading']!r}: {m['text']!r}" for m in b["marked"]]
        lines += [f"- [body starts] §{m['section']} {m['heading']!r}: {m['text']!r}" for m in b["first_body"]]
        f = b.get("footnotes") or {}
        if f.get("notes") or f.get("markers_left"):
            lines.append(f"- [footnotes] {f['notes']} notes, {f['inlined']} at their markers, "
                         f"{f['notes_left']} left, {f['markers_left']} markers with no note")
            lines += [f"- [footnote {x['label']}] {x['note']!r}" for x in f.get("shown") or []]
        lines.append("")
    return lines


def _norm(s: str) -> str:
    """The words alone, as a quote typed by hand gives them: no markup, no
    note markers ("Vomero[76]"), no punctuation (’ and ', « and ")."""
    s = re.sub(r"\[\w{1,4}\]|\^\{\w{1,4}\}|[\u200b-\u200d\ufeff]", "", s)
    return " ".join(re.findall(r"[^\W_]+", s.casefold()))


def check(expected: dict, records: list[dict]) -> dict:
    """München's hand check (tools/measure/gutenberg_structure_expected.json)
    against the roles given now: per finding, the role of the first
    paragraph that starts with its words (else contains them). `not:X`
    holds when the role is not X. Returns the passed, the failed with what
    was given, and the findings no paragraph matched."""
    from app.plugins.gutenberg import structure
    by_book = {str(r["uid"]).split(":")[-1]: r for r in records}
    paras: dict[str, list[tuple[str, str]]] = {}
    out = {"passed": [], "failed": [], "unmatched": [], "collection": []}
    for book, words, want in expected.get("roles", []):
        rec = by_book.get(str(book))
        if rec is None:
            continue
        if book not in paras:
            secs = [tuple(x) for x in rec.get("sections") or []]
            r = structure.roles(secs, (rec.get("extra") or {}).get("marks"))
            paras[book] = [(r.paragraphs[s][i], _norm(p)) for s, (h, t) in enumerate(secs)
                           for i, p in enumerate(structure.paragraphs(str(t or "")))]
        w = _norm(words)
        hit = next((x for x in paras[book] if x[1].startswith(w)), None) or \
            next((x for x in paras[book] if w in x[1]), None)
        if hit is None:
            out["unmatched"].append([book, words, want])
            continue
        ok = hit[0] != want[4:] if want.startswith("not:") else hit[0] == want
        (out["passed"] if ok else out["failed"]).append([book, words, want, hit[0]])
    for book, want in expected.get("collection", []):
        rec = by_book.get(str(book))
        if rec is not None:
            got = structure.roles([tuple(x) for x in rec.get("sections") or []],
                                  (rec.get("extra") or {}).get("marks")).collection
            out["collection"].append([book, want, got])
    return out


def records_of_epubs(paths: list[Path]) -> list[dict]:
    """Records as parser 13 makes them, from EPUBs at hand (a measurement
    away from the node): uid, sections and `extra.marks`."""
    from app.plugins.gutenberg import pg_epub
    out = []
    for p in paths:
        secs, _, marks = pg_epub.sections_marked(p)
        n = re.sub(r"\D", "", p.stem.split("-")[0])
        out.append({"uid": f"gutenberg:{n}", "title": p.stem, "lang": "it",
                    "sections": [list(x) for x in secs], "extra": {"marks": marks} if marks else {}})
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--collection", default="gutenberg")
    p.add_argument("--langs", default="it")
    p.add_argument("--per-lang", type=int, default=30)
    p.add_argument("--seed", default="gutenberg-structure-census-1")
    p.add_argument("--epubs", type=Path, nargs="*", help="read these EPUBs instead of the node's records")
    p.add_argument("--expect", type=Path, help="München's hand check to verify (gutenberg_structure_expected.json)")
    a = p.parse_args(argv)
    if a.epubs:
        recs = records_of_epubs(a.epubs)
        return _report(a, recs, [book_census(r) for r in recs])
    from app.node.node_create import _default_root
    from app.pack import records as pack_records
    from tools.measure import gutenberg_data_pilot as pilot
    from app.engines import collections as collections_mod
    from app.plugins.gutenberg import structure
    root = a.root or _default_root()
    corpus = Path(collections_mod.by_name(a.collection).corpus_dir)
    chosen = pilot.books(root, a.collection, seed=a.seed, n=a.per_lang)
    books, recs = [], []
    for lang in [x for x in a.langs.split(",") if x]:
        for b in chosen.get(lang, []):
            rec = pack_records.read_fields(Path(b["part"]), b["uid"],
                                           ("uid", "native_id", "title", "lang", "sections", "extra"))
            extra = dict(rec.get("extra") or {})
            if not extra.get("marks"):          # parser 12's record: the marks read from its EPUB (B2)
                marks = structure.marks_at_read(corpus / str(rec["native_id"]), rec["native_id"],
                                                rec.get("sections") or [])
                if marks:
                    extra["marks"] = marks
            rec = {**rec, "extra": extra}
            recs.append(rec)
            books.append(book_census(rec))
    return _report(a, recs, books)


def _report(a, recs: list[dict], books: list[dict]) -> int:
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "census.json").write_text(json.dumps(books, ensure_ascii=False, indent=1), encoding="utf-8")
    text = "\n".join(summary(books))
    (a.out / "census.md").write_text(text, encoding="utf-8")
    print("\n".join(text.splitlines()[:4 + len({b['lang'] for b in books})]))
    if a.expect:
        got = check(json.loads(a.expect.read_text(encoding="utf-8")), recs)
        (a.out / "expect.json").write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
        n = len(got["passed"]) + len(got["failed"])
        print(f"\nMünchen's findings: {len(got['passed'])} of {n} hold, {len(got['unmatched'])} not found")
        for book, words, want, role in got["failed"]:
            print(f"  FAIL {book} {words!r}: want {want}, got {role}")
        for book, want, have in got["collection"]:
            print(f"  collection {book}: want {want}, got {have}{'' if want == have else '  FAIL'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
