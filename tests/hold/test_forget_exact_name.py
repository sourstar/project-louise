"""THE INCIDENT OF 2026-12-16: `hold collection forget wikipedia --yes --here`,
run while the worker's own forget of wikipedia (cut by a stop after its SHARD
folder went) had left wikipedia's Codex unreadable, resolved "wikipedia" by
the name a page shows and removed wikipedia.next — its collection file, its
SHARD, 499 GB of vectors and its directory (restored from snapshots).

07 §7.7, amended the same day: a command that removes or overwrites resolves
by a full id, a 12-character prefix or a local name only; `forget` given a
name no collection file holds acts on exactly `<root>/<name>`, never on
another collection; and a forget cut short, run again, still reads the other
manifests through `read_through` (it returned {} once the Codex was gone)."""
from __future__ import annotations

import ast
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from app.store import display_names as dn
from app.surfaces import louise
from app.hold import collection as col, forget as forget_mod
from app.hold.codex import CodexError

#: files these tests write into a collection's folder themselves (app/collection_files.toml)
pytestmark = pytest.mark.own_files("state/left.txt")


@pytest.fixture
def node(tmp_path, monkeypatch):
    """wikipedia, cut half way by its forget (held file and SHARD gone, its
    directory left), and wikipedia.next, which a page shows as "Wikipedia"."""
    from tests.hold.test_annotations import a_target
    root = tmp_path / "louise" / "collections"
    root.mkdir(parents=True)
    conf = tmp_path / "config" / "collections"
    conf.mkdir(parents=True)
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path / "louise"))
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    a_target(root, "wikipedia")
    a_target(root, "wikipedia.next", cleaning_version=2)   # another collection, another id
    (conf / "wikipedia.next.toml").write_text('title = "Wikipedia"\n', encoding="utf-8")
    shutil.rmtree(col.shard_dir_of(root, "wikipedia"))      # job 1's step 4, then the stop
    (root / "wikipedia" / "state").mkdir(exist_ok=True)
    (root / "wikipedia" / "state" / "left.txt").write_text("what the cut forget left", encoding="utf-8")
    dn.invalidate()
    yield root, conf
    dn.invalidate()


def _next_intact(root: Path, conf: Path) -> None:
    assert (conf / "wikipedia.next.toml").is_file(), "her collection file"
    assert col.read(root, "wikipedia.next", exact=True), "her SHARD and Codex"


def test_the_loose_forms_still_find_her_for_a_reader(node):
    root, _ = node
    assert col.name_of(root, "Wikipedia") == "wikipedia.next", "the name a page shows, for `show` and `check`"
    assert col.name_of(root, "wikipedia") == "wikipedia.next", "the incident's resolution, still a reader's"


def test_exact_takes_an_id_a_prefix_and_a_local_name_and_refuses_the_rest_naming_her(node):
    root, _ = node
    codex = col.read(root, "wikipedia.next", exact=True)
    assert col.name_of(root, codex.collection_id, exact=True) == "wikipedia.next"
    assert col.name_of(root, codex.collection_id.split(":", 1)[1][:12], exact=True) == "wikipedia.next"
    for ref in ("wikipedia", "Wikipedia"):
        with pytest.raises(CodexError) as e:
            col.name_of(root, ref, exact=True)
        assert "never resolves the name a page shows or a lineage" in str(e.value)
        assert "give `wikipedia.next` if that is the collection meant" in str(e.value)


def test_the_incident_replayed_forget_finishes_only_its_own_folder(node):
    root, conf = node
    assert louise.main(["hold", "collection", "forget", "wikipedia", "--yes", "--here", "--root", str(root)]) == 0
    assert not (root / "wikipedia").exists(), "the cut forget, finished"
    _next_intact(root, conf)


