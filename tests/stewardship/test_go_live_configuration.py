"""A structurally valid incomplete draft is not Production readiness."""

import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts import go_live_configuration, go_live_views
from parishkit.stewardship.accounts.go_live_configuration import configuration_readiness

from .campaign_factory import campaign, financial, schedule
from .configuration_factory import configuration_document
from .content_factory import content
from .policy_factory import address

# An invitation or reminder whose Family code survives only in a comment.
LOST_CODE = "<p>Open {{ family_url }}</p><!-- {{ family_code }} -->"


def configured():
    """A complete synthetic census campaign with one selected invitation revision."""
    document = configuration_document()
    sections = document["sections"]
    owner = campaign()
    template = content(owner["id"], kind="email", slot="initial")
    invitation = schedule(
        owner["id"],
        template_version=template["id"],
        subject=template["values"]["subject"],
    )
    sections.update(
        campaigns=[owner],
        schedules=[invitation],
        content=[template],
        login_rules=[address()],
    )
    sections["integrations"] += [
        {
            "id": str(uuid4()),
            "values": {
                "kind": kind,
                "settings": values,
                "credential_fingerprint": fingerprint,
            },
        }
        for kind, values, fingerprint in (
            ("google_oauth", {"client_id": "example"}, "b" * 64),
            ("google_workspace", {"delegated_email": "test@example.org"}, "c" * 64),
            (
                "email",
                {"sender": "test@example.org", "reply_to": "test@example.org"},
                None,
            ),
        )
    ]
    return document, owner["id"]


def check(document, owner, **catalogs):
    """The test's source catalogs contain no private source payload."""
    return configuration_readiness(
        document, owner, **({"ministries": set(), "funds": set()} | catalogs)
    )


def test_complete_configuration_resolves_selected_family_template():
    document, owner = configured()
    result = check(document, owner)
    assert result.ready and result.admin_recipients
    assert result.family_templates == (document["sections"]["content"][0]["id"],)


def test_a_report_email_needs_no_email_template():
    """A report email (#1786) compiles its own body, so it selects none."""
    from .report_samples import report

    document, owner = configured()
    document["sections"]["schedules"].append(
        {"id": str(uuid4()), "values": report(campaign_id=owner)}
    )
    result = check(document, owner)
    assert result.ready, result.problems


def test_deployment_owned_google_login_need_not_be_duplicated_in_campaign():
    """Real first setup installs provider integrations, not another OAuth setting."""
    document, owner = configured()
    document["sections"]["integrations"] = [
        row
        for row in document["sections"]["integrations"]
        if row["values"]["kind"] != "google_oauth"
    ]
    assert check(document, owner).ready


def test_opaque_template_and_page_ids_remain_blockers_not_empty_content():
    document, owner = configured()
    sections = document["sections"]
    sections["content"] = []
    sections["campaigns"][0]["values"]["content_versions"] = {"welcome": str(uuid4())}
    result = check(document, owner)
    assert result.problems == (
        "page_reference_unavailable",
        "mail_template_unavailable",
    )
    assert not result.family_templates


def test_a_page_in_the_form_without_its_saved_text_is_named(monkeypatch):
    """A draft whose module was switched off and on again before #4191 has such a
    page. Check names it and links Campaign settings, whose next save mends it; while
    going live that page refuses every change, so the line says to stop first."""
    document, owner = configured()
    sections = document["sections"]
    values = sections["campaigns"][0]["values"]
    texts = {
        slot: content(owner, slot=slot)
        for slot in ("additional", "census", "ministry", "member_census", "welcome")
    }
    sections["content"] += texts.values()
    values["content_versions"] = {"welcome": texts["welcome"]["id"]}
    result = check(document, owner)
    # Ministry stewardship is off, and a Member's page needs no name.
    assert result.problems == ("page_text_left_out",)
    assert result.left_out_pages == ("census", "additional")
    preview = SimpleNamespace(
        problems=result.problems, configuration=result, mail_test_changed=False
    )
    (line,) = go_live_views._problems(preview)
    words = (
        "The Family form shows these pages without their saved text: Census, "
        "Additional information. Save Campaign settings to put the texts back, even "
        "if you change nothing there."
    )
    # The save ends the test that counts (#4198).
    assert line["text"] == f"{words} Then send a new test email."
    assert line["links"] == [(reverse("admin:campaign_settings"), "Campaign settings")]
    (line,) = go_live_views._problems(preview, going_live=True)
    assert line["text"].startswith(f"{words} Stop go-live first: ")
    assert line["links"] == []
    # No test counts yet, or no email is scheduled that could be tested.
    preview.problems += ("family_test_mail_required",)
    with monkeypatch.context() as patch:
        patch.setattr(go_live_views, "_family_emails", lambda preview: ())
        assert go_live_views._problems(preview)[0]["text"] == words
    invitations, sections["schedules"] = sections["schedules"], []
    preview.configuration = check(document, owner)
    preview.problems = preview.configuration.problems
    assert preview.problems == ("initial_schedule_required", "page_text_left_out")
    assert go_live_views._problems(preview)[1]["text"] == words
    sections["schedules"] = invitations
    values["content_versions"]["census"] = texts["census"]["id"]
    assert check(document, owner).left_out_pages == ("additional",)
    # Switched off, or without any saved text, the page is as somebody chose.
    values["additional_information"] = False
    assert check(document, owner).ready
    values["additional_information"] = True
    sections["content"].remove(texts["additional"])
    assert check(document, owner).ready


