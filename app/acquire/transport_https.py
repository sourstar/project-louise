"""HTTPS transport — httpx streaming GET with Range resume.

Plain HTTPS has no generic directory-listing protocol, so list_files()
returns endpoint.static_files (declared by the per-source spec) — or, for
a spec whose `Inventory` is `HtmlIndex` (LEGI), the files the directory's
own index page lists (`list_index`), never a crawl.
"""
import contextlib
import email.utils
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterator

import httpx

from . import backoff as _backoff_defaults
from app.rage import origin_client

from . import budget
from .spec import (AcquisitionSpec, Endpoint, RemoteFile, TransferAborted,
                    TransportError)

# httpx's iter_bytes(chunk_size) only yields once it has accumulated a FULL
# chunk; if the connection drops after fewer bytes than one chunk, whatever
# was buffered is discarded when the read error propagates (confirmed
# directly: a 1 MiB chunk size lost an entire 4096-byte partial transfer).
# 64 KiB bounds how much progress a single interruption can ever cost while
# still being efficient for large files — the same granularity trade-off any
# resumable downloader (wget --continue, aria2, ...) makes.
_CHUNK_SIZE = 1 << 16

# ONE FSYNC PER 8 MiB, NOT PER CHUNK (2026-12-04, the Met: 30 slots fetching
# ~0.8 MB images moved ~1.25 MB/s together while the same 30 streams outside
# the worker moved >= 12.5 MB/s; each 64 KiB chunk was flushed AND fsynced
# before it was charged, ~128 fsyncs per 8 MiB on one ZFS dataset). A chunk is
# still flushed to the kernel before it is charged, so a stop, a kill or a
# fault leaves a `.part` whose size is exactly its bytes, and the next pass
# resumes it by Range from `part.stat().st_size` (invariant 2, unchanged: the
# page cache outlives the process). The fsync bounds what a POWER LOSS can
# cost: at most the last 8 MiB, which ZFS and ext4 (data=ordered) never
# expose as garbage, only as a shorter `.part`. A file is fsynced once more
# before its rename, so a landed file is whole; a stream that fails is
# fsynced on its way out. A file under 8 MiB is fsynced once.
FSYNC_EVERY_BYTES = 8 << 20

# Wikimedia's User-Agent policy (meta.wikimedia.org/wiki/Policy:User-Agent_policy)
# returns 403 Forbidden to generic library UAs like httpx's default — observed
# live against dumps.wikimedia.org. The policy asks for a descriptive product
# string with a contact URL and the underlying library; other mirrors simply
# ignore the header, so it is sent unconditionally.
def _user_agent() -> str:
    return origin_client.user_agent()


# ONE STEADY CLIENT PER ORIGIN, RAGE's (app/rage/origin_client.py): every GET
# and HEAD of this transport goes through the process's one client for its
# scheme and host — HTTP/1.1, a kept-alive connection per request running at
# once (as many as the engine's endpoint slots let run), cookies kept
_client_for = origin_client.client_for
say_refused = origin_client.say_refused


# THE ORIGIN'S TIME, KEPT ON OUR DISK (operator, 2026-12-07: "YOU KEEP ON OUR
# DISK THE SAME REMOTE TIMESTAMP"): a landed file's modification time is the
# origin's own — its `Last-Modified` (RFC 9110 §8.8.2), else the date its
# listing gave (`RemoteFile.mtime`) — never the moment we wrote it, as
# `wget -N`, `curl -R` and `rsync -t` keep it. A copy's timestamp then says
# which of the origin's versions it is: two versions are two times whatever
# the local clock's tick, and the size-and-time quick check compares like with
# like. Neither stated: the write time stands.
def origin_time(last_modified: str | None, remote: RemoteFile) -> float | None:
    """The origin's time for a landed file, in epoch seconds, or None."""
    if last_modified:
        try:
            return email.utils.parsedate_to_datetime(last_modified).timestamp()
        except (TypeError, ValueError, IndexError, OverflowError):
            pass
    m = getattr(remote, "mtime", None)
    return float(m) if isinstance(m, (int, float)) and not isinstance(m, bool) and m > 0 else None


