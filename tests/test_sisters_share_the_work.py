"""SISTERS SHARE EVERYTHING THEY CAN, AND ANY WORK IS DONE ONCE (operator,
2026-12-20, non-negotiable; CLAUDE.md, 02 §2.7): every stage and maintainer
pass is in app/hold/sister_work.py's table, and none is done twice."""
import ast
import inspect

from app.hold import sister_work
from app.node import worker, worker_maintain


def _called_by(fn) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(inspect.getsource(fn))):
        if isinstance(node, ast.Call):
            f = node.func
            names.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return names


def test_every_stage_and_maintainer_pass_says_whether_sisters_share_it():
    maintainer = {n for n in _called_by(worker_maintain._maintain_one)
                  if n.startswith("_") or n == "roll"} - {"log_event", "get_rolled"}
    missing = (set(worker.STAGES) | maintainer) - set(sister_work.WORK)
    assert not missing, (f"say in app/hold/sister_work.py whether sisters share {sorted(missing)} "
                         f"(SHARED, OWN with its reason, or TWICE)")


def test_every_entry_is_one_of_the_three():
    for name, (status, why) in sister_work.WORK.items():
        assert status in (sister_work.SHARED, sister_work.OWN, sister_work.TWICE), name
        assert why.strip(), name


def test_no_work_is_done_twice_by_sisters():
    assert sister_work.twice() == [], (
        "sisters still do this work twice (docs/notes/sisters-share-the-work.md): "
        + "; ".join(f"{k}: {sister_work.WORK[k][1]}" for k in sister_work.twice()))