def test_other_campaign_content_cannot_satisfy_an_unresolved_revision():
    document, owner = configured()
    document["sections"]["content"][0]["values"]["campaign_id"] = str(uuid4())
    assert check(document, owner).problems == ("mail_template_unavailable",)


def test_configuration_without_initial_invitation_is_not_ready():
    document, owner = configured()
    document["sections"]["schedules"] = []
    assert check(document, owner).problems == ("initial_schedule_required",)


def test_financial_requires_both_selected_period_funds_and_share_options():
    document, owner = configured()
    values = document["sections"]["campaigns"][0]["values"]
    values.update(modules=["financial"], financial=None)
    assert check(document, owner).problems == ("financial_mapping_incomplete",)
    values.update(
        financial=financial(),
        share_options=[{"id": str(uuid4()), "label": "Check", "free_text": False}],
    )
    assert check(document, owner, funds={1}).problems == (
        "financial_mapping_incomplete",
    )
    assert check(document, owner, funds={1, 2}).ready


def test_missing_ministry_recipient_or_integration_is_explicitly_reported():
    document, owner = configured()
    sections = document["sections"]
    sections["campaigns"][0]["values"].update(modules=["ministry"], ministry_duids=[1])
    sections["login_rules"] = []
    sections["integrations"] = []
    assert check(document, owner).problems == (
        "ministry_mapping_unavailable",
        "integration_configuration_incomplete",
        "admin_recipient_required",
    )


def test_ministry_stewardship_without_a_ministry_blocks_readiness():
    """A draft saved with no Ministry is a problem to fix (#3787), in the
    field's own words, with a link to Campaign settings; a campaign that
    doesn't ask about Ministries needs none."""
    document, owner = configured()
    values = document["sections"]["campaigns"][0]["values"]
    assert values["ministry_duids"] == [] and check(document, owner).ready
    values.update(modules=["census", "ministry"])
    result = check(document, owner)
    assert result.problems == ("ministry_selection_required",)
    ((line),) = go_live_views._problems(result)
    assert line["text"] == "Choose at least one Ministry."
    assert line["links"] == [(reverse("admin:campaign_settings"), "Campaign settings")]
    values.update(ministry_duids=[1])
    assert check(document, owner, ministries={1}).ready


def test_a_vanished_ministry_is_named_and_says_how_to_remove_it(monkeypatch):
    """Check and Confirm Production name the Ministry ParishSoft dropped
    (#4019). While going live Campaign settings refuses every change, so the
    line says to stop first and links no page that would refuse."""
    settings = [(reverse("admin:campaign_settings"), "Campaign settings")]
    gone = ["Choir"]
    monkeypatch.setattr(
        go_live_views,
        "SystemConfiguration",
        SimpleNamespace(
            objects=SimpleNamespace(
                select_related=lambda *names: SimpleNamespace(
                    get=lambda: SimpleNamespace(current_campaign=None)
                )
            )
        ),
    )
    monkeypatch.setattr(
        go_live_views, "missing_ministries", lambda *_: [{"name": n} for n in gone]
    )

    def line(*others, **kwargs):
        """The Ministry problem's words and links, beside ``others``."""
        preview = SimpleNamespace(problems=(*others, "ministry_mapping_unavailable"))
        found = go_live_views._problems(preview, **kwargs)[-1]
        return str(found["text"]), found["links"]

    one = "A campaign Ministry is no longer in ParishSoft: Choir. Remove it in "
    assert line() == (one + "Campaign settings.", settings)
    assert line(going_live=True) == (
        one + "Campaign settings. Stop go-live first: settings are locked while "
        "going live.",
        [],
    )
    gone.append("Ushers")
    assert line()[0] == (
        "Campaign Ministries are no longer in ParishSoft: Choir, Ushers. Remove "
        "them in Campaign settings."
    )
    # Without this campaign's ParishSoft data, no Ministry is called gone.
    text, links = line("full_refresh_required")
    assert text.startswith("This campaign's Ministries can't be checked until")
    assert links == [(reverse("admin:source_refresh"), "Refresh from ParishSoft")]


