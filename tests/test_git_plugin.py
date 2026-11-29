"""The git plugin (app/plugins/git, app/acquire/git.py; docs/06 §6.8, docs/09
§9.5 "A git collection's record", §9.14, §9.17 `git-commits`). No network:
the tree is a tarball built here, as the forge builds one."""
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

import httpx
import pytest

from app import collections as collections_mod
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
    "app/db.py": DB_PY,
    "app/util.py": UTIL_PY,
    "README.md": README,
    "LICENSE": "GNU AFFERO GENERAL PUBLIC LICENSE\n",
    "logo.png": b"\x89PNG\r\n\x1a\n\x00\x01",
    "broken.py": "def (:\n",
}


def _tarball(files=FILES, commit=COMMIT, link=True) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT,
                      pax_headers={"comment": commit}) as tf:
        top = tarfile.TarInfo("owner-repo-0123456")
        top.type = tarfile.DIRTYPE
        tf.addfile(top)
        for path, body in files.items():
            data = body if isinstance(body, bytes) else body.encode()
            ti = tarfile.TarInfo(f"owner-repo-0123456/{path}")
            ti.size = len(data)
            ti.mode = 0o755 if path.endswith(".sh") else 0o644
            tf.addfile(ti, io.BytesIO(data))
        if link:
            ti = tarfile.TarInfo("owner-repo-0123456/docs-link")
            ti.type = tarfile.SYMTYPE
            ti.linkname = "README.md"
            tf.addfile(ti)
    return buf.getvalue()


class _Transport:
    """Stands in for HttpsTransport: 'downloads' the tarball, counts calls."""

    def __init__(self, payload: bytes):
        self.payload, self.calls = payload, []

    def fetch_one(self, endpoint, remote, dest, resume_from):
        self.calls.append(remote.remote)
        Path(dest).write_bytes(self.payload)
        return len(self.payload)


def _landed(tmp_path, files=FILES) -> Path:
    root = tmp_path / "corpus"
    units = acquire_git.GitUnits(transport=_Transport(_tarball(files)))
    ep = acquire_git.endpoint_for("https://github.com/owner/repo", token=None)
    units.fetch(ep, RemoteFile(rel_path=tree.mark_path(COMMIT), remote=f"tarball/{COMMIT}"),
                root / tree.mark_path(COMMIT))
    return root


def _refs(root):
    return {(r.locator.split("/files/", 1)[1]): r
            for r in SOURCE.discover(DiscoverState(corpus_root=root))}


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
    h = hashlib.blake2b(canonical_json(["app/db.py", "Conn.execute"]), digest_size=8).digest()
    assert tree.native_id("app/db.py", "Conn.execute") == int.from_bytes(h, "big") >> 1
    assert tree.uid("app/db.py", "") == f"git:{tree.native_id('app/db.py', '')}"
    assert tree.native_id("app/db.py", "") != tree.native_id("app/db.py", "connect")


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
    assert pysplit.module_name("app/db.py") == "app.db"
    assert pysplit.module_name("app/hold/__init__.py") == "app.hold"
    assert pysplit.module_name("tools/foo-bar.py") is None
    assert pysplit.split('__all__ = ["a", "b"]\n')[0].all == ["a", "b"]


# --------------------------------------------------------------------------
# acquisition

def test_a_tree_lands_whole_its_mark_last_and_the_tarball_deleted(tmp_path):
    root = _landed(tmp_path)
    mark = json.loads((root / tree.mark_path(COMMIT)).read_bytes())
    paths = [f["path"] for f in mark["files"]]
    assert paths == sorted(paths, key=str.encode) and "app/db.py" in paths
    assert not (root / tree.tree_dir(COMMIT) / acquire_git.TARBALL).exists()
    entry = next(f for f in mark["files"] if f["path"] == "app/db.py")
    data = (root / tree.file_path(COMMIT, "app/db.py")).read_bytes()
    assert data == DB_PY.encode() and entry["git_blob"] == tree.git_blob(data)
    link = next(f for f in mark["files"] if f["path"] == "docs-link")
    assert link["mode"] == "120000"
    assert (root / tree.file_path(COMMIT, "docs-link")).read_bytes() == b"README.md"


