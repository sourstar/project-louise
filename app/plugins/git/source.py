"""GitSource — CorpusSource over one repository at one commit (docs/06 §6.8;
docs/09 §9.5 "A git collection's record"; docs/notes/code-collections.md).

ONE RECORD PER FILE, AND ONE PER PYTHON SYMBOL: a `.py` file `ast` parses
gives its module, its top-level functions and classes, and their methods
(app/plugins/git/pysplit.py), each line of the file in exactly one of them;
every other file is one record, the whole file; a binary file is a record
with no text, verifiable through its blob id. The relations are the
dependency graph: `code:imports`, `code:calls`, `code:member-of`.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the
plugin. GIT'S OWN OBJECTS, fetched over git's smart HTTP protocol by dulwich
into a bare repository in the corpus (app/acquire/git.py; operator,
2026-11-29: "1A"): every blob, tree and commit exactly as git stores them,
and the whole history the followed ref reaches. Not the alternatives:
  * the forge's tarball is `git archive`'s rendition — it drops
    `export-ignore` files, applies `export-subst`, eol and filter attributes
    and leaves submodules out — so it holds less than the source;
  * a `git clone` subprocess moves bytes outside the transfer budget
    (invariant 5);
  * the forge's per-file API is a request per file and the forge's alone.
`origin_hash` is BLAKE2b-128 of the unit's bytes as git stores them (a
file's blob, a commit object), and `extra.git_blob` / `extra.commit` are
git's own ids of them, so a verifier checks a record with `git cat-file` in
any clone. Issues and pull requests are not in a repository: another
origin, a collection of its own later (operator, 2026-11-29).

WHAT IS KEPT (operator, 2026-11-29: "we get all the source provides"):
every entry of the run's tree — a file, an executable, a symbolic link (its
target), a submodule (the commit it pins; its contents are another
repository), a binary, a Git LFS pointer read as its LFS object — with
git's mode; EVERY TAG and the commits it reaches; and EVERY COMMIT of the
history ("2A"): its message, its author and committer, every header as stored
(signatures and merge tags included) and what it changed. The tree states
no author, date, subject or language for a file, so those are empty; what
the source states about a symbol — decorators, bases, signature, `__all__`,
the names it imports and calls — is in `extra`. Comments and docstrings stay
in the code they belong to.
"""
from __future__ import annotations

import ast
import hashlib
import json
import threading
import unicodedata
from pathlib import Path

from app.format import chunking
from app.engines.backend import OriginForm, Template
from app.plugins.deposit.source import fixed_layer, sections_of_text

from ..base import (PROTOCOL_VERSION, CanonicalDoc, DiscoverState, DocRef, Edge, Erasure, Issue,
                    LicenseClass, Modality, Mutability, PrivacyClass, RawDoc,
                    UnindexableDocument)
from . import pysplit, tree

KIND_FILE, KIND_BINARY, KIND_LINK, KIND_SUBMODULE, KIND_COMMIT, KIND_TAG = (
    "file", "binary", "link", "submodule", "commit", "tag")
#: 09 §9.5: `extra`'s keys, every one on every record, null where it does
#: not apply; fixed for the collection's life. The file's and symbol's,
#: then the commit's (operator, 2026-11-29: "2A", every commit a record)
EXTRA_KEYS = ("path", "kind", "qualname", "lines", "git_blob", "mode", "size", "decorators",
              "bases", "signature", "all", "imports", "calls",
              "lfs", "commit", "tree", "parents", "author", "committer", "encoding", "headers", "changes",
              "tag", "target", "target_type", "tagger")
#: the relation types (09 §9.14, amended 2026-11-29)
IMPORTS, CALLS, MEMBER_OF, PARENT, TAGS = ("code:imports", "code:calls", "code:member-of",
                                          "code:parent", "code:tags")
#: a locator is the run's mark path, LOCATOR_SEP, the unit as compact JSON:
#: `["f", <path>, <qualname>]` for a file or symbol, `["c", <commit>]`,
#: `["t", <tag name>]`
LOCATOR_SEP = ".json#"
MARKDOWN = (".md", ".markdown")
#: a file's records, computed once for all of them (`_py_doc`): keyed on
#: (commit, path, the file's hash), bounded by the text held
FILE_CACHE_BYTES = 64 * 1024 * 1024
_files: dict[tuple, dict] = {}
_files_size: dict[tuple, int] = {}
_files_bytes = 0
_files_lock = threading.Lock()

