"""gutenberg-data's PILOT (operator, 2026-11-30: "take 5 non fictional books
for each one of the main languages and process them to extract the same
kind of information contained in wikidata, do it with the system unloaded
for a consistent speed benchmarking"; docs/notes/wiki-gutenberg-amendments.md,
"The mention method, designed").

THE BOOKS: five per main language — the languages of the summary-model
table (2026-11-30, `LANGS`) — selected by the book rule
(app/gutenberg_data.py `select`, its wave the pilot's languages) and picked
by a fixed seed (`pick`: the five lowest sha256(seed + uid)), so another run
picks the same books. Taken ROUND-ROBIN: the first book of every language,
then the second…, so a night cut short still covers every language.

WHAT IS EXTRACTED, PER CHUNK — each book WHOLE, cut by gutenberg's own
chunker (`annotations.chunks_of`, invariant 1), so a chunk end is the
target's own `{uid, chunk_id, text_hash}`:
1. one call: the passage's ITEMS (a label as written in the passage, a type,
   a short description) and its STATEMENTS (subject item, a Wikidata
   property id and its label, an object item or a literal value), only what
   the passage states — Wikidata's own shape;
2. each item's offsets FOUND in the chunk's text by us (the first
   occurrence; an item whose label is not in the text is dropped and
   counted, never guessed);
3. each item's candidates: the node's `wikidata` collection searched by its
   own query encoder and vectors (the decided linking), top `K`;
4. one call: each item's QID among its candidates, or "none" (an answer
   outside the list is "none");
5. each statement's property checked against wikidata-refs (it exists, and
   is a property).
The model is the language's of the decided table (Qwen3.6-35B-A3B, or
Qwen3.8-27B for fr la de hu ca sv da), at temperature 0 and seed 0.

THE SPEED, consistent: the run says the node's run mode and the models on
the card when it starts (`state`); it is meant to run with the node paused
and nothing else on the card (the operator). Every call's wall time, prompt
and generated tokens are kept; a model's load is timed apart.

READ ONLY for the node's collections: it writes only under `--out` — one
JSON per book (`<lang>/<native_id>.json`, a book already written is not
done again: the run resumes) and `summary.json`; `--report` writes the
Markdown report from them.

    python -m tools.measure.gutenberg_data_pilot --out /root/measure/gutenberg-data-pilot
    python -m tools.measure.gutenberg_data_pilot --out … --report
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import statistics
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: the main languages: the summary-model table of 2026-11-30
LANGS = ("en", "zh", "it", "es", "pt", "grc", "el", "nl", "fi", "eo", "fr", "la", "de", "hu", "ca", "sv", "da")
#: the languages the 27B answers for (the same table); every other one the 35B
LANGS_27B = frozenset(("fr", "la", "de", "hu", "ca", "sv", "da"))
MODEL_35B = "louise-chat-qwen3.6-35b-a3b"
MODEL_27B = "louise-chat-qwen3.8-27b"
BOOKS = 5
SEED = "gutenberg-data-pilot-1"
#: candidates per item from the wikidata collection
K = 8
#: a chunk's items are searched at once, this many at a time (CLAUDE.md:
#: multi-threading; the 06:09Z run sat on one core while the card waited)
SEARCH_THREADS = min(8, os.cpu_count() or 1)
MAX_TOKENS = 4096
#: items one link call asks about: their candidate lists (K each, label and
#: 200 characters of description) and the passage share the chat model's
#: 16,384-token context with MAX_TOKENS of answer (München, 2026-12-01
#: 13:22Z: the whole chunk's items in one call, HTTP 400). A group the model
#: still refuses is halved.
LINK_ITEMS = 8


class ChatRefused(RuntimeError):
    """The chat model's server refused a request: its status and body."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body

EXTRACT = (
    "You read one passage of a book and write down, in Wikidata's form, the facts the passage itself states.\n"
    "Answer with one JSON object and nothing else:\n"
    '{"items": [{"id": "e1", "label": "<the name exactly as written in the passage>", '
    '"type": "person|place|organization|work|event|concept|other", "description": "<a few words>"}],\n'
    ' "statements": [{"subject": "e1", "property": "<Wikidata property id, e.g. P19>", '
    '"property_label": "<its English label>", "object": "e2"} or with "value": "<a literal: a date, a number, '
    'a string>" in place of "object"]}\n'
    "Only named things the passage mentions, only facts it states, no knowledge from outside it. "
    "Empty lists when there are none.")
