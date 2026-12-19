"""A git repository, listed and fetched over git's own protocol: an Inventory
and a UnitFetcher (spec.py) for `GIT_SPEC` (specs.py); docs/06 §6.8, docs/09
§9.17 `git-commits`.

THE FORM (operator, 2026-11-29: "1A"): git's OWN OBJECTS, fetched with the
smart HTTP protocol by dulwich (the pure-Python git implementation, a
standard library for it, pinned in requirements.txt) into a bare repository
in the corpus — every blob, tree and commit exactly as git stores them, the
whole history the followed ref reaches (operator: "2A", every commit a
record). Not the forge's tarball: that is `git archive`'s rendition, which
drops `export-ignore` files, applies `export-subst`, eol and filter
attributes and leaves submodules out, so it holds less than the source.
Not a `git clone` subprocess: outside the transfer budget.

EVERY BYTE FROM THE BUDGET (invariant 5): `BudgetedHttpGitClient` is
dulwich's HTTP client with its one request method wrapped, so every byte
read from the forge — the ref advertisement and the pack — is drawn from
`budget.acquire_bytes` before it is used.

THE LISTING asks the forge where the followed ref points — the ref
advertisement, one request — and lists one unit: that commit's run, whose
mark is `runs/<commit>.json`. A ref that has not moved lists the mark
already held, so the engine fetches nothing more (06 §6.8: "once a day, only
when main moved"; the day is the collection's cadence).

THE UNIT fetches the objects the repository lacks — only those: dulwich
tells the forge which commits it holds — and lands the mark LAST, once the
commit and its whole history are held (invariant 2: a stopped pass lands no
mark, and the next one asks again for what is still missing).

A PRIVATE repository is read with a token held BY PATH (`GITHUB_TOKEN_FILE`,
07 §7.8; invariant 8), sent to the forge's host only — dulwich drops it on a
redirect to another origin — and never logged.

THE TERMS: `land_terms` fetches the repository's `LICENSE` at a commit, one
file, byte-exact, for `hold collection create` to pin before any byte of
the corpus moves (06 §6.8; invariant 9).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.store import fetch_identity

from app.plugins.git import tree

from . import budget
from .spec import AcquisitionSpec, Endpoint, RemoteFile, Transport, TransportError

API = "https://api.github.com"
FORGE_HOSTS = ("github.com",)
HTTP_TIMEOUT_S = 60
ATTEMPTS = 4
_REPO = re.compile(r"^[A-Za-z0-9_.-]+$")
def _user_agent() -> str:
    return fetch_identity.user_agent("git plugin")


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
    h = {"User-Agent": _user_agent(), "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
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
    """The followed ref's commit: one unit, its run's mark."""

    def __init__(self, *, client_factory=None) -> None:
        #: url -> (dulwich client, path); None: `budgeted_client`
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
        return replace(spec, endpoints=(endpoint_for(url),), repo_url=url,
                       filters=tuple(ospec.get("filters") or spec.filters))

    def list(self, endpoint: Endpoint, spec: AcquisitionSpec, profile_filter=None):
        url = getattr(spec, "repo_url", None)
        if not url:
            raise TransportError("git: the collection's Codex names no repository "
                                 "(origin.spec.url, https://github.com/<owner>/<repo>)")
        ref = ref_of(spec.filters)
        commit = remote_head(url, ref, client=self._client_factory(url) if self._client_factory else None)
        self._reports.append(f"listing: {ref} is at {commit[:12]}")
        return iter([RemoteFile(rel_path=tree.mark_path(commit), remote=f"{url}#{ref}")])

    def reports(self) -> list[str]:
        out, self._reports = self._reports, []
        return out


_MARK_RE = re.compile(rf"^{tree.RUNS}/([0-9a-f]{{40}})\.json$")


def commit_of(rel_path: str) -> str | None:
    m = _MARK_RE.match(str(rel_path).partition("#")[0].strip("/"))
    return m.group(1) if m else None


def make_client(base: str, token: Path | None = None):
    """dulwich's HTTP client for `base`, every byte it reads drawn from the
    budget (invariant 5), the token from its file (invariant 8)."""
    from dulwich.client import HttpGitClient

    class BudgetedHttpGitClient(HttpGitClient):
        def _http_request(self, url, headers=None, data=None, raise_for_status=True):
            resp, read = super()._http_request(url, headers, data, raise_for_status)

            def charged(n=-1):
                got = read(n)
                budget.acquire_bytes(len(got))
                return got
            return resp, charged

    kwargs = {}
    if token is not None:
        # GitHub's smart HTTP takes a token as the password of any user
        kwargs = {"username": "x-access-token", "password": Path(token).read_text().strip()}
    return BudgetedHttpGitClient(base, **kwargs)


def budgeted_client(url: str, token: Path | None = None):
    """(client, path) for a repository `https://github.com/<owner>/<repo>`."""
    owner, repo = repo_of(url)
    return make_client("https://github.com", token if token is not None else token_path()), \
        f"/{owner}/{repo}.git"


def remote_head(url: str, ref: str, *, client=None) -> str:
    """The commit `refs/heads/<ref>` (or a tag) points at, from the forge's
    own ref advertisement."""
    c, path = client if client is not None else budgeted_client(url)
    refs = c.get_refs(path)
    refs = getattr(refs, "refs", refs)
    for name in (f"refs/heads/{ref}".encode(), f"refs/tags/{ref}".encode()):
        sha = refs.get(name)
        if sha is not None:
            commit = sha.decode("ascii")
            if re.fullmatch(r"[0-9a-f]{64}", commit):
                raise TransportError("git: a SHA-256 object-format repository is refused until amended (06 §6.8)")
            if not tree.is_commit(commit):
                raise TransportError(f"git: ref {ref!r} names {commit[:60]!r}, not a commit")
            return commit
    raise TransportError(f"git: the repository has no ref {ref!r}")


class GitUnits:
    """One run: the objects of the commit's history the repository lacks,
    then its mark, last."""

    def __init__(self, client_factory=None, lfs_factory=None) -> None:
        #: url -> (client, path); tests hand a client for a local server
        self._client_factory = client_factory or budgeted_client
        #: url -> (the LFS batch endpoint, its headers); tests hand a local one
        self._lfs_factory = lfs_factory or lfs_endpoint

    def handles(self, remote: RemoteFile) -> bool:
        return commit_of(remote.rel_path) is not None

    def fetch(self, endpoint: Endpoint, remote: RemoteFile, dest: Path) -> int:
        commit = commit_of(remote.rel_path)
        if commit is None:
            raise TransportError(f"git: {remote.rel_path}: not a run mark")
        url, _, ref = (remote.remote or "").partition("#")
        return self._run(url, ref, commit, Path(dest))

    def _run(self, url: str, ref: str, commit: str, mark: Path) -> int:
        from dulwich.errors import GitProtocolError, HangupException
        from dulwich.repo import Repo
        root = mark.parent.parent
        repo_path = tree.repo_dir(root)
        if not (repo_path / "objects").is_dir():
            repo_path.mkdir(parents=True, exist_ok=True)
            Repo.init_bare(str(repo_path))
        repo = Repo(str(repo_path))
        client, path = self._client_factory(url)
        before = _size(repo_path)
        want = commit.encode("ascii")
        tags: dict[str, str] = {}

        def wants(refs, depth=None):
            # the followed ref's commit and EVERY TAG (operator, 2026-11-29),
            # only what the store lacks
            for name, sha in refs.items():
                if name.startswith(b"refs/tags/") and not name.endswith(b"^{}"):
                    tags[name[len(b"refs/tags/"):].decode("utf-8")] = sha.decode("ascii")
            return [w for w in [want] + [t.encode("ascii") for t in tags.values()]
                    if w not in repo.object_store]
        try:
            client.fetch(path, repo, determine_wants=wants)
        except (GitProtocolError, HangupException, OSError) as e:
            raise TransportError(f"git: fetching {commit[:12]} from {url}: {type(e).__name__}: {e}") from e
        heads = [commit] + [t for t in (tree.peel(repo, sha) for sha in tags.values()
                                         if sha.encode("ascii") in repo.object_store) if t]
        missing = [c for h in heads for c in _closure(repo, h) if c is None]
        absent = [n for n, sha in tags.items() if sha.encode("ascii") not in repo.object_store]
        if want not in repo.object_store or missing or absent:
            raise TransportError(f"git: commit {commit[:12]}: the history or the tags {absent[:3]} "
                                 f"are not held whole after the fetch")
        for name, sha in tags.items():
            repo.refs[b"refs/tags/" + name.encode("utf-8")] = sha.encode("ascii")
        repo.refs[b"refs/louise/" + ref.encode()] = want      # what the run followed, held
        moved_lfs, lfs_missing = self._lfs(url, repo, commit, root)
        mark.parent.mkdir(parents=True, exist_ok=True)
        staged = mark.with_name(mark.name + ".staged")
        staged.write_bytes(json.dumps({"commit": commit, "ref": ref, "tags": dict(sorted(tags.items())),
                                       "lfs_missing": sorted(lfs_missing)},
                                      sort_keys=True, separators=(",", ":")).encode())
        os.replace(staged, mark)                # the completion mark, last
        return max(0, _size(repo_path) - before) + moved_lfs

    def _lfs(self, url: str, repo, commit: str, root: Path) -> tuple[int, list[str]]:
        """Every Git LFS object the commit's tree points at and the corpus
        lacks, through the LFS Batch API (git-lfs's own protocol, the
        `basic` transfer), each checked against its sha256 before it lands.
        An object the LFS server says it does not hold is answered as
        missing — the origin's own word, said in the record — never
        guessed."""
        pointers = {e["lfs"]["oid"]: e["lfs"]["size"] for e in tree.tree_files(repo, commit).values()
                    if e.get("lfs")}
        need = {o: n for o, n in pointers.items() if not (root / tree.lfs_path(o)).is_file()}
        if not need:
            return 0, []
        batch, headers = self._lfs_factory(url)
        body = {"operation": "download", "transfers": ["basic"], "hash_algo": "sha256",
                "objects": [{"oid": o, "size": n} for o, n in sorted(need.items())]}
        with httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=True) as http:
            r = http.post(batch, json=body, headers={**headers, "Accept": "application/vnd.git-lfs+json",
                                                     "Content-Type": "application/vnd.git-lfs+json"})
            budget.acquire_bytes(len(r.content))
            if r.status_code != 200:
                raise TransportError(f"git: the LFS batch endpoint answered {r.status_code}: {r.text[:200]}")
            moved, missing = 0, []
            for obj in r.json().get("objects") or []:
                oid = obj.get("oid")
                if oid not in need:
                    continue
                err = obj.get("error")
                if err:
                    if int(err.get("code") or 0) in (404, 410):
                        missing.append(oid)
                        continue
                    raise TransportError(f"git: LFS object {oid[:12]}: {err.get('code')} {err.get('message')}")
                dl = (obj.get("actions") or {}).get("download") or {}
                if not dl.get("href"):
                    raise TransportError(f"git: LFS object {oid[:12]}: no download action")
                moved += _lfs_download(http, dl["href"], dl.get("header") or {}, oid, need[oid],
                                       root / tree.lfs_path(oid))
        unanswered = set(need) - {o for o in need if (root / tree.lfs_path(o)).is_file()} - set(missing)
        if unanswered:
            raise TransportError(f"git: the LFS server did not answer for {len(unanswered)} object(s)")
        return moved, missing

    def refetch(self, spec: AcquisitionSpec, locator: str, base: Path, *,
                parser: int | None = None) -> tuple[Path, int]:
        """`records-vs-origin`: the run a locator's mark names, fetched into
        `base` from the repository its spec names."""
        rel = str(locator).partition("#")[0].strip("/")
        commit = commit_of(rel)
        if commit is None:
            raise FileNotFoundError(f"{rel}: not a git run mark (runs/<commit>.json)")
        out = base / rel
        if out.is_file():
            return out, 0
        url = getattr(spec, "repo_url", None)
        if not url:
            raise FileNotFoundError(f"{rel}: the spec names no repository")
        return out, self._run(url, ref_of(spec.filters), commit, out)


def lfs_endpoint(url: str, token: Path | None = None) -> tuple[str, dict[str, str]]:
    """GitHub's LFS Batch API for the repository, and the token as basic
    authentication (git-lfs's own way), from its file (invariant 8)."""
    import base64
    owner, repo = repo_of(url)
    tok = token if token is not None else token_path()
    headers = {"User-Agent": _user_agent()}
    if tok is not None:
        cred = base64.b64encode(f"x-access-token:{Path(tok).read_text().strip()}".encode()).decode()
        headers["Authorization"] = f"Basic {cred}"
    return f"https://github.com/{owner}/{repo}.git/info/lfs/objects/batch", headers


def _lfs_download(http, href: str, headers: dict, oid: str, size: int, dest: Path) -> int:
    """One LFS object, streamed through the budget, landed only when its
    sha256 and size are the pointer's."""
    import hashlib
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h, n = hashlib.sha256(), 0
    with http.stream("GET", href, headers={**headers, "User-Agent": _user_agent()}) as r:
        if r.status_code != 200:
            raise TransportError(f"git: LFS object {oid[:12]}: {r.status_code}")
        with open(part, "wb") as f:
            for chunk in r.iter_bytes(1 << 16):
                budget.acquire_bytes(len(chunk))
                h.update(chunk)
                n += len(chunk)
                f.write(chunk)
    if h.hexdigest() != oid or n != size:
        part.unlink(missing_ok=True)
        raise TransportError(f"git: LFS object {oid[:12]}: the bytes are not the pointer's ({n} B)")
    os.replace(part, dest)
    return n


def _closure(repo, commit: str):
    """Each commit of the history, None for one the store lacks."""
    from dulwich.errors import MissingCommitError
    try:
        return tree.history(repo, commit)
    except (KeyError, MissingCommitError):
        return [None]


def _size(path: Path) -> int:
    return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())


LISTING = GitListing()
UNITS = GitUnits()
