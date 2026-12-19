"""RAGE's origin-only gate (app/rage/origin_only.py; operator, 2026-12-11:
"This must be enforced by RAGE, it cannot be a check in the collection's
code"): a member the Codex marks origin-only is never served, announced or
answered; a snapshot lists no figures part for it; and the code is held to
it — every peer path reaches RAGE's gate, and no module outside app/rage/
decides on the mark."""
from types import SimpleNamespace


from app.hold import codex as cx
from app.rage import origin_only
from app.share import seeder
from tests.hold.test_origin_only import TERMS, _v15


# -- the one gate --------------------------------------------------------------

def _collection(origin_only=("figures",)):
    lic = cx.License("yellow", TERMS, origin_only=origin_only)
    return SimpleNamespace(name="louvre", codex=SimpleNamespace(license=lic), share_slices=None,
                           share_kinds=None)


def test_a_figures_member_of_an_origin_only_collection_is_never_served():
    c = _collection()
    assert "origin-only" in origin_only.refusal(c, "figures-all")
    assert not seeder.serves(c, "figures-all")
    assert origin_only.refusal(c, "records-all") is None
    assert seeder.serves(c, "records-all"), "the records travel as the class says"
    assert seeder.serves(_collection(None), "figures-all"), "no mark, nothing changes"


def test_the_pull_gate_names_it_before_anything_else(monkeypatch):
    monkeypatch.setattr(seeder, "wants_serving", lambda c: True)
    from app.engines import licensing
    monkeypatch.setattr(licensing, "state_for", lambda c: "acknowledged")
    c = _collection()
    assert "origin-only" in seeder.refusal(c, "figures-all")
    assert seeder.refusal(c, "records-all") is None


# -- the guard: every path that hands content to a peer asks the gate -----------

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

#: the paths that hand a SHARD's members to another peer, and the gate each
#: asks: the seeder's served tree, the digest (what is announced), the pull
#: answer (a part patch). Both seeder gates reach RAGE's (below).
PEER_PATHS = {
    "app/share/seeder.py": {"serves"},
    "app/share/gossip.py": {"refusal", "serves"},
    "app/share/messages.py": {"refusal"},
}
#: the functions that ARE the gate, and what each must call in app.rage.origin_only
REACHES_RAGE = {
    ("app/share/seeder.py", "serves"): "refusal",
    ("app/share/seeder.py", "refusal"): "refusal",
    ("app/hold/snapshot.py", "_figures_shards"): "figures_line",
    # a step-sister of an origin-only source is never shared (origin-only-content.md §6, D1)
    ("app/hold/step_create.py", "codex_dict"): "derived_privacy",
}
#: the only modules outside app/rage/ that touch the mark: the Codex STATES
#: it (09 §9.3), the template WRITES the plugin's declaration into it. Neither
#: decides what may travel; that is RAGE's alone.
STATES_THE_MARK = {
    "app/hold/codex.py": "the Codex's field, its validation and its one reading",
    "app/hold/template.py": "writes the plugin's declaration into the Codex; refuses a recipe that sets it",
}
#: every other module that lists a snapshot's members or reads its figures
#: parts, and why it hands nothing to a peer. A snapshot of an origin-only
#: collection lists no figures part at all (RAGE's `figures_line`), so
#: these see none either way; the list is held to the code below.
LOCAL = {
    "app/share/members.py": "it MAKES the member list; every peer path above filters it",
    "app/share/holdings.py": "the fetching side's wanted list and this copy's own summary",
    "app/share/frozen.py": "a frozen collection's alignment, read locally",
    "app/surfaces/louise.py": "operator commands on this node's own copy",
    "app/hold/integrity.py": "verifies this node's own SHARD",
    "app/hold/anchor.py": "a certifier's anchor names member roots, it moves no byte",
    "app/hold/seed.py": "seeds a new collection from this node's own parts",
    "app/hold/shard.py": "this node's own SHARD on disk",
    "app/hold/snapshot.py": "`figures_unlisted` compares this node's own snapshot with its own SHARD, "
                            "after asking RAGE's `figures_listed`",
    "app/hold/carry.py": "carries between this node's own collections",
    "app/hold/line_carry.py": "carries between this node's own collections",
}


def _calls(tree) -> set[str]:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            out.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return out


def _touches_members(tree) -> bool:
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and (getattr(n.func, "attr", None) or getattr(n.func, "id", None)) \
                == "members_of":
            return True
        if isinstance(n, ast.Attribute) and n.attr == "figures" and isinstance(n.value, ast.Name) \
                and n.value.id in ("snap", "snapshot"):
            return True
    return False


