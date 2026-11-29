"""GitSource — CorpusSource over one repository at one commit (docs/06 §6.8;
docs/09 §9.5 "A git collection's record"; docs/notes/code-collections.md).

ONE RECORD PER FILE, AND ONE PER PYTHON SYMBOL: a `.py` file `ast` parses
gives its module, its top-level functions and classes, and their methods
(app/plugins/git/pysplit.py), each line of the file in exactly one of them;
every other file is one record, the whole file; a binary file is a record
with no text, verifiable through its blob id. The relations are the
dependency graph: `code:imports`, `code:calls`, `code:member-of`.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the
plugin. The repository's tree at a commit, taken as the FORGE'S TARBALL OF
THAT COMMIT through the platform's HTTPS client (app/acquire/git.py), not a
`git clone` and not the forge's per-file API:
  * a clone is a subprocess outside the transfer budget (invariant 5) and
    carries the whole history, which no record reads;
  * the API is one request per file;
  * the tarball is one request, drawn from the budget, holding every file
    of the commit byte-exact.
The tarball's own bytes are not stable (the forge recompresses it), so
nothing hashes it: `origin_hash` is over each FILE's bytes, and
`extra.git_blob` is git's own id of the file, so a verifier checks a record
with `git cat-file` in any clone, without the forge. Issues and pull
requests are not in a tree: another origin, a collection of its own later
(operator, 2026-11-29).

WHAT IS KEPT: every file of the tree. The tree states no author, date,
subject or language for a file, so those are empty (`creators`, `subjects`
`[]`, `date` null, `lang` "und"); what the source states about a symbol —
its decorators, bases, signature, `__all__`, the names it imports and calls
— is in `extra`. Comments and docstrings stay in the code they belong to.
"""
from __future__ import annotations

import ast
import hashlib
import threading
import unicodedata
from pathlib import Path

from app import chunking
from app.backend import OriginForm, Template
from app.plugins.deposit.source import fixed_layer, sections_of_text

from ..base import (PROTOCOL_VERSION, CanonicalDoc, DiscoverState, DocRef, Edge, Erasure, Issue,
                    LicenseClass, Modality, Mutability, PrivacyClass, RawDoc,
                    UnindexableDocument)
from . import pysplit, tree

KIND_FILE, KIND_BINARY = "file", "binary"
#: 09 §9.5: `extra`'s keys, every one on every record, null where it does
#: not apply; fixed for the collection's life
EXTRA_KEYS = ("path", "kind", "qualname", "lines", "git_blob", "size", "decorators", "bases",
              "signature", "all", "imports", "calls")
#: the relation types (09 §9.14, amended 2026-11-29)
IMPORTS, CALLS, MEMBER_OF = "code:imports", "code:calls", "code:member-of"
#: a locator is the file's absolute path, LOCATOR_SEP, the qualified name
LOCATOR_SEP = "#"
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


