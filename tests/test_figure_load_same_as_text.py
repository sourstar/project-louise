"""tests/test_figure_load_same_as_text.py — the figures load's text is the
text run's (docs/notes/one-nemotron-load.md V4; operator, 2026-12-25: "the
combined embedder has been made to numerically match the text only embedder,
now you consider the text embeddings like made by the combined embedder").

Its sixteen fingerprint answers, byte for byte the text run's statement's
`fingerprint`, in both orders: that statement is its verdict, recorded, and
every reader (the write check, `text_load`, the re-check) admits it; other
bytes, and the gate measures as ever."""
from types import SimpleNamespace

import pytest

from app.engines import run_check
from app.hold import codex as codex_mod, embedder as emb, fingerprint, runs as runs_mod

TEXT_W = "sha256:" + "11" * 32
TEXT_RUN = "sha256:" + "a1" * 32
FIG_RUN = "sha256:" + "f1" * 32
SPACE = "sha256:" + "5a" * 32
DIM = 4


def _codex():
    space = SimpleNamespace(
        encoder=SimpleNamespace(weights=TEXT_W),
        figures=SimpleNamespace(projector="sha256:" + "22" * 32),
        calibration=SimpleNamespace(min_pass=1), tolerance="0.999")
    return SimpleNamespace(space=space, space_id=SPACE, version=3)


def _vec(i: int, bump: float = 0.0) -> list[float]:
    return [1.0 + i + bump, 0.5, 0.25, 0.125]


SIXTEEN = [_vec(i) for i in range(16)]


@pytest.fixture(autouse=True)
def _no_held_collections(monkeypatch):
    from app.rage import family
    monkeypatch.setattr(family, "held_collections", lambda: [])


@pytest.fixture
def held(monkeypatch, tmp_path):
    """{collection: {run: body}} as each collection's signed statements read."""
    state: dict = {"gutenberg": {TEXT_RUN: {"run": TEXT_RUN, "ok": True, "encoder_weights": TEXT_W,
                                            "fingerprint": fingerprint.of(SIXTEEN)}},
                   "louvre": {}}
    for n in state:
        (tmp_path / n / "state" / "calibration").mkdir(parents=True)
    monkeypatch.setattr(runs_mod, "statements",
                        lambda root, name, codex, role="document", *, signer: dict(state.get(name, {})))
    monkeypatch.setattr(runs_mod, "passing", lambda body, codex: bool(body.get("ok")))
    monkeypatch.setattr(run_check, "signer", lambda key=None: "me")
    return tmp_path, state


def _record(root, name="gutenberg", fp=None):
    runs_mod.record_same(root, name, space_id=SPACE, role="document", run_id=FIG_RUN, as_run=TEXT_RUN,
                         fingerprint=fp or fingerprint.of(SIXTEEN), at="2026-12-25T23:00:00Z")


def test_without_a_record_the_figure_run_is_unvalidated(held):
    root, _ = held
    assert FIG_RUN not in runs_mod.statements_for_space(root, "gutenberg", _codex(), signer="me")
    with pytest.raises(runs_mod.RunUnvalidated):
        runs_mod.check(root, "gutenberg", _codex(), {FIG_RUN}, signer="me", batched=False)


def test_a_record_holds_the_figure_run_to_the_text_statement(held):
    root, _ = held
    _record(root)
    got = runs_mod.statements_for_space(root, "gutenberg", _codex(), signer="me")[FIG_RUN]
    assert got["run"] == TEXT_RUN and got["same_as"]["run"] == FIG_RUN
    runs_mod.check(root, "gutenberg", _codex(), {FIG_RUN}, signer="me", batched=False)


def test_a_sibling_of_the_space_borrows_the_record_and_keeps_a_copy(held):
    root, state = held
    _record(root)
    state["louvre"] = dict(state["gutenberg"])
    assert FIG_RUN in runs_mod.statements_for_space(root, "louvre", _codex(), signer="me")
    assert (root / "louvre" / "state" / "gate-same.json").is_file()


def test_a_record_whose_fingerprint_is_not_the_statement_s_admits_nothing(held):
    root, _ = held
    _record(root, fp="sha256:" + "00" * 32)
    assert FIG_RUN not in runs_mod.statements_for_space(root, "gutenberg", _codex(), signer="me")


def test_a_failing_text_statement_admits_nothing(held):
    root, state = held
    state["gutenberg"][TEXT_RUN]["ok"] = False
    _record(root)
    assert FIG_RUN not in runs_mod.statements_for_space(root, "gutenberg", _codex(), signer="me")


def test_set_aside_takes_the_record_with_it(held):
    root, _ = held
    _record(root)
    runs_mod.set_aside(root, "gutenberg", _codex(), FIG_RUN)
    assert FIG_RUN not in runs_mod.statements_for_space(root, "gutenberg", _codex(), signer="me")
    assert (root / "gutenberg" / "state" / "calibration" / "set-aside" / "gate-same.json").is_file()


# ---- the step before the gate (run_check._same_as_text) -----------------------------