LINK = (
    "For each item, choose the Wikidata entity it is, among ITS candidates only, from the passage's context. "
    'Answer with one JSON object mapping each item id to a QID from its list, or "none": {"e1": "Q42", "e2": "none"}.')

_QID = re.compile(r"\bQ[1-9]\d*\b")
_PID = re.compile(r"^P[1-9]\d*$")


# ---- the books ---------------------------------------------------------------

def pick(uids: Iterable[str], n: int = BOOKS, seed: str = SEED) -> list[str]:
    """The `n` uids with the lowest sha256(seed + uid): fixed, whatever the order read."""
    return sorted(uids, key=lambda u: hashlib.sha256(f"{seed}{u}".encode()).hexdigest())[:n]


def spread(n: int, cap: int | None) -> list[int]:
    """The chunk indices read of a book of `n`: all of them, or `cap` spread
    evenly from the first to the last (the 2026-12-01 morning pass: ~19 s a
    chunk on the 35B made whole books a matter of days)."""
    if cap is None or cap >= n:
        return list(range(n))
    if cap <= 1:
        return [0]
    return sorted({round(i * (n - 1) / (cap - 1)) for i in range(cap)})


def round_robin(by_lang: dict[str, list[Any]], langs: Iterable[str] = LANGS) -> list[tuple[str, Any]]:
    """The first of every language, then the second…: a run cut short covers every language."""
    out, i = [], 0
    langs = [lang for lang in langs if by_lang.get(lang)]
    while any(i < len(by_lang[lang]) for lang in langs):
        out += [(lang, by_lang[lang][i]) for lang in langs if i < len(by_lang[lang])]
        i += 1
    return out


# ---- one chunk ----------------------------------------------------------------

@dataclass
class Call:
    """One model call: its answer's text and what it cost."""
    text: str
    seconds: float
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class ChunkResult:
    items: list[dict] = field(default_factory=list)
    statements: list[dict] = field(default_factory=list)
    dropped_items: int = 0
    calls: list[dict] = field(default_factory=list)
    search_s: float = 0.0
    error: str | None = None


def parse_json(text: str) -> dict:
    """The answer's JSON object (llm's own readers: thinking stripped, the last object kept)."""
    from app import llm
    got = llm._last_json_object(llm.strip_think(text or ""))
    return got if isinstance(got, dict) else {}


def place(label: str, text: str) -> tuple[int, int] | None:
    """The code-point offsets of `label`'s first occurrence in `text` (exact,
    else ignoring case), or None."""
    if not label:
        return None
    i = text.find(label)
    if i < 0:
        i = text.casefold().find(label.casefold())
        if i < 0 or len(text.casefold()) != len(text):
            return None
    return i, i + len(label)


