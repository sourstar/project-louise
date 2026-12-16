"""The Met's Open Access, listed and fetched: an Inventory and a UnitFetcher
(spec.py) for `MET_SPEC` (specs.py), docs/notes/image-collections.md §8–§12.

THE BULK FIRST. The listing names the Open Access CSV (`MetObjects.csv`, the
Met's bulk, CC0) before any object, so a pass lands it first. Then one unit
per object the API lists (`/public/collection/v1/objects`, every id in one
answer): the object's API JSON, kept as served, and EVERY image file it
names — `primaryImage`, `additionalImages` and `primaryImageSmall` (the
operator, 2026-11-29: "We get all the source provides, it is NOT a matter of
choice") — the Met's own bytes from images.metmuseum.org. The JSON is the unit's COMPLETION MARK and lands last,
so a unit is held whole or not at all (invariant 2): an image already landed
is not fetched again, and a pass stopped between two images resumes there.

Corpus layout, relative to the corpus root:

    MetObjects.csv
    objects/<id // 1000, 4 digits>/<id>/object.json
    objects/<id // 1000, 4 digits>/<id>/<the image's own file name>

EVERY BYTE FROM THE BUDGET (invariant 5): the listing's answer through
`budget.acquire_bytes`, every file through `HttpsTransport.fetch_one`, which
draws per chunk. The Met asks for at most 80 requests a second; this spec
starts units at 0.5 a second, pinned (`MET_SPEC.etiquette`, specs.py,
measured 2026-12-01), on the node's endpoint slots (4) unless the
collection's `[fetch] connections` says otherwise; every request to one of
the Met's hosts rides one HTTP/2 connection (`origin_client.HTTP2_ORIGINS`).

THE MET'S EDITS (operator, 2026-11-28, "Option 1"). The listing gives no size
or date per object, so the engine's delta gate alone would never fetch a held
object again. `MetUnits.prepare` runs before each pass:
- it lands the CURRENT CSV (the bulk, so first), asked at most ONCE A DAY
  (the operator, 2026-12-04: "Check the csv changes once a day only";
  `CSV_ASK_S`) and with the ETag of the copy held (RFC 9110 §13.1.2,
  If-None-Match), so a CSV the Met has not
  changed moves 0 bytes and no row is compared (2026-12-04: 341 MB asked
  whole every pass; the pass's planning took 9.5 minutes, the other planning
  steps ~10 s at the Met's size here);
- it compares each object's row with the row in the CSV held before;
- it answers the held objects whose row changed, for the engine to re-fetch
  in this pass, and keeps them OWED (`CSV_OWED`) until each one's JSON lands
  again: a pass stopped before it fetched them forgets none.

The row is compared whole (BLAKE2b-128 of its bytes), "Metadata Date"
included, so any edit the CSV shows is caught. An edit the CSV cannot show
(a new photograph under an unchanged record) is caught only where the Met
also moves the row's "Metadata Date".

A re-fetched object replaces its images in place, since the Met replaces in
place (invariant 11, "dropped where it replaces in place"):
- every image is asked again with the ETag it was landed with
  (app/acquire/unit_images.py, If-None-Match): a 304 keeps the held file
  untouched, new bytes are staged beside it and replace it (2026-12-12: of the
  2,846 rows the CSV of 12-07 changed, 2,048, 72 %, moved only their
  "Metadata Date", and every image of each was downloaded again unchanged);
- a file the new JSON no longer names is removed;
- the JSON lands last, as always.

A 5xx, a transport fault or a page that is not JSON is a `TransportError`:
the origin's episode, asked again on the engine's backoff. AN OBJECT THE API
DOES NOT SERVE — 404 or 410 for its JSON, or a JSON that is a message or
another object — is a `TransportError` too, never a document error, and is
recorded (`UNSERVED`, with its CSV row): it is asked again only when an
update of the CSV changes, adds or removes its row (the operator,
2026-12-05: "apply the retry logic for an object not available only when
there is an update of the csv, that you will check once a day"), the rule
its images already follow (below). Until then `MetUnits.unserved` leaves it
out of every pass, counted in the planning line; before, it was asked every
two hours for ever.

ONE ANSWER IS NOT A VERDICT (2026-12-16, München's measurement: "Jan van
Eyck" 436282, and 237 more, recorded on one 404 between 12-08 and 12-14,
answered 200 by the API on 12-16 — a transient 404 made permanent). A first
"does not serve" is left out for `CONFIRM_S` (a day, the CSV's own rhythm),
then asked ONCE more; only a second such answer, a day or more after the
first, confirms it, and only a confirmed object waits for the CSV to move its
row. An entry written before this rule carries no `confirmed` and is asked
once more, which heals those already recorded.

AN IMAGE THE JSON NAMES AND THE MET ANSWERS 404 OR 410 FOR (München,
2026-11-30: object 4839's `ad/original/7853.jpg`, retried every two hours
forever, each pass failed=1 and supervise-pass stopping the fetch) follows
RAGE's degraded-unit rule (app/rage/degraded.py): the unit is kept, its JSON
lands, it is marked degraded with the images it lacks and the CSV row digest
it was judged against, and it is asked again only when the Met shows a change
— its CSV row moving, which `prepare` already answers as a revision. Given
whole, the mark is cleared. A held image the Met now answers 404 for is kept
(we never hold less than it gave).
"""
from __future__ import annotations

