"""A READING MADE ONCE ON THE NODE, ONE READER PER FIGURES FOLDER (W7 of
docs/notes/sisters-share-the-work.md; operator, 2026-12-20: "se ci sono
lavori in corso da fare, questo viene fatto una sola volta"). Step-sisters
whose methods have one author and one read key carry each other's readings
(`describer.carry_across`), the model asked once per figure; another author's
reading is never carried; and two readers of one figures folder never read at
once (`read_run.figures_lock`)."""
from __future__ import annotations

import hashlib
import json
import threading
import time

from app.hold import describer as d
from app.hold import model_pass, read_run
from app.plugins import step
from tests.hold.test_describer import METHOD, PIN, _answer, _counting, _describer, _fig, _load
from tests.hold import test_read_stage
from tests.hold.test_read_stage import NAME, _figs, _gate, _producer, _readings, _turn

SISTER = "louvre-described"
#: her read stage's fixture: the source, the model server and VeGa faked
stage = test_read_stage.stage


def _one(corpus):
    [p] = sorted(corpus.rglob("*.json"))
    return p


# ---- the carry across step-sisters (describer) -----------------------------

def test_a_reading_of_the_same_author_is_carried_and_the_model_not_asked(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    f, _ = _fig()
    d.read_batch(a, [f], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    desc, calls = _counting("another text")
    r = d.read_batch(b, [f], desc, pin=PIN, config_digest=lambda: PIN, load_of=_load,
                     sisters=[d.Sister("a", a, dict(METHOD))])
    assert (r.carried, r.written) == (1, 0) and not calls, "read once on the node"
    assert _one(b).read_bytes() == _one(a).read_bytes(), "the bytes a reading of her own would be"
    # and her plugin reads it as her record
    [ref] = list(step.SOURCE.discover(type("S", (), {"corpus_root": str(b)})()))
    assert step.SOURCE.parse(step.SOURCE.fetch(ref)).sections == [("", "A red field.")]


def test_her_own_record_moved_is_carried_with_her_source(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    f, _ = _fig()
    d.read_batch(a, [f], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    hers = d.Figure(f.source_uid, "9" * 32, "sha256:" + "8" * 64, f.figure_sha256, f.load)
    assert d.carry_across(b, hers, METHOD, [d.Sister("a", a, METHOD)]) == "a"
    got = json.loads(_one(b).read_bytes())
    assert got["source"]["content_hash"] == "9" * 32 and got["text"] == "A red field."
    assert got["carry_key"] == d.carry_key(hers, METHOD)


def test_another_author_is_never_carried(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    f, _ = _fig()
    d.read_batch(a, [f], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    prompt = "Describe."
    others = {
        "another prompt": dict(METHOD, prompt={"text": prompt, "sha256": hashlib.sha256(prompt.encode()).hexdigest()}),
        "another model": dict(METHOD, model=dict(METHOD["model"], label="y")),
        "another decoding": dict(METHOD, decoding=dict(METHOD["decoding"], max_tokens=512)),
    }
    for why, other in others.items():
        assert d.carry_across(b, f, METHOD, [d.Sister("a", a, other)]) is None, why
        assert not list(b.rglob("*.json")), why
    desc, calls = _counting("x")
    d.read_batch(b, [f], desc, pin=PIN, config_digest=lambda: PIN, load_of=_load,
                 sisters=[d.Sister("a", a, others["another prompt"])])
    assert calls, "another author's reading: read here"


def test_a_reading_written_under_another_method_than_hers_now_is_not_carried(tmp_path):
    """Her file is a reading of HER method as it is: one left from an older
    method (its carry key not hers) is not carried as hers."""
    a, b = tmp_path / "a", tmp_path / "b"
    f, _ = _fig()
    prompt = "Describe."
    old = dict(METHOD, prompt={"text": prompt, "sha256": hashlib.sha256(prompt.encode()).hexdigest()})
    d.read_batch(a, [f], d.Describer("http://m", "x", old, post=_describer().post), pin=PIN,
                 config_digest=lambda: PIN, load_of=_load)
    assert d.carry_across(b, f, METHOD, [d.Sister("a", a, METHOD)]) is None


# ---- two step-sisters on one source (the read stage) ---------------------------

def _sisters(stage, monkeypatch):
    """`SISTER`: the identical method on the same source, her corpus her own."""
    codex = stage["codex"]
    real = read_run.col.read
    monkeypatch.setattr(read_run.col, "read", lambda root, name: codex if name in (NAME, SISTER)
                        else real(root, name))
    corpus_b = stage["corpus"].parent / "corpus-b"
    a = _producer(stage, sisters=lambda m: [d.Sister(SISTER, corpus_b, m)])
    b = _producer(stage, sisters=lambda m: [d.Sister(NAME, stage["corpus"], m)])
    b.name, b.corpus_root = SISTER, corpus_b
    return a, b, corpus_b


def test_two_step_sisters_of_one_method_ask_the_model_once_per_figure(stage, monkeypatch):
    stage["src"].put(1, [(f"met:{i}", [x]) for i, x in enumerate(_figs(3))])
    _gate(stage)
    a, b, corpus_b = _sisters(stage, monkeypatch)
    landed: list[int] = []
    b.landed = lambda: landed.append(1)
    assert _turn(a).asked == 3 and len(stage["streamed"]) == 3
    r = _turn(b)
    assert r.asked == 0 and r.cheap == 3 and len(stage["streamed"]) == 3, "the model is not asked again"
    assert sorted(p.read_bytes() for p in corpus_b.rglob("*.json")) == \
        sorted(p.read_bytes() for p in _readings(stage))
    assert len(landed) == 3, "each reading carried in is one her scan owes"
    assert read_run.progress(stage["root"], SISTER)["carried"] == 3


def test_a_sister_reads_what_was_not_read_yet_and_the_first_carries_it_back(stage, monkeypatch):
    f = _figs(4)
    stage["src"].put(1, [(f"met:{i}", [x]) for i, x in enumerate(f)])
    _gate(stage)
    a, b, _ = _sisters(stage, monkeypatch)
    assert _turn(a, budget=2).asked == 2
    assert _turn(b).asked == 2, "the two A read are carried, the other two read here"
    stage["streamed"].clear()
    assert _turn(a).asked == 0 and stage["streamed"] == []
    assert len(_readings(stage)) == 4


def test_two_readers_of_one_figures_folder_never_read_at_once(stage, monkeypatch):
    stage["src"].put(1, [("met:1", [_figs(1)[0]])])
    _gate(stage)
    a, b, _ = _sisters(stage, monkeypatch)
    assert a.blocked() is None, "the first holds the folder for her turn"
    t0 = time.monotonic()
    why = b.blocked()
    assert why and why.startswith("waits: ") and NAME in why and "one reader per figures folder" in why
    assert time.monotonic() - t0 < 2.0, "told at once, never waited for"
    a.end_turn(model_pass.TurnResult())
    assert b.blocked() is None, "the folder given back at her turn's end"
    b.end_turn(model_pass.TurnResult())


def test_the_folder_lock_is_one_holder_across_threads_and_never_hangs(tmp_path, monkeypatch):
    monkeypatch.setattr(read_run.col, "shard_dir_of", lambda root, name: tmp_path / "met-shard")
    held, told = threading.Event(), []

    def first():
        with read_run.figures_lock(tmp_path, "met", NAME):
            held.set()
            time.sleep(0.3)
    t = threading.Thread(target=first)
    t.start()
    held.wait(5)
    try:
        with read_run.figures_lock(tmp_path, "met", SISTER):
            told.append("entered")
    except read_run.ReadBusy as e:
        told.append(str(e))
    t.join(5)
    assert told and told[0].startswith("waits: ") and NAME in told[0]
    with read_run.figures_lock(tmp_path, "met", SISTER):
        pass
    # keyed on the folder's physical identity: a second name for it is the same lock
    (tmp_path / "alias").symlink_to(tmp_path / "met-shard", target_is_directory=True)
    (tmp_path / "met-shard").mkdir(exist_ok=True)
    monkeypatch.setattr(read_run.col, "shard_dir_of",
                        lambda root, name: tmp_path / ("alias" if name == "met-alias" else "met-shard"))
    with read_run.figures_lock(tmp_path, "met", NAME):
        try:
            with read_run.figures_lock(tmp_path, "met-alias", SISTER):
                raise AssertionError("one folder, two readers")
        except read_run.ReadBusy:
            pass


def test_a_sister_of_the_same_author_with_another_check_carries_the_first_text_rechecked(tmp_path):
    """Her check reads other fields (the Louvre's against the Met's): the same
    author, the same first reading — carried, and HER check runs on it
    without the model; the bytes a fresh read of hers would write."""
    from tests.hold.test_describer_check import CARPEAUX, CHECKED, RODIN, _batch, _figure, _file, _server
    from app.hold import attribution as at
    other_fields = CHECKED | {"check": CHECKED["check"] | {"fields": dict(at.DEFAULT_FIELDS), "version": 99}}
    text = 'A marble group signed "A. Rodin".'
    f, _ = _figure(fields=CARPEAUX)
    _batch(tmp_path / "a", [f], _server(_answer(text), _answer("A marble group."))[0])
    hers, _ = _figure(fields=RODIN, content_hash="9" * 32)
    desc, asked = _server()
    desc = d.Describer("http://m", "x", other_fields, post=desc.post)
    r = d.read_batch(tmp_path / "b", [hers], desc, pin=PIN, config_digest=lambda: PIN, load_of=_load,
                     sisters=[d.Sister("a", tmp_path / "a", CHECKED)])
    assert (r.carried, r.written) == (1, 0) and not asked
    fresh, _ = _server(_answer(text))
    d.read_batch(tmp_path / "c", [hers], d.Describer("http://m", "x", other_fields, post=fresh.post),
                 pin=PIN, config_digest=lambda: PIN, load_of=_load)
    assert _file(tmp_path / "b") == _file(tmp_path / "c")
    # her first text disagreeing with HER record: the model must correct it — read again
    desc2, asked2 = _server(_answer("A marble group."))
    desc2 = d.Describer("http://m", "x", other_fields, post=desc2.post)
    r = d.read_batch(tmp_path / "d", [f], desc2, pin=PIN, config_digest=lambda: PIN, load_of=_load,
                     sisters=[d.Sister("a", tmp_path / "a", CHECKED)])
    assert r.written == 1 and asked2
