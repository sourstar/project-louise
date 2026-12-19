"""A sister in a new space keeps the archive entries her layers read (02 §2.7,
amended 2026-12-18, the operator's choice A: "Give wikipedia-nemo the archive
credit back").

wikipedia-nemo was derived with `--encoder-from wikidata`: derive dropped
wikipedia's `upstash-wikipedia-2024-06` credit (the archive entries followed
the space), so her `archive:` layer rule matched nothing and the archive-read
articles fell to her CDC layer — while her parts carried wikipedia's VERBATIM
chunks_root (the scheduled check: 7 parts FAIL). The entry decides her cut
(06 §6.3) and credits whose text her records are (06 §6.4), so she keeps it;
its vectors are her sister's space's, so her collection file states
`genesis_archive = ""` and she imports none. A sister already held is given
the entry back in place: `hold collection refit --archive-credits-of`."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tomllib
from pathlib import Path

import pytest

from app.engines import collection_file, collections as collections_mod
from app.format import layers as layers_mod
from app.surfaces import louise
from app.hold import held_file
from app.hold import codex as cx, collection as col, refit as refit_mod, template as tpl
from app.hold.codex import Chunker, Credit, Layer
from app.plugins.wikipedia.source import ARCHIVE_ID as WIKI
from tests.hold.conftest import (KEY, NOW, PLATFORM, a_credit, a_root, fake_embed, fake_query_embed, pubmed,
                                 replaced, with_credits)
from tests.hold.test_carry import quiet
from tests.hold.test_collection import other_space
from tests.hold.test_template import recipe

COVERAGE = {"ids_per_shard": 10 ** 10, "shards": 11}
TWO = (Layer(Chunker("verbatim", 1, {}), f"archive:{WIKI}"),
       Layer(Chunker("cdc", 1, {"target": 4000, "min": 1000, "max": 8000}), "default"))
ARCHIVE_READ = 5 * 10 ** 10 + 123


def _archive(archive=WIKI, coverage=COVERAGE) -> Credit:
    return Credit(kind="archive", archive=archive, producer="Upstash", license="CC-BY-SA-4.0",
                  attribution="Wikipedia, embedded by Upstash, 2024-06", coverage=coverage)


# ---- derive ----------------------------------------------------------------

def test_a_sister_in_a_new_space_keeps_the_archive_entry_her_layers_read(tmp_path):
    mother = a_root(tmp_path, replaced(pubmed(), layers=TWO, credits=with_credits(_archive())))
    her = col.derive(tmp_path, mother.collection_id, space=other_space(mother),
                     embed=fake_embed, embed_query=fake_query_embed, key=KEY, now=NOW)
    assert her.space_id != mother.space_id
    assert cx.archive_credits(her) == (_archive(),)
    assert layers_mod.layer_of(her, ARCHIVE_READ).chunker == layers_mod.layer_of(mother, ARCHIVE_READ).chunker \
        == "verbatim", "her rule covers what her sister's does: one cut"


def test_only_the_archives_her_layers_read_are_kept(tmp_path):
    other = a_credit("wikipedia-bge-m3")
    mother = a_root(tmp_path, replaced(pubmed(), layers=TWO, credits=with_credits(_archive(), other)))
    her = col.derive(tmp_path, mother.collection_id, space=other_space(mother),
                     embed=fake_embed, embed_query=fake_query_embed, key=KEY, now=NOW)
    assert cx.archive_credits(her) == (_archive(),), "an archive no layer of hers reads is her sister's vectors"


def test_declared_archives_are_merged_with_the_ones_her_layers_read(tmp_path):
    mother = a_root(tmp_path, replaced(pubmed(), layers=TWO, credits=with_credits(_archive())))
    hers = a_credit("zenodo-medcpt")
    her = col.derive(tmp_path, mother.collection_id, space=other_space(mother), credits=(hers,),
                     embed=fake_embed, embed_query=fake_query_embed, key=KEY, now=NOW)
    assert {c.archive for c in cx.archive_credits(her)} == {WIKI, "zenodo-medcpt"}


def test_archives_her_layers_read():
    mother = replaced(pubmed(), layers=TWO, credits=with_credits(_archive(), a_credit()))
    assert col.archives_her_layers_read(mother, TWO) == (_archive(),)
    assert col.archives_her_layers_read(mother, pubmed().layers) == (), "a `default` layer reads no archive"
    assert col.archives_her_layers_read(pubmed(), TWO) == (), "her sister credits none: nothing to keep"


def test_imported_archive_states_none_only_where_the_default_would_import_another_space_s_vectors():
    sister = replaced(pubmed(), layers=TWO, credits=with_credits(_archive()))
    her_sister = replaced(pubmed(), layers=TWO, credits=with_credits(_archive()),
                          space=other_space(pubmed()))
    assert sister.space_id != her_sister.space_id
    assert col.imported_archive(sister, her_sister) == "", "her sister's space's vectors: none imported"
    assert col.imported_archive(sister, her_sister, declared=[WIKI]) is None, \
        "declared by the operator: hers, the default"
    assert col.imported_archive(sister, sister) is None, "her sister's space: the default"
    assert col.imported_archive(sister, her_sister, space_from=her_sister) is None, "a copied space's own"
    assert col.imported_archive(pubmed(), her_sister) is None, "no archive credited: nothing to state"


# ---- the collection file -----------------------------------------------------

def _held(data_dir, genesis):
    """At the node's root: the loader reads the Codex there (07 §7.8)."""
    root = data_dir / "collections"
    c = a_root(root, replaced(pubmed(), layers=TWO, credits=with_credits(_archive())))
    return held_file._write_held_file(root, c, "http://enc.invalid/upstream/medcpt", genesis_archive=genesis), c