def test_a_tarball_of_another_commit_is_refused_and_nothing_held(tmp_path):
    root = tmp_path / "corpus"
    units = acquire_git.GitUnits(transport=_Transport(_tarball(commit="f" * 40)))
    ep = acquire_git.endpoint_for("https://github.com/owner/repo", token=None)
    with pytest.raises(TransportError, match="not 0123456789ab"):
        units.fetch(ep, RemoteFile(rel_path=tree.mark_path(COMMIT)), root / tree.mark_path(COMMIT))
    assert not (root / tree.tree_dir(COMMIT)).exists()


def test_a_path_climbing_out_of_the_tree_is_refused(tmp_path):
    with pytest.raises(TransportError, match="unsafe"):
        _landed(tmp_path, {"../evil.py": "x"})


def test_listing_resolves_the_ref_to_one_tree_unit_and_draws_from_the_budget(monkeypatch):
    seen, drawn = [], []
    monkeypatch.setattr(acquire_git.budget, "acquire_bytes", lambda n: drawn.append(n))

    def handler(request):
        seen.append((str(request.url), request.headers.get("accept")))
        return httpx.Response(200, text=COMMIT + "\n")
    listing = acquire_git.GitListing(
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    ep = acquire_git.endpoint_for("https://github.com/owner/repo", token=None)
    spec = ACQUIRE_REGISTRY["git"]
    got = list(listing.list(ep, spec))
    assert got == [RemoteFile(rel_path=tree.mark_path(COMMIT), remote=f"tarball/{COMMIT}")]
    assert seen == [("https://api.github.com/repos/owner/repo/commits/main",
                     "application/vnd.github.sha")]
    assert drawn == [len(COMMIT) + 1]


def test_the_token_is_read_from_its_file_and_never_in_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire_git.budget, "acquire_bytes", lambda n: None)
    tok = tmp_path / "token"
    tok.write_text("SECRET-TOKEN-123\n")
    auth = []

    def handler(request):
        auth.append(request.headers.get("authorization"))
        return httpx.Response(404, text="Not Found")
    ep = acquire_git.endpoint_for("https://github.com/owner/repo", token=tok)
    with pytest.raises(TransportError) as e:
        acquire_git.resolve_ref(ep, "main", client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler)))
    assert auth == ["Bearer SECRET-TOKEN-123"] and "SECRET" not in str(e.value)


def test_a_sha256_repository_is_refused(monkeypatch):
    monkeypatch.setattr(acquire_git.budget, "acquire_bytes", lambda n: None)
    ep = acquire_git.endpoint_for("https://github.com/owner/repo", token=None)
    with pytest.raises(TransportError, match="SHA-256"):
        acquire_git.resolve_ref(ep, "main", client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text="a" * 64))))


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
    root = _landed(tmp_path)
    refs = list(SOURCE.discover(DiscoverState(corpus_root=root)))
    ids = [int(r.native_id) for r in refs]
    assert ids == sorted(ids)
    keys = set(_refs(root))
    assert {"app/db.py#", "app/db.py#connect", "app/db.py#Conn", "app/db.py#Conn.execute",
            "app/db.py#Conn.close~2", "README.md#", "logo.png#", "broken.py#"} <= keys
    assert "app/util.py#helper" in keys


def test_discover_reads_nothing_before_the_mark_lands(tmp_path):
    root = _landed(tmp_path)
    (root / tree.mark_path(COMMIT)).unlink()
    assert list(SOURCE.discover(DiscoverState(corpus_root=root))) == []


def test_origin_is_path_and_qualname_without_commit_or_line(tmp_path):
    root = _landed(tmp_path)
    r = _refs(root)
    assert SOURCE.origin_of(r["app/db.py#Conn.execute"].locator, 0, root) == "app/db.py#Conn.execute"
    assert SOURCE.origin_of(r["README.md#"].locator, 0, root) == "README.md"