def land(part: Path, dest: Path, last_modified: str | None, remote: RemoteFile) -> None:
    """`part` replaces `dest`, which keeps the origin's time (`origin_time`),
    its access time now — but for ONE case: a held copy of the same size and
    the same second as that time, whose bytes differ. Its (size, mtime) would
    not move, and every reader that judges a file changed by them (discovery's
    gate, a container's pack, the read stage) would keep what it made of the
    old bytes for ever. There the write time stands and a line says so: where
    the stamp cannot tell two versions apart the content decides, Git's
    "racily clean" rule (Documentation/technical/racy-git.txt) applied at the
    one place that sets a landed file's time. Setting the time never raises: a
    time not kept is the write time."""
    t = origin_time(last_modified, remote)
    if t is not None and stamp_hides_a_change(part, dest, t):
        say_write_time_kept(dest)
        t = None
    os.replace(part, dest)
    if t is None:
        return
    try:
        os.utime(dest, ns=(time.time_ns(), round(t * 1_000_000_000)))
    except OSError:
        pass


def stamp_hides_a_change(new: Path, held: Path, t: float | None = None) -> bool:
    """Whether `held` has `new`'s size and the second of `t` (`new`'s own
    mtime when not given) but other bytes: `new` replacing it under that time
    would move nothing a stamp reader sees. Compared at the second, the
    coarsest any reader keys on; the bytes read only then — the coincidence,
    never an ordinary landing. Also the engine's promotion of a staged copy
    (engine._promote), which carries the time `land` gave it."""
    try:
        h, n = held.stat(), new.stat()
    except OSError:
        return False
    if h.st_size != n.st_size or int(h.st_mtime) != int(n.st_mtime if t is None else t):
        return False
    return not _same_bytes(new, held)


def say_write_time_kept(dest: Path) -> None:
    print(f"{time.strftime('%H:%M:%S')} [{dest.name}] new bytes under the held copy's size and "
          f"origin time: the write time kept, so the change shows", flush=True)


def _same_bytes(a: Path, b: Path, block: int = 8 << 20) -> bool:
    """Byte for byte. Not `filecmp.cmp`: its cache is keyed on (type, size,
    mtime), the very stamp that cannot tell these two apart."""
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(block), fb.read(block)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False                      # unreadable: not shown the same, so the stamp moves


def headers_for(endpoint: Endpoint) -> dict:
    """The request headers every GET of this transport sends: the product
    string, and the bearer token read from its path (invariant 8)."""
    headers = {"User-Agent": _user_agent()}
    if endpoint.auth_token_path is not None:
        headers["Authorization"] = f"Bearer {endpoint.auth_token_path.read_text().strip()}"
    return headers


def _url(endpoint: Endpoint, remote: RemoteFile) -> str:
    """`remote.remote` when the origin serves the file by query, else the
    destination path itself (spec.RemoteFile)."""
    return f"{endpoint.url.rstrip('/')}/{remote.remote or remote.rel_path}"


#: One closed Range of `fetch_ranged`: seconds at a few MB/s, so an origin
#: that cuts or stalls a long response costs a step, never the file. Below
#: 50 MiB: this origin caps a Range response there (52,428,800 bytes, then a
#: stall) — at 64 MiB every step hung for a minute before continuing from
#: the 50 MiB it had (2026-10-13; zipdelta.DIRECTORY_PIECE for the same).
RANGE_STEP = 32 << 20
#: How many times one step is asked in a round on the origin's episode — a
#: timeout, a drop, a 5xx, 408, 429 — before it is deferred to the next
#: round: app/acquire/backoff.py's policy (2026-11-14; before it, a second
#: apart and doubling, which outlasted the eight-second episode of 500s the
#: origin had on 2026-10-13 and honoured no Retry-After).
RANGE_ATTEMPTS = _backoff_defaults.DEFAULT_ATTEMPTS


