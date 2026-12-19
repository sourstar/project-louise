"""MERGING MAIN ACROSS A MOVE (docs/notes/architecture-layout.md §10).

    python -m tools.layout_merge origin/main      # staged, not committed
    python -m tools.layout_merge origin/main --dry-run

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


def moved(repo: Path, commit: str, rows: Iterable[dict[str, Any]], tmp: Path,
          also: Iterable[str] = layout_move.ALSO) -> tuple[str, list[str]]:
    """`commit` with every move made: (a throwaway commit whose parent it
    is, what each move said). The commit itself where no move changed it."""
    wt = tmp / commit[:16]
    git("worktree", "add", "--detach", "-q", str(wt), commit, cwd=repo)
    try:
        said = []
        for row in rows:
            try:
                said.append(layout_move.run(row, wt, also=also)["says"])
            except layout_move.Refused as e:
                raise Refused(f"the move may not be made on {commit[:12]}: {e}. Settle that there (the "
                              f"manifest's `stay`, or the code), then merge") from None
        git("add", "-A", cwd=wt)
        if not git("status", "--porcelain", cwd=wt)[1]:
            return commit, said
        tree = git("write-tree", cwd=wt)[1]
        return git("commit-tree", tree, "-p", commit, "-m", f"{commit[:12]} with the layout's moves made",
                   cwd=wt)[1], said
    finally:
        git("worktree", "remove", "--force", str(wt), cwd=repo)


def merge(repo: Path, theirs: str, *, rows: Iterable[dict[str, Any]] | None = None, dry_run: bool = False,
          also: Iterable[str] = layout_move.ALSO) -> dict[str, Any]:
    """`theirs` merged into this checkout across the manifest's moves, left
    STAGED: {"tree", "conflicts": files left with markers, "base", "theirs",
    "said": what the mover said on each side, "after": what it re-pointed in
    the result}. `Refused` where the checkout is not clean, where there is
    nothing to merge, and where a move does not hold on a side."""
    repo = Path(repo)
    rows = list(layout_move.rows().values() if rows is None else rows)
    if git("status", "--porcelain", "--untracked-files=no", cwd=repo)[1]:
        raise Refused("this checkout has changes not committed: commit them first (the merge writes the tree)")
    head = git("rev-parse", "HEAD", cwd=repo)[1]
    their = git("rev-parse", f"{theirs}^{{commit}}", cwd=repo)[1]
    base = git("merge-base", head, their, cwd=repo)[1]
    if base == their:
        raise Refused(f"{theirs} ({their[:12]}) is merged already")
    out: dict[str, Any] = {"base": base, "theirs": their, "conflicts": [], "after": []}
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.layout_merge", description=__doc__.split("\n\n")[0])
    ap.add_argument("theirs", help="what to merge: origin/main")
    ap.add_argument("--dry-run", action="store_true", help="say what the merge would be; change nothing")
    ap.add_argument("--repo", default=str(layout_move.ROOT), help="the checkout (default: this one)")
    a = ap.parse_args(argv)
    try:
        got = merge(Path(a.repo), a.theirs, dry_run=a.dry_run)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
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
