"""A git repository's tree at a commit, listed and fetched: an Inventory and a
UnitFetcher (spec.py) for `GIT_SPEC` (specs.py); docs/06 §6.8, docs/09
§9.17 `git-commits`.

THE LISTING asks the forge where the followed ref points — one small
request (`GET /repos/<owner>/<repo>/commits/<ref>`, answered with the bare
commit id) — and lists one unit: that commit's tree, whose mark is
`trees/<commit>/tree.json`. A ref that has not moved lists the mark already
held, so the engine fetches nothing and the pass is one request (06 §6.8:
"once a day, only when main moved"; the day is the collection's cadence).

THE UNIT is the forge's tarball of the commit (`GET .../tarball/<commit>`),
streamed through `HttpsTransport.fetch_one`, which draws every chunk from
the budget (invariant 5) — never a `git clone`, a subprocess outside it.
Each file lands under `trees/<commit>/files/<path>` byte-exact, the
tarball's top directory removed; a symbolic link lands as its target's
bytes, which is what git stores for it (mode 120000). The mark — the
commit, the ref and every file's path, size, git blob id and mode — lands
LAST, so a tree is held whole or not at all (invariant 2), and the tarball
is deleted. Nothing hashes the tarball: its bytes are the forge's
recompression, not stable; each file is verified by its own hash.

A PRIVATE repository is read with a token held BY PATH (`GITHUB_TOKEN_FILE`,
07 §7.8; invariant 8), sent to the forge's API only — httpx drops it on the
redirect to the archive host — and never logged.

THE TERMS: `land_terms` fetches the repository's `LICENSE` at a commit, one
file, byte-exact, for `hold collection create` to pin before any byte of
the corpus moves (06 §6.8; invariant 9).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tarfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import httpx

from app.plugins.git import tree

from . import budget
from .spec import AcquisitionSpec, Endpoint, RemoteFile, Transport, TransportError

API = "https://api.github.com"
FORGE_HOSTS = ("github.com",)
HTTP_TIMEOUT_S = 60
ATTEMPTS = 4
TARBALL = "tarball.tar.gz"
_REPO = re.compile(r"^[A-Za-z0-9_.-]+$")
_USER_AGENT = "louise-rag (git plugin)"


def repo_of(url: str) -> tuple[str, str]:
    """`https://github.com/<owner>/<repo>` -> (owner, repo); refused for
    any other form (the Codex's `origin.spec.url`, 09 §9.17)."""
    parts = urlsplit(str(url or ""))
    path = parts.path.strip("/").removesuffix(".git").split("/")
    if parts.scheme != "https" or parts.netloc not in FORGE_HOSTS or len(path) != 2 \
            or not all(_REPO.match(p) for p in path):
        raise TransportError(f"git: {url!r} is not https://github.com/<owner>/<repo>")
    return path[0], path[1]


def ref_of(filters) -> str:
    """09 §9.17 `git-commits`: `filters` is exactly one entry, the ref the
    collection follows (`refs/heads/main`); the API takes its short name."""
    fl = list(filters or ())
    if len(fl) != 1 or not str(fl[0]).startswith(("refs/heads/", "refs/tags/")):
        raise TransportError(f"git: filters must be exactly one ref (refs/heads/<name>), got {fl!r}")
    return str(fl[0]).split("/", 2)[2]


def token_path() -> Path | None:
    """`GITHUB_TOKEN_FILE`, a path (invariant 8); None when unset."""
    p = os.environ.get("GITHUB_TOKEN_FILE")
    return Path(p) if p else None


def endpoint_for(url: str, token: Path | None = None) -> Endpoint:
    owner, repo = repo_of(url)
    return Endpoint(transport=Transport.HTTPS, url=f"{API}/repos/{owner}/{repo}", max_conns=1,
                    auth_token_path=token if token is not None else token_path())


def _headers(endpoint: Endpoint, accept: str) -> dict[str, str]:
    h = {"User-Agent": _USER_AGENT, "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    if endpoint.auth_token_path is not None:
        h["Authorization"] = f"Bearer {Path(endpoint.auth_token_path).read_text().strip()}"
    return h


def _get(client, endpoint: Endpoint, path: str, accept: str) -> httpx.Response:
    url = f"{endpoint.url.rstrip('/')}/{path}"
    last = ""
    for _ in range(ATTEMPTS):
        try:
            r = client.get(url, headers=_headers(endpoint, accept))
        except httpx.TransportError as e:
            last = type(e).__name__
            continue
        budget.acquire_bytes(len(r.content))          # invariant 5: an answer moves bytes
        if r.status_code >= 500:
            last = str(r.status_code)
            continue
        if r.status_code != 200:
            # the body is the forge's message; the URL names no secret
            raise TransportError(f"git: {r.status_code} to {url}: {r.text[:200]}")
        return r
    raise TransportError(f"git: {url}: {last} after {ATTEMPTS} attempts")


def resolve_ref(endpoint: Endpoint, ref: str, *, client_factory=None) -> str:
    """The commit the ref points at, 40 lowercase hex."""
    factory = client_factory or (lambda: httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=True))
    with factory() as client:
        r = _get(client, endpoint, f"commits/{ref}", "application/vnd.github.sha")
    commit = r.text.strip()
    if re.fullmatch(r"[0-9a-f]{64}", commit):
        raise TransportError("git: a SHA-256 object-format repository is refused until amended (06 §6.8)")
    if not tree.is_commit(commit):
        raise TransportError(f"git: the forge answered {commit[:60]!r} for ref {ref!r}, not a commit")
    return commit


def land_terms(url: str, commit: str, dest: Path, *, client_factory=None) -> Path:
    """The repository's `LICENSE` at `commit`, byte-exact, at `dest` (the
    terms text `hold collection create` pins, 06 §6.8). No LICENSE is a
    red-class repository: refused here, for the creator to declare it."""
    endpoint = endpoint_for(url)
    factory = client_factory or (lambda: httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=True))
    with factory() as client:
        try:
            r = _get(client, endpoint, f"contents/LICENSE?ref={commit}", "application/vnd.github.raw")
        except TransportError as e:
            if " 404 " in f" {e} ":
                raise TransportError(f"git: {url} has no LICENSE at {commit[:12]}: all rights "
                                     f"reserved, a red-class collection (06 §6.8)") from e
            raise
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(r.content)
    os.replace(tmp, dest)
    return dest


