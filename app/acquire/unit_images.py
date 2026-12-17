"""THE PER-OBJECT UNIT'S IMAGES: images first, the JSON last — one loop for
every image collection whose unit is an object's JSON and the image files it
names (the Met, app/acquire/met.py; the Louvre, app/acquire/louvre.py). It is
the Met's own loop, moved here unchanged so both units run it (Architecture,
2026-12-11, the operator's choice A: "What the Met does for its images, the
Louvre does for its admitted pictures, through the same code").

`land` is called once the unit's JSON is STAGED beside its completion mark
and checked, and lands every image the caller names:

  * an image already held is not fetched again unless the unit is a
    REVISION (`revision=True`): then each is asked again with its ETag
    (below) and, where the origin gives new bytes, landed beside the held one
    (`<name>.staged`) and replaces it, since the origin replaces in place
    (invariant 11, "dropped where it replaces in place"); a held file the new
    JSON no longer names is removed;
  * every byte through the transport's `fetch_if_changed` (`fetch_one`
    where it has none), which draws from the budget per chunk (invariant 5),
    each image's host through `endpoint_for`;
  * an image the origin answers 404 or 410 for is RAGE's degraded unit
    (app/rage/degraded.py): the unit is kept, marked with the images it
    lacks and the origin's token it was judged against (`origin_modified`),
    asked again only when that moves (a callable: the Met's token is a CSV
    row, read only where an image is missing); given whole, the mark is cleared. A
    held image now answered 404 is kept: never less than the origin gave;
  * WITHHELD parts (Architecture, 2026-12-11, Q1/Q4): `withheld`, the
    images the caller's written admitted rule does not let a node hold, are
    never fetched; `vet(path)`, where given, judges a landed image against
    that same written rule before it is kept, and a reason (a string) drops
    its bytes. Both go into RAGE's
    mark (`degraded.mark(withheld=…)`), `{part, url, why}`, which makes the
    record's `origin_gaps` "not-admitted" and does not make the unit
    degraded (the Louvre's pictures: its credit, a protected work, over the
    CGU's medium definition);
  * AN ANSWER THAT IS NO PICTURE (`vet` raises `Unreadable`: a WAF's or a
    maintenance page answered 200 once) is never withheld — withheld is the
    written rule's word alone (Architecture's review of #1329, B1): it is a
    LACK, `why` "unreadable" (09 §9.5), the unit degraded and the picture
    asked again with it, as a 404's;
  * the staged JSON replaces the completion mark LAST, so a unit is held
    whole or not at all (invariant 2), and a pass stopped between two images
    resumes there.

A REVISION ASKS EACH HELD IMAGE WITH ITS ETAG (2026-12-12; München, the Met's
CSV of 12-06 against 12-07: 2,846 rows changed, 2,048 of them, 72 %, in
"Metadata Date" alone — the Met re-stamps its records nightly — and each
re-downloaded every image of its object to identical bytes). Every image is
asked through the transport's `fetch_if_changed`, the conditional GET the
Met's CSV is asked by (RFC 9110 §13.1.2, If-None-Match): with the ETag it was
landed with where the unit's ledger holds one, else whole. A 304 keeps the
held file untouched — no `.staged`, no byte, no replace — and `vet` judges it
as it would judge those bytes landed again; a 200 lands as before and its
ETag is recorded. A 304 stating another ETag than the one sent (a weak match,
§13.1.2) is not taken: the image is asked again, whole.

THE CONTENT RULE (CLAUDE.md, "a file's change is judged by its content"): the
ETag is the ORIGIN's validator of its own bytes (RFC 9110 §8.8.3), used only
to decide WHETHER to download them again; it never stands for what is held.
Every byte held is still hashed by the plugin's `fetch` at build (each figure
is named by its sha256, 09 §9.5). Only a STRONG ETag is kept and sent; a weak
one (`W/"…"`) or none: the image is fetched whole at every revision. The Met's
image host is IIS (measured 2026-12-12: `server: Microsoft-IIS/10.0`), whose
ETag is the file's last-write FILETIME and a change number, a time the origin
keeps rather than a digest: new bytes the origin wrote under the same
last-write time would be answered 304. So the ETag decides only WHEN
(Architecture, 2026-12-12, as B4 of #1323 decided for the Louvre's sitemap,
louvre.FULL_READ_S): a tick may decide only when to look again (CLAUDE.md's
content rule). A 304 is taken only for bytes fetched WHOLE within the last
`ETAG_TRUST_S` (7 days, the within-snapshot cadence: app/hold/update.py
WITHIN_EVERY on met-snapshots); past it the image is asked whole, and a 304
never renews the term. No image is vouched for by the origin's timestamp
alone for longer than one within-snapshot; the saving is per re-stamp within
that week (72 % of 12-07's changed rows were re-stamps only).

THE LEDGER, `.<mark>.etags.json` beside the unit (hidden, as RAGE's mark):
`{"images": {name: {url, etag, size, fetched}}}`, `fetched` the UTC epoch
second its bytes last landed whole (a 200; a 304 leaves it). An entry is sent
only for the URL it was given for, within `ETAG_TRUST_S` of `fetched`, and
only while the held file has its size (a size that differs asks whole: a
size decides WHEN, never that nothing changed); one with no `fetched`, or a
`fetched` in the future, is no entry (asked whole once). The writes are
ordered so that a kill anywhere never leaves an ETag naming bytes that are
not the held file's: an entry whose file is gone or resized is dropped before
any image lands; in a revision every image about to be replaced or removed
loses its entry BEFORE the first replace and the new ETags are written AFTER
the last; a first landing writes its ETags after its images. A stop in
between costs a whole fetch at the next revision, never a wrong 304. It is
no corpus content: discovery's stamp skips it (`signed`), fetch and parse
never open it, a corpus torrent leaves it out as every hidden file
(torrent_publish._hidden), and `land` keeps it where a revision removes what
the JSON no longer names. THE STANDARD NOT ADOPTED: an RFC 9111 cache for
httpx (hishel) stores the validators per URL, but beside a second copy of
every body in its own store; the ledger keeps the validator alone, next to
the one copy the corpus holds.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.rage import degraded

from .spec import Endpoint, RemoteFile, TransportError

#: the statuses that say the origin does not have the file
GONE_STATUSES = (404, 410)


def gone_status(e: BaseException) -> int | None:
    """The status of a fetch the origin answered "no such file" (404, 410),
    from the `httpx.HTTPStatusError` the transport raised it from; None for
    any other fault (a 5xx, a timeout: the engine's deferral)."""
    cause = e.__cause__
    if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code in GONE_STATUSES:
        return cause.response.status_code
    return None


class Unreadable(Exception):
    """`vet`'s answer for bytes that are no picture it reads: a lack, never a
    withheld part (module docstring)."""


#: the unit's ETag ledger, beside its completion mark (module docstring)
ETAGS_SUFFIX = ".etags.json"
#: how long after its bytes last landed whole an image may be answered by a
#: 304 (module docstring, "the ETag decides only WHEN"): the within-snapshot
#: cadence, app/hold/update.py WITHIN_EVERY (branch met-snapshots)
ETAG_TRUST_S = 7 * 24 * 3600
#: RFC 9110 §8.8.3's strong entity-tag: an opaque-tag, no `W/`
_STRONG = re.compile(r'"[\x21\x23-\x7e\x80-\xff]*"')


def etags_path(mark: Path) -> Path:
    """The ledger of the unit whose completion mark is `mark`: hidden, so no
    image is ever named so (an image's name never starts with a dot: the
    Met's `image_name`, which the Louvre's names go through too)."""
    mark = Path(mark)
    return mark.with_name(f".{mark.name}{ETAGS_SUFFIX}")


def signed(mark: Path, f: Path) -> bool:
    """Whether `f`, a file of `mark`'s unit directory, is one the unit's
    discovery stamp covers: every file there but an image a revision staged
    and the ETag ledger (with its temporary), which no record byte comes
    from (module docstring). RAGE's degraded mark is covered: parse reads it."""
    name = Path(f).name
    ledger = etags_path(mark).name
    return not name.endswith(".staged") and name not in (ledger, ledger + ".tmp")


def strong(etag) -> str | None:
    """`etag` where it is a strong entity-tag (RFC 9110 §8.8.3), else None."""
    return etag if isinstance(etag, str) and _STRONG.fullmatch(etag) else None


def _whole_second(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def read_etags(mark: Path, *, now: float | None = None) -> dict[str, dict]:
    """The ledger's entries, `{name: {url, etag, size, fetched}}`; none where
    it is absent or unreadable (every image then asked whole). An entry with
    no whole-second `fetched`, or one later than `now` (default: the clock),
    is dropped."""
    now = time.time() if now is None else now
    try:
        doc = json.loads(etags_path(mark).read_bytes())
    except (OSError, ValueError):
        return {}
    images = doc.get("images") if isinstance(doc, dict) else None
    if not isinstance(images, dict):
        return {}
    return {str(n): {"url": e["url"], "etag": e["etag"], "size": e["size"], "fetched": e["fetched"]}
            for n, e in images.items()
            if isinstance(e, dict) and isinstance(e.get("url"), str) and strong(e.get("etag"))
            and _whole_second(e.get("size")) and _whole_second(e.get("fetched"))
            and e["fetched"] <= now}


def _write_etags(mark: Path, entries: dict[str, dict]) -> None:
    """The ledger holds `entries`, written atomically; removed when empty;
    not written where it already holds them."""
    path = etags_path(mark)
    if not entries:
        path.unlink(missing_ok=True)
        return
    body = json.dumps({"images": entries}, sort_keys=True).encode("utf-8")
    try:
        if path.read_bytes() == body:
            return
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(body)
    os.replace(tmp, path)


def _held_etags(mark: Path, now: float) -> dict[str, dict]:
    """The ledger's entries whose file is held at the size recorded; any
    other is dropped from the ledger NOW, before an image lands where it
    named one (module docstring)."""
    unit = Path(mark).parent
    out = {}
    for name, e in read_etags(mark, now=now).items():
        try:
            if (unit / name).stat().st_size == e["size"]:
                out[name] = e
        except OSError:
            continue
    _write_etags(mark, out)
    return out


def _ask(transport, ep: Endpoint, remote: RemoteFile, into: Path,
         etag: str | None) -> tuple[int | None, str | None]:
    """(bytes landed in `into`, or None on a 304 for `etag` with `into`
    untouched; the ETag the origin states). A transport with no conditional
    GET fetches whole and states none."""
    ask_if = getattr(transport, "fetch_if_changed", None)
    if ask_if is None:
        return transport.fetch_one(ep, remote, into, 0), None
    got, stated = ask_if(ep, remote, into, etag)
    if got is None and etag is not None and stated != etag:
        # a 304 naming another ETag than the one sent — a weak match (RFC
        # 9110 §13.1.2): not shown to be the held bytes, so asked whole
        etag = None
        got, stated = ask_if(ep, remote, into, None)
    if got is None and etag is None:
        raise TransportError(f"{ep.url}/{remote.remote}: 304 to a request without a validator")
    return got, stated


@dataclass
class Landed:
    """What `land` did: the bytes it moved, and the images withheld
    (`{part, url, why}` each), the caller's and `vet`'s."""
    moved: int = 0
    withheld: list[dict] = field(default_factory=list)


def land(transport, mark: Path, staged: Path, images: list[tuple[str, str]], *,
         endpoint_for: Callable[[str], tuple[Endpoint, str]], revision: bool, origin: str,
         origin_modified: Callable[[], str | None], moved: int = 0, keep: frozenset[str] = frozenset(),
         withheld: list[dict] = (), vet: Callable[[Path], str | None] | None = None,
         now: float | None = None, revisit: Callable[[dict], bool] | None = None) -> Landed:
    """Every image of `images` (`(url, file name)`, in order) landed beside
    `mark`, then `staged` (the unit's checked JSON) put in its place (module
    docstring). `origin` names the origin in a degraded mark's words; `keep`,
    the unit's other files a revision must not remove; `moved`, the bytes the
    JSON already moved; `now`, the clock the ledger is judged and stamped by
    (default: the time `land` starts, so a `fetched` is never later than its
    bytes)."""
    now = time.time() if now is None else now
    out = Landed(moved=moved, withheld=[dict(w) for w in withheld])
    unit = mark.parent
    lacks: list[dict] = []
    # what a stopped pass already landed and dropped (`vet`), kept withheld
    # rather than fetched again; a revision judges every image anew
    # — only what `vet` dropped: a part the caller's rule withheld before and
    # now asks for (the rule changed: the Louvre's, 2026-12-17) is fetched
    before = {} if revision else {d["part"]: d for d in (degraded.read(mark) or {}).get("withheld") or []
                                  if not (revisit is not None and revisit(d))}
    tags = _held_etags(mark, now)              # the ledger, each entry naming the held file
    fresh: dict[str, dict | None] = {}         # each image landed here: its entry, None if no strong ETag
    replaced: list[str] = []                   # a revision's images staged, to replace the held ones
    for url, name in images:
        target = unit / name
        if target.is_file() and not revision:   # landed by an earlier, stopped pass
            continue
        if name in before and before[name].get("url") == url:
            out.withheld.append(before[name])
            continue
        ep, path = endpoint_for(url)
        into = target.with_name(target.name + ".staged") if revision else target
        held = tags.get(name) if revision else None
        # THE ETAG DECIDES ONLY WHEN: sent within ETAG_TRUST_S of the bytes'
        # last whole landing, for the URL it was given for; else asked whole
        etag = (held["etag"] if held and held["url"] == url and now - held["fetched"] < ETAG_TRUST_S
                else None)
        try:
            got, stated = _ask(transport, ep, RemoteFile(rel_path=name, remote=path), into, etag)
        except TransportError as e:
            status = gone_status(e)
            if status is None:
                raise                          # the origin's episode: deferred, as before
            into.unlink(missing_ok=True)
            if not target.is_file():           # a held image is kept: never less than it gave
                lacks.append({"part": name, "url": url, "status": status})
            continue
        if got is None:
            # 304: the held file is the origin's current one, kept untouched;
            # a staged copy a stopped pass left is not this answer's
            into.unlink(missing_ok=True)
        else:
            out.moved += got
        try:
            why = vet(target if got is None else into) if vet is not None else None
        except Unreadable:
            into.unlink(missing_ok=True)
            if not target.is_file():           # a held image is kept: never less than it gave
                lacks.append({"part": name, "url": url, "why": "unreadable"})
            continue
        if why:
            into.unlink(missing_ok=True)         # never kept: no hash recorded (Q1)
            if revision:
                target.unlink(missing_ok=True)   # the held one is the origin's older picture
            out.withheld.append({"part": name, "url": url, "why": why})
            continue
        if got is not None:
            fresh[name] = ({"url": url, "etag": stated, "size": got, "fetched": int(now)}
                           if strong(stated) else None)
            if revision:
                replaced.append(name)
    if lacks:
        said = sorted({str(d["status"]) if "status" in d else "no picture" for d in lacks})
        degraded.mark(mark, why=f"{origin} answers {', '.join(said)} "
                                f"for {len(lacks)} image(s) its JSON names",
                      lacks=lacks, origin_modified=origin_modified(), withheld=out.withheld)
    elif out.withheld:
        degraded.mark(mark, why=f"{len(out.withheld)} image(s) its JSON names withheld by the "
                                f"collection's admitted rule", lacks=[], withheld=out.withheld)
    else:
        degraded.clear(mark)
    if revision:
        named = {name for _, name in images} - {w["part"] for w in out.withheld}
        # THE LEDGER FORGETS BEFORE A FILE MOVES: every image about to be
        # replaced, or removed below, loses its ETag before the first replace
        tags = {n: e for n, e in tags.items() if n in named and n not in replaced}
        _write_etags(mark, tags)
        for name in replaced:
            os.replace(unit / (name + ".staged"), unit / name)
        # ...and learns the new ones after the last
        _write_etags(mark, {**tags, **{n: fresh[n] for n in replaced if fresh[n]}})
        keep_all = named | {mark.name, staged.name, degraded.path_of(mark).name,
                            etags_path(mark).name} | set(keep)
        for p in unit.iterdir():
            if p.is_file() and p.name not in keep_all:
                p.unlink()            # an image the origin no longer names: replaced in place
    else:
        # landed straight to their place: their ETags after them
        _write_etags(mark, {**tags, **{n: e for n, e in fresh.items() if e}})
    os.replace(staged, mark)          # the completion mark, last
    return out