def _stream_range(url: str, headers: dict, f, start: int, end: int,
                  attempts: int | None = RANGE_ATTEMPTS, *, whole: bool = False) -> int:
    """`bytes=start-end` streamed into `f` (open for appending), flushed and
    charged chunk by chunk, fsynced every FSYNC_EVERY_BYTES and before it
    returns or raises (a chunk each until 2026-12-26: a million fsyncs for the
    street map's 70 GB); returns the bytes written, which may be fewer
    than asked when the origin closed early — the caller asks for the rest.
    Zero progress after `attempts` transient faults — an answer with no bytes
    is one — is the transport's error, and 0 is never returned; a 200 is RangeUnsupported, as everywhere — except to a range that
    IS the whole file (`whole`), which an origin may answer 200 with exactly
    those bytes."""
    from . import backoff
    r_ = backoff.Retry(f"Range {start}-{end} of {url}", backoff.Policy(attempts=attempts))
    for _ in r_:
        # nothing of this range was written before a retry (progress returns
        # at once, below): the retry asks again from `start`, the checkpoint
        written = 0
        try:
            # the origin's one client (`_client_for`): shared, never closed here
            with contextlib.nullcontext(_client_for(url, bulk=True)) as client:
                with client.stream("GET", url, headers={**headers, "Range": f"bytes={start}-{end}"},
                                   timeout=60) as r:
                    if backoff.retryable_status(r.status_code):   # the origin's episode, not the file
                        r_.episode(f"{r.status_code} to Range {start}-{end}",
                                   retry_after=r.headers.get("retry-after"))
                        continue
                    if r.status_code == 200 and not whole:
                        raise RangeUnsupported(f"{url}: the origin ignored Range and answered 200")
                    if r.status_code not in (200, 206):
                        raise TransportError(f"{url}: {r.status_code} to Range {start}-{end}")
                    cr = r.headers.get("content-range", "")
                    if r.status_code == 206 and not cr.startswith(f"bytes {start}-"):
                        raise TransportError(f"{url}: Content-Range {cr!r} is not the range asked "
                                             f"({start}-{end})")
                    unsynced = 0
                    try:
                        for chunk in r.iter_bytes(_CHUNK_SIZE):
                            if written + len(chunk) > end - start + 1:
                                raise TransportError(f"{url}: more bytes than the range {start}-{end}")
                            f.write(chunk)
                            f.flush()
                            unsynced += len(chunk)
                            if unsynced >= FSYNC_EVERY_BYTES:
                                os.fsync(f.fileno())
                                unsynced = 0
                            budget.acquire_bytes(len(chunk))
                            written += len(chunk)
                    finally:
                        if unsynced:
                            os.fsync(f.fileno())
            if written:
                return written
            # an answer with no bytes in it: the callers ask until they have the file, so a 0
            # returned here would ask the origin for the same range for ever (the review of 2026-12-26)
            r_.episode(f"an empty answer to Range {start}-{end}")
        except httpx.TransportError as e:         # a timeout, a drop, a reset: transient
            if written:
                return written                    # progress stands; the caller asks for the rest
            r_.episode(f"{type(e).__name__}: {e}", cause=e)
        except httpx.HTTPError as e:
            raise TransportError(f"{url}: {e}") from e
    r_.give_up(f"{url}: ")
    return 0                                      # unreachable: give_up raises


