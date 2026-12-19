"""`hold collection refit-weights` (app/hold/reweigh.py, A1m): every held
collection whose encoder is a weights file adopts that file renamed — the
same tensors, other descriptive keys — IN PLACE: every checksum naming the
weights regenerated, nothing embedded, no vector copied."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
from pathlib import Path

import numpy as np
import pytest

from app.surfaces import louise
from app.hold import (bundle as bd, codex as cx, collection as col, refit as rf, reweigh, shard as shard_mod,
                      snapshot as sn, vectors as vec)
from app.hold.codex import CodexError
from tests.hold.conftest import KEY, NOW, PLATFORM, fake_embed, fake_query_embed
from tests.hold.test_carry import quiet
from tests.hold.test_refit_offline import LAYERS, NAME, _embed_as_cut, signer  # noqa: F401  (the fixture)
from tests.hold.test_template import SPACE, recipe
from tests.test_gguf_rename import STRING, UINT32, _kv, _s, kvs, write_gguf
from tools import gguf_rename as gr

HALF = "half"
KEEP = 384
NEW_NAME = "Nemotron 3.5.1 Embed 1B"
OTHER = __import__("nacl.signing", fromlist=["SigningKey"]).SigningKey(b"\x44" * 32)


def _sha(p: Path) -> str:
    return "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()


def _pair(d: Path) -> tuple[Path, Path]:
    d.mkdir(parents=True, exist_ok=True)
    old = write_gguf(d / "n3.gguf", kvs())
    new = d / "n351.gguf"
    gr.rename(old, new, {"general.name": gr.entry("general.name", STRING, NEW_NAME)})
    return old, new


# ---- the proof --------------------------------------------------------------------------

def test_the_proof_names_what_changed_and_both_digests(tmp_path):
    old, new = _pair(tmp_path)
    p = reweigh.prove(old, new)
    assert (p.was, p.now) == (_sha(old), _sha(new)) and p.was != p.now
    assert p.tensors == 2
    assert p.changed == (("general.name", "STRING 'Nemotron 3 Embed 1B'", f"STRING '{NEW_NAME}'"),)
    assert any("general.name" in line for line in p.lines())


@pytest.mark.parametrize("other", ["data", "tensors", "key", "same"])
def test_anything_but_descriptive_keys_differing_is_refused(tmp_path, other):
    old, _new = _pair(tmp_path)
    if other == "data":
        bad = write_gguf(tmp_path / "x.gguf", kvs(), data=bytes(range(256)) * 2 + bytes(256))
        match = "data regions differ"
    elif other == "tensors":
        raw = bytearray(old.read_bytes())
        i = raw.index(b"output_norm.weight") + len("output_norm.weight") + 4
        raw[i:i + 8] = struct.pack("<Q", 32)               # another shape, the same bytes after
        bad = tmp_path / "x.gguf"
        bad.write_bytes(bytes(raw))
        match = "tensor infos differ"
    elif other == "key":
        k = kvs()
        k[5] = _kv("llama.embedding_length", UINT32, struct.pack("<I", 1024))
        bad = write_gguf(tmp_path / "x.gguf", k)
        match = "llama.embedding_length"
    else:
        bad = tmp_path / "x.gguf"
        bad.write_bytes(old.read_bytes())
        match = "byte for byte"
    with pytest.raises(reweigh.ReweighRefused, match=match):
        reweigh.prove(old, bad)


# ---- a held family: gb on the old weights, her truncated sister ------------------------

def _bundle(state: Path, codex, weights: str, key, *, n: str, uid: str) -> tuple[str, Path]:
    """One bundle of `codex` signed by `key`, filed where 09 §9.7 files it."""
    from app.hold import envelope as env
    dim = codex.space.dim
    rng = np.random.default_rng(int(n))
    header = {"version": 2, "collection": codex.collection_id, "space_id": codex.space_id,
              "snapshot_id": "2026-09", "shard": f"lang=en/{n}", "uids": [uid], "dim": dim, "dtype": "f16",
              "producer_pubkey": env.key_text(key.verify_key), "encoder_engine": "sha256:" + "5a" * 32,
              "encoder_weights": weights, "created_at": 1756713600, "digest_alg": "sha256", "sig_alg": "ed25519",
              "challenge": {"set": codex.space.calibration.set, "n": 16}}
    tmp = state / "bundles" / f"tmp-{n}"
    bid = vec.write(tmp, header=header,
                    challenge_rows=[(bd.challenge_id(i), rng.standard_normal(dim).tolist()) for i in range(16)],
                    chunk_rows=[(f"{uid}:0:1", rng.standard_normal(dim).tolist())],
                    possession={uid: "a" * 32}, key=key)
    d = state / "bundles" / codex.space_segment / "lang=en" / n / bid.split(":", 1)[1]
    d.parent.mkdir(parents=True, exist_ok=True)
    tmp.rename(d)
    return bid, d


@pytest.fixture
def nemo(isolated_config, tmp_path, corpus_dir, signer, monkeypatch):  # noqa: F811
    """gb on the old weights (no query encoder, Nemotron's shape): two
    snapshots attested, its vectors and their pin, RAGE settings, its own
    bundle and another producer's with their coverage rows, a CPU reference
    of the old weights; `half`, her truncated sister."""
    from app.hold import check as chk, rage_settings, records as rec
    from app.share import coverage as cov
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path / "louise"))
    old_file, new_file = _pair(tmp_path / "models")
    was = _sha(old_file)
    space = {**SPACE, "encoder": {**SPACE["encoder"], "weights": was, "label": "Nemo 3"},
             "query": {"encoder": None, "instruction": None}}
    root = tmp_path / "collections"
    old = col.create_from_recipe(root, "gutenberg", recipe(layers=LAYERS, space=space), platform_image=PLATFORM,
                                 embed=fake_embed, embed_query=fake_query_embed, name=NAME, key=KEY, now=NOW)
    rec.build(root, NAME, corpus_dir=corpus_dir, records_per_shard=2, log=quiet)
    rec.write_validation(root, NAME)
    first = sn.create(root, NAME, snapshot_id="2026-08", log=quiet)
    snap = sn.create(root, NAME, snapshot_id="2026-09", log=quiet)
    _embed_as_cut(root, old)
    (root / f"{NAME}.toml").write_text(f'codex = "{old.collection_id}"\nembed = "all"\n', encoding="utf-8")
    for s in (first, snap):
        chk.attest_landed(root, NAME, old, s, [x.path for x in s.shards], key=KEY, platform_image=PLATFORM)
    card = rage_settings.Card(driver="xe", vendor_id="8086", device_id="e223")
    rage_settings.record(col.shard_dir_of(root, NAME), KEY, collection_id=old.collection_id, space_id=old.space_id,
                         new=rage_settings.entry(card, engine_id="sha256:" + "12" * 32, batch=8, time=NOW), time=NOW)
    state = root / NAME / "state"
    con = sqlite3.connect(state / "manifest.sqlite")
    uid = con.execute("SELECT uid FROM documents ORDER BY rowid LIMIT 1").fetchone()[0]
    con.close()
    own, own_dir = _bundle(state, old, was, KEY, n="00001", uid=uid)
    theirs, their_dir = _bundle(state, old, was, OTHER, n="00002", uid=uid)
    con = sqlite3.connect(state / "manifest.sqlite")
    for bid, n, who in ((own, "00001", KEY), (theirs, "00002", OTHER)):
        cov.record(con, bundle_id=bid, shard=cov.shard_id(old, f"lang=en/{n}"), producer=str(who.verify_key),
                   uids=[uid], chunks=1, tiers={}, source="local", accepted_at=None)
    con.commit()
    con.close()
    from app.hold import cpu_reference as files
    from app.rage import reference as ref
    store = files.node_directory(ref.key(old, "document", was))
    (store / "run-a.json").write_text('{"vectors": "the old weights\' CPU answers"}', encoding="utf-8")
    (store / "key.json").write_text('{"key": "the old"}', encoding="utf-8")
    half = col.derive(root, old.collection_id, truncate=KEEP, key=KEY, now=NOW, name=HALF)
    return {"root": root, "old": old, "half": half, "was": was, "old_file": old_file, "new_file": new_file,
            "own": (own, own_dir), "theirs": (theirs, their_dir), "uid": uid}


def _refit_weights(f, *extra) -> int:
    return louise.main(["hold", "collection", "refit-weights", "--root", str(f["root"]), "--was",
                        str(f["old_file"]), "--weights", str(f["new_file"]), *extra])


def _rows_naming(path: Path, h: str) -> bool:
    """A SQLite file names `h` when a ROW does: a deleted cell's bytes stay in
    its page's free space until the page is reused (SQLite's own format), and
    nothing reads them."""
    import sqlite3
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            cols = [r[1] for r in con.execute(f"PRAGMA table_info('{t}')")]
            for c in cols:
                if con.execute(f"SELECT 1 FROM '{t}' WHERE CAST(\"{c}\" AS TEXT) LIKE ? LIMIT 1",
                               (f"%{h}%",)).fetchone():
                    return True
        return False
    finally:
        con.close()


def _left(root: Path, name: str, needle: str) -> list[str]:
    """Every file of `name` naming `needle` — read here byte for byte, a
    SQLite file row by row; what was set aside excepted."""
    h = needle.split(":", 1)[1]
    out = []
    for p in sorted((root / name).rglob("*")):
        rel = str(p.relative_to(root))
        if not p.is_file() or "/.replaced/" in f"/{rel}" or "/.discarded/" in f"/{rel}":
            continue
        if p.suffix == ".sqlite":
            named = _rows_naming(p, h)
        else:
            named = h.encode() in p.read_bytes()
        if named:
            out.append(rel)
    return out


def test_the_dry_run_names_the_family_in_order_and_writes_nothing(nemo, capsys):
    from tests.hold.test_refit_offline import _tree  # noqa: F401
    root = nemo["root"]
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"}
    assert _refit_weights(nemo, "--dry-run") == 0, capsys.readouterr()
    out = capsys.readouterr().out
    assert f"order       {NAME}, {HALF}" in out
    assert "general.name: STRING 'Nemotron 3 Embed 1B' → STRING 'Nemotron 3.5.1 Embed 1B'" in out
    assert "bundles   1 of this node re-keyed in place" in out and "another producer's" in out
    after = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"}
    assert after == before


def test_the_family_adopts_the_new_weights_in_place(nemo, capsys):
    root, old, half, was = nemo["root"], nemo["old"], nemo["half"], nemo["was"]
    now = _sha(nemo["new_file"])
    own, own_dir = nemo["own"]
    parquet = (own_dir / bd.VECTORS).read_bytes()
    old_snaps = {s: (root / NAME / "shard" / "snapshots" / f"{s}.json").read_bytes() for s in ("2026-08", "2026-09")}
    assert _refit_weights(nemo, "--label", "Nemo 3.5.1") == 0, capsys.readouterr()
    _, new = col.resolve(root, NAME)
    _, hnew = col.resolve(root, HALF)
    # the Codexes: the weights and the label, the ids following; nothing else
    assert new.space.encoder.weights == now and new.space.encoder.label == "Nemo 3.5.1"
    assert new.collection_id != old.collection_id and new.space_id != old.space_id
    assert hnew.derived_from == new.collection_id and hnew.derivation.from_ == new.space_id
    assert hnew.space.encoder.weights == now and hnew.space.dim == KEEP
    # nothing anywhere names the old ids or weights (but what was set aside)
    for name in (NAME, HALF):
        for needle in (old.collection_id, old.space_id, half.collection_id, half.space_id, was):
            assert _left(root, name, needle) == [], (name, needle)
    assert (root / f"{NAME}.toml").read_text().count(new.collection_id) == 1
    # the snapshots: the chain kept, each delta byte for byte, each signed
    shard = col.shard_dir_of(root, NAME)
    a, b = (sn.load(shard / "snapshots" / f"{s}.json") for s in ("2026-08", "2026-09"))
    assert a.collection_id == b.collection_id == new.collection_id and b.previous == a.hash
    for s in ("2026-08", "2026-09"):
        got = (shard / "snapshots" / f"{s}.json").read_bytes()
        span_old, span_new = reweigh._delta_span(old_snaps[s]), reweigh._delta_span(got)
        assert old_snaps[s][slice(*span_old)] == got[slice(*span_new)], "the delta, byte for byte"
        assert (shard / "snapshots" / f"{s}.sig.json").is_file()
    # the calibration member names the new weights; its statement the new space
    from app.hold import envelope as env
    member, sig = shard_mod.calibration_paths(new.space.calibration.set)
    meta = reweigh._member_header((shard / member).read_bytes())["__metadata__"]
    assert meta["encoder_weights"] == now
    body = env.verify(env.CALIBRATION, json.loads((shard / sig).read_bytes()))
    assert body["space_id"] == new.space_id and body["encoder_weights"] == now
    # the own bundle: re-keyed in place, its vectors renamed (the same bytes), verifying
    state = root / NAME / "state"
    heads = sorted(p for p in (state / "bundles").rglob(bd.HEADER) if f"/{rf.ASIDE}/" not in str(p))
    assert len(heads) == 1
    d = heads[0].parent
    header, _rows, _poss, bid = vec.read(d)
    assert header["collection"] == new.collection_id and header["space_id"] == new.space_id
    assert header["encoder_weights"] == now and bid.split(":", 1)[1] == d.name and bid != own
    assert d.parts[-4] == new.space_segment
    assert (d / bd.VECTORS).read_bytes() == parquet
    con = sqlite3.connect(state / "manifest.sqlite")
    rows = con.execute("SELECT bundle_id, shard FROM coverage").fetchall()
    pin = con.execute("SELECT space_id FROM space WHERE id=1").fetchone()[0]
    con.close()
    from app.share import coverage as cov
    assert rows == [(bid, cov.shard_id(new, "lang=en/00001"))], "the own row follows; the other's goes"
    assert pin == new.space_id
    aside = state / "bundles" / rf.ASIDE / old.collection_id.split(":", 1)[1]
    assert (aside / nemo["theirs"][1].relative_to(state / "bundles")).is_dir()
    # the CPU reference: copied, never linked, the store's key its own
    from app.hold import cpu_reference as files
    from app.rage import reference as ref
    src = files.node_directory(ref.key(old, "document", was), make=False)
    dst = files.node_directory(ref.key(new, "document", now), make=False)
    assert (dst / "run-a.json").read_bytes() == (src / "run-a.json").read_bytes()
    assert (dst / "run-a.json").stat().st_ino != (src / "run-a.json").stat().st_ino
    assert (dst / "run-a.json").stat().st_nlink == 1
    # done: no marker left, the worker serves both
    for name in (NAME, HALF):
        assert rf.boot_refusal(root / name / "state") is None
        assert not (root / name / "state" / reweigh.MARKER).exists()
    assert reweigh.find_marker(root) is None
    # a second run finds nothing to refit
    assert _refit_weights(nemo, "--label", "Nemo 3.5.1") == 2


def test_what_the_users_tab_hides_stays_hidden_under_the_new_weights(nemo, capsys):
    """Every member's id changes with the weights, and the users tab hides by
    id (07 §7.4). The weights refit of 2026-12-14 re-keyed platform.toml's
    list and not users.toml's: a collection hidden from a reader was shown to
    them under its new id."""
    import types

    from app.ask import auth, users
    from app.engines import collections as collections_mod
    root, old, half = nemo["root"], nemo["old"], nemo["half"]
    bea = auth.Viewer("bea", "user")
    users.add("bea")
    users.set_profile("bea", hide_collections=[half.collection_id])
    users.set_guest(hide_collections=[old.collection_id, half.collection_id])
    before = users.path().read_bytes()
    assert _refit_weights(nemo, "--dry-run") == 0, capsys.readouterr()
    assert "users       the hide lists of [guest], bea name the new ids" in capsys.readouterr().out
    assert users.path().read_bytes() == before, "a dry run writes nothing"
    assert _refit_weights(nemo) == 0, capsys.readouterr()
    _, new = col.resolve(root, NAME)
    _, hnew = col.resolve(root, HALF)
    users._cache = None
    assert users.hidden_ids(bea) == {hnew.collection_id}
    assert users.hidden_ids(auth.GUEST) == {new.collection_id, hnew.collection_id}
    assert collections_mod.hidden_from(bea, types.SimpleNamespace(codex=hnew, hidden=False))
    assert not collections_mod.hidden_from(bea, types.SimpleNamespace(codex=new, hidden=False)), "hers alone"


def test_a_users_file_that_does_not_read_refuses_the_weights_refit_before_anything(nemo, capsys):
    from app.ask import users
    root = nemo["root"]
    users.path().parent.mkdir(parents=True, exist_ok=True)
    users.path().write_text("[guest\nhide_collections = [", encoding="utf-8")
    users._cache = None
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"}
    assert _refit_weights(nemo) == 2
    assert "users.toml does not read" in capsys.readouterr().err
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"} == before


def test_a_crash_after_any_step_is_finished_by_a_rerun(nemo, monkeypatch, capsys):
    root, old = nemo["root"], nemo["old"]
    calls = {"n": 0}
    real = reweigh.rekey_bundles

    def dies(*a, **k):
        calls["n"] += 1
        raise KeyboardInterrupt("killed mid-run")
    monkeypatch.setattr(reweigh, "rekey_bundles", dies)
    with pytest.raises(KeyboardInterrupt):
        reweigh.run(root, nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, log=quiet)
    assert reweigh.find_marker(root) is not None
    assert "weights refit is under way" in rf.boot_refusal(root / NAME / "state")
    assert "weights refit is under way" in rf.boot_refusal(root / HALF / "state")
    with pytest.raises(CodexError, match="label"):
        reweigh.run(root, nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, label="other", log=quiet)
    monkeypatch.setattr(reweigh, "rekey_bundles", real)
    m = reweigh.run(root, nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, log=quiet)
    assert m["done"] and calls["n"] == 1
    _, new = col.resolve(root, NAME)
    for name in (NAME, HALF):
        assert _left(root, name, old.collection_id) == [] and _left(root, name, nemo["was"]) == []
        assert rf.boot_refusal(root / name / "state") is None
    shard = col.shard_dir_of(root, NAME)
    assert sn.load(shard / "snapshots" / "2026-09.json").collection_id == new.collection_id


def test_a_bundle_move_interrupted_between_its_renames_is_finished(nemo, monkeypatch):
    root = nemo["root"]
    real = reweigh._move
    seen = {"n": 0}

    def half_move(e, base, ta):
        seen["n"] += 1
        stage = (base / e["to"]).with_name(f".{Path(e['to']).name}.rekey")
        stage.mkdir(parents=True, exist_ok=True)
        import os
        os.replace(base / e["from"] / bd.VECTORS, stage / bd.VECTORS)
        raise KeyboardInterrupt("killed between the two renames")
    monkeypatch.setattr(reweigh, "_move", half_move)
    with pytest.raises(KeyboardInterrupt):
        reweigh.run(root, nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, log=quiet)
    monkeypatch.setattr(reweigh, "_move", real)
    reweigh.run(root, nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, log=quiet)
    heads = sorted(p for p in (root / NAME / "state" / "bundles").rglob(bd.HEADER) if f"/{rf.ASIDE}/" not in str(p))
    assert len(heads) == 1
    vec.read(heads[0].parent)                                # whole and verifying


def _two_devices(monkeypatch, far: Path):
    """Everything under `far` on a second device, as /bundles is on the node
    (tank/apps/louise-bundles, while state/ is on ssd3): `rf._device` answers
    so, and `os.replace` refuses across, as the kernel does (EXDEV)."""
    import errno
    import os
    far = Path(os.path.realpath(far))

    def dev_of(p) -> int:
        q = Path(p)
        if os.path.islink(q):                    # a rename moves the link: its folder's device
            q = q.parent
        while not q.exists():
            q = q.parent
        return 2 if Path(os.path.realpath(q)).is_relative_to(far) else 1
    real = os.replace

    def replace(src, dst):
        if dev_of(src) != dev_of(Path(dst).parent):
            raise OSError(errno.EXDEV, "Invalid cross-device link", str(src), None, str(dst))
        return real(src, dst)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(rf, "_device", dev_of)


def _bundles_linked(nemo, tmp_path) -> Path:
    """gb's state/bundles moved to another folder and linked, as the node's
    is (state/bundles -> /bundles/<collection>)."""
    import os
    import shutil
    state = nemo["root"] / NAME / "state"
    far = tmp_path / "bundles-dataset" / NAME
    far.parent.mkdir(parents=True)
    shutil.move(str(state / "bundles"), str(far))
    os.symlink(far, state / "bundles")
    return far


def test_bundles_on_another_dataset_are_re_keyed_and_set_aside_on_it(nemo, tmp_path, monkeypatch, capsys):
    """München, 2026-12-14: the first real refit stopped at EUR-Lex5's first
    bundle — its old header set aside from /bundles (tank) into
    state/.replaced (ssd3), a rename across devices. The set-aside is now
    inside the bundles directory, on its own device."""
    root, old = nemo["root"], nemo["old"]
    far = _bundles_linked(nemo, tmp_path)
    own_dir = far / nemo["own"][1].relative_to(root / NAME / "state" / "bundles")
    parquet = (own_dir / bd.VECTORS).read_bytes()
    _two_devices(monkeypatch, tmp_path / "bundles-dataset")
    assert _refit_weights(nemo, "--dry-run") == 0, capsys.readouterr()
    out = capsys.readouterr().out
    assert f"{NAME}: bundles" in out and "bundles-dataset" in out, "the dry run names the bundles' dataset"
    assert _refit_weights(nemo) == 0, capsys.readouterr()
    _, new = col.resolve(root, NAME)
    heads = sorted(p for p in far.rglob(bd.HEADER) if f"/{rf.ASIDE}/" not in str(p))
    assert len(heads) == 1
    header, _rows, _poss, _bid = vec.read(heads[0].parent)
    assert header["collection"] == new.collection_id
    assert (heads[0].parent / bd.VECTORS).read_bytes() == parquet
    hexo = old.collection_id.split(":", 1)[1]
    kept = far / rf.ASIDE / hexo
    assert (kept / nemo["theirs"][1].relative_to(root / NAME / "state" / "bundles") / bd.HEADER).is_file()
    assert (kept / nemo["own"][1].relative_to(root / NAME / "state" / "bundles") / bd.HEADER).is_file()
    assert not (root / NAME / "state" / rf.ASIDE / hexo / "state" / "bundles").exists()
    assert (root / NAME / "state" / "bundles").is_symlink(), "the link stays the link"


def test_the_refit_stopped_at_a_cross_device_set_aside_is_finished_by_a_rerun(nemo, tmp_path, monkeypatch, capsys):
    """München's node exactly: the first bundle's journal entry written and
    its new directory renamed into place, its old one (header and signature)
    left where it was, empty folders begun at the old set-aside place; the
    rerun with this fix finishes from there, no rollback."""
    root = nemo["root"]
    far = _bundles_linked(nemo, tmp_path)
    _two_devices(monkeypatch, tmp_path / "bundles-dataset")
    real = reweigh.bundles_aside
    old_place = lambda base, folder: base.parent / rf.ASIDE / folder / "state" / "bundles"  # noqa: E731
    monkeypatch.setattr(reweigh, "bundles_aside", old_place)
    monkeypatch.setattr(reweigh, "_cross_device", lambda *a: [])      # the plan the node ran
    with pytest.raises(CodexError, match="different file systems"):
        reweigh.run(root, nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, log=quiet)
    state = root / NAME / "state"
    journal = [json.loads(x) for x in (state / rf.BUNDLE_JOURNAL).read_text().splitlines()]
    assert len(journal) == 1 and (far / journal[0]["to"]).is_dir() and (far / journal[0]["from"]).is_dir()
    assert not (state / rf.ASIDE).exists() or not any((state / rf.ASIDE).rglob("header*")), \
        "refused before any folder was made at the old place"
    monkeypatch.setattr(reweigh, "bundles_aside", real)
    m = reweigh.run(root, nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, log=quiet)
    assert m["done"]
    _, new = col.resolve(root, NAME)
    heads = sorted(p for p in far.rglob(bd.HEADER) if f"/{rf.ASIDE}/" not in str(p))
    assert len(heads) == 1 and vec.read(heads[0].parent)[0]["collection"] == new.collection_id
    assert not (far / journal[0]["from"]).exists()
    assert (far / rf.ASIDE / m["members"][NAME]["aside"] / journal[0]["from"] / bd.HEADER).is_file()


def test_a_bundle_on_another_device_than_its_set_aside_is_refused_by_the_plan(nemo, monkeypatch, capsys):
    state = nemo["root"] / NAME / "state"
    one = nemo["own"][1]
    real = rf._device
    monkeypatch.setattr(rf, "_device", lambda p: 7 if Path(p) == one else real(p))
    assert _refit_weights(nemo, "--dry-run") == 2
    out = capsys.readouterr().out
    assert "1 bundle(s) under state/bundles are on another file system" in out
    assert str(one.relative_to(state / "bundles")) in out


def test_a_resumed_run_checks_the_bundles_before_its_first_move(nemo, monkeypatch):
    """A rerun takes up from the family marker without a plan: the bundles
    step checks them itself."""
    calls = {"n": 0}
    real = reweigh.rekey_bundles

    def dies(*a, **k):
        calls["n"] += 1
        raise KeyboardInterrupt("killed before the bundles")
    monkeypatch.setattr(reweigh, "rekey_bundles", dies)
    with pytest.raises(KeyboardInterrupt):
        reweigh.run(nemo["root"], nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, log=quiet)
    monkeypatch.setattr(reweigh, "rekey_bundles", real)
    one = nemo["own"][1]
    before = sorted(str(p) for p in one.parent.parent.rglob("*"))
    dev = rf._device
    monkeypatch.setattr(rf, "_device", lambda p: 7 if Path(p) == one else dev(p))
    with pytest.raises(reweigh.ReweighRefused, match="on another file system"):
        reweigh.run(nemo["root"], nemo["old_file"], nemo["new_file"], key=KEY, now=NOW, log=quiet)
    assert sorted(str(p) for p in one.parent.parent.rglob("*")) == before, "nothing moved"


def test_a_set_aside_across_devices_is_refused_before_any_folder_is_made(tmp_path, monkeypatch):
    src = tmp_path / "far" / "b"
    src.mkdir(parents=True)
    dst = tmp_path / "near" / ".replaced" / "x" / "b"
    _two_devices(monkeypatch, tmp_path / "far")
    with pytest.raises(CodexError, match="different file systems"):
        rf._aside(src, dst)
    assert src.is_dir() and not (tmp_path / "near").exists()


@pytest.mark.own_refs("third/*")       # the bundles a link puts where the plan refuses to go
def test_a_bundle_the_walk_cannot_reach_is_refused_by_the_plan(nemo, tmp_path, monkeypatch, capsys):
    """A space directory linked to yet another dataset: its bundles are
    below a link the walk does not follow, and their vectors' rename into
    the new space's directory could not happen; refused before any write."""
    import os
    import shutil
    state = nemo["root"] / NAME / "state"
    seg = nemo["own"][1].relative_to(state / "bundles").parts[0]
    elsewhere = tmp_path / "third" / seg
    elsewhere.parent.mkdir()
    shutil.move(str(state / "bundles" / seg), str(elsewhere))
    os.symlink(elsewhere, state / "bundles" / seg)
    _two_devices(monkeypatch, tmp_path / "third")
    before = {str(p): p.read_bytes() for p in nemo["root"].rglob("*") if p.is_file() and p.name != "lock"}
    assert _refit_weights(nemo, "--dry-run") == 2
    assert "link(s) inside state/bundles (first: " in capsys.readouterr().out
    assert _refit_weights(nemo) == 2
    after = {str(p): p.read_bytes() for p in nemo["root"].rglob("*") if p.is_file() and p.name != "lock"}
    assert after == before


