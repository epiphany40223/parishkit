"""A parish's own pages (#1063, migration 0274) in SQL and through the installer.

The changes here are patches given to the installer; Pages and emails' own requests
are in ``test_page_order_postgresql.py``.
"""

from importlib import import_module
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from psycopg.types.json import Json

from parishkit.config import ConfigError
from parishkit.stewardship.accounts import content_schema, hosted_file_uses
from parishkit.stewardship.accounts.content_history import retained_content
from parishkit.stewardship.accounts.request_patch import build_candidate
from parishkit.stewardship.campaigns import admission, configuration
from parishkit.stewardship.campaigns.family_pages import KEY, own_pages
from parishkit.stewardship.reports.timelines import STEPS
from parishkit.stewardship.responses.inputs import definition_digest
from parishkit.stewardship.responses.models import FamilyFormBaseline, Submission
from parishkit.stewardship.web.content import prepare_content

from ..content_factory import content
from ..family_pages_cases import BUILT_IN, CHANGES, MOVED, ONE, design
from .campaign_builders import change
from .earlier_guards import definition_before
from .rebase_notes import rebase_notes
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    post,
    revisit,
)
from .role_grants import web_login
from .test_family_engagement_postgresql import age_presence, beat
from .test_family_engagement_postgresql import row as engagement

pytestmark = pytest.mark.django_db(transaction=True)


def test_sql_allows_exactly_the_changes_python_does():
    """The same list as ``test_own_pages.py``; a value that stays is never checked,
    so nothing saved before can be refused."""

    def answer(before, after):
        """SQL's answer; None is no value."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.stewardship_family_pages_change_v1("
                "%s::jsonb, %s::jsonb)",
                [None if value is None else Json(value) for value in (before, after)],
            )
            return cursor.fetchone()[0]

    wrong = [
        (before, after)
        for before, after, allowed in CHANGES
        if answer(before, after) is not allowed
    ]
    assert not wrong
    assert all(answer(after, after) for _, after, _ in CHANGES)


def test_the_migration_checks_what_it_installed():
    """0274's closing check passes as it installed the parts, with the pointer guard
    that 0278 replaced since, and raises when a part is lost."""
    text = import_module(
        "parishkit.stewardship.campaigns.migrations.0032_own_family_pages"
    ).FROZEN_SQL.read_text(encoding="utf-8")
    check = text[text.index("DO $check$") :]
    acl = text[text.index("SELECT set_config(") : text.index("), true);") + 9]

    def without(name, part):
        """The file's own copy of one function, less ``part``."""
        start = text.index(f"CREATE OR REPLACE FUNCTION public.{name}(")
        body = text[start : text.index("$$;", start) + 3]
        assert part in body
        return body.replace(part, "")

    table = "ALTER TABLE public.stewardship_family_session "
    pointer = definition_before("0278", "stewardship_campaign_pointer_v1")
    with connection.cursor() as cursor:
        with transaction.atomic():
            cursor.execute(pointer)
            cursor.execute(acl)
            cursor.execute(check)
            transaction.set_rollback(True)
        for damage, message in (
            (
                without("stewardship_campaign_pointer_v1", ",'family_pages'"),
                "the campaign pointer function",
            ),
            (
                without(
                    "stewardship_content_complete_v1",
                    "OR (kind='page' AND slot ~ '^own_[1-9][0-9]{0,5}$')",
                ),
                "the content completeness function",
            ),
            (without("stewardship_engagement_rank_v1", "'own',"), "the rank"),
            (
                f"{table}DROP CONSTRAINT family_presence_shape; {table}"
                "ADD CONSTRAINT family_presence_shape CHECK (presence_section<>'x')",
                "a check of the form's step names",
            ),
            (
                "ALTER FUNCTION public.stewardship_family_pages_change_v1(jsonb,jsonb)"
                " STABLE",
                "the rule of the Family pages",
            ),
            (
                "ALTER FUNCTION public.stewardship_campaign_pointer_v1() "
                "SECURITY DEFINER",
                "lost or changed its owner",
            ),
        ):
            with (
                pytest.raises(DatabaseError, match=f"Migration 0274: .*{message}"),
                transaction.atomic(),
            ):
                cursor.execute(pointer)
                cursor.execute(acl)
                cursor.execute(damage)
                cursor.execute(check)