class HttpsTransport:
    # Declares that this transport can split ONE file across several
    # connections; the engine checks for it rather than knowing which
    # transports are which (rsync meters by lease, hf_hub goes through the
    # hub client, ftp has no Range guarantee).
    supports_segments = True

    def list_files(self, endpoint: Endpoint, spec: AcquisitionSpec) -> Iterator[RemoteFile]:
        """The declared files. An origin that lists itself declares an
        `Inventory` on its spec, which the engine asks instead."""
        return iter(endpoint.static_files)

    def fetch_segments(self, endpoint: Endpoint, remote: RemoteFile, dest: Path,
                        segments: int) -> int:
        return _fetch_segmented(self, endpoint, remote, dest, segments)

    def size_of(self, endpoint: Endpoint, remote: RemoteFile) -> int | None:
        """The origin's length for a file its spec lists without one — a
        HEAD, so the engine can adopt a copy already in place instead of
        fetching it again (engine._origin_says_complete). None when the
        origin will not say. It moves no body, so it draws nothing from the
        budget.

        Never for an origin whose Inventory builds files on request: its
        files are answers built on request (NeuRIS builds a manifestation's
        zip on the fly), so a HEAD would cost the origin the build, and an
        equal length says nothing of a JSON whose content changed — the
        listing and the path are what say a held copy is current there.
        The ENGINE decides that, from the spec's `Inventory`
        (`built_on_request`); this only answers the HEAD."""
        headers = {"User-Agent": _user_agent()}
        if endpoint.auth_token_path is not None:
            headers["Authorization"] = f"Bearer {endpoint.auth_token_path.read_text().strip()}"
        try:
            r = _client_for(_url(endpoint, remote)).head(_url(endpoint, remote), headers=headers, timeout=30)
        except httpx.HTTPError:
            return None
        if r.status_code != 200:
            return None
        try:
            return int(r.headers["content-length"])
        except (KeyError, ValueError):
            return None

    def fetch_ranged(self, endpoint: Endpoint, remote: RemoteFile, dest: Path,
                     resume_from: int, *, step: int | None = None) -> int:
        """One file in CLOSED Range requests of `step` bytes, appended to the
        `.part` in order, each request with its own timeout and retries — for
        an origin that serves Range but not a whole stream (the engine uses
        it where a spec declares `zip-directory`, which already rests on Range).

        Normattiva, 2026-10-12/13: its 1.7 GB zip was cut by the origin at
        1,086,390,272 bytes into every whole stream, and an open-ended resume
        from there (`bytes=N-`) stalled past the read timeout three times,
        while closed ranges at the same offset answered within a second at
        the full rate — so a stream that can never finish became a file that
        could not be fetched at all. A closed range of RANGE_STEP takes
        seconds; a stall costs one step's retry, not the file.

        The size comes from a one-byte Range (this origin's HEAD names no
        length). An origin that answers a Range with 200 raises
        RangeUnsupported, and the caller streams the file whole instead."""
        from . import zipdelta
        step = RANGE_STEP if step is None else int(step)
        part = dest.with_name(dest.name + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        url = _url(endpoint, remote)
        headers = headers_for(endpoint)
        try:
            total = zipdelta.HttpRangeReader(url, headers, charge=budget.acquire_bytes).total()
        except zipdelta.RangeUnsupported as e:          # the delta's own class, this module's name
            raise RangeUnsupported(str(e)) from e
        have = part.stat().st_size if (resume_from > 0 and part.is_file()) else 0
        if have > total:
            have = 0                 # a part longer than the file: not this file's; start over
        with open(part, "ab" if have else "wb") as f:
            while have < total:
                end = min(total - 1, have + step - 1)
                have += _stream_range(url, headers, f, have, end, whole=(have == 0 and end == total - 1))
        if have != total:
            raise TransportError(f"{url}: {have} bytes where the origin's Range says {total}")
        land(part, dest, None, remote)                # the listing's date: no header read here
        return have

    def fetch_span(self, endpoint: Endpoint, remote: RemoteFile, dest: Path, start: int, end: int,
                   *, step: int | None = None, said=None) -> int:
        """The bytes `start`..`end` (both in) of one file, alone, as `dest`:
        `fetch_ranged`'s closed ranges and its resuming `.part`, for a file of
        which a part is wanted (the street map's levels, app/refs/streets.py).
        `said(have, total)` after each range."""
        step = RANGE_STEP if step is None else int(step)
        part = dest.with_name(dest.name + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        url, headers, total = _url(endpoint, remote), headers_for(endpoint), end - start + 1
        have = part.stat().st_size if part.is_file() else 0
        if have > total:
            have = 0                                  # not this span's
        with open(part, "ab" if have else "wb") as f:
            while have < total:
                have += _stream_range(url, headers, f, start + have, start + min(total, have + step) - 1)
                if said is not None:
                    said(have, total)
        os.replace(part, dest)
        return total

    def fetch_one(self, endpoint: Endpoint, remote: RemoteFile, dest: Path,
                  resume_from: int) -> int:
        size, _ = self._get(endpoint, remote, dest, resume_from, None)
        if size is None:                           # no validator sent: never a 304
            raise TransportError(f"{_url(endpoint, remote)}: 304 to a request without a validator")
        return size

    def fetch_if_changed(self, endpoint: Endpoint, remote: RemoteFile, dest: Path,
                         etag: str | None) -> tuple[int | None, str | None]:
        """THE CONDITIONAL GET (RFC 9110 §13.1.2 If-None-Match): the whole file
        into `dest` unless the origin answers 304 Not Modified for `etag`, the
        validator it gave with the copy held. Answers (bytes landed, or None on
        a 304 with `dest` untouched; the ETag the origin states, or None). An
        origin that ignores the header answers 200, and the file lands as
        `fetch_one` lands it. The Met's 341 MB CSV, asked whole every pass
        until 2026-12-04, moves 0 bytes while the Met has not changed it."""
        return self._get(endpoint, remote, dest, 0, etag)

    def _get(self, endpoint: Endpoint, remote: RemoteFile, dest: Path, resume_from: int,
             etag: str | None) -> tuple[int | None, str | None]:
        part = dest.with_name(dest.name + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        url = _url(endpoint, remote)
        headers = {"User-Agent": _user_agent()}
        mode = "wb"
        if resume_from > 0 and part.is_file():
            headers["Range"] = f"bytes={resume_from}-"
            mode = "ab"
        else:
            resume_from = 0
        if endpoint.auth_token_path is not None:
            token = endpoint.auth_token_path.read_text().strip()
            headers["Authorization"] = f"Bearer {token}"
        if etag:
            headers["If-None-Match"] = etag
        try:
            # follow_redirects: Hugging Face /resolve/ URLs 302 to their CDN
            # (observed live: every wikivec shard failed with "Redirect
            # response '302 Found'" — dumps.wikimedia/UCSC/NCBI serve bytes
            # directly, so this never surfaced before). httpx forwards Range
            # to the redirect target and drops Authorization on cross-origin
            # hops, which is exactly the right behavior for both headers.
            # the origin's one client (`_client_for`): shared, never closed here
            with contextlib.nullcontext(_client_for(
                    url, bulk=resume_from > 0 or (remote.size or 0) >= origin_client.BULK_BYTES)) as client:
                with client.stream("GET", url, headers=headers, timeout=60) as r:
                    if etag and r.status_code == 304:
                        return None, r.headers.get("etag") or etag
                    stated = r.headers.get("etag")
                    last_modified = r.headers.get("last-modified")
                    if resume_from > 0 and r.status_code == 200:
                        # server ignored Range -> must restart from scratch
                        mode = "wb"
                    elif r.status_code not in (200, 206):
                        if r.status_code in (403, 429):
                            peek = next(r.iter_bytes(4096), b"")
                            budget.acquire_bytes(len(peek))
                            say_refused(url, r, peek)
                        r.raise_for_status()
                    with open(part, mode) as f:
                        unsynced, whole = 0, False
                        try:
                            for chunk in r.iter_bytes(_CHUNK_SIZE):
                                f.write(chunk)
                                f.flush()
                                unsynced += len(chunk)
                                if unsynced >= FSYNC_EVERY_BYTES:
                                    os.fsync(f.fileno())
                                    unsynced = 0
                                budget.acquire_bytes(len(chunk))
                            whole = True
                        finally:
                            # whole before its rename; a partial durable at its size,
                            # its own fault never hiding the one that ended the stream
                            if unsynced:
                                try:
                                    f.flush()
                                    os.fsync(f.fileno())
                                except OSError:
                                    if whole:
                                        raise
        except httpx.HTTPError as e:
            # the class named: a ReadTimeout or a RemoteProtocolError is the
            # origin's episode, and engine.transient reads it by its name
            raise TransportError(f"{url}: {type(e).__name__}: {e}") from e
        size = part.stat().st_size
        land(part, dest, last_modified, remote)
        return size, stated


# ---------------- a directory's own index page (an Inventory: HtmlIndex) ----------------
#
# An origin that publishes a DIRECTORY of dated files and no manifest of
# them (DILA's OPENDATA/LEGI/: a baseline and an increment per working day)
# is listed by the page its web server writes for the directory. Apache's
# mod_autoindex writes a table (FancyIndexing) or a <pre> of lines, nginx's
# autoindex a <pre>; each is a link per file followed, on its row, by a date
# and a size. The page is read with the standard library's `html.parser`
# (HTMLParser, the WHATWG tokeniser's subset Python ships) — no new
# dependency — and a row's date and size are taken where they are plain:
# a size in bytes (nginx's default, `autoindex_exact_size on`) is the
# listing's size; a rounded one (Apache's "4.9M") is not a size, and the
# file is listed without one rather than with a wrong one. The exact page
# DILA serves is OWED from the node (a curl of the directory pasted raw);
# this reader is written tolerant of both servers' forms until it is read.
#
# THE STANDARD NOT ADOPTED: WebDAV's PROPFIND (RFC 4918) lists a directory
# with exact sizes and dates, but an open-data server is not a WebDAV one.

#: how many times the index page is asked in a round on the origin's episode
#: before the listing is DEFERRED: app/acquire/backoff.py's policy
LIST_ATTEMPTS = _backoff_defaults.DEFAULT_ATTEMPTS
#: the largest index page read: a directory of a few thousand files is ~1 MB
LIST_MAX_BYTES = 16 << 20


class ListingDeferred(TransportError, httpx.TransportError):
    """The index page could not be read for the ORIGIN's reasons — a 5xx, a
    timeout, a drop — after LIST_ATTEMPTS: a deferral, never a failure
    (CLAUDE.md). An `httpx.TransportError` too, which the worker's fetch
    pass logs as "deferred — the origin did not answer" and retries at the
    next discovery; a TransportError of ours for the engine's mirror loop."""


_INDEX_DATE = (
    (re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}):(\d{2})"), "%Y-%m-%d %H:%M"),
    (re.compile(r"(\d{2}-[A-Za-z]{3}-\d{4}) (\d{2}):(\d{2})"), "%d-%b-%Y %H:%M"),
)


class _IndexParser(HTMLParser):
    """Each link's target and the text that follows it on its row."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []        # [href, text after the link]
        self._in_a = False

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href is not None:
                self.rows.append([href, ""])
                self._in_a = True
        elif tag == "tr" and self.rows:
            self.rows[-1][1] += "\n"               # a table's row ends the link's line
        elif tag in ("td", "th") and self.rows and not self._in_a:
            self.rows[-1][1] += " "                # cells are words apart

    def handle_endtag(self, tag):
        if tag == "a":
            self._in_a = False

    def handle_data(self, data):
        if self.rows and not self._in_a:
            row = self.rows[-1]
            if "\n" not in row[1].lstrip(" \t"):
                row[1] += data


def parse_index(page: str, pattern: str | None = None) -> list[RemoteFile]:
    """The files an autoindex page lists: every link to a plain name in the
    directory itself (no sub-directory, no query — the sort links — no
    parent, no other host), its size where the page gives it in bytes, its
    mtime (UTC) where the page gives a date. Sorted by name, each once."""
    import calendar
    from urllib.parse import unquote, urlsplit
    parser = _IndexParser()
    parser.feed(page)
    parser.close()
    want = re.compile(pattern) if pattern else None
    out: dict[str, RemoteFile] = {}
    for href, after in parser.rows:
        parts = urlsplit(href)
        if parts.scheme or parts.netloc or parts.query or not parts.path:
            continue
        name = unquote(parts.path)
        if name.startswith(("/", ".")) or "/" in name:
            continue
        if want is not None and not want.fullmatch(name):
            continue
        line = after.lstrip(" \t").split("\n", 1)[0]
        mtime = None
        for rx, fmt in _INDEX_DATE:
            m = rx.search(line)
            if m:
                try:
                    mtime = calendar.timegm(time.strptime(f"{m.group(1)} {m.group(2)}:{m.group(3)}", fmt))
                except ValueError:
                    mtime = None
                line = line[m.end():]
                break
        tokens = line.split()
        size = int(tokens[0]) if tokens and tokens[0].isdigit() else None
        out[name] = RemoteFile(rel_path=name, size=size, mtime=mtime)
    return [out[k] for k in sorted(out)]


class HtmlIndex:
    """An `Inventory` (spec.py): the directory's own index page, the one its
    server writes (Apache's or nginx's autoindex; LEGI), read with the
    standard library's html.parser (`list_index`), its bytes charged to the
    budget. `pattern`: the file names to keep, a regular expression the
    whole name matches (None keeps every file the page lists)."""

    built_on_request = False

    def __init__(self, pattern: str | None = None) -> None:
        self.pattern = pattern

    def list(self, endpoint: Endpoint, spec: AcquisitionSpec, profile_filter=None) -> list[RemoteFile]:
        return list_index(endpoint, pattern=self.pattern)


def list_index(endpoint: Endpoint, *, pattern: str | None = None, attempts: int | None = LIST_ATTEMPTS,
               sleep=None) -> list[RemoteFile]:
    """The endpoint's directory, from its own index page: one GET, streamed
    and charged to the budget chunk by chunk (invariant 5), asked again on a
    transient fault and DEFERRED (`ListingDeferred`) when it lasts; a 4xx is
    the endpoint's error (`TransportError`)."""
    from . import backoff
    url = endpoint.url.rstrip("/") + "/"
    headers = headers_for(endpoint)
    r_ = backoff.Retry(f"GET {url}", backoff.Policy(attempts=attempts), sleep=sleep)
    try:
        return _list_index_once(r_, url, headers, pattern)
    except backoff.Deferred as e:
        raise ListingDeferred(f"{url}: {e} — listing deferred") from e


def _list_index_once(r_, url: str, headers: dict, pattern: str | None) -> list[RemoteFile]:
    from . import backoff
    for _ in r_:
        body = bytearray()
        try:
            # the origin's one client (`_client_for`): shared, never closed here
            with contextlib.nullcontext(_client_for(url)) as client:
                with client.stream("GET", url, headers=headers, timeout=60) as r:
                    if backoff.retryable_status(r.status_code):
                        r_.episode(f"{r.status_code} to GET {url}", retry_after=r.headers.get("retry-after"))
                        continue
                    if r.status_code != 200:
                        raise TransportError(f"{url}: {r.status_code} to the directory's listing")
                    for chunk in r.iter_bytes(_CHUNK_SIZE):
                        budget.acquire_bytes(len(chunk))
                        body += chunk
                        if len(body) > LIST_MAX_BYTES:
                            raise TransportError(f"{url}: the listing is over {LIST_MAX_BYTES} bytes")
                    encoding = r.encoding or "utf-8"
            return parse_index(bytes(body).decode(encoding, "replace"), pattern)
        except httpx.TransportError as e:          # a timeout, a drop, a reset: transient
            r_.episode(f"{type(e).__name__}: {e}", cause=e)
        except httpx.HTTPError as e:
            raise TransportError(f"{url}: {e}") from e
    raise ListingDeferred(f"{url}: {r_.last} — listing deferred after {r_.policy.attempts} attempts "
                          f"(connection timed out: the next round asks again)") from r_.cause


# ---------------- multi-connection single-file downloads ----------------
#
# architecture-v2.md §5.2's third parallelism axis, and the one it calls
# "default-off against origins": several Range requests for disjoint slices
# of ONE file. It buys nothing on a link the origin can already saturate, so
# platform.toml keeps segments_per_file = 1 unless an operator opts in.
#
# The slices are written straight into their final offsets in a single
# preallocated .part file, not into per-segment files that are concatenated
# afterwards. Concatenation would need a second full-size copy on disk (110 GB
# transient for a 55 GB dump) and a second pass over every byte; writing in
# place needs neither.
#
# Resume state therefore cannot be inferred from file sizes the way the
# single-stream path infers it — the .part file is full-size from the start —
# so per-segment progress lives in a small sidecar written beside it. The
# sidecar is updated AFTER the bytes it describes are fsynced, so a crash can
# only ever leave it LAGGING: the next run re-downloads a little and rewrites
# identical bytes at identical offsets. Lagging is idempotent; leading would
# be corruption.

_SEGMENT_SIDECAR_SUFFIX = ".segments.json"
_PROGRESS_FLUSH_BYTES = 8 << 20     # persist the sidecar at most every 8 MiB


class RangeUnsupported(TransportError):
    """The origin ignored a Range request (answered 200, not 206), or
    disagrees about the file's total size. Segmented download is impossible;
    the caller falls back to a single stream."""


def segment_ranges(total: int, segments: int) -> list[tuple[int, int]]:
    """`segments` contiguous, disjoint, inclusive byte ranges covering
    [0, total). The last one absorbs the remainder, so the ranges always
    tile the file exactly whatever the division leaves over."""
    if total <= 0 or segments <= 1:
        return [(0, max(0, total - 1))]
    segments = min(segments, total)          # never more segments than bytes
    step = total // segments
    out = []
    for i in range(segments):
        start = i * step
        end = (total - 1) if i == segments - 1 else (start + step - 1)
        out.append((start, end))
    return out


def _sidecar_path(dest: Path) -> Path:
    return dest.with_name(dest.name + _SEGMENT_SIDECAR_SUFFIX)


def _load_progress(path: Path, ranges: list[tuple[int, int]]) -> list[int]:
    """Bytes already written per segment, or zeros. Any disagreement with the
    current range layout (a changed segment count, a changed file size, a
    truncated sidecar) discards the whole thing: re-downloading is cheap and
    always correct, while trusting a mismatched offset table is neither."""
    zeros = [0] * len(ranges)
    try:
        raw = json.loads(path.read_text())
        if raw.get("ranges") != [list(r) for r in ranges]:
            return zeros
        done = raw["done"]
        if len(done) != len(ranges):
            return zeros
        return [min(max(0, int(d)), r[1] - r[0] + 1) for d, r in zip(done, ranges)]
    except (OSError, ValueError, TypeError, KeyError):
        return zeros


def _save_progress(path: Path, ranges: list[tuple[int, int]], done: list[int]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"ranges": [list(r) for r in ranges],
                                "done": list(done)}))
    os.replace(tmp, path)     # atomic: a torn sidecar reads as "start over"


