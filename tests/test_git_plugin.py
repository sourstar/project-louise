"""The git plugin (app/plugins/git, app/acquire/git.py; docs/06 §6.8, docs/09
§9.5 "A git collection's record", §9.14, §9.17 `git-commits`). No network:
the tree is a tarball built here, as the forge builds one."""
import hashlib
import json
import subprocess
from pathlib import Path

import httpx
import pytest

from app.engines import collections as collections_mod
from app.acquire import git as acquire_git
from app.acquire.spec import RemoteFile, TransportError
from app.acquire.specs import ACQUIRE_REGISTRY
from app.hold.codex import canonical_json
from app.plugins.base import DiscoverState, LicenseClass, PrivacyClass
from app.plugins.git import SOURCE, pysplit, tree
from app.plugins.git import source as git_source

COMMIT = "0123456789abcdef0123456789abcdef01234567"

DB_PY = '''"""The manifest."""
import os
from . import util
from .util import helper as h

LIMIT = 3


# a comment between symbols
@functools.cache
def connect(path):
    """Open it."""
    # a comment inside
    h(path)
    util.join(path)
    return os.path.join(path, "x")


class Conn(Base, metaclass=Meta):
    """A connection."""
    kind = "wal"

    def execute(self, sql: str = "a:b") -> int:
        self.close()
        return len(sql)

    def close(self):
        connect("y")

    def close(self):
        pass
'''
UTIL_PY = '''def helper(p):
    return p


def join(p):
    return p
'''
README = "# Louise\n\nIntro.\n\n## Install\n\nRun it.\n"
FILES = {
    "app/__init__.py": "",
    "app/store/db.py": DB_PY,
    "app/util.py": UTIL_PY,
    "README.md": README,
    "LICENSE": "GNU AFFERO GENERAL PUBLIC LICENSE\n",
    "logo.png": b"\x89PNG\r\n\x1a\n\x00\x01",
    "broken.py": "def (:\n",
}


class _Server:
    """A smart-HTTP git server for a local repository (dulwich.web), the
    forge's protocol without the network."""

    def __init__(self, repo_dir: Path):
        import threading
        from wsgiref.simple_server import WSGIRequestHandler, make_server

        from dulwich.repo import Repo
        from dulwich.server import DictBackend
        from dulwich.web import make_wsgi_chain

        class Quiet(WSGIRequestHandler):
            def log_message(self, *a):
                pass
        app = make_wsgi_chain(DictBackend({b"/repo.git": Repo(str(repo_dir))}))
        self.httpd = make_server("127.0.0.1", 0, app, handler_class=Quiet)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def factory(self, url):
        return acquire_git.make_client(self.base), "/repo.git"


def _commit(work: Path, files: dict, message: str, when: int) -> str:
    from dulwich import porcelain
    for path, body in files.items():
        p = work / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body if isinstance(body, bytes) else body.encode())
    porcelain.add(str(work), paths=[str(work / p) for p in files])
    from dulwich.repo import Repo
    sha = Repo(str(work)).get_worktree().commit(
        message=message.encode(), author=b"Ada <ada@example.org>", committer=b"Bob <bob@example.org>",
        author_timezone=3600, commit_timezone=0, author_timestamp=when, commit_timestamp=when,
        sign=False, no_verify=True)
    return sha.decode() if isinstance(sha, bytes) else str(sha)


def _origin_repo(tmp_path, files=FILES) -> tuple[Path, list[str]]:
    """A repository of two commits: util first, then everything, a symbolic
    link among it."""
    import os

    from dulwich import porcelain
    work = tmp_path / "origin"
    porcelain.init(str(work))
    first = _commit(work, {"app/util.py": UTIL_PY}, "Add the util\n\nWith a body.\n", 1_700_000_000)
    os.symlink("README.md", work / "docs-link")
    porcelain.add(str(work), paths=[str(work / "docs-link")])
    rest = {k: v for k, v in files.items() if k != "app/util.py"}
    second = _commit(work, rest, "Everything else\n", 1_700_086_400)
    return work, [first, second]


