"""The session's Codex template names why it was not built, and caches
nothing broken (staging 2026-12-15: a fixture patched
app.hold.collection.shard_dir_of before isolated_config built the template,
and 57 later tests errored at setup with no word of the cause)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import tests.conftest as root_conftest
from app.hold import collection as col


def _patch_as_stage(m, tmp_path) -> None:
    """What tests/hold/test_read_stage.py's `stage` patches."""
    m.setattr(col, "read", lambda root, name: SimpleNamespace(plugin=None))
    m.setattr(col, "name_of", lambda root, cid: "met")
    m.setattr(col, "shard_dir_of", lambda root, name: tmp_path / "met-shard")


@pytest.fixture
def empty_cache(monkeypatch):
    """A session whose template is not built yet; the real one comes back after."""
    monkeypatch.setattr(root_conftest, "_CODEX_TEMPLATE", {})


def test_a_template_built_under_a_patched_collection_names_the_patch_and_caches_nothing(
        empty_cache, monkeypatch, tmp_path):
    _patch_as_stage(monkeypatch, tmp_path)
    with pytest.raises(RuntimeError) as got:
        root_conftest._codex_template()
    said = str(got.value)
    for name in ("name_of", "read", "shard_dir_of"):
        assert f"{name} (from {__name__})" in said
    assert "AFTER isolated_config" in said
    assert root_conftest._CODEX_TEMPLATE == {}
    left = Path(said.split(" under ", 1)[1].split(". ", 1)[0])
    assert not left.exists()


def test_after_a_refused_build_the_next_test_builds_the_template(empty_cache, monkeypatch, tmp_path):
    with monkeypatch.context() as m:
        _patch_as_stage(m, tmp_path)
        with pytest.raises(RuntimeError):
            root_conftest._codex_template()
    t = root_conftest._codex_template()
    assert (t["root"] / "collections" / "gutenberg" / "shard" / "codex.json").is_file()
    assert t["id"]
    assert root_conftest._codex_template() is t