def _fetch_range(url: str, headers: dict, part: Path, start: int, end: int,
                  already: int, on_bytes) -> int:
    """One segment, written at its absolute offset. Returns bytes written now.

    Its own file handle, so the seek position is never shared between threads.
    """
    first = start + already
    if first > end:
        return 0
    seg_headers = dict(headers)
    seg_headers["Range"] = f"bytes={first}-{end}"
    written = 0
    # the origin's one client (`_client_for`): shared, never closed here
    with contextlib.nullcontext(_client_for(url, bulk=True)) as client:
        with client.stream("GET", url, headers=seg_headers, timeout=60) as r:
            if r.status_code == 200:
                raise RangeUnsupported(
                    f"{url}: origin ignored Range and answered 200 — it is "
                    f"serving the whole file for a partial request")
            if r.status_code != 206:
                r.raise_for_status()
                raise RangeUnsupported(f"{url}: unexpected status {r.status_code}")
            with open(part, "r+b") as f:
                f.seek(first)
                for chunk in r.iter_bytes(_CHUNK_SIZE):
                    f.write(chunk)
                    f.flush()
                    os.fsync(f.fileno())
                    written += len(chunk)
                    # charged AFTER the bytes are durable, the same ordering
                    # (and for the same reason) as the single-stream path
                    budget.acquire_bytes(len(chunk))
                    on_bytes(len(chunk))
    return written


