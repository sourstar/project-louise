"""A corpus is deleted only with its own flag (the operator, 2026-12-02,
"A"): `hold collection forget` keeps the collection's origin folder — the
Met's /corpora/met, days of fetching at its pace — unless `--with-corpus`,
and names it with its size; one inside the collection is refused without it;
and a corpus another collection reads is kept either way."""
from __future__ import annotations

import os

import pytest

from app.hold import forget as forget_mod
from app.hold.codex import CodexError


@pytest.fixture
def node(tmp_path, monkeypatch):
    root, origins, shards = tmp_path / "collections", tmp_path / "corpora", tmp_path / "shards"
    monkeypatch.setenv("ORIGINS_ROOT", str(origins))
    monkeypatch.setenv("SHARDS_ROOT", str(shards))
    for d in (root / "met", origins / "met" / "objects", shards / "met" / "parts"):
        d.mkdir(parents=True)
    (origins / "met" / "MetObjects.csv").write_bytes(b"x" * 3000)
    (origins / "met" / "objects" / "1.json").write_bytes(b"{}")
    (root / "met" / "origin").symlink_to(origins / "met", target_is_directory=True)
    (root / "met" / "shard").symlink_to(shards / "met", target_is_directory=True)
    (root / "met.toml").write_text('codex = "sha256:00"\n', encoding="utf-8")
    return root, origins, shards


@pytest.mark.own_files("shard/parts/")
def test_the_dry_run_keeps_the_corpus_and_names_its_size(node):
    root, origins, shards = node
    plan = forget_mod.forget(root, "met", dry_run=True)
    assert str(origins / "met") not in plan["would_remove"] and str(origins / "met") in plan["kept"]
    assert str(shards / "met") in plan["would_remove"], "the SHARD is the copy, and goes"
    (kept,) = plan["corpus_kept"]
    assert kept["path"] == str(origins / "met") and kept["bytes"] == 3002 and kept["bytes_complete"]
    assert "--with-corpus" in kept["says"]


def test_the_forget_keeps_the_corpus_and_removes_the_rest(node):
    root, origins, shards = node
    out = forget_mod.forget(root, "met")
    assert (origins / "met" / "MetObjects.csv").is_file(), "days of fetching, kept"
    assert not (root / "met").exists() and not (shards / "met").exists()
    assert out["corpus_kept"][0]["path"] == str(origins / "met")


def test_with_its_flag_the_corpus_goes_too(node):
    root, origins, _ = node
    assert str(origins / "met") in forget_mod.forget(root, "met", dry_run=True, with_corpus=True)["would_remove"]
    forget_mod.forget(root, "met", with_corpus=True)
    assert not (origins / "met").exists()


def test_a_corpus_another_collection_reads_is_kept_even_with_the_flag(node):
    root, origins, _ = node
    (root / "met.next").mkdir()
    (root / "met.next" / "origin").symlink_to(origins / "met", target_is_directory=True)
    plan = forget_mod.forget(root, "met", dry_run=True, with_corpus=True)
    assert str(origins / "met") not in plan["would_remove"] and "corpus_kept" not in plan
    forget_mod.forget(root, "met", with_corpus=True)
    assert (origins / "met" / "MetObjects.csv").is_file()


def test_a_corpus_inside_the_collection_is_refused_without_the_flag(tmp_path, monkeypatch):
    root = tmp_path / "collections"
    (root / "c" / "origin").mkdir(parents=True)
    (root / "c" / "origin" / "a.txt").write_bytes(b"y" * 10)
    with pytest.raises(CodexError, match="--with-corpus"):
        forget_mod.forget(root, "c", dry_run=True)
    with pytest.raises(CodexError, match="Nothing was removed"):
        forget_mod.forget(root, "c")
    assert (root / "c" / "origin" / "a.txt").is_file()
    forget_mod.forget(root, "c", with_corpus=True)
    assert not (root / "c").exists()


def test_a_size_too_long_to_count_says_at_least(tmp_path):
    d = tmp_path / "big"
    d.mkdir()
    for i in range(5):
        (d / f"{i}").write_bytes(b"z" * 10)
    assert forget_mod.corpus_size(d) == (50, True)
    n, whole = forget_mod.corpus_size(d, budget_s=-1.0)
    assert not whole and n <= 50


def test_the_cli_and_the_worker_pass_the_flag(monkeypatch, tmp_path):
    from app.node import jobs, worker
    from app.surfaces import louise
    from app.node import node_create
    seen = []
    monkeypatch.setattr(forget_mod, "forget", lambda root, name, **kw: seen.append(kw) or {"collection": name})
    a = louise.build_parser().parse_args(["hold", "collection", "forget", "met", "--dry-run", "--with-corpus"])
    assert a.with_corpus is True
    assert louise.build_parser().parse_args(["hold", "collection", "forget", "met", "--dry-run"]).with_corpus is False
    monkeypatch.setattr(node_create, "_default_root", lambda: tmp_path)
    monkeypatch.setattr(worker, "retire_collection", lambda name: None)
    jobs._deposit({"op": "forget", "collection": "met", "kinds": [], "with_corpus": True})
    jobs._deposit({"op": "forget", "collection": "met", "kinds": []})
    assert [kw["with_corpus"] for kw in seen] == [True, False], "the worker's job passes it, off by default"


