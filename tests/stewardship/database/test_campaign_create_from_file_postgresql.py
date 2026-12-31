"""The first campaign from last year's starting file (#527), on PostgreSQL.

The most valuable test is the round trip: the writer's full example is read by a new,
empty site, which creates its campaign from it, and that site's own starting file is
the same again, with the schedules and report emails that Dates and mail schedules
suggests. The others hold that a creation is all or nothing, that it takes the file
which the person saw, that a start without the file is as before, and what is suggested
and shown of the file until the campaign goes live.

A form is posted as the page drew it (``filled``), so what the page fills in counts.
"""

import base64
import json
from dataclasses import replace
from datetime import date
from html.parser import HTMLParser
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core import signing
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from parishkit.stewardship.accounts import (
    admin_editing,
    campaign_setup_mailings,
    campaign_wizard,
    families_choice,
    hosted_files,
    schedule_entry_views,
)
from parishkit.stewardship.accounts import campaign_create_views as create_views
from parishkit.stewardship.accounts import campaign_setup_create as from_file
from parishkit.stewardship.accounts import campaign_setup_file as setup_file
from parishkit.stewardship.accounts import campaign_setup_upload as files
from parishkit.stewardship.accounts.branding_models import BrandingBundle
from parishkit.stewardship.accounts.campaign_setup_upload_models import (
    CampaignSetupUpload,
)
from parishkit.stewardship.accounts.hosted_file_models import HostedFile
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.models import Campaign, ScheduleDefinition
from parishkit.stewardship.campaigns.schedule_models import ScheduleOccurrence
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.observability import FailureKind, failure_kind_of

from ..campaign_setup_example import SAMPLE, clean, packed
from ..source_samples import source
from .admin_cli_helpers.generic import generic, out
from .auth_builders import signed_in
from .automation_builders import paired
from .campaign_builders import change
from .leader_builders import grant_role
from .report_builders import users_form
from .task_logins import web_login
from .test_campaign_setup_upload_postgresql import (
    CREATE,
    FOUND,
    held,
    start_fresh,
    text,
    upload,
)
from .test_campaign_views_postgresql import apply, post
from .test_parish_views_postgresql import token
from .test_source_families_postgresql import (  # noqa: F401
    publish,
    source_singletons,
)

pytestmark = pytest.mark.django_db(transaction=True)
FILE = SAMPLE.read_bytes()
LOGO = FOUND + "logo.png"
LIST = "/admin/campaign/schedules/"
SUGGESTED = LIST + "suggestion/"
CONTENT = reverse("admin:content_catalog")
GO_LIVE = reverse("admin:go_live")
# What a person fills in on a form that starts fresh.
DATES = {"start_date": ["2055-10-01"], "end_date": ["2055-10-31"]}
FAMILIES = {
    families_choice.MODE: ["advanced"],
    families_choice.REGISTERED: ["required"],
    families_choice.GROUPS: ["3"],
    families_choice.STATUSES: ["Active"],
}


@pytest.fixture
def media(settings, tmp_path):
    """The deployment's media folder, which every real site has."""
    root = tmp_path / "site-media"
    root.mkdir(mode=0o700)
    settings.STEWARDSHIP_MEDIA_ROOT = root
    return root


def parishsoft(**changes):
    """This year's ParishSoft data, with last year's Ministries, fund, Family group and
    roles of the example. The example's second comparison fund is gone."""
    data = source()
    member = data.ministry_type_memberships[4]["membership"][0]
    values = {
        "families": {
            number: row | ({"famGroupID": 3} if number == 1 else {})
            for number, row in data.families.items()
        },
        "family_groups": {3: "Parishioners"},
        "ministry_types": {
            7: {"id": 7, "name": "Choir"},
            12: {"id": 12, "name": "Greeters"},
        },
        "ministry_type_memberships": {
            number: {
                "membership": [
                    member | {"ministryRoleId": number, "ministryRoleName": role}
                ]
            }
            for number, role in ((7, "Leader"), (12, "Past member"))
        },
        "funds": {1: data.funds[9] | {"fundId": 1}},
    }
    return replace(data, **values | changes)


@pytest.fixture
def browser(auth_service, google, media):
    """An Administrator of a new site whose ParishSoft data is loaded."""
    publish(parishsoft())
    return signed_in()[0]