def pages_patch(harness, value, **texts):
    """The change that gives the campaign ``value`` and these page texts.

    A text that is None goes; any other replaces the slot's.
    """
    sections = harness.service.store.active().document()["sections"]
    row = next(r for r in sections["campaigns"] if r["id"] == str(harness.campaign.pk))
    old = {r["values"]["slot"]: r["id"] for r in sections.get("content", [])}
    versions = dict(row["values"]["content_versions"])
    patch = []
    for slot, html in texts.items():
        if slot in old:
            patch.append({"operation": "remove", "section": "content", "id": old[slot]})
        if html is None:
            continue
        text = prepare_content(html).text
        record = content(row["id"], slot=slot, html=html, text=text)
        patch.append({"operation": "add", "section": "content", **record})
        if not slot.startswith("own_"):
            versions[slot] = record["id"]
    values = {KEY: value}
    if versions != row["values"]["content_versions"]:
        values["content_versions"] = versions
    patch.append(
        {
            "operation": "update",
            "section": "campaigns",
            "id": row["id"],
            "values": values,
        }
    )
    return patch


def install(harness, value, **texts):
    """Apply it through the real installer."""
    store = harness.service.store
    result = change(
        store, store.active(), uuid4(), pages_patch(harness, value, **texts)
    )
    assert result.state == "applied"
    harness.campaign.refresh_from_db()


def test_an_own_page_in_the_form_its_history_and_its_end(
    response_service, auth_service
):
    """Made, drawn, moved behind an open form, deleted; its ID never comes back."""
    harness = response_service
    with web_login():
        plain = load_form(harness)
    assert not {"own_pages", "page_order"} & plain.keys()

    order = ["closing", "own_1", *BUILT_IN[:2], "additional"]
    install(
        harness,
        design(1, last=1, order=order),
        own_1="<p>About {{ parish_name }}</p>",
        census="<p>Above</p><p>{{ part.system }}</p><p>Below</p>",
    )
    # A form that was open stays as it was, and is accepted.
    with web_login(), rebase_notes() as seen:
        result = post(
            harness.client,
            "/family/submit",
            {"baseline": plain["baseline"], "answers": answers_for(plain)},
        )
    assert result.status_code == 200, result.content
    assert len(seen) == 1 and Submission.objects.count() == 1

    with web_login():
        form = revisit(harness)
    assert form["own_pages"] == [{"key": "own_1", "title": "Our building"}]
    assert form["page_order"] == order
    assert form["content"]["own_1"].startswith("<p>About ")
    assert form["content"]["census"] == ["<p>Above</p>", "system", "<p>Below</p>"]

    # A new text of the page alone gives the next form another definition. It names
    # the same public value, whose own place in the digest would else differ too.
    def newest():
        """The definition of the form opened last."""
        return FamilyFormBaseline.objects.order_by("-created_at")[0].definition_digest

    opened = newest()
    install(
        harness, design(1, last=1, order=order), own_1="<p>Of {{ parish_name }}</p>"
    )
    with web_login():
        assert revisit(harness)["content"]["own_1"].startswith("<p>Of ")
    assert newest() != opened

    history = retained_content(auth_service, harness.campaign.pk)
    labels = {row["slot"]: str(row["label"]) for row in history["entries"]}
    assert labels["own_1"] == "Our building"
    census = next(row for row in history["entries"] if row["slot"] == "census")
    shown = retained_content(auth_service, harness.campaign.pk, census["id"])
    # Its sample shows the form's part in its place.
    above, _part, below = shown["sample"]["html"].partition(
        '<p><img src="/static/stewardship/form-parts/household.svg"'
    )
    assert above == "<p>Above</p>" and below.endswith("</p><p>Below</p>")

    # Deleted with its text. The highest ID stays, though the order is the usual.
    install(harness, design(last=1), own_1=None)
    with web_login():
        form = revisit(harness)
    assert "own_pages" not in form and "own_1" not in form["content"]
    # Its words can still be read, under its last title (#4402).
    with web_login():
        history = retained_content(auth_service, harness.campaign.pk)
    (gone,) = (row for row in history["removed"] if row["slot"] == "own_1")
    assert gone["label"] == "Our building"
    values = dict(harness.campaign.active_configuration.values)
    digest = definition_digest(values)
    assert values.pop(KEY) == design(last=1)
    assert definition_digest(values) == digest

    store = harness.service.store
    again = pages_patch(harness, ONE, own_1="<p>Another</p>")
    with pytest.raises(ConfigError):
        build_candidate(store.active(), again, candidate_id=uuid4())