def test_without_the_node_key_it_is_refused_before_anything(nemo, monkeypatch, capsys):
    from app.bundles import keys as node_keys

    def no_key(*a, **k):
        raise FileNotFoundError("NODE_KEY_PATH")
    monkeypatch.setattr(node_keys, "load_signing_key", no_key)
    root = nemo["root"]
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"}
    assert _refit_weights(nemo) == 2
    assert "no node key here" in capsys.readouterr().err
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"} == before


def test_a_codex_change_beyond_the_weights_is_refused():
    old_w, new_w = "sha256:" + "aa" * 32, "sha256:" + "bb" * 32
    d = {"space": {"encoder": {"weights": old_w}, "title": old_w}}
    nd = reweigh._swap(d, {old_w: new_w})
    assert reweigh._changed_paths(d, nd) == ["space.encoder.weights", "space.title"]
    assert "space.title" not in reweigh.ALLOWED
    assert reweigh._swap({"x": "prefix " + old_w}, {old_w: new_w}) == {"x": "prefix " + old_w}, \
        "a value equal to one, never a part of one"


def test_a_non_canonical_snapshot_is_spliced_through_its_parse(tmp_path):
    src = tmp_path / "a.json"
    src.write_text(json.dumps({"collection_id": "x", "delta": {"k": 1}, "files": {}}, indent=1))
    dst = tmp_path / "b.json"
    reweigh.splice(src, dst, lambda d: {**d, "collection_id": "y"})
    assert json.loads(dst.read_bytes()) == {"collection_id": "y", "delta": {"k": 1}, "files": {}}
    assert dst.read_bytes() == cx.canonical_json({"collection_id": "y", "delta": {"k": 1}, "files": {}})