def _landed(tmp_path, files=FILES):
    """(corpus root, the two commits) after one fetch over the protocol."""
    work, commits = _origin_repo(tmp_path, files)
    server = _Server(work)
    root = tmp_path / "corpus"
    units = acquire_git.GitUnits(client_factory=server.factory)
    units.fetch(None, RemoteFile(rel_path=tree.mark_path(commits[-1]),
                                 remote="https://github.com/owner/repo#main"),
                root / tree.mark_path(commits[-1]))
    server.httpd.shutdown()
    return root, commits


def _key(locator: str) -> str:
    unit = json.loads(locator.partition(git_source.LOCATOR_SEP)[2])
    if unit[0] in ("c", "t"):
        return f"{'commit' if unit[0] == 'c' else 'tag'}:{unit[1]}"
    return f"{unit[1]}#{unit[2]}"


def _refs(root):
    return {_key(r.locator): r for r in SOURCE.discover(DiscoverState(corpus_root=root))}


def _doc(root, key):
    return SOURCE.parse(SOURCE.fetch(_refs(root)[key]))


# --------------------------------------------------------------------------
# registration, declarations

def test_registered_as_plugin_and_acquisition_spec():
    assert collections_mod.PLUGIN_REGISTRY["git"] is SOURCE
    spec = ACQUIRE_REGISTRY["git"]
    assert spec.inventory is acquire_git.LISTING and spec.unit_fetcher is acquire_git.UNITS
    assert spec.delta.mode == "git-commits" and spec.filters == ("refs/heads/main",)
    assert SOURCE.license_class is LicenseClass.YELLOW and spec.license_class is LicenseClass.YELLOW
    assert SOURCE.privacy_class is PrivacyClass.NEVER_SHARE
    assert SOURCE.origin_versions == "history" and SOURCE.native_id_order == "numeric"


def test_origin_form_recorded_beside_the_plugin():
    assert "THE ORIGIN FORM, and why" in Path(git_source.__file__).read_text()


# --------------------------------------------------------------------------
# ids and hashes, byte for byte (09 §9.5)

def test_native_id_is_blake2b64_of_path_and_qualname_shifted_by_one():
    h = hashlib.blake2b(canonical_json(["app/store/db.py", "Conn.execute"]), digest_size=8).digest()
    assert tree.native_id("app/store/db.py", "Conn.execute") == int.from_bytes(h, "big") >> 1
    assert tree.uid("app/store/db.py", "") == f"git:{tree.native_id('app/store/db.py', '')}"
    assert tree.native_id("app/store/db.py", "") != tree.native_id("app/store/db.py", "connect")


def test_git_blob_is_gits_own_object_id(tmp_path):
    data = b"hello\n"
    assert tree.git_blob(data) == "ce013625030ba8dba906f756967f9e9ca394464a"
    try:
        got = subprocess.run(["git", "hash-object", "--stdin"], input=data, capture_output=True,
                             check=True).stdout.decode().strip()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("no git binary")
    assert got == tree.git_blob(data)


# --------------------------------------------------------------------------
# the splitter: each line in exactly one record

def test_each_line_of_a_python_file_is_in_exactly_one_unit():
    units = pysplit.split(DB_PY)
    n = DB_PY.count("\n")
    owned = [i for u in units for i in u.lines]
    assert sorted(owned) == list(range(1, n + 1))            # every line, none twice
    names = [(u.kind, u.qualname) for u in units]
    assert names == [("module", ""), ("function", "connect"), ("class", "Conn"),
                     ("method", "Conn.execute"), ("method", "Conn.close"),
                     ("method", "Conn.close~2")]


def test_symbol_owns_decorators_docstring_and_inner_comments_module_owns_the_rest():
    units = {u.qualname: u for u in pysplit.split(DB_PY)}
    f = pysplit.text_of(DB_PY, units["connect"])
    assert f.startswith("@functools.cache\ndef connect(path):") and "# a comment inside" in f
    m = pysplit.text_of(DB_PY, units[""])
    assert "# a comment between symbols" in m and "LIMIT = 3" in m and "def connect" not in m
    c = pysplit.text_of(DB_PY, units["Conn"])
    assert 'kind = "wal"' in c and "def execute" not in c
    assert units["Conn"].bases == ["Base", "metaclass=Meta"]
    assert units["connect"].decorators == ["functools.cache"]
    assert units["Conn.execute"].signature == 'def execute(self, sql: str = "a:b") -> int:'


