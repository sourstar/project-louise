"""PICTURES ON A HIT: the Met's records and their step-sister's (stage (e);
05 §5.3, 05 §5.6 as amended for the step-sister; docs/notes/image-collections.md
§17–§18; docs/notes/derived-reading-amendment.md §6).

The operator, 2026-11-29: "I want to see in the results the preview in low
resolution, and a download link for the full resolution"; "Keep the link
since it's part of the metadata, the peer can use it as a result"; "Add the
thumbnail images to met-described".

A hit of a collection whose plugin says which figure is a smaller size of
another (`renditions`, the Met's `primaryImageSmall`) gains `pictures`:
- `preview`: the source's OWN small image where it holds one; else, for a
  figure a step-sister described, HER thumbnail (her plate), labelled hers;
- `downloads`: every full image, each the node's held file by its hash
  (`/api/ask/figure?…&download=1`: the bytes the record names, verifiable);
- `link`: the record's own `objectURL`, the Met's page (a field of the
  record, so from the corpus — never fetched).

A STEP-SISTER'S hit shows the SOURCE record by `extra.source.uid`, from the
source's own collection (its title, its pictures), her text beside it
labelled "described by <model label>". Where the source is not held here or
is hidden from the reader, it says "source not available here" and shows
none of its fields. ONE HIT PER SOURCE RECORD: her hits for figures of the
same record collapse into the first, and a source record found by both
lists is shown once, saying both (`found_by`). Her text never fills a field
the source's record lacks.

WHAT A LICENCE MAKES A CONDITION (docs/notes/collection-fields.md §1.4, D2;
the operator, 2026-12-12, "B"): a hit of a collection whose plugin declares
`attribution` gains `attribution` — `{by, updated, link, license}`, the Louvre's
"Musée du Louvre", the notice's date of last update and its permalink (CGU
4.1.2) — read from the notice THIS NODE INDEXED (`extra_at` over the
manifest's `path`), else from the snapshot's record, else the provider and
licence alone; and each of its pictures its `credit` where the plugin
declares `figure_credits` (CGU 4.1.1). Every value is a field of the
collection's own corpus, never another source's.

Nothing here reorders: the collapse keeps the first (best-ranked) hit's
place and drops the later repeats of the same record, which is the 05 §5.3
"one hit per work" rule, not a weight.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlencode

FIGURE_ROUTE = "/api/ask/figure"
NOT_HERE = "source not available here"


def figure_url(collection: str, uid: str, hash_: str, *, download: bool = False, view: bool = False) -> str:
    q = {"collection": collection, "uid": uid, "hash": hash_}
    if download:
        q["download"] = "1"
    if view:
        q["view"] = "1"
    return f"{FIGURE_ROUTE}?{urlencode(q)}"


def _entry(collection: str, uid: str, f: dict[str, Any], *, download: bool,
           credits: dict[int, str] | None = None) -> dict[str, Any]:
    out = {"hash": f["hash"], "media_type": f.get("media_type"), "bytes": f.get("bytes"),
           "url": figure_url(collection, uid, f["hash"], download=download)}
    if credits is not None:
        # the picture's credit, where the licence makes it a condition of its use
        out["credit"] = credits.get(f.get("seq"))
    return out


def _credits(plugin: Any, record: dict[str, Any]) -> dict[int, str] | None:
    """`{seq: credit}` where the plugin declares `figure_credits`, else None
    (and the pictures carry no `credit` key)."""
    of = getattr(plugin, "figure_credits", None)
    return dict(of(record)) if callable(of) else None


def of_record(collection: str, plugin: Any, record: dict[str, Any]) -> dict[str, Any] | None:
    """`pictures` of one source record: its own small image as the preview,
    else a VIEW of its first full image (`by: "view"`, rendered by this node
    for display only, never held or published: the operator, 2026-11-30),
    its full images as downloads, its `objectURL` as the link."""
    figs = [f for f in (record.get("figures") or []) if f.get("carried", True)]
    extra = record.get("extra") or {}
    # the record's own page: the Met's `objectURL`, another plugin's `page_key`
    link = extra.get(getattr(plugin, "page_key", None) or "objectURL") or None
    # pictures the origin gives and the collection's admitted rule does not
    # let a node hold (09 §9.5 origin_gaps "not-admitted": the Louvre's)
    away = any(g.get("why") == "not-admitted" for g in record.get("origin_gaps") or [])
    renditions = getattr(plugin, "renditions", None)
    small = renditions(record) if callable(renditions) else set()
    if not figs and not link and not away:
        return None
    uid = record["uid"]
    from app.ask.preview import VIEW_OF
    credits = _credits(plugin, record)
    own = next((f for f in figs if f.get("seq") in small), None)
    full = [f for f in figs if f.get("seq") not in small]
    if own is not None:
        preview = _entry(collection, uid, own, download=False, credits=credits) | {"by": "source"}
    else:
        first = next((f for f in full if f.get("media_type") in VIEW_OF), None)
        preview = ({"hash": first["hash"], "media_type": "image/png", "bytes": None,
                    "url": figure_url(collection, uid, first["hash"], view=True), "by": "view"}
                   if first is not None else None)
        if preview is not None and credits is not None:
            preview["credit"] = credits.get(first.get("seq"))
    return {"preview": preview,
            "downloads": [_entry(collection, uid, f, download=True, credits=credits)
                          for f in figs if f.get("seq") not in small],
            "link": link,
            "at": getattr(plugin, "pictures_at", None) or "the Met",
            "away": away}


def of_step(name: str, label: str, her: dict[str, Any], source_name: str | None,
            source_plugin: Any, source: dict[str, Any] | None, *,
            accuracy: dict[str, Any] | None = None) -> dict[str, Any]:
    """`described` on one of her hits: the source record she read and ITS
    pictures (its preview by `of_record`'s rule, never hers: she carries no
    plate, 2026-11-30) — or "source not available here". `accuracy` is her
    author's measured R for the source record's stratum
    (`reliability.accuracy`; 05 §5.3, amended 2026-12-13): shown beside
    "described by", never an order."""
    src = (her.get("extra") or {}).get("source") or {}
    out: dict[str, Any] = {"by": label, "source_uid": src.get("uid")}
    if accuracy is not None:
        out["accuracy"] = accuracy
    if source is None or source_name is None:
        out["says"] = NOT_HERE
        return out
    pics = of_record(source_name, source_plugin, source) or {"preview": None, "downloads": [], "link": None}
    out.update(source_collection=source_name, title=source.get("title") or "", pictures=pics,
               # 02 §2.7: read against an earlier content of the record, shown and labelled
               stale=bool(src.get("content_hash")) and src.get("content_hash") != source.get("content_hash"))
    said = attribution(source_plugin, source)
    if said is not None:
        out["attribution"] = said
    return out


def attribution(plugin: Any, record: dict[str, Any] | None) -> dict[str, Any] | None:
    """The hit's `attribution` from one record (or `extra_at`'s partial one),
    where the plugin declares it; None otherwise. Its `link` is kept only as
    an http(s) URL with a host (`ask_pdf.safe_url`, the PDF's own rule):
    whatever a corpus holds there, the page, the reader, the PDF and the API
    never carry a `javascript:` or `file:` link — autoescaping does not stop
    one in an href."""
    of = getattr(plugin, "attribution", None)
    if not callable(of):
        return None
    said = of(record or {})
    if isinstance(said, dict) and said.get("link") is not None:
        from app.ask.ask_pdf import safe_url
        said = {**said, "link": safe_url(str(said["link"]))}
    return said


#: the manifest rows `attributions` reads: by the primary key, one indexed
#: probe per uid (plan-checked in tests/ask/test_pictures.py)
PATH_OF_SQL = "SELECT uid, path FROM documents WHERE uid IN ({})"


def attributions(collection: Any, plugin: Any, records: dict[str, dict[str, Any] | None]) -> dict[str, dict[str, Any]]:
    """`{uid: attribution}` for the records of ONE collection, each read from
    the notice THIS NODE INDEXED where the plugin can read it (`extra_at`
    over the manifest's `path`: a notice fetched after the last snapshot has
    no record yet, one revised since carries its newer date), else from the
    snapshot's record `records[uid]`, else the plugin's bare line (its
    provider and licence: the corpus states nothing more here). Empty where
    the plugin declares no attribution. A manifest that cannot be read falls
    back to the records, never fails the page."""
    if not callable(getattr(plugin, "attribution", None)) or not records:
        return {}
    read: dict[str, dict[str, Any]] = {}
    at = getattr(plugin, "extra_at", None)
    if callable(at) and collection is not None:
        try:
            from app.store import db
            uids = sorted(records)
            # read-only: no schema script, no write lock on a manifest the
            # worker's writers contend for (db.read_only_connect)
            con = db.read_only_connect(collection)
            rows = []
            if con is not None:
                try:
                    rows = con.execute(PATH_OF_SQL.format(",".join("?" * len(uids))), uids).fetchall()
                finally:
                    con.close()
            for uid, path in rows:
                extra = at(path) if path else None
                if extra is not None:
                    read[uid] = {"extra": extra}
        except Exception:   # noqa: BLE001 — the snapshot's records answer instead
            read = {}
    return {uid: attribution(plugin, read.get(uid) or rec) for uid, rec in records.items()}


def attributions_of(collection: Any, uids: list[str], *, root: Path | None = None) -> dict[str, dict[str, Any]]:
    """`attributions` for records of ONE collection known by uid alone (the
    reader, the answer's PDF): each record read from the snapshot as a hit's
    is, then `attributions`. Empty where its plugin declares none."""
    plugin = _plugin(collection)
    if collection is None or not uids or not callable(getattr(plugin, "attribution", None)):
        return {}
    codex = getattr(collection, "codex", None)
    records: dict[str, dict[str, Any] | None] = {}
    for uid in uids:
        try:
            if root is None:
                from app.ask import results as ask_results
                root = ask_results._root()
            records[uid] = _record(Path(root), collection.name, codex, uid) if codex is not None else None
        except Exception:   # noqa: BLE001 — no snapshot: the notice, or the bare line
            records[uid] = None
    return attributions(collection, plugin, records)


def attributions_named(name: str | None, uids: list[str]) -> dict[str, dict[str, Any]]:
    """`attributions_of` for a collection named as the page names it — never
    one hidden from the viewer (07 §7.8 `hidden`, as `ask_pdf._names`)."""
    if not name or not uids:
        return {}
    from app.engines import collections as collections_mod
    c = next((c for c in collections_mod.seen(collections_mod.load_all()) if c.name == name), None)
    return attributions_of(c, uids) if c is not None else {}


#: the collection's name on a hit while it is being placed (an API hit names
#: its collection by id only); removed before the hits leave (`_strip`)
_NAME = "_pictures_collection"


def _strip(hits: list[dict[str, Any]]) -> None:
    for h in hits:
        h.pop(_NAME, None)


#: a hit's per-leg ranks: the API's `legs`, the page's `leg_ranks`
_LEG_KEYS = ("legs", "leg_ranks")


def _merge_legs(into: dict[str, Any], other: dict[str, Any]) -> None:
    """The kept hit carries both hits' legs: per leg, the better (lower) rank."""
    for k in _LEG_KEYS:
        a, b = into.get(k), other.get(k)
        if not isinstance(b, dict):
            continue
        if not isinstance(a, dict):
            into[k] = dict(b)
            continue
        for leg, r in b.items():
            if r is not None and (a.get(leg) is None or r < a[leg]):
                a[leg] = r


def _merged_entry(h: dict[str, Any]) -> dict[str, Any]:
    """A hit merged into another, kept whole in what it says (Architecture,
    2026-11-29): its own collection, uid, chunk_id, text, legs and
    description."""
    out = {"collection": h.get(_NAME) or h.get("source_collection") or h.get("collection_id"),
           "uid": h.get("uid"), "chunk_id": h.get("chunk_id"), "text": h.get("text")}
    for k in _LEG_KEYS:
        if k in h:
            out[k] = dict(h[k]) if isinstance(h[k], dict) else h[k]
    if h.get("described") is not None:
        out["described"] = h["described"]
    return out


def collapse(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """ONE HIT PER SOURCE RECORD (05 §5.3, as amended for the step-sister):
    the hits naming one source record — its own and her readings of its
    figures — MERGE into one, at the place of the best-ranked of them (the
    first, a list being in rank order), the others' relative order unchanged
    (Architecture, 2026-11-29). NOTHING IS REMOVED (invariant 4 (4)): the
    kept hit carries `merged`, every hit merged into it, in rank order, each
    with its own collection, uid, chunk_id, text, legs and description (each
    figure's description with its plate); the kept hit's legs are, per leg,
    the better rank of them all; it carries the source record's pictures and
    her description, and `found_by` says which lists found it. The caller
    renumbers `rank`."""
    out: list[dict[str, Any]] = []
    at: dict[tuple[str, str], dict[str, Any]] = {}
    for h in hits:
        d = h.get("described")
        key = ((d.get("source_collection") or "", d.get("source_uid") or "") if d and d.get("source_uid")
               else (h.get(_NAME) or h.get("source_collection") or "", h.get("uid") or "")
               if h.get("pictures") is not None
               else None)
        if key is None or not key[1]:
            out.append(h)
            continue
        first = at.get(key)
        if first is None:
            h["found_by"] = ["description"] if d else ["record"]
            at[key] = h
            out.append(h)
            continue
        how = "description" if d else "record"
        if how not in first["found_by"]:
            first["found_by"].append(how)
        first.setdefault("merged", []).append(_merged_entry(h))
        _merge_legs(first, h)
        if d and "described" not in first:
            first["described"] = d
        if not d and h.get("pictures") is not None and first.get("pictures") is None:
            first["pictures"] = h["pictures"]
        if h.get("attribution") is not None and first.get("attribution") is None:
            first["attribution"] = h["attribution"]
    return out


def attach(result: dict[str, Any], *, root: Path | None = None, visible: set[str] | None = None) -> None:
    """THE PAGE'S: `pictures` and `described` on the hits that have them,
    then the collapse. A failure is said under `withheld`, never fatal."""
    hits = result.get("hits") or []
    if not hits:
        return
    try:
        _attach(hits, root=root, visible=visible, name_of=lambda h: h.get("source_collection"))
        result["hits"] = collapse(hits)
        _strip(hits)
    except Exception as e:   # noqa: BLE001 — pictures that cannot be placed are said, never fatal
        result["withheld"] = list(result.get("withheld") or []) + [
            {"collection": None, "collection_id": None, "shards": "all",
             "reason": f"pictures not attached: {type(e).__name__}: {e}"[:300]}]


def _record(root: Path, name: str, codex: Any, uid: str) -> dict[str, Any] | None:
    from app.ask import figures as figures_mod
    from app.hold import collection as col
    from app.share import seeder
    tree = col.shard_dir_of(root, name)
    try:
        snap = seeder.cached_snapshot(tree)
    except Exception:   # noqa: BLE001 — no snapshot: the unpublished record below
        snap = None
    got = figures_mod.record_of(tree, snap, uid, figures_mod._order(codex)) if snap is not None else None
    from app.engines import collections as collections_mod
    from app.ask import unpublished
    if got:
        if not unpublished.withheld_in(got[0]):
            return got[0]
        # PICTURES THE SNAPSHOT'S RULE WITHHELD, held here since (operator,
        # 2026-12-17: "The images are downloaded from the source for local
        # use only, this fucking show them!!!"): the record this node holds
        held = unpublished.record(collections_mod.by_name(name), uid)
        return held if held and held.get("figures") else got[0]
    # A RECORD NEWER THAN THE SNAPSHOT: the one this node holds, from its
    # origin (app/ask/unpublished.py; operator, 2026-12-17)
    # A step-sister's too: her reading, parsed by her plugin from her corpus
    # (louvre-described has no snapshot at all)
    return unpublished.record(collections_mod.by_name(name), uid)


def attach_lists(lists: list[dict[str, Any]], source_of: dict[int, Any], *, root: Path | None = None,
                 visible: set[str] | None = None) -> list[dict[str, Any]]:
    """THE API'S (05 §5.3; the operator, 2026-11-29, "A: API carries them"):
    the same `pictures`, `described` and collapse on each ranked list of
    `louise_search`, `rank` renumbered, so the page and the API give the same
    hits in the same order (07 §7.4). `source_of`: id(hit) -> its collection.
    Returns the withheld entries, if any."""
    try:
        for lst in lists:
            hits = lst.get("hits") or []
            _attach(hits, root=root, visible=visible,
                    name_of=lambda h: getattr(source_of.get(id(h)), "name", None))
            kept = collapse(hits)
            _strip(hits)
            for i, h in enumerate(kept, 1):
                h["rank"] = i
            lst["hits"] = kept
    except Exception as e:   # noqa: BLE001 — pictures that cannot be placed are said, never fatal
        return [{"collection": None, "collection_id": None, "shards": "all",
                 "reason": f"pictures not attached: {type(e).__name__}: {e}"[:300]}]
    return []


def _attach(hits: list[dict[str, Any]], *, root: Path | None, visible: set[str] | None,
            name_of) -> None:
    from app.engines import collections as collections_mod
    from app.ask import retrieval
    from app.ask import results as ask_results
    from app.hold import codex as cx, collection as col
    root = Path(root) if root is not None else ask_results._root()
    by_name = {c.name: c for c in collections_mod.load_all()}
    if visible is None:
        visible = {c.name for c in collections_mod.load_public()}
    #: per collection: (the collection, its plugin, {uid: record or None},
    #: [(the dict to carry it, uid)]) — read once per collection, below
    said: dict[str, tuple[Any, Any, dict[str, Any], list[tuple[dict[str, Any], str]]]] = {}

    def wants(c: Any, plugin: Any, uid: str, rec: dict[str, Any] | None, into: dict[str, Any]) -> None:
        if not callable(getattr(plugin, "attribution", None)) or not uid:
            return
        entry = said.setdefault(c.name, (c, plugin, {}, []))
        if entry[2].get(uid) is None:
            entry[2][uid] = rec
        entry[3].append((into, uid))

    for h in hits:
        c = by_name.get(name_of(h) or "")
        if c is not None:
            h[_NAME] = c.name
        codex = getattr(c, "codex", None)
        if codex is None or not h.get("chunk_id") or codex.license.cls == "red":
            continue
        uid = h.get("uid") or retrieval.record_of(h)
        h["uid"] = uid
        if cx.is_step(codex):
            her = _record(root, c.name, codex, uid)
            if her is None:
                continue
            try:
                src_name = col.step_source(root, codex)
            except Exception:   # noqa: BLE001 — not held here
                src_name = None
            src_c = by_name.get(src_name or "")
            shown = src_c is not None and src_name in visible and src_c.codex.license.cls != "red"
            src_uid = ((her.get("extra") or {}).get("source") or {}).get("uid")
            source = _record(root, src_name, src_c.codex, src_uid) if shown and src_uid else None
            label = codex.step_of["method"]["model"]["label"]
            from app.hold import reliability
            h["described"] = of_step(c.name, label, her, src_name if shown else None,
                                     _plugin(src_c), source,
                                     accuracy=reliability.accuracy(getattr(codex, "reliability", None) or (),
                                                                   codex.step_of["method"], source))
            if source is not None:
                wants(src_c, _plugin(src_c), src_uid, source, h["described"])
            continue
        plugin = _plugin(c)
        pictured = getattr(plugin, "renditions", None) is not None
        attributed = callable(getattr(plugin, "attribution", None))
        if not (pictured or attributed):
            continue
        rec = _record(root, c.name, codex, uid)
        if rec is not None and pictured:
            h["pictures"] = of_record(c.name, plugin, rec)
        if attributed:
            wants(c, plugin, uid, rec, h)
    for c, plugin, records, into in said.values():
        got = attributions(c, plugin, records)
        for d, uid in into:
            if got.get(uid) is not None:
                d["attribution"] = got[uid]


def _plugin(c: Any) -> Any:
    from app.engines.collections import PLUGIN_REGISTRY
    return PLUGIN_REGISTRY.get(getattr(c, "plugin", None) or "") if c is not None else None