# ---- what München's dry run of 2026-12-14 refused (260 lines, six kinds) -----------------

def _seed_the_node_kinds(f) -> dict[str, Path]:
    """Each kind the node held, in gb: files naming only the old weights and
    space (a run's gate statement, the scheduled check, the seeder's served
    statement, a reference kept before the store), a discarded snapshot of
    the old id, an update at `old-run`, and a SHARD statement carried from
    another space of the same weights."""
    from app.hold import envelope as env, update_state
    root, old, was = f["root"], f["old"], f["was"]
    state = root / NAME / "state"
    set16 = old.space.calibration.set.split(":", 1)[-1][:16]
    files = {
        "gate": state / "calibration" / f"document-{'ab' * 8}.json",
        "check": state / "calibration.json",
        "served": state / "share" / "2026-09" / f"calibration-{set16}" / "calibration" / f"{set16}.sig.json",
        "legacy": state / "cpu-reference" / "document" / f"{'dd' * 32}.json",
        "discarded": col.shard_dir_of(root, NAME) / ".discarded" / "2026-07" / "snapshots" / "2026-07.json",
    }
    for k, path in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"weights": was, "space_id": old.space_id} if k != "discarded" else \
            {"collection_id": old.collection_id, "snapshot_id": "2026-07"}
        path.write_text(json.dumps(body), encoding="utf-8")
    update_state.write(root, NAME, {"collection_id": old.collection_id, "period": "2026-09", "run": "20260901",
                                    "from": {"snapshot": "2026-08", "run": "20260801"}, "step": "old-run",
                                    "moved": True, "scan": None, "steps": {}, "failure": None, "paused": False})
    shard = col.shard_dir_of(root, NAME)
    sig = shard / shard_mod.calibration_paths(old.space.calibration.set)[1]
    body = env.verify(env.CALIBRATION, json.loads(sig.read_bytes()))
    sig.write_text(json.dumps(env.sign(env.CALIBRATION, {**body, "space_id": "sha256:" + "8d" * 32}, KEY)),
                   encoding="utf-8")
    return files