def test_module_name_and_all():
    assert pysplit.module_name("app/store/db.py") == "app.store.db"
    assert pysplit.module_name("app/hold/__init__.py") == "app.hold"
    assert pysplit.module_name("tools/foo-bar.py") is None
    assert pysplit.split('__all__ = ["a", "b"]\n')[0].all == ["a", "b"]


# --------------------------------------------------------------------------
# acquisition

def test_a_run_lands_gits_own_objects_its_whole_history_and_its_mark_last(tmp_path):
    root, commits = _landed(tmp_path)
    mark = json.loads((root / tree.mark_path(commits[-1])).read_bytes())
    assert mark == {"commit": commits[-1], "ref": "main", "tags": {}, "lfs_missing": []}
    repo = tree.open_repo(root)
    assert tree.history(repo, commits[-1]) == commits[::-1]           # both commits held
    ti = tree.index(root, commits[-1])
    data = ti.text(root, "app/store/db.py")
    assert data == DB_PY.encode() and ti.files["app/store/db.py"]["git_blob"] == tree.git_blob(data)
    assert ti.files["docs-link"]["mode"] == tree.MODE_LINK and ti.text(root, "docs-link") == b"README.md"


def test_every_byte_read_is_drawn_from_the_budget(tmp_path, monkeypatch):
    drawn = []
    monkeypatch.setattr(acquire_git.budget, "acquire_bytes", lambda n: drawn.append(n))
    root, commits = _landed(tmp_path)
    pack = sum(f.stat().st_size for f in (root / tree.REPO / "objects" / "pack").glob("*.pack"))
    assert sum(drawn) >= pack > 0


def test_a_second_run_fetches_only_what_is_new(tmp_path, monkeypatch):
    root, commits = _landed(tmp_path)
    work = tmp_path / "origin"
    third = _commit(work, {"NEWS.md": "# News\n"}, "News\n", 1_700_172_800)
    server = _Server(work)
    drawn = []
    monkeypatch.setattr(acquire_git.budget, "acquire_bytes", lambda n: drawn.append(n))
    acquire_git.GitUnits(client_factory=server.factory).fetch(
        None, RemoteFile(rel_path=tree.mark_path(third), remote="https://github.com/owner/repo#main"),
        root / tree.mark_path(third))
    server.httpd.shutdown()
    assert tree.history(tree.open_repo(root), third)[0] == third
    assert sum(drawn) < 4000                                        # one small pack, not the history again


def test_the_listing_reads_the_refs_over_the_protocol(tmp_path):
    work, commits = _origin_repo(tmp_path)
    server = _Server(work)
    listing = acquire_git.GitListing(client_factory=server.factory)
    from dataclasses import replace
    spec = replace(ACQUIRE_REGISTRY["git"], repo_url="https://github.com/owner/repo",
                   filters=("refs/heads/master",))
    got = list(listing.list(None, spec))
    server.httpd.shutdown()
    assert got == [RemoteFile(rel_path=tree.mark_path(commits[-1]),
                              remote="https://github.com/owner/repo#master")]


def test_a_listing_without_a_repository_is_refused():
    with pytest.raises(TransportError, match="names no repository"):
        list(acquire_git.GitListing().list(None, ACQUIRE_REGISTRY["git"]))


def test_the_token_is_read_from_its_file_as_the_password(tmp_path):
    tok = tmp_path / "token"
    tok.write_text("SECRET-TOKEN-123\n")
    c = acquire_git.make_client("https://github.com", tok)
    assert "SECRET-TOKEN-123" not in repr(c) and c._password == "SECRET-TOKEN-123"
    assert acquire_git.make_client("https://github.com")._password is None


def test_repo_and_ref_forms_are_checked():
    assert acquire_git.repo_of("https://github.com/sourstar/project-louise") == \
        ("sourstar", "project-louise")
    for bad in ("http://github.com/a/b", "https://gitlab.com/a/b", "https://github.com/a"):
        with pytest.raises(TransportError):
            acquire_git.repo_of(bad)
    assert acquire_git.ref_of(["refs/heads/main"]) == "main"
    with pytest.raises(TransportError):
        acquire_git.ref_of(["*.py"])


