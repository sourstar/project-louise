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
from pathlib import Path

#: words of a paragraph shown for the hand check
SHOWN = 120
#: body paragraphs shown from a book's start
FIRST_BODY = 3


def book_census(record: dict) -> dict:
    from app.plugins.gutenberg import structure
    sections = [tuple(x) for x in record.get("sections") or []]
    r = structure.roles(sections)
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
            "authors": list(r.authors), "marked": marked, "first_body": first_body}


def summary(books: list[dict]) -> list[str]:
    by: dict[str, list[dict]] = {}
    for b in books:
        by.setdefault(str(b["lang"]), []).append(b)
    lines = ["# gutenberg structure census", "",
             "| lang | books | title page | contents | chapter summaries | bylines | collections |",
             "|---|---|---|---|---|---|---|"]
    for lang, bs in sorted(by.items()):
        def has(role):
            return sum(1 for b in bs if b["counts"].get(role))
        lines.append(f"| {lang} | {len(bs)} | {has('title_page')} | {has('toc')} | {has('argument')} | "
                     f"{has('byline')} | {sum(b['collection'] for b in bs)} |")
    lines += ["", "## Collections", ""]
    lines += [f"- {b['uid']} {b['title']!r}: {', '.join(b['authors'])}" for b in books if b["collection"]] or ["- none"]
    lines += ["", "## Each book: what is not body, and where its body starts", ""]
    for b in books:
        lines += [f"### {b['uid']} {b['title']!r} ({b['lang']})", ""]
        lines += [f"- [{m['role']}] §{m['section']} {m['heading']!r}: {m['text']!r}" for m in b["marked"]]
        lines += [f"- [body starts] §{m['section']} {m['heading']!r}: {m['text']!r}" for m in b["first_body"]]
        lines.append("")
    return lines


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--collection", default="gutenberg")
    p.add_argument("--langs", default="it")
    p.add_argument("--per-lang", type=int, default=30)
    p.add_argument("--seed", default="gutenberg-structure-census-1")
    a = p.parse_args(argv)
    from app.louise import _default_root
    from app.pack import records as pack_records
    from tools.measure import gutenberg_data_pilot as pilot
    root = a.root or _default_root()
    chosen = pilot.books(root, a.collection, seed=a.seed, n=a.per_lang)
    books = []
    for lang in [x for x in a.langs.split(",") if x]:
        for b in chosen.get(lang, []):
            rec = pack_records.read_fields(Path(b["part"]), b["uid"], ("uid", "title", "lang", "sections"))
            books.append(book_census(rec))
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "census.json").write_text(json.dumps(books, ensure_ascii=False, indent=1), encoding="utf-8")
    text = "\n".join(summary(books))
    (a.out / "census.md").write_text(text, encoding="utf-8")
    print("\n".join(text.splitlines()[:6 + len({b['lang'] for b in books})]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