def one_chunk(text: str, *, ask: Callable[[list[dict]], Call],
              search: Callable[[str], list[dict]],
              prop_ok: Callable[[str, str | None], tuple[str | None, str]]) -> ChunkResult:
    """Steps 1–5 on one chunk."""
    r = ChunkResult()
    first = ask([{"role": "system", "content": EXTRACT}, {"role": "user", "content": text}])
    r.calls.append({"step": "extract", "s": first.seconds, "prompt": first.prompt_tokens,
                    "generated": first.completion_tokens})
    got = parse_json(first.text)
    items: dict[str, dict] = {}
    for it in got.get("items") or []:
        if not isinstance(it, dict) or not it.get("id") or not isinstance(it.get("label"), str):
            continue
        at = place(it["label"], text)
        if at is None:
            r.dropped_items += 1
            continue
        items[str(it["id"])] = {"id": str(it["id"]), "surface": text[at[0]:at[1]], "start": at[0], "end": at[1],
                                "type": it.get("type"), "description": it.get("description"), "qid": None}
    t0 = time.monotonic()
    cands: dict[str, list[dict]] = {}
    from app import retrieval

    def one(iid: str) -> tuple[str, list[dict], str | None]:
        it = items[iid]
        try:
            return iid, search(f"{it['surface']} — {it.get('description') or ''}".strip(" —"))[:K], None
        except retrieval.CandidatesUnavailable:
            raise                         # no candidate search here at all: the run stops, saying why
        except Exception as e:   # noqa: BLE001 — said in the book's result
            return iid, [], f"search: {type(e).__name__}: {e}"[:300]
    with concurrent.futures.ThreadPoolExecutor(max_workers=SEARCH_THREADS) as pool:
        for iid, found, err in pool.map(one, list(items)):
            cands[iid] = found
            r.error = r.error or err
    r.search_s = time.monotonic() - t0
    listed = {iid: c for iid, c in cands.items() if c}
    if listed:
        shown = {iid: {"label": items[iid]["surface"], "description": items[iid].get("description"),
                       "candidates": [{"qid": c["qid"], "label": c.get("label"), "description": c.get("description")}
                                      for c in c_list]}
                 for iid, c_list in listed.items()}
        chosen = link(text, shown, ask=ask, calls=r.calls)
        for iid, c_list in listed.items():
            q = str(chosen.get(iid) or "")
            if q in {c["qid"] for c in c_list}:
                items[iid]["qid"] = q
    r.items = list(items.values())
    for st in got.get("statements") or []:
        if not isinstance(st, dict) or str(st.get("subject")) not in items:
            continue
        pid = str(st.get("property") or "")
        obj = str(st.get("object")) if st.get("object") is not None else None
        resolved, how = prop_ok(pid, st.get("property_label"))
        r.statements.append({
            "subject": str(st["subject"]), "property": pid, "property_label": st.get("property_label"),
            "property_resolved": resolved, "property_known_by": how,
            "property_known": how == "id and label",
            **({"object": obj} if obj in items else {"value": st.get("value") if obj is None else obj})})
    return r


def link(text: str, shown: dict[str, dict], *, ask: Callable[[list[dict]], "Call"],
         calls: list[dict]) -> dict:
    """The link step, LINK_ITEMS items a call; a group the server refuses
    with 400 (a prompt over the model's context) is halved and asked again.
    A single item still refused is not a matter of size: it raises, the run
    stops, and the server's body says why."""
    chosen: dict = {}
    ids = list(shown)
    todo = [ids[i:i + LINK_ITEMS] for i in range(0, len(ids), LINK_ITEMS)]
    while todo:
        group = todo.pop(0)
        part = {iid: shown[iid] for iid in group}
        try:
            got = ask([{"role": "system", "content": LINK},
                       {"role": "user", "content": f"Passage:\n{text}\n\nItems:\n{json.dumps(part, ensure_ascii=False)}"}])
        except ChatRefused as e:
            if e.status != 400 or len(group) == 1:
                raise
            half = len(group) // 2
            todo[:0] = [group[:half], group[half:]]
            calls.append({"step": "link", "refused": len(group), "why": e.body[:300]})
            continue
        calls.append({"step": "link", "s": got.seconds, "prompt": got.prompt_tokens,
                      "generated": got.completion_tokens, "items": len(group)})
        chosen.update(parse_json(got.text))
    return chosen


# ---- the node -----------------------------------------------------------------

def _chat(model: str) -> Callable[[list[dict]], Call]:
    from app import config, httpc
    url = f"{config.CHAT_URL.rstrip('/')}/v1/chat/completions"

    def ask(messages: list[dict]) -> Call:
        t0 = time.monotonic()
        r = httpc.post(url, json={"model": model, "messages": messages, "temperature": 0, "seed": 0,
                                  "max_tokens": MAX_TOKENS, "stream": False}, timeout=1800)
        if r.status_code >= 400:
            # the server's own words, kept (München, 2026-12-01: two 400s and no body in the log)
            raise ChatRefused(r.status_code, (r.text or "")[:2000])
        got = r.json()
        usage = got.get("usage") or {}
        return Call(text=got["choices"][0]["message"].get("content") or "", seconds=time.monotonic() - t0,
                    prompt_tokens=int(usage.get("prompt_tokens") or 0),
                    completion_tokens=int(usage.get("completion_tokens") or 0))
    return ask


def _load(model: str) -> float:
    """The model loaded through Louise's own room (model_load.ensure_loaded,
    #1094), timed; 0 where it was loaded already."""
    from app import config, httpc, model_load
    url = f"{config.CHAT_URL.rstrip('/')}/v1/chat/completions"

    def warm(bound_s: float):
        return httpc.post(url, json={"model": model, "max_tokens": 1, "temperature": 0, "stream": False,
                                     "messages": [{"role": "user", "content": "OK"}]}, timeout=bound_s)
    t0 = time.monotonic()
    model_load.ensure_loaded(model_load.server_of(config.CHAT_URL), model, warm, caller="gutenberg-data pilot")
    return time.monotonic() - t0