def test_land_terms_writes_the_license_byte_exact(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire_git.budget, "acquire_bytes", lambda n: None)
    body = b"GNU AFFERO\r\nGENERAL PUBLIC LICENSE\n"
    factory = lambda: httpx.Client(transport=httpx.MockTransport(  # noqa: E731
        lambda r: httpx.Response(200, content=body)))
    out = acquire_git.land_terms("https://github.com/o/r", COMMIT, tmp_path / "LICENSE-TERMS",
                                 client_factory=factory)
    assert out.read_bytes() == body


# --------------------------------------------------------------------------
# discovery and records

def test_discover_one_ref_per_file_and_per_symbol_in_id_order(tmp_path):
    root, commits = _landed(tmp_path)
    refs = list(SOURCE.discover(DiscoverState(corpus_root=root)))
    ids = [int(r.native_id) for r in refs]
    assert ids == sorted(ids)
    keys = set(_refs(root))
    assert {"app/store/db.py#", "app/store/db.py#connect", "app/store/db.py#Conn", "app/store/db.py#Conn.execute",
            "app/store/db.py#Conn.close~2", "README.md#", "logo.png#", "broken.py#"} <= keys
    assert "app/util.py#helper" in keys


def test_discover_reads_nothing_before_the_mark_lands(tmp_path):
    root, commits = _landed(tmp_path)
    (root / tree.mark_path(commits[-1])).unlink()
    assert list(SOURCE.discover(DiscoverState(corpus_root=root))) == []


def test_origin_is_path_and_qualname_without_commit_or_line(tmp_path):
    root, commits = _landed(tmp_path)
    r = _refs(root)
    assert SOURCE.origin_of(r["app/store/db.py#Conn.execute"].locator, 0, root) == "app/store/db.py#Conn.execute"
    assert SOURCE.origin_of(r["README.md#"].locator, 0, root) == "README.md"


def test_a_symbol_record(tmp_path):
    root, commits = _landed(tmp_path)
    doc = _doc(root, "app/store/db.py#Conn.execute")
    data = DB_PY.encode()
    assert doc.uid == tree.uid("app/store/db.py", "Conn.execute")
    assert doc.title == "app.store.db.Conn.execute" and doc.keys == ["py:app.store.db.Conn.execute"]
    assert doc.language == "und" and doc.creators == [] and doc.date is None
    assert doc.raw_hash == hashlib.blake2b(data, digest_size=16).hexdigest()   # the FILE's
    assert doc.sections[0][1].startswith("    def execute(")
    x = doc.extra
    assert list(x) == list(git_source.EXTRA_KEYS)
    assert x["kind"] == "method" and x["qualname"] == "Conn.execute"
    assert x["git_blob"] == tree.git_blob(data) and x["size"] == len(data)
    assert x["lines"][0] < x["lines"][1]
    assert x["imports"] is None and x["all"] is None


def test_every_record_of_a_file_shares_its_origin_hash(tmp_path):
    root, commits = _landed(tmp_path)
    hashes = {_doc(root, k).raw_hash for k in _refs(root) if k.startswith("app/store/db.py#")}
    assert len(hashes) == 1


def test_markdown_binary_and_unparsable_files(tmp_path):
    root, commits = _landed(tmp_path)
    md = _doc(root, "README.md#")
    assert md.title == "README.md" and [h for h, _ in md.sections] == ["Louise", "Install"]
    assert md.extra["kind"] == "file" and md.keys == []
    png = _doc(root, "logo.png#")
    assert png.sections == [] and png.extra["kind"] == "binary"
    assert png.extra["git_blob"] == tree.git_blob(FILES["logo.png"])
    bad = _doc(root, "broken.py#")
    assert bad.extra["kind"] == "file" and [i.code for i in bad.issues] == ["py-syntax"]


def test_parse_is_deterministic(tmp_path):
    root, commits = _landed(tmp_path)
    for k in ("app/store/db.py#", "app/store/db.py#connect", "README.md#"):
        assert _doc(root, k) == _doc(root, k)


# --------------------------------------------------------------------------
# relations (09 §9.14)

def _edges(doc):
    return {(e.type, e.to) for e in SOURCE.relations(doc)}


