"""Between two tests the environment names no real root (tests/conftest.py
`no_real_root_between_tests`): a daemon thread that outlives its test reads
LOUISE_ROOT at call time, and in the window after a test's monkeypatch is
undone it wrote the container's /data/state/node.sqlite (staging of
f616b5e, 2026-11-29)."""
import os
from pathlib import Path

import pytest

from tests import conftest


@pytest.fixture(scope="module")
def between_tests():
    """Read OUTSIDE any test's own patches: a module fixture is set up
    before the function-scoped ones of its first test."""
    from app import config
    return os.environ.get("LOUISE_ROOT"), os.environ.get("DATA_DIR"), Path(config.DATA_DIR)


def test_between_two_tests_no_real_root_is_named(between_tests, no_real_root_between_tests):
    root, data, data_dir = between_tests
    stand_in = no_real_root_between_tests
    assert (Path(root), Path(data), data_dir) == (stand_in, stand_in, stand_in)
    assert stand_in not in (conftest._REAL_ROOT, conftest._REAL_DATA)
