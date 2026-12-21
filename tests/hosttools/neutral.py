"""A product's layout that is not Sync's, for the shared modules' tests.

The modules every product's host tools will share (``layout``'s
docstring, #3469) are given a product's ``layout.Layout`` rather than
reading Sync's paths. Their own tests give them ``EXAMPLE``, an updater's
layout of a product that is not Sync, laid out as the shared updater's
spec lays out every product's files (HT-R-018): a test that passes only
on Sync's paths or words would fail here. Sync's ``test_imports``
(``tests/sync/host``) checks that it shares none of Sync's. Each
product's tests check its own secrets' pattern with ``within_a_word``.
"""

import re
import secrets
from pathlib import PurePosixPath
from re import _constants as sre
from re import _parser

from parishkit.hosttools.layout import Layout, LockFiles, Secrets

RUN = PurePosixPath("/run")
LIB = PurePosixPath("/usr/local/lib/parishkit-example")
# The example product's secrets: a shape no real product's is, so a test
# of the shared scrubbing that passes only on Sync's setup codes or
# Stewardship's tokens fails here; and words of its own for one removed.
SECRETS = Secrets(
    re.compile(r"(?<![\w-])example-[0-9a-f]{20}(?![\w-])"), "[example secret removed]"
)


def secret():
    """A new secret of the example product's shape."""
    return "example-" + secrets.token_hex(10)


# A word character, as ``output.shown`` keeps words whole.
_WORD = re.compile(r"[\w-]")


def within_a_word(pattern):
    """Whether every character ``pattern`` (compiled) can match is a word
    character (letters, digits, "_" and "-"), as a product's secrets'
    pattern must be (``layout.Secrets``, HT-R-030): one that could match
    a space, say, would find no secret beside an escape ``shown`` wrote.
    Read from the pattern's parse; a lookaround matches no character, so
    it is not looked into, and anything not known to keep within a word
    (``.``, a negated class, a back-reference) fails."""
    return _within(_parser.parse(pattern.pattern, pattern.flags))


def _within(items):
    """``within_a_word`` over parsed items."""
    for op, value in items:
        if op in (sre.ASSERT, sre.ASSERT_NOT, sre.AT):
            continue
        if op == sre.LITERAL:
            ok = _WORD.fullmatch(chr(value))
        elif op == sre.IN:
            ok = all(_in_class(*item) for item in value)
        elif op in (sre.SUBPATTERN, sre.ATOMIC_GROUP):
            ok = _within(value if op == sre.ATOMIC_GROUP else value[-1])
        elif op == sre.BRANCH:
            ok = all(_within(branch) for branch in value[1])
        elif op in (sre.MAX_REPEAT, sre.MIN_REPEAT, sre.POSSESSIVE_REPEAT):
            ok = _within(value[2])
        else:
            ok = False
        if not ok:
            return False
    return True


def _in_class(op, value):
    """Whether one item of a character class keeps within a word."""
    if op == sre.LITERAL:
        return bool(_WORD.fullmatch(chr(value)))
    if op == sre.RANGE:
        low, high = value
        return all(_WORD.fullmatch(chr(code)) for code in range(low, high + 1))
    return op == sre.CATEGORY and value == sre.CATEGORY_WORD


EXAMPLE = Layout(
    product="Example",
    log=PurePosixPath("/var/log/parishkit/example-update.log"),
    log_label="update log",
    locks=LockFiles(
        RUN / "parishkit-example-install.lock",
        RUN / "parishkit-example-install.intent",
        RUN / "parishkit-example-command.lock",
    ),
    work_dir=RUN / "parishkit-example-update",
    lib_dir=LIB,
    cosign=LIB / "cosign",
    secrets=SECRETS,
)
