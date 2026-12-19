"""The block index of one bzip2 stream (app/engines/bz2_blocks.py): where each block
begins, in bits, where its bytes fall in the decompressed file, and the unit
lines begun before it — held to the truth line by line; resumed after a stop
or a deadline to the same bytes; read in segments to the same bytes; derived
data keyed on the file's physical identity and built again when it changes
(invariant 6)."""
from __future__ import annotations

import bz2
import json
import os
import random
import time
from pathlib import Path

import pytest

from app.engines import bz2_blocks as bb

LINES = bb.Lines(opens=b"{", head=b"[", tail=b"]")
NAME = "wikidata-20261012-all.json.bz2"


def _units(n: int = 3000, seed: int = 5) -> list[bytes]:
    rng = random.Random(seed)
    words = ["".join(rng.choice("abcdefghij") for _ in range(rng.randint(2, 9))) for _ in range(3000)]
    return [json.dumps({"id": f"Q{i}", "t": " ".join(rng.choice(words) for _ in range(rng.randint(3, 400)))}).encode()
            for i in range(n)]


def _dump(d: Path, units: list[bytes], *, level: int = 1, body: bytes | None = None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / NAME
    p.write_bytes(bz2.compress(body if body is not None else b"[\n" + b",\n".join(units) + b"\n]\n", level))
    return p


def _same(a: bb.BlockIndex, b: bb.BlockIndex) -> bool:
    import numpy as np
    return all(np.array_equal(getattr(a, k), getattr(b, k)) for k in ("bits", "dec", "first", "exact"))


@pytest.fixture
def no_cache(monkeypatch):
    from app.store import config
    monkeypatch.setattr(config, "CACHE_DIR", None)
    monkeypatch.setattr(config, "FILES_CACHE_DIR", None)


def test_every_unit_line_lies_in_the_blocks_the_index_gives(tmp_path, no_cache):
    units = _units()
    p = _dump(tmp_path, units)
    ix = bb.build(p, LINES, threads=2)
    assert ix.blocks > 20 and ix.units == len(units) and ix.framed(LINES) is None
    assert ix.header == b"BZh1" and ix.size == p.stat().st_size
    data = bz2.decompress(p.read_bytes())
    assert int(ix.dec[-1]) == len(data)
    at = 2
    for e, u in enumerate(units):
        a, b = ix.line_blocks(e)
        end = at + len(u) + (2 if e + 1 < len(units) else 1)        # through its newline
        assert int(ix.dec[a]) <= at < int(ix.dec[a + 1]), e
        assert int(ix.dec[b]) <= end - 1 < int(ix.dec[b + 1]), e
        assert data[at:at + len(u)] == u
        at = end
    # every block's bits begin with the block magic, and the last ends at the end-of-stream magic
    raw = p.read_bytes()
    as_int = int.from_bytes(raw, "big")
    width = 8 * len(raw)
    for k in range(ix.blocks + 1):
        bit = int(ix.bits[k])
        assert (as_int >> (width - bit - 48)) & ((1 << 48) - 1) == (0x314159265359 if k < ix.blocks
                                                                      else 0x177245385090)


def test_a_line_on_a_block_boundary_is_given_the_blocks_it_spans(tmp_path, no_cache):
    """`exact`: a unit line beginning on a block's first byte ends in the
    block before it — the one search the index makes for a line's end."""
    p = _dump(tmp_path, _units())
    ix = bb.build(p, LINES, threads=1)
    data = bz2.decompress(p.read_bytes())
    for k in range(1, ix.blocks):
        d = int(ix.dec[k])
        assert bool(ix.exact[k]) == (data[d - 1:d] == b"\n" and data[d:d + 1] == b"{"), k


def test_a_file_framed_otherwise_says_why(tmp_path, no_cache):
    units = _units(200)
    blank = b"[\n" + b",\n".join(units[:100]) + b",\n\n" + b",\n".join(units[100:]) + b"\n]\n"
    ix = bb.build(_dump(tmp_path / "a", units, body=blank), LINES, threads=1)
    assert "are no unit" in (ix.framed(LINES) or "")
    plain = bb.build(_dump(tmp_path / "b", units, body=b"\n".join(units) + b"\n"), LINES, threads=1)
    assert "its first line is not" in (plain.framed(LINES) or "") or "are no unit" in (plain.framed(LINES) or "")
    assert plain.framed(bb.Lines(opens=b"{")) is None, "framed as one unit a line, no head, no tail"


def test_a_stopped_pass_resumes_to_the_same_index(tmp_path, no_cache, monkeypatch):
    p = _dump(tmp_path, _units())
    whole = bb.build(p, LINES, threads=2)
    bb.index_path(p).unlink()
    monkeypatch.setattr(bb, "CHECKPOINT_S", 0.0)
    monkeypatch.setattr(bb, "STEP", 1 << 16)
    asked = [0]

    def stop() -> bool:
        asked[0] += 1
        return asked[0] in (15, 40)

    stops = []
    got = None
    for _ in range(5):
        try:
            got = bb.build(p, LINES, threads=2, stop=stop)
            break
        except bb.Incomplete as e:
            assert e.why == "stopped" and 0 < e.done < e.total
            assert bb.progress(p) == (e.done, e.total)
            stops.append(e.done)
    assert len(stops) == 2 and stops[0] < stops[1], "each pass went on from the last"
    assert got is not None and _same(got, whole)
    assert bb.progress(p) is None and not bb.partial_path(p).exists(), "the pass's state is gone once whole"


def test_a_pass_out_of_time_says_how_far_it_came(tmp_path, no_cache, monkeypatch):
    p = _dump(tmp_path, _units())
    monkeypatch.setattr(bb, "STEP", 1 << 16)
    with pytest.raises(bb.Incomplete, match="its time for this pass ran out"):
        bb.build(p, LINES, threads=1, deadline=time.monotonic())
    assert bb.load(p, LINES) is None
    assert _same(bb.ensure(p, LINES, threads=1), bb.build(p, LINES, threads=1))


def test_segments_give_the_same_index(tmp_path, no_cache, monkeypatch):
    """The reader begun again at a checkpoint every SEGMENT decompressed
    bytes, so its map of blocks never holds the whole file's."""
    p = _dump(tmp_path, _units())
    whole = bb.build(p, LINES, threads=2)
    bb.index_path(p).unlink()
    monkeypatch.setattr(bb, "SEGMENT", 300_000)
    monkeypatch.setattr(bb, "STEP", 1 << 15)
    opened = []
    import indexed_bzip2
    real = indexed_bzip2.open
    monkeypatch.setattr(indexed_bzip2, "open", lambda src, **k: opened.append(src) or real(src, **k))
    assert _same(bb.build(p, LINES, threads=2), whole)
    assert len(opened) > 3, "begun again segment by segment"


def test_the_index_is_kept_by_the_file_s_identity_and_built_again_when_it_changes(tmp_path, no_cache, monkeypatch):
    p = _dump(tmp_path, _units())
    first = bb.ensure(p, LINES, threads=1)
    assert first.path == p.parent / ".pack" / (NAME + bb.SUFFIX), "beside the file without a fast cache"
    import indexed_bzip2
    opened = []
    real = indexed_bzip2.open
    monkeypatch.setattr(indexed_bzip2, "open", lambda src, **k: opened.append(src) or real(src, **k))
    again = bb.ensure(p, LINES, threads=1)
    assert opened == [] and _same(again, first), "fresh: read back, not built"
    # the file rewritten in place (another stream of the same name)
    time.sleep(0.01)
    _dump(tmp_path, _units(seed=6))
    assert bb.load(p, LINES) is None, "stale once the file changed"
    rebuilt = bb.ensure(p, LINES, threads=1)
    assert len(opened) == 1 and not _same(rebuilt, first)
    # the file replaced by another of the same bytes and times (a new inode)
    q = p.with_name(NAME + ".new")
    q.write_bytes(p.read_bytes())
    st = p.stat()
    os.utime(q, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(q, p)
    assert bb.load(p, LINES) is None, "keyed on the inode too"


def test_the_index_is_placed_on_the_fast_cache_by_derived(tmp_path, monkeypatch):
    from app.store import config, derived
    cache = tmp_path / "fast"
    monkeypatch.setattr(config, "CACHE_DIR", cache)
    monkeypatch.setattr(config, "FILES_CACHE_DIR", None)
    p = _dump(tmp_path / "corpus", _units(300))
    ix = bb.ensure(p, LINES, threads=1)
    assert ix.path == cache / bb.KIND / derived.tag(p) / (NAME + bb.SUFFIX)
    assert not (p.parent / ".pack").exists()


def test_what_is_not_one_bzip2_stream_is_refused(tmp_path, no_cache):
    (tmp_path / "x").mkdir()
    plain = tmp_path / "x" / NAME
    plain.write_bytes(b"[\n{}\n]\n")
    with pytest.raises(bb.BlockIndexError, match="stream header"):
        bb.build(plain, LINES, threads=1)
    units = _units(800)
    two = tmp_path / "y" / NAME
    two.parent.mkdir()
    half = len(units) // 2
    two.write_bytes(bz2.compress(b"[\n" + b",\n".join(units[:half]) + b",\n", 1)
                    + bz2.compress(b",\n".join(units[half:]) + b"\n]\n", 1))
    with pytest.raises(bb.BlockIndexError, match="more than one"):
        bb.build(two, LINES, threads=1)


def test_another_builder_defers_this_one(tmp_path, no_cache):
    from app.store import derived
    p = _dump(tmp_path, _units(300))
    out = bb.index_path(p)
    with derived.writing(out.with_name(out.name + ".lock"), "another pass"), pytest.raises(derived.Busy):
        bb.build(p, LINES, threads=1)


# ---- seeking a unit line (operator 2026-12-07, "B": a pack's resume seeks) ----

def _lines_from(p: Path, point: bb.SeekPoint, n: int) -> list[bytes]:
    with bb.open_at(p, point, threads=2) as f:
        return [f.readline() for _ in range(n)]


def test_a_seek_point_reads_on_from_the_unit_line_it_names(tmp_path, no_cache):
    """Every ordinal placed: the reader begins at the last block on a byte
    at or before it, and its first line is unit line `first` — whether the
    block begins on a line or inside one."""
    units = _units()
    p = _dump(tmp_path, units)
    ix = bb.build(p, LINES, threads=2)
    aligned = [k for k in range(1, ix.blocks) if int(ix.bits[k]) % 8 == 0]
    assert len(aligned) >= 3, "the fixture has blocks that begin on a byte"
    placed, kinds = set(), set()
    for ordinal in range(1, len(units), 37):
        point = bb.seek_point(p, LINES, ordinal)
        if point is None:
            assert ordinal < int(ix.first[aligned[0]]), "None only before the first block on a byte"
            continue
        assert point.bit % 8 == 0 and point.first <= ordinal
        assert point.first >= max(int(ix.first[k]) for k in aligned if int(ix.first[k]) <= ordinal)
        got = _lines_from(p, point, 2)
        assert got[0].rstrip(b",\n") == units[point.first] and got[1].rstrip(b",\n") == units[point.first + 1]
        placed.add(point.bit)
        kinds.add(point.line_start)
    assert len(placed) >= 3 and False in kinds, "blocks that begin inside a line read its tail away"


def test_a_view_is_read_to_the_stream_s_end(tmp_path, no_cache):
    """The view's combined CRC is not the file's: indexed_bzip2 reads it to
    the end all the same (every block held to its own CRC). An upgrade that
    holds a view to the whole stream's CRC fails here, not on the node."""
    units = _units()
    p = _dump(tmp_path, units)
    bb.build(p, LINES, threads=2)
    point = bb.seek_point(p, LINES, len(units) - 1)
    assert point is not None
    data = bz2.decompress(p.read_bytes())
    with bb.open_at(p, point, threads=2) as f:
        rest = f.read()
    assert data.endswith(rest) and rest.startswith(units[point.first]) and rest.endswith(b"]\n")


def test_a_stopped_pass_places_what_it_resolved_and_until_ends_it_there(tmp_path, no_cache, monkeypatch):
    """`until`: the pass ends once the unit line asked for has begun, its
    state written; the seek point then comes from that state — at or before
    the line, never past it — and the same file's complete index later
    places it at least as near."""
    units = _units()
    p = _dump(tmp_path, units)
    monkeypatch.setattr(bb, "STEP", 1 << 16)
    want = 2000
    with pytest.raises(bb.Incomplete) as e:
        bb.build(p, LINES, threads=2, until=want)
    assert e.value.why == bb.PLACED and 0 < e.value.done < e.value.total
    assert bb.load(p, LINES) is None and bb.partial_path(p).exists()
    point = bb.seek_point(p, LINES, want)
    assert point is not None and point.first <= want
    assert _lines_from(p, point, 1)[0].rstrip(b",\n") == units[point.first]
    assert want - point.first < 400, "placed within the last blocks the pass scanned"
    whole = bb.build(p, LINES, threads=2)                      # goes on from the partial to the end
    assert whole.units == len(units)
    again = bb.seek_point(p, LINES, want)
    assert again is not None and point.first <= again.first <= want


def test_no_seek_point_in_a_file_not_framed_so(tmp_path, no_cache):
    units = _units(3000)
    blank = b"[\n" + b",\n".join(units[:100]) + b",\n\n" + b",\n".join(units[100:]) + b"\n]\n"
    p = _dump(tmp_path, units, body=blank)
    bb.build(p, LINES, threads=1)
    assert bb.seek_point(p, LINES, 2500) is None, "a blank line: an ordinal is not a line's"
    assert bb.seek_point(_dump(tmp_path / "none", units), LINES, 2500) is None, "no index, no partial"


def test_a_pass_resumed_on_one_thread_reads_its_view_to_the_end(tmp_path, no_cache, monkeypatch):
    """indexed_bzip2's serial reader holds a stream to its combined CRC at
    the end: the whole file's, never a view's. Reproduced on main before
    the fix (2026-12-07): a pass stopped and resumed with one thread raised
    "Stream CRC ... does not match" at the file's end. A view is always read
    by the parallel reader."""
    p = _dump(tmp_path, _units())
    whole = bb.build(p, LINES, threads=2)
    bb.index_path(p).unlink()
    monkeypatch.setattr(bb, "CHECKPOINT_S", 0.0)
    monkeypatch.setattr(bb, "STEP", 1 << 16)
    asked = [0]
    with pytest.raises(bb.Incomplete):
        bb.build(p, LINES, threads=1, stop=lambda: (asked.__setitem__(0, asked[0] + 1) or asked[0] > 15))
    assert bb.progress(p)[0] > 4, "stopped past the first block: the next pass reads a view"
    assert _same(bb.build(p, LINES, threads=1), whole)
    point = bb.seek_point(p, LINES, 2900)
    with bb.open_at(p, point, threads=1) as f:
        assert f.read().endswith(b"]\n")
