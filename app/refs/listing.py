"""THE REFERENCE SOURCES, LISTED (operator, 2026-11-30: "List them as well";
docs/notes/library-references.md): the Library's third kind beside
collections and annotations, read only (RULE 2: shown, never a form).

A reference source (06 §6.5) is a node-local table set in refs.db, synced by
`louise dev refs-sync`, consulted for facts by key and never ranked
(invariant 4). One row per registered source, from the registry and ONE
small table, `ref_meta`:
- its counts are the ones the last completed sync wrote there
  (`store.sync_source`), never counted here: a COUNT over refs.db's large
  tables ran past 60 s from a shell;
- the store is opened READ ONLY and never created: a page view writes
  nothing, and a node with no store yet lists every source as not synced.

The page and `GET /api/refs` give the same rows (07 §7.4)."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from ..store import config

#: what a reference source is, wherever it is shown
LOCAL_ONLY = "local only: a reference source is node-local state and never travels (06 §6.5)"


def _meta(path: Path) -> tuple[dict[str, dict[str, Any]], str | None]:
    """ref_meta's rows by source, and why they could not be read (or None)."""
    if not path.is_file():
        return {}, None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as e:
        return {}, f"the reference store cannot be opened just now ({e})"
    try:
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT * FROM ref_meta").fetchall()
        return {r["source_id"]: dict(r) for r in rows}, None
    except sqlite3.Error as e:
        return {}, f"the reference store cannot be read just now ({e})"
    finally:
        con.close()


def _title(source: Any) -> str:
    """The first line of the source module's docstring: what it is."""
    doc = getattr(sys.modules.get(type(source).__module__), "__doc__", None) or ""
    return next((line.strip() for line in doc.splitlines() if line.strip()), "")


def _ack(source_id: str, source: Any, license_class: str | None, src: str | None) -> str | None:
    """The acknowledgement state of a yellow or red source (invariant 9), by
    the same resolutions `louise dev refs-sync` applies (tools/sync_refs.py:
    eurovoc's own record, app/engines/licensing.py's for every other source, at
    `<src>/<its ref_dir, else its id>`): None for a green one."""
    if license_class not in ("yellow", "red"):
        return None
    if not src:
        return "not known until it is synced: its terms are read from the folder the sync is given"
    from . import eurovoc
    if source_id == eurovoc.SOURCE_ID:
        base = Path(src) / eurovoc.DIR
        why = eurovoc.held_back(base) if base.is_dir() else f"{base}: not there"
    else:
        from ..engines import licensing
        base = Path(src) / getattr(source, "ref_dir", source_id)
        why = licensing.ref_held_back(base, source_id) if base.is_dir() else f"{base}: not there"
    return "acknowledged" if why is None else why


def listing(path: Path | None = None) -> dict[str, Any]:
    """Every registered reference source, as the Library shows it."""
    from . import REFS_REGISTRY
    meta, unreadable = _meta(Path(path) if path is not None else config.refs_db_path())
    sources = []
    for sid, source in REFS_REGISTRY.items():
        m = meta.get(sid) or {}
        try:
            info = json.loads(m.get("sync_info") or "{}")
        except ValueError:
            info = {}
        cls = getattr(getattr(source, "license_class", None), "value", None)
        tables = [t.name for t in source.schema().tables]
        synced = m.get("synced_at")
        rows = info.get("tables") if isinstance(info.get("tables"), dict) else None
        sources.append({
            "source": sid,
            "title": _title(source),
            "namespaces": list(getattr(source, "namespaces", None) or []),
            "tables": tables,
            "license": cls,
            "ack": _ack(sid, source, cls, info.get("src")),
            "credit": getattr(source, "attribution", None),
            "version": source.ref_version,
            "synced_version": m.get("ref_version"),
            "synced_at": synced,
            "src": info.get("src"),
            "rows": rows,
            "says": ("not synced yet: `louise dev refs-sync --src <folder>` syncs it" if synced is None
                     else "not counted yet: the next sync counts its rows" if rows is None
                     else None),
            "shared": LOCAL_ONLY,
        })
    return {"sources": sources, "unreadable": unreadable}
