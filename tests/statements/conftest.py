"""Fixtures for Statements' tests (docs/specs/statements/spec.md).

Statements' workflow runs these alone, with ``--confcutdir
tests/statements``, so that the repository's top conftest, which serves
Stewardship and Sync, is not loaded.
"""

import subprocess

import pytest

from parishkit.statements import processes

from .sample_pdf import write_sample_pdf


@pytest.fixture(scope="session")
def letters_pdf(tmp_path_factory):
    """A synthetic master PDF (sample_pdf.LETTERS), named master.pdf."""
    path = tmp_path_factory.mktemp("pdf") / "master.pdf"
    write_sample_pdf(path)
    return path


@pytest.fixture(autouse=True)
def no_signals(monkeypatch):
    """Fail any test that would send a real signal (PS-R-017): every test
    here is stubbed, so it may run on a developer's machine."""

    def refuse(*args, **kwargs):
        pytest.fail(f"A test sent a real signal: {args}")

    monkeypatch.setattr(processes.os, "killpg", refuse)
    for method in ("send_signal", "terminate", "kill"):
        monkeypatch.setattr(subprocess.Popen, method, refuse)
