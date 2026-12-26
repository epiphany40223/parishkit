"""The first campaign from last year's starting file (#527), on PostgreSQL.

The most valuable test is the round trip: the writer's full example is read by a new,
empty site, which creates its campaign from it, and that site's own starting file is
the same again. The others hold that a creation is all or nothing, that it takes the
file which the person saw, and that a start without the file is as before.

A form is posted as the page drew it (``filled``), so what the page fills in counts.
"""

import base64
import json
from dataclasses import replace
from html.parser import HTMLParser
from io import BytesIO
from types import SimpleNamespace

import pytest
from django.db import DatabaseError

from parishkit.stewardship.accounts import admin_editing, families_choice, hosted_files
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
from parishkit.stewardship.campaigns.models import Campaign

from ..campaign_setup_example import SAMPLE
from ..source_samples import source
from .admin_cli_helpers.generic import generic, out
from .auth_builders import signed_in
from .automation_builders import paired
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


def test_a_campaign_is_the_same_on_the_new_site(auth_service, browser, media):
    """The round trip: write, read, create, and write again.

    The web login does all of it, in one configuration request that holds the parish's
    look, the campaign, every text and every picture.
    """
    with web_login():
        assert upload(browser).status_code == 302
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

    before, after = json.loads(FILE), made_again()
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
    pictures = {row["key"]: row for row in old["pictures"]}
    assert {one.key for one in after.pictures} == pictures.keys()
    for one in after.pictures:
        wanted = pictures[one.key]
        assert (one.name, one.kind) == (wanted["name"], wanted["kind"])
        assert (one.row.width, one.row.height) == (wanted["width"], wanted["height"])
        assert setup_file.read_picture(one) is not None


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
