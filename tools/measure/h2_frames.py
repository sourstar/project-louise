#!/usr/bin/env python3
"""HTTP/2 frames in an strace of a gRPC connection (#64, the VeGa stalls): which
frames a stalled wrapper and its backend exchanged — DATA, HEADERS, SETTINGS and
their values, PING and its payload, WINDOW_UPDATE and its increment — read from
the bytes strace printed of each send and receive.

    python3 -I tools/measure/h2_frames.py STRACE_FILE [--fd 9] [--tid 2012381]

The input is `strace -f -tt` output (`-xx`, `-x` or strace's default escapes;
`-s 128` or more shows whole control frames). Each send or receive is read as
starting on a frame boundary: gRPC writes whole frames, and a receive that
starts inside a frame reads as an unknown type or a length past the message,
said as "not at a frame boundary". Bytes strace did not print are counted,
never guessed.

THE QUESTION IT ANSWERS (2026-12-10, gap-20261210T174835): after a 39 s stall
the wrapper's first write to the backend was a few bytes, and the queued
requests left only after the backend's small frames came back, then one at a
time. WINDOW_UPDATE frames on stream 0 from the backend there mean the
connection's send window was spent: the requests waited on HTTP/2 flow control
(RFC 9113 §5.2), not on a thread.
"""
from __future__ import annotations

import argparse
import codecs
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

TYPES = {0: "DATA", 1: "HEADERS", 2: "PRIORITY", 3: "RST_STREAM", 4: "SETTINGS", 5: "PUSH_PROMISE",
         6: "PING", 7: "GOAWAY", 8: "WINDOW_UPDATE", 9: "CONTINUATION"}
SETTINGS = {1: "HEADER_TABLE_SIZE", 2: "ENABLE_PUSH", 3: "MAX_CONCURRENT_STREAMS", 4: "INITIAL_WINDOW_SIZE",
            5: "MAX_FRAME_SIZE", 6: "MAX_HEADER_LIST_SIZE", 0xFE03: "GRPC_ALLOW_TRUE_BINARY_METADATA"}
SENDS = {"sendmsg", "sendto", "write", "writev"}
RECEIVES = {"recvmsg", "recvfrom", "read", "readv"}

_HEAD = re.compile(r"^(?:\[pid\s+(?P<pid>\d+)\]\s+|(?P<tid>\d+)\s+)?(?P<time>\d\d:\d\d:\d\d\.\d+)\s+(?P<rest>.*)$")
_CALL = re.compile(r"^(?P<name>\w+)\((?P<fd>\d+),")
_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
_RESULT = re.compile(r"\)\s*=\s*(-?\d+)")
_UNFINISHED = "<unfinished ...>"
_RESUMED = re.compile(r"^<\.\.\. (\w+) resumed>\s*")


@dataclass
class Message:
    tid: str
    time: str
    call: str
    fd: int
    out: bool
    total: int
    seen: bytes        # the bytes strace printed, at most `total`


def calls(lines: Iterable[str]) -> Iterator[Message]:
    """The sends and receives of the trace, an unfinished call joined to its resumption."""
    pending: dict[str, tuple[str, str]] = {}
    for raw in lines:
        m = _HEAD.match(raw.rstrip("\n"))
        if not m:
            continue
        tid, time, rest = m["pid"] or m["tid"] or "", m["time"], m["rest"]
        if rest.endswith(_UNFINISHED):
            pending[tid] = (time, rest[: -len(_UNFINISHED)])
            continue
        r = _RESUMED.match(rest)
        if r:
            if tid not in pending:
                continue
            time, head = pending.pop(tid)
            rest = head + rest[r.end():]
        c = _CALL.match(rest)
        if not c or (c["name"] not in SENDS and c["name"] not in RECEIVES):
            continue
        result = _RESULT.search(rest)
        if not result or int(result.group(1)) < 0:
            continue
        total = int(result.group(1))
        seen = b"".join(codecs.escape_decode(s.encode("latin-1"))[0] for s in _STRING.findall(rest[c.end():]))
        yield Message(tid, time, c["name"], int(c["fd"]), c["name"] in SENDS, total, seen[:total])


def frames(msg: Message) -> list[str]:
    """The frames of one message, as far as strace printed them."""
    out, at, data = [], 0, msg.seen
    while at + 9 <= len(data):
        length = int.from_bytes(data[at:at + 3], "big")
        kind, flags = data[at + 3], data[at + 4]
        stream = int.from_bytes(data[at + 5:at + 9], "big") & 0x7FFFFFFF
        if kind not in TYPES or at + 9 + length > msg.total:
            out.append(f"not at a frame boundary (byte {at}: {data[at:at + 9].hex()})")
            return out
        name = TYPES[kind]
        body = data[at + 9:at + 9 + length]
        whole = len(body) == length
        said = f"{name} stream {stream} len {length}"
        if kind in (0, 1) and flags & 0x1:
            said += " END_STREAM"
        if kind in (4, 6) and flags & 0x1:
            said += " ACK"
        if kind == 8 and whole:
            said += f" +{int.from_bytes(body, 'big') & 0x7FFFFFFF}"
        elif kind == 4 and whole and length:
            pairs = [(int.from_bytes(body[i:i + 2], "big"), int.from_bytes(body[i + 2:i + 6], "big"))
                     for i in range(0, length - 5, 6)]
            said += " " + ", ".join(f"{SETTINGS.get(k, hex(k))}={v}" for k, v in pairs)
        elif kind == 6 and whole:
            said += f" {body.hex()}"
        elif kind == 3 and whole:
            said += f" error {int.from_bytes(body, 'big')}"
        elif kind == 7 and len(body) >= 8:
            said += (f" last {int.from_bytes(body[:4], 'big') & 0x7FFFFFFF}"
                     f" error {int.from_bytes(body[4:8], 'big')}")
        elif kind == 0 and len(body) >= 5:
            said += f" grpc message {int.from_bytes(body[1:5], 'big')} B"
        if not whole:
            said += f" ({length - len(body)} B not printed)"
        out.append(said)
        at += 9 + length
    if at < msg.total:
        out.append(f"{msg.total - at} B not printed")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("trace")
    ap.add_argument("--fd", type=int, action="append", help="only this descriptor (repeatable)")
    ap.add_argument("--tid", action="append", help="only this thread (repeatable)")
    a = ap.parse_args(argv)
    with open(a.trace, encoding="latin-1") as f:
        for msg in calls(f):
            if (a.fd and msg.fd not in a.fd) or (a.tid and msg.tid not in a.tid):
                continue
            print(f"{msg.time} {msg.tid:>8} fd{msg.fd} {'->' if msg.out else '<-'} {msg.total:6d} B  "
                  + "; ".join(frames(msg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