def test_the_held_file_states_none_imported_and_loads_without_a_warning(isolated_config, data_dir, capsys):
    path, c = _held(data_dir, "")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    assert raw["genesis_archive"] == "" and raw["codex"] == c.collection_id
    got = collections_mod._load_one(path)
    assert got.genesis_archive is None, "nothing imported, the drain and the covered ranges see none"
    assert "`genesis_archive`" not in capsys.readouterr().err, "the one statement the Codex cannot make"


def test_without_the_statement_the_credited_archive_is_imported(isolated_config, data_dir):
    """Why the statement exists: the Codex's default (`codex_defaults`)."""
    path, _ = _held(data_dir, None)
    assert "genesis_archive" not in tomllib.loads(path.read_text(encoding="utf-8"))
    assert collections_mod._load_one(path).genesis_archive == WIKI


def test_state_genesis_writes_that_line_and_nothing_else(tmp_path):
    p = tmp_path / "x.toml"
    body = 'codex = "sha256:' + "ab" * 32 + '"\nembed = "all"\n\n[encoder]\nurl = "http://e.invalid"\n'
    p.write_text(body, encoding="utf-8")
    assert "→ ''" in collection_file.state_genesis(p, "")
    got = p.read_text(encoding="utf-8")
    assert got == body.replace('"\nembed', '"\ngenesis_archive = ""\nembed', 1)
    assert collection_file.state_genesis(p, "") == "genesis_archive '' already"
    assert p.read_text(encoding="utf-8") == got, "repeatable"
    collection_file.state_genesis(p, WIKI)
    assert tomllib.loads(p.read_text(encoding="utf-8"))["genesis_archive"] == WIKI
    assert p.read_text(encoding="utf-8").count("genesis_archive") == 1, "the line replaced, not added"


def test_state_genesis_refuses_a_file_it_cannot_edit_on_one_line(tmp_path):
    p = tmp_path / "x.toml"
    body = '[encoder]\nurl = "http://e.invalid"\n'
    p.write_text(body, encoding="utf-8")
    with pytest.raises(collection_file.SetRefused, match="nothing was written"):
        collection_file.state_genesis(p, "")
    assert p.read_text(encoding="utf-8") == body


# ---- the refit: a sister already held ---------------------------------------

LAYERS = [{"rule": f"archive:{WIKI}", "chunker": {"id": "verbatim", "version": 1, "params": {}},
           "input": {"form": "text"}},
          {"rule": "default", "chunker": {"id": "fixed", "version": 1, "params": {"tokens": 100, "overlap": 0}},
           "input": {"form": "text"}}]
NAME, MOTHER = "gb", "gw"


