"""DIAGNOSTIC (read-only): what a step-sister's readings of PAPYRI say about
their writing (the operator, 2026-12-17: "Check if the texts of the same kind
of artifacts show a corrupted text without hitting the limit. Check only other
Papyrus at first"). Two papyri looped to max_tokens transcribing hieratic and
demotic the describer cannot read (Louvre N 3156, E 20418 bis); this asks
whether the papyri that read WHOLE carry the same failure, shorter: a script
misnamed, a quotation the figure cannot support, a run of filler.

  python tools/measure/papyrus_readings.py louvre-described [--root DIR] [--match papyrus]

A record is a papyrus where its title, or any string of its `extra`, contains
`--match` (case-folded; "papyrus" is the word in English and French). One
JSON line per figure on stdout, its record's own words about its writing (any
`extra` key naming an inscription or a script) beside what the reading says;
the totals on stderr. Nothing is written.

What a line flags, for a person to read, never a verdict:
  * `scripts`: the scripts the reading names (Greek, Arabic, hieratic, …);
  * `quotes`: the strings it quotes, and `quoted_chars`;
  * `illegible`: how often it says "illegible";
  * `run`: the longest run of one unit repeated back to back (unit 1–40
    characters, `run_unit`), the loop's signature below the limit;
  * `blocks`: characters per non-Latin Unicode block (Arabic, Greek, Coptic,
    Hebrew, Egyptian hieroglyphs, …).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

SCRIPTS = re.compile(r"\b(greek|arabic|latin|hebrew|aramaic|coptic|syriac|cyrillic|hieroglyph\w*|"
                     r"hieratic|demotic|egyptian|cuneiform|chinese|cursive|runic)\b", re.I)
QUOTE = re.compile(r"[\"“«]([^\"”»]{1,400})[\"”»]")
INSCRIPTION_KEY = re.compile(r"inscri|criture|script|marks|text", re.I)


def longest_run(text: str, max_unit: int = 40) -> tuple[int, str]:
    """The longest run of one unit repeated back to back: (repeats, unit)."""
    best, best_unit = 1, ""
    n = len(text)
    for size in range(1, max_unit + 1):
        i = 0
        while i + 2 * size <= n:
            unit = text[i:i + size]
            if not unit.strip():
                i += 1
                continue
            k = 1
            while text[i + k * size:i + (k + 1) * size] == unit:
                k += 1
            if k > best:
                best, best_unit = k, unit
            i += max(1, (k - 1) * size) if k > 1 else 1
    return best, best_unit


def blocks(text: str) -> dict[str, int]:
    c: Counter[str] = Counter()
    for ch in text:
        if ord(ch) < 0x250 or not ch.strip():
            continue
        try:
            name = unicodedata.name(ch)
        except ValueError:
            name = "UNNAMED"
        c[name.split()[0]] += 1
    return dict(c.most_common())


def strings(x: Any) -> Iterator[str]:
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)


def is_match(rec: dict[str, Any], word: str) -> bool:
    if word in str(rec.get("title") or "").casefold():
        return True
    return any(word in s.casefold() for s in strings(rec.get("extra") or {}))


def record_writing(rec: dict[str, Any]) -> dict[str, Any]:
    """What the record itself states about its writing."""
    return {k: v for k, v in (rec.get("extra") or {}).items() if INSCRIPTION_KEY.search(k)}


def flags(text: str) -> dict[str, Any]:
    quotes = QUOTE.findall(text)
    run, unit = longest_run(text)
    return {"words": len(text.split()),
            "scripts": sorted({m.lower() for m in SCRIPTS.findall(text)}),
            "quotes": quotes[:12], "quoted_chars": sum(len(q) for q in quotes),
            "illegible": len(re.findall(r"illegib", text, re.I)),
            "run": run, "run_unit": unit, "blocks": blocks(text)}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="the step-sister (met-described, louvre-described)")
    ap.add_argument("--root", default=None)
    ap.add_argument("--match", default="papyrus")
    a = ap.parse_args(argv)
    from app.engines import collections as collections_mod
    from app.hold import collection as col, read_run, seed
    from app.pack import records
    from app.plugins.step import source as step_source
    from app.hold import figures as figs_mod
    from app.node.node_create import _default_root
    root = Path(a.root or _default_root())
    her = collections_mod.by_name(a.name)
    if her is None:
        print(f"no collection named {a.name}", file=sys.stderr)
        return 2
    corpus = Path(her.corpus_dir)
    codex = col.read(root, a.name)
    source = col.step_source(root, codex)
    ids = seed.snapshot_ids(root, source)
    snapshot = ids[-1] if ids else codex.step_of["snapshot"]
    shards, d, renditions, _sliced = read_run._snapshot_parts(root, source, snapshot)
    word = a.match.casefold()
    tot: Counter[str] = Counter()
    for s in shards:
        for rec in records.iter_records(d / s.path):
            if not is_match(rec, word):
                continue
            tot["records"] += 1
            smaller = renditions(rec) if renditions is not None else set()
            seen: set[str] = set()
            for f in rec.get("figures") or []:
                sha = figs_mod.bare(f["hash"])
                if not f.get("carried") or sha in seen or f.get("seq") in smaller:
                    continue
                seen.add(sha)
                tot["figures"] += 1
                p = corpus / step_source.reading_path(step_source.native_id(rec["uid"], sha))
                try:
                    r = json.loads(p.read_bytes())
                except (OSError, ValueError):
                    tot["unread"] += 1
                    continue
                tot["readings"] += 1
                text = r.get("text") or ""
                fl = flags(text)
                tot["names a script"] += bool(fl["scripts"])
                tot["quotes"] += bool(fl["quotes"])
                tot["says illegible"] += bool(fl["illegible"])
                tot["run >= 5"] += fl["run"] >= 5
                tot["non-Latin characters"] += bool(fl["blocks"])
                print(json.dumps({"uid": rec["uid"], "figure": sha[:12], "title": rec.get("title"),
                                  "record_writing": record_writing(rec), **fl,
                                  "text": text}, ensure_ascii=False))
    print(json.dumps(dict(tot), ensure_ascii=False), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