def test_imports_resolve_to_the_trees_own_modules_and_symbols(tmp_path):
    root, commits = _landed(tmp_path)
    mod = _doc(root, "app/store/db.py#")
    assert dict(mod.extra["imports"]) == {
        "os": "py:os",
        "app.util": tree.uid("app/util.py", ""),
        "app.util.helper": tree.uid("app/util.py", "helper"),
    }
    assert ("code:imports", tree.uid("app/util.py", "helper")) in _edges(mod)


def test_calls_resolve_where_the_file_makes_it_deterministic(tmp_path):
    root, commits = _landed(tmp_path)
    f = _doc(root, "app/store/db.py#connect")
    calls = dict(f.extra["calls"])
    assert calls["h"] == tree.uid("app/util.py", "helper")             # from .util import helper as h
    assert calls["util.join"] == tree.uid("app/util.py", "join")        # from . import util
    assert calls["os.path.join"] == "py:os.path.join"                   # outside the tree
    m = _doc(root, "app/store/db.py#Conn.execute")
    mc = dict(m.extra["calls"])
    assert mc["self.close"] == tree.uid("app/store/db.py", "Conn.close")
    assert mc["len"] == "py:builtins.len"
    edges = _edges(m)
    assert ("code:member-of", tree.uid("app/store/db.py", "Conn")) in edges
    assert ("code:member-of", tree.uid("app/store/db.py", "")) in _edges(f)


def test_a_call_on_a_local_value_makes_no_edge():
    text = "def f(x):\n    x.go()\n    g = make()\n    g()\n"
    u = pysplit.split(text)[1]
    ti = tree.TreeIndex(commit=COMMIT, files={"m.py": {}}, modules={"m": "m.py"})
    fi = tree.index_file("m.py", text.encode())
    got = [tree.resolve_call(ti, fi, w, cls=None, local={}) for w in pysplit.calls_of(u.node)]
    assert got == [None, None, None]


def test_a_file_is_split_once_for_all_its_records(tmp_path, monkeypatch):
    root, commits = _landed(tmp_path)
    refs = [r for k, r in _refs(root).items() if k.startswith("app/store/db.py#")]
    calls = []
    real = pysplit.split
    monkeypatch.setattr(pysplit, "split", lambda t: calls.append(1) or real(t))
    git_source._files.clear()
    for r in refs:
        SOURCE.parse(SOURCE.fetch(r))
    assert len(refs) == 6 and len(calls) == 1


# --------------------------------------------------------------------------
# commits (operator, 2026-11-29: "2A", every commit a record)

def test_every_commit_of_the_history_is_a_record(tmp_path):
    root, commits = _landed(tmp_path)
    keys = set(_refs(root))
    assert {f"commit:{c}" for c in commits} <= keys
    r = _refs(root)[f"commit:{commits[0]}"]
    assert r.native_id == str(tree.commit_native_id(commits[0]))
    assert SOURCE.origin_of(r.locator, 0, root) == f"commit/{commits[0]}"


def test_a_commit_record_states_what_the_commit_object_states(tmp_path):
    root, commits = _landed(tmp_path)
    first, second = commits
    doc = _doc(root, f"commit:{first}")
    raw = tree.open_repo(root)[first.encode()].as_raw_string()
    assert doc.raw_hash == hashlib.blake2b(raw, digest_size=16).hexdigest()
    assert doc.uid == tree.commit_uid(first)
    assert doc.title == "Add the util" and doc.sections == [("", "Add the util\n\nWith a body.")]
    assert doc.creators == ["Ada <ada@example.org>"] and doc.date == "2023-11-14"
    assert doc.keys == [f"git-commit:{first}"]
    x = doc.extra
    assert list(x) == list(git_source.EXTRA_KEYS) and x["kind"] == "commit" and x["path"] is None
    assert x["commit"] == first and x["parents"] == []
    assert x["author"] == {"ident": "Ada <ada@example.org>", "time": 1_700_000_000, "tz": "+0100"}
    assert x["committer"]["ident"] == "Bob <bob@example.org>" and x["committer"]["tz"] == "+0000"
    assert [h[0] for h in x["headers"]] == ["tree", "author", "committer"]
    assert x["changes"] == [["A", "app/util.py"]]
    second_doc = _doc(root, f"commit:{second}")
    assert second_doc.extra["parents"] == [first]
    assert ["A", "app/store/db.py"] in second_doc.extra["changes"]
    assert ("code:parent", tree.commit_uid(first)) in _edges(second_doc)


