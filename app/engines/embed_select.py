"""WHICH DOCUMENTS HELD THE ENCODER SPENDS ON (07 §7.8 `embed_select`;
operator, 2026-11-02, on Wikipedia: "download and embed english only, plus
all the articles that are either missing or that are longer in another
language; in this case pick only the longer article in another language.
The rest of the material is likely to be redundant. Make it the default
option" — and, on the reading put to them, "Interpretation A is fine").

`"all"` embeds every document held (in the slices `embed_slices` names).
`"smart"`, Wikipedia's default, embeds:

- every English article;
- for each Wikidata item, ONE article in another language — the longest —
  when the item has no English article, or when that one is longer than
  the English one;
- every non-English article no Wikidata item names: it cannot be told to
  be redundant, so it is kept — nothing is declined on a guess (a page with
  no text, a redirect, costs the encoder nothing).

Every other document is DECLINED (`embed_done = -1`, app/engines/slice_scope.py's
mark): held, word-searchable and shared as before, its records untouched
(invariant 11 — this chooses what to EMBED, never what is held); not offered
to the encoder. A document already embedded keeps its vectors while its
content stays the same; once its content moves they go, and it is not
embedded again (operator, 2026-12-15, on Wikipedia's rebuild: "drop any
embedding not fitting the smart embedding profile if it requires rebuild
effort, it will belong anyway to an outdated entry"; app/hold/carry.py
`reconcile`). One selected again (its group changed) goes back to 0.

THE MEASURES. "Longer" is the document's `tokens` (the manifest's, counted
by the chunker with the space's tokenizer): one unit across scripts, where
bytes would favour three-byte scripts and characters two-character words.
An article whose length is not known yet (`tokens = 0`, not chunked) is
not compared: it is selected, never declined on a guess; and an English
article of unknown length does not keep the longest other one out. Ties go to the
lower language ordinal (`ids.LANG_ORDINAL`: wikivec's frozen order), then
the lower document — the same choice from the same data, every time.

THE ITEM is the page's `wikibase_item` from the pinned run's `page_props`
(parser 5, docs/notes/wikipedia-qids.md), read from the packs app/plugins/
wikipedia/page_props.py keeps — never from the `wikidata` collection, as
the QIDs themselves. The document's language and page come from its id
(`ids.decode_native_id`), so nothing is parsed.

THE PASS is whole-collection by nature (an item's articles are anywhere in
the manifest): it reads `(rowid, native_id, tokens)` in rowid windows,
decides with numpy over the arrays (a sort, no Python per row; ~1 GB for
wikipedia's 52.9 M documents), then writes the marks in windows of short
`BEGIN IMMEDIATE` transactions that re-test the column under the lock
(slice_scope's pattern: a stage that moved a row since keeps its move),
resumable from a cursor. It is redone only when what it was computed for
changes — the policy, `embed_slices`, the manifest's last rowid, the
page_props run — so its cost follows the events (a scan that added
documents), never the rounds. Until it has caught up, `ready` says no and
the collection's pipeline waits, as for the slice scope.

ENGLISH FIRST, THE REST WHEN THEIR LENGTHS ARE KNOWN (operator, 2026-12-14:
"You fucking start anyway from english articles, it is more than enough to
keep the card busy until we don't know the dize of the non English
articles"). Only the text index writes `tokens`. A scan that adds documents
(Wikipedia at parser 7: 21.9 M dump twins) adds them with no length. An
English article is embedded whatever its length. The non-English articles
of an item whose length is still to come — any of its articles not yet
text-indexed, English included — WAIT: declined for now (`embed_done = -1`,
out of the encoder's candidates, still text-indexed), counted as `waiting`.
The pass is redone once the text index has nothing left to do (`_lengths`:
one indexed probe a round, only while something waits), and the waiting
ones are then given back or declined on their lengths. Before this
(München's preview, 2026-12-14: 501,642 of 53.4 M declined), they were
kept on an unknown length and the choice was never made again once it was
known. A document the text index refused (an error, its retries spent)
never gets a length: it waits for nothing, and is kept as before.

The standard for the grouping is the one Wikidata itself is: an item's
sitelinks are its articles in each language. Measuring which article
carries most is a length heuristic, written here so it can be revisited —
the alternative is a content measure (a summariser, a coverage score),
which would cost a model call per article for a choice the operator made
on length.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..store import db

KEY = "embed_select"
WINDOW = 50_000
#: app/engines/slice_scope.py's mark: out of the encoder's candidates (their index
#: prefix is embed_done = 0), never counted as embedded (`= 1`)
DECLINED = -1
#: the plugins whose default is "smart" (operator: "Make it the default")
SMART_DEFAULT = ("wikipedia", "internetculturale")
#: the plugins the smart choice knows how to group
SMART_PLUGINS = ("wikipedia",)
#: the plugins whose "smart" is ONE TEXT PER TITLE (operator, 2026-12-26: a
#: newspaper's issues): their marks are app/engines/one_text_pass.py's, under
#: "all" too, and every entry here passes them on
ONE_TEXT = ("internetculturale",)


class Unavailable(RuntimeError):
    """What the smart choice reads is not on this node yet: deferral."""


def policy(collection) -> str:
    """The collection's choice: the file's `embed_select`, else its plugin's
    default."""
    got = getattr(collection, "embed_select", None)
    if got:
        return str(got)
    return "smart" if getattr(collection, "plugin", None) in SMART_DEFAULT else "all"


def owns_marks(collection) -> bool:
    """Does this pass own the collection's DECLINED marks? Then the slice
    scope leaves `embed_done` alone, and `embed_slices` is applied here."""
    return one_text(collection) or policy(collection) == "smart"


def one_text(collection) -> bool:
    """Does the collection's plugin group its records by title (`ONE_TEXT`)?"""
    return getattr(collection, "plugin", None) in ONE_TEXT


