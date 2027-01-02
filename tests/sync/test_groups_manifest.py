"""The Google Groups module's settings and their forms (#2220).

``SYNC_MODULES`` doesn't list the module yet, so the tests do.
"""

import ast
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

import parishkit
from parishkit.sync.google_groups.manifest import MANIFEST, Config, Rule
from parishkit.sync.modules import manifest, registry, schema, storage

from .test_modules_pages import region
from .test_modules_table import body
from .test_modules_unions import sent

PATHS = [
    "parishkit.sync.google_groups.manifest.MANIFEST",
    "sync.fake_module.planned.DOWNLOAD",
]
NAME = "google-groups"
PAGE = f"/modules/{NAME}/"
LECTORS = {"type": "ministries", "ministries": [1]}
NOBODY = "Add a source, or an address under Always members or Always owners."


@pytest.fixture
def listed(settings):
    """Install the module, and a made-up one that has ParishSoft's data."""
    settings.SYNC_MODULES = PATHS


def refused(**fields):
    """The words beside each refused field of the module's own settings."""
    with pytest.raises(ValidationError) as caught:
        Config(**fields)
    return schema.plain_errors(caught.value, schema.read(Config))


def refused_rule(**fields):
    """The same of a rule, by the field's place in it."""
    rule = {"group": "g1", "sources": [LECTORS], **fields}
    found = refused(rules=[rule])
    return {
        path.removeprefix("rules.0").lstrip("."): say for path, say in found.items()
    }


def test_sync_takes_the_manifest(listed):
    """The module starts without a rule."""
    tree = manifest.check(MANIFEST)
    assert registry.get(NAME) is MANIFEST
    assert schema.reference_kinds(tree) == {
        "google_group",
        "ps_ministry",
        "ps_member_workgroup",
    }
    assert Config().model_dump() == {
        "leader_roles": ["Chairperson", "Staff"],
        "mail_domains": ["gmail.com", "googlemail.com"],
        "rules": [],
    }


def test_a_rule_starts_off():
    """Saving one doesn't change a group yet."""
    assert Rule(group="g1", sources=[LECTORS]).enabled is False


def test_each_type_of_source():
    """With the least that each needs."""
    Rule(
        group="g1",
        sources=[
            LECTORS,
            {"type": "workgroup", "workgroup": 5},
            {"type": "workgroup", "leaders": [6]},
            {"type": "leaders", "ministries": [1]},
            {"type": "leaders", "ministries": [1], "owners": "nobody"},
            {
                "type": "leaders",
                "ministries": [1],
                "owners": "by_domain",
                "domains": ["example.org"],
            },
            {"type": "roles", "ministries": [1], "member_roles": ["Greeter"]},
            {"type": "roles", "ministries": [1], "owner_roles": ["Greeter"]},
        ],
    )


@pytest.mark.parametrize(
    "source, where, words",
    [
        (
            {"type": "ministries", "ministries": []},
            "ministries",
            "Choose at least one ministry.",
        ),
        (
            {"type": "ministries", "ministries": [1, 1]},
            "ministries",
            "The same ministry is listed twice.",
        ),
        (
            {"type": "workgroup"},
            "",
            "Choose a workgroup, a leaders' workgroup, or both.",
        ),
        (
            {"type": "leaders", "ministries": [1], "owners": "by_domain"},
            "domains",
            "Enter a domain, or choose who is an owner another way.",
        ),
        (
            {"type": "leaders", "ministries": [1], "domains": ["example.org"]},
            "domains",
            "Choose By domain above, or take the domains away.",
        ),
        (
            {"type": "roles", "ministries": [1]},
            "",
            "Enter a role under Members' roles or Owners' roles.",
        ),
    ],
)
def test_a_source_that_would_bring_nobody_is_refused(source, where, words):
    """Else its people would be removed, and nobody would know why. What is about
    two fields together is said of the source."""
    assert refused_rule(sources=[source]) == {f"sources.0.{where}".rstrip("."): words}


def test_a_field_with_a_fault_of_its_own_has_that_one_alone():
    """Nothing is said of another field that rests on it."""
    source = {"type": "roles", "ministries": [1], "member_roles": ["Greeter"] * 2}
    assert refused_rule(sources=[source]) == {
        "sources.0.member_roles": "The same role is listed twice."
    }


def test_a_rule_that_brings_nobody_is_refused():
    """It would empty its group. One address is enough. It is said at Sources,
    with whatever else is wrong."""
    assert refused_rule(sources=[]) == {"sources": NOBODY}
    assert refused(rules=[{"note": "x" * 501, "notify": ["pat"]}]) == {
        "rules.0.group": "This field is required.",
        "rules.0.sources": NOBODY,
        "rules.0.notify.0": "Enter a whole email address, such as name@example.org.",
        "rules.0.note": "Enter at most 500 characters.",
    }
    for field in ("members", "owners"):
        found = Rule(group="g1", **{field: ["office@example.org"]})
        assert Rule.model_validate(found) == found  # one that is a rule already
        # One that is no address is a fault of its own.
        assert refused_rule(sources=[], **{field: ["x"]}).keys() == {f"{field}.0"}