class _Form(HTMLParser):
    """What a browser would post for the form with this ID, as it was drawn."""

    def __init__(self, identifier):
        super().__init__()
        self.wanted, self.inside, self.select = identifier, False, None
        self.sent, self.away = {}, 0

    def add(self, name, value):
        """One more value of a field."""
        self.sent.setdefault(name, []).append(value)

    def handle_starttag(self, tag, attrs):
        """Follow the form, its disabled groups and its fields."""
        attrs = dict(attrs)
        if tag == "input" and attrs.get("form") == self.wanted:
            # A radio button of this form that stands in another one.
            if "checked" in attrs:
                self.add(attrs["name"], attrs["value"])
            return
        if tag == "form":
            self.inside = attrs.get("id") == self.wanted
        if tag == "fieldset" and (self.away or "disabled" in attrs):
            self.away += 1
        if not self.inside or self.away:
            return
        if tag == "select":
            self.select = None if "disabled" in attrs else attrs["name"]
        elif tag == "option" and self.select and "selected" in attrs:
            self.add(self.select, attrs["value"])
        elif tag == "input" and attrs.get("name") and "disabled" not in attrs:
            box = attrs.get("type") in ("checkbox", "radio")
            if not box or "checked" in attrs:
                self.add(attrs["name"], attrs.get("value", "on" if box else ""))

    def handle_endtag(self, tag):
        """Leave the form or a disabled group."""
        if tag == "form":
            self.inside = False
        elif tag == "fieldset" and self.away:
            self.away -= 1
        elif tag == "select":
            self.select = None


def filled(browser, **changes):
    """The Create the campaign form as the page draws it, with ``changes``; a change to
    None takes a field away."""
    page = browser.get(CREATE)
    assert page.status_code == 200, page.content
    form = _Form("settings-form")
    form.feed(page.content.decode())
    form.sent.pop("csrfmiddlewaretoken")
    values = form.sent | changes
    return {name: value for name, value in values.items() if value is not None}


def review(browser, **changes):
    """Create the campaign's Review of the page's form."""
    return post(browser, CREATE, filled(browser, **changes))


def confirm(browser, reviewed):
    """What the review dialog's Apply posts."""
    values = {"action": "confirm", "preview": token(reviewed)}
    if 'name="from_file"' in reviewed.content.decode():
        values["from_file"] = "1"
    return post(browser, CREATE, values)


def nothing_left(media, files=0, requests=0):
    """No campaign, request, hosted file or unscrubbed picture is there."""
    assert not Campaign.objects.exists()
    assert ConfigurationChangeRequest.objects.count() == requests
    assert HostedFile.objects.count() == files
    states = set(BrandingBundle.objects.values_list("state", flat=True))
    assert states <= {"scrubbed"}
    stored = [path for path in media.rglob("*") if path.is_file()]
    assert len([one for one in stored if one.name != ".lock"]) == files


def changed(change, data=FILE):
    """The example after ``change(document)``, as a file."""
    document = json.loads(data)
    change(document)
    return json.dumps(document).encode()


def made_again():
    """The content of this site's own starting file."""
    configuration = SystemConfiguration.objects.select_related(
        "active_configuration"
    ).get()
    return setup_file.current_setup(configuration, Campaign.objects.get())


def created(store, browser, data=FILE, without=()):
    """An applied campaign from the file, with the users form that every real site has,
    which report emails need. A new sign-in, since the conversion ends the others. The
    form is posted without the fields that start with one of ``without``."""
    assert upload(browser, data).status_code == 302
    off = {name: None for name in filled(browser) if name.startswith((*without,))}
    accepted = confirm(browser, review(browser, **off))
    assert accepted.status_code == 302, text(accepted)
    apply(store, accepted)
    users_form(store)
    return signed_in()[0]


def suggested(browser):
    """The page's suggestions as its form posts them, and the page's words."""
    with web_login():
        page = browser.get(LIST)
    assert page.status_code == 200, page.content
    form = _Form("suggested-schedules-form")
    form.feed(page.content.decode())
    form.sent.pop("csrfmiddlewaretoken", None)
    return form.sent, text(page)


def go_live_summary():
    """Go live's lines on the campaign's setup, by step, as the web role reads them."""
    with web_login():
        system = campaign_wizard._system()
        stepper = campaign_wizard.for_request(
            resolve(GO_LIVE), system.current_campaign, system
        )
    return {line.key: str(line.text) for line in stepper.summary}


def nothing_scheduled():
    """No schedule, no send of one and no email is there."""
    assert not ScheduleDefinition.objects.exists()
    assert not ScheduleOccurrence.objects.exists()
    assert not OutboxMessage.objects.exists()


def add_all(store, browser):
    """Press Add these schedules and continue with every tick as it is drawn."""
    sent, _page = suggested(browser)
    with web_login():
        accepted = post(browser, SUGGESTED, sent)
    assert accepted.status_code == 302, text(accepted)
    apply(store, accepted)


