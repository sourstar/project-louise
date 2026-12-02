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
    from app import jobs, louise, worker
    seen = []
    monkeypatch.setattr(forget_mod, "forget", lambda root, name, **kw: seen.append(kw) or {"collection": name})
    a = louise.build_parser().parse_args(["hold", "collection", "forget", "met", "--dry-run", "--with-corpus"])
    assert a.with_corpus is True
    assert louise.build_parser().parse_args(["hold", "collection", "forget", "met", "--dry-run"]).with_corpus is False
    monkeypatch.setattr(louise, "_default_root", lambda: tmp_path)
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