ISSUES = {
    "py-syntax": "a .py file Python's ast refuses; kept as one record, the whole file",
    "commit-encoding": "a commit's text is not in the encoding it names; read as Latin-1, byte for byte",
    "lfs-missing": "the LFS server says it does not hold the object this pointer names; the pointer is the record",
}


def origin_hash(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=16).hexdigest()


def clean(text: str) -> str:
    """09 §9.5's text: NFC, LF newlines, no trailing whitespace on a line;
    leading and trailing blank lines dropped, indentation kept."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _extra(path: str | None, kind: str, qualname: str | None, lines: list[int] | None,
           entry: dict, **more) -> dict:
    out = dict.fromkeys(EXTRA_KEYS)
    mode = entry.get("mode")
    lfs = entry.get("lfs")
    out.update(path=path, kind=kind, qualname=qualname, lines=lines,
               git_blob=entry.get("git_blob"), mode=f"{mode:06o}" if isinstance(mode, int) else None,
               size=entry.get("size"),
               lfs={"oid": lfs["oid"], "size": lfs["size"], "held": not lfs.get("missing")} if lfs else None)
    out.update(more)
    return out


class GitSource:
    source_id = tree.SOURCE_ID
    protocol_version = PROTOCOL_VERSION
    #: 1 (2026-11-29): the first; no collection made from it yet
    PARSER_VERSION = 1
    ISSUES = ISSUES
    EXTRA_KEYS = EXTRA_KEYS
    LOCATOR_SEP = LOCATOR_SEP
    #: 06 §6.8: any licence a repository states is yellow (green is PD/CC0
    #: alone); the terms are its LICENSE at the first commit, byte-exact
    license_class = LicenseClass.YELLOW
    #: the repository's owner and its LICENSE's credit line are the
    #: collection's, written by the recipe (06 §6.8); these are the defaults
    corpus_provider = "the repository's authors"
    corpus_attribution = "The repository's authors, under the licence its LICENSE file states."
    corpus_license = None
    #: never-share by default, the side that publishes nothing: Louise's own
    #: repository is private (operator, 2026-11-29), and a recipe may tighten
    #: a class, never loosen it (06 §6.1). Sharing a PUBLIC repository's
    #: collection waits for a declaration that tells the two apart (the
    #: forge's own `private` flag), not added before it is needed
    privacy_class = PrivacyClass.NEVER_SHARE
    modality = Modality.TEXT
    erasure = Erasure.APPEND_ONLY
    #: a commit never changes; a symbol's body changing is a new snapshot
    mutability = Mutability.IMMUTABLE
    chunking_profile = chunking.FIXED
    backend = (OriginForm("each file of the tree at a commit, from the forge's tarball",
                          Template.MEMBER),)
    #: git keeps every commit (06 §6.2)
    origin_versions = "history"
    native_id_order = "numeric"
    #: one `fixed` layer, its window sized to the encoder's context, as the
    #: deposit's (06 §6.7, §6.8): a symbol is mostly one window
    default_layers: list = [fixed_layer(512)]
    default_slicing: dict = {"keys": [], "unknown": "all", "shard_records": 5000,
                             "order": "numeric"}
    default_facets: list = [
        {"field": "extra.kind", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.path", "kind": "tree", "separator": "/", "authority": None},
    ]

    # -- the corpus ----------------------------------------------------------

    @staticmethod
    def commit_of(root: Path, snapshot: str | None) -> str | None:
        """The run a scan reads: the one the snapshot pins, else the newest
        run landed whole (its mark there)."""
        runs = Path(root) / tree.RUNS
        if snapshot and tree.is_commit(snapshot):
            return snapshot if (Path(root) / tree.mark_path(snapshot)).is_file() else None
        if not runs.is_dir():
            return None
        marks = [(m.stat().st_mtime_ns, m.stem) for m in runs.glob("*.json") if tree.is_commit(m.stem)]
        return max(marks)[1] if marks else None

    @staticmethod
    def _loc(root: Path, commit: str, unit: list) -> str:
        return str(Path(root) / tree.mark_path(commit))[:-len(".json")] + LOCATOR_SEP + \
            json.dumps(unit, ensure_ascii=False, separators=(",", ":"))

    def discover(self, state: DiscoverState):
        """Every record of the run, in native-id order: one per file of the
        commit's tree, and for a parsed `.py` one per symbol beside its
        module's; and one per COMMIT of the history the run reaches. A
        collision of two identities on one id is refused (09 §9.5)."""
        root = Path(state.corpus_root)
        commit = self.commit_of(root, state.snapshot)
        if commit is None:
            return
        ti = tree.index(root, commit)
        refs: dict[int, list] = {}

        def put(n: int, unit: list):
            if n in refs and refs[n] != unit:
                raise tree.GitIdCollision(f"git:{n} is the id of both {refs[n]} and {unit}; "
                                          f"refused (09 §9.5)")
            refs[n] = unit
        for path in ti.files:
            for qualname in ti.qualnames.get(path, [""]):
                put(tree.native_id(path, qualname), ["f", path, qualname])
        repo = tree.open_repo(root)
        tags = tree.read_mark(Path(root) / tree.mark_path(commit)).get("tags") or {}
        heads = [commit] + [t for t in (tree.peel(repo, sha) for sha in tags.values()) if t]
        seen: set[str] = set()
        for head in heads:                      # the followed ref's history, and every tag's
            for sha in tree.history(repo, head):
                if sha not in seen:
                    seen.add(sha)
                    put(tree.commit_native_id(sha), ["c", sha])
        for name in tags:
            put(tree.tag_native_id(name), ["t", name])
        for n in sorted(refs):
            unit = refs[n]
            size = ti.files[unit[1]].get("size") if unit[0] == "f" else None
            yield DocRef(source_id=self.source_id, native_id=str(n),
                         locator=self._loc(root, commit, unit), size=size)

    def _where(self, locator: str) -> tuple[Path, str, list]:
        """(corpus root, the run's commit, the unit) of a locator."""
        mark, sep, unit = str(locator).partition(LOCATOR_SEP)
        p = Path(mark + ".json")
        if not sep or p.parent.name != tree.RUNS or not tree.is_commit(p.stem):
            raise UnindexableDocument(f"{locator}: not a unit of a git run in the corpus")
        return p.parent.parent, p.stem, json.loads(unit)

    def origin_of(self, locator: str, native_id, base) -> str:
        """09 §9.5's `origin`: `<path>` or `<path>#<qualname>` for a file or
        symbol — the path in the tree, no commit, no line: resolved in the
        snapshot's run — and `commit/<id>` for a commit, which git names
        by its own id in any clone."""
        _root, _commit, unit = self._where(locator)
        if unit[0] == "c":
            return f"commit/{unit[1]}"
        if unit[0] == "t":
            return f"refs/tags/{unit[1]}"
        _, path, qualname = unit
        return f"{path}#{qualname}" if qualname else path

    def fetch(self, ref: DocRef) -> RawDoc:
        """The unit's bytes as git stores them: the FILE's blob (shared by
        every record of the file, 09 §9.5), or the commit object's own
        bytes. `origin_hash` covers them."""
        root, commit, unit = self._where(ref.locator)
        repo = tree.open_repo(root)
        try:
            if unit[0] == "c":
                data = repo[unit[1].encode("ascii")].as_raw_string()
            elif unit[0] == "t":
                data = self._tag_bytes(root, commit, unit[1])
            else:
                ti = tree.index(root, commit)
                entry = ti.files[unit[1]]
                data = b"" if entry["mode"] == tree.MODE_GITLINK else ti.text(root, unit[1])
        except (KeyError, ValueError) as e:
            raise UnindexableDocument(f"{unit}: not held in the repository ({type(e).__name__})") from e
        return RawDoc(ref=ref, raw_hash=origin_hash(data), data=data)

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        root, commit, unit = self._where(raw.ref.locator)
        uid = f"{self.source_id}:{raw.ref.native_id}"
        if unit[0] == "c":
            return self._commit_doc(uid, tree.open_repo(root), unit[1], raw)
        if unit[0] == "t":
            return self._tag_doc(uid, root, commit, unit[1], raw)
        _, path, qualname = unit
        data = raw.data if raw.data is not None else b""
        ti = tree.index(root, commit)
        entry = ti.files.get(path) or {}
        if entry.get("mode") == tree.MODE_GITLINK:
            return self._doc(uid, path, [], [], _extra(path, KIND_SUBMODULE, None, None, entry), raw)
        if entry.get("mode") == tree.MODE_LINK:
            target = data.decode("utf-8", "replace")
            return self._doc(uid, path, [("", target)] if target else [], [],
                             _extra(path, KIND_LINK, None, None, entry), raw)
        lfs_issue = [Issue("lfs-missing", path)] if (entry.get("lfs") or {}).get("missing") else []
        if tree.is_binary(data):
            return self._doc(uid, path, [], [], _extra(path, KIND_BINARY, None, None, entry), raw)
        text = data.decode("utf-8").removeprefix("\ufeff")
        if path.endswith(".py"):
            records = self._file_records(path, text, ti, entry, raw)
            if records is not None:
                fields = records.get(qualname)
                if fields is None:
                    raise UnindexableDocument(f"{path}#{qualname}: no such symbol in the file at this run")
                title, sections, keys, extra = fields
                return self._doc(uid, title, sections, keys, dict(extra), raw)
            issues = [Issue("py-syntax", path)]
        else:
            issues = []
        if qualname:
            raise UnindexableDocument(f"{path}#{qualname}: the file no longer parses into symbols")
        sections = (sections_of_text(text) if path.lower().endswith(MARKDOWN)
                    else [("", clean(text))] if clean(text) else [])
        sections = [(h, clean(b)) for h, b in sections]
        n_lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        return self._doc(uid, path, sections, [],
                         _extra(path, KIND_FILE, None, [1, max(n_lines, 1)], entry), raw,
                         issues + lfs_issue)

    @staticmethod
    def _tag_bytes(root: Path, commit: str, name: str) -> bytes:
        """An annotated tag's object as git stores it; a lightweight tag's
        is what its ref states, the object id it names (ASCII, no LF)."""
        tags = tree.read_mark(Path(root) / tree.mark_path(commit)).get("tags") or {}
        sha = tags[name]
        from dulwich.objects import Tag
        obj = tree.open_repo(root)[sha.encode("ascii")]
        return obj.as_raw_string() if isinstance(obj, Tag) else sha.encode("ascii")

    def _tag_doc(self, uid, root: Path, commit: str, name: str, raw: RawDoc) -> CanonicalDoc:
        """A tag's record (09 §9.5): the name, what it names, and for an
        annotated tag its tagger, message and every header as stored."""
        from dulwich.objects import Tag
        repo = tree.open_repo(root)
        sha = (tree.read_mark(Path(root) / tree.mark_path(commit)).get("tags") or {})[name]
        obj = repo[sha.encode("ascii")]
        if isinstance(obj, Tag):
            message = clean(obj.message.decode("utf-8", "replace"))
            tagger = None
            if obj.tagger:
                tagger = {"ident": obj.tagger.decode("utf-8", "replace"), "time": int(obj.tag_time),
                          "tz": "-0000" if obj._tag_timezone_neg_utc and obj.tag_timezone == 0
                          else _tz(obj.tag_timezone)}
            target, ttype = obj.object[1].decode("ascii"), obj.object[0].type_name.decode("ascii")
            extra = _extra(None, KIND_TAG, None, None, {}, tag=sha, target=target, target_type=ttype,
                           tagger=tagger, headers=[[k.decode("utf-8", "replace"), v.decode("utf-8", "replace")]
                                                   for k, v in headers_of(raw.data)])
            date = _day(obj.tag_time, obj.tag_timezone) if obj.tagger else None
            creators = [tagger["ident"]] if tagger else []
        else:
            message, date, creators = "", None, []
            extra = _extra(None, KIND_TAG, None, None, {}, tag=None, target=sha,
                           target_type=obj.type_name.decode("ascii"))
        return self._doc(uid, name, [("", message)] if message else [], [f"git-tag:{name}"], extra, raw,
                         creators=creators, date=date)

    def _commit_doc(self, uid, repo, sha: str, raw: RawDoc) -> CanonicalDoc:
        """A commit's record (09 §9.5 "A git collection's record"): what the
        commit object states, every header, and the paths it changed
        against its first parent (all of its tree for a root commit)."""
        c = repo[sha.encode("ascii")]
        enc = (c.encoding or b"utf-8").decode("ascii", "replace")
        issues: list[Issue] = []

        def text(b: bytes) -> str:
            try:
                return b.decode(enc)
            except (UnicodeDecodeError, LookupError):
                issues.append(Issue("commit-encoding", f"{sha}: not {enc}; read as Latin-1"))
                return b.decode("latin-1")

        def who(ident: bytes, t: int, tz: int, neg: bool) -> dict:
            return {"ident": text(ident), "time": int(t), "tz": "-0000" if neg and tz == 0 else _tz(tz)}
        message = text(c.message)
        author = who(c.author, c.author_time, c.author_timezone, c._author_timezone_neg_utc)
        committer = who(c.committer, c.commit_time, c.commit_timezone, c._commit_timezone_neg_utc)
        extra = _extra(None, KIND_COMMIT, None, None, {},
                       commit=sha, tree=c.tree.decode("ascii"),
                       parents=[p.decode("ascii") for p in c.parents],
                       author=author, committer=committer,
                       encoding=c.encoding.decode("ascii", "replace") if c.encoding else None,
                       headers=[[text(k), text(v)] for k, v in headers_of(raw.data)],
                       changes=_changes(repo, c))
        title = clean(message.split("\n", 1)[0])
        body = clean(message)
        return self._doc(uid, title, [("", body)] if body else [], [f"git-commit:{sha}"], extra, raw,
                         issues, creators=[author["ident"]], date=_day(c.author_time, c.author_timezone))

    def _file_records(self, path, text, ti, entry, raw) -> dict | None:
        """Every record of a Python file, {qualname: fields}, computed once
        for all of them and cached on (commit, path, the file's hash) — the
        file is split once, never once per record. None where `ast` refuses
        the file (it is then one record, the whole file)."""
        global _files_bytes
        key = (ti.commit, path, raw.raw_hash)
        with _files_lock:
            if key in _files:
                return _files[key]
        try:
            units = pysplit.split(text)
        except (SyntaxError, ValueError):
            units = None
        got = None if units is None else \
            {u.qualname: self._py_fields(path, text, u, ti, entry) for u in units}
        with _files_lock:
            _files[key] = got
            _files_size[key] = len(text)
            _files_bytes += len(text)
            while _files_bytes > FILE_CACHE_BYTES and len(_files) > 1:
                old = next(iter(_files))
                _files_bytes -= _files_size.pop(old, 0)
                del _files[old]
        return got

    def _py_fields(self, path, text, unit, ti, entry):
        """One unit's record fields, computed once per file (the file is
        parsed once for all its records, never once per record)."""
        qualname = unit.qualname
        module = pysplit.module_name(path)
        fi = ti.py.get(path) or tree.index_file(path, text.encode("utf-8"))
        imports = calls = None
        if unit.kind == pysplit.KIND_MODULE:
            imports = [[w, to] for w, to in self._imports(ti, path, module, text)]
        elif unit.kind in (pysplit.KIND_FUNCTION, pysplit.KIND_METHOD):
            calls = self._calls(ti, fi, unit, module)
        body = clean(pysplit.text_of(text, unit))
        dotted = ".".join(p for p in (module, qualname) if p) if module else None
        title = (f"{module}.{qualname}" if module and qualname else
                 (path if not qualname else f"{path}:{qualname}"))
        keys = [f"py:{dotted}"] if dotted else []
        kind = unit.kind
        extra = _extra(path, kind, qualname or None, unit.span, entry,
                       decorators=unit.decorators if kind != pysplit.KIND_MODULE else None,
                       bases=unit.bases if kind == pysplit.KIND_CLASS else None,
                       signature=unit.signature,
                       all=unit.all if kind == pysplit.KIND_MODULE else None,
                       imports=imports, calls=calls)
        return title, [("", body)] if body else [], keys, extra

    @staticmethod
    def _imports(ti, path, module, text) -> list[tuple[str, str]]:
        """Each module-level import, as written (`module` or `module.name`),
        with its `to` (06 §6.8), in file order, once each."""
        tree_ = ast.parse(text)
        out: dict[str, str] = {}
        for mod, name, _bound in pysplit.imports_of(tree_, tree._package_of(path, module)):
            written = mod if name is None else f"{mod}.{name}"
            out.setdefault(written, tree.resolve_import(ti, mod, name))
        return list(out.items())

    @staticmethod
    def _calls(ti, fi, unit, module) -> list[list[str]]:
        """Each callee the body names, as written, with its `to`; a call
        that makes no edge (a local value: dynamic) is not listed."""
        package = tree._package_of(fi.path, module)
        local = {bound: (m, n) for m, n, bound in pysplit.local_imports(unit.node, package)}
        cls = unit.qualname.split(".")[0] if unit.kind == pysplit.KIND_METHOD else None
        out = []
        for written in pysplit.calls_of(unit.node):
            to = tree.resolve_call(ti, fi, written, cls=cls, local=local)
            if to is not None:
                out.append([written, to])
        return out

    def _doc(self, uid, title, sections, keys, extra, raw, issues=(), *, creators=(),
             date=None) -> CanonicalDoc:
        return CanonicalDoc(uid=uid, title=title, creators=list(creators), language="und", date=date,
                            subjects=[], keys=list(keys), extra=extra,
                            sections=[tuple(s) for s in sections], raw_hash=raw.raw_hash,
                            issues=list(issues))

    # -- relations (09 §9.14) ------------------------------------------------

    def relations(self, doc: CanonicalDoc):
        """The dependency graph, from what the record's own fields state:
        its imports and calls with their `to`, and its place in its module
        and class (`member-of`, computed from the path and qualname)."""
        x = doc.extra or {}
        seen: set[tuple[str, str]] = set()

        def edge(to, kind):
            if to and (kind, to) not in seen and to != doc.uid:
                seen.add((kind, to))
                return Edge(to=to, type=kind)
            return None

        for _written, to in x.get("imports") or []:
            if (e := edge(to, IMPORTS)):
                yield e
        for _written, to in x.get("calls") or []:
            if (e := edge(to, CALLS)):
                yield e
        for parent in x.get("parents") or []:
            if (e := edge(tree.commit_uid(parent), PARENT)):
                yield e
        if x.get("kind") == KIND_TAG and x.get("target_type") == "commit":
            if (e := edge(tree.commit_uid(x["target"]), TAGS)):
                yield e
        path, qualname, kind = x.get("path"), x.get("qualname"), x.get("kind")
        if path and qualname and kind in (pysplit.KIND_FUNCTION, pysplit.KIND_CLASS):
            if (e := edge(tree.uid(path, ""), MEMBER_OF)):
                yield e
        elif path and qualname and kind == pysplit.KIND_METHOD:
            if (e := edge(tree.uid(path, qualname.split(".")[0]), MEMBER_OF)):
                yield e


def _tz(offset: int) -> str:
    """git's own `+HHMM`/`-HHMM` of an offset in seconds."""
    sign = "-" if offset < 0 else "+"
    m = abs(int(offset)) // 60
    return f"{sign}{m // 60:02d}{m % 60:02d}"


def _day(t: int, tz: int) -> str:
    """The author's day, in the author's own time zone (09 §9.5 `date`)."""
    import datetime as dt
    return dt.datetime.fromtimestamp(int(t), dt.timezone(dt.timedelta(seconds=int(tz)))).strftime("%Y-%m-%d")


def _changes(repo, c) -> list[list[str]]:
    """`[[<status>, <path>], …]` — what the commit changed against its first
    parent, git's own letters (A added, D deleted, M modified), a rename as
    a deletion and an addition (no similarity guessed), sorted by path."""
    from dulwich.diff_tree import tree_changes
    base = repo[c.parents[0]].tree if c.parents else None
    out = []
    for ch in tree_changes(repo.object_store, base, c.tree):
        kind = {"add": "A", "delete": "D", "modify": "M"}.get(ch.type, "M")
        path = (ch.new.path if ch.new and ch.new.path else ch.old.path).decode("utf-8", "replace")
        out.append([kind, path])
    return sorted(out, key=lambda e: (e[1].encode(), e[0]))


def headers_of(raw: bytes) -> list[tuple[bytes, bytes]]:
    """EVERY header of a commit object, in the order git stored them —
    tree, parent, author, committer, encoding, mergetag, gpgsig and any
    other — each value with its continuation lines joined by LF (git's own
    format: a continuation line starts with one space)."""
    head = raw.split(b"\n\n", 1)[0]
    out: list[tuple[bytes, bytes]] = []
    for line in head.split(b"\n"):
        if line.startswith(b" ") and out:
            k, v = out[-1]
            out[-1] = (k, v + b"\n" + line[1:])
        elif line:
            k, _, v = line.partition(b" ")
            out.append((k, v))
    return out