def test_a_campaign_is_the_same_on_the_new_site(auth_service, browser, media):
    """The round trip: write, read, create, and write again.

    The web login does all of it, in one configuration request that holds the parish's
    look, the campaign, every text and every picture. One report email chose among its
    charts, which is the one option that is a list.
    """
    data = changed(
        lambda document: document["reports"][1]["blocks"].append(
            {
                "block": "participation_charts",
                "version": 1,
                "options": {"charts": ["first_submissions", "pledges"]},
            }
        )
    )
    with web_login():
        assert upload(browser, data).status_code == 302
        looks = {f"look_{part}": "last_year" for part in from_file.LOOKS}
        reviewed = review(browser, setup_workgroup="on", **looks)
        assert reviewed.status_code == 200, text(reviewed)
        nothing_left(media)
        accepted = confirm(browser, reviewed)
        assert accepted.status_code == 302, text(accepted)
        # The same press again gives the same request, and stores nothing twice.
        again = confirm(browser, reviewed)
        assert again["Location"] == accepted["Location"]
    request = ConfigurationChangeRequest.objects.get()
    assert {row["section"] for row in request.patch} == {
        "parish",
        "campaigns",
        "content",
    }
    assert HostedFile.objects.count() == 2
    assert set(BrandingBundle.objects.values_list("state", flat=True)) == {"ready"}
    apply(auth_service.store, accepted)

    before, after = json.loads(data), made_again()
    assert not after.dropped
    new, old = after.content, before
    assert new["parish"] == old["parish"]
    assert new["texts"] == old["texts"]
    moved = {
        "year_label": "2056",
        "start_date": "2055-09-30",
        "end_date": "2055-10-30",
    }
    financial = old["campaign"].pop("financial")
    assert new["campaign"].pop("financial") == {
        "start": "2056-01-01",
        "end": "2056-12-31",
        "comparison_start": "2055-01-01",
        "comparison_end": "2055-12-31",
        "funds": financial["funds"],
        # ParishSoft has no fund 2 any more.
        "comparison_funds": [financial["comparison_funds"][0]],
    }
    assert new["campaign"] == old["campaign"] | moved
    # Suggested on their own page (Dates and mail schedules), not stored here.
    assert new["schedules"] == new["reports"] == []
    nothing_scheduled()
    users_form(auth_service.store)
    add_all(auth_service.store, signed_in()[0])
    added = made_again().content
    later = [*old["schedules"], old["reports"][0]["schedule"]]
    for row in later:
        # The new start is a year of whole weeks after the old one.
        row["date"] = str(date.fromisoformat(row["date"]) + from_file.YEAR)
    assert added["schedules"] == old["schedules"]
    assert added["reports"] == old["reports"]
    assert not OutboxMessage.objects.exists()
    pictures = {row["key"]: row for row in old["pictures"]}
    assert {one.key for one in after.pictures} == pictures.keys()
    for one in after.pictures:
        wanted = pictures[one.key]
        assert (one.name, one.kind) == (wanted["name"], wanted["kind"])
        assert (one.row.width, one.row.height) == (wanted["width"], wanted["height"])
        assert setup_file.read_picture(one) is not None


def test_suggestions_store_and_send_nothing(auth_service, browser):
    """Whoever opens the page, however often: only the button saves."""
    browser = created(auth_service.store, browser)
    requests = ConfigurationChangeRequest.objects.count()
    for _again in range(2):
        sent, page = suggested(browser)
    assert "These are last year's, each as many days after" in page
    assert "Check each date." in page
    assert f'href="{FOUND}?from=schedules" target="_blank"' in page
    assert ">Last days</td>" in page and "Council report" in page
    # Last year's times are known, so there is nothing to type.
    assert "report_last_1" in sent and "report_last_2" in sent
    assert not [name for name in sent if name.endswith("_time") or name == "zone"]
    assert ConfigurationChangeRequest.objects.count() == requests
    nothing_scheduled()


def test_what_is_unticked_does_not_come(auth_service, browser):
    """The schedules and the other report do, in one change."""
    browser = created(auth_service.store, browser)
    sent, _page = suggested(browser)
    del sent["report_last_1"]
    with web_login():
        accepted = post(browser, SUGGESTED, sent)
    assert accepted.status_code == 302, text(accepted)
    apply(auth_service.store, accepted)
    after = made_again().content
    assert [row["name"] for row in after["reports"]] == ["Weekly report"]
    assert len(after["schedules"]) == 3
    # The page has nothing more to suggest.
    assert "suggested-schedules-form" not in suggested(browser)[1]


def test_the_save_signs_the_time_of_a_one_time_report(
    auth_service, browser, monkeypatch
):
    """So that the save is refused once that time has passed (#1464)."""
    browser = created(auth_service.store, browser)
    sent, _page = suggested(browser)
    signed, real = [], schedule_entry_views.campaign_wizard.save_step

    def noted(*args, token, salt, **kwargs):
        """The save, once its signed intent is read."""
        signed.append(signing.loads(token, salt=salt))
        return real(*args, token=token, salt=salt, **kwargs)

    monkeypatch.setattr(schedule_entry_views.campaign_wizard, "save_step", noted)
    with web_login():
        assert post(browser, SUGGESTED, sent).status_code == 302
    [intent] = signed
    # Council report's one send, 7:00 AM Eastern daylight time.
    assert "2055-10-14T11:00:00+00:00" in intent["due"]


