"""THE GATES OF AN ENGINE SWAP, derived, never listed by hand (architecture, 2026-11-29).

Why this file exists: the swap of 2026-11-29 (engine 95d9f59679df -> 2730aa92d06d) gated a FIXED list of five
collections copied from the swap of 11-27 (wikipedia, gutenberg, pubmed's query side, NeuRIS, wikidata). Nemotron's
run moved (635eb87f -> f1710e58), and five more collections on Nemotron - Normattiva, gutenberg-nemo, legi_F,
EUR-Lex5, EUR-Lex5.next - were left holding only the old run's statement, so their vector legs were withheld on the
new run with every check of the pass green. The list had aged unseen in a script that lived only on the node.

The rule (the gate is PER EMBEDDER — operator, 2026-12-05 and 2026-12-06):
  - the gate list is every distinct EMBEDDER (an embed_model or query_model named by config/collections/*.toml)
    whose run moved between the runs read before the swap and after it — one line per embedder, never one per
    collection; the pass runs `louise hold embedder check <embedder>` once per line;
  - after the gates, a collection whose NEW document run has no statement fails the pass, as a moved fingerprint
    does (`missing`).

Input: the config directory (the node's /config/collections), and the two run files the pass writes
(runs-before.txt / runs-after.txt): one line per model, "<model> <run id prefix> <files id prefix>", as the pass's
`runs()` prints them from the backend's "[vega] … loaded on …, run sha256:…, files sha256:…" line.

Usage, beside the pass:
    python3 gates.py list    --config /config/collections --before runs-before.txt --after runs-after.txt
    python3 gates.py missing --config /config/collections --data /data/collections --after runs-after.txt
`list` prints one "<embedder>" per line, each to gate once; `missing` prints the sides lacking a statement for
their new run (`<collection>`, `<collection>:query` for an asymmetric space's query side) and exits 1 if there is any.

Standard library only (tomllib): the pass runs it on the host, outside the app's image. The standardised
alternative - an `engine swap` command inside the app, reading the same TOMLs through app.engines.collections - is the
"engine swap as a command with its gates and rollback" item; this module is its first piece.
"""
from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path


def read_runs(path: Path) -> dict[str, str]:
    """model -> its run id as the pass printed it ("sha256:<prefix>"); lines without a run are skipped."""
    out: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].startswith("sha256:"):
            out[parts[0]] = parts[1]
    return out


def collection_models(config_dir: Path) -> dict[str, dict[str, str]]:
    """collection name -> {"doc": embed_model, "query": query_model} for every *.toml held (not .bak, not stopped)."""
    out: dict[str, dict[str, str]] = {}
    for toml_path in sorted(Path(config_dir).glob("*.toml")):
        with toml_path.open("rb") as f:
            data = tomllib.load(f)
        enc = data.get("encoder") if isinstance(data.get("encoder"), dict) else {}  # the keys live in [encoder]
        sides = {}
        if isinstance(enc.get("embed_model"), str):
            sides["doc"] = enc["embed_model"]
        if isinstance(enc.get("query_model"), str):
            sides["query"] = enc["query_model"]
        if sides:
            out[toml_path.stem] = sides
    return out


def gate_list(config_dir: Path, before: dict[str, str], after: dict[str, str]) -> list[str]:
    """THE EMBEDDERS TO GATE, each ONCE (operator, 2026-12-05: "The gate is per embedder, not per collection").

    Every distinct model named as an embed_model or query_model by a held collection whose run moved, or that has
    no run after the swap. The pass calls `louise hold embedder check <model>` once per line: one call gates that
    embedder for every collection on it (one full gate of the run, every other space's statement derived from the
    run's answers; app/hold), and `missing` then proves each collection holds its statement."""
    models: set[str] = set()
    for sides in collection_models(config_dir).values():
        for model in sides.values():
            if model not in before and model not in after:
                continue  # a model the pass does not run behind VeGa (none of the swap's business)
            if before.get(model) != after.get(model):
                models.add(model)
    return sorted(models)


def missing(config_dir: Path, data_dir: Path, after: dict[str, str]) -> list[str]:
    """The sides whose run after the swap has no statement in state/calibration/ (app/hold/runs.py `path_for`:
    `<role>-<run hex>.json`): "<collection>" for the document side, "<collection>:query" for the query side of an
    ASYMMETRIC space (its query model not its document model; 03 §3.6 (3): the gate runs "against its query
    encoder's in an asymmetric space" too — review, 2026-11-29: pubmed's query run moved today, its document run
    did not)."""
    out = []
    for name, sides in collection_models(config_dir).items():
        cal = Path(data_dir) / name / "state" / "calibration"
        wanted = [("document", sides.get("doc"), name)]
        if sides.get("query") and sides.get("query") != sides.get("doc"):
            wanted.append(("query", sides["query"], f"{name}:query"))
        for role, model, label in wanted:
            run = after.get(model or "")
            if not run:
                continue
            prefix = run.split(":", 1)[1]
            if not any(p.name.startswith(f"{role}-{prefix}") for p in cal.glob(f"{role}-*.json")):
                out.append(label)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    a = sub.add_parser("list")
    a.add_argument("--config", required=True, type=Path)
    a.add_argument("--before", required=True, type=Path)
    a.add_argument("--after", required=True, type=Path)
    m = sub.add_parser("missing")
    m.add_argument("--config", required=True, type=Path)
    m.add_argument("--data", required=True, type=Path)
    m.add_argument("--after", required=True, type=Path)
    args = ap.parse_args(argv)
    if args.verb == "list":
        for model in gate_list(args.config, read_runs(args.before), read_runs(args.after)):
            print(model)
        return 0
    lacking = missing(args.config, args.data, read_runs(args.after))
    for name in lacking:
        print(name)
    return 1 if lacking else 0


if __name__ == "__main__":
    sys.exit(main())
