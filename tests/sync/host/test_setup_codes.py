"""Sync's secrets: its setup codes and one-off names against its scrubbing.

Sync's layout names what its tools scrub from every message, and the
words that replace it (``paths.LAYOUT.secrets``, ``paths.SECRETS``):
anything shaped like a setup code (``paths.SETUP_CODE``), but never a
one-off container's name (``paths.ONE_OFF``), as "[setup code removed]".
The shared mechanism's own tests are in ``test_output.py``. Here: the
codes Sync really issues have that shape, the pattern keeps within a
word, Sync's outputs scrub them wherever a message goes, and Sync's
one-off names are the names it spares, whole, and nothing else of their
length. Each of Sync's own outputs, given these secrets where it is
made, is tested with its tool (``test_command``, ``test_installer``).
"""

import io
import re
import secrets

import pytest
from hosttools.neutral import within_a_word

from parishkit.hosttools import layout, output
from parishkit.sync.host import oneoff, paths
from parishkit.sync.setup import tokens
from parishkit.sync.setup.models import SETUP

# The scrubbing of Sync's tools, as each of their outputs has it.
SCRUB = output.Scrubber(paths.LAYOUT.secrets)
# What a message says in place of a code: Sync's words, as ever.
REMOVED = "[setup code removed]"
# The setup-code shape the shared output held before #3538 moved it here:
# Sync's still scrubs at least everything it did.
BEFORE = re.compile(
    r"(?<![A-Za-z0-9_-])(?!parishkit-sync-run-[1-9][0-9]*-[0-9a-f]{16}"
    r"(?![A-Za-z0-9_-]))[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])"
)


def test_syncs_layout_names_the_setup_code_shape_and_its_words():
    assert paths.LAYOUT.secrets == layout.Secrets(paths.SETUP_CODE, REMOVED)
    # HT-R-030: it keeps within a word, so no escape hides a code.
    assert within_a_word(paths.SETUP_CODE)


@pytest.mark.django_db
def test_a_real_setup_code_has_the_scrubbed_shape():
    # Ties SETUP_CODE to the codes Sync really issues.
    code = tokens.issue(SETUP)
    assert paths.SETUP_CODE.fullmatch(code)


def test_a_setup_code_of_syncs_length_has_the_scrubbed_shape():
    assert paths.SETUP_CODE.fullmatch(secrets.token_urlsafe(tokens.TOKEN_BYTES))


@pytest.mark.parametrize(
    "text",
    [
        "a",
        "Q" * 43,
        "Q" * 42,
        "Q" * 44,
        "x-" * 21 + "x",
        " parishkit-sync-run-1000000-00000000000000aa.",
        " parishkit-sync-run-1000000-00000000000000aX.",
        "é" + "Q" * 43,
        "Q" * 43 + "/" + "Q" * 43,
    ],
)
def test_sync_scrubs_what_it_did(text):
    assert SCRUB(text) == BEFORE.sub(REMOVED, text)


def test_a_setup_code_is_scrubbed_wherever_a_message_goes():
    # The terminal, standard error and the install log alike; only what a
    # host command's Sync command prints reaches the terminal as it is
    # (``relay``, R-OTH-3).
    code = secrets.token_urlsafe(tokens.TOKEN_BYTES)
    terminal, errors, log = io.StringIO(), io.StringIO(), []
    out = output.Output(
        lambda: 0,
        log=log.append,
        terminal=terminal,
        errors=errors,
        log_name=paths.LAYOUT.log_name,
        secrets=paths.LAYOUT.secrets,
    )
    out.say(f"said {output.shown(chr(10) + code)}")
    out.error(f"refused {code}")
    assert code not in terminal.getvalue() + errors.getvalue() + "".join(log)
    out.relay(code.encode())
    assert terminal.getvalue().endswith(code)


@pytest.mark.parametrize("pid", ["999999", "1000000", "4194304", "10000000"])
def test_a_one_offs_name_is_never_taken_for_a_setup_code(pid):
    # With a seven-digit process ID (Linux's largest is 4194304) the name
    # is 43 characters of the codes' alphabet; it must be named whole.
    name = f"parishkit-sync-run-{pid}-00000000000000aa"
    assert oneoff.is_name(name) and (len(name) == 43) == (len(pid) == 7)
    assert output.shown(name) == name
    said = f"Remove it: sudo podman rm --force {name}"
    assert SCRUB(said) == said
    assert oneoff.NAME.pattern == paths.ONE_OFF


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
    assert SCRUB(code) == REMOVED
    assert SCRUB(f"a {code}.") == f"a {REMOVED}."