def test_a_campaign_without_financial_stewardship(auth_service, browser):
    """A report that chose the pledges chart comes without it, and all can be saved."""

    def pledges(document):
        """Weekly report chose two charts."""
        document["reports"][1]["blocks"] = [
            {
                "block": "participation_charts",
                "version": 1,
                "options": {"charts": ["first_submissions", "pledges"]},
            }
        ]

    store, off = auth_service.store, ("financial", "comparison", "fund")
    browser = created(store, browser, changed(pledges), off)
    assert "“Effective annual pledges” is left out" in suggested(browser)[1]
    add_all(store, browser)
    [block] = made_again().content["reports"][1]["blocks"]
    assert block["options"] == {"charts": ["first_submissions"]}


def test_an_edited_text_is_the_one_that_is_sent(auth_service, browser):
    """An edit gives the email another ID; a deleted one's reminder is named."""
    store = auth_service.store
    browser = created(store, browser)
    campaign = Campaign.objects.get()
    first, second = (
        from_file.text_id(campaign.pk, f"email.reminder.{number}") for number in (1, 2)
    )
    rows = store.active().document()["sections"]["content"]
    (old,) = [row for row in rows if row["id"] == first]
    edited = {"id": str(uuid4()), "values": old["values"] | {"subject": "Edited"}}
    for patch in (
        [
            {"operation": "remove", "section": "content", "id": first},
            {"operation": "add", "section": "content", **edited},
        ],
        [{"operation": "remove", "section": "content", "id": second}],
    ):
        assert change(store, store.active(), uuid4(), patch).state == "applied"
    _sent, page = suggested(browser)
    assert ">Edited</td>" in page
    assert "Not suggested from last year" in page and "Its email isn't there." in page
    add_all(store, browser)
    reminder = ScheduleDefinition.objects.get(kind="reminder")
    assert reminder.current_revision.values["template_version"] == edited["id"]


