"""The Google Groups module's settings and their forms (#2220).

``SYNC_MODULES`` doesn't list the module yet, so the tests do.
"""

import pytest
from pydantic import ValidationError

from parishkit.sync.google_groups.manifest import MANIFEST, Config, Rule
from parishkit.sync.modules import manifest, registry, schema, storage

from .test_modules_table import body

PATHS = [
    "parishkit.sync.google_groups.manifest.MANIFEST",
    "sync.fake_module.planned.DOWNLOAD",
]
NAME = "google-groups"
PAGE = f"/modules/{NAME}/"
LECTORS = {"type": "ministries", "ministries": [1]}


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
        "mail_domains": ["gmail.com"],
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
    """It would empty its group. One address is enough."""
    assert refused_rule(sources=[]) == {
        "": "Add a source, or an address under Always members or Always owners."
    }
    for field in ("members", "owners"):
        Rule(group="g1", **{field: ["office@example.org"]})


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
