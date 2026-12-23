"""FTP transport — stdlib ftplib. Dynamic listing via MLSD (falls back to a
bare NLST when the server doesn't support it); resume via REST."""
import ftplib
import os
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
        unsynced = [0]
        try:
            with open(part, mode) as f:
                def _write(chunk: bytes) -> None:
                    # flushed to the kernel before it is charged, so a stop or a
                    # kill leaves a `.part` whose size is exactly its bytes;
                    # FSYNCED ONCE PER FSYNC_EVERY_BYTES, not per chunk
                    # (2026-12-23: one fsync per 8 KiB read NCBI's stream at
                    # ~0.5 MB/s, a RETR of pubmed26n1775.xml.gz took 166 s
                    # against curl's 5 s, and only the slow reads came back
                    # longer than the file — NCBI's FTP front re-reading its
                    # backend under a slow client). The rule transport_https
                    # has followed since 2026-12-04, its reasons beside
                    # FSYNC_EVERY_BYTES: a power loss costs at most the last
                    # 8 MiB, never garbage, only a shorter `.part`.
                    f.write(chunk)
                    f.flush()
                    unsynced[0] += len(chunk)
                    if unsynced[0] >= FSYNC_EVERY_BYTES:
                        os.fsync(f.fileno())
                        unsynced[0] = 0
                    budget.acquire_bytes(len(chunk))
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
                f.flush()
                os.fsync(f.fileno())           # whole before its rename
                unsynced[0] = 0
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
