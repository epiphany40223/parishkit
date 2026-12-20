"""JSON the tools did not write, read strictly (tier L, #3526).

``jsondata.parsed`` refuses, in words of its own, what a lenient reader
would let by; Sync's state tests (``tests/sync/host/test_state.py``)
hold the same words through Sync's files.
"""

import sys
from pathlib import Path

import pytest

from parishkit.hosttools import jsondata


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (b'{"a": "\xff"}', "it is not UTF-8 text"),
        (b'{"a": 1, "a": 2}', "a field appears more than once"),
        (b'{"a": {"b": 1, "b": 1}}', "a field appears more than once"),
        (b'{"a": NaN}', "it holds a value JSON does not allow"),
        (b'{"a": 1e999}', "it holds a value JSON does not allow"),
        (b'{"a": 1', "it is not whole JSON (line 1, column 8)"),
        # Deep enough for Python 3.14's parser too, which nests further.
        (b"[" * 1_000_000 + b"]" * 1_000_000, "it is nested too deeply"),
        (b'{"a": ' + b"9" * 5000 + b"}", "it holds a number too long"),
    ],
    ids=("binary", "twice", "twice-inside", "nan", "infinite", "cut", "deep", "long"),
)
def test_what_a_lenient_reader_lets_by_is_refused_in_its_own_words(content, why):
    with pytest.raises(ValueError) as raised:
        jsondata.parsed(content, lambda fields: None)
    assert str(raised.value) == why


def nested(levels, empty=b"[]"):
    """A JSON document of lists nested ``levels`` deep around ``empty``."""
    return b"[" * (levels - 1) + empty + b"]" * (levels - 1)


@pytest.mark.parametrize(
    "content",
    [
        nested(jsondata.DEPTH),
        nested(jsondata.DEPTH, b"{}"),
        b'{"a": ' + nested(jsondata.DEPTH - 1) + b"}",
    ],
    ids=("lists", "object-inside", "list-in-object"),
)
def test_nesting_to_the_readers_own_depth_is_read(content):
    # #3537: the reader's limit, not Python's, sets what is read.
    assert jsondata.parsed(content, lambda fields: None)


@pytest.mark.parametrize(
    "content",
    [
        nested(jsondata.DEPTH + 1),
        nested(jsondata.DEPTH + 1, b"{}"),
        b'{"a": ' + nested(jsondata.DEPTH) + b"}",
        # Well within what Python 3.14's parser reads, far past 3.12's.
        nested(30_000),
    ],
    ids=("lists", "object-inside", "list-in-object", "deep"),
)
def test_nesting_past_the_readers_own_depth_is_refused(content):
    # #3537: refused in the reader's words whatever Python's parser does,
    # and the checker never sees it.
    def checked(fields):
        raise AssertionError("the checker saw a document nested too deeply")

    with pytest.raises(ValueError) as raised:
        jsondata.parsed(content, checked)
    assert str(raised.value) == "it is nested too deeply"


def wrapped(levels, wrap):
    """A value nested ``levels`` deep: ``wrap`` applied ``levels - 1`` times
    around an empty list."""
    value = []
    for _ in range(levels - 1):
        value = wrap(value)
    return value


WRAPS = {
    "list": lambda inner: [1, inner, "x"],
    "tuple": lambda inner: (inner,),
    "object": lambda inner: {"a": None, "b": inner},
}


@pytest.mark.parametrize("wrap", WRAPS.values(), ids=WRAPS)
def test_the_depth_check_counts_every_kind_of_container(wrap):
    # A tuple too, which json writes as a list (the writers check values).
    jsondata.check_depth(wrapped(jsondata.DEPTH, wrap))
    with pytest.raises(ValueError, match="^it is nested too deeply$"):
        jsondata.check_depth(wrapped(jsondata.DEPTH + 1, wrap))


def test_a_value_that_holds_itself_is_refused():
    looped = []
    looped.append(looped)
    with pytest.raises(ValueError, match="^it is nested too deeply$"):
        jsondata.check_depth(looped)


def test_the_depth_check_does_not_recurse():
    # With Python's recursion limit a little above where the test stands,
    # far below DEPTH, a walk that recursed would meet it first.
    here = 0
    frame = sys._getframe()
    while frame is not None:
        here, frame = here + 1, frame.f_back
    saved = sys.getrecursionlimit()
    sys.setrecursionlimit(here + 50)
    try:
        jsondata.check_depth(wrapped(jsondata.DEPTH, WRAPS["list"]))
        with pytest.raises(ValueError, match="^it is nested too deeply$"):
            jsondata.check_depth(wrapped(jsondata.DEPTH + 1, WRAPS["list"]))
    finally:
        sys.setrecursionlimit(saved)


def test_the_host_tooling_spec_names_the_readers_depth():
    # The spec's module table copies the number; this keeps it from drifting.
    spec = Path(__file__).resolve().parents[2]
    spec = spec / "docs/specs/sync/host-tooling/spec.md"
    assert f"nested at most {jsondata.DEPTH} deep" in spec.read_text()


def test_the_checker_sees_only_what_parsed_and_its_answer_refuses():
    assert jsondata.parsed(b'[{"a": [1, 2.5]}]', lambda fields: None) == [
        {"a": [1, 2.5]}
    ]
    with pytest.raises(ValueError, match="^checked$"):
        jsondata.parsed(b"{}", lambda fields: "checked")