def qid_of(hit: dict) -> str | None:
    """The item a wikidata hit is, from its record's own uid: `wikidata:<n>`,
    the native id the plugin writes (app/plugins/wikidata/ids.py: `Q42` is
    "42", a property is offset), never a "Q" read off the text — the 09:00Z
    run of 2026-12-01 found none that way and linked nothing. A property's
    record is not an item: None."""
    from app import retrieval
    from app.plugins.wikidata import ids
    try:
        uid = retrieval.record_of(hit)
    except (KeyError, TypeError):
        uid = str(hit.get("uid") or "")
    native = uid.split(":", 1)[1] if ":" in uid else uid
    try:
        eid = ids.entity_id_of(native)
    except Exception:   # noqa: BLE001 — not a wikidata record's id
        return None
    return eid if eid.startswith("Q") else None


#: the item every wikidata holds and every encoder places: the run's first search
PROBE = "Charles Darwin — English naturalist"


def probe(search: Callable[[str], list[dict]]) -> None:
    """ONE candidate search before any book (München, 2026-12-01 10:00Z: the
    c20b run linked nothing for an hour, every search answering nothing at
    once). A search that cannot run, or finds no item for PROBE, stops the run
    before the card is loaded."""
    try:
        found = search(PROBE)
    except Exception as e:   # noqa: BLE001 — said, and the run does not start
        raise SystemExit(f"the candidate search cannot run: {type(e).__name__}: {e}") from e
    if not found:
        raise SystemExit(f"the candidate search found no wikidata item for {PROBE!r}: nothing would link")


def _search() -> Callable[[str], list[dict]]:
    """The wikidata collection's VECTOR LEG alone (RAGE's candidate search,
    `retrieval.vector_candidates`): never Ask's whole search, whose rerank and
    works' first-published facts (read from record parts, JSON-decoded on one
    thread) held the 06:09Z run on one core while the card waited (München,
    2026-12-01). One manifest connection per thread: SQLite's are thread-affine."""
    from app import collections as collections_mod
    from app import db, retrieval
    coll = collections_mod.by_name("wikidata")
    if coll is None:
        raise SystemExit("no collection named wikidata on this node: nothing to link to")
    local = threading.local()

    def search(q: str) -> list[dict]:
        con = getattr(local, "con", None)
        if con is None:
            con = local.con = db.connect(coll)
        out, seen = [], set()
        for h in retrieval.vector_candidates(con, coll, q, K * 2):
            qid = qid_of(h)
            if qid is None or qid in seen:
                continue
            seen.add(qid)
            text = str(h.get("text") or h.get("snippet") or "")
            out.append({"qid": qid, "label": h.get("title") or text.split("\n", 1)[0][:120],
                        "description": text[:200]})
            if len(out) >= K:
                break
        return out
    return search


def properties(con) -> tuple[dict[str, str], dict[str, str]]:
    """Wikidata's properties as wikidata-refs holds them: {pid: label} and
    {label casefolded: pid}. Read by the primary key's range ("P…" sorts
    between "O" and "Q"): a few thousand rows, never the table's 10^8."""
    by_id: dict[str, str] = {}
    for pid, kind, label in con.execute(
            "SELECT id, kind, label FROM wikidata_entity WHERE id >= 'P' AND id < 'Q'"):
        if kind == "property" and label and _PID.match(str(pid)):
            by_id[str(pid)] = str(label)
    by_label: dict[str, str] = {}
    for pid, label in sorted(by_id.items(), key=lambda kv: int(kv[0][1:])):
        by_label.setdefault(label.casefold(), pid)
    return by_id, by_label


def resolve_property(pid: str, label: str | None, by_id: dict[str, str],
                     by_label: dict[str, str]) -> tuple[str | None, str]:
    """(the property, how it was known): "id and label" where the id's own
    label is the one given; "by label" where the id is wrong or unknown and
    the label names a property (the 09:00Z run: "publisher (P50)", P50 being
    author); "unknown" otherwise. Types of subject and value are not checked."""
    own = by_id.get(pid)
    given = (label or "").strip().casefold()
    if own is not None and given and own.casefold() == given:
        return pid, "id and label"
    if given and given in by_label:
        return by_label[given], "by label"
    if own is not None and not given:
        return pid, "id only"
    return None, "unknown"