def test_headers_keep_every_header_and_its_continuation_lines():
    raw = (b"tree abc\nparent def\nauthor A <a> 1 +0000\ncommitter C <c> 1 +0000\n"
           b"gpgsig -----BEGIN-----\n line two\n -----END-----\nx-custom v\n\nmessage\n")
    assert git_source.headers_of(raw) == [
        (b"tree", b"abc"), (b"parent", b"def"), (b"author", b"A <a> 1 +0000"),
        (b"committer", b"C <c> 1 +0000"), (b"gpgsig", b"-----BEGIN-----\nline two\n-----END-----"),
        (b"x-custom", b"v")]


def test_file_records_carry_gits_mode_and_a_link_its_target(tmp_path):
    root, commits = _landed(tmp_path)
    link = _doc(root, "docs-link#")
    assert link.extra["kind"] == "link" and link.extra["mode"] == "120000"
    assert link.sections == [("", "README.md")]
    assert _doc(root, "app/store/db.py#").extra["mode"] == "100644"



# --------------------------------------------------------------------------
# tags and LFS (operator, 2026-11-29: "Both recommend options")

def _tag(work: Path, name: str, target: str, message: str | None):
    from dulwich.objects import Tag
    from dulwich.repo import Repo
    r = Repo(str(work))
    if message is None:
        r.refs[f"refs/tags/{name}".encode()] = target.encode()
        return target
    t = Tag()
    t.name, t.message = name.encode(), message.encode()
    t.tagger, t.tag_time, t.tag_timezone = b"Tess <t@example.org>", 1_700_100_000, 0
    t.object = (type(r[target.encode()]), target.encode())
    r.object_store.add_object(t)
    r.refs[f"refs/tags/{name}".encode()] = t.id
    return t.id.decode()


def test_every_tag_is_fetched_and_a_record_and_its_commits_too(tmp_path):
    from dulwich.repo import Repo
    work, commits = _origin_repo(tmp_path)
    # a commit on no branch, reached by a tag alone
    r = Repo(str(work))
    side = _commit(work, {"SIDE.md": "side\n"}, "Side work\n", 1_700_090_000)
    r.refs[b"HEAD"] = commits[-1].encode()
    r.refs[b"refs/heads/master"] = commits[-1].encode()
    annotated = _tag(work, "v1.0", commits[-1], "Release 1.0\n")
    _tag(work, "side", side, None)
    server = _Server(work)
    root = tmp_path / "corpus"
    acquire_git.GitUnits(client_factory=server.factory).fetch(
        None, RemoteFile(rel_path=tree.mark_path(commits[-1]), remote="https://github.com/owner/repo#master"),
        root / tree.mark_path(commits[-1]))
    server.httpd.shutdown()
    mark = json.loads((root / tree.mark_path(commits[-1])).read_bytes())
    assert mark["tags"] == {"side": side, "v1.0": annotated}
    keys = set(_refs(root))
    assert f"commit:{side}" in keys                       # reached by the tag alone
    v1 = SOURCE.parse(SOURCE.fetch(_refs_tags(root)["v1.0"]))
    assert v1.uid == tree.tag_uid("v1.0") and v1.title == "v1.0"
    assert v1.sections == [("", "Release 1.0")] and v1.creators == ["Tess <t@example.org>"]
    assert v1.extra["kind"] == "tag" and v1.extra["tag"] == annotated
    assert v1.extra["target"] == commits[-1] and v1.extra["target_type"] == "commit"
    assert [h[0] for h in v1.extra["headers"]] == ["object", "type", "tag", "tagger"]
    assert ("code:tags", tree.commit_uid(commits[-1])) in _edges(v1)
    light = SOURCE.parse(SOURCE.fetch(_refs_tags(root)["side"]))
    assert light.extra["tag"] is None and light.extra["target"] == side and light.raw_hash == \
        hashlib.blake2b(side.encode(), digest_size=16).hexdigest()
    assert SOURCE.origin_of(_refs_tags(root)["side"].locator, 0, root) == "refs/tags/side"


