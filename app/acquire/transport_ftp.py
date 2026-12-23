"""FTP transport — stdlib ftplib. Dynamic listing via MLSD (falls back to a
bare NLST when the server doesn't support it); resume via REST."""
import contextvars
import ftplib
import os
import threading
import time
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

from . import budget
from .spec import AcquisitionSpec, Endpoint, RemoteFile, TransferAborted, TransportError


#: one read of the data channel (ftplib's default is 8 KiB); the HTTPS
#: transport's chunk (transport_https._CHUNK_SIZE)
BLOCK_BYTES = 1 << 16
#: one fsync per this many bytes written (transport_https.FSYNC_EVERY_BYTES)
FSYNC_EVERY_BYTES = 8 << 20


class _Charged:
    """The data channel READ WITHOUT A STALL, the budget drawn beside it
    (operator, 2026-12-23, B). ftplib's callback writes each block and
    flushes it to the kernel, nothing more; a thread of its own draws those
    bytes from the budget and fsyncs once per FSYNC_EVERY_BYTES.

    Why: NCBI's FTP front sends a stream that is not the file when its client
    stalls between reads (München, 2026-12-23: plain stdlib ftplib with a
    callback sleeping 15 ms per 8 KiB got 72,528,200 and 72,448,400 bytes of
    pubmed26n1775.xml.gz's 71,342,320, in the worker's container and on the
    host; the same ftplib read at full speed, and curl paced smoothly at
    500 kB/s, got the exact file). The worker's callback stalled on an fsync
    per block and on the budget's waits.

    What it costs, the operator's choice over HTTPS: within one file the
    stream runs at the line's speed; the budget is still drawn for every
    byte, as it lands, and `settle` waits until all of it is drawn, so the
    budget's rate holds from one file to the next, not inside one. A stop
    thrown while the budget waits ends the stream at the next block.
    Standard not adopted: none shapes a TCP read without stalling it but a
    smooth pacer (curl's --limit-rate); the token bucket is ours already.
    """

    def __init__(self, f) -> None:
        self._f = f
        self._landed = 0
        self._cv = threading.Condition()
        self._done = False
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=contextvars.copy_context().run, args=(self._run,),
                                        name="ftp-charge", daemon=True)

    def __enter__(self) -> "_Charged":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        # not joined: after `settle` it has ended; on an error it goes on
        # drawing what already landed (every byte moved is drawn, invariant 5)
        # and ends by itself, or at the stop the budget's wait honours
        with self._cv:
            self._done = True
            self._cv.notify()

    def write(self, chunk: bytes) -> None:
        if self._error is not None:            # a stop thrown in the budget's wait
            raise self._error
        self._f.write(chunk)
        self._f.flush()                        # a `.part` is exactly its bytes
        with self._cv:
            self._landed += len(chunk)
            self._cv.notify()

    def settle(self) -> None:
        """Every byte landed is drawn and the file fsynced; the stop or
        error the drawing met, raised here."""
        with self._cv:
            self._done = True
            self._cv.notify()
        stop = _current_stop()
        while self._thread.is_alive():
            # bounded by the budget's own wait, which honours the stop; and
            # by the stop here, which ends the fetch without waiting for it
            self._thread.join(timeout=0.5)
            if stop is not None and stop.is_set():
                raise TransferAborted("ftp: stopped while the budget drew the bytes landed")
        if self._error is not None:
            raise self._error
        os.fsync(self._f.fileno())

    def _run(self) -> None:
        charged = unsynced = 0
        while True:
            with self._cv:
                while self._landed == charged and not self._done:
                    self._cv.wait(0.25)
                landed, done = self._landed, self._done
            try:
                while charged < landed:
                    n = min(BLOCK_BYTES, landed - charged)
                    budget.acquire_bytes(n)
                    charged += n
                    unsynced += n
                    if unsynced >= FSYNC_EVERY_BYTES:
                        os.fsync(self._f.fileno())
                        unsynced = 0
            except BaseException as e:   # noqa: BLE001 — raised in the reading thread
                self._error = e
                return
            if done and charged == self._landed:
                return


def _connect(endpoint: Endpoint) -> ftplib.FTP:
    parsed = urlparse(endpoint.url if "://" in endpoint.url else f"ftp://{endpoint.url}")
    ftp = ftplib.FTP(timeout=30)
    ftp.connect(parsed.hostname, parsed.port or 21)
    ftp.login()   # anonymous — every current spec is a public FTP dump
    if parsed.path:
        ftp.cwd(parsed.path)
    return ftp