def _extra(path: str, kind: str, qualname: str | None, lines: list[int] | None,
           entry: dict, **more) -> dict:
    out = dict.fromkeys(EXTRA_KEYS)
    out.update(path=path, kind=kind, qualname=qualname, lines=lines,
               git_blob=entry.get("git_blob"), size=entry.get("size"))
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
        """The tree a scan reads: the run the snapshot pins, else the newest
        tree landed whole (its mark there)."""
        trees = Path(root) / tree.TREES
        if snapshot and tree.is_commit(snapshot):
            return snapshot if (trees / snapshot / tree.MARK).is_file() else None
        if not trees.is_dir():
            return None
        marks = [(m.stat().st_mtime_ns, d.name) for d in trees.iterdir()
                 if tree.is_commit(d.name) and (m := d / tree.MARK).is_file()]
        return max(marks)[1] if marks else None

    def discover(self, state: DiscoverState):
        """Every record of the tree, in native-id order: one per file, and
        for a parsed `.py` one per symbol beside its module's. A collision
        of two identities on one id is refused (09 §9.5)."""
        root = Path(state.corpus_root)
        commit = self.commit_of(root, state.snapshot)
        if commit is None:
            return
        ti = tree.index(root, commit)
        refs: dict[int, tuple[str, str]] = {}
        for path in ti.files:
            for qualname in ti.qualnames.get(path, [""]):
                n = tree.native_id(path, qualname)
                if n in refs and refs[n] != (path, qualname):
                    raise tree.GitIdCollision(f"git:{n} is the id of both {refs[n]} and "
                                              f"{(path, qualname)}; refused (09 §9.5)")
                refs[n] = (path, qualname)
        for n in sorted(refs):
            path, qualname = refs[n]
            entry = ti.files[path]
            loc = str(root / tree.file_path(commit, path)) + LOCATOR_SEP + qualname
            yield DocRef(source_id=self.source_id, native_id=str(n), locator=loc,
                         size=entry.get("size"))

    def origin_of(self, locator: str, native_id, base) -> str:
        """09 §9.5's `origin`: `<path>` or `<path>#<qualname>`, the path in
        the tree — no commit, no line: resolved in the snapshot's run."""
        file_part, _, qualname = str(locator).partition(LOCATOR_SEP)
        rel = Path(file_part).resolve().relative_to(Path(base).resolve()).as_posix()
        _trees, _commit, _files, path = rel.split("/", 3)
        return f"{path}{LOCATOR_SEP}{qualname}" if qualname else path

    def fetch(self, ref: DocRef) -> RawDoc:
        """The FILE's bytes: the unit the parser consumes and `origin_hash`
        covers, shared by every record of the file (09 §9.5)."""
        file_part = ref.locator.partition(LOCATOR_SEP)[0]
        p = Path(file_part)
        try:
            data = p.read_bytes()
        except OSError as e:
            raise UnindexableDocument(f"{p.name}: {type(e).__name__}: {e}") from e
        return RawDoc(ref=ref, raw_hash=origin_hash(data), path=p, data=data)

    def _where(self, locator: str) -> tuple[Path, str, str, str]:
        """(corpus root, commit, path in the tree, qualname) of a locator."""
        file_part, _, qualname = locator.partition(LOCATOR_SEP)
        p = Path(file_part)
        parts = p.parts
        for i in range(len(parts) - 2, 0, -1):
            if parts[i] == tree.FILES and tree.is_commit(parts[i - 1]) \
                    and i >= 2 and parts[i - 2] == tree.TREES:
                root = Path(*parts[:i - 2])
                return root, parts[i - 1], "/".join(parts[i + 1:]), qualname
        raise UnindexableDocument(f"{locator}: not a file of a git tree in the corpus")

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        root, commit, path, qualname = self._where(raw.ref.locator)
        data = raw.data if raw.data is not None else Path(raw.path).read_bytes()
        ti = tree.index(root, commit)
        entry = ti.files.get(path) or {}
        uid = f"{self.source_id}:{raw.ref.native_id}"
        if tree.is_binary(data):
            return self._doc(uid, path, [], [], _extra(path, KIND_BINARY, None, None, entry), raw)
        text = data.decode("utf-8").removeprefix("﻿")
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
                         _extra(path, KIND_FILE, None, [1, max(n_lines, 1)], entry), raw, issues)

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

    def _doc(self, uid, title, sections, keys, extra, raw, issues=()) -> CanonicalDoc:
        return CanonicalDoc(uid=uid, title=title, creators=[], language="und", date=None,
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
        path, qualname, kind = x.get("path"), x.get("qualname"), x.get("kind")
        if path and qualname and kind in (pysplit.KIND_FUNCTION, pysplit.KIND_CLASS):
            if (e := edge(tree.uid(path, ""), MEMBER_OF)):
                yield e
        elif path and qualname and kind == pysplit.KIND_METHOD:
            if (e := edge(tree.uid(path, qualname.split(".")[0]), MEMBER_OF)):
                yield e
