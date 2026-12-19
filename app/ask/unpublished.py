"""A HIT NEWER THAN THE SNAPSHOT (operator, 2026-12-17: "Louvre and the met
show no image in the result and the result has no link to show the original
source. Fix it NOW!").

A hit's pictures, its link to the object's page and the plates the figure
route serves were read from the collection's published snapshot alone
(`pictures._record`, `figures.figure_place`). A record indexed since that
snapshot — the Met while it is still downloading, the Louvre's notices newer
than its last snapshot, every reading of a step-sister with no snapshot yet
(louvre-described) — had none: no preview, no download, no link, no
`described`.

Here such a record is the one THIS NODE HOLDS: its manifest row's origin
unit, parsed by the collection's own plugin (`plugin_io.canonical_doc`, the
parse every stage uses — the record a records build would write, its
`figures` and `extra` included). Nothing comes from outside the collection's
corpus (the fundamental rule): the origin is its corpus.

A plate of such a record is served from a container this node writes of it
on first ask (`figures.write_container`: verified against the hash the
record names, read back by the same readers as a published one) — DERIVED,
re-creatable data, kept under `LOUISE_CACHE_DIR` where one is named (app/
derived.py; invariant 6), never published or exchanged: a VIEW of the bytes
the node holds (CLAUDE.md, "A rendering for display is a view").

Standardized alternative, written down: publishing the snapshot more often
makes every hit's record a published one; this covers the time between.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

KIND = "figure-unpublished"

#: parsed records kept per process, by (collection, uid, the row's origin hash)
_CACHE_MAX = 256
_cache: "OrderedDict[tuple[str, str, str], dict[str, Any] | None]" = OrderedDict()
_lock = threading.Lock()


def _row(collection, uid: str):
    from app.store import db
    con = db.connect(collection, shared=True)
    try:
        return con.execute("SELECT uid, native_id, path, txt_hash FROM documents WHERE uid=?",
                           (uid,)).fetchone()
    finally:
        con.close()


def _mark_stamp(path: str) -> str:
    from app.rage import degraded
    try:
        st = degraded.path_of(Path(path)).stat()
    except OSError:
        return "-"
    return f"{st.st_size}.{st.st_mtime_ns}"


def withheld_in(rec: dict[str, Any] | None) -> bool:
    """Whether a published record names a picture its rule withheld
    (`origin_gaps` "not-admitted"): one this node may hold since — the
    Louvre's rule 2 (operator, 2026-12-17) holds every picture for local use."""
    return any(str(g.get("why")) == "not-admitted" for g in (rec or {}).get("origin_gaps") or [])


def record(collection, uid: str) -> dict[str, Any] | None:
    """The record this node holds for `uid`, parsed from its origin unit, in
    the record line's shape for what a hit shows (`uid`, `native_id`,
    `title`, `extra`, `figures`, `origin_gaps`) plus `_hrefs` {hash: href}
    and `_locator`, ours alone; None where it holds no such unit or the
    plugin cannot parse it."""
    if collection is None or not uid:
        return None
    try:
        row = _row(collection, uid)
    except Exception:   # noqa: BLE001 — no manifest, no record: the hit shows what it has
        return None
    if row is None or not row["path"]:
        return None
    # the unit's mark too: pictures landed later change the parse, not the
    # notice's bytes. A stamp of a DERIVED cache, whose stale hit is harmless
    # (CLAUDE.md, the content-identity rule)
    key = (str(collection.name), uid, f'{row["txt_hash"] or row["path"]}|{_mark_stamp(row["path"])}')
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    got = _parse(collection, row)
    with _lock:
        _cache[key] = got
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return got


def _parse(collection, row) -> dict[str, Any] | None:
    from app.engines import plugin_io
    from app.pack import records as records_mod
    try:
        plugin = collection.plugin_instance()
        if plugin_io.stale_unit(plugin, row, collection):
            return None
        doc = plugin_io.canonical_doc(plugin, row)
    except Exception:   # noqa: BLE001 — a unit that cannot be parsed shows nothing more than before
        return None
    figures = list(doc.figures or [])
    return {
        "uid": doc.uid,
        "native_id": str(row["native_id"]),
        "title": doc.title or "",
        "creators": list(doc.creators or []),
        "extra": dict(doc.extra or {}),
        # 09 §9.5's, as the records build computes it: what a step-sister's
        # reading names as the content it read (`pictures.of_step`'s `stale`);
        # without it every reading of an unpublished source read as stale
        "content_hash": records_mod.content_hash(doc.title or "", [[n or "", b or ""] for n, b in doc.sections]),
        "figures": [f.as_record() for f in figures],
        "origin_gaps": records_mod.origin_gaps(getattr(doc, "origin_gaps", None)),
        "_hrefs": {f.sha256: f.href for f in figures if f.carried},
        "_locator": str(row["path"]),
    }


def store(shard_tree: Path) -> Path:
    """Where the plates of unpublished records are kept: the fast drive when
    the node names one, else `<name>/state/figure-unpublished`."""
    from app.store import derived
    return derived.place(KIND, Path(shard_tree)) or (Path(shard_tree).parent / "state" / KIND)


def container(collection, shard_tree: Path, rec: dict[str, Any], want: str) -> Path | None:
    """A container holding the plate `want` of `rec`, written on first ask
    from the origin unit (verified against its hash); None where the unit
    does not hold it."""
    from app.hold import figures as fig
    path = store(shard_tree) / want[:2] / f"{want}.fig"
    if path.is_file():
        return path
    href = next((h for k, h in (rec.get("_hrefs") or {}).items() if fig.bare(str(k)) == want), None)
    if href is None:
        return None
    try:
        plugin = collection.plugin_instance()
        got = plugin.read_figures(Path(rec["_locator"]), rec["native_id"], {want: href})
        path.parent.mkdir(parents=True, exist_ok=True)
        fig.write_container(path, {want: got[want]})
    except Exception:   # noqa: BLE001 — not readable now: the route answers 404, as for any plate not held
        return None
    return path
