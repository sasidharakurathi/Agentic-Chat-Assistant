"""Test runs' temp folders (tests/temp_dirs.py): a run that is still going
is never swept, even before it has opened a file of its own. The parallel
workers of `pytest -n` start at once, and each sweeps finished runs first."""

from __future__ import annotations

import os

import pytest
from tests import temp_dirs


@pytest.mark.skipif(os.name != "nt", reason="the lock is Windows' refusal to rename")
def test_a_fresh_run_folder_is_left_alone_until_its_run_lets_go() -> None:
    run = temp_dirs.new_run_dir()
    try:
        assert (run / temp_dirs.IN_USE).exists()
        temp_dirs.sweep()
        assert run.is_dir(), "a run that has opened nothing yet is still in use"
    finally:
        temp_dirs.release(run)
    temp_dirs.sweep()
    assert not run.exists(), "once let go, it is a finished run's folder"


def test_letting_go_of_one_run_keeps_the_others_locked() -> None:
    first, second = temp_dirs.new_run_dir(), temp_dirs.new_run_dir()
    temp_dirs.release(first)
    assert first not in temp_dirs._held and second in temp_dirs._held
    temp_dirs.release(second)
