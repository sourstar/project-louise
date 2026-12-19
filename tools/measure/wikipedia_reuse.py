"""How much of Wikipedia's archive layer can keep its vectors? (STATUS
2026-12-13; the operator: "Reembed wikipedia articles tables, reembed
outdated articles, reuse the vectors belongings to the unchanged parts".)

Layer 1 holds the Upstash archive's paragraphs (June 2024), one row per
paragraph, each with its vector. The collection's dump holds the article's
current revision whole: its tables, infobox, categories, references, and
two years of edits. The plan keeps an archive paragraph — text and vector —
where the current revision still says it, and embeds only what is new or
changed. This measures, on a seeded sample of English layer-1 articles,
what that rule keeps.

A row is UNCHANGED where its text is found in the current revision's prose
as our dump parser cleans it (`wikitext.parse_all`). Two strengths, because
Upstash's cleaner is not ours and a difference of cleaning reads as a change:
  strict  NFKC, whitespace collapsed, case KEPT — the kept row then says
          exactly what the current revision says (the rule the plan can use);
  loose   NFKC, lower case, letters and digits only — a bound: how much a
          difference of cleaning (punctuation, a rendered template) costs.
What is not found is re-embedded; the rule errs toward embedding.
And EXACT, what a vector needs (operator, 2026-12-13, "C": the pages the
archive covered cut as it cut them, a paragraph with its title): a row
that IS one of our paragraphs, byte for byte, on two cuts of our prose
(blank lines; lines).

Read-only. The dump's streams are read by their byte range from the
multistream index (stream_index), decompressed in memory: no staging copy.

  python tools/measure/wikipedia_reuse.py DUMP OUT [--n 500] [--seed tables-1]
         [--collection wikipedia] [--threads 8]
"""
from __future__ import annotations

import argparse
import bz2
import json
import random
import re
import statistics
import sys
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

#: the archive's snapshot (Upstash `wikipedia-2024-06`): a revision before it
#: may be the text the archive read; one after it is certainly newer
ARCHIVE_MONTH = "2024-06"
_WS = re.compile(r"\s+")
_NOT_WORD = re.compile(r"[\W_]+", re.UNICODE)


def norm_strict(s: str) -> str:
    return _WS.sub(" ", unicodedata.normalize("NFKC", s or "")).strip()


def norm_loose(s: str) -> str:
    return _NOT_WORD.sub("", unicodedata.normalize("NFKC", s or "").lower())


def compare(rows: list[str], prose: str) -> dict[str, Any]:
    """Per archive row, whether the current prose still holds it; and the
    characters the plan embeds: the prose not covered by a kept row."""
    strict, loose = norm_strict(prose), norm_loose(prose)
    kept_s = [bool(r.strip()) and norm_strict(r) in strict for r in rows]
    kept_l = [bool(r.strip()) and bool(norm_loose(r)) and norm_loose(r) in loose for r in rows]
    chars = [len(r) for r in rows]
    kept_chars = sum(c for c, k in zip(chars, kept_s) if k)
    out = {"rows": len(rows), "kept_strict": sum(kept_s), "kept_loose": sum(kept_l),
           "row_chars": sum(chars), "kept_chars_strict": kept_chars,
           "prose_chars": len(prose), "embed_chars_strict": max(0, len(prose) - kept_chars)}
    # EXACT (operator, 2026-12-13, "C"): a vector carries only for a chunk
    # whose text is byte for byte the held one's (06 §6.3, the text hash).
    # Cut per paragraph with the title in front, an archive row's chunk is
    # `title\nrow` and ours `title\nparagraph`: it carries where the row IS
    # one of our paragraphs. Two cuts of our prose: on blank lines, on lines.
    for name, sep in (("blank", "\n\n"), ("nl", "\n")):
        paras = {q.strip() for q in prose.split(sep) if q.strip()}
        hit = [bool(r) and r in paras for r in rows]
        kept = sum(c for c, k in zip(chars, hit) if k)
        out[f"kept_exact_{name}"] = sum(hit)
        out[f"kept_chars_exact_{name}"] = kept
        out[f"embed_chars_exact_{name}"] = max(0, len(prose) - kept)
    return out


def pages_of(stream: bytes) -> dict[str, ET.Element]:
    """The `<page>` elements of one decompressed multistream stream, by id."""
    root = ET.fromstring(b"<root>" + stream + b"</root>")
    return {(p.findtext("id") or "").strip(): p for p in root.iter("page")}


def read_page(dump: Path, start: int, end: int, page_id: int) -> ET.Element | None:
    with open(dump, "rb") as f:
        f.seek(start)
        data = f.read(end - start) if end else f.read()
    return pages_of(bz2.decompress(data)).get(str(page_id))