def test_what_names_only_the_old_weights_is_set_aside_and_a_carried_statement_signed_again(nemo, capsys):
    from app.hold import envelope as env, update_state
    root, old = nemo["root"], nemo["old"]
    files = _seed_the_node_kinds(nemo)
    discarded = files["discarded"].read_bytes()
    assert _refit_weights(nemo, "--dry-run") == 0, capsys.readouterr()
    out = capsys.readouterr().out
    assert "REFUSED" not in out
    assert "re-pointed to the new id; the weights change nothing" in out
    assert "a CPU reference kept under the collection's state before the node's store" in out
    assert _refit_weights(nemo) == 0, capsys.readouterr()
    _, new = col.resolve(root, NAME)
    aside = root / NAME / "state" / rf.ASIDE / old.collection_id.split(":", 1)[1]
    for k in ("gate", "check", "served", "legacy"):
        rel = files[k].relative_to(root / NAME)
        assert not files[k].exists() and (aside / rel).is_file(), k
    assert files["discarded"].read_bytes() == discarded, "a discarded snapshot stays as it was discarded"
    mk = update_state.read(root, NAME)
    assert mk["collection_id"] == new.collection_id and mk["step"] == "old-run"
    shard = col.shard_dir_of(root, NAME)
    body = env.verify(env.CALIBRATION, json.loads(
        (shard / shard_mod.calibration_paths(new.space.calibration.set)[1]).read_bytes()))
    assert body["space_id"] == new.space_id and body["encoder_weights"] == _sha(nemo["new_file"])
    for needle in (old.collection_id, old.space_id, nemo["was"]):
        assert _left(root, NAME, needle) == [], needle