def _fetch_segmented(transport, endpoint: Endpoint, remote: RemoteFile,
                      dest: Path, segments: int) -> int:
    """Download one file over `segments` concurrent Range requests.

    Raises RangeUnsupported when the origin will not serve ranges, so the
    caller can fall back; TransferAborted propagates unchanged, with every
    segment's durable progress recorded in the sidecar first.
    """
    total = remote.size or 0
    if total <= 0:
        raise RangeUnsupported("no declared remote size: cannot split a file "
                                "of unknown length into ranges")
    part = dest.with_name(dest.name + ".part")
    part.parent.mkdir(parents=True, exist_ok=True)
    ranges = segment_ranges(total, segments)
    sidecar = _sidecar_path(dest)
    done = _load_progress(sidecar, ranges)

    # Preallocate so every segment can write at its own absolute offset from
    # the first byte. Never shrink an existing .part: it holds the progress
    # the sidecar is describing.
    with open(part, "r+b" if part.exists() else "wb") as f:
        if part.stat().st_size < total:
            f.truncate(total)

    url = _url(endpoint, remote)
    headers = {"User-Agent": _user_agent()}
    if endpoint.auth_token_path is not None:
        headers["Authorization"] = f"Bearer {endpoint.auth_token_path.read_text().strip()}"

    lock = threading.Lock()
    since_flush = [0]

    def _progress(index):
        def _on_bytes(n):
            with lock:
                done[index] += n
                since_flush[0] += n
                if since_flush[0] >= _PROGRESS_FLUSH_BYTES:
                    since_flush[0] = 0
                    _save_progress(sidecar, ranges, done)
        return _on_bytes

    errors: list[Exception] = []
    try:
        with ThreadPoolExecutor(max_workers=len(ranges)) as ex:
            futures = []
            for i, (start, end) in enumerate(ranges):
                # ContextVars are NOT inherited by threads, and the transfer
                # handle (priority + stop event) lives in one. Without an
                # explicit copy per thread every segment would meter itself as
                # an unbound BACKFILL caller and ignore SIGTERM — bytes still
                # drawn from the bucket, but at the wrong class and with a
                # shutdown that hangs until the socket drains.
                ctx = copy_context()
                futures.append(ex.submit(ctx.run, _fetch_range, url, headers,
                                          part, start, end, done[i], _progress(i)))
            for future in futures:
                try:
                    future.result()
                except Exception as e:      # noqa: BLE001 — collected, re-raised below
                    errors.append(e)
    finally:
        _save_progress(sidecar, ranges, done)

    if errors:
        # RangeUnsupported first: it is the one the caller can act on by
        # retrying the whole file as a single stream.
        for e in errors:
            if isinstance(e, RangeUnsupported):
                raise e
        for e in errors:
            if isinstance(e, TransferAborted):
                raise e
        raise TransportError(f"{url}: {errors[0]}") from errors[0]

    expected = [end - start + 1 for start, end in ranges]
    if done != expected:
        raise TransportError(
            f"{url}: segmented download ended short "
            f"({sum(done)}/{total} bytes) — not recording a partial file")
    land(part, dest, None, remote)
    sidecar.unlink(missing_ok=True)
    return total