def test_the_re_creations_swap_prints_the_flag_where_the_corpus_lies_inside(tmp_path):
    """Case F's swap shows the predecessor's forget for the operator's yes: a
    corpus inside it, nobody else reading it, makes that command carry
    --with-corpus (an annotations collection's claims, its successor holding
    its own)."""
    from app.hold import recreate
    root = tmp_path / "collections"
    (root / "ann" / "origin").mkdir(parents=True)
    (root / "ann" / "origin" / "claims.jsonl").write_bytes(b"{}\n")
    plan = recreate.forget_plan(root, "ann")
    assert plan["with_corpus"] is True and str(root / "ann") in plan["would_remove"]
    (root / "ann.next").mkdir()
    (root / "ann.next" / "origin").symlink_to(root / "ann" / "origin", target_is_directory=True)
    from app.hold import deposit
    held = deposit.held_file(root, "ann.next")
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_text('codex = "sha256:00"\n', encoding="utf-8")
    assert recreate.forget_plan(root, "ann")["with_corpus"] is False, "handed over to its reader: no flag"


# ---- a fetch still running refuses the forget (München, 2026-12-02: met's
# fetch went on after its forget and made <root>/met/origin again) ---------

def _holding(lock):
    """Another process holding the collection's acquire.lock, as a fetch does."""
    import subprocess
    import sys
    import time
    p = subprocess.Popen([sys.executable, "-c",
                          "import fcntl, os, sys, time\n"
                          f"fd = os.open({str(lock)!r}, os.O_RDWR | os.O_CREAT, 0o644)\n"
                          "fcntl.flock(fd, fcntl.LOCK_EX)\n"
                          "print('held', flush=True)\n"
                          "time.sleep(60)\n"], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    time.sleep(0.05)
    return p


@pytest.mark.own_files("shard/parts/")
def test_a_fetch_running_elsewhere_refuses_the_forget_and_the_dry_run(node):
    root, origins, shards = node
    state = root / "met" / "state"
    state.mkdir()
    (state / "manifest.sqlite").write_bytes(b"")
    p = _holding(state / "acquire.lock")
    try:
        for dry in (True, False):
            with pytest.raises(CodexError, match=r"forget met: a fetch for it is running .*Nothing was removed"):
                forget_mod.forget(root, "met", dry_run=dry)
        assert (root / "met").is_dir() and (shards / "met").is_dir(), "nothing removed"
    finally:
        p.kill()
        p.wait()
    assert forget_mod.forget(root, "met", dry_run=True)["dry_run"], "the fetch ended: the forget goes on"


@pytest.mark.own_files("shard/parts/")
def test_the_workers_own_fetch_does_not_refuse_its_forget(node, monkeypatch):
    """The worker's own fetch is stopped by `retire`: a lock this process holds is not another's."""
    from app.acquire import claim as claim_mod
    root, _, _ = node
    state = root / "met" / "state"
    state.mkdir()
    (state / "manifest.sqlite").write_bytes(b"")
    monkeypatch.setitem(claim_mod._held_fds, str(state / "acquire.lock"), (-1, None))
    assert claim_mod.held_elsewhere(state / "manifest.sqlite") is None
    assert forget_mod.forget(root, "met", dry_run=True)["dry_run"]


@pytest.mark.own_files("shard/parts/")
def test_a_real_manifest_s_claim_is_read_by_name_not_crashed_on(node, monkeypatch):
    """The node, 2026-12-07: `forget gutenberg --dry-run` crashed in
    `held_elsewhere` (a plain connection; `get_control` reads `row["value"]`).
    An empty file never reached the read; a manifest with its control row does."""
    import json
    import sqlite3
    import time
    from app.acquire import claim as claim_mod
    root, _, _ = node
    state = root / "met" / "state"
    state.mkdir()
    man = state / "manifest.sqlite"
    con = sqlite3.connect(man)
    con.execute("CREATE TABLE control(key TEXT PRIMARY KEY, value TEXT)")
    other = {"pid": 4242, "holder": "another-container pid 4242", "ts": time.time(), "source_id": "met",
             "boot": claim_mod.boot_id(), "up": claim_mod.uptime()}
    con.execute("INSERT INTO control VALUES(?, ?)", (claim_mod.CLAIM_KEY, json.dumps(other)))
    con.commit()
    con.close()
    assert claim_mod.held_elsewhere(man) == "another-container pid 4242", "a live claim of another process"
    con = sqlite3.connect(man)
    con.execute("UPDATE control SET value=? WHERE key=?",
                (json.dumps({**other, "ts": 0, "up": 0, "boot": "an earlier boot"}), claim_mod.CLAIM_KEY))
    con.commit()
    con.close()
    assert claim_mod.held_elsewhere(man) is None, "a stale claim refuses nothing"