@pytest.mark.own_files("state/something.json")
@pytest.mark.parametrize("kind", ["update-fetch", "statement-vectors", "unknown-file", "pin-half-done",
                                  "rename-half-done", "refit-half-done", "target-refit-half-done"])
def test_what_the_weights_refit_cannot_answer_for_is_still_refused(nemo, capsys, kind):
    from app.hold import envelope as env, update_state
    root, old = nemo["root"], nemo["old"]
    if kind == "update-fetch":
        update_state.write(root, NAME, {"collection_id": old.collection_id, "period": "2026-10", "run": "20261001",
                                        "from": {"snapshot": "2026-09", "run": "20260901"}, "step": "fetch",
                                        "moved": False, "scan": None, "steps": {}, "failure": None,
                                        "paused": False})
        why = "update of the old Codex is under way"
    elif kind == "statement-vectors":
        sig = col.shard_dir_of(root, NAME) / shard_mod.calibration_paths(old.space.calibration.set)[1]
        body = env.verify(env.CALIBRATION, json.loads(sig.read_bytes()))
        sig.write_text(json.dumps(env.sign(env.CALIBRATION, {**body, "vectors": "sha256:" + "0f" * 32}, KEY)),
                       encoding="utf-8")
        why = "not the member the Codex pins"
    elif kind == "pin-half-done":       # another change left half done (`change.under_way`)
        from app.hold import pin_run
        (root / NAME / "state" / pin_run.MARKER).write_text(
            json.dumps({"step": "codex", "from": "sha256:" + "ab" * 32, "to": old.collection_id}), encoding="utf-8")
        why = "a pinned run is under way"
    elif kind == "rename-half-done":
        from app.hold import rename
        (root / NAME / "state" / rename.MARKER).write_text(json.dumps({"from": "before", "to": NAME}),
                                                           encoding="utf-8")
        why = "a rename is under way"
    elif kind == "refit-half-done":
        (root / NAME / "state" / rf.MARKER).write_text(json.dumps({"to": "sha256:" + "ab" * 32, "steps": {}}),
                                                       encoding="utf-8")
        why = "a refit is under way"
    elif kind == "target-refit-half-done":     # another collection's refit: nobody's to resume from here
        (root / NAME / "state" / rf.TARGET_MARKER).write_text("{}", encoding="utf-8")
        why = "the refit of the collection it annotates is under way"
    else:
        (root / NAME / "state" / "something.json").write_text(json.dumps({"w": nemo["was"]}), encoding="utf-8")
        why = "does not know what to do with it"
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"}
    assert _refit_weights(nemo, "--dry-run") == 2
    assert why in capsys.readouterr().out
    assert _refit_weights(nemo) == 2
    assert why in capsys.readouterr().err
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"} == before