import contextlib
import csv
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import httpx

from app.rage import ask_again, degraded

from . import budget, unit_images
from .spec import AcquisitionSpec, Endpoint, RemoteFile, Transport, TransportError

API_URL = "https://collectionapi.metmuseum.org"
OBJECTS = "public/collection/v1/objects"
#: Git LFS's media host serves the CSV's bytes (github.com's blob page is HTML)
CSV_URL = "https://media.githubusercontent.com"
CSV_REMOTE = "media/metmuseum/openaccess/master/MetObjects.csv"
CSV_PATH = "MetObjects.csv"
IMAGES_HOST = "images.metmuseum.org"
MARK = "object.json"
#: the statuses that say the origin does not have the file
GONE_STATUSES = unit_images.GONE_STATUSES
HTTP_TIMEOUT_S = 60
ATTEMPTS = 4

_UNIT = re.compile(r"^objects/(\d{4})/(\d+)/object\.json$")


def unit_dir(object_id: int) -> str:
    """The object's directory, relative to the corpus root."""
    return f"objects/{int(object_id) // 1000:04d}/{int(object_id)}"


def unit_path(object_id: int) -> str:
    return f"{unit_dir(object_id)}/{MARK}"


def object_id_of(rel_path: str) -> int | None:
    m = _UNIT.match(str(rel_path).partition("#")[0].strip("/"))
    if m is None or int(m.group(2)) // 1000 != int(m.group(1)):
        return None
    return int(m.group(2))


#: the API's keys that name an image file, in the order the figures take
#: them: the primary image, the additional ones, then the primary image's
#: small rendition (the Met's web-large, ~600 px) LAST, so the full images
#: keep their positions whether the Met gives a small one or not
IMAGE_KEYS = ("primaryImage", "additionalImages", "primaryImageSmall")


def image_urls(obj: dict) -> list[str]:
    """Every image file the object names, in `IMAGE_KEYS`' order; empty
    strings dropped, a URL named twice taken once (one file on disk)."""
    out: list[str] = []
    for u in ([obj.get("primaryImage") or ""] + list(obj.get("additionalImages") or [])
              + [obj.get("primaryImageSmall") or ""]):
        u = str(u or "").strip()
        if u and u not in out:
            out.append(u)
    return out


def image_name(url: str, taken: set[str]) -> str:
    """The file name an image lands under: its own, from the URL's path;
    a name another image of the same object already took gets its order in
    front (`2-<name>`), so no file overwrites another."""
    name = PurePosixPath(urlsplit(url).path).name or "image"
    if name in (MARK, CSV_PATH) or name.startswith(".") or name.endswith(degraded.SUFFIX):
        name = f"_{name}"
    base, n = name, 1
    while name in taken:
        n += 1
        name = f"{n}-{base}"
    taken.add(name)
    return name