def live(harness):
    """The campaign in Production, with own page 2 left of the two ever made."""
    activate_response_service(harness)
    harness.campaign.refresh_from_db()
    assert harness.campaign.structural_locked
    install(harness, ONE, own_1="<p>Words</p>")
    install(harness, design(2, last=2), own_1=None, own_2="<p>Words</p>")


def with_another_setting(harness):
    """A valid change of the pages, beside one of a setting locked while live."""
    patch = pages_patch(harness, design(2, last=3))
    on = harness.campaign.active_configuration.values["additional_information"]
    patch[-1]["values"]["additional_information"] = not on
    return patch


def test_a_live_campaign_changes_its_pages_and_nothing_else(response_service):
    """Add, delete, rename and move; another setting beside them is refused."""
    harness = response_service
    live(harness)
    renamed = design(2, last=2, title="Our roof", order=[*MOVED, "own_2"])
    install(harness, renamed)
    assert harness.campaign.active_configuration.values[KEY] == renamed
    base = harness.service.store.active()
    made = build_candidate(base, with_another_setting(harness), candidate_id=uuid4())
    with pytest.raises(ConfigError, match="structural settings are locked"):
        admission.validate_installation(made.candidate.document())


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        pytest.param(
            lambda harness: pages_patch(
                harness, design(1, last=2), own_1="<p>x</p>", own_2=None
            ),
            "Invalid Family form design",
            id="an ID given again",
        ),
        pytest.param(
            lambda harness: pages_patch(
                harness, design(2, last=2, order=["own_2", "people"])
            ),
            "Invalid Family form design",
            id="a built-in page left out",
        ),
        pytest.param(
            with_another_setting,
            "Live structural settings are locked",
            id="another setting",
        ),
        pytest.param(
            lambda harness: pages_patch(
                harness, design(last=2), own_0="<p>x</p>", own_2=None
            ),
            "Invalid content slot",
            id="a text named by no ID",
        ),
    ],
)
def test_sql_alone_holds_each_rule_of_a_live_campaign(
    response_service, monkeypatch, patch, message
):
    """With Python's checks off. One each, since the refused version stays the
    file store's newest."""
    harness = response_service
    live(harness)
    monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
    monkeypatch.setattr(configuration, "keeps_ids", lambda *_: True)
    monkeypatch.setattr(configuration, "validate_family_pages", lambda _: None)
    if message == "Invalid content slot":
        # The version before it still has own page 2.
        monkeypatch.setattr(
            content_schema, "own_pages", lambda row: own_pages(row) or {"own_0": "x"}
        )
    store = harness.service.store
    with pytest.raises(DatabaseError, match=message):
        change(store, store.active(), uuid4(), patch(harness))


def test_an_own_page_is_progress_but_never_moves_the_furthest_step_back(
    response_service,
):
    """Its one step name ranks just after Welcome."""
    browser = response_service.client
    assert beat(browser, "welcome").status_code == 200
    assert engagement().first_progress_at is None
    age_presence(31)
    assert beat(browser, "own").status_code == 200
    reached = engagement()
    assert reached.furthest_section == "own"
    assert reached.first_progress_at == reached.furthest_at
    assert str(STEPS["own"]) == "Own page"
    age_presence(31)
    assert beat(browser, "financial").status_code == 200
    age_presence(31)
    assert beat(browser, "own").status_code == 200
    assert engagement().furthest_section == "financial"
    for name in ("own_1", "owned"):
        assert beat(browser, name).status_code == 400


def test_a_files_use_names_the_own_page(response_service):
    """Hosted files' "Used in" shows its title."""
    harness = response_service
    install(harness, ONE, own_1="<p>Words</p>")
    values = harness.campaign.active_configuration.values
    assert hosted_file_uses._campaigns({harness.campaign.pk}) == {
        harness.campaign.pk: values
    }
    assert hosted_file_uses._describe("content", values, "page", "own_1", 1) == (
        f"{values['name']} › Our building (page)"
    )