def _parse_mlsd_modify(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(time.mktime(time.strptime(value[:14], "%Y%m%d%H%M%S")))
    except ValueError:
        return None


def _current_stop():
    """The stop bound around the listing (engine._list_and_filter), if any —
    the same mechanism the rsync and torrent transports read."""
    from ..transfer.manager import current_handle
    handle = current_handle()
    return handle.stop if handle is not None else None


def _check_stop(stop, endpoint: Endpoint) -> None:
    if stop is not None and stop.is_set():
        raise TransferAborted(f"ftp listing aborted by stop event: {endpoint.url}")


class FtpTransport:
    def list_files(self, endpoint: Endpoint, spec: AcquisitionSpec) -> Iterator[RemoteFile]:
        """The stop is checked before connecting and per entry. MLSD and
        NLST read the WHOLE directory before the first entry comes back
        (ftplib buffers the data channel), so that read itself is bounded
        only by the 30 s socket timeout per operation — seconds, for
        pubmed's ~1,300-entry baseline."""
        stop = _current_stop()
        _check_stop(stop, endpoint)
        ftp = _connect(endpoint)
        clean_exit = False
        try:
            try:
                for name, facts in ftp.mlsd():
                    _check_stop(stop, endpoint)
                    if facts.get("type") != "file":
                        continue
                    size = int(facts["size"]) if "size" in facts else None
                    yield RemoteFile(rel_path=name, size=size,
                                      mtime=_parse_mlsd_modify(facts.get("modify")))
            except ftplib.error_perm:
                for name in ftp.nlst():
                    _check_stop(stop, endpoint)
                    yield RemoteFile(rel_path=name)
            clean_exit = True
        finally:
            # quit() only after a clean listing, as in fetch_one: on an abort
            # it can block for the socket timeout or raise an ftplib error
            # that REPLACES the TransferAborted
            if clean_exit:
                try:
                    ftp.quit()
                except ftplib.all_errors:
                    ftp.close()
            else:
                ftp.close()

    def fetch_one(self, endpoint: Endpoint, remote: RemoteFile, dest: Path,
                  resume_from: int) -> int:
        part = dest.with_name(dest.name + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        mode = "ab" if resume_from > 0 and part.is_file() else "wb"
        if mode == "wb":
            resume_from = 0
        ftp = _connect(endpoint)
        clean_exit = False
        try:
            with open(part, mode) as f, _Charged(f) as charged:
                _write = charged.write
                # `remote` when the file is requested by another name than
                # its corpus path — an update file lands under `updatefiles/`
                # and is RETR'd by its name in that directory (09 §9.17
                # `updatefiles-dir`), as transport_https._url already reads it
                name = remote.remote or remote.rel_path
                try:
                    ftp.retrbinary(f"RETR {name}", _write, blocksize=BLOCK_BYTES,
                                   rest=resume_from or None)
                except ftplib.error_perm as e:
                    # "554 invalid REST argument": the server rejects our
                    # resume offset — typically a .part poisoned past the
                    # remote size by an earlier bad append. Retrying with the
                    # same offset fails forever (observed live, retries=7);
                    # the only honest move is to discard the partial and pull
                    # the file whole.
                    if resume_from and str(e).startswith(("554", "501")):
                        f.seek(0)
                        f.truncate()
                        resume_from = 0
                        ftp.retrbinary(f"RETR {name}", _write, blocksize=BLOCK_BYTES)
                    else:
                        raise
                # A STREAM THAT IS NOT THE LISTED FILE (2026-12-23,
                # pubmed26n1775.xml.gz, one RETR of one pass: 95,875,960 bytes
                # against the 71,342,320 listed — München's map of it onto
                # NCBI's file, 21 runs: ten times the stream went back to an
                # earlier multiple of 2,502,656 bytes and went on from there,
                # with 864-3,024 bytes of no part of the file before each
                # return; our engine asked no REST in that pass, so NCBI's
                # FTP front restarted its own read inside one data
                # connection). The listing's size is exact on FTP
                # (SIZE/MLSD): a resume that misses it is pulled whole once,
                # as the 554 above is; a whole stream that misses it is never
                # landed, and is the origin's episode — asked again a moment
                # later in the same pass (engine.transient "is not the listed
                # file"), as a dropped connection is. The md5 sidecar caught
                # this one too, but only after 96 MB were staged, and an
                # origin without one would have landed it.
                if resume_from and remote.size and f.tell() != remote.size:
                    f.seek(0)
                    f.truncate()
                    resume_from = 0
                    ftp.retrbinary(f"RETR {name}", _write, blocksize=BLOCK_BYTES)
                if remote.size and f.tell() != remote.size and not resume_from:
                    got = f.tell()
                    f.seek(0)
                    f.truncate()
                    raise TransportError(f"{endpoint.url}/{remote.rel_path}: RETR gave {got} bytes, the listing "
                                         f"states {remote.size}: the stream is not the listed file")
                charged.settle()               # every byte drawn, fsynced before its rename
            clean_exit = True
        except ftplib.all_errors as e:
            raise TransportError(f"{endpoint.url}/{remote.rel_path}: {e}") from e
        finally:
            # QUIT is a protocol exchange: on the abort path the data channel
            # is half-read, so quit() would either block for the full socket
            # timeout or raise an ftplib error that REPLACES the in-flight
            # TransferAborted — losing the abort and, with it, the correct
            # manifest handling. close() just drops the socket.
            if clean_exit:
                try:
                    ftp.quit()
                except ftplib.all_errors:
                    ftp.close()
            else:
                ftp.close()
        size = part.stat().st_size
        os.replace(part, dest)
        return size
