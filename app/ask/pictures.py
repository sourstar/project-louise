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


def _entry(collection: str, uid: str, f: dict[str, Any], *, download: bool) -> dict[str, Any]:
    return {"hash": f["hash"], "media_type": f.get("media_type"), "bytes": f.get("bytes"),
            "url": figure_url(collection, uid, f["hash"], download=download)}


def of_record(collection: str, plugin: Any, record: dict[str, Any]) -> dict[str, Any] | None:
    """`pictures` of one source record: its own small image as the preview,
    else a VIEW of its first full image (`by: "view"`, rendered by this node
    for display only, never held or published: the operator, 2026-11-30),
    its full images as downloads, its `objectURL` as the link."""
    figs = [f for f in (record.get("figures") or []) if f.get("carried", True)]
    extra = record.get("extra") or {}
    link = extra.get("objectURL") or None
    renditions = getattr(plugin, "renditions", None)
    small = renditions(record) if callable(renditions) else set()
    if not figs and not link:
        return None
    uid = record["uid"]
    from app.ask.preview import VIEW_OF
    own = next((f for f in figs if f.get("seq") in small), None)
    full = [f for f in figs if f.get("seq") not in small]
    if own is not None:
        preview = _entry(collection, uid, own, download=False) | {"by": "source"}
    else:
        first = next((f for f in full if f.get("media_type") in VIEW_OF), None)
        preview = ({"hash": first["hash"], "media_type": "image/png", "bytes": None,
                    "url": figure_url(collection, uid, first["hash"], view=True), "by": "view"}
                   if first is not None else None)
    return {"preview": preview,
            "downloads": [_entry(collection, uid, f, download=True) for f in figs if f.get("seq") not in small],
            "link": link}


#: what a picture not on this node says, by `figures_of`'s state (RULE 2: plain words)
ORIGIN_SAYS = {
    "not-fetched": "not fetched on this node",
    "not-admitted": "under its owner's rights: shown only at the source",
}


def of_origin(collection: Any, plugin: Any, record: dict[str, Any], *,
              root: Path | None = None) -> dict[str, Any] | None:
    """`pictures` of one record whose pictures are ORIGIN-ONLY (04 §4.4;
    docs/notes/origin-only-content.md §3), through THE resolution
    (`figures_of`): the preview is a held thumbnail, else a held image; the
    downloads are the held images; every picture not here is named
    (`elsewhere`: why, and the origin's page to see it), never fetched on
    display. `link` is the record's own page (its `extra.url`: a field of the
    record, from the corpus)."""
    from app.rage import origin_figures as of
    figs = of.figures_of(collection, record, root=root, plugin=plugin)
    link = (record.get("extra") or {}).get("url") or None
    if not figs and not link:
        return None
    name, uid = collection.name, record["uid"]
    held = [f for f in figs if f.state == "held"]
    images = [f for f in held if f.role != "thumbnail"]
    small = next((f for f in held if f.role == "thumbnail"), None) or (images[0] if images else None)

    def entry(f, download: bool) -> dict[str, Any]:
        return {"hash": f"sha256:{f.sha256}", "media_type": f.media_type, "bytes": f.bytes,
                "url": figure_url(name, uid, f"sha256:{f.sha256}", download=download)}
    # one line per picture of the origin not on this node — the thumbnail of
    # an image is the same picture, so only the images are counted
    away = [f for f in figs if f.state != "held" and f.role != "thumbnail"]
    return {"preview": entry(small, False) | {"by": "source"} if small is not None else None,
            "downloads": [entry(f, True) for f in images],
            "link": link,
            "at": getattr(plugin, "pictures_at", None) or getattr(plugin, "corpus_provider", None),
            "elsewhere": _elsewhere(away)}


def _elsewhere(away: list) -> list[dict[str, Any]]:
    """The pictures not on this node, one line per reason: `{n, says, credits}`."""
    out: dict[str, dict[str, Any]] = {}
    for f in away:
        says = ORIGIN_SAYS.get(f.state, f.state)
        row = out.setdefault(says, {"n": 0, "says": says, "credits": []})
        row["n"] += 1
        if f.credit and f.credit not in row["credits"]:
            row["credits"].append(f.credit)
    return list(out.values())


def of_step(name: str, label: str, her: dict[str, Any], source_name: str | None,
            source_plugin: Any, source: dict[str, Any] | None) -> dict[str, Any]:
    """`described` on one of her hits: the source record she read and ITS
    pictures (its preview by `of_record`'s rule, never hers: she carries no
    plate, 2026-11-30) — or "source not available here"."""
    src = (her.get("extra") or {}).get("source") or {}
    out: dict[str, Any] = {"by": label, "source_uid": src.get("uid")}
    if source is None or source_name is None:
        out["says"] = NOT_HERE
        return out
    pics = of_record(source_name, source_plugin, source) or {"preview": None, "downloads": [], "link": None}
    out.update(source_collection=source_name, title=source.get("title") or "", pictures=pics,
               # 02 §2.7: read against an earlier content of the record, shown and labelled
               stale=bool(src.get("content_hash")) and src.get("content_hash") != source.get("content_hash"))
    return out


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
    except Exception:   # noqa: BLE001 — no snapshot: nothing to read
        return None
    got = figures_mod.record_of(tree, snap, uid, figures_mod._order(codex))
    return got[0] if got else None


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
    from app import collections as collections_mod, retrieval
    from app.ask import results as ask_results
    from app.hold import codex as cx, collection as col
    root = Path(root) if root is not None else ask_results._root()
    by_name = {c.name: c for c in collections_mod.load_all()}
    if visible is None:
        visible = {c.name for c in collections_mod.load_public()}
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
            src_id = codex.step_of["collection_id"]
            try:
                src_name = col.name_of(root, src_id)
            except Exception:   # noqa: BLE001 — not held here
                src_name = None
            src_c = by_name.get(src_name or "")
            shown = src_c is not None and src_name in visible and src_c.codex.license.cls != "red"
            src_uid = ((her.get("extra") or {}).get("source") or {}).get("uid")
            source = _record(root, src_name, src_c.codex, src_uid) if shown and src_uid else None
            label = codex.step_of["method"]["model"]["label"]
            h["described"] = of_step(c.name, label, her, src_name if shown else None,
                                     _plugin(src_c), source)
            continue
        plugin = _plugin(c)
        from app.rage import origin_only
        if origin_only.from_origin(codex):
            rec = _record(root, c.name, codex, uid)
            if rec is not None:
                h["pictures"] = of_origin(c, plugin, rec, root=root)
            continue
        if getattr(plugin, "renditions", None) is None:
            continue
        rec = _record(root, c.name, codex, uid)
        if rec is not None:
            h["pictures"] = of_record(c.name, plugin, rec)


def _plugin(c: Any) -> Any:
    from app.collections import PLUGIN_REGISTRY
    return PLUGIN_REGISTRY.get(getattr(c, "plugin", None) or "") if c is not None else None