def _prop_ok() -> Callable[[str, str | None], tuple[str | None, str]]:
    from app import refs
    by_id, by_label = properties(refs.get_store().con)

    def ok(pid: str, label: str | None) -> tuple[str | None, str]:
        return resolve_property(pid, label, by_id, by_label)
    return ok


def state() -> dict:
    """The node as the run starts: its run mode and the models on the card."""
    from app import config, model_load, node_state
    out: dict[str, Any] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        out["worker_state"] = node_state.worker_state()
    except Exception as e:   # noqa: BLE001 — said
        out["worker_state"] = f"unread: {e}"
    try:
        out["loaded"] = sorted(model_load.loaded_models(model_load.server_of(config.CHAT_URL), 0.0) or [])
    except Exception as e:   # noqa: BLE001 — said
        out["loaded"] = f"unread: {e}"
    return out


def books(root: Path, name: str) -> dict[str, list[dict]]:
    """The picked books per language: {lang: [{uid, part}]}, read from the
    current snapshot's record parts (light fields first, the text later)."""
    from app import gutenberg_data
    from app.hold import collection as col
    from app.pack import records as pack_records
    from app.share import seeder
    tree = col.shard_dir_of(root, name)
    snap = seeder.current_snapshot(tree)
    if snap is None:
        raise SystemExit(f"{name}: no current snapshot under {tree}")
    found: dict[str, dict[str, str]] = {}
    for s in snap.shards:
        part = Path(tree) / s.path
        if not part.is_file():
            continue
        for rec in pack_records.iter_fields(part, ("uid", "lang", "subjects", "extra")):
            if gutenberg_data.select(rec, wave=LANGS).selected:
                found.setdefault(str(rec.get("lang")), {})[str(rec["uid"])] = str(part)
    return {lang: [{"uid": u, "part": uids[u]} for u in pick(uids)] for lang, uids in found.items()}


def run(root: Path, name: str, out: Path, *, langs: Iterable[str] = LANGS, cap: int | None = None,
        say=print) -> dict:
    from app.embeddings import chunk_text_hash
    from app.hold import annotations
    from app.hold import collection as col
    from app.pack import records as pack_records
    out.mkdir(parents=True, exist_ok=True)
    start = state()
    say(f"node: {start}")
    codex = col.read(root, name)
    chosen = books(root, name)
    search, prop_ok = _search(), _prop_ok()
    probe(search)
    loads: list[dict] = []
    current = None
    for lang, b in round_robin(chosen, langs):
        record = pack_records.read_fields(Path(b["part"]), b["uid"], ("uid", "native_id", "title", "sections", "lang"))
        dest = out / lang / f"{record['native_id']}.json"
        if dest.is_file():
            continue
        model = MODEL_27B if lang in LANGS_27B else MODEL_35B
        if model != current:
            loads.append({"model": model, "s": round(_load(model), 1)})
            current = model
        ask = _chat(model)
        t0, chunks = time.monotonic(), []
        cut = list(annotations.chunks_of(codex, record).items())
        for cid, text in (cut[i] for i in spread(len(cut), cap)):
            r = one_chunk(text, ask=ask, search=search, prop_ok=prop_ok)
            chunks.append({"chunk_id": cid, "text_hash": chunk_text_hash(text).hex(), "chars": len(text),
                           "items": r.items, "statements": r.statements, "dropped_items": r.dropped_items,
                           "calls": r.calls, "search_s": round(r.search_s, 3), "error": r.error})
        book = {"uid": record["uid"], "title": record.get("title"), "lang": lang, "model": model,
                "seconds": round(time.monotonic() - t0, 1), "chunks_total": len(cut), "cap": cap,
                "chunks": chunks}
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".json.part")
        tmp.write_text(json.dumps(book, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, dest)
        say(f"{lang} {record['uid']}: {len(chunks)} chunks in {book['seconds']} s")
    summary = {"state_at_start": start, "loads": loads, "seed": SEED, "books_per_language": BOOKS, "cap": cap,
               "picked": {lang: [b["uid"] for b in v] for lang, v in chosen.items()}}
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    return summary


# ---- the report ---------------------------------------------------------------

def _q(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, round(p * (len(v) - 1)))]