# ---------------------------------------------------------------- the choice

def smart(lang: np.ndarray, qid: np.ndarray, tokens: np.ndarray, *, english: int = 0) -> np.ndarray:
    """The smart selection over parallel arrays — `lang` the language
    ordinal (-1 unknown), `qid` the Wikidata item's number (0 none),
    `tokens` the length (0 not known). True = embedded."""
    # the callers' dtypes kept (decide's int8 / int32 columns): a copy to
    # int64 of each was 1.3 GB at 53 M documents (München, 2026-12-14, OOM)
    lang, qid, tokens = np.asarray(lang), np.asarray(qid), np.asarray(tokens)
    en = lang == english
    other = ~en
    selected = en | (lang < 0)
    # no item: nothing tells it is redundant, so it is kept
    selected |= other & (qid == 0)
    # an item's length not known yet: not compared, kept
    selected |= other & (qid != 0) & (tokens == 0)
    cand = np.nonzero(other & (qid != 0) & (tokens > 0) & (lang >= 0))[0]
    if len(cand):
        # the longest per item; ties: lower language ordinal, then lower position
        # (`cand` IS the positions: no arange over the collection)
        order = cand[np.lexsort((cand, lang[cand], -tokens[cand].astype(np.int64), qid[cand]))]
        q = qid[order]
        first = np.ones(len(order), dtype=bool)
        first[1:] = q[1:] != q[:-1]
        best = order[first]
        # the English article's length per item (the longest, if two)
        eng = np.nonzero(en & (qid != 0))[0]
        if len(eng):
            eorder = eng[np.lexsort((-tokens[eng].astype(np.int64), qid[eng]))]
            eq = qid[eorder]
            efirst = np.ones(len(eorder), dtype=bool)
            efirst[1:] = eq[1:] != eq[:-1]
            en_q, en_t = eq[efirst], tokens[eorder][efirst]
            pos = np.searchsorted(en_q, qid[best])
            pos_c = np.minimum(pos, len(en_q) - 1)
            has_en = (pos < len(en_q)) & (en_q[pos_c] == qid[best])
            en_len = np.where(has_en, en_t[pos_c], -1)
            # an English article of unknown length (0) keeps nothing out
            pick = (~has_en) | (en_len <= 0) | (tokens[best] > en_len)
        else:
            pick = np.ones(len(best), dtype=bool)
        selected[best[pick]] = True
    return selected


