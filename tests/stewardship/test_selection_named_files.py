"""Which test files name a changed data file (``names_in_code``, #3854).

Nothing here starts git, so unlike test_quality_select.py this module runs
anywhere.
"""

import pytest

from parishkit.stewardship import quality_select as qs

DB = "tests/stewardship/database"
READER = f"{DB}/test_a_postgresql.py"


def checkout(tmp_path, files):
    """Write ``files`` (path: text) under ``tmp_path`` and return it."""
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    return tmp_path


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ('"""Its own fixtures clean up."""\n', False),
        ("# See data/fixtures.\nX = 1\n", False),
        ("def fixtures():\n    return 1\n", False),
        ("from pytest_django.fixtures import validate_django_db\n", False),
        ("import pytest_django.fixtures\n", False),
        ("from tests.stewardship.fixtures import cases\n", True),
        ('PATH = ROOT / "fixtures" / "cases.json"\n', True),
        ("from tests.stewardship import fixtures\n", True),
        ('GLOB = f"{ROOT}/fixtures/*.json"\n', True),
        ('READ = [b"cases.json"]\n', True),
        # Source that cannot be parsed counts as naming the file.
        ('"""fixtures"""\ndef (:\n', True),
    ],
)
def test_only_code_names_a_changed_data_file(text, named):
    """An import or a string names a data file or its directory; the same
    word in a comment, a docstring or a function's name does not."""
    wanted = qs.needles("tests/stewardship/fixtures/cases.json")
    assert wanted == {"cases.json", "fixtures"}
    assert qs.names_in_code("tests/x.py", text, wanted, {}) is named


def test_an_import_of_any_package_names_a_changed_python_file():
    """A Python file can be imported by any dotted name, so each counts."""
    wanted = qs.needles("tools/release_tags.py")
    text = "import other.release_tags\n"
    assert qs.names_in_code("tests/x.py", text, wanted, {}, python=True)
    assert not qs.names_in_code("tests/x.py", text, wanted, {})


def test_a_shadow_decision_reads_code_and_not_prose(tmp_path, monkeypatch):
    """The whole decision: shared test code whose docstring holds the word
    no longer runs the whole group, and a string there still does."""
    data = "tests/stewardship/fixtures/cases.json"
    shared = "tests/stewardship/conftest.py"
    files = {
        data: "{}",
        shared: '"""Its own fixtures clean up."""\n',
        READER: 'PATH = "fixtures/cases.json"\n',
    }
    root = checkout(tmp_path, files)
    test_map = {"tests": [f"{READER}::t"], "files": {}, "sql_rules": []}
    monkeypatch.setattr(qs, "find_map", lambda *a, **k: (test_map, "c" * 40, "7"))
    monkeypatch.setattr(qs, "diff_paths", lambda *a: [data])

    def refined():
        """The refined decision on the map-commit diff."""
        tool = lambda *a, **k: None  # noqa: E731
        return qs.decide_shadow(root, tmp_path / "maps", 14, tool)[1]

    selection, reason = refined()
    assert selection is not None, reason
    assert selection["files"] == [READER]
    (root / shared).write_text('PATH = "fixtures"\n')
    selection, reason = refined()
    assert selection is None
    assert reason.endswith(f"{data} is named by shared test code {shared}")
