"""THE RECORD THIS NODE HOLDS, NOT YET PUBLISHED (the operator, 2026-12-17:
"Louvre and the met show no fucking image in the result and the result has
no link to show the original source").

A hit's pictures, its link and a step-sister's `described` were read from
the cached published snapshot alone (app/ask/pictures.py `_record`,
app/ask/figures.py `figure_place`). A record the node indexed after its last
snapshot — the Met's and the Louvre's objects fetched since, every reading of
a step-sister with no snapshot yet — has no line there, and its hit showed
nothing. It is the SAME record: the collection's own corpus, parsed by its
own plugin through the manifest row the index was built from
(`plugin_io.canonical_doc`, the records build's call), so what is shown is
what the next snapshot will publish (invariant 11; the collection's own
corpus only).

Its plates are read from the origin unit by the plugin (`plugin_io.figure_items`,
the container pass's call), each checked against the sha256 its record names,
and kept as a ONE-PLATE figures container (`hold.figures.write_container`)
under the preview store: derived, re-creatable, never published or shared
(invariant 6), so the route, the preview child and the download read it as
they read a SHARD's container.

The cache of parsed records is keyed on the manifest's path, the uid, the
unit's locator and its size and mtime: a stale hit is harmless — a plate a
record no longer names fails its hash and is not served (the content-identity
rule allows size and mtime to key a cache whose stale hit is verified).
"""
from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

#: the manifest row a record is parsed from: by the primary key, one probe
ROW_SQL = "SELECT uid, native_id, path, error FROM documents WHERE uid = ?"
#: parsed records kept per process
KEEP = 512
#: where one-plate containers are kept, under the preview store
LIVE_DIR = "live"

_cache: "OrderedDict[tuple, tuple[dict[str, Any], dict[str, Any], dict[str, str]]]" = OrderedDict()
_lock = threading.Lock()


def _plugin(collection: Any) -> Any:
    from app.collections import PLUGIN_REGISTRY
    return PLUGIN_REGISTRY.get(getattr(collection, "plugin", None) or "")


def _row(collection: Any, uid: str) -> dict[str, Any] | None:
    from app import db
    con = db.read_only_connect(collection)
    if con is None:
        return None
    try:
        r = con.execute(ROW_SQL, (uid,)).fetchone()
    finally:
        con.close()
    if r is None or r["error"]:
        return None                     # not indexed, or removed from every selection
    return {"uid": r["uid"], "native_id": r["native_id"], "path": r["path"]}


def _stamp(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _parsed(collection: Any, uid: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]] | None:
    """(the record, its manifest row, {bare sha256: href}) or None."""
    plugin = _plugin(collection)
    if plugin is None or getattr(collection, "manifest_path", None) is None:
        return None
    row = _row(collection, uid)
    if row is None:
        return None
    stamp = _stamp(row["path"])
    if stamp is None:
        return None
    key = (str(collection.manifest_path), uid, row["path"], stamp)
    with _lock:
        got = _cache.get(key)
        if got is not None:
            _cache.move_to_end(key)
            return got
    from app import plugin_io
    from app.hold import figures as fig
    from app.pack import records
    doc = plugin_io.canonical_doc(plugin, row)
    sections = [[n or "", b or ""] for n, b in doc.sections]
    rec: dict[str, Any] = {
        "uid": doc.uid, "native_id": str(row["native_id"]), "lang": doc.language or "und",
        "title": doc.title or "", "creators": list(doc.creators or []), "date": doc.date,
        "subjects": list(doc.subjects or []), "keys": list(doc.keys or []),
        "sections": sections, "extra": dict(doc.extra or {}),
        "content_hash": records.content_hash(doc.title or "", sections),
        "origin_hash": doc.raw_hash,
        "figures": [f.as_record() for f in (doc.figures or [])],
        "origin_gaps": records.origin_gaps(getattr(doc, "origin_gaps", None)),
    }
    hrefs = {fig.bare(f.sha256): f.href for f in (doc.figures or []) if f.carried}
    got = (rec, row, hrefs)
    with _lock:
        _cache[key] = got
        while len(_cache) > KEEP:
            _cache.popitem(last=False)
    return got


def record(collection: Any, uid: str) -> dict[str, Any] | None:
    """The record `uid` as the next snapshot will publish it, parsed now from
    the collection's corpus; None where the manifest does not hold it, the
    unit is gone, or the plugin cannot parse it (said nowhere: the hit shows
    what the snapshot gives, as before)."""
    if collection is None or not uid:
        return None
    try:
        got = _parsed(collection, uid)
    except Exception:   # noqa: BLE001 — a unit that does not parse shows no pictures, never fails the page
        return None
    return got[0] if got else None


def plate(collection: Any, uid: str, want: str, store: Path) -> Path | None:
    """A one-plate figures container holding the plate `want` (bare sha256)
    of the live record `uid`, made under `store/live/` on a miss from the
    origin unit, its bytes checked against `want`; None where the record does
    not name it or the origin does not give it."""
    from app import plugin_io
    from app.hold import figures as fig
    got = _parsed(collection, uid)
    if got is None:
        return None
    _rec, row, hrefs = got
    href = hrefs.get(want)
    if href is None:
        return None
    path = Path(store) / LIVE_DIR / want[:2] / f"{want}.figures"
    try:
        if want in fig.read_index(path):
            return path
    except (fig.FigureError, OSError, KeyError):
        pass
    data = None
    for h, b in plugin_io.figure_items(_plugin(collection), row, {want: href}):
        if fig.bare(h) == want:
            data = b
    if data is None or hashlib.sha256(data).hexdigest() != want:
        return None                     # the origin's bytes are not the plate the record names
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.part")
    try:
        fig.write_container(tmp, {want: data})
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return path