# ---------------------------------------------------------------- what it reads

def _wiki_ids():
    from ..plugins.wikipedia import ids
    return ids


def decode(native_ids: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """`(language ordinal, page id)` of wikipedia's native ids, vectorised
    (`ids.decode_native_id`'s arithmetic)."""
    ids = _wiki_ids()
    nid = np.asarray(native_ids, dtype=np.int64)
    rest = np.where(nid >= ids.DUMP_BASE, nid - ids.DUMP_BASE, nid)
    return rest // ids.LANG_BASE, rest % ids.LANG_BASE


def props_paths(collection) -> dict[str, Path]:
    """Each language's pinned `page_props` (source.py's layout:
    `<lang>wiki/<snapshot>/<lang>wiki-<snapshot>-page_props.sql.gz`)."""
    from ..plugins.wikipedia import page_props
    pin = getattr(collection, "snapshot", None)
    root = Path(collection.corpus_dir)
    if not pin:
        raise Unavailable(f"{collection.name} pins no snapshot: its page_props run is not named")
    return {lang: root / f"{lang}wiki" / pin / f"{lang}wiki-{pin}{page_props.SUFFIX}"
            for lang in _wiki_ids().LANG_ORDINAL}


_QID = r"'wikibase_item','Q(?P<q>[0-9]+)'"


def qids_of_pack(pack: Path) -> tuple[np.ndarray, np.ndarray]:
    """`(pages, qids)` of one page_props pack, pages ascending; a page with
    no item is left out."""
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    pages_out, qids_out = [], []
    f = pq.ParquetFile(pack)
    for batch in f.iter_batches(columns=["page", "rows"], batch_size=200_000):
        got = pc.extract_regex(batch.column(1), _QID)
        # a page with no item is a NULL struct (its child reads ""): the
        # struct's validity says which pages have one
        ok = pc.is_valid(got)
        q = got.field("q")
        pages = pc.filter(batch.column(0), ok).to_numpy(zero_copy_only=False)
        qs = pc.filter(q, ok).cast("string").cast("int64").to_numpy(zero_copy_only=False)
        pages_out.append(pages.astype(np.int64))
        qids_out.append(qs.astype(np.int64))
    pages = np.concatenate(pages_out) if pages_out else np.zeros(0, dtype=np.int64)
    qids = np.concatenate(qids_out) if qids_out else np.zeros(0, dtype=np.int64)
    order = np.argsort(pages, kind="stable")
    return pages[order], qids[order]


def load_qids(collection, langs: list[int]) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """Language ordinal -> (pages, qids), for the languages the manifest
    holds; a language whose page_props is not on disk defers the pass. The
    packs are read in threads (pyarrow leaves the GIL): the multi-core rule."""
    from concurrent.futures import ThreadPoolExecutor

    from ..plugins.wikipedia import page_props
    ids = _wiki_ids()
    by_ord = {v: k for k, v in ids.LANG_ORDINAL.items()}
    paths = props_paths(collection)
    want = {o: paths[by_ord[o]] for o in langs if o in by_ord}
    missing = [by_ord[o] for o, p in want.items() if not p.is_file()]
    if missing:
        raise Unavailable(f"page_props not on disk for {', '.join(sorted(missing))}")

    def one(item):
        o, props = item
        return o, qids_of_pack(page_props.ensure(props))
    with ThreadPoolExecutor(max_workers=min(len(want), 8) or 1) as pool:
        return dict(pool.map(one, sorted(want.items())))


def props_signature(collection) -> dict[str, list[int]]:
    """Each page_props file's (size, mtime): a new run redoes the pass."""
    out = {}
    try:
        for lang, p in props_paths(collection).items():
            st = p.stat()
            out[lang] = [st.st_size, int(st.st_mtime)]
    except (Unavailable, OSError):
        pass
    return out


def lookup(pages_of: np.ndarray, qids_of: np.ndarray, pages: np.ndarray) -> np.ndarray:
    """The item of each page (0 where the pack names none)."""
    if not len(pages_of):
        return np.zeros(len(pages), dtype=np.int64)
    pos = np.searchsorted(pages_of, pages)
    pos_c = np.minimum(pos, len(pages_of) - 1)
    hit = (pos < len(pages_of)) & (pages_of[pos_c] == pages)
    return np.where(hit, qids_of[pos_c], 0)


# ---------------------------------------------------------------- the pass

def _state(con) -> dict:
    try:
        return json.loads(db.get_control(con, KEY) or "{}")
    except (TypeError, ValueError):
        return {}


def _max_rowid(con) -> int:
    return int(con.execute("SELECT COALESCE(MAX(rowid), 0) FROM documents").fetchone()[0])


#: is a document still waiting for the text index (its length)? The whole
#: `idx_documents_scope` prefix but embed_done, then `error`/`retries` over
#: the rows the prefix finds: LIMIT 1 stops at the first while the backlog
#: lasts, and once it is empty only the refused ones are read (bounded by
#: the errors, never by the corpus)
_LENGTH_PENDING = ("SELECT 1 FROM documents WHERE in_scope=1 AND rdf_done IN (0, 1) AND fts_done=0 "
                   "AND error IS NULL AND retries<? LIMIT 1")


def _lengths(con, waiting: int) -> str | None:
    """None when nothing waits for a length (no query: the common round);
    "pending" while the text index has work left, "known" once it has none."""
    if not waiting:
        return None
    from ..store import config
    return "pending" if con.execute(_LENGTH_PENDING, (config.MAX_RETRIES,)).fetchone() else "known"


def signature(collection, con, props: dict | None = None, *, waiting: int | None = None,
              lengths: str | None = None) -> str:
    """What the pass is computed for. `waiting` (the documents it left
    waiting for a length; the state's when None): while any wait, the text
    index's backlog is part of it, so the pass is redone once that is empty."""
    from . import slice_scope
    if waiting is None:
        waiting = int(_state(con).get("waiting") or 0)
    if lengths is None:
        lengths = _lengths(con, waiting)
    out = {"policy": policy(collection),
           "embed": list(slice_scope.embedded_slices(collection) or []) or None,
           "last": _max_rowid(con),
           "props": props if props is not None else props_signature(collection)}
    if lengths is not None:
        out["lengths"] = lengths
    return json.dumps(out, sort_keys=True)


def ready(con, collection) -> bool:
    """May the collection's stages select documents now? True for "all" with
    nothing left to unwind, or once the pass has caught up with what it is
    computed for. Cheap: the state, the last rowid, the page_props stats."""
    if one_text(collection):
        from . import one_text_pass
        return one_text_pass.ready(con, collection)
    state = _state(con)
    if not owns_marks(collection):
        return not state.get("signature")
    return bool(state.get("done")) and state.get("signature") == signature(
        collection, con, waiting=int(state.get("waiting") or 0))


def declines_final(con, collection) -> str | None:
    """None when every DECLINED mark (`embed_done = -1`) in the manifest is
    the selection's last word on what it has: the pass that owns the marks
    has caught up with the manifest, and nothing waits for a length — a
    WAITING article is held back with the same mark and may be given back.
    Otherwise why not, in words. What a declined document's mark means for
    something else to act on: Wikipedia's rebuild retires the archive page of
    a declined twin (operator, 2026-12-15; tools/wikipedia_supersede.py)."""
    from . import slice_scope
    if owns_marks(collection):
        if not ready(con, collection):
            return "the smart selection has not caught up with the manifest"
        waiting = int(_state(con).get("waiting") or 0)
        if waiting:
            return f"{waiting:,} article(s) still wait for the text index's lengths"
        return None
    if not slice_scope.ready(con, collection):
        return "the slice scope has not caught up with the manifest: " + slice_scope.waits(con, collection)
    return None


#: a rowid no document holds (deleted): out of every count and every choice
ABSENT = -2
#: how many languages' page_props are read at once (each pack's arrays are
#: freed once its pages are looked up)
PACKS_AT_ONCE = 3


def columns(con) -> dict[str, np.ndarray]:
    """The pass's columns, INDEXED BY ROWID (no rowid array): `lang` int8
    (`ABSENT` where no document in use holds the rowid — none, a degraded
    one, one scoped out — and -1 an id that is not Wikipedia's), `page` and
    `tokens` int32. Read in rowid windows.

    MEMORY (München, 2026-12-14: the preview killed at its 6 GB cap on
    wikipedia.next's 53.4 M documents, peak 5.74 GB anon): the pass held
    rowid, native id, tokens, language, page and item as int64 arrays, each
    window list beside its concatenation, every language's page_props at
    once and an arange over the collection — ~100 bytes a document. Now 13
    (lang 1, page 4, tokens 4, item 4) plus the selection; a page id, a Q
    number and a length all fit 31 bits (enwiki's largest page id ~82 M,
    Wikidata's ~140 M)."""
    top = _max_rowid(con)
    lang = np.full(top + 1, ABSENT, dtype=np.int8)
    page = np.zeros(top + 1, dtype=np.int32)
    tokens = np.zeros(top + 1, dtype=np.int32)
    # its length still to come: in use, not text-indexed yet, and not refused
    # by the text index (`_LENGTH_PENDING`'s rows)
    pending = np.zeros(top + 1, dtype=bool)
    from ..store import config
    cursor = 0
    while True:
        rows = con.execute("SELECT rowid, native_id, tokens, in_scope, "
                           "(in_scope = 1 AND rdf_done IN (0, 1) AND fts_done = 0 AND error IS NULL "
                           "AND retries < ?) "
                           "FROM documents WHERE rowid > ? ORDER BY rowid LIMIT ?",
                           (config.MAX_RETRIES, cursor, WINDOW)).fetchall()
        if not rows:
            break
        rid = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        nid = np.fromiter((int(r[1]) if str(r[1]).isdigit() else -1 for r in rows),
                          dtype=np.int64, count=len(rows))
        # ONLY A DOCUMENT IN USE COMPETES (2026-12-14): a degraded one (in
        # scope 3: Wikipedia's archive pages at parser 7, each answering for
        # its dump twin) or one scoped out (0) is never embedded, and as an
        # item's "longest article" it declined its own twin — the archive
        # counts its title once a paragraph, so it often measures longer
        held = np.fromiter((r[3] is None or r[3] not in (0, db.SCOPE_DEGRADED) for r in rows),
                           dtype=bool, count=len(rows))
        ok = nid >= 0
        lw, pw = decode(np.where(ok, nid, 0))
        lang[rid] = np.where(held, np.where(ok, lw, -1), ABSENT).astype(np.int8)
        page[rid] = np.where(ok, pw, 0).astype(np.int32)
        pending[rid] = np.fromiter((bool(r[4]) for r in rows), dtype=bool, count=len(rows))
        tokens[rid] = np.clip(np.fromiter((r[2] or 0 for r in rows), dtype=np.int64, count=len(rows)),
                              0, np.iinfo(np.int32).max).astype(np.int32)
        cursor = int(rows[-1][0])
    return {"lang": lang, "page": page, "tokens": tokens, "pending": pending}


def _items(collection, lang: np.ndarray, page: np.ndarray, qids_for: Callable | None) -> np.ndarray:
    """Each document's Wikidata item (0 none), int32: a language's
    page_props read, its pages looked up, then freed — `PACKS_AT_ONCE`
    read in threads (pyarrow leaves the GIL; the multi-core rule)."""
    from concurrent.futures import ThreadPoolExecutor
    qid = np.zeros(len(lang), dtype=np.int32)
    langs = sorted(int(x) for x in np.unique(lang[lang >= 0]))
    fetch = qids_for or load_qids
    with ThreadPoolExecutor(max_workers=PACKS_AT_ONCE) as pool:
        pending = [pool.submit(fetch, collection, [o]) for o in langs[:PACKS_AT_ONCE]]
        nxt = PACKS_AT_ONCE
        while pending:
            got = pending.pop(0).result()
            if nxt < len(langs):
                pending.append(pool.submit(fetch, collection, [langs[nxt]]))
                nxt += 1
            for o, (pages_of, qids_of) in got.items():
                at = np.nonzero(lang == o)[0]
                qid[at] = lookup(pages_of, qids_of, page[at]).astype(np.int32)
            del got
    return qid


def decide(collection, con, *, qids_for: Callable | None = None) -> tuple[np.ndarray, np.ndarray, dict]:
    """`(rowids, selected)` for every document, and the counts — the counts
    alone for a collection of one text per title."""
    if one_text(collection):
        from . import one_text_pass
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=bool), one_text_pass.decide(con, collection)
    from . import slice_scope
    m = columns(con)
    lang, tokens = m["lang"], m["tokens"]
    qid = _items(collection, lang, m.pop("page"), qids_for)
    en = _wiki_ids().LANG_ORDINAL["en"]
    selected = smart(lang, qid, tokens, english=en)
    # ENGLISH FIRST: an item with an article still to be measured holds its
    # non-English ones back (see the module's docstring)
    pending = m.pop("pending") & (lang != ABSENT)
    if pending.any() and _lengths(con, 1) == "known":
        # ONE TEST FOR "PENDING": the round's probe. Were the columns to see a
        # document waiting that the probe does not, the pass would store
        # "pending", the round read "known", and the pass be redone every
        # round — the probe wins, and nothing waits on what it cannot see
        pending[:] = False
    wait = np.zeros(len(lang), dtype=bool)
    pq = np.unique(qid[pending & (qid != 0)])
    if len(pq):
        idx = np.nonzero((lang >= 0) & (lang != en) & (qid != 0))[0]
        pos = np.searchsorted(pq, qid[idx])
        pos_c = np.minimum(pos, len(pq) - 1)
        wait[idx[(pos < len(pq)) & (pq[pos_c] == qid[idx])]] = True
        del idx, pos, pos_c
    selected &= ~wait
    embed = slice_scope.embedded_slices(collection)
    if embed is not None:
        by_ord = {v: k for k, v in _wiki_ids().LANG_ORDINAL.items()}
        held = np.array([slice_scope.is_held(f"lang={by_ord.get(int(o), '')}", embed)
                         for o in range(max(by_ord) + 1)], dtype=bool)
        selected &= np.where(lang >= 0, held[np.clip(lang, 0, len(held) - 1)], False)
    present = lang != ABSENT
    rowids = np.nonzero(present)[0]
    waiting = int((wait & present).sum())
    selected = selected[present]
    counts = {"documents": int(len(rowids)), "selected": int(selected.sum()),
              "declined": int((~selected).sum()) - waiting,
              "waiting": waiting,
              "with_item": int(((qid != 0) & present).sum()),
              "english": int(((lang == _wiki_ids().LANG_ORDINAL["en"]) & present).sum()),
              # not text-indexed yet: their items' non-English articles wait
              "length_unknown": int(pending.sum())}
    return rowids, selected, counts