def summarise(results: list[dict]) -> dict[str, Any]:
    found = [r for r in results if r.get("found") and not r.get("redirect")]
    if not found:
        return {"articles": len(results), "found": 0}
    rows = sum(r["rows"] for r in found)

    def share(key: str) -> float:
        return sum(r[key] for r in found) / rows if rows else 0.0
    return {
        "articles": len(results), "found": len(found),
        "not_found": sum(1 for r in results if not r.get("found")),
        "redirects": sum(1 for r in results if r.get("redirect")),
        "rows": rows, "rows_kept_strict": share("kept_strict"), "rows_kept_loose": share("kept_loose"),
        "articles_all_kept_strict": sum(1 for r in found if r["rows"] and r["kept_strict"] == r["rows"]) / len(found),
        "articles_none_kept_strict": sum(1 for r in found if r["kept_strict"] == 0) / len(found),
        "embed_share_of_prose_strict": (sum(r["embed_chars_strict"] for r in found)
                                        / max(1, sum(r["prose_chars"] for r in found))),
        "median_embed_chars_strict": statistics.median(r["embed_chars_strict"] for r in found),
        "median_prose_chars": statistics.median(r["prose_chars"] for r in found),
        **{f"rows_kept_exact_{n}": share(f"kept_exact_{n}") for n in ("blank", "nl")
           if all(f"kept_exact_{n}" in r for r in found)},
        **{f"embed_share_of_prose_exact_{n}": (sum(r[f"embed_chars_exact_{n}"] for r in found)
                                               / max(1, sum(r["prose_chars"] for r in found)))
           for n in ("blank", "nl") if all(f"embed_chars_exact_{n}" in r for r in found)},
        "sums": {k: sum(r.get(k, 0) for r in found)
                 for k in ("prose_chars", "row_chars", "kept_chars_strict", "embed_chars_strict",
                           "kept_chars_exact_blank", "kept_chars_exact_nl")},
        "revised_before_archive": sum(1 for r in found if (r.get("revised") or "") < ARCHIVE_MONTH) / len(found),
        "with_table": sum(1 for r in found if r.get("tables")) / len(found),
    }


# --------------------------------------------------------------------------
# on the node

def sample(c: Any, n: int, seed: str) -> list[Any]:
    from tools.measure import kin_coarse as kc
    from app.plugins.wikipedia import ids
    con = kc._ro(c)
    try:
        rows = con.execute("SELECT uid, native_id, path FROM documents WHERE lang = 'en' AND error IS NULL "
                           "AND CAST(native_id AS INTEGER) < ?", (ids.DUMP_BASE,)).fetchall()
    finally:
        con.close()
    rows.sort(key=lambda r: int(r["native_id"]))
    return random.Random(seed).sample(rows, min(n, len(rows)))


def one(c: Any, dump: Path, index_pack: Path, row: Any) -> dict[str, Any]:
    from app.plugins.base import DocRef
    from app.plugins.wikipedia import ids, stream_index, wikitext
    page_id = ids.decode_native_id(int(row["native_id"]))[1]
    out: dict[str, Any] = {"uid": row["uid"], "page_id": page_id}
    raw = c.plugin_instance().fetch(DocRef(source_id=c.plugin, native_id=row["native_id"],
                                           locator=row["path"], extra={}))
    data = raw.data if raw.data is not None else Path(raw.path).read_bytes()
    from app.plugins.wikipedia.source import _split_raw
    own, _ = _split_raw(data)
    archive_rows = [r.get("text") or "" for r in json.loads(own.decode("utf-8"))]
    span = stream_index.lookup(index_pack, page_id)
    page = read_page(dump, span[0], span[1], page_id) if span else None
    if page is None:
        return {**out, "found": False}
    text = page.findtext("revision/text") or ""
    out.update(found=True, revised=(page.findtext("revision/timestamp") or "").strip(),
               redirect=page.find("redirect") is not None, tables=text.count("{|"))
    if out["redirect"]:
        return out
    prose = "\n\n".join(body for _, body in wikitext.parse_all(text)["sections"] if body)
    return {**out, **compare(archive_rows, prose)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="wikipedia_reuse", description=__doc__.split("\n\n")[0])
    ap.add_argument("dump", type=Path, help="the collection's enwiki …-pages-articles-multistream.xml.bz2")
    ap.add_argument("out", type=Path)
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--seed", default="tables-1")
    ap.add_argument("--collection", default="wikipedia")
    ap.add_argument("--threads", type=int, default=8)
    a = ap.parse_args(argv)
    from app.engines import collections as collections_mod
    from app.plugins.wikipedia import stream_index
    c = collections_mod.by_name(a.collection)
    if c is None:
        raise SystemExit(f"not held here: {a.collection}")
    pack = stream_index.ensure(stream_index.index_of(a.dump))
    rows = sample(c, a.n, a.seed)

    def safe(r: Any) -> dict[str, Any]:
        try:
            return one(c, a.dump, pack, r)
        except Exception as e:   # noqa: BLE001 — counted, never silent
            return {"uid": r["uid"], "found": False, "error": f"{type(e).__name__}: {e}"}
    with ThreadPoolExecutor(a.threads) as pool:
        results = list(pool.map(safe, rows))
    a.out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in results) + "\n", encoding="utf-8")
    errors = [r for r in results if r.get("error")]
    print(json.dumps({**summarise(results), "errors": len(errors)}, indent=1))
    for r in errors[:10]:
        print("error:", r["uid"], r["error"], file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
