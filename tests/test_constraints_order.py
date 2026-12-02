"""constraints.txt is in `pip freeze`'s own order (München, 2026-12-02: the
staging of 2838b998 refused to promote — "the staged image moved off
constraints.txt" — because #1120 put hpack before hf-xet; the staging step
diffs the built image's freeze against this file line by line,
deploy/16f/deploy-louise-madlad-t5.sh). pip freeze sorts by the
distribution's name lower-cased (pip's operations/freeze.py), so the same
pins in another order fail a deploy that no other test sees."""
from __future__ import annotations

from pathlib import Path

CONSTRAINTS = Path(__file__).resolve().parents[1] / "constraints.txt"


def _names(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "-")):
            continue
        out.append(s.split(";")[0].split("==")[0].split(">=")[0].split("[")[0].strip())
    return out


def test_constraints_are_in_pip_freezes_order():
    names = _names(CONSTRAINTS.read_text(encoding="utf-8"))
    assert names, "constraints.txt names no pin"
    out_of_order = [(a, b) for a, b in zip(names, names[1:]) if a.lower() > b.lower()]
    assert not out_of_order, (f"constraints.txt is not in pip freeze's order (name lower-cased): {out_of_order}; "
                              "the staging step diffs the image's freeze against it line by line")


def test_the_check_sees_the_case_that_failed_the_staging():
    names = _names("h2==4.4.1\nhpack==4.2.0\nhf-xet==1.7.0\n")
    assert [(a, b) for a, b in zip(names, names[1:]) if a.lower() > b.lower()] == [("hpack", "hf-xet")]
