"""The schema fingerprint file and the comparison of two (HT-R-044, #3467)."""

import json

import pytest

from parishkit import schema_fingerprint as fingerprint

A, B, C = "a" * 64, "b" * 64, "c" * 64


def document(objects, **changes):
    """One product's fingerprint with the given objects."""
    return (
        fingerprint.build(
            product="example",
            release="1.2.3",
            engine="postgresql",
            engine_version="18.7",
            objects=objects,
        )
        | changes
    )


def test_the_file_is_canonical_and_reads_back():
    """The same objects give the same bytes, whatever order they came in."""
    first = document({"relations": {"a": A, "b": B}, "columns": {"a.x": C}})
    second = document({"columns": {"a.x": C}, "relations": {"b": B, "a": A}})
    text = fingerprint.render(first)
    assert text == fingerprint.render(second)
    assert text == (
        '{"engine":"postgresql","engine_version":"18.7",'
        '"format":"parishkit-schema-fingerprint","format_version":1,'
        f'"objects":{{"columns":{{"a.x":"{C}"}},'
        f'"relations":{{"a":"{A}","b":"{B}"}}}},'
        '"product":"example","release":"1.2.3"}\n'
    )
    assert fingerprint.parse(text) == first


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[" * 100_000,
        "[]",
        "{}",
        '{"format":"other"}',
        '{"format":"parishkit-schema-fingerprint"}',
        '{"format":"parishkit-schema-fingerprint","format_version":true}',
        '{"format":"parishkit-schema-fingerprint","format_version":1}',
        '{"format":"parishkit-schema-fingerprint","format_version":2}',
        "9" * 5000,
        json.dumps(document({"relations": {"a": A}}, format_version=2)),
        json.dumps(document({}, extra="x")),
        json.dumps(document({}, release=None)),
        json.dumps(document([])),
        json.dumps(document({"relations": ["a"]})),
        json.dumps(document({"relations": {"a": "short"}})),
        json.dumps(document({"relations": {"a": None}})),
        json.dumps(document({"relations": {"a": A + "a"}})),
        json.dumps(document({"relations": {"a": A}})).replace(
            '"a":', f'"a": "{B}", "a":'
        ),
    ],
)
def test_a_file_render_could_not_have_made_is_refused(text):
    """A damaged or foreign file is refused, never compared as empty.

    So is a whole file of another format version: this code cannot know what
    its objects mean, and two of them must never be called equal.
    """
    with pytest.raises(fingerprint.FingerprintInvalid):
        fingerprint.parse(text)


def test_each_difference_is_named_in_the_order_to_read_them():
    """What explains the most comes first, an unknown kind last."""
    expected = document(
        {
            "columns": {"t.b": A, "t.a": A},
            "relations": {"t": A, "gone": A},
            "zoo": {"z": A},
            "functions": {"same()": A},
        }
    )
    live = document(
        {
            "columns": {"t.b": B, "t.a": B},
            "relations": {"t": A, "added": B},
            "functions": {"same()": A},
            "policies": {"t.p": B},
        },
        release="9.9.9",
        engine_version="18.8",
    )
    assert [item.line() for item in fingerprint.compare(expected, live)] == [
        f"extra relations added expected=- live={B}",
        f"missing relations gone expected={A} live=-",
        f"changed columns t.a expected={A} live={B}",
        f"changed columns t.b expected={A} live={B}",
        f"extra policies t.p expected=- live={B}",
        f"missing zoo z expected={A} live=-",
    ]
    # The release and the engine's own version are recorded, not compared.
    assert fingerprint.compare(expected, expected | {"release": "2"}) == []


@pytest.mark.parametrize("key", ["format_version", "product", "engine"])
def test_another_formats_products_or_engines_file_is_refused(key):
    """Their digests mean different things, even where they are the same."""
    live = document({"relations": {"t": A}})
    said = f"another {key.replace('_', ' ')}"
    with pytest.raises(fingerprint.FingerprintInvalid, match=said):
        fingerprint.compare(live | {key: "other"}, live)


def test_the_format_written_is_one_that_is_read():
    """An earlier one may be known too; a later one never is."""
    assert max(fingerprint.KNOWN_VERSIONS) == fingerprint.FORMAT_VERSION


def test_a_name_cannot_break_out_of_its_line():
    """A kind or name with a line break or an escape code stays on one line."""
    live = document({"a\nschema=equal": {"b\nschema=equal\x1b[2J": A}})
    (difference,) = fingerprint.compare(document({}), live)
    assert difference.line() == (
        f"extra a\\nschema=equal b\\nschema=equal\\x1b[2J expected=- live={A}"
    )