def _refs_tags(root):
    out = {}
    for r in SOURCE.discover(DiscoverState(corpus_root=root)):
        unit = json.loads(r.locator.partition(git_source.LOCATOR_SEP)[2])
        if unit[0] == "t":
            out[unit[1]] = r
    return out


class _LfsServer:
    """git-lfs's Batch API and its downloads, for objects held here."""

    def __init__(self, objects: dict[str, bytes], wrong: bool = False):
        import threading
        from wsgiref.simple_server import WSGIRequestHandler, make_server
        self.objects, self.wrong = objects, wrong

        class Quiet(WSGIRequestHandler):
            def log_message(self, *a):
                pass

        def app(env, start):
            path = env["PATH_INFO"]
            if path == "/batch":
                body = json.loads(env["wsgi.input"].read(int(env.get("CONTENT_LENGTH") or 0)))
                out = []
                for o in body["objects"]:
                    if o["oid"] in self.objects:
                        out.append({**o, "actions": {"download": {"href": f"{self.base}/obj/{o['oid']}"}}})
                    else:
                        out.append({**o, "error": {"code": 404, "message": "Object does not exist"}})
                start("200 OK", [("Content-Type", "application/vnd.git-lfs+json")])
                return [json.dumps({"transfer": "basic", "objects": out}).encode()]
            data = self.objects[path.rsplit("/", 1)[1]]
            start("200 OK", [("Content-Type", "application/octet-stream")])
            return [data[:-1] + b"X" if self.wrong else data]
        self.httpd = make_server("127.0.0.1", 0, app, handler_class=Quiet)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def factory(self, url):
        return f"{self.base}/batch", {}


def _pointer(data: bytes) -> bytes:
    oid = hashlib.sha256(data).hexdigest()
    return f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(data)}\n".encode()


def _lfs_run(tmp_path, held: dict, wrong=False):
    work, commits = _origin_repo(tmp_path)
    big, gone = b"# Big\n\nThe real content.\n", b"never uploaded\n"
    head = _commit(work, {"BIG.md": _pointer(big), "GONE.md": _pointer(gone)}, "LFS\n", 1_700_200_000)
    server, lfs = _Server(work), _LfsServer({hashlib.sha256(big).hexdigest(): big} if held else {}, wrong)
    root = tmp_path / "corpus"
    try:
        acquire_git.GitUnits(client_factory=server.factory, lfs_factory=lfs.factory).fetch(
            None, RemoteFile(rel_path=tree.mark_path(head), remote="https://github.com/owner/repo#master"),
            root / tree.mark_path(head))
    finally:
        server.httpd.shutdown()
        lfs.httpd.shutdown()
    return root, head, big, gone


def test_an_lfs_pointer_is_resolved_to_its_object_checked_by_sha256(tmp_path):
    root, head, big, gone = _lfs_run(tmp_path, held=True)
    assert (root / tree.lfs_path(hashlib.sha256(big).hexdigest())).read_bytes() == big
    assert json.loads((root / tree.mark_path(head)).read_bytes())["lfs_missing"] == [
        hashlib.sha256(gone).hexdigest()]
    doc = _doc(root, "BIG.md#")
    assert [h for h, _ in doc.sections] == ["Big"] and doc.raw_hash == hashlib.blake2b(
        big, digest_size=16).hexdigest()
    assert doc.extra["lfs"] == {"oid": hashlib.sha256(big).hexdigest(), "size": len(big), "held": True}
    assert doc.extra["size"] == len(big)
    missing = _doc(root, "GONE.md#")
    assert missing.extra["lfs"]["held"] is False and [i.code for i in missing.issues] == ["lfs-missing"]
    assert "version https://git-lfs" in missing.sections[0][1]       # the pointer is the record


def test_an_lfs_object_whose_bytes_are_not_the_pointers_is_refused(tmp_path):
    with pytest.raises(TransportError, match="not the pointer's"):
        _lfs_run(tmp_path, held=True, wrong=True)


def test_lfs_pointer_follows_git_lfs_spec():
    data = _pointer(b"x")
    assert tree.lfs_pointer(data) == {"oid": hashlib.sha256(b"x").hexdigest(), "size": 1}
    assert tree.lfs_pointer(b"version https://git-lfs.github.com/spec/v1\nsize 1\n") is None
    assert tree.lfs_pointer(b"plain text\n") is None
