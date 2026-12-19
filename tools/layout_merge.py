"""MERGING MAIN ACROSS A MOVE (docs/notes/architecture-layout.md §10).

    python -m tools.layout_merge origin/main      # staged, not committed
    python -m tools.layout_merge origin/main --dry-run
    python -m tools.layout_merge origin/main --remade     # the manifest changed (`remade`)

`layout` MOVED code (tools/layout_move.py, tools/layout_moves.toml) that
`main` goes on editing where it was. Merged as they are, git sees main's
edit of a function beside the deletion of its lines: a conflict in the
file the function left, and nothing that carries the edit to the file it
is in now — the hand that resolves it re-types main's change, or loses it.

THE MOVE IS A FUNCTION OF THE TREE, so it is made on the other two sides
of the merge as well: the merge base with the moves made (B'), main with
the moves made (T'), and then the ordinary three-way merge of this branch
and T' over B'. All three sides are in the moved coordinates; what is left
to conflict is what truly does — two edits of the same lines.

  1. B' and T' are THROWAWAY COMMITS, on no branch: a detached worktree of
     each commit, every move of the manifest made there by this checkout's
     mover (`layout_move.run`, which refuses a move that does not hold
     together — the merge stops there, in words, nothing changed here);
  2. `git merge-tree --write-tree --merge-base=B' HEAD T'` gives the merged
     tree without touching the worktree (git 2.38);
  3. the merge is STAGED as `git merge --no-commit` leaves one: MERGE_HEAD
     is main's real commit — the history says main was merged, never T' —
     and the index and the worktree are the merged tree. The checks are
     run, then `git commit`;
  4. the mover is run once more over the result: it re-points what a file
     only this branch has, merged in since, still names through the source.

Conflicts are left in the files with git's markers, named, and the exit
code is 1: resolve them, `git add`, run the checks, `git commit`.

SEVERAL MERGE BASES (2026-12-19). Once main has merged branches this branch
had merged itself — every fix cut from main and merged here first — the two
have one merge base PER such branch, and a merge over any single one of
them reads the others' changes as made twice, by each side: where this
branch went on changing those lines, a conflict that is nobody's (main at
8b2d511e, five bases: seventeen files, none of them left over the bases
merged). Git's own merge answers that by merging the bases into a virtual
ancestor first (`ort`, as `recursive` before it); `one_base` does the same
with the same command — `merge-tree`, base after base, each result a
throwaway commit — and B' is THAT with the moves made. Where the bases
conflict among themselves git keeps the markers in its virtual ancestor;
here they are kept too and named (`base_conflicts`), and `--base <commit>`
names one base by hand where the mover cannot read such a file.

THE STANDARD ALTERNATIVE (CLAUDE.md, "do not reinvent the wheel"). This is
git's own `merge.renormalize` — every stage of a merge passed through the
same filter before the three-way merge, made for a repository that adopted
a formatter — at the scale of a tree, since a move crosses files and a
clean filter sees one. Not adopted as it is for that reason; the merge is
git's (`merge-tree`, the `ort` strategy), nothing of it is ours. The other
standard, `git rerere`, replays a resolution made once by hand and only
where the conflict's text is the same again: main's next edit is new text.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from tools import layout_move

#: who made a throwaway commit: on no branch, never pushed
IDENT = {"GIT_AUTHOR_NAME": "layout merge", "GIT_AUTHOR_EMAIL": "layout-merge@localhost",
         "GIT_COMMITTER_NAME": "layout merge", "GIT_COMMITTER_EMAIL": "layout-merge@localhost"}


class Refused(Exception):
    """The merge may not be made as asked. Nothing was changed."""


def git(*args: str, cwd: Path, ok: tuple[int, ...] = (0,)) -> tuple[int, str]:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env={**os.environ, **IDENT})
    if r.returncode not in ok:
        raise Refused(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.returncode, r.stdout.strip()


def one_base(repo: Path, head: str, their: str) -> tuple[str, list[str], list[str]]:
    """THE merge base of the two: (the base, every merge base, the files the
    bases conflict in among themselves). The commit itself where there is
    one. Where there are several — a criss-cross: each side merged what the
    other had — the bases MERGED one after the other, as git's own merge
    makes its virtual ancestor: a throwaway commit, on no branch."""
    bases = git("merge-base", "--all", head, their, cwd=repo, ok=(0, 1))[1].split()
    if not bases:
        raise Refused(f"{their[:12]} shares no history with this branch")
    acc, among = bases[0], set()
    for b in bases[1:]:
        code, got = git("merge-tree", "--write-tree", "--name-only", "--no-messages", acc, b, cwd=repo, ok=(0, 1))
        tree, *names = got.splitlines()
        among |= {n for n in names if n.strip()} if code else set()
        acc = git("commit-tree", tree, "-p", acc, "-p", b, "-m", "the merge bases, merged", cwd=repo)[1]
    return acc, bases, sorted(among)


def moved(repo: Path, commit: str, rows: Iterable[dict[str, Any]], tmp: Path,
          also: Iterable[str] = layout_move.ALSO) -> tuple[str, list[str]]:
    """`commit` with every move made: (a throwaway commit whose parent it
    is, what each move said). The commit itself where no move changed it."""
    wt = tmp / commit[:16]
    git("worktree", "add", "--detach", "-q", str(wt), commit, cwd=repo)
    try:
        said, unread, by_hand = [], set(), set()
        for row in rows:
            try:
                made = layout_move.run(row, wt, also=also)
                said.append(made["says"])
                unread |= set(made.get("unread", []))
                by_hand |= set(made.get("by_hand", []))
            except layout_move.Refused as e:
                raise Refused(f"the move may not be made on {commit[:12]}: {e}. Settle that there (the "
                              f"manifest's `stay`, or the code), then merge") from None
        said += [f"not Python as it stands, left as it is: {f}" for f in sorted(unread)]
        # a file the mover could not follow (a moved name through a fixture's value): as `main` has it,
        # and SAID — it merges under the hand-made one of this branch, or is a hand's after the merge
        said += [f"change it by hand: {m}" for m in sorted(by_hand)]
        git("add", "-A", cwd=wt)
        if not git("status", "--porcelain", cwd=wt)[1]:
            return commit, said
        tree = git("write-tree", cwd=wt)[1]
        return git("commit-tree", tree, "-p", commit, "-m", f"{commit[:12]} with the layout's moves made",
                   cwd=wt)[1], said
    finally:
        git("worktree", "remove", "--force", str(wt), cwd=repo)


def merge(repo: Path, theirs: str, *, rows: Iterable[dict[str, Any]] | None = None, dry_run: bool = False,
          also: Iterable[str] = layout_move.ALSO, base: str | None = None) -> dict[str, Any]:
    """`theirs` merged into this checkout across the manifest's moves, left
    STAGED: {"tree", "conflicts": files left with markers, "base", "bases":
    every merge base, "base_conflicts": the files they conflict in among
    themselves, "theirs", "said": what the mover said on each side, "after":
    what it re-pointed in the result}. `base` names the one commit to merge
    over, in place of the merge bases merged. `Refused` where the checkout
    is not clean, where there is nothing to merge, and where a move does not
    hold on a side."""
    repo = Path(repo)
    rows = list(layout_move.rows().values() if rows is None else rows)
    if git("status", "--porcelain", "--untracked-files=no", cwd=repo)[1]:
        raise Refused("this checkout has changes not committed: commit them first (the merge writes the tree)")
    head = git("rev-parse", "HEAD", cwd=repo)[1]
    their = git("rev-parse", f"{theirs}^{{commit}}", cwd=repo)[1]
    if git("merge-base", "--is-ancestor", their, head, cwd=repo, ok=(0, 1))[0] == 0:
        raise Refused(f"{theirs} ({their[:12]}) is merged already")
    if base is None:
        base, bases, among = one_base(repo, head, their)
    else:
        base = git("rev-parse", f"{base}^{{commit}}", cwd=repo)[1]
        bases, among = [base], []
    out: dict[str, Any] = {"base": base, "bases": bases, "base_conflicts": among, "theirs": their,
                           "conflicts": [], "after": []}
    with tempfile.TemporaryDirectory(prefix="layout-merge-") as t:
        b2, said_b = moved(repo, base, rows, Path(t), also)
        t2, said_t = moved(repo, their, rows, Path(t), also)
    out["said"] = {"base": said_b, "theirs": said_t}
    code, got = git("merge-tree", "--write-tree", "--name-only", "--no-messages", f"--merge-base={b2}", head, t2,
                    cwd=repo, ok=(0, 1))
    tree, *names = got.splitlines()
    out["tree"], out["conflicts"] = tree, sorted({n for n in names if n.strip()}) if code else []
    if dry_run:
        return out
    git("merge", "-s", "ours", "--no-commit", their, cwd=repo)
    git("read-tree", "-u", "--reset", tree, cwd=repo)
    if not out["conflicts"]:
        for row in rows:
            layout_move.run(row, repo, also=also)
        out["after"] = git("diff", "--name-only", cwd=repo)[1].split()
        if out["after"]:
            git("add", "--", *out["after"], cwd=repo)
    return out


def remade(repo: Path, onto: str, *, old_rows: Iterable[dict[str, Any]] | None = None,
           new_rows: Iterable[dict[str, Any]] | None = None, also: Iterable[str] = layout_move.ALSO
           ) -> dict[str, Any]:
    """THE MANIFEST CHANGED — a row gained a root, a row was added — and the
    moves are RE-MADE WHOLE: this checkout as if the mover had run once with
    the manifest as it is now. Run alone, the mover would append the new
    definitions at the end of a target that exists, where one run puts them
    in the source's order; the next merge of main (`merge`, which makes the
    moves on main in one run) would then meet a block that moved for no
    reason. So the same three-way merge: `onto`'s merge base with the OLD
    manifest's moves made, the same commit with the NEW one's, and this
    checkout between them. `old_rows` default to the manifest as committed
    (HEAD), `new_rows` to the file as it is — which is the one change this
    checkout may hold uncommitted. Left staged, MERGE_HEAD not set: it is
    this branch's own change. {"tree", "conflicts", "said"}."""
    import tomllib
    repo = Path(repo)
    manifest = layout_move.MOVES.resolve().relative_to(layout_move.ROOT.resolve()).as_posix()
    dirty = [ln[3:] for ln in git("status", "--porcelain", "--untracked-files=no", cwd=repo)[1].splitlines()]
    if any(f != manifest for f in dirty):
        raise Refused(f"this checkout has changes not committed besides {manifest}: commit them first")
    if old_rows is None:
        old_rows = tomllib.loads(git("show", f"HEAD:{manifest}", cwd=repo)[1] + "\n").get("move", [])
    new_rows = list(layout_move.rows().values() if new_rows is None else new_rows)
    x = one_base(repo, git("rev-parse", "HEAD", cwd=repo)[1], git("rev-parse", f"{onto}^{{commit}}", cwd=repo)[1])[0]
    with tempfile.TemporaryDirectory(prefix="layout-merge-") as t:
        b2, said_b = moved(repo, x, list(old_rows), Path(t) / "old", also)
        t2, said_t = moved(repo, x, new_rows, Path(t) / "new", also)
    git("add", "-A", "--", *dirty, cwd=repo) if dirty else None
    ours = git("commit-tree", git("write-tree", cwd=repo)[1], "-p", "HEAD", "-m", "this checkout, its manifest staged",
               cwd=repo)[1]
    code, got = git("merge-tree", "--write-tree", "--name-only", "--no-messages", f"--merge-base={b2}", ours, t2,
                    cwd=repo, ok=(0, 1))
    tree, *names = got.splitlines()
    git("read-tree", "-u", "--reset", tree, cwd=repo)
    return {"tree": tree, "conflicts": sorted({n for n in names if n.strip()}) if code else [],
            "said": {"old": said_b, "new": said_t}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.layout_merge", description=__doc__.split("\n\n")[0])
    ap.add_argument("theirs", help="what to merge: origin/main")
    ap.add_argument("--dry-run", action="store_true", help="say what the merge would be; change nothing")
    ap.add_argument("--remade", action="store_true",
                    help="the manifest changed: re-make the moves whole, over the merge base with `theirs`; "
                         "merges nothing")
    ap.add_argument("--base", help="merge over this one commit, in place of the merge bases merged")
    ap.add_argument("--repo", default=str(layout_move.ROOT), help="the checkout (default: this one)")
    a = ap.parse_args(argv)
    try:
        if a.remade:
            got = remade(Path(a.repo), a.theirs)
            for side in ("old", "new"):
                for line in got["said"][side]:
                    print(f"the {side} manifest: {line}")
            print(f"re-made, tree {got['tree'][:12]}, staged" + (f"; {len(got['conflicts'])} files hold conflicts: "
                                                                  + ", ".join(got["conflicts"]) if got["conflicts"] else ""))
            return 1 if got["conflicts"] else 0
        got = merge(Path(a.repo), a.theirs, dry_run=a.dry_run, base=a.base)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    if len(got["bases"]) > 1:
        print(f"{len(got['bases'])} merge bases, merged into one as git's own merge does: "
              + " ".join(b[:12] for b in got["bases"]))
        for f in got["base_conflicts"]:
            print(f"  the bases conflict among themselves in {f}")
    for side in ("base", "theirs"):
        for line in got["said"][side]:
            print(f"{side} {got[side][:12]}: {line}")
    print(f"merged tree {got['tree'][:12]}" + (" (not written: a dry run)" if a.dry_run else ", staged"))
    for f in got["after"]:
        print(f"re-pointed after the merge: {f}")
    if got["conflicts"]:
        print(f"{len(got['conflicts'])} files hold conflicts, left with git's markers:")
        for f in got["conflicts"]:
            print(f"  {f}")
        print("resolve them, `git add`, run the checks, `git commit`")
        return 1
    if not a.dry_run:
        print("run the checks (python -m tools.layout, the tests), then `git commit`")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
