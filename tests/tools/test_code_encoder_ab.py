"""tools/measure/code_encoder_ab.py: the judged set about Louise and its
scoring (docs/notes/code-collections.md, stage c). No encoder: vectors are
made here."""
import json
from pathlib import Path

import numpy as np
import pytest

from app.plugins.git import pysplit, tree
from tools.measure import code_encoder_ab as ab

ROOT = Path(__file__).resolve().parents[2]


def test_the_set_has_30_to_50_questions_each_with_a_kind():
    qs = ab.load_questions()
    assert 30 <= len(qs) <= 50
    assert {q["kind"] for q in qs} <= {"how", "interface", "config"}
    assert len({q["question"] for q in qs}) == len(qs)


def test_every_judged_record_exists_in_this_tree():
    """A rename that moves a judged symbol fails here, not on the node."""
    fix = f"update {ab.QUESTIONS.relative_to(ROOT)} to the code's new name"
    for q in ab.load_questions():
        for path, qualname in q["relevant"]:
            p = ROOT / path
            assert p.is_file(), f"question {q['id']} names {path}, which is gone: {fix}"
            if qualname:
                names = {u.qualname for u in pysplit.split(p.read_text())}
                assert qualname in names, f"question {q['id']} names {path}#{qualname}, which is gone: {fix}"


def test_qrels_refuses_a_record_the_tree_lacks():
    qs = [{"id": 1, "question": "x", "kind": "how", "relevant": [["a.py", "f"]]}]
    assert ab.qrels(qs, {tree.uid("a.py", "f")}) == {1: [tree.uid("a.py", "f")]}
    with pytest.raises(SystemExit, match="q1 a.py#f"):
        ab.qrels(qs, set())


def test_a_document_scores_its_best_chunk_and_rr_takes_any_relevant():
    docs = np.array([[1, 0], [0, 1], [0.6, 0.8]], dtype=np.float32)
    ranked = ab.ranks(docs, ["a", "b", "b"], np.array([[0, 1], [1, 0]], dtype=np.float32))
    assert ranked[0][:2] == ["b", "a"] and ranked[1][:2] == ["a", "b"]
    assert ab.rr(["x", "y", "z"], {"z", "q"}) == pytest.approx(1 / 3)
    assert ab.rr(["x"] * 10 + ["z"], {"z"}) == 0.0


def test_embed_and_score_end_to_end(tmp_path, monkeypatch):
    qs = [{"id": 1, "question": "alpha", "kind": "how", "relevant": [["a.py", ""]]},
          {"id": 2, "question": "beta", "kind": "config", "relevant": [["b.py", ""]]}]
    qfile = tmp_path / "q.jsonl"
    qfile.write_text("".join(json.dumps(q) + "\n" for q in qs))
    monkeypatch.setattr(ab, "QUESTIONS", qfile)
    monkeypatch.setattr(ab, "load_questions", lambda path=qfile: [json.loads(x) for x in qfile.read_text().splitlines()])
    ua, ub = tree.uid("a.py", ""), tree.uid("b.py", "")
    (tmp_path / "chunks.jsonl").write_text(json.dumps({"uid": ua, "id": "1", "text": "alpha"}) + "\n"
                                           + json.dumps({"uid": ub, "id": "2", "text": "beta"}) + "\n")
    (tmp_path / "qrels.json").write_text(json.dumps({"1": [ua], "2": [ub]}))
    vec = {"alpha": [1.0, 0.0], "beta": [0.0, 1.0]}
    ab.embed(tmp_path, "good", "x", encode=lambda t, query: [vec[s] for s in t])
    ab.embed(tmp_path, "bad", "x", encode=lambda t, query: [vec[s][::-1] if query else vec[s] for s in t])
    got = ab.score(tmp_path)
    assert got["encoders"]["good"]["mrr@10"] == 1.0 and got["encoders"]["bad"]["mrr@10"] == 0.5
    assert got["encoders"]["good"]["by_kind"] == {"config": 1.0, "how": 1.0}
    assert got["pairs"]["bad - good"]["mean"] == -0.5


def test_chunks_cuts_the_trees_records_by_the_fixed_layer(tmp_path):
    from tests.test_git_plugin import _landed
    root, _commits = _landed(tmp_path)
    qfile = tmp_path / "q.jsonl"
    qfile.write_text(json.dumps({"id": 1, "question": "connect?", "kind": "how",
                                 "relevant": [["app/store/db.py", "connect"]]}) + "\n")
    got = ab.chunks(tmp_path / "out", root, None, 512, questions=qfile)
    assert got["questions"] == 1 and got["records"] == 17 and got["chunks"] >= 15   # a binary and an empty file cut none
    lines = (tmp_path / "out" / "chunks.jsonl").read_text().splitlines()
    assert any(json.loads(x)["uid"] == tree.uid("app/store/db.py", "connect") for x in lines)
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"id": 1, "question": "x", "kind": "how",
                               "relevant": [["app/store/db.py", "gone"]]}) + "\n")
    with pytest.raises(SystemExit, match="gone"):
        ab.chunks(tmp_path / "out2", root, None, 512, questions=bad)