def _make(data_dir, corpus_dir, monkeypatch, *, seeded: bool):
    """`gw` crediting the archive her first layer reads, `gb` the same layers
    without it — wikipedia and wikipedia-nemo, at fixture scale. `seeded`:
    `gb`'s parts carry `gw`'s chunks (count and chunks_root), as her seed
    from her sister's snapshot left wikipedia-nemo's; otherwise her own.
    Two snapshots of `gb`, the latest attested, her file, no vector."""
    from app.bundles import keys as node_keys
    from app.hold import check as chk, records as rec, snapshot as sn
    monkeypatch.setattr(node_keys, "load_signing_key", lambda *a, **k: KEY)
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", PLATFORM)
    root = data_dir / "collections"
    mother = col.create_from_recipe(root, "gutenberg", recipe(layers=LAYERS, archives=[WIKI]),
                                    platform_image=PLATFORM, embed=fake_embed, embed_query=fake_query_embed,
                                    name=MOTHER, key=KEY, now=NOW, credits=tpl.expand_archives((WIKI,)))
    _file(root, MOTHER).parent.mkdir(parents=True, exist_ok=True)
    _file(root, MOTHER).write_text(f'codex = "{mother.collection_id}"\nembed = "all"\n', encoding="utf-8")
    old = col.create_from_recipe(root, "gutenberg", recipe(layers=LAYERS), platform_image=PLATFORM,
                                 embed=fake_embed, embed_query=fake_query_embed, name=NAME, key=KEY, now=NOW)
    for n in ((MOTHER, NAME) if seeded else (NAME,)):
        rec.build(root, n, corpus_dir=corpus_dir, records_per_shard=2, log=quiet)
    if seeded:                       # her sister's parts, byte for byte, and their rows
        import shutil
        cols = ("records", "chunks", "bytes", "sha256", "first_uid", "last_uid", "id_min", "id_max", "layers",
                "root", "records_root", "chunks_root")
        src = sqlite3.connect(refit_mod._build_db(root, MOTHER))
        rows = src.execute(f"SELECT slice, n, path, records_root, {', '.join(cols)} FROM shards").fetchall()
        src.close()
        dst = sqlite3.connect(refit_mod._build_db(root, NAME))
        mine = dst.execute("SELECT slice, n, path, records_root FROM shards").fetchall()
        assert sorted(r[:4] for r in rows) == sorted(mine), "one corpus, one parser: the same records"
        for r in rows:
            shutil.copyfile(col.shard_dir_of(root, MOTHER) / r[2], col.shard_dir_of(root, NAME) / r[2])
            dst.execute(f"UPDATE shards SET {', '.join(f'{c}=?' for c in cols)} WHERE slice=? AND n=?",
                        (*r[4:], r[0], r[1]))
        dst.commit()
        dst.close()
    rec.write_validation(root, NAME)
    sn.create(root, NAME, snapshot_id="2026-08", log=quiet)
    snap = sn.create(root, NAME, snapshot_id="2026-09", log=quiet)
    chk.attest_landed(root, NAME, old, snap, [x.path for x in snap.shards], key=KEY, platform_image=PLATFORM)
    _file(root, NAME).write_text(f'codex = "{old.collection_id}"\nembed = "all"\n', encoding="utf-8")
    assert cx.archive_credits(old) == () and cx.archive_credits(mother)
    return root, old, mother


@pytest.fixture
def victim(isolated_config, data_dir, corpus_dir, monkeypatch):
    return _make(data_dir, corpus_dir, monkeypatch, seeded=True)


@pytest.fixture
def own_cut(isolated_config, data_dir, corpus_dir, monkeypatch):
    return _make(data_dir, corpus_dir, monkeypatch, seeded=False)


def _file(root, name) -> Path:
    from app.hold import deposit
    return deposit.held_file(root, name)


def _refit(root, *extra, of=MOTHER):
    return louise.main(["hold", "collection", "refit", NAME, "--root", str(root),
                        "--archive-credits-of", of, *extra])


def _naming(root, cid):
    hexid = cid.split(":", 1)[1].encode()
    return sorted(str(p) for p in [*(root / NAME).rglob("*"), *_file(root, NAME).parent.glob("*.toml")]
                  if p.is_file() and "/.replaced/" not in str(p) and hexid in p.read_bytes())


def _tree(root):
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted([*(root / NAME).rglob("*"), *_file(root, NAME).parent.glob("*.toml")])
            if p.is_file() and p.name != "lock" and not p.name.endswith(("-wal", "-shm"))}


def test_the_refit_gives_her_the_entry_in_place_and_states_none_imported(victim):
    root, old, mother = victim
    assert _refit(root) == 0
    name, new = col.resolve(root, NAME)
    assert new.collection_id != old.collection_id and new.space_id == old.space_id
    assert cx.archive_credits(new) == cx.archive_credits(mother)
    assert [c for c in new.credits if c.kind != "archive"] == [c for c in old.credits if c.kind != "archive"]
    raw = tomllib.loads(_file(root, NAME).read_text(encoding="utf-8"))
    assert raw["codex"] == new.collection_id and raw["genesis_archive"] == ""
    assert collections_mod._load_one(_file(root, NAME)).genesis_archive is None
    assert layers_mod.layer_index(new, 10002) == 0 and layers_mod.layer_index(old, 10002) == 1
    assert _naming(root, old.collection_id) == [], "the old id is named nowhere it is not set aside"
    assert refit_mod.read_marker(root, NAME) is None or refit_mod.read_marker(root, NAME).get("done")