def test_selected_family_email_that_lost_its_code_blocks_readiness():
    """Sending refuses it, so Go live does too (#838)."""
    document, owner = configured()
    values = document["sections"]["content"][0]["values"]
    values["html"] = "<p>Open {{ family_url }}</p><!-- {{ family_code }} -->"
    assert check(document, owner).problems == ("family_email_unsendable",)


def test_other_re_save_recommended_content_does_not_block_readiness():
    """Content that only sends its cleaned form, or that no schedule sends, is ready."""
    document, owner = configured()
    sections = document["sections"]
    # The selected invitation keeps its code and link; cleaning drops a comment.
    sections["content"][0]["values"]["html"] += "<!-- old note -->"
    # An invitation that lost its code, but that no schedule selects.
    sections["content"].append(
        content(
            owner,
            kind="email",
            slot="initial",
            subject="Unused",
            html="<p>Open {{ family_url }}</p><!-- {{ family_code }} -->",
        )
    )
    assert check(document, owner).ready


# --- Scheduled emails that can't be sent (#3416) ----------------------------


def lost(owner, **values):
    """An invitation or reminder that can't be sent until it is fixed."""
    values = {"kind": "email", "slot": "initial", "subject": "Lost", **values}
    return content(owner, html=LOST_CODE, **values)


def sends(owner, email, **values):
    """A mail schedule that sends ``email``."""
    return schedule(
        owner,
        kind=email["values"]["slot"],
        template_version=email["id"],
        subject=email["values"]["subject"],
        **values,
    )


def test_an_email_several_schedules_send_is_scheduled_once():
    """Two reminders sending one email block going live once, naming it once."""
    document, owner = configured()
    email = lost(owner, slot="reminder")
    document["sections"]["content"].append(email)
    document["sections"]["schedules"] += [
        sends(owner, email, date="2054-10-08"),
        sends(owner, email, date="2054-10-15"),
    ]
    result = check(document, owner)
    assert result.problems == ("family_email_unsendable",)
    assert result.unsendable_emails == (email["id"],)
    assert result.family_templates.count(email["id"]) == 1


def test_an_email_whose_schedule_was_removed_is_not_scheduled():
    """Removing the only schedule that sends it stops it from blocking."""
    document, owner = configured()
    email = lost(owner, slot="reminder")
    document["sections"]["content"].append(email)
    reminder = sends(owner, email, date="2054-10-08")
    document["sections"]["schedules"].append(reminder)
    assert check(document, owner).unsendable_emails == (email["id"],)
    document["sections"]["schedules"].remove(reminder)
    result = check(document, owner)
    assert result.ready and result.unsendable_emails == ()


def test_an_email_whose_date_has_passed_is_still_scheduled():
    """A send that went out in Testing doesn't count once live, so the email
    still blocks: the rule reads what is saved, never the clock or a send."""
    document, owner = configured()
    email = lost(owner, slot="reminder")
    document["sections"]["content"].append(email)
    document["sections"]["schedules"].append(sends(owner, email, date="2020-01-01"))
    assert check(document, owner).unsendable_emails == (email["id"],)


def test_another_campaigns_schedule_does_not_make_an_email_scheduled():
    """Only this campaign's schedules count."""
    document, owner = configured()
    email = lost(owner, slot="reminder")
    document["sections"]["content"].append(email)
    document["sections"]["schedules"].append(sends(str(uuid4()), email))
    result = check(document, owner)
    assert result.ready and result.unsendable_emails == ()


