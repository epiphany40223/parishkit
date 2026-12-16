"""No code but the shared rule orders a Family's Members (#3300).

``parishsoft.household_order`` (with ``source.household.entity_order``) is the
one rule, and ``stewardship_household_order_v1`` its one SQL twin. A page,
email or file that lists one Family's Members or heads sorts them by it. When
one of these tests fails, use the shared rule; add an exception only for an
order nobody sees, or one that is stored and must not change, with its reason.
The installed SQL functions have the same guard in
``database/test_household_order_sql_postgresql.py``.
"""

import re
from pathlib import Path

import pytest

from .household_order_scan import TYPES, listed_types, python_orders, sql_orders

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src/parishkit"
STEWARDSHIP = PACKAGE / "stewardship"

# Where the head and child types may be listed, and why.
TYPE_LISTS = {
    "parishsoft.py": "the rule itself",
    "stewardship/local/synthetic_parish.py": "makes a synthetic parish's Members",
}
# Why each remaining sort of Members or heads is not in household order.
_STORED = "stored data, whose order must never change"
_PLACED = "only the read's order: Python then places each Member by entity_order"
EXCEPTIONS = {
    "stewardship/responses/inputs.py": {
        'lambda member: member["memberDUID"] active.sort': (
            "the form's projection and its digests stay in Member DUID order"
        ),
    },
    "stewardship/responses/source_inputs.py": {
        "(int(value) for value in member_keys)": (
            "the form's Ministry inputs stay in Member DUID order, as above"
        ),
    },
    "stewardship/source/corpus.py": {"heads": f"active_head_duids: {_STORED}"},
    "stewardship/archive/export.py": {
        '(choices.get("members") or {}).items() lambda item: int(item[0])': (
            f"the archive's member_slot: {_STORED}"
        ),
    },
    "stewardship/reports/hub_census.py": {
        "members int": (
            "numbers the Member tabs, whose addresses must not follow a type; "
            "in_household_order then orders them"
        ),
        "ORDER BY m.source_key::bigint": _PLACED,
    },
    "stewardship/reports/census_changes.py": {
        "ORDER BY f.family_duid, s.submitted_at, p.entity_kind, p.entity_key, "
        "p.field": _PLACED,
        "ORDER BY f.family_duid, a.created_at, a.entity_kind, a.entity_key, "
        "a.field": _PLACED,
    },
    "stewardship/reports/timeline_reviews.py": {
        "ORDER BY h.at, CASE WHEN h.stream LIKE '%%asked' THEN concat_ws(':', "
        "h.entity_kind, h.entity_key, h.subject) END, h.item, h.step": _PLACED,
    },
    "stewardship/reports/directories.py": {
        "ORDER BY m.source_key::bigint": "m is a Family here, not a Member",
    },
    "stewardship/responses/publication_tasks.py": {
        '"entity_key" "field" "pk"': "the order of writes to ParishSoft, never shown",
    },
    "stewardship/source_form_check.py": {
        'findings lambda item: ( item["family_duid"], item["member_duid"] or 0, '
        'item["field"], item["kind"], )': (
            "a list of faulty records for Staff to look up by DUID, without names"
        ),
    },
}


def modules():
    """Each scanned Python file and its path under the package.

    The migrations are history, and ``local/`` only builds and drives a
    developer's synthetic parish: it shows nobody a Family.
    """
    for path in [PACKAGE / "parishsoft.py", *sorted(STEWARDSHIP.rglob("*.py"))]:
        name = path.relative_to(PACKAGE).as_posix()
        if "/migrations/" not in name and not name.startswith("stewardship/local/"):
            yield name, path.read_text(encoding="utf-8")


def test_only_the_shared_rule_orders_members_in_python():
    """Every other sort of Members or heads is a listed exception, and every
    exception still exists."""
    found = {}
    for name, source in modules():
        if orders := set(python_orders(source)):
            found[name] = orders
    assert found == {name: set(listed) for name, listed in EXCEPTIONS.items()}


def test_only_the_shared_rule_lists_the_head_and_child_types():
    """A second list of the types would be a second rule. One type alone is
    none: a comment may name one."""
    found = {
        path.relative_to(PACKAGE).as_posix()
        for suffix in ("*.py", "*.js", "*.html")
        for path in PACKAGE.rglob(suffix)
        if "vendor" not in path.parts
        and len(listed_types(path.read_text(encoding="utf-8"))) > 1
    }
    assert found == set(TYPE_LISTS)