def report(out: Path) -> str:
    """The Markdown report: per language its books, chunks, items, links,
    statements and speed; then each book's first statements, readably."""
    rows, examples = [], []
    for path in sorted(out.glob("*/*.json")):
        b = json.loads(path.read_text(encoding="utf-8"))
        per_chunk = [sum(c["s"] for c in ch["calls"]) + ch["search_s"] for ch in b["chunks"]]
        gen = sum(c["generated"] for ch in b["chunks"] for c in ch["calls"])
        gen_s = sum(c["s"] for ch in b["chunks"] for c in ch["calls"])
        items = [i for ch in b["chunks"] for i in ch["items"]]
        sts = [s for ch in b["chunks"] for s in ch["statements"]]
        rows.append({"lang": b["lang"], "model": b["model"], "uid": b["uid"], "chunks": len(b["chunks"]),
                     "chunks_total": b.get("chunks_total", len(b["chunks"])),
                     "items": len(items), "linked": sum(1 for i in items if i["qid"]),
                     "statements": len(sts), "known_pid": sum(1 for s in sts if s["property_known"]),
                     "by_label": sum(1 for s in sts if s.get("property_known_by") == "by label"),
                     "s": b["seconds"], "per_chunk": per_chunk, "tok_s": gen / gen_s if gen_s else 0.0})
        for ch in b["chunks"]:
            names = {i["id"]: (i["surface"], i["qid"]) for i in ch["items"]}
            for s in ch["statements"][:2]:
                obj = names.get(s.get("object"), (s.get("value"), None))
                subj = names[s["subject"]]
                examples.append(f"- {b['lang']} {b['uid']}: {subj[0]} ({subj[1] or '—'}) — "
                                f"{s.get('property_label')} ({s['property']}) — {obj[0]} ({obj[1] or '—'})")
            if len([e for e in examples if f" {b['uid']}:" in e]) >= 6:
                break
    read, total = sum(r["chunks"] for r in rows), sum(r["chunks_total"] for r in rows)
    lines = ["# gutenberg-data pilot", "",
             f"Chunks read: {read:,} of the books' {total:,}"
             + (" (each book read in part, its chunks spread evenly from first to last)" if read < total else "")
             + ".", "",
             "| lang | model | books | chunks | items | linked | statements | property id and label | property by label | s/chunk median | p90 | gen tok/s |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for lang in LANGS:
        rs = [r for r in rows if r["lang"] == lang]
        if not rs:
            continue
        pc = [x for r in rs for x in r["per_chunk"]]
        items, sts = sum(r["items"] for r in rs), sum(r["statements"] for r in rs)
        lines.append(f"| {lang} | {rs[0]['model']} | {len(rs)} | {sum(r['chunks'] for r in rs)} | {items} | "
                     f"{sum(r['linked'] for r in rs) / items:.0%} | {sts} | "
                     f"{(sum(r['known_pid'] for r in rs) / sts) if sts else 0:.0%} | "
                     f"{(sum(r['by_label'] for r in rs) / sts) if sts else 0:.0%} | "
                     f"{statistics.median(pc) if pc else 0:.1f} | {_q(pc, 0.9):.1f} | "
                     f"{statistics.mean(r['tok_s'] for r in rs):.0f} |" if items else
                     f"| {lang} | {rs[0]['model']} | {len(rs)} | {sum(r['chunks'] for r in rs)} | 0 | — | {sts} | — | — | — | — | — |")
    lines += ["", "## Examples", "", *examples]
    text = "\n".join(lines) + "\n"
    (out / "report.md").write_text(text, encoding="utf-8")
    return text


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--collection", default="gutenberg")
    # the CLI's own root (`louise._default_root`: <LOUISE_ROOT>/collections), never a
    # path of our own: on the node it is /data/collections (München, 2026-12-01)
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--langs", default=",".join(LANGS))
    p.add_argument("--max-chunks", type=int, default=None, metavar="N",
                   help="read N chunks of each book, spread evenly from first to last (default: the whole book)")
    p.add_argument("--report", action="store_true", help="write report.md from the books written, and stop")
    a = p.parse_args(argv)
    if a.report:
        print(report(a.out))
        return 0
    from app.louise import _default_root
    run(a.root or _default_root(), a.collection, a.out, langs=[x for x in a.langs.split(",") if x],
        cap=a.max_chunks)
    print(report(a.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