def test_the_dry_run_names_only_its_own_folder(node, capsys):
    root, conf = node
    assert louise.main(["hold", "collection", "forget", "wikipedia", "--dry-run", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert str(root / "wikipedia") in out and "wikipedia.next" not in out
    _next_intact(root, conf)


def test_a_forget_by_the_name_a_page_shows_is_refused_and_removes_nothing(node, capsys):
    root, conf = node
    rc = louise.main(["hold", "collection", "forget", "Wikipedia", "--yes", "--here", "--root", str(root)])
    assert rc == 2
    assert "give `wikipedia.next`" in capsys.readouterr().err
    _next_intact(root, conf)
    assert (root / "wikipedia" / "state" / "left.txt").is_file(), "nor anything of the other"


def test_a_name_nothing_answers_to_is_gone_and_a_path_is_refused(node):
    root, conf = node
    assert louise.main(["hold", "collection", "forget", "nothing-here", "--yes", "--here", "--root", str(root)]) == 0
    for bad in ("../louise", "wikipedia.next/state", ".", ".hidden"):
        with pytest.raises(CodexError, match="not a local name"):
            forget_mod.unheld_name(root, bad, CodexError("x"))
    _next_intact(root, conf)


def test_a_forget_cut_short_still_reads_every_manifest(node):
    """read_through returned {} once the forgotten Codex was unreadable: the
    rerun skipped the check that keeps a reader's corpus. Now every manifest
    is read."""
    root, _ = node
    m = root / "wikipedia.next" / "state" / "manifest.sqlite"
    m.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(m)
    con.execute("CREATE TABLE documents (path TEXT)")
    con.execute("INSERT INTO documents VALUES (?)", (f"{root}/wikipedia/origin/enwiki.xml.bz2::7",))
    con.commit()
    con.close()
    assert forget_mod.read_through(root, "wikipedia") == {"wikipedia.next": 1}
    with pytest.raises(CodexError, match="still read their corpus"):
        forget_mod.forget(root, "wikipedia")
    assert (root / "wikipedia" / "state" / "left.txt").is_file()


#: 07 §7.7 (amended 2026-12-16): the commands that remove or overwrite — each
#: resolves its collection by the exact forms only
WRITERS = {
    "cmd_collection_forget", "cmd_collection_rename", "cmd_collection_unshare", "cmd_collection_state",
    "cmd_collection_lock", "cmd_collection_unlock", "cmd_collection_ask_again", "cmd_collection_ack",
    "cmd_collection_certify", "cmd_snapshot_discard", "cmd_dev_drop_rows", "cmd_dev_retire_superseded",
    "cmd_dev_withdraw_covered", "cmd_dev_deprecate_duplicates", "cmd_dev_superseded_repair",
    "cmd_dev_mark_embedded", "cmd_dev_carry", "cmd_dev_reindex", "cmd_dev_adopt_bundles", "cmd_dev_pin_run",
    "cmd_dev_unindexable", "cmd_vectors_reembed", "cmd_vectors_move", "cmd_vectors_import",
    "cmd_vectors_build", "cmd_vectors_archive_import", "cmd_vectors_archive_retry",
    "cmd_vectors_validity_columns", "cmd_vectors_source_hashes", "cmd_records_build", "cmd_records_carry",
    "cmd_records_seal", "cmd_records_relations", "cmd_figures_embed", "cmd_index_build",
    "cmd_embedder_rebaseline", "cmd_key_anchor", "cmd_derive", "cmd_continue",
}
RESOLVERS = ("name_of", "resolve", "read")


def _loose_calls(tree: ast.AST, only: set[str] | None = None) -> list[str]:
    out = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or (only is not None and fn.name not in only):
            continue
        for call in ast.walk(fn):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name) and call.func.value.id == "col"
                    and call.func.attr in RESOLVERS
                    and not any(k.arg == "exact" and isinstance(k.value, ast.Constant) and k.value.value is True
                                for k in call.keywords)):
                out.append(f"{fn.name}:{call.lineno} {ast.unparse(call)}")
    return out


def test_every_writer_resolves_by_the_exact_forms():
    src = Path(louise.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert WRITERS <= defined, f"renamed? {sorted(WRITERS - defined)}"
    # refit's --reliability-of reads ANOTHER collection's index: a reader
    assert _loose_calls(tree, WRITERS) == []


def test_a_refit_by_the_name_a_page_shows_is_refused(node):
    """refit takes the ref as typed (its marker lives under `<root>/<ref>`):
    the Codex it rewrites is read by the exact forms, never another's."""
    from app.hold import refit as refit_mod
    root, _ = node
    with pytest.raises(CodexError, match="give `wikipedia.next`"):
        refit_mod.predecessor(root, "Wikipedia")
    assert refit_mod.predecessor(root, "wikipedia.next").collection_id == \
        col.read(root, "wikipedia.next", exact=True).collection_id


def test_the_removing_modules_resolve_by_the_exact_forms():
    for mod in ("forget", "carry", "discard"):
        path = Path(col.__file__).with_name(f"{mod}.py")
        assert _loose_calls(ast.parse(path.read_text(encoding="utf-8"))) == [], mod


def test_the_amendment_is_in_the_spec():
    text = (Path(louise.__file__).parents[2] / "docs" / "07-commands.md").read_text(encoding="utf-8")
    assert re.search(r"A command that removes or overwrites\s+resolves by the first three only", text)