@pytest.mark.django_db
def test_an_empty_form_says_all_that_it_lacks(signed_in, listed):
    """At the first try. The summary links each to its field, which is marked."""
    url = f"{PAGE}rules/new/"
    form = sent(signed_in.get(url).content.decode())
    response = signed_in.post(url, form, headers=region("cf-region"))
    assert response.status_code == 400
    page = body(response)
    links = re.findall(r'<a href="([^"]+)" data-error-for="[^"]+">([^<]+)</a>', page)
    assert [(to, said.strip()) for to, said in links] == [
        ("#f-group", "Google Group: This field is required."),
        ("#f-sources-add", f"Sources: {NOBODY}"),
    ]
    (beside,) = re.findall(
        r'<p class="field-error" id="f-sources-error">(.*?)</p>', page
    )
    assert NOBODY in beside


@pytest.mark.parametrize("field", ["members", "owners", "notify"])
def test_an_address_is_a_whole_one(field):
    """In lower case, and each once."""
    words = "Enter a whole email address, such as name@example.org."
    for typed in ("pat", "pat@", "a@example.org, b@example.org", "Pat <p@example.org>"):
        assert refused_rule(**{field: [typed]}) == {f"{field}.0": words}
    found = Rule(group="g1", sources=[LECTORS], **{field: [" Pat@Example.org "]})
    assert getattr(found, field) == ["pat@example.org"]
    assert refused_rule(**{field: ["pat@example.org", "PAT@example.org"]}) == {
        field: "The same address is listed twice."
    }


def test_there_is_always_a_leader_role():
    """Else every owner would become a member."""
    words = "Enter at least one role, such as Chairperson."
    assert refused(leader_roles=[]) == {"leader_roles": words}
    assert refused(leader_roles=[" "]) == {"leader_roles.0": "Enter a role."}


def test_a_role_in_another_case_is_the_same_one():
    """It keeps the letters it was typed with."""
    assert Config(leader_roles=[" chairPerson "]).leader_roles == ["chairPerson"]
    words = "The same role is listed twice."
    assert refused(leader_roles=["Staff", "STAFF "]) == {"leader_roles": words}


def uses_compare(source, own):
    """Whether a file's code uses ``decide.compare``. In a file of the module's
    ``own`` any ``compare`` is taken for it, and elsewhere all of ``decide``."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            where = getattr(node, "module", None) or ""
            names = [f"{where}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Attribute):
            names = [node.attr]
        else:
            continue
        if not own:
            if any("google_groups" in name for name in names):
                return True
        elif {"compare", "*"} & {name.rpartition(".")[2] for name in names}:
            return True
    return False


@pytest.mark.parametrize(
    "source, own, found",
    [
        ("from .decide import people", True, False),
        ("from .decide import compare", True, True),
        ("from .decide import compare as plan", True, True),
        ("from .decide import *", True, True),
        ("from . import decide\ndecide.compare()", True, True),
        ("from parishkit.sync.modules import storage\nstorage.compare()", False, False),
        ("from parishkit.sync.google_groups.decide import compare", False, True),
        ("from parishkit.sync.google_groups import decide", False, True),
        ("from ..google_groups.decide import compare", False, True),
        ("import parishkit.sync.google_groups.decide as rules", False, True),
    ],
)
def test_what_uses_compare(source, own, found):
    assert uses_compare(source, own) is found


def test_nothing_uses_compare_before_the_limits_are_there():
    """A job that did could empty every group in one night. Whoever builds the
    limits takes the TODO away, and with it this test."""
    source = Path(parishkit.__file__).parent
    module = source / "sync" / "google_groups"
    decide = module / "decide.py"
    if "TODO(#2220): how many people" not in decide.read_text(encoding="utf-8"):
        pytest.fail("With the limits, take this test away (tasks.md, 1b).")
    found = [
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        if path != decide
        and uses_compare(path.read_text(encoding="utf-8"), module in path.parents)
    ]
    assert found == []


def test_googles_domains_are_domains():
    """As in the calendars' settings."""
    assert Config(mail_domains=[" Gmail.com"]).mail_domains == ["gmail.com"]
    assert set(refused(mail_domains=["pat@gmail.com"])) == {"mail_domains.0"}
    assert set(refused(mail_domains=["gmail.com", "GMAIL.com"])) == {"mail_domains"}


@pytest.mark.django_db
def test_the_forms_are_generated(signed_in, listed):
    """Both, with the words that the Administrator is shown."""
    page = body(signed_in.get(PAGE))
    for words in ("Leader roles", "Google's mail domains", "Rules"):
        assert words in page
    page = body(signed_in.get(f"{PAGE}rules/new/"))
    for words in ("No sources yet.", "Always members", "Always owners"):
        assert words in page
    for title in ("Ministries", "Workgroup", "Ministry leaders", "Ministry roles"):
        assert f">{title}</option>" in page


@pytest.mark.django_db
def test_a_group_has_one_rule(listed):
    """Two would undo each other's work, run after run."""
    rule = Rule(group="g1", sources=[LECTORS]).model_dump(mode="json")
    rule.pop("id", None)
    storage.add_record(NAME, "rules", rule, actor="b@example.org")
    with pytest.raises(storage.Invalid):
        storage.add_record(NAME, "rules", rule, actor="b@example.org")