class GitListing:
    """The followed ref's commit: one unit, its tree's mark."""

    def __init__(self, *, client_factory=None) -> None:
        self._client_factory = client_factory
        self._reports: list[str] = []

    def for_collection(self, spec: AcquisitionSpec, collection) -> AcquisitionSpec:
        """The collection's own repository and ref, from its Codex's
        `origin.spec` (09 §9.17): the plugin's spec names no repository."""
        from dataclasses import replace
        codex = getattr(collection, "codex", None)
        ospec = ((getattr(codex, "origin", None) and codex.origin.spec) or {})
        url = ospec.get("url")
        if not url:
            return spec               # no Codex yet: the listing refuses, naming what is missing
        return replace(spec, endpoints=(endpoint_for(url),),
                       filters=tuple(ospec.get("filters") or spec.filters))

    def list(self, endpoint: Endpoint, spec: AcquisitionSpec, profile_filter=None):
        if not endpoint.url.startswith(f"{API}/repos/"):
            raise TransportError("git: the collection's Codex names no repository "
                                 "(origin.spec.url, https://github.com/<owner>/<repo>)")
        commit = resolve_ref(endpoint, ref_of(spec.filters), client_factory=self._client_factory)
        self._reports.append(f"listing: {ref_of(spec.filters)} is at {commit[:12]}")
        return iter([RemoteFile(rel_path=tree.mark_path(commit), remote=f"tarball/{commit}")])

    def reports(self) -> list[str]:
        out, self._reports = self._reports, []
        return out


_MARK_RE = re.compile(rf"^{tree.TREES}/([0-9a-f]{{40}})/{re.escape(tree.MARK)}$")


def commit_of(rel_path: str) -> str | None:
    m = _MARK_RE.match(str(rel_path).partition("#")[0].strip("/"))
    return m.group(1) if m else None


def _safe(name: str) -> str | None:
    """A member's path in the tree, its top directory removed; None for the
    top directory itself or a path that climbs out (refused)."""
    p = PurePosixPath(name)
    parts = p.parts[1:]
    if not parts:
        return None
    if p.is_absolute() or any(x in ("..", "") for x in parts):
        raise TransportError(f"git: the tarball holds an unsafe path {name!r}")
    return "/".join(parts)


