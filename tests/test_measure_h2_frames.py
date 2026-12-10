"""tools/measure/h2_frames.py: the HTTP/2 frames of a gRPC connection, read from
an strace (#64). Held against frames built here, printed the three ways strace
prints bytes."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("h2_frames", ROOT / "tools" / "measure" / "h2_frames.py")
tool = importlib.util.module_from_spec(spec)
sys.modules["h2_frames"] = tool          # its dataclass resolves its module by name
spec.loader.exec_module(tool)


def frame(kind: int, flags: int, stream: int, body: bytes) -> bytes:
    return len(body).to_bytes(3, "big") + bytes([kind, flags]) + stream.to_bytes(4, "big") + body


def hexed(b: bytes) -> str:              # strace -xx
    return "".join(f"\\x{c:02x}" for c in b)


def octal(b: bytes) -> str:              # strace's default: printable as is, the rest in octal
    out = []
    for c in b:
        if c in (0x22, 0x5C):
            out.append("\\" + chr(c))
        elif 0x20 <= c < 0x7F:
            out.append(chr(c))
        else:
            out.append(f"\\{c:03o}")
    return "".join(out)


WINDOW = frame(8, 0, 0, (65_535).to_bytes(4, "big"))
PING = frame(6, 0, 0, bytes(range(8)))
PING_ACK = frame(6, 1, 0, bytes(range(8)))
SETTINGS = frame(4, 0, 0, (4).to_bytes(2, "big") + (1 << 20).to_bytes(4, "big"))
DATA = frame(0, 0, 5, b"\x00" + (4155).to_bytes(4, "big") + b"x" * 40)


def test_a_backend_s_window_updates_and_ping_are_read_whole():
    got = WINDOW + WINDOW + PING                     # 43 B, as the backend's first answer after the stall
    assert len(got) == 43
    line = (f"2003876 17:48:50.351903 recvmsg(9, {{msg_name=NULL, msg_namelen=0, msg_iov=[{{iov_base=\"{hexed(got)}\", "
            f"iov_len=8192}}], msg_iovlen=1, msg_controllen=0, msg_flags=0}}, 0) = 43")
    (msg,) = tool.calls([line])
    assert (msg.tid, msg.fd, msg.out, msg.total) == ("2003876", 9, False, 43)
    assert tool.frames(msg) == ["WINDOW_UPDATE stream 0 len 4 +65535", "WINDOW_UPDATE stream 0 len 4 +65535",
                                "PING stream 0 len 8 0001020304050607"]


def test_strace_s_default_escapes_and_a_truncated_data_frame():
    sent = PING_ACK + SETTINGS + DATA
    shown = sent[:45]                                 # strace -s 45: the DATA frame's header and 4 B of it
    line = (f"[pid 2012376] 17:48:50.356130 sendmsg(9, {{msg_name=NULL, msg_namelen=0, msg_iov=[{{iov_base="
            f"\"{octal(shown)}\"..., iov_len={len(sent)}}}], msg_iovlen=1}}, MSG_NOSIGNAL) = {len(sent) + 4100}")
    (msg,) = tool.calls([line])
    assert msg.out and msg.tid == "2012376" and msg.seen == shown
    said = tool.frames(msg)
    assert said[0] == "PING stream 0 len 8 ACK 0001020304050607"
    assert said[1] == "SETTINGS stream 0 len 6 INITIAL_WINDOW_SIZE=1048576"
    assert said[2] == "DATA stream 5 len 45 (41 B not printed)"
    assert said[3] == f"{len(sent) + 4100 - len(sent)} B not printed"


def test_an_unfinished_receive_is_joined_to_its_resumption_and_a_mid_frame_read_is_said():
    lines = [
        "2003885 17:48:50.352700 recvmsg(9,  <unfinished ...>",
        f"2003885 17:48:50.352803 <... recvmsg resumed>{{msg_iov=[{{iov_base=\"{hexed(PING_ACK)}\", iov_len=8192}}]}}, 0) = 17",
        f"2003881 17:48:50.352900 read(9, \"{hexed(b'xyz' * 6)}\", 8192) = 18",
        "2003881 17:48:50.353000 futex(0x7f, FUTEX_WAIT, 0, NULL) = 0",
    ]
    msgs = list(tool.calls(lines))
    assert [(m.time, m.call, m.total) for m in msgs] == [("17:48:50.352700", "recvmsg", 17), ("17:48:50.352900", "read", 18)]
    assert tool.frames(msgs[0]) == ["PING stream 0 len 8 ACK 0001020304050607"]
    assert tool.frames(msgs[1])[0].startswith("not at a frame boundary")


def test_the_command_line_filters_by_descriptor_and_thread(tmp_path, capsys):
    trace = tmp_path / "strace.txt"
    trace.write_text(
        f"2012381 17:48:50.350141 sendmsg(9, {{msg_iov=[{{iov_base=\"{hexed(PING)}\", iov_len=17}}]}}, 0) = 17\n"
        f"2003883 17:48:50.349488 recvmsg(8, {{msg_iov=[{{iov_base=\"{hexed(WINDOW)}\", iov_len=8192}}]}}, 0) = 13\n",
        encoding="latin-1")
    assert tool.main([str(trace), "--fd", "9"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["17:48:50.350141  2012381 fd9 ->     17 B  PING stream 0 len 8 0001020304050607"]
    tool.main([str(trace), "--tid", "2003883"])
    assert "WINDOW_UPDATE stream 0 len 4 +65535" in capsys.readouterr().out
