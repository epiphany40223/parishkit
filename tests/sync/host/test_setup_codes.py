"""Sync's setup codes and one-off names against the shared scrubber.

The shared ``output`` scrubs anything shaped like a setup code from what
it logs (``output.SETUP_CODE``) but never a one-off container's name
(``output.ONE_OFF``); its own tests are in ``test_output.py``. Here: the
codes Sync really issues have that shape, and Sync's one-off names are
the names it spares, whole, and nothing else of their length.
"""

import secrets

import pytest

from parishkit.hosttools import output
from parishkit.sync.host import oneoff
from parishkit.sync.setup import tokens
from parishkit.sync.setup.models import SETUP


@pytest.mark.django_db
def test_a_real_setup_code_has_the_scrubbed_shape():
    # Ties SETUP_CODE to the codes Sync really issues.
    code = tokens.issue(SETUP)
    assert output.SETUP_CODE.fullmatch(code)


def test_a_setup_code_of_syncs_length_has_the_scrubbed_shape():
    # The shared tests make codes of 32 bytes: Sync's are that long.
    assert output.SETUP_CODE.fullmatch(secrets.token_urlsafe(tokens.TOKEN_BYTES))


@pytest.mark.parametrize("pid", ["999999", "1000000", "4194304", "10000000"])
def test_a_one_offs_name_is_never_taken_for_a_setup_code(pid):
    # With a seven-digit process ID (Linux's largest is 4194304) the name
    # is 43 characters of the codes' alphabet; it must be named whole.
    name = f"parishkit-sync-run-{pid}-00000000000000aa"
    assert oneoff.is_name(name) and (len(name) == 43) == (len(pid) == 7)
    assert output.shown(name) == name
    said = f"Remove it: sudo podman rm --force {name}"
    assert output.Scrubber()(said) == said
    assert oneoff.NAME.pattern == output.ONE_OFF


@pytest.mark.parametrize(
    "code",
    [
        "parishkit-sync-run-1000000-00000000000000aX",  # not hexadecimal
        "parishkit-sync-run-0100000-00000000000000aa",  # no process ID
        "parishkit-sync-run-10000000-0000000000000aa",  # a token too short
        "Xarishkit-sync-run-1000000-00000000000000aa",
    ],
)
def test_what_only_looks_like_a_one_offs_name_is_still_scrubbed(code):
    assert len(code) == 43 and not oneoff.is_name(code)
    assert output.shown(code) == output.SCRUBBED
    assert output.Scrubber()(f"a {code}.") == f"a {output.SCRUBBED}."