def test_a_symbol_record(tmp_path):
    root = _landed(tmp_path)
    doc = _doc(root, "app/db.py#Conn.execute")
    data = DB_PY.encode()
    assert doc.uid == tree.uid("app/db.py", "Conn.execute")
    assert doc.title == "app.db.Conn.execute" and doc.keys == ["py:app.db.Conn.execute"]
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
    root = _landed(tmp_path)
    hashes = {_doc(root, k).raw_hash for k in _refs(root) if k.startswith("app/db.py#")}
    assert len(hashes) == 1


def test_markdown_binary_and_unparsable_files(tmp_path):
    root = _landed(tmp_path)
    md = _doc(root, "README.md#")
    assert md.title == "README.md" and [h for h, _ in md.sections] == ["Louise", "Install"]
    assert md.extra["kind"] == "file" and md.keys == []
    png = _doc(root, "logo.png#")
    assert png.sections == [] and png.extra["kind"] == "binary"
    assert png.extra["git_blob"] == tree.git_blob(FILES["logo.png"])
    bad = _doc(root, "broken.py#")
    assert bad.extra["kind"] == "file" and [i.code for i in bad.issues] == ["py-syntax"]


def test_parse_is_deterministic(tmp_path):
    root = _landed(tmp_path)
    for k in ("app/db.py#", "app/db.py#connect", "README.md#"):
        assert _doc(root, k) == _doc(root, k)


# --------------------------------------------------------------------------
# relations (09 §9.14)

def _edges(doc):
    return {(e.type, e.to) for e in SOURCE.relations(doc)}


def test_imports_resolve_to_the_trees_own_modules_and_symbols(tmp_path):
    root = _landed(tmp_path)
    mod = _doc(root, "app/db.py#")
    assert dict(mod.extra["imports"]) == {
        "os": "py:os",
        "app.util": tree.uid("app/util.py", ""),
        "app.util.helper": tree.uid("app/util.py", "helper"),
    }
    assert ("code:imports", tree.uid("app/util.py", "helper")) in _edges(mod)


def test_calls_resolve_where_the_file_makes_it_deterministic(tmp_path):
    root = _landed(tmp_path)
    f = _doc(root, "app/db.py#connect")
    calls = dict(f.extra["calls"])
    assert calls["h"] == tree.uid("app/util.py", "helper")             # from .util import helper as h
    assert calls["util.join"] == tree.uid("app/util.py", "join")        # from . import util
    assert calls["os.path.join"] == "py:os.path.join"                   # outside the tree
    m = _doc(root, "app/db.py#Conn.execute")
    mc = dict(m.extra["calls"])
    assert mc["self.close"] == tree.uid("app/db.py", "Conn.close")
    assert mc["len"] == "py:builtins.len"
    edges = _edges(m)
    assert ("code:member-of", tree.uid("app/db.py", "Conn")) in edges
    assert ("code:member-of", tree.uid("app/db.py", "")) in _edges(f)


def test_a_call_on_a_local_value_makes_no_edge():
    text = "def f(x):\n    x.go()\n    g = make()\n    g()\n"
    u = pysplit.split(text)[1]
    ti = tree.TreeIndex(commit=COMMIT, files={"m.py": {}}, modules={"m": "m.py"})
    fi = tree.index_file("m.py", text.encode())
    got = [tree.resolve_call(ti, fi, w, cls=None, local={}) for w in pysplit.calls_of(u.node)]
    assert got == [None, None, None]


def test_a_file_is_split_once_for_all_its_records(tmp_path, monkeypatch):
    root = _landed(tmp_path)
    refs = [r for k, r in _refs(root).items() if k.startswith("app/db.py#")]
    calls = []
    real = pysplit.split
    monkeypatch.setattr(pysplit, "split", lambda t: calls.append(1) or real(t))
    git_source._files.clear()
    for r in refs:
        SOURCE.parse(SOURCE.fetch(r))
    assert len(refs) == 6 and len(calls) == 1