class _One:
    def __init__(self, answer, run=FIG_RUN):
        self.answer, self.run, self.runs, self.asked = answer, run, set(), 0

    def __call__(self, texts):
        self.asked += len(texts)
        self.runs = {self.run}
        return self.answer(texts)


def _texts():
    return [f"t{i:03d}" + "x" * i for i in range(512)]


def _wire(monkeypatch, one):
    monkeypatch.setattr(emb, "gate_texts", lambda codex, role, items: list(items))
    monkeypatch.setattr(run_check, "answers", lambda recipe, **kw: one)
    monkeypatch.setattr(run_check, "_mark", lambda *a, **k: None)


def _answer_like_text(texts):
    pos = {t: k for k, t in enumerate(_sixteen_texts())}
    return [SIXTEEN[pos[t]] for t in texts]


def _sixteen_texts():
    t = _texts()
    return [t[i] for i in fingerprint.indices(t)]


def _stated(weights):
    return SimpleNamespace(run_id=FIG_RUN, weights=weights)


def test_the_figure_load_with_the_text_bytes_is_held_to_the_text_statement(held, monkeypatch):
    root, _ = held
    one = _One(_answer_like_text)
    _wire(monkeypatch, one)
    codex = _codex()
    got = run_check._same_as_text(root, "gutenberg", codex, None, "document",
                                  _stated(codex_mod.figures_load_weights(codex.space)), _texts(),
                                  key=None, now="2026-12-25T23:00:00Z", kw={})
    assert got is not None and got["run"] == TEXT_RUN
    assert one.asked == 32, "the sixteen, in both orders: no gate"
    runs_mod.check(root, "gutenberg", codex, {FIG_RUN}, signer="me", batched=False)


def test_other_bytes_leave_it_to_the_gate(held, monkeypatch):
    root, _ = held
    one = _One(lambda texts: [[v[0] + 1e-6, *v[1:]] for v in _answer_like_text(texts)])
    _wire(monkeypatch, one)
    codex = _codex()
    assert run_check._same_as_text(root, "gutenberg", codex, None, "document",
                                   _stated(codex_mod.figures_load_weights(codex.space)), _texts(),
                                   key=None, now=None, kw={}) is None
    assert FIG_RUN not in runs_mod.statements_for_space(root, "gutenberg", codex, signer="me")


def test_another_run_or_the_figures_role_is_never_asked(held, monkeypatch):
    root, _ = held
    one = _One(_answer_like_text)
    _wire(monkeypatch, one)
    codex = _codex()
    load = codex_mod.figures_load_weights(codex.space)
    assert run_check._same_as_text(root, "gutenberg", codex, None, "document", _stated(TEXT_W),
                                   _texts(), key=None, now=None, kw={}) is None
    assert run_check._same_as_text(root, "gutenberg", codex, None, "figures", _stated(load),
                                   _texts(), key=None, now=None, kw={}) is None
    assert one.asked == 0


def test_an_answer_from_another_run_is_a_deferral(held, monkeypatch):
    root, _ = held
    one = _One(_answer_like_text, run="sha256:" + "99" * 32)
    _wire(monkeypatch, one)
    codex = _codex()
    with pytest.raises(emb.GateDeferred):
        run_check._same_as_text(root, "gutenberg", codex, None, "document",
                                _stated(codex_mod.figures_load_weights(codex.space)), _texts(),
                                key=None, now=None, kw={})


# ---- a text-only space run by the one load (München, live c720e98, 2026-12-26) --------

def _text_only():
    c = _codex()
    c.space.figures = None
    return c


def _held_with_figures(monkeypatch, weights=TEXT_W):
    from app.rage import family
    sib = _codex()
    sib.space.encoder = SimpleNamespace(weights=weights)
    monkeypatch.setattr(family, "held_collections", lambda: [SimpleNamespace(codex=sib)])
    return codex_mod.figures_load_weights(sib.space)


def test_a_text_only_space_holds_the_one_load_to_its_text_statement(held, monkeypatch):
    """EUR-Lex5 declares no figures side; the one load serves its text, and
    states the digest of a held collection's figure load of the same weights."""
    root, _ = held
    load = _held_with_figures(monkeypatch)
    one = _One(_answer_like_text)
    _wire(monkeypatch, one)
    codex = _text_only()
    got = run_check._same_as_text(root, "gutenberg", codex, None, "document", _stated(load),
                                  _texts(), key=None, now="2026-12-26T03:00:00Z", kw={})
    assert got is not None and got["run"] == TEXT_RUN and one.asked == 32
    runs_mod.check(root, "gutenberg", codex, {FIG_RUN}, signer="me", batched=False)


def test_a_text_only_space_never_takes_the_figure_load_of_other_weights(held, monkeypatch):
    root, _ = held
    load = _held_with_figures(monkeypatch, weights="sha256:" + "77" * 32)
    one = _One(_answer_like_text)
    _wire(monkeypatch, one)
    assert run_check._same_as_text(root, "gutenberg", _text_only(), None, "document", _stated(load),
                                   _texts(), key=None, now=None, kw={}) is None
    assert one.asked == 0