@pytest.mark.parametrize(
    "field, other", [("subject", "Another subject"), ("slot", "initial")]
)
def test_an_email_its_schedule_does_not_match_is_not_scheduled(field, other):
    """A schedule sends an email only when its mail type and subject are the
    email's own; one that doesn't match has no email to send, which blocks."""
    document, owner = configured()
    email = lost(owner, slot="reminder")
    reminder = sends(owner, email, date="2054-10-08")
    document["sections"]["content"].append(email)
    document["sections"]["schedules"].append(reminder)
    assert check(document, owner).unsendable_emails == (email["id"],)
    email["values"][field] = other
    result = check(document, owner)
    assert email["id"] not in result.family_templates
    assert result.unsendable_emails == ()
    assert result.problems == ("mail_template_unavailable",)


def test_a_page_a_schedule_names_is_not_a_scheduled_email():
    """Only an email can be sent, whatever revision a schedule names."""
    revision = {"kind": "page", "slot": "reminder", "subject": "Lost"}
    row = {"template_version": "one", "kind": "reminder", "subject": "Lost"}
    rule = go_live_configuration.scheduled_family_emails
    assert rule([row], {"one": revision}) == ()
    assert rule([row], {"one": revision | {"kind": "email"}}) == ("one",)


def earlier_rule(document, owner):
    """The scheduled emails that blocked going live before #3416, as the
    readiness check then worked them out, kept here to compare with."""
    content = {
        row["id"]: row["values"]
        for row in document["sections"]["content"]
        if row["values"]["campaign_id"] == owner
    }
    return sorted(
        {
            row["values"]["template_version"]
            for row in document["sections"]["schedules"]
            if row["values"]["campaign_id"] == owner
            and row["values"]["kind"] in {"initial", "reminder"}
            and (email := content.get(row["values"]["template_version"]))
            and (email["kind"], email["slot"], email["subject"])
            == ("email", row["values"]["kind"], row["values"]["subject"])
            and "{{ family_code }} -->" in email["html"]
        }
    )


@pytest.mark.parametrize("second_invitation", [False, True])
@pytest.mark.parametrize("reminders", [0, 1, 2])
@pytest.mark.parametrize("broken_reminder", [False, True])
@pytest.mark.parametrize("broken_invitation", [False, True])
def test_what_blocks_going_live_is_unchanged(
    broken_invitation, broken_reminder, reminders, second_invitation
):
    """Every mix of broken, whole, scheduled and unscheduled emails blocks
    exactly when it did before the page split its list (#3416)."""
    document, owner = configured()
    sections = document["sections"]
    if broken_invitation:
        sections["content"][0]["values"]["html"] = LOST_CODE
    reminder = lost(owner, slot="reminder", subject="Reminder")
    if not broken_reminder:
        reminder["values"]["html"] = sections["content"][0]["values"]["html"].replace(
            LOST_CODE, "<p>{{ family_code }} {{ family_url }}</p>"
        )
    sections["content"].append(reminder)
    sections["schedules"] += [
        sends(owner, reminder, date=f"2054-10-{8 + week}") for week in range(reminders)
    ]
    if second_invitation:
        # A broken draft no schedule sends never blocks.
        sections["content"].append(lost(owner))
    expected = earlier_rule(document, owner)
    result = check(document, owner)
    assert sorted(result.unsendable_emails) == expected
    assert result.problems == (("family_email_unsendable",) if expected else ())
    assert result.ready is (not expected)


def test_the_conditions_that_can_block_going_live_are_unchanged():
    """The readiness code can name exactly these problems (#3416): a new or
    missing one is a change to what blocks going live, never to the page."""
    accounts = Path(go_live_configuration.__file__).parent

    def named(name):
        """The problem codes a readiness module can add, in its own words."""
        source = (accounts / name).read_text(encoding="utf-8")
        return set(re.findall(r'problems\.append\(\s*"(\w+)"\s*\)', source))

    assert named("go_live_configuration.py") == {
        "initial_schedule_required",
        "page_reference_unavailable",
        "page_text_left_out",
        "mail_template_unavailable",
        "ministry_selection_required",
        "ministry_mapping_unavailable",
        "financial_mapping_incomplete",
        "integration_configuration_incomplete",
        "admin_recipient_required",
        "family_email_unsendable",
    }
    # Beside these, Check adds the source's own reason and each
    # integration's "…_check_required" (go_live_inputs).
    assert named("go_live_inputs.py") == {
        "testing_delivery_unresolved",
        "testing_export_removal",
        "production_delivery_unresolved",
        "family_population_unavailable",
        "cleanup_already_started",
        "campaign_work_held",
        "testing_mail_paused",
        "other_campaign_live",
        "configuration_pending",
        "family_test_mail_required",
        "family_test_mail_pending",
        "campaign_closed",
    }