def test_no_template_or_script_orders_members():
    """Templates sort nothing, and scripts only the Members a Family added."""
    for path in STEWARDSHIP.rglob("*.html"):
        assert "|dictsort" not in path.read_text(encoding="utf-8"), path.name
    found = [
        line.strip()
        for path in STEWARDSHIP.rglob("*.js")
        if "vendor" not in path.parts
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"\.(?:toS|s)ort(?:ed)?\(", line)
        and re.search(r"\bmembers|_members|[hH]eads", line)
    ]
    # Local ids ascend in the order the Members were added, the shared rule's
    # place for them (source/household.py); the form lists the others as sent.
    assert len(found) == 1 and "answers.proposed_members).sort()" in found[0]


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("sorted(heads, key=int)", ["heads int"]),
        ('people.sort(key=lambda each: each["memberDUID"])', 1),
        ('sorted(family["active_head_duids"])', 1),
        ('sorted(rows, key=lambda row: row["birthdate"])', 1),
        ('SQL = "SELECT 1 ORDER BY h.head::bigint"', ["ORDER BY h.head::bigint"]),
        ("sorted(heads, key=household_order)", 0),
        ("sorted(members, key=lambda item: item.place)", 0),
        ("sorted(ministries)", 0),
        # The other names of a Member's DUID, alone or after the Family.
        ('sorted(rows, key=lambda row: int(row["member_key"]))', 1),
        ('rows.sort(key=lambda row: (row["family_duid"], row["entity_key"]))', 1),
        ('sorted(rows, key=lambda row: (row["family_name"], row["head_key"]))', 1),
        ("sorted(family_members, key=int)", 1),
        # A Ministry's members by name, or by when they joined.
        ('sorted(members, key=lambda each: each["name"].casefold())', 0),
        ('rows.sort(key=lambda row: (row["name"], row["member_duid"]))', 0),
        ('sorted(members, key=lambda each: each["joined"])', 0),
        # The newest row of each change.
        ('rows.order_by("entity_key", "-submission__family_version")', 0),
    ],
)
def test_the_python_scan_finds_a_members_order(source, found):
    """The scan reports a Members' order in its usual forms, and passes the
    rule and lists that are not one Family's."""
    orders = python_orders(source)
    assert (orders if isinstance(found, list) else len(orders)) == found


def test_the_python_scan_finds_the_review_wizards_old_order():
    """Review one at a time had a whole second rule in a function of its own
    until #3259. This is that function and its use, as they were."""
    source = '''
def _member_order(subject):
    """A Member page's place inside its Family: the hub's Member tab order."""
    if subject.kind == FAMILY:
        return (0, 0, "")
    if subject.kind == "member" and str(subject.key).isdigit():
        return (1, int(subject.key), "")
    return (2, 0, (subject.member_name or "").casefold())

found.extend(sorted(families[head.family], key=_member_order))
'''
    assert python_orders(source) == ["families[head.family] _member_order"]


def test_the_sql_scan_finds_a_heads_order():
    """Inside an aggregate, beside other keys, and not the rule's own."""
    text = (
        "SELECT array_agg(p ORDER BY h.head::bigint) -- ORDER BY head\n"
        "FROM x ORDER BY lower(family_name), m.source_key::bigint LIMIT 5;\n"
        "SELECT array_agg(p ORDER BY h.head_key::bigint),"
        " array_agg(p ORDER BY stewardship_household_order_v1(m,h.head)),"
        " array_agg(p ORDER BY public.stewardship_household_order_v1(m,h.head)),"
        " array_agg(d ORDER BY duid), array_agg(n ORDER BY lower(m.name), m.member_key)"
        " FROM y ORDER BY ministry.source_key::bigint"
    )
    assert sql_orders(text) == [
        "ORDER BY h.head::bigint",
        "ORDER BY lower(family_name), m.source_key::bigint",
        "ORDER BY h.head_key::bigint",
    ]
    assert listed_types("x = ('Head', \"Wife\") # Son") == ["Head", "Wife"]
    assert set(TYPES) == {"Head", "Husband", "Wife", "Child", "Son", "Daughter"}
