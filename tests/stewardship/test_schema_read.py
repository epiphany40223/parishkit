"""``pk-stewardship schema-fingerprint`` without a database (#3467).

What it reads from PostgreSQL is tested in
``database/test_schema_fingerprint_postgresql.py``, and the real command on a
real install in ``test_database_provisioning_container.py``.
"""

import hashlib
import json

import psycopg
import pytest

from parishkit import schema_fingerprint
from parishkit.config import ConfigError
from parishkit.stewardship import schema_inventory, schema_read
from parishkit.stewardship.cli import main

# The format number, and a digest of what it stands for: the reader's queries,
# the settings it reads them with, and how it renders their rows. The file's
# own layout is held by tests/test_schema_fingerprint.py.
RENDERING = (1, "cc6bb3d730fdaacf8b783adbe6370be6cb9b74b942e4c5ae9178bf201a7364aa")
IN_LIST = "ARRAY['a'::character varying, 'it''s, b'::character varying]::text[]"
SETTLED = "ARRAY['a'::character varying::text, 'it''s, b'::character varying::text]"
FUNCTION = """CREATE OR REPLACE FUNCTION public.f()
 RETURNS trigger
 LANGUAGE plpgsql
{settings}AS $function$
 SET z TO 'a string in the body'
 SET y TO 'is left alone'
$function$
"""
SETTINGS = [" SET search_path TO 'public'\n", " SET lock_timeout TO '1s'\n"]


class Catalog:
    """A connection that records its queries and answers fixed rows."""

    ROW = (
        "name",
        IN_LIST,
        "(ARRAY['a'::character varying])::text[]",
        "NULL::uuid AS uuid,",
        FUNCTION.format(settings="".join(SETTINGS)),
        ["b", "a"],
        None,
        True,
        7,
    )

    def __init__(self):
        """Nothing asked yet."""
        self.asked = []

    def cursor(self):
        """Stand in for its own cursor."""
        return self

    __enter__ = cursor

    def __exit__(self, *_):
        """Nothing to close."""

    def execute(self, query, parameters=()):
        """Record a query; its line breaks and indentation mean nothing."""
        self.asked.append([" ".join(query.split()), *parameters])

    def fetchall(self):
        """One row: the migrations query has one column, the others more."""
        migrations = self.asked[-1] == [schema_read.MIGRATIONS]
        return [self.ROW[:1] if migrations else self.ROW]


def rendering():
    """A digest of everything that decides an object's digest."""
    catalog = Catalog()
    objects = schema_read.read_objects(catalog)
    patterns = [
        pattern.pattern
        for pattern in (
            schema_inventory._PLAIN_ARRAY,
            schema_inventory._PRETTY_ARRAY,
            schema_inventory._NAMED_LITERAL,
            schema_inventory._SETTINGS,
        )
    ]
    parts = [list(schema_inventory.QUERIES), catalog.asked, patterns, objects]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def test_a_changed_rendering_raises_the_format_version():
    """Two files made differently must never be compared as if alike.

    If this fails, the reader changed: raise
    ``schema_fingerprint.FORMAT_VERSION`` and put the new number and digest
    here. Until a release has published a fingerprint, the digest may be
    replaced without a new number.
    """
    assert (schema_fingerprint.FORMAT_VERSION, rendering()) == RENDERING


def test_the_order_of_a_functions_settings_does_not_count():
    """Only its header is sorted; what its body says is compared as written."""
    one, other = (
        FUNCTION.format(settings="".join(order)) for order in (SETTINGS, SETTINGS[::-1])
    )
    assert one != other
    assert schema_inventory.ordered(one) == schema_inventory.ordered(other) == other
    bare = FUNCTION.format(settings="")
    assert schema_inventory.ordered(bare) == bare


@pytest.mark.parametrize(
    "first,reloaded",
    [
        (f"(kind::text = ANY ({IN_LIST}))", f"(kind::text = ANY ({SETTLED}))"),
        (
            "((kind)::text = ANY ((ARRAY['a'::character varying, "
            "E'\\\\b'::character varying])::text[]))",
            "((kind)::text = ANY (ARRAY[('a'::character varying)::text, "
            "(E'\\\\b'::character varying)::text]))",
        ),
        ("SELECT 'x'::text,\n  y", "SELECT 'x'::text AS text,\n  y"),
        ("NULL::character varying)", 'NULL::character varying AS "varchar")'),
        ("NULL::uuid[],", "NULL::uuid[] AS uuid,"),
        (
            "'2026-01-01 00:00:00+00'::timestamp with time zone,",
            "'2026-01-01 00:00:00+00'::timestamp with time zone AS timestamptz,",
        ),
    ],
)
def test_both_prints_of_one_definition_settle_alike(first, reloaded):
    """First printed and reloaded from a dump, a definition reads the same."""
    assert first != reloaded
    settled = schema_inventory.settled(first)
    assert settled == schema_inventory.settled(reloaded)
    assert schema_inventory.settled(settled) == settled


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT 'x'::text AS label,",
        "SELECT 'x'::text AS textual,",
        "SELECT a.x::text AS text,",
        "SELECT 'x'::text AS uuid,",
        "ANY (ARRAY[a.x::character varying]::text[])",
        "ANY (ARRAY['a'::character varying, a.x]::text[])",
        "ANY (ARRAY['a'::character varying]::integer[])",
        "'ARRAY[''a''::character varying]::text[]'",
    ],
)
def test_any_other_definition_is_left_alone(definition):
    """A name or a cast that means something is still compared."""
    assert schema_inventory.settled(definition) == definition


