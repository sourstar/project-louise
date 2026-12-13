"""tools/measure/rerank_why.py: why one reranker arm loses to another, read
from rerank_bench's files alone."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tools.measure import rerank_why as rw

SETTINGS = {"catalog_first": True, "rerank_fuse": False, "language_order": "score"}
HEADER = {"tool": "rerank_bench capture", "set": "s", "relevant": 1, "exhaustive": True, "retrieval": SETTINGS}


def _write(path: Path, header: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(x) + "\n" for x in [{"header": header}, *rows]), encoding="utf-8")


def _cand(n: int, lang: str, relevant: bool, text: str = "x" * 500) -> dict[str, Any]:
    return {"uid": f"g:{n}", "lang": lang, "leg_ranks": {"vector": n}, "query_sent": f"q-{lang}",
            "chunks": [{"chunk_id": f"g:{n}:0:1", "text": text,
                        "target": "w" if relevant else None, "grade": 1 if relevant else None}]}


def _set(tmp_path: Path, *, mixed: int = 12, single: int = 3, offset: float = 2.0) -> Path:
    """`mixed` lists in the fused order en, it(relevant), en, it, it: arm A
    scores the relevant record highest and both languages' other records
    alike; arm B is A with `offset` added to every English record. `single` lists hold Italian records only, where
    A and B agree."""
    caps, ra, rb_ = [], [], []
    for q in range(mixed):
        cands = [_cand(0, "en", False), _cand(1, "it", True, "y" * 2000), _cand(2, "en", False),
                 _cand(3, "it", False), _cand(4, "it", False)]
        a = [[0.4], [0.9], [0.2], [0.4], [0.2]]
        b = [[s[0] + (offset if c["lang"] == "en" else 0.0)] for s, c in zip(a, cands)]
        calls = [{"query": "q-en"}, {"query": "q-it"}]
        caps.append({"key": f"m{q}", "kind": "descriptive", "lang": "it", "query": "q", "targets": {"w": 1},
                     "plan": {"core": "q", "query_lang": "it"}, "candidates": cands})
        ra.append({"key": f"m{q}", "scores": a, "calls": calls, "ms": 1.0, "warm": True, "cut": 0})
        rb_.append({"key": f"m{q}", "scores": b, "calls": calls, "ms": 1.0, "warm": True, "cut": 0})
    for q in range(single):
        cands = [_cand(0, "it", False), _cand(1, "it", True)]
        s = [[0.2], [0.8]]
        calls = [{"query": "q-it"}]
        caps.append({"key": f"s{q}", "kind": "title", "lang": "it", "query": "q", "targets": {"w": 1},
                     "plan": {"core": "q", "query_lang": "it"}, "candidates": cands})
        ra.append({"key": f"s{q}", "scores": s, "calls": calls, "ms": 1.0, "warm": True, "cut": 0})
        rb_.append({"key": f"s{q}", "scores": s, "calls": calls, "ms": 1.0, "warm": True, "cut": 1})
    cap = tmp_path / "s.jsonl"
    _write(cap, HEADER, caps)
    _write(tmp_path / "s.A.jsonl", {"arm": "A"}, ra)
    _write(tmp_path / "s.B.jsonl", {"arm": "B"}, rb_)
    return cap


def test_a_loss_that_comes_from_comparing_languages_goes_away_when_they_are_kept_apart(tmp_path):
    r = rw.why(_set(tmp_path), "A", "B")
    shipped, slots = r["orders"]["shipped"], r["orders"]["slots"]
    # mixed lists: A puts the relevant record 1st, B 3rd (two English above it)
    assert shipped["A"] == 1.0 and shipped["B"] == round((12 / 3 + 3) / 15, 4)
    assert shipped["vs"]["delta"] < 0 and shipped["vs"]["worse"] == 12
    # slots: Italian keeps the fused order's 2nd place for both arms
    assert slots["vs"]["delta"] == 0.0 and slots["A"] == slots["B"]
    assert r["by_list_langs"]["one language"]["vs"]["delta"] == 0.0
    assert r["by_list_langs"]["two or more"]["vs"]["delta"] < 0
    assert set(r["by_kind"]) == {"descriptive", "title"}
    assert r["by_relevant_length"]["1k-3k chars"]["n"] == 12 and r["by_relevant_length"]["<1k chars"]["n"] == 3
    assert r["by_cut"]["window cut a text"]["n"] == 3


def test_the_scale_by_language_and_the_displacement_name_the_offset(tmp_path):
    r = rw.why(_set(tmp_path), "A", "B")
    sa, sb = r["scale"]["A"], r["scale"]["B"]
    assert set(sb["langs"]) == {"en", "it"} and sb["langs"]["en"]["n"] == 24
    assert sa["spread"] == 0.0 and sb["spread"] > 1, "B's English records sit higher than its Italian ones"
    assert r["displaced"] == {"queries": 12, "above": 24, "other_lang": 24}
    text = rw.markdown(r)
    assert "order: slots" in text and "Displaced by" in text and "spread" in text


def test_identical_arms_differ_nowhere(tmp_path):
    r = rw.why(_set(tmp_path, offset=0.0), "A", "B")
    assert all(s["vs"]["delta"] == 0.0 for s in r["orders"].values())
    assert r["displaced"]["queries"] == 0


def test_from_the_command_line(tmp_path, capsys):
    cap = _set(tmp_path)
    assert rw.main([str(cap), "--a", "A", "--b", "B", "--out", str(tmp_path / "why")]) == 0
    out = capsys.readouterr().out
    assert "order: shipped" in out and "## [descriptive] m0 (it): q" in out
    worst = json.loads((tmp_path / "why.json").read_text())["worst"]
    assert len(worst) == 8 and worst[0]["B"][0]["lang"] == "en" and worst[0]["A"][0]["relevant"]
    assert json.loads((tmp_path / "why.json").read_text())["queries"] == 15


def test_the_separation_is_scale_free_and_split_by_length_and_language(tmp_path):
    r = rw.why(_set(tmp_path), "A", "B")
    sa, sb = r["separation"]["A"], r["separation"]["B"]
    # mixed lists: the relevant Italian chunk (2,000 chars) against four others
    assert sa["length"]["2k-3k"] == {"pairs": 48, "auc": 1.0}
    assert sb["length"]["2k-3k"] == {"pairs": 48, "auc": 0.5}, "two of four English chunks above it"
    assert sa["length"]["<1k"] == {"pairs": 3, "auc": 1.0} and sa["lang"]["it"]["pairs"] == 51
    assert "| length 2k-3k | 48 | 1.0 | 0.5 |" in rw.markdown(r)
