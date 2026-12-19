"""JSON the tools did not write, read strictly (tier L, #3526).

``jsondata.parsed`` refuses, in words of its own, what a lenient reader
would let by; Sync's state tests (``tests/sync/host/test_state.py``)
hold the same words through Sync's files.
"""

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


def test_the_checker_sees_only_what_parsed_and_its_answer_refuses():
    assert jsondata.parsed(b'[{"a": [1, 2.5]}]', lambda fields: None) == [
        {"a": [1, 2.5]}
    ]
    with pytest.raises(ValueError, match="^checked$"):
        jsondata.parsed(b"{}", lambda fields: "checked")