def test_a_change_left_half_done_on_an_annotations_collection_it_re_keys_refuses_the_weights_refit(nemo, capsys):
    """The weights refit re-keys the annotations collections naming a member
    and gives each a new id of its own: a change of ITS own left half done
    refuses in the plan, the dry run too (`change.under_way`,
    whole); with none, it is re-keyed as ever."""
    from app.hold import annotations as ann, pin_run
    from tests.hold.test_annotations import a_claim, claims_file
    root, old = nemo["root"], nemo["old"]
    con = sqlite3.connect(root / NAME / "state" / "manifest.sqlite")
    uids = [r[0] for r in con.execute("SELECT uid FROM documents ORDER BY uid LIMIT 2")]
    con.close()
    ed, _ = ann.create(root, "gb-editions", target_ref=NAME, from_snapshot="2026-09",
                       claims=claims_file(a_claim(uids[0], uids[1], subject_lang="en")), platform_image=PLATFORM,
                       snapshot_id="2026-09", key=KEY, now=NOW, nonce="0f" * 16, log=lambda m: None)
    journal = root / "gb-editions" / "state" / pin_run.MARKER
    journal.write_text(json.dumps({"step": "codex", "from": "sha256:" + "ab" * 32, "to": ed.collection_id}),
                       encoding="utf-8")
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"}
    why = f"gb-editions, which annotates {NAME}: a pinned run is under way"
    assert _refit_weights(nemo, "--dry-run") == 2
    assert why in capsys.readouterr().out
    assert _refit_weights(nemo) == 2
    assert why in capsys.readouterr().err
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != "lock"} == before
    journal.unlink()
    assert _refit_weights(nemo) == 0
    _, new = col.resolve(root, NAME)
    _, ed_now = col.resolve(root, "gb-editions")
    assert new.collection_id != old.collection_id and ed_now.collection_id != ed.collection_id
    assert [t.collection_id for t in cx.targets_of(ed_now)] == [new.collection_id]