def small_rendition_index(obj: dict) -> int | None:
    """The position, among `image_urls(obj)`, of the primary image's small
    rendition (`primaryImageSmall`) — another size of a picture the object
    also gives whole — or None where the object names none, names it as its
    primary image too, or names NO primary image: then the small one is the
    only form of that picture, and is read like any other."""
    small = str(obj.get("primaryImageSmall") or "").strip()
    primary = str(obj.get("primaryImage") or "").strip()
    urls = image_urls(obj)
    if not small or not primary or small == primary or small not in urls:
        return None
    return urls.index(small)


def image_names(obj: dict) -> list[tuple[str, str]]:
    """`(url, file name)` of every image, in order — the one rule the fetcher
    lands them by and the plugin reads them by."""
    taken: set[str] = set()
    return [(u, image_name(u, taken)) for u in image_urls(obj)]


#: the one rule for "no such file" (app/acquire/unit_images.py)
gone_status = unit_images.gone_status


def _endpoint_for(url: str) -> tuple[Endpoint, str]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        raise TransportError(f"met: not an https URL: {url!r}")
    path = parts.path.lstrip("/") + (f"?{parts.query}" if parts.query else "")
    return Endpoint(transport=Transport.HTTPS, url=f"https://{parts.netloc}"), path


def row_digests(path: Path) -> dict[int, bytes]:
    """Each object's CSV row, as BLAKE2b-128 of its fields, keyed by "Object
    ID". A row whose id is not an integer is skipped; it names no unit."""
    out: dict[int, bytes] = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = csv.reader(fh)
        header = next(rows, None)
        if not header or "Object ID" not in header:
            raise TransportError(f"met: {path.name}: no \"Object ID\" column")
        at = header.index("Object ID")
        for row in rows:
            try:
                oid = int(row[at])
            except (ValueError, IndexError):
                continue
            out[oid] = hashlib.blake2b("\x1f".join(row).encode(), digest_size=16).digest()
    return out


#: the validator the CSV's host gave with the copy held (RFC 9110 §8.8.3,
#: ETag), beside it with that copy's size and mtime: trusted only while the
#: held file is that very copy (bookkeeping keys on physical identity)
CSV_VALIDATOR = f".{CSV_PATH}.etag.json"
#: the held objects the CSV showed revised and no pass has landed again yet
CSV_OWED = f".{CSV_PATH}.revised.json"
#: ONCE A DAY (the operator, 2026-12-04: "Check the csv changes once a day
#: only"): the CSV is asked at most every CSV_ASK_S, the last answer's time
#: recorded beside it (CSV_ASKED), as NeuRIS's snapshot link is read
#: (neuris_snapshot.LINK_READ_S); never held, it is asked at once (bulk first)
CSV_ASK_S = 86400
CSV_ASKED = f".{CSV_PATH}.asked.json"


