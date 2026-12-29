"""The explanation beside a refusal that a clock step can cause (#4275)."""

from pathlib import Path

import pytest
from django.db import IntegrityError

import parishkit.stewardship

from .database.clock_steps import HINT, REFUSALS, hint

SCHEMA = Path(parishkit.stewardship.__file__).parent / "schema/functions.sql"


@pytest.mark.parametrize("words", REFUSALS)
def test_a_guard_that_compares_times_is_explained(words):
    """The words are still the guards' own, with PostgreSQL's context after them."""
    assert f"RAISE EXCEPTION '{words}'" in SCHEMA.read_text("utf-8")
    assert hint(IntegrityError(f"{words}\nCONTEXT:  PL/pgSQL function")) == HINT


@pytest.mark.parametrize(
    "error",
    [
        IntegrityError("Activation request does not match candidate"),
        AssertionError(REFUSALS[0]),
        None,
    ],
)
def test_no_other_failure_is_explained(error):
    assert hint(error) is None
