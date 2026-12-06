"""The reference figures shipped in the platform image (once the read gate's
read set; docs/notes/step-sister-authors-amendment.md §4: figures 0–9 are the
ten a describer is measured on)."""
from __future__ import annotations

import shutil

import pytest

from app.hold import describer, read_set


def test_the_shipped_set_is_16_verified_figures_each_preparable():
    figs = read_set.load(read_set.set_id())
    assert len(figs) == 16
    for sha, data in figs:
        p = describer.prepare(data, max_side=1024)
        assert max(p.size) <= 1024 and len(p.input_sha256) == 64


def test_another_set_id_or_a_changed_figure_is_refused(tmp_path):
    with pytest.raises(read_set.ReadSetError, match="asked for the figure set"):
        read_set.load("sha256:" + "0" * 64)
    root = tmp_path / "describe"
    shutil.copytree(read_set.SETS_DIR, root)
    sha, _ = read_set.load(root=root)[3]
    (root / "figures" / f"{sha}.jpg").write_bytes(b"not it")
    with pytest.raises(read_set.ReadSetError, match="is not"):
        read_set.load(root=root)