def apply(con, collection, *, stop=None, log: Callable[[str], None] | None = None,
          qids_for: Callable | None = None, force: bool = False) -> dict[str, Any]:
    """Bring `embed_done` in line with the collection's choice: resumable,
    in windows; with "all" and marks left from before, they are unwound.

    `force` (`louise dev embed-select --apply --redo`): decided again from
    the first rowid although nothing the signature names moved — by hand;
    the waiting ones are decided again on their own once the text index is
    done (the module's docstring)."""
    if one_text(collection):
        from . import one_text_pass
        return one_text_pass.apply(con, collection, stop=stop, log=log, force=force)
    say = log or (lambda m: None)
    state = _state(con)
    smart_on = owns_marks(collection)
    if not smart_on and not state.get("signature"):
        return {"skipped": "every document held is embedded"}
    if smart_on and getattr(collection, "plugin", None) not in SMART_PLUGINS:
        return {"skipped": f"the smart choice groups Wikipedia's articles; "
                           f"{collection.plugin} has no such grouping"}
    if ready(con, collection) and not force:
        return {"skipped": "up to date"}
    try:
        props = props_signature(collection) if smart_on else {}
        sig = signature(collection, con, props, waiting=int(state.get("waiting") or 0)) \
            if smart_on else None
        if smart_on:
            rowids, selected, counts = decide(collection, con, qids_for=qids_for)
        else:
            rowids, selected, counts = None, None, {}
    except Unavailable as e:
        return {"deferred": str(e)}
    if state.get("signature") != sig or force:
        state = {"signature": sig, "cursor": 0, "done": False}
    cursor = int(state.get("cursor", 0))
    moved = {"newly_declined": 0, "given_back": 0}
    while True:
        if stop is not None and stop.is_set():
            return {**counts, **moved, "interrupted": True, "cursor": cursor}
        rows = con.execute("SELECT rowid, embed_done FROM documents WHERE rowid > ? "
                           "ORDER BY rowid LIMIT ?", (cursor, WINDOW)).fetchall()
        if not rows:
            break
        rid = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        done = np.fromiter((r[1] if r[1] is not None else 0 for r in rows), dtype=np.int64,
                           count=len(rows))
        if smart_on and len(rowids):
            at = np.searchsorted(rowids, rid)
            at_c = np.minimum(at, len(rowids) - 1)
            seen = (at < len(rowids)) & (rowids[at_c] == rid)
            # a document the decision has not seen (added since) is kept
            chosen = np.where(seen, selected[at_c], True)
        else:
            chosen = np.ones(len(rid), dtype=bool)
        decline = [int(x) for x in rid[~chosen & (done == 0)]]
        give_back = [int(x) for x in rid[chosen & (done == DECLINED)]]
        last = int(rows[-1][0])
        con.execute("BEGIN IMMEDIATE")
        try:
            for was, value, ids in ((0, DECLINED, decline), (DECLINED, 0, give_back)):
                for k in range(0, len(ids), 900):
                    part = ids[k:k + 900]
                    # re-tested under the lock; `+embed_done`: no index term
                    # (slice_scope's lesson: the rowids lead)
                    con.execute(f"UPDATE documents SET embed_done=? WHERE rowid IN "
                                f"({','.join('?' * len(part))}) AND +embed_done=?", (value, *part, was))
            state = {**state, "cursor": last, "done": False}
            db.set_control(con, KEY, json.dumps(state))
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        moved["newly_declined"] += len(decline)
        moved["given_back"] += len(give_back)
        cursor = last
    if smart_on:
        # computed for what it decided: while some wait, for a text index with
        # work left — so the first round that finds it done redoes the pass
        waiting = int(counts.get("waiting", 0))
        final = signature(collection, con, props, waiting=waiting,
                          lengths="pending" if waiting else None)
        db.set_control(con, KEY, json.dumps({**state, "signature": final, "cursor": cursor,
                                             "done": True, "waiting": waiting}))
        say(f"embed selection (smart): {counts.get('selected', 0)} of {counts.get('documents', 0)} "
            f"documents embedded here, {counts.get('declined', 0)} declined, "
            f"{waiting} waiting for the text index's lengths "
            f"({moved['newly_declined']} newly held back, {moved['given_back']} given back)")
    else:
        con.execute("DELETE FROM control WHERE key=?", (KEY,))
        # the slice scope owns the marks again: what `embed_slices` declines,
        # given back above, is declined again by its next pass
        from . import slice_scope
        if slice_scope.embedded(collection) is not None:
            slice_scope.invalidate(con)
        say(f"embed selection: every document held is embedded again "
            f"({moved['given_back']} given back)")
    return {**counts, **moved}