def test_the_dry_run_names_the_credit_and_the_file_and_writes_nothing(victim, capsys):
    root, old, _ = victim
    tree = _tree(root)
    assert _refit(root, "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"credit      archive {WIKI} from {MOTHER}" in out
    assert f"space       {old.space_id} (unchanged)" in out
    assert 'genesis_archive = ""' in out and "affected    none" in out
    assert _tree(root) == tree


def test_a_second_refit_is_refused_there_is_nothing_to_write(victim, capsys):
    root, _, _ = victim
    assert _refit(root) == 0
    capsys.readouterr()
    tree = _tree(root)
    assert _refit(root) == 2
    assert "already name every archive" in capsys.readouterr().err
    assert _tree(root) == tree


def test_a_sister_whose_layers_are_not_hers_is_refused(victim, capsys):
    root, old, mother = victim
    other = col.create_from_recipe(root, "gutenberg", recipe(layers=LAYERS[1:], archives=[WIKI]),
                                   platform_image=PLATFORM, embed=fake_embed, embed_query=fake_query_embed,
                                   name="gx", key=KEY, now=NOW, credits=tpl.expand_archives((WIKI,)))
    assert other.layers != old.layers
    tree = _tree(root)
    assert _refit(root, of="gx") == 2
    assert "her layers are not her sister's" in capsys.readouterr().err
    assert _tree(root) == tree


def test_vectors_cut_by_the_old_layers_refuse(victim, capsys):
    """A vector row of a document the entry moves to another layer was cut
    by the old one: kept under the new Codex it would be another cut's."""
    import numpy as np
    from app.engines import embeddings
    from app.hold import records as rec
    root, old, _ = victim
    coll = rec._local_collection(root, NAME, old)
    embeddings.upsert_chunks([{"id": "gutenberg:10002:0:1", "book_id": 10002, "lang": "en", "seq": 0, "chapter": "",
                               "text": "a", "vector": np.ones(old.space.dim, dtype="float32")}],
                             collection=coll, dtype=old.space.dtype)
    tree = _tree(root)
    assert _refit(root) == 2
    err = capsys.readouterr().err
    assert "holds vector rows of 1 document(s) the new Codex cuts in another layer" in err and "10002" in err
    assert _tree(root) == tree


def test_moved_holdings_reads_nothing_where_the_cut_is_decided_alike(tmp_path):
    """The reliability refit's path: the same layers, the same coverage."""
    c = replaced(pubmed(), layers=TWO, credits=with_credits(_archive()))

    class Unreadable:
        def __getattr__(self, _):
            raise AssertionError("read")
    assert refit_mod.moved_holdings(tmp_path, "x", c, c, Unreadable()) is None


def test_the_index_she_reads_is_kept_when_her_identity_becomes_its_writer_s(victim, monkeypatch):
    from app.hold import text_index
    root, old, mother = victim
    monkeypatch.setattr(text_index, "placement",
                        lambda r, n: {"dir": f"{MOTHER}/index", "writer": MOTHER} if n == NAME else None)
    assert "unshare" in (refit_mod.shared_index_refusal(root, NAME) or "")
    new = refit_mod.with_archive_credits(old, mother)
    assert refit_mod.shared_index_refusal(root, NAME, new) is None
    assert "unshare" in (refit_mod.shared_index_refusal(root, NAME, old) or ""), "her old identity: refused"


def test_the_refit_parser_takes_one_of_four(victim, capsys):
    root, _, _ = victim
    assert louise.main(["hold", "collection", "refit", NAME, "--root", str(root),
                        "--archive-credits-of", MOTHER, "--reliability-of", MOTHER]) == 2
    assert "one of the four" in capsys.readouterr().err


def test_the_marker_states_what_the_identity_step_writes(victim, monkeypatch):
    """A rerun after a kill states `genesis_archive` too: it is in the marker."""
    root, _, _ = victim
    seen = {}
    real = refit_mod._steps

    def spy(root_, name, old_, new, m, **kw):
        seen.update(json.loads(json.dumps(m)))
        return real(root_, name, old_, new, m, **kw)
    monkeypatch.setattr(refit_mod, "_steps", spy)
    assert _refit(root) == 0
    assert seen.get("genesis_archive") == ""


def _check_chunks(root) -> int:
    return louise.main(["hold", "check", NAME, "--root", str(root), "--checks", "chunks"])


def test_her_check_fails_before_the_refit_and_passes_after(victim, capsys):
    """wikipedia-nemo's scheduled check (7 parts FAIL), and its cure."""
    root, _, _ = victim
    assert _check_chunks(root) == 1
    assert _refit(root) == 0
    assert _check_chunks(root) == 0


def test_a_stored_cut_other_than_the_new_codex_s_is_refused(own_cut, capsys):
    """Her parts cut by her own layers: the entry would move them, and the
    refit, which writes no part, would sign a snapshot its check fails."""
    root, _, _ = own_cut
    assert _check_chunks(root) == 0
    capsys.readouterr()
    tree = _tree(root)
    assert _refit(root) == 2
    assert "stored cut is not the one the new Codex decides" in capsys.readouterr().err
    assert _tree(root) == tree and refit_mod.read_marker(root, NAME) is None