def test_a_corrected_invitation_is_the_one_that_is_sent(auth_service, browser):
    """As Edit this schedule's email leaves it once the schedules are deleted: a new
    email, with the file's still there. The page, its save and Home agree (#4189)."""
    store = auth_service.store
    browser = created(store, browser)
    campaign = Campaign.objects.get()
    first = from_file.text_id(campaign.pk, "email.initial.1")

    def to_test():
        """The invitation that Home and the setup's step open."""
        system = SystemConfiguration.objects.select_related("active_configuration")
        return str(campaign_wizard.invitation_to_test(system.get(), campaign.pk))

    assert to_test() == first
    rows = store.active().document()["sections"]["content"]
    (old,) = [row for row in rows if row["id"] == first]
    new = {"id": str(uuid4()), "values": old["values"] | {"subject": "Corrected"}}
    patch = [{"operation": "add", "section": "content", **new}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    assert ">Corrected</td>" in suggested(browser)[1]
    assert to_test() == new["id"]
    add_all(store, browser)
    invitation = ScheduleDefinition.objects.get(kind="initial")
    assert invitation.current_revision.values["template_version"] == new["id"]
    # The reminders keep the file's texts.
    assert {
        row.current_revision.values["template_version"]
        for row in ScheduleDefinition.objects.filter(kind="reminder")
    } == {from_file.text_id(campaign.pk, f"email.reminder.{each}") for each in (1, 2)}


def test_a_changed_start_moves_the_suggestions(auth_service, browser):
    """Also between the page and its save, which is refused then."""
    store = auth_service.store
    browser = created(store, browser)
    sent, _page = suggested(browser)
    campaign = Campaign.objects.get()
    moved = {"start_date": "2055-10-07", "end_date": "2055-11-06"}
    patch = [
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(campaign.pk),
            "values": moved,
        }
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    with web_login():
        assert post(browser, SUGGESTED, sent).status_code == 409
    nothing_scheduled()
    add_all(store, browser)
    assert [row["date"] for row in made_again().content["schedules"]] == [
        "2055-10-07",
        "2055-10-16",
        "2055-10-26",
    ]


def test_a_report_whose_one_send_has_passed_is_refused(
    auth_service, browser, monkeypatch
):
    """It was ticked while it was still ahead."""
    browser = created(auth_service.store, browser)
    sent, _page = suggested(browser)
    real = schedule_entry_views.campaign_setup_mailings.reports

    def without_first(*args):
        """What is offered once the report's time has passed."""
        offered, left = real(*args)
        del offered["last_1"]
        return offered, left

    monkeypatch.setattr(
        schedule_entry_views.campaign_setup_mailings, "reports", without_first
    )
    with web_login():
        refused = post(browser, SUGGESTED, sent)
    assert refused.status_code == 409
    assert "A report email you ticked can't be added any more" in text(refused)
    nothing_scheduled()


def test_a_campaign_made_by_hand_has_the_usual_set(auth_service, browser):
    """Also while a file is kept that it doesn't come from."""
    sent = filled(browser, name="Our stewardship", **DATES, **FAMILIES)
    assert upload(browser).status_code == 302
    accepted = confirm(browser, post(browser, CREATE, sent))
    apply(auth_service.store, accepted)
    users_form(auth_service.store)
    browser = signed_in()[0]
    sent, page = suggested(browser)
    assert "report_daily_time" in sent and "report_last_1" not in sent
    assert "last year" not in page
    assert browser.get(FOUND).status_code == 409
    assert FOUND not in text(browser.get(CONTENT))
    # Nor does Go live's summary speak of it, for one query (#4465).
    summary = go_live_summary()
    assert "setup_file" not in summary
    assert summary["images"] == "not done yet"
    with CaptureQueriesContext(connection) as queries:
        assert campaign_wizard.from_file(Campaign.objects.get()) == {}
    # The campaign itself is the other one.
    assert len(queries) == 2


def test_go_live_recalls_last_years_file(auth_service, browser):
    """How many things to check, with the link, and what came from the file, until
    the file is gone (#4465). It costs two small queries."""
    browser = created(auth_service.store, browser)
    things = len(files.groups(files.check(FILE).check))
    assert things > 1
    summary = go_live_summary()
    assert summary["share_options"] == summary["images"] == "from last year's file"
    assert summary["setup_file"] == f"{things} things to check"
    assert [*summary][-1] == "setup_file"
    with web_login():
        page = text(browser.get(GO_LIVE))
    assert f'<a href="{FOUND}">Last year\'s file</a>: {things} things' in page
    campaign = Campaign.objects.select_related("active_configuration").get()
    with CaptureQueriesContext(connection) as queries:
        assert campaign_wizard.from_file(campaign)["to_check"] == things
    assert len(queries) == 2
    # While another file is read, the page doesn't wait to count.
    campaign_setup_mailings._notes.cache_clear()
    with held(files.READ_LOCK):
        assert go_live_summary()["setup_file"] == "things to check"
    CampaignSetupUpload.objects.all().delete()
    assert "setup_file" not in go_live_summary()


@pytest.mark.parametrize("why", ["reader", "database"])
def test_go_live_opens_when_the_file_cannot_be_read(
    auth_service, browser, monkeypatch, why
):
    """The line is left out and the failure logged by its kind (#4465). The lock is
    given back, and the next load reads the file again."""
    browser = created(auth_service.store, browser)
    failures = []

    def broken(_data):
        """A fault that no refusal covers."""
        if why == "reader":
            raise RuntimeError("words of the file")
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    def noted(error, **_how):
        """What would be logged: the kind alone."""
        failures.append(failure_kind_of(error))

    campaign_setup_mailings._notes.cache_clear()
    with monkeypatch.context() as patched:
        patched.setattr(files, "check", broken)
        patched.setattr(campaign_setup_mailings, "emit_failure", noted)
        with web_login():
            opened = browser.get(GO_LIVE)
        assert opened.status_code == 200
        assert "Last year's file</a>" not in text(opened)
        assert "from last year's file" in text(opened)
    kind = {
        "reader": FailureKind.UNEXPECTED,
        "database": FailureKind.DATABASE,
    }[why]
    assert failures and set(failures) == {kind}
    with held(files.READ_LOCK):
        pass
    assert go_live_summary()["setup_file"].endswith(" things to check")


def test_a_file_with_nothing_to_say_is_not_linked(auth_service, browser):
    """Its page would be empty; it still opens for whoever has its address."""
    browser = created(auth_service.store, browser, packed(clean()))
    with web_login():
        assert FOUND not in text(browser.get(CONTENT))
        assert FOUND not in text(browser.get(LIST))
        page = text(browser.get(FOUND))
    assert "The site found nothing to check." in page
    assert "setup_file" not in go_live_summary()
    assert "Not suggested from last year" not in page


def test_what_was_not_suggested_stays_to_read(auth_service, browser):
    """Before and after the suggestions are added, on the page of the file too."""

    def late(document):
        """One reminder whose day the new campaign doesn't have."""
        document["campaign"]["end_date"] = "2054-11-30"
        document["schedules"][2]["date"] = "2054-11-20"

    store = auth_service.store
    assert upload(browser, changed(late)).status_code == 302
    accepted = confirm(browser, review(browser, end_date=["2055-10-30"]))
    assert accepted.status_code == 302, text(accepted)
    apply(store, accepted)
    users_form(store)
    browser = signed_in()[0]
    named = "Reminder that would be sent on November 19, 2055"
    assert named in suggested(browser)[1]
    with web_login():
        before = text(browser.get(FOUND + "?from=schedules"))
    assert named in before and "First add what Dates and mail schedules" in before
    assert "Not taken over" in before and "are not in the file: 1." in before
    assert f'href="{LIST}"' in before and "Return to Dates and mail schedules" in before
    add_all(store, browser)
    with web_login():
        after = text(browser.get(FOUND))
        assert FOUND in text(browser.get(LIST))
        for wrong in ("?from=/admin/", "?from=content&from=content", "?next=content"):
            assert browser.get(FOUND + wrong).status_code == 400
    assert named in after and "Add yourself what you still need." in after
    assert "already has a report email" not in after
    assert "Return to Pages and emails" in after


@pytest.mark.parametrize("why", ["passed", "refused", "no_invitation"])
def test_the_page_says_why_last_years_are_not_suggested(
    auth_service, browser, monkeypatch, why
):
    """Never a silent gap: the file promised them."""

    def without(document):
        """Last year sent no invitation."""
        if why == "no_invitation":
            document["schedules"] = []

    browser = created(auth_service.store, browser, changed(without))
    if why == "passed":
        monkeypatch.setattr(
            schedule_entry_views.schedule_suggestions, "entries", lambda *_args: []
        )
    if why == "refused":
        monkeypatch.setattr(campaign_setup_mailings, "_read", lambda _sha256: None)
    page = suggested(browser)[1]
    words = {
        "passed": "because the time for the invitation has passed.",
        "refused": "doesn't accept last year's file, so this is the usual",
        "no_invitation": "has no invitation that fits this campaign, so this is",
    }
    assert [key for key, said in words.items() if said in page] == [why]
    assert ("suggested-schedules-form" in page) == (why != "passed")


def test_the_list_stays_open_to_read(auth_service, browser, google):
    """Linked from Pages and emails, for every Administrator, without an action."""
    store = auth_service.store
    # Before the conversion to users, which this helper doesn't know.
    grant_role(store, "other@example.org", "administrator")
    grant_role(store, "staff@example.org", "staff")
    browser = created(store, browser)
    google[0].update(email="other@example.org", sub="synthetic-other")
    other = signed_in()[0]
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    staff = signed_in()[0]
    with web_login():
        for one in (browser, other):
            assert f'href="{FOUND}"' in text(one.get(CONTENT))
            page = one.get(FOUND)
            assert page.status_code == 200 and page["Cache-Control"] == "no-store"
            shown = text(page)
            assert "Please check" in shown and "Our building" in shown
            assert "It holds:" in shown
            for gone in ("campaign-setup-discard", "Use this file", "uploads/"):
                assert gone not in shown
            assert f'href="{CONTENT}"' in shown
        assert staff.get(FOUND).status_code == 403
        # Nothing else about the file is open any more.
        assert browser.get(LOGO).status_code == 409
        assert start_fresh(browser, 1).status_code == 409
        assert upload(browser).status_code == 409
        with held(files.READ_LOCK):
            assert "The file is being read right now." in text(browser.get(FOUND))


def test_the_default_texts_of_a_file(auth_service, browser):
    """What a real file mostly has: texts that nobody changed, and none for a page
    that last year's release didn't have. Both open with this release's words."""

    def usual(document):
        """Two default texts, and one page that the file says nothing about."""
        texts = {row["key"]: row for row in document["texts"]}
        for key in ("page.census", "email.confirmation"):
            blank = {part: texts[key][part] for part in ("key", "kind", "slot")}
            texts[key] = blank | {"removed": False, "default": True}
        del texts["page.thank_you"]
        document["texts"] = [*texts.values()]

    assert upload(browser, changed(usual)).status_code == 302
    reviewed = review(browser)
    assert "3 pages and emails have the default text." in text(reviewed)
    accepted = confirm(browser, reviewed)
    assert accepted.status_code == 302, text(accepted)
    apply(auth_service.store, accepted)
    after = {row["key"]: row for row in made_again().content["texts"]}
    for key in ("page.census", "email.confirmation", "page.thank_you"):
        assert after[key]["default"] and not after[key]["removed"], after[key]


def test_a_fresh_campaign_waits_while_the_file_is_chosen(browser):
    """Also without a script: the two choices are sent with the campaign's form, and
    the page drawn again keeps the one that was made. Start fresh goes on."""
    sent = filled(browser, name="Our stewardship", **DATES, **FAMILIES)
    assert sent["start"] == ["fresh"]
    refused = post(browser, CREATE, sent | {"start": ["file"]})
    assert refused.status_code == 400
    assert "Check last year's file above first" in text(refused)
    again = _Form("settings-form")
    again.feed(refused.content.decode())
    assert again.sent["start"] == ["file"]
    assert post(browser, CREATE, sent).status_code == 200


def test_too_many_texts_are_refused_in_words(browser):
    """One change holds 100 operations; the name and dates are not what is wrong."""

    def many(document):
        """More reminders than anybody writes."""
        texts = document["texts"]
        last = next(row for row in texts if row["key"] == "email.reminder.1")
        count = sum(row["slot"] == "reminder" for row in texts)
        texts += [
            last | {"key": f"email.reminder.{number}", "subject": f"Letter {number}"}
            for number in range(count + 1, 110)
        ]

    assert upload(browser, changed(many)).status_code == 302
    refused = review(browser)
    assert refused.status_code == 400
    assert "too many pages and emails" in text(refused)


def other_file(slug, data=b"%PDF-1.4\nAnother one\n%%EOF\n"):
    """A document of this site under ``slug``, with bytes that last year's hasn't."""
    actor = SimpleNamespace(identity=PortalUser.objects.get().pk)
    return hosted_files.upload(actor, BytesIO(data), name=f"{slug}.pdf", slug=slug)


def test_a_file_of_the_same_name_gets_another_one(auth_service, browser, media):
    """Other bytes stay as they are, and the texts name the new file. The same bytes
    are the file that is there."""
    pictures = {row["key"]: row for row in json.loads(FILE)["pictures"]}
    guide, chart = pictures["file.guide"], pictures["file.map"]
    mine = other_file("guide")
    # An upload encodes a picture again, as the reader does.
    same = other_file("map", base64.b64decode(chart["data"]))
    assert upload(browser).status_code == 302
    accepted = confirm(browser, review(browser))
    assert accepted.status_code == 302, text(accepted)
    assert HostedFile.objects.count() == 3
    mine.refresh_from_db()
    assert mine.slug == "guide" and mine.sha256 != guide["sha256"]
    added = HostedFile.objects.exclude(pk__in=[mine.pk, same.pk]).get()
    assert added.sha256 == guide["sha256"] and added.slug != "guide"
    apply(auth_service.store, accepted)
    (welcome,) = [
        entry
        for entry in made_again().content["texts"]
        if entry["key"] == "page.welcome"
    ]
    assert f"{{{{ file.{added.slug} }}}}" in welcome["html"]
    assert "{{ file.map }}" in welcome["html"]
    assert "{{ file.guide }}" not in welcome["html"] + welcome["text"]


@pytest.mark.parametrize("stage", ["hosted", "request"])
def test_a_refused_request_leaves_nothing(browser, media, monkeypatch, stage):
    """Whatever refuses it, after the logos and images are staged: no campaign, no
    request, no hosted file and no bytes. The kept file stays and can be used again."""
    assert upload(browser).status_code == 302
    reviewed = review(browser, look_logos="last_year")
    assert reviewed.status_code == 200, text(reviewed)

    def refuse(*args, **kwargs):
        """What the database's guards raise."""
        raise DatabaseError("refused")

    with monkeypatch.context() as patched:
        if stage == "hosted":
            # The second of two hosted files.
            real, calls = from_file.add, []

            def second(*args, **kwargs):
                """Store the first and refuse the other."""
                calls.append(args)
                return refuse() if len(calls) == 2 else real(*args, **kwargs)

            patched.setattr(from_file, "add", second)
        else:
            patched.setattr(admin_editing, "record_request", _after(refuse))
        answer = confirm(browser, reviewed)
    assert answer.status_code >= 400
    nothing_left(media)
    assert CampaignSetupUpload.objects.exists()
    # The same review, once nothing refuses it any more.
    assert confirm(browser, reviewed).status_code == 302


def _after(refuse):
    """``record_request``, refused once its row and the hosted files are written."""
    real = admin_editing.record_request

    def recorded(*args, admit, **kwargs):
        """Let ``admit`` do its part, then refuse inside the same transaction."""

        def late(*inner, **named):
            """The hosted files are stored when this refuses."""
            admit(*inner, **named)
            assert HostedFile.objects.exists()
            refuse()

        return real(*args, admit=late, **kwargs)

    return recorded


def test_parishsoft_changed_between_the_page_and_the_review(browser):
    """A Ministry that is gone is refused at its field, never left out in silence."""
    assert upload(browser).status_code == 302
    sent = filled(browser)
    assert sent["ministry_duids"] == ["7", "12"]
    publish(
        parishsoft(
            ministry_types={7: {"id": 7, "name": "Choir"}},
            ministry_type_memberships={},
        )
    )
    answer = post(browser, CREATE, sent)
    assert answer.status_code in (400, 409), text(answer)
    # The page drawn again ticks what ParishSoft still has.
    assert filled(browser)["ministry_duids"] == ["7"]


def test_parishsoft_changed_between_the_review_and_apply(browser, media):
    """The review is out of date, as for a campaign that starts fresh."""
    assert upload(browser).status_code == 302
    reviewed = review(browser)
    publish(
        parishsoft(
            ministry_types={
                7: {"id": 7, "name": "Bell ringers"},
                12: {"id": 12, "name": "Greeters"},
            }
        )
    )
    answer = confirm(browser, reviewed)
    assert answer.status_code in (400, 409), text(answer)
    nothing_left(media)


@pytest.mark.parametrize("when", ["review", "apply"])
def test_another_person_s_file_is_never_used_in_silence(browser, media, when):
    """The version starts again at 1, so the digest counts too."""
    assert upload(browser).status_code == 302
    sent = filled(browser)
    reviewed = post(browser, CREATE, sent)
    assert start_fresh(browser, 1).status_code == 302
    assert upload(browser, changed(lambda one: one.update(campaign_year="2056")))
    assert CampaignSetupUpload.objects.get().version == 1
    answer = (
        post(browser, CREATE, sent) if when == "review" else confirm(browser, reviewed)
    )
    assert answer.status_code == 409, text(answer)
    assert "changed in another tab or session" in text(answer)
    nothing_left(media)


def test_a_form_that_started_fresh_stays_fresh(browser):
    """Somebody else keeps a file meanwhile: the usual texts come, not last year's."""
    sent = filled(browser, name="Our stewardship", **DATES, **FAMILIES)
    assert from_file.VERSION not in sent
    assert upload(browser).status_code == 302
    reviewed = post(browser, CREATE, sent)
    assert reviewed.status_code == 200, text(reviewed)
    assert 'name="from_file"' not in text(reviewed)
    assert confirm(browser, reviewed).status_code == 302
    request = ConfigurationChangeRequest.objects.get()
    assert not [row for row in request.patch if "We began in 1950" in str(row)]
    assert not HostedFile.objects.exists() and not BrandingBundle.objects.exists()


def test_apply_makes_the_change_that_was_reviewed(browser, media):
    """A hosted file that came meanwhile takes a name, so the change is another."""
    assert upload(browser).status_code == 302
    reviewed = review(browser)
    other_file("guide")
    answer = confirm(browser, reviewed)
    assert answer.status_code == 409, text(answer)
    nothing_left(media, files=1)


def test_a_picture_without_a_description_comes_along(auth_service, browser, media):
    """It is listed under Please check, and holds nobody up."""

    def undescribed(document):
        """The welcome text shows its map without words for it."""
        entry = document["texts"][0]
        entry["html"] = '<p>Here:</p><p><img src="{{ file.map }}" alt=""></p>'
        entry["text"] = "Here:"
        document["pictures"] = [
            row for row in document["pictures"] if row["key"] != "file.guide"
        ]

    assert upload(browser, changed(undescribed)).status_code == 302
    accepted = confirm(browser, review(browser))
    assert accepted.status_code == 302, text(accepted)
    apply(auth_service.store, accepted)
    (welcome,) = [
        entry
        for entry in made_again().content["texts"]
        if entry["key"] == "page.welcome"
    ]
    assert "{{ file.map }}" in welcome["html"]


def test_a_busy_site_says_to_open_the_page_again(browser, monkeypatch):
    """While somebody else's file is read there is no form that could start wrong."""
    monkeypatch.setattr(create_views, "PAGE_WAIT", 0.5)
    assert upload(browser).status_code == 302
    with held(files.READ_LOCK):
        page = browser.get(CREATE)
    assert page.status_code == 200
    assert 'id="settings-form"' not in text(page)
    assert "It is being checked right now" in text(page)


def test_last_years_logo_is_drawn_from_the_kept_file(browser):
    """An image of its own that no browser keeps; none without a file."""
    assert browser.get(LOGO).status_code == 404
    assert upload(browser).status_code == 302
    image = browser.get(LOGO)
    assert (image.status_code, image["Content-Type"]) == (200, "image/png")
    assert image["Cache-Control"] == "no-store"
    assert image.content.startswith(b"\x89PNG")


def test_a_module_switched_off_in_the_form(auth_service, browser):
    """What the form says counts, and the whole still passes the site's rules."""
    assert upload(browser).status_code == 302
    off = ("financial", "comparison", "fund", "ministry", "ministries")
    away = {name: None for name in filled(browser) if name.startswith(off)}
    reviewed = review(browser, **away)
    assert reviewed.status_code == 200, text(reviewed)
    accepted = confirm(browser, reviewed)
    assert accepted.status_code == 302, text(accepted)
    apply(auth_service.store, accepted)
    campaign = made_again().content["campaign"]
    assert campaign["modules"] == ["census"]
    assert campaign["ministries"] == [] and campaign["financial"] is None


def test_without_room_for_its_files_the_form_says_so(browser, media, monkeypatch):
    """Before anything is stored, and at once."""
    assert upload(browser).status_code == 302
    monkeypatch.setattr(from_file, "MAX_FILES", 1)
    reviewed = review(browser)
    assert reviewed.status_code == 400
    assert "Hosted files has no room" in text(reviewed)
    nothing_left(media)


def test_pk_admin_creates_it_too(auth_service, browser, monkeypatch, tmp_path):
    """The steps of the automation guide: get the filled in form, post it, apply."""
    assert upload(browser).status_code == 302
    run = generic(auth_service, monkeypatch, tmp_path)
    # The runner's own media folder, private as a site's is.
    (tmp_path / "media").chmod(0o700)
    _, secret, _ = paired(auth_service)
    code, page, _ = run("get", "campaign_create", secret=secret)
    assert code == 0, page
    code, reviewed, said = out(
        run,
        "post",
        "--from",
        run.save(page, "create"),
        "--form",
        "settings-form",
        "look_palette=last_year",
        secret=secret,
    )
    assert code == 0, said
    assert not ConfigurationChangeRequest.objects.exists()
    code, _, said = out(
        run,
        "post",
        "--from",
        run.save(reviewed, "review"),
        "--form",
        "campaign-create-review-apply",
        secret=secret,
    )
    assert code == 0, said
    request = ConfigurationChangeRequest.objects.get()
    (parish,) = [row for row in request.patch if row["section"] == "parish"]
    assert parish["values"] == {"palette": "blue"}