@pytest.fixture
def command(tmp_path, monkeypatch, capsys):
    """Run the command over a given live fingerprint; return (code, output)."""
    live = schema_fingerprint.build(
        product="stewardship",
        release="1",
        engine="postgresql",
        engine_version="18.7",
        objects={"relations": {"t": "a" * 64}},
    )
    state = {"live": live, "calls": []}
    monkeypatch.setattr(schema_read, "configure_logging", lambda: None)
    monkeypatch.setattr(schema_read, "load_deployment", lambda path: path)
    monkeypatch.setattr(schema_read, "database_settings", lambda path: path)

    def read(settings):
        """Record the call and answer, or raise, the prepared result."""
        state["calls"].append(settings)
        if isinstance(state["live"], Exception):
            raise state["live"]
        return state["live"]

    monkeypatch.setattr(schema_read, "live_fingerprint", read)

    def invoke(*more, expected=None, config="c.yaml"):
        """One run, with ``expected`` written to a file when given."""
        arguments = ["schema-fingerprint", *more]
        if config is not None:
            arguments += ["--config", config]
        if expected is not None:
            path = tmp_path / "expected.json"
            path.write_bytes(expected)
            arguments += ["--expected", str(path)]
        return main(arguments), capsys.readouterr()

    return invoke, state


def test_the_command_prints_the_fingerprint_alone(command):
    """Its output is the file: exit 0 and nothing else on either stream."""
    invoke, state = command
    code, captured = invoke()
    assert code == 0 and captured.err == ""
    assert captured.out == schema_fingerprint.render(state["live"])


def test_the_comparison_names_each_difference_and_sets_the_exit_status(command):
    """Equal is 0; different is 3, one line each and then the count."""
    invoke, state = command
    expected = schema_fingerprint.render(state["live"]).encode()
    code, captured = invoke(expected=expected)
    assert (code, captured.out, captured.err) == (0, "schema=equal\n", "")
    state["live"] = state["live"] | {"objects": {"relations": {"u": "b" * 64}}}
    code, captured = invoke(expected=expected)
    assert code == 3 and captured.err == ""
    assert captured.out.splitlines() == [
        f"missing relations t expected={'a' * 64} live=-",
        f"extra relations u expected=- live={'b' * 64}",
        "schema=different count=2",
    ]


def test_a_bad_expected_file_is_refused_before_the_database_is_read(
    command, tmp_path, monkeypatch
):
    """Exit 2 with a fixed reason: a script never reads it as a difference."""
    invoke, state = command
    code, captured = invoke(expected=b"{}")
    assert code == 2 and captured.out == ""
    assert "not a schema fingerprint" in captured.err
    assert "unreadable" in invoke(expected=b"\xff")[1].err
    later = json.dumps(state["live"] | {"format_version": 2}).encode()
    assert "another format version" in invoke(expected=later)[1].err
    code, captured = invoke("--expected", str(tmp_path / "absent"))
    assert code == 2 and "unreadable" in captured.err
    assert str(tmp_path) not in captured.err
    monkeypatch.setattr(schema_read, "MAX_FILE_BYTES", 1)
    assert "too large" in invoke(expected=b"{}")[1].err
    assert "configuration is required" in invoke(config=None)[1].err
    assert state["calls"] == []


def test_another_products_file_is_refused(command):
    """Exit 2 and the reason, never "equal", though every object matches."""
    invoke, state = command
    expected = json.dumps(state["live"] | {"product": "sync"}).encode()
    code, captured = invoke(expected=expected)
    assert code == 2 and captured.out == ""
    assert "another product" in captured.err


@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError("connection to db.example as secret failed"),
        ConfigError("The password file /secret/path is invalid."),
    ],
)
def test_a_failed_read_names_no_host_path_or_login(command, error):
    """Anything but the command's own reasons gets one fixed line."""
    invoke, state = command
    state["live"] = error
    code, captured = invoke()
    assert code == 2 and captured.out == ""
    assert "secret" not in captured.err and "db.example" not in captured.err
    assert "could not be used" in captured.err


def test_expected_belongs_to_this_command_alone(capsys):
    """Another command refuses the option, and this one refuses others."""
    for arguments in (
        ["migrate", "--expected", "f"],
        ["schema-fingerprint", "--dump", "f"],
    ):
        with pytest.raises(SystemExit):
            main(arguments)
        assert arguments[1] in capsys.readouterr().err