def csv_ask_due(held: Path, *, now: float | None = None) -> bool:
    """No CSV held, or the last answer about it CSV_ASK_S ago or more."""
    if not held.is_file():
        return True
    try:
        at = float(json.loads((held.parent / CSV_ASKED).read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return True
    return (time.time() if now is None else now) - at >= CSV_ASK_S


def held_validator(held: Path) -> str | None:
    """The ETag to send with the CSV's request: the one stored with the held
    copy, while the held file is still that copy; otherwise none (asked whole)."""
    try:
        st = held.stat()
        v = json.loads((held.parent / CSV_VALIDATOR).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(v, dict) or v.get("size") != st.st_size or v.get("mtime_ns") != st.st_mtime_ns:
        return None
    etag = v.get("etag")
    return etag if isinstance(etag, str) and etag else None


def write_validator(held: Path, etag: str | None) -> None:
    path = held.parent / CSV_VALIDATOR
    if not etag:
        path.unlink(missing_ok=True)           # a copy without one: asked whole next time
        return
    st = held.stat()
    _write_json(path, {"etag": etag, "size": st.st_size, "mtime_ns": st.st_mtime_ns})


def still_owed(corpus: Path) -> set[str]:
    """The revisions a stopped pass left: every unit named in CSV_OWED whose
    JSON (the completion mark, replaced last) has not landed since the list
    was written — compared on the file system's own clock, the list's mtime."""
    path = corpus / CSV_OWED
    try:
        since = path.stat().st_mtime_ns
    except FileNotFoundError:
        return set()
    # unreadable: raised, never read as nothing — prepare then fails before
    # the CSV moves, and its diff still holds every revision
    units = json.loads(path.read_text(encoding="utf-8"))["units"]
    out = set()
    for rel in units:
        try:
            if (corpus / rel).stat().st_mtime_ns <= since:
                out.add(rel)
        except FileNotFoundError:
            continue                           # no longer held: nothing to revise
    return out


def write_owed(corpus: Path, units: list[str]) -> None:
    path = corpus / CSV_OWED
    if not units:
        path.unlink(missing_ok=True)
        return
    _write_json(path, {"units": units})


#: THE OBJECTS THE API SAYS IT DOES NOT SERVE (module docstring): one JSON
#: line per answer — the object, the status, its CSV row digest and the held
#: CSV's physical identity at that answer — appended by the fetching threads,
#: rewritten only by `MetUnits.unserved` before a pass. The last line of an
#: object wins; a torn line is that answer lost, and the object asked again
UNSERVED = ".met-unserved.jsonl"

#: How long a first "does not serve" leaves an object out before it is asked
#: once more (module docstring, "one answer is not a verdict").
CONFIRM_S = 24 * 3600

#: THESE OBJECTS FIRST (operator, 2026-12-07, through München: "Build a
#: 'these objects first' option"; the describer campaign's 12 departments the
#: node held no on-view image for): a list of objectIDs the pass takes before
#: the rest, written by `louise dev fetch-first`. It ORDERS the pass and
#: nothing else: the listed objects go through the same unit fetch (images
#: first, the JSON last, the transfer budget, the etiquette), a held one is
#: not asked again, and an id the Met does not list is not invented. The CSV
#: still comes first (the bulk first). Read at the start of a pass (`prepare`),
#: so a running pass takes a new list once restarted (RULE 1). The standard
#: alternative is a priority queue in the engine for every plugin (cellar's
#: `sort_key` is the second user of the hook); it would pay at a third.
FIRST = ".met-first.json"


def read_first(corpus: Path) -> list[int]:
    """The listed objectIDs in their order, each once; none when the file
    is absent. A file that is not a list of whole numbers raises."""
    path = Path(corpus) / FIRST
    if not path.is_file():
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    ids = doc.get("objects") if isinstance(doc, dict) else None
    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ValueError(f"{path}: 'objects' is not a list of objectIDs")
    return list(dict.fromkeys(ids))


def write_first(corpus: Path, ids: list[int]) -> None:
    """The list, replacing any before it; an empty one removes the file."""
    path = Path(corpus) / FIRST
    ids = list(dict.fromkeys(int(i) for i in ids))
    if not ids:
        path.unlink(missing_ok=True)
        return
    _write_json(path, {"objects": ids, "at": int(time.time())})


def csv_identity(held: Path) -> list | None:
    """The held CSV as CONTENT: [size, BLAKE2b-128 of its bytes]. A CSV
    landed since — an update — is another identity even where it has the same
    size and lands within the same tick of the file system's clock (München's
    deploy gate, 2026-12-07: two CSVs of one size written within a tick read
    as one under (size, mtime_ns), and an object whose row moved stayed left
    out). Not memoised: no key short of the bytes tells two such files apart
    (an inode number is reused). ~0.1 s for the Met's 54 MB, once a pass
    (`MetUnits._held_identity`)."""
    try:
        h = hashlib.blake2b(digest_size=16)
        size = 0
        with open(held, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
                size += len(chunk)
    except FileNotFoundError:
        return None
    return [size, h.hexdigest()]


def read_unserved(corpus: Path) -> tuple[dict[int, dict], bool]:
    """The ledger, the last line of each object, and whether a line was torn."""
    try:
        text = (corpus / UNSERVED).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, False
    out: dict[int, dict] = {}
    torn = False
    for line in text.splitlines():
        try:
            entry = json.loads(line)
            out[int(entry["oid"])] = entry
        except (ValueError, KeyError, TypeError):
            torn = True
    return out, torn


def _leaves_out(entry: dict, now: float) -> bool:
    """Whether a ledger entry leaves its object out of this pass: a confirmed
    one until the CSV moves its row (`unserved`), a first answer for
    `CONFIRM_S` after it was given, then asked once more."""
    if entry.get("confirmed"):
        return True
    return now - int(entry.get("first", entry.get("at", 0))) < CONFIRM_S


def _same_bytes(a: Path, b: Path) -> bool:
    """Whether two small files hold the same bytes (an object's JSON)."""
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _write_json(path: Path, doc: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc), encoding="utf-8")
    os.replace(tmp, path)


class MetListing:
    """Every object id the API lists, in one answer, after the CSV — the
    whole listing or a raise, never truncated (the listing contract)."""

    def __init__(self, *, client_factory=None) -> None:
        # THE PROJECT'S USER-AGENT, as every other acquisition GET sends it
        # (transport_https._user_agent()): the Met's API sits behind Imperva,
        # which answers httpx's default "python-httpx/…" with 403 (München,
        # measured from the node 2026-11-30; this session the same day: the
        # project's string gets 200 from the API and the image host)
        # THE ORIGIN'S ONE CLIENT (app/rage/origin_client.py, operator
        # 2026-12-01): the listing shares the objects' connections and cookies
        from app.rage import origin_client
        self._client_factory = client_factory or (
            lambda: contextlib.nullcontext(origin_client.client_for(API_URL)))
        self._reports: list[str] = []

    def list(self, endpoint: Endpoint, spec: AcquisitionSpec, profile_filter=None):
        base = endpoint.url.rstrip("/")
        last = ""
        with self._client_factory() as client:
            for _ in range(ATTEMPTS):
                try:
                    r = client.get(f"{base}/{OBJECTS}", headers={"Accept": "application/json"},
                                   timeout=HTTP_TIMEOUT_S)
                except httpx.TransportError as e:
                    last = f"{type(e).__name__}: {e}"
                    continue
                budget.acquire_bytes(len(r.content))
                if r.status_code >= 500:
                    last = f"{r.status_code}"
                    continue
                if r.status_code != 200:
                    raise TransportError(f"met: {r.status_code} to {base}/{OBJECTS}: {r.text[:200]}")
                got = r.json()
                break
            else:
                raise TransportError(f"met: {base}/{OBJECTS}: {last} after {ATTEMPTS} attempts")
        ids = got.get("objectIDs") if isinstance(got, dict) else None
        total = got.get("total") if isinstance(got, dict) else None
        # AN ANSWER THAT CANNOT BE THE CATALOGUE IS THE ORIGIN'S EPISODE, and
        # the pass is DEFERRED (a `ListingDeferred` is an httpx.TransportError:
        # the worker asks again on its episode backoff), never planned on it.
        # München, 2026-12-12 00:57:50Z: a 200 with `total` 0 and an empty
        # `objectIDs` (503,701 at 23:15Z and again when asked after) passed
        # the check below, total == len == 0, and the pass planned "1 listed —
        # 0 to fetch" with 280k objects still to fetch. Empty is refused, not
        # a drop below some fraction: a listing that omits a held object drops
        # nothing (the engine fetches what is listed and leaves the rest), so
        # a partial answer costs a pass's time, never data, and no threshold
        # has a measurement behind it. THE TEMPLATE'S RULE: louvre.py says the same
        from .transport_https import ListingDeferred
        if not isinstance(ids, list) or (isinstance(total, int) and total != len(ids)):
            raise ListingDeferred(f"met: the listing states {total!r} objects and gives "
                                  f"{len(ids) if isinstance(ids, list) else 'no list'}; "
                                  f"nothing is planned from it")
        if not ids:
            raise ListingDeferred(f"met: the listing gives no object (total {total!r}); "
                                  f"the catalogue does not empty, nothing is planned from it")
        out = [RemoteFile(rel_path=CSV_PATH, remote=CSV_REMOTE)]
        for oid in sorted({int(i) for i in ids}):
            out.append(RemoteFile(rel_path=unit_path(oid), remote=f"{OBJECTS}/{oid}"))
        self._reports.append(f"listing: the CSV and {len(out) - 1:,} objects")
        return iter(out)

    def reports(self) -> list[str]:
        out, self._reports = self._reports, []
        return out


class MetUnits:
    """One object, whole: its images first, its API JSON last."""

    #: a held object is current unless `prepare` names it revised (its CSV
    #: row moved): the engine adopts it where the ledger lost it
    #: (spec.UnitFetcher `held_is_current`; the Met, 2026-12-03)
    held_is_current = True

    def __init__(self, transport=None) -> None:
        self._transport = transport
        self._rows: dict[int, bytes] | None = None
        self._rows_from: Path | None = None
        #: (the held CSV's path, its content identity) as this pass landed or
        #: found it: the CSV moves only in `prepare`, so it is hashed once a
        #: pass, not once per unserved object recorded (architecture's nit on
        #: 10f86add, 2026-12-07)
        self._csv_id: tuple[Path, list | None] | None = None
        self._rows_lock = threading.Lock()
        self._unserved_lock = threading.Lock()
        #: the ledger as `unserved` judged it, for a second answer to confirm a first
        self._first_no: dict[int, dict] = {}
        #: FIRST's objects, each to its place in the list (`prepare`)
        self._first: dict[int, int] = {}

    def sort_key(self, f: RemoteFile):
        """The engine's order of the pass (spec.UnitFetcher, optional): the
        CSV, then the objects `FIRST` lists in its order, then the rest by
        objectID — the listing's own order."""
        if f.rel_path == CSV_PATH:
            return (0, 0, 0)
        oid = object_id_of(f.rel_path)
        if oid is None:
            return (3, 0, f.rel_path)
        i = self._first.get(oid)
        return (1, i, 0) if i is not None else (2, oid, 0)

    def _t(self):
        if self._transport is None:
            from .transport_https import HttpsTransport
            self._transport = HttpsTransport()
        return self._transport

    def handles(self, remote: RemoteFile) -> bool:
        return remote.rel_path == CSV_PATH or object_id_of(remote.rel_path) is not None

    def prepare(self, files: list[RemoteFile], pending: list[RemoteFile], collection,
                endpoint: Endpoint) -> list[str]:
        """The bulk first, then the Met's edits (module docstring): the
        current CSV is landed — asked at most once a day — and each held
        object whose CSV row changed, or a stopped pass still owes, is
        answered for the engine to re-fetch in this pass."""
        corpus = Path(collection.corpus_dir)
        held = corpus / CSV_PATH
        nxt = corpus / (CSV_PATH + ".next")
        self._csv_landed = None
        try:
            self._first = {oid: i for i, oid in enumerate(read_first(corpus))}
        except (OSError, ValueError) as e:
            # AN ORDER, NEVER THE PASS (Architecture's review, 2026-12-07): a
            # list that cannot be read orders nothing, and the bulk below is
            # landed all the same — raising here skipped the CSV's landing
            self._first = {}
            import sys
            print(f"[met] {FIRST} not read, the pass in its own order: {type(e).__name__}: {e}",
                  file=sys.stderr, flush=True)
        listed = {f.rel_path for f in files}
        owed = still_owed(corpus)
        moved: int | None = None
        etag: str | None = None
        changed: list[str] = []
        asked = csv_ask_due(held)
        if asked:
            # THE CONDITIONAL GET (RFC 9110 §13.1.2; 2026-12-04: the 341 MB CSV
            # asked whole every pass, whose planning took 9.5 minutes): a 304
            # says the held CSV is the Met's current one, so no row moved
            moved, etag = self._t().fetch_if_changed(
                Endpoint(transport=Transport.HTTPS, url=CSV_URL),
                RemoteFile(rel_path=CSV_PATH, remote=CSV_REMOTE), nxt, held_validator(held))
        if moved is None:
            nxt.unlink(missing_ok=True)            # a stopped pass's leftover, never this copy
            # the token a degraded unit is judged against (app/rage/degraded.py),
            # read only if a unit needs it: most passes need none
            self._rows, self._rows_from = None, held
        else:
            before = row_digests(held) if held.is_file() else {}
            after = row_digests(nxt)
            # EVERY held object whose row moved, pending or not (2026-12-03): a
            # held object the ledger lost (a re-create) is pending AND held, and
            # since the engine ADOPTS a held unit it is not told is revised
            # (`held_is_current`), leaving the pending ones out would adopt the
            # Met's edits as current. The engine adds only those not yet pending
            changed = [unit_path(oid) for oid, digest in after.items()
                       if oid in before and before[oid] != digest]
            self._rows, self._rows_from = after, None
        revised = sorted({rel for rel in (*changed, *owed) if rel in listed and (corpus / rel).is_file()})
        # OWED BEFORE THE CSV MOVES (2026-12-04): a pass is stopped long before
        # its end (the Met's runs for days), and the CSV it landed would be the
        # next pass's "before" — the revisions it had not fetched yet would be
        # forgotten, their stale objects adopted as current for ever
        write_owed(corpus, revised)
        if moved is not None:
            os.replace(nxt, held)
            write_validator(held, etag)
        if asked:
            _write_json(corpus / CSV_ASKED, {"at": time.time()})   # answered: 304 or landed
        self._csv_landed = held        # this pass's CSV fetch moves nothing more
        self._csv_id = (held, csv_identity(held))
        return revised

    def unserved(self, files: list[RemoteFile], collection) -> set[str]:
        """Of the pending units given, the objects the API said it does not
        serve and no update of the CSV has moved since (`UNSERVED`; spec.
        UnitFetcher `unserved`): left out of the pass. The ledger is judged
        here, after `prepare` landed the day's CSV: an object held since is
        dropped from it; an object recorded against another CSV than the one
        held is asked again where its row changed, appeared or went, and kept
        (against this CSV) where it did not."""
        corpus = Path(collection.corpus_dir)
        with self._unserved_lock:
            ledger, torn = read_unserved(corpus)
            if not ledger and not torn:
                return set()
            now = self._held_identity(corpus)
            keep: dict[int, dict] = {}
            changed = torn
            for oid, entry in ledger.items():
                if (corpus / unit_path(oid)).is_file():
                    changed = True                 # served since: nothing to leave out
                    continue
                if entry.get("csv") != now:
                    row = self._row_of(oid)
                    changed = True
                    if (row.hex() if row else None) != entry.get("row"):
                        continue                   # the update moved its row: asked again
                    entry = {**entry, "csv": now}
                keep[oid] = entry
            self._first_no = {oid: e for oid, e in keep.items()}
            if changed:
                path = corpus / UNSERVED
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text("".join(json.dumps(e) + "\n" for e in keep.values()), encoding="utf-8")
                os.replace(tmp, path)
        given = {f.rel_path for f in files}
        return {rel for rel in (unit_path(oid) for oid, e in keep.items() if _leaves_out(e, time.time()))
                if rel in given}

    def _held_identity(self, corpus: Path) -> list | None:
        """The held CSV's content identity: this pass's (`prepare`), else read."""
        held = corpus / CSV_PATH
        if self._csv_id is not None and self._csv_id[0] == held:
            return self._csv_id[1]
        return csv_identity(held)

    def _record_unserved(self, corpus: Path, oid: int, status: int, why: str) -> None:
        """One answer saying the API does not serve the object, appended."""
        row = self._row_of(oid)
        now = int(time.time())
        before = self._first_no.get(oid)
        first = int(before.get("first", before.get("at", now))) if before else now
        line = json.dumps({"oid": oid, "status": status, "why": why, "row": row.hex() if row else None,
                           "csv": self._held_identity(corpus), "at": now, "first": first,
                           "confirmed": bool(before) and now - first >= CONFIRM_S})
        with self._unserved_lock, open(corpus / UNSERVED, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def _row_of(self, oid: int) -> bytes | None:
        """The object's CSV row digest, the held CSV read once, on first need."""
        with self._rows_lock:
            if self._rows is None and self._rows_from is not None:
                self._rows = row_digests(self._rows_from)
            return (self._rows or {}).get(oid)

    def _land_csv(self, dest: Path) -> int:
        csv_ep = Endpoint(transport=Transport.HTTPS, url=CSV_URL)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return self._t().fetch_one(csv_ep, RemoteFile(rel_path=CSV_PATH, remote=CSV_REMOTE), dest, 0)

    def fetch(self, endpoint: Endpoint, remote: RemoteFile, dest: Path) -> int:
        if remote.rel_path == CSV_PATH:
            if getattr(self, "_csv_landed", None) is not None and Path(dest) == self._csv_landed \
                    and Path(dest).is_file():
                return 0                # landed by prepare in this pass
            return self._land_csv(dest)
        oid = object_id_of(remote.rel_path)
        if oid is None:
            raise TransportError(f"met: {remote.rel_path}: not an object unit")
        # the corpus root, where the ledger of what the API does not serve is kept
        at = str(dest)
        corpus = Path(at[:-len(remote.rel_path)]) if at.endswith(remote.rel_path) else None
        return self._unit(endpoint, oid, dest, corpus=corpus)

    def _unit(self, endpoint: Endpoint, oid: int, dest: Path, *, corpus: Path | None = None) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        staged = dest.with_name(dest.name + ".staged")
        try:
            moved = self._t().fetch_one(endpoint, RemoteFile(rel_path=unit_path(oid), remote=f"{OBJECTS}/{oid}"),
                                        staged, 0)
        except TransportError as e:
            status = gone_status(e)
            if status is not None and corpus is not None:
                self._record_unserved(corpus, oid, status, f"the API answers {status}")
            raise
        try:
            obj = json.loads(staged.read_bytes())
        except ValueError as e:
            staged.unlink(missing_ok=True)       # Imperva's page, say: the origin's episode
            raise TransportError(f"met: object {oid}: the API answered no JSON ({e})") from e
        if not isinstance(obj, dict) or int(obj.get("objectID") or -1) != oid:
            staged.unlink(missing_ok=True)
            if corpus is not None:
                self._record_unserved(corpus, oid, 200, "the API answered another object or a message")
            raise TransportError(f"met: object {oid}: the API answered another object or a message")
        # a held object (its mark there) is a REVISION: its images are fetched
        # again and replace the held ones; otherwise a stopped pass resumes
        revision = dest.is_file()
        if revision and ask_again.asked(dest) and _same_bytes(staged, dest):
            # ASKED AGAIN (app/rage/ask_again.py) and the JSON is the one held:
            # only the images the Met did not give are asked, the held ones kept
            revision = False
        # THE PER-OBJECT UNIT'S IMAGES (app/acquire/unit_images.py, the Met's
        # loop, shared with the Louvre): images first, the JSON last
        def row() -> str | None:          # the CSV read only where an image is missing
            r = self._row_of(oid)
            return r.hex() if r else None
        return unit_images.land(
            self._t(), dest, staged, image_names(obj), endpoint_for=_endpoint_for, revision=revision,
            origin="the Met", origin_modified=row, moved=moved).moved

    def refetch(self, spec: AcquisitionSpec, locator: str, base: Path, *,
                parser: int | None = None) -> tuple[Path, int]:
        rel = str(locator).partition("#")[0].strip("/")
        oid = object_id_of(rel)
        if oid is None:
            raise FileNotFoundError(f"{rel}: not a Met object unit (objects/NNNN/<id>/object.json)")
        out = base / rel
        if out.is_file():
            return out, 0
        for endpoint in spec.endpoints:
            try:
                return out, self._unit(endpoint, oid, out)
            except TransportError:
                continue
        raise FileNotFoundError(f"{rel}: no endpoint of {spec.source_id} served it")


LISTING = MetListing()
UNITS = MetUnits()
