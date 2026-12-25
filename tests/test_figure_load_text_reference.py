"""tests/test_figure_load_text_reference.py — a text run of the figure load is
held to the text weights' CPU reference (docs/notes/one-nemotron-load.md §5,
amended 2026-12-25; app/rage/reference.py `text_weights_of`).

München's reading on 5abb22a: the gate of gutenberg-nemo on the figures load
exited 2, "no CPU reference for the document side's weights sha256:18bb…",
because the figures load states the figure-load digest (the text weights and
the projector, 09 §9.3 `figures_load_weights`) and the store's key took that
digest as given."""
from types import SimpleNamespace

import pytest

from app.hold import codex as codex_mod
from app.rage import reference as rage

TEXT = "sha256:" + "11" * 32
PROJECTOR = "sha256:" + "22" * 32
VECTORS = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]]


def _codex(*, figures: bool = True, projector: str = PROJECTOR):
    space = SimpleNamespace(
        encoder=SimpleNamespace(weights=TEXT), calibration=SimpleNamespace(set="sha256:text"),
        ctx=8191, cut="tokens", document_instruction="passage: ",
        query=SimpleNamespace(instruction=None, encoder=None),
        figures=(SimpleNamespace(projector=projector,
                                 calibration={"set": "sha256:figs", "vectors": "sha256:v"},
                                 input={"max_side": 1120, "format": "png"})
                 if figures else None))
    return SimpleNamespace(space=space)


@pytest.fixture()
def node(tmp_path, monkeypatch):
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path))
    codex = _codex()
    rage.put(codex, "document", run_id="sha256:" + "c0" * 32,
             run={"driver": "cpu", "engine": {}, "weights": TEXT}, vectors=VECTORS)
    return codex


def test_the_figure_load_digest_binds_the_text_weights_and_the_projector():
    load = codex_mod.figures_load_weights(_codex().space)
    assert load not in (TEXT, PROJECTOR)
    assert load != codex_mod.figures_load_weights(_codex(projector="sha256:" + "33" * 32).space)


def test_a_document_run_of_the_figure_load_finds_the_text_reference(node):
    load = codex_mod.figures_load_weights(node.space)
    got = rage.resolve(node, "document", load, len(VECTORS))
    assert got is not None and got.weights == TEXT
    assert [list(v) for v in got.vectors] == VECTORS
    assert rage.resolve(node, "document", TEXT, len(VECTORS)).path == got.path, \
        "one reference for the text weights, by either statement"


def test_a_query_run_of_the_figure_load_is_mapped_the_same_way():
    codex = _codex()
    load = codex_mod.figures_load_weights(codex.space)
    assert rage.text_weights_of(codex, "query", load) == TEXT


def test_the_figures_role_keeps_the_figure_load_digest(node):
    load = codex_mod.figures_load_weights(node.space)
    assert rage.text_weights_of(node, "figures", load) == load
    assert rage.resolve(node, "figures", load, len(VECTORS)) is None, \
        "the figure set's reference is its own, never the text one"


def test_another_projector_or_other_weights_find_nothing(node):
    other = codex_mod.figures_load_weights(_codex(projector="sha256:" + "33" * 32).space)
    assert rage.text_weights_of(node, "document", other) == other
    assert rage.resolve(node, "document", other, len(VECTORS)) is None
    assert rage.resolve(node, "document", "sha256:" + "44" * 32, len(VECTORS)) is None


def test_a_space_with_no_figures_side_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path))
    codex = _codex(figures=False)
    assert rage.text_weights_of(codex, "document", "sha256:" + "55" * 32) == "sha256:" + "55" * 32
    assert rage.text_weights_of(codex, "document", TEXT) == TEXT