def extract(tarball: Path, commit: str, tree_root: Path) -> list[dict]:
    """Every file of the tarball under `tree_root/files/`, and its mark
    entries, sorted by path bytes. Regular files and symbolic links only;
    anything else (a device, a hard link) is refused, never skipped."""
    files_root = tree_root / tree.FILES
    entries: list[dict] = []
    with tarfile.open(tarball, "r:*") as tf:
        for m in tf:
            if m.isdir() or m.type == tarfile.XGLTYPE or m.type == tarfile.XHDTYPE:
                continue
            path = _safe(m.name)
            if path is None:
                continue
            if m.issym():
                data, mode = m.linkname.encode("utf-8"), "120000"
            elif m.isfile():
                f = tf.extractfile(m)
                data = f.read() if f is not None else b""
                mode = "100755" if m.mode & 0o111 else "100644"
            else:
                raise TransportError(f"git: {path}: a tar member of type {m.type!r} is not a git file")
            dest = files_root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            entries.append({"path": path, "size": len(data), "git_blob": tree.git_blob(data),
                            "mode": mode})
        # the forge's global pax header names the commit the tarball is of
        comment = (tf.pax_headers or {}).get("comment")
        if comment and comment != commit:
            raise TransportError(f"git: the tarball is commit {comment[:12]}, not {commit[:12]}")
    entries.sort(key=lambda e: e["path"].encode("utf-8"))
    return entries


class GitUnits:
    """One tree, whole: its files first, its mark last."""

    def __init__(self, transport=None) -> None:
        self._transport = transport

    def _t(self):
        if self._transport is None:
            from .transport_https import HttpsTransport
            self._transport = HttpsTransport()
        return self._transport

    def handles(self, remote: RemoteFile) -> bool:
        return commit_of(remote.rel_path) is not None

    def fetch(self, endpoint: Endpoint, remote: RemoteFile, dest: Path) -> int:
        commit = commit_of(remote.rel_path)
        if commit is None:
            raise TransportError(f"git: {remote.rel_path}: not a tree mark")
        return self._tree(endpoint, commit, Path(dest))

    def _tree(self, endpoint: Endpoint, commit: str, mark: Path) -> int:
        root = mark.parent
        if root.exists() and not mark.is_file():
            shutil.rmtree(root)                 # a stopped pass: the tree is redone whole
        root.mkdir(parents=True, exist_ok=True)
        tarball = root / TARBALL
        moved = self._t().fetch_one(endpoint, RemoteFile(rel_path=TARBALL, remote=f"tarball/{commit}"),
                                    tarball, 0)
        try:
            entries = extract(tarball, commit, root)
        except (tarfile.TarError, OSError) as e:
            shutil.rmtree(root, ignore_errors=True)
            raise TransportError(f"git: commit {commit[:12]}: the tarball does not unpack ({e})") from e
        except TransportError:
            shutil.rmtree(root, ignore_errors=True)
            raise
        tarball.unlink(missing_ok=True)
        staged = mark.with_name(mark.name + ".staged")
        staged.write_bytes(json.dumps({"commit": commit, "files": entries}, sort_keys=True,
                                      separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        os.replace(staged, mark)                # the completion mark, last
        return moved

    def refetch(self, spec: AcquisitionSpec, locator: str, base: Path, *,
                parser: int | None = None) -> tuple[Path, int]:
        """`records-vs-origin`: the tree a locator's run names, fetched into
        `base` (the run is the snapshot's; a locator here is a mark path)."""
        rel = str(locator).partition("#")[0].strip("/")
        commit = commit_of(rel)
        if commit is None:
            raise FileNotFoundError(f"{rel}: not a git tree mark (trees/<commit>/tree.json)")
        out = base / rel
        if out.is_file():
            return out, 0
        for endpoint in spec.endpoints:
            try:
                return out, self._tree(endpoint, commit, out)
            except TransportError:
                continue
        raise FileNotFoundError(f"{rel}: no endpoint of {spec.source_id} served it")


LISTING = GitListing()
UNITS = GitUnits()
