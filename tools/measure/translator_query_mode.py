"""MEASUREMENT (not product code): the query translator in QUERY MODE — MADLAD
or the mode's 35B chat model (operator, 2026-12-08, choice C: "measure, then
choose"; docs/notes/translator-choice.md, "2026-12-08: the 35B in query mode").

Runs in the app container on the node, in query mode, through the PRODUCT's
own calls — nothing re-implemented:

  madlad-now   `app/translate.translate`, every target MADLAD knows in one
               batch (`language_plan._translations`, Quality: today's path);
  chat-<model> `app/llm.translate_query`, one prompt, JSON out (what the
               Speed switch sends today, and what choice B would send).

Each query of the live re-check (`--queries`: its live_results.jsonl, or any
JSONL of qid / query / lang; the re-check's SAMPLE rows skipped, as
translator_choice_build.py skips them) is translated by both, in alternating
order (even queries MADLAD first, odd the chat model first), into two sets:

  gutenberg    October's targets — en, fr, fi, de and zh, ja, ko, never the
               query's own language. These rows go through
               translator_choice_build / _search / _score unchanged: the
               paired MRR table against the re-check's own vector leg,
               which is the same for every translator.
  node         the targets an Ask over every collection the node holds goes
               out in NOW: each collection's main languages
               (`language_plan.main_languages`) and CJK's three where a
               collection has a cjk index. Timed only: what a question pays.

Output in --out DIR, one JSON line per query, `{"qid", "translations", "s",
"targets"}` — translator_choice_build's and translator_choice_score
--times' format:
  q_madlad-now.jsonl, q_chat-<model>.jsonl            (gutenberg)
  q_madlad-now-node.jsonl, q_chat-<model>-node.jsonl  (node)
Resumable: a qid already in a file is not asked again. Both models are
warmed first, untimed. `touch DIR/STOP` ends the run after the query in
flight. The node is measured as it is deployed (docs/notes/measuring.md §6):
query mode, nothing else asked of the chat model meanwhile.

    python -m tools.measure.translator_query_mode --queries live_results.jsonl --out DIR [--limit N]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

#: October's targets (translator-choice.md "Query translation"): gutenberg's
#: main languages at translate_share 0.90 and CJK's three
GUTENBERG_TARGETS = ("en", "fr", "fi", "de", "zh", "ja", "ko")

Translator = Callable[[str, list[str]], dict[str, str]]


def queries(path: Path) -> Iterator[dict]:
    """The re-check's queries: qid, query, lang; SAMPLE rows skipped."""
    for line in path.open(encoding="utf-8"):
        if not line.strip():
            continue
        r = json.loads(line)
        if str(r.get("qid", "")).startswith("SAMPLE") or not r.get("query"):
            continue
        yield {"qid": r["qid"], "query": r["query"], "lang": r.get("lang") or ""}


def gutenberg_targets(lang: str) -> list[str]:
    """October's targets, never the query's own language (05 §5.2)."""
    return [t for t in GUTENBERG_TARGETS if t != lang]


def node_targets(collections: Iterable) -> list[str]:
    """What an Ask over `collections` goes out in now: each one's main
    languages, and CJK's three where it has a cjk index (`language_plan.plan`)."""
    from app.store import config, fts
    from app.ask import language_plan
    out: set[str] = set()
    for c in collections:
        try:
            out |= set(language_plan.main_languages(c))
            if "cjk" in fts.existing_groups(c):
                out |= set(config.CJK_LANGS)
        except Exception as e:   # noqa: BLE001 — one unreadable collection is said, not fatal
            sys.stderr.write(f"{getattr(c, 'name', c)}: main languages unread ({type(e).__name__}: {e})\n")
    return sorted(out)


def madlad(query: str, targets: list[str]) -> dict[str, str]:
    """The translation model, as `language_plan._translations` asks it."""
    from app.engines import translate as mt
    with mt.speed(False):
        known = mt.languages()
        ask = [t for t in targets if t in known]
        got = mt.translate([(query, t) for t in ask]) if ask else []
    return {t: v for t, v in zip(ask, got) if v}


def chat(query: str, targets: list[str]) -> dict[str, str]:
    """The mode's chat model, as Speed asks it (`llm.translate_query`)."""
    from app.engines import llm
    return llm.translate_query(query, targets)


def done_qids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    out = set()
    for line in path.open(encoding="utf-8"):
        try:
            out.add(json.loads(line)["qid"])
        except (ValueError, KeyError):
            continue                                   # a line cut by a stop: asked again
    return out


def timed(fn: Translator, query: str, targets: list[str],
          clock: Callable[[], float] = time.perf_counter) -> tuple[dict[str, str], float]:
    t0 = clock()
    try:
        got = fn(query, targets)
    except Exception as e:   # noqa: BLE001 — a failed call is a row too: no translations
        sys.stderr.write(f"{getattr(fn, '__name__', fn)}: {type(e).__name__}: {e}\n")
        got = {}
    return got, round(clock() - t0, 3)


def run(qs: Iterable[dict], out: Path, translators: dict[str, Translator], node: list[str],
        *, limit: int | None = None, clock: Callable[[], float] = time.perf_counter) -> int:
    """Each query through every translator, alternating their order, into the
    gutenberg and node target sets; returns how many queries were asked."""
    out.mkdir(parents=True, exist_ok=True)
    names = list(translators)
    files = {(n, s): out / f"q_{n}{'-node' if s == 'node' else ''}.jsonl" for n in names for s in ("g", "node")}
    done = {k: done_qids(p) for k, p in files.items()}
    asked = 0
    handles = {k: p.open("a", encoding="utf-8") for k, p in files.items()}
    try:
        for i, q in enumerate(qs):
            if limit is not None and asked >= limit:
                break
            if (out / "STOP").exists():
                sys.stderr.write("STOP: ended\n")
                break
            order = names if i % 2 == 0 else names[::-1]
            todo = [(n, s) for n in order for s in ("g", "node") if q["qid"] not in done[(n, s)]]
            if not todo:
                continue
            for n, s in todo:
                targets = gutenberg_targets(q["lang"]) if s == "g" else [t for t in node if t != q["lang"]]
                got, secs = timed(translators[n], q["query"], targets, clock)
                handles[(n, s)].write(json.dumps({"qid": q["qid"], "translations": got, "s": secs,
                                                  "targets": targets}, ensure_ascii=False) + "\n")
                handles[(n, s)].flush()
            asked += 1
    finally:
        for h in handles.values():
            h.close()
    return asked


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--limit", type=int)
    a = ap.parse_args(argv)
    from app.engines import collections as collections_mod, llm, model_evict
    from app.store import config
    from app.engines import translate as mt
    if not model_evict.query_mode():
        sys.stderr.write("the node is not in query mode: the measurement is of query mode's chat model\n")
        raise SystemExit(2)
    held = collections_mod.load_all(skip_unreadable=True)[0]
    node = node_targets(held)
    chat_name = f"chat-{config.CHAT_MODEL}"
    sys.stderr.write(f"chat model {config.CHAT_MODEL}; translation model {config.TRANSLATE_MODEL}; "
                     f"node targets ({len(node)}): {', '.join(node)}\n")
    with mt.speed(False):
        mt.warm()                                        # loads, untimed
    llm.warm()
    madlad("warm", ["fr"])
    chat("warm", ["fr"])
    n = run(queries(a.queries), a.out, {"madlad-now": madlad, chat_name: chat}, node, limit=a.limit)
    sys.stderr.write(f"{n} queries asked\n")


if __name__ == "__main__":
    main()