def test_every_peer_path_asks_the_gate():
    for rel, gates in PEER_PATHS.items():
        calls = _calls(ast.parse((APP.parent / rel).read_text(encoding="utf-8")))
        assert gates <= calls, f"{rel} no longer asks {sorted(gates - calls)}"


def _function(tree, name):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
            return n
    raise AssertionError(f"no function {name}")


def _calls_rage(fn, what: str) -> bool:
    """`fn` imports app.rage.origin_only and calls its `what`."""
    imports = any(isinstance(n, ast.ImportFrom) and n.module == "app.rage"
                  and any(a.name == "origin_only" for a in n.names) for n in ast.walk(fn))
    aliases = {a.asname or a.name for n in ast.walk(fn) if isinstance(n, ast.ImportFrom)
               and n.module == "app.rage" for a in n.names if a.name == "origin_only"}
    calls = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == what
                and isinstance(n.func.value, ast.Name) and n.func.value.id in aliases
                for n in ast.walk(fn))
    return imports and calls


def test_the_gate_is_rage_s():
    """Operator, 2026-12-11: "This must be enforced by RAGE, it cannot be a
    check in the collection's code." Each gate function reaches RAGE's."""
    for (rel, fn), what in REACHES_RAGE.items():
        tree = ast.parse((APP.parent / rel).read_text(encoding="utf-8"))
        assert _calls_rage(_function(tree, fn), what), \
            f"{rel}:{fn} no longer asks app.rage.origin_only.{what}"


def _reads_the_mark(tree) -> bool:
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and n.attr == "origin_only" \
                and not (isinstance(n.value, ast.Name) and n.value.id in ("origin_only", "rage_origin_only")):
            return True
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "origin_only":
            return True
        # a string-keyed read: `d["license"].get("origin_only")`, `getattr(x, "origin_only")`
        if isinstance(n, ast.Constant) and n.value == "origin_only":
            return True
    return False


def test_no_module_outside_rage_decides_on_the_mark():
    found = set()
    for p in APP.rglob("*.py"):
        rel = str(p.relative_to(APP.parent))
        if rel.startswith("app/rage/"):
            continue
        if _reads_the_mark(ast.parse(p.read_text(encoding="utf-8"))):
            found.add(rel)
    assert not (found - set(STATES_THE_MARK)), \
        f"reads `origin_only` outside RAGE: {sorted(found - set(STATES_THE_MARK))}; ask app.rage.origin_only"
    assert not (set(STATES_THE_MARK) - found), f"stale: {sorted(set(STATES_THE_MARK) - found)}"


def test_every_module_listing_members_is_a_gated_path_or_named_local():
    found = set()
    for p in APP.rglob("*.py"):
        rel = str(p.relative_to(APP.parent))
        if _touches_members(ast.parse(p.read_text(encoding="utf-8"))):
            found.add(rel)
    unnamed = found - set(PEER_PATHS) - set(LOCAL)
    assert not unnamed, f"list a snapshot's members or figures without the gate: {sorted(unnamed)}"
    stale = (set(LOCAL) | set(PEER_PATHS)) - found
    assert not stale, f"named here and no longer listing members: {sorted(stale)}"


# -- the snapshot lists none -------------------------------------------------------

def _shard(tmp_path, slice_="all", n=1):
    from app.hold import shard as shard_mod
    s = SimpleNamespace(slice=slice_, n=n, path=f"records/{slice_}/{n:05d}.jsonl.zst")
    return s, tmp_path / shard_mod.figures_path(slice_, n)


def test_an_origin_only_snapshot_lists_no_figures_part_and_its_containers_stay(tmp_path, monkeypatch):
    """The Met's template (Architecture, 2026-12-11, A3; 09 §9.5 amended): the
    records name figures and a container is held beside the shard, as for the
    Met; the snapshot lists none of it, so nothing of it is published."""
    from app.hold import snapshot as sn
    codex = cx.from_dict(_v15())
    s, container = _shard(tmp_path)
    monkeypatch.setattr(sn, "_names_no_figures", lambda p: False)
    container.parent.mkdir(parents=True)
    container.write_bytes(b"plates")
    assert sn._figures_shards(tmp_path, codex, [s]) == ()
    assert container.read_bytes() == b"plates", "held on this node, untouched"
