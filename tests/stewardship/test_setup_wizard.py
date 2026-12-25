"""The one ordered wizard page list drives stepper state and Back/Continue links."""

from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.setup_policy import SetupState
from parishkit.stewardship.accounts.setup_wizard import PAGES, build

from .setup_samples import VALUES, draft


def states(wizard):
    """Map each shown step key to its rendered state."""
    return {step.key: step.state for step in wizard.steps}


def test_every_page_has_a_unique_key_and_resolvable_url():
    """Templates and redirects can rely on each key naming exactly one page."""
    assert len({page.key for page in PAGES}) == len(PAGES)
    assert all(page.url.startswith("/admin/setup") for page in PAGES)
    assert PAGES[0].url == "/admin/setup/parish"


def test_each_test_follows_its_own_input_step_and_finish_is_last():
    """Test email follows Google Workspace connection and Test Slack the one
    Slack step (#1578); ParishSoft connection and Check parish data are the
    last data-entry pages, then the optional Off-site backups step (#2200),
    then Finish setup.

    Each test is one step after the page that fixes it, and a failed parish
    data check is one step after the page that fixes its key (#1353,
    #2201). No Review page comes before Finish setup (#2145), which checks
    the tests itself (#1476).
    """
    assert [page.key for page in PAGES] == [
        "parish",
        "mail",
        "testing",
        "google_workspace",
        "mail_test",
        "slack",
        "slack_test",
        "branding",
        "access",
        "parishsoft",
        "source",
        "backup",
        "finish",
    ]


@pytest.mark.parametrize("state", [SetupState.FROZEN, SetupState.EXPIRED])
def test_no_stepper_outside_editable_or_loading_attempts(state):
    """Frozen and ended attempts have their own progress pages."""
    assert build(None) is None
    assert build(draft(state=state)) is None


def test_prerequisites_block_later_pages_until_saved():
    """Pages needing the parish data or mail settings are not linked yet."""
    wizard = build(draft(), "parish")
    shown = states(wizard)
    assert "slack_test" not in shown
    # Setup collects no campaign (#142).
    assert not {"campaign", "content", "shares", "schedules"} & shown.keys()
    for key in ("source", "google_workspace", "finish"):
        assert shown[key] == "blocked", key
        assert wizard.step(key).url is None
        assert wizard.step(key).fix_url.startswith("/admin/setup")
    assert shown["parish"] == "todo"
    assert wizard.step("parish").url is not None
    # Later steps wait for the first unfinished one instead of being skipped to.
    assert shown["parishsoft"] == "locked" and shown["mail"] == "locked"
    assert wizard.step("mail").url is None
    assert wizard.step("mail").fix_url == "/admin/setup/parish"
    assert wizard.step("source").fix_url == "/admin/setup/parish"
    assert wizard.previous is None
    assert wizard.next.key == "mail"
    assert wizard.step("parish").current
    assert wizard.completed == 0 and wizard.total == len(wizard.steps)


def test_done_state_next_and_previous_follow_saved_choices():
    """Enabling Slack adds Test Slack; the Slack step is done only with a bot
    token current for its channel (#1578)."""
    sections = VALUES | {
        "slack": {"enabled": True, "channel_id": "CEXAMPLE"},
        "branding": {"bundle_id": str(uuid4())},
    }
    credentials = {"parishsoft": True, "google_workspace": True, "slack": False}
    wizard = build(
        draft(sections, checked=True),
        "slack",
        credentials=credentials,
        tests=frozenset({"mail_test"}),
    )
    shown = states(wizard)
    assert shown["slack"] == "todo"  # its staged token is stale
    for key in ("parishsoft", "mail", "testing", "google_workspace", "parish"):
        assert shown[key] == "done", key
    assert shown["mail_test"] == "done"
    assert shown["source"] == "done" and shown["branding"] == "done"
    # The Slack step is the first unfinished one: completed steps after it
    # stay open; Test Slack needs its token, Finish setup waits.
    assert wizard.step("source").url is not None
    assert shown["slack_test"] == "blocked" and shown["finish"] == "blocked"
    assert wizard.step("slack_test").fix_url == "/admin/setup/slack"
    assert wizard.previous.key == "mail_test"
    assert wizard.next.key == "slack_test"
    assert wizard.resume.key == "slack"
    ordered = [step.key for step in wizard.steps]
    assert ordered.index("access") < ordered.index("parishsoft")
    assert ordered.index("parishsoft") + 1 == ordered.index("source")
    assert ordered[ordered.index("source") :] == ["source", "backup", "finish"]
    # With a current token the step is done and its save opens Test Slack.
    keyed = build(
        draft(sections, checked=True),
        "slack",
        credentials=credentials | {"slack": True},
        tests=frozenset({"mail_test"}),
    )
    assert states(keyed)["slack"] == "done"
    assert states(keyed)["slack_test"] == "todo"
    assert keyed.onward.key == "slack_test"
    # Back from Parish logos is the test before it.
    assert build(draft(sections), "branding").previous.key == "slack_test"


# The optional Off-site backups step saved off (#2200).
BACKUP_OFF = {"enabled": False, "folder_link": "", "acknowledged": False}


def final(current, *, tests=frozenset(), backup=True):
    """The stepper of a draft whose data-entry steps and check are all done.

    ``backup`` is whether the optional Off-site backups step is saved (off).
    """
    sections = VALUES | {"branding": {"bundle_id": str(uuid4())}}
    if backup:
        sections |= {"backup": BACKUP_OFF}
    completed = draft(sections, checked=True)
    return build(
        completed,
        current,
        credentials={"parishsoft": True, "google_workspace": True},
        tests=tests,
    )


def test_the_email_test_opens_without_the_later_steps_or_the_check():
    """Test email needs only Outgoing email settings, Testing recipient and
    Google Workspace connection (#1578): it opens before Parish logos,
    Administrative access, ParishSoft connection and the check; Finish setup
    waits for it."""
    sections = {key: VALUES[key] for key in ("parish", "mail", "testing")}
    wizard = build(
        draft(sections), "google_workspace", credentials={"google_workspace": True}
    )
    shown = states(wizard)
    assert shown["mail_test"] == "todo"
    assert wizard.step("mail_test").url == "/admin/setup/mail-test"
    assert shown["finish"] == "blocked"
    # Saving the key opens Test email; Back from it is the key step.
    assert wizard.next.key == "mail_test" and wizard.onward.key == "mail_test"
    assert wizard.resume.key == "mail_test"
    on_test = build(
        draft(sections),
        "mail_test",
        credentials={"google_workspace": True},
        tests=frozenset({"mail_test"}),
    )
    assert states(on_test)["mail_test"] == "done"
    assert on_test.previous.key == "google_workspace" and on_test.next.key == "slack"
    # Without its key it is blocked, and the key step fixes it.
    keyless = build(draft(sections), "testing")
    assert states(keyless)["mail_test"] == "blocked"
    assert keyless.step("mail_test").fix_url == (
        "/admin/setup/credentials/google_workspace"
    )
    # After the check comes Off-site backups (optional), then Finish setup:
    # its Back is the backups step (#2200).
    assert final("finish", tests=frozenset({"mail_test"})).previous.key == "backup"


def test_finish_follows_the_check_and_opens_only_after_the_tests():
    """Finish setup opens once the tests are accepted, after the check and the
    optional Off-site backups step (no Review page, #2145), and is never done
    before setup finishes."""
    tests = frozenset({"mail_test"})
    wizard = final("source", tests=tests)
    shown = states(wizard)
    assert shown["mail_test"] == "done"
    assert shown["finish"] == "todo" and wizard.step("finish").url is not None
    assert wizard.resume.key == "finish"
    assert wizard.next.key == "backup" and wizard.onward.key == "finish"
    on_finish = final("finish", tests=tests)
    assert on_finish.previous.key == "backup" and on_finish.next is None
    # Without an accepted test, Finish setup is blocked and the test fixes it.
    untested = final("finish")
    assert states(untested)["finish"] == "blocked"
    assert untested.step("finish").fix_url == "/admin/setup/mail-test"


@pytest.mark.parametrize("slack", [False, True])
def test_a_later_save_keeps_the_tests_and_opens_finish(slack):
    """A test stays accepted while its own inputs are current (#1578), so a
    later save of another step opens Finish setup, never a test."""
    sections = VALUES | {
        "branding": {"bundle_id": str(uuid4())},
        "slack": {"enabled": slack, "channel_id": "C0123456789" if slack else ""},
        "backup": BACKUP_OFF,
    }
    credentials = {"parishsoft": True, "google_workspace": True, "slack": True}
    tests = frozenset({"mail_test", "slack_test"} if slack else {"mail_test"})
    saved = draft(sections, checked=True)
    saved.status.version = 4
    wizard = build(saved, "access", credentials=credentials, tests=tests)
    shown = states(wizard)
    assert shown["mail_test"] == "done"
    if slack:
        assert shown["slack_test"] == "done"
    assert shown["finish"] == "todo"
    # Rule 8: the save opens the next step not done yet, Finish setup.
    assert wizard.next.key == "parishsoft"
    assert wizard.onward.key == "finish"


def test_a_changed_mail_setting_opens_the_stale_key_then_the_email_test():
    """A changed mail setting makes the staged Google Workspace key stale, and
    with it the email test: saving it opens the key step, and saving that
    opens Test email, never Finish setup (#1476, #1578)."""
    sections = VALUES | {"branding": {"bundle_id": str(uuid4())}}
    stale = build(
        draft(sections, checked=True),
        "mail",
        credentials={"parishsoft": True, "google_workspace": False},
    )
    assert states(stale)["mail_test"] == "blocked"
    assert stale.next.key == "testing" and stale.onward.key == "google_workspace"
    keyed = build(
        draft(sections, checked=True),
        "google_workspace",
        credentials={"parishsoft": True, "google_workspace": True},
    )
    assert states(keyed)["mail_test"] == "todo"
    assert keyed.next.key == "mail_test" and keyed.onward.key == "mail_test"


@pytest.mark.parametrize("current", ["access", "branding", "parishsoft", "source"])
def test_onward_opens_the_step_needing_work_when_the_next_one_is_blocked(current):
    """With the Google Workspace key stale, saving a completed later step must
    not open the blocked Test email: it opens the stale key step instead."""
    sections = VALUES | {"branding": {"bundle_id": str(uuid4())}}
    wizard = build(
        draft(sections, checked=True),
        current,
        credentials={"parishsoft": True, "google_workspace": False},
    )
    assert wizard.step("mail_test").state == "blocked"
    assert wizard.step("mail_test").url is None
    assert wizard.onward.key == "google_workspace"
    assert wizard.onward.url is not None


def test_onward_is_the_next_step_when_every_later_one_is_done():
    """Rule 8: with nothing later left to do, a save opens the next step."""
    tests = frozenset({"mail_test"})
    wizard = final("source", tests=tests)
    later = [step for step in wizard.steps if step.number > wizard.current.number]
    assert all(step.state == "done" for step in later[:-1])
    # Finish setup is never done, so it is the step a save there opens.
    assert wizard.onward.key == "finish"
    first_pass = build(draft({}), "parish")
    assert first_pass.onward.key == first_pass.next.key == "mail"


def test_a_failed_check_leaves_the_check_to_do_and_every_page_open():
    """A failed or stale parish data check is not done (#2201)."""
    # Parish logos and Administrative access come before the check (#1389).
    sections = {
        key: VALUES[key] for key in ("parish", "mail", "testing", "slack", "access")
    } | {"branding": {"bundle_id": str(uuid4())}}
    wizard = build(
        draft(sections),
        "source",
        credentials={"parishsoft": True, "google_workspace": True},
        tests=frozenset({"mail_test"}),
    )
    shown = states(wizard)
    assert shown["source"] == "todo"
    assert wizard.step("source").url == "/admin/setup/source"
    assert shown["parishsoft"] == "done"
    assert wizard.step("parishsoft").url == "/admin/setup/credentials/parishsoft"
    # The earlier pages stay links, and the email test needs no check (#1578).
    for key in ("parish", "mail", "testing", "google_workspace", "slack"):
        assert wizard.step(key).url is not None, key
    assert wizard.step("mail_test").url == "/admin/setup/mail-test"
    # An attempt whose email test is not sent yet is sent to Test email first.
    untested = build(
        draft(sections),
        "source",
        credentials={"parishsoft": True, "google_workspace": True},
    )
    assert untested.resume.key == "mail_test"
    assert untested.step("source").state == "locked"


def test_stepper_marks_current_step_with_text_not_color_alone():
    """The ordered list names each state in text and links only open pages."""
    from django.template.loader import render_to_string

    wizard = build(draft({"mail": VALUES["mail"]}), "testing")
    html = render_to_string("stewardship/setup-wizard.html", {"wizard": wizard})
    # Once in the step bar and once in each copy of the list (#1402): the
    # disclosure for narrow screens and the open copy for wide ones (#1404).
    assert html.count('aria-current="step"') == 3
    assert '<div class="setup-stepper-wide" role="group"' in html
    assert '<ol class="setup-steps">' in html
    assert "Current step" in html and "Completed" in html
    assert "Not available yet" in html
    assert 'href="/admin/setup/source"' not in html  # blocked: shown as text
    # Compact summary: the current step by number and name, and the count.
    assert "Step 3 of 12:" in html and "<strong>Testing recipient</strong>" in html
    assert "1 of 12 steps completed" in html
    # On a narrow screen the full list is collapsed by default (and stays as
    # the reader left it across an in-place swap, #519); the step bar is a
    # list of links.
    details = (
        '<details class="disclosure setup-stepper-list" id="setup-stepper-list"'
        " data-keep-open"
    )
    assert details + ">" in html
    assert '<ol class="setup-track" aria-label="Setup steps">' in html
    assert html.count('class="setup-track-') == len(wizard.steps)
    assert (
        "aria-hidden" not in html.split('<ol class="setup-track"')[1].split("</ol>")[0]
    )
    opened = render_to_string(
        "stewardship/setup-wizard.html", {"wizard": wizard, "stepper_open": True}
    )
    assert details + " open>" in opened
    buttons = render_to_string(
        "stewardship/setup-navigation.html",
        {"wizard": wizard, "submit": "Save and continue"},
    )
    assert 'href="/admin/setup/mail"' in buttons and "Back" in buttons
    save = (
        '<button type="submit" data-nav-slot="next" class="btn btn-primary">'
        "Save and continue</button>"
    )
    assert save in buttons


def upcoming(sections, current, **options):
    """The key of the step ``current``'s page names after "Next:"."""
    found = build(draft(sections, **options.pop("draft", {})), current, **options)
    return found.upcoming and found.upcoming.key


def test_upcoming_is_the_step_after_this_one_is_done():
    """Wizard rules 1 and 3 (#3806): "Next:" and "Continue to …" name where
    the page leads once its own step is done, never the step itself."""
    assert upcoming({}, "parish") == "mail"
    public = {key: VALUES[key] for key in ("parish", "mail")}
    # Saving this step is what opens the next one.
    assert upcoming(public, "testing") == "google_workspace"
    keyed = {"credentials": {"google_workspace": True}}
    public |= {"testing": VALUES["testing"]}
    assert upcoming(public, "google_workspace") == "mail_test"
    assert upcoming(public, "mail_test", **keyed) == "slack"
    # Slack left off leads past Test Slack, which then doesn't apply.
    tested = keyed | {"tests": frozenset({"mail_test"})}
    assert upcoming(public, "slack", **tested) == "branding"
    assert upcoming(public | {"slack": SLACK_ON}, "slack", **tested) == "slack_test"
    # A finished step names the next one not done, not a finished one.
    assert final("parish").upcoming.key == "mail_test"
    assert final("source", tests=frozenset({"mail_test"})).upcoming.key == "finish"


def test_upcoming_is_the_step_needing_work_while_this_one_cannot_open():
    """A step that cannot open leads to the first one that needs work, and
    the last step and the overview lead nowhere."""
    assert upcoming({}, "google_workspace") == "parish"
    assert final("finish").upcoming.key == "mail_test"
    assert final("finish", tests=frozenset({"mail_test"})).upcoming is None
    assert build(draft({})).upcoming is None


@pytest.mark.parametrize(
    "current", [page.key for page in PAGES if page.key != "finish"]
)
def test_upcoming_is_what_a_save_opens(current):
    """What the page promises on a first visit, every earlier step done, is
    where ``continue_after`` goes: ``onward`` once this step is done too."""
    at = [page.key for page in PAGES].index(current)
    slack = SLACK_ON if current == "slack_test" else VALUES["slack"]
    every = VALUES | {"slack": slack, "branding": {}, "backup": {}}

    def stepper(count):
        """The page's stepper with the first ``count`` steps done."""
        done = {page.key for page in PAGES[:count]}
        return build(
            draft(
                {key: value for key, value in every.items() if key in done},
                checked="source" in done,
            ),
            current,
            credentials=dict.fromkeys(done, True),
            tests=frozenset(done),
        )

    before, after = stepper(at), stepper(at + 1)
    assert (before.current.state, after.current.state) == ("todo", "done")
    assert before.upcoming == after.onward


def test_the_summary_says_whats_next_and_offers_leave_setup():
    """In the Campaign setup stepper's places (rules 1 and 11). Home is
    closed until setup finishes, so Leave setup opens the overview, which
    draws neither itself."""
    from django.template.loader import render_to_string

    def summary(current):
        """The summary line as ``current``'s page draws it."""
        wizard = build(draft({"mail": VALUES["mail"]}), current)
        html = render_to_string("stewardship/setup-wizard.html", {"wizard": wizard})
        return html.split('class="setup-stepper-summary"')[1].split("</div>")[0]

    step = summary("testing")
    assert "<span data-setup-step-next>Next: Google Workspace connection</span>" in step
    assert '<a href="/admin/setup" data-setup-leave>Leave setup</a>' in step
    overview = summary(None)
    assert "Next:" not in overview and "Leave setup" not in overview


def saving_button(form, step="testing", **context):
    """The step page's submit button for ``form``, its words in order as
    ``(label, shown)``."""
    import re

    from django.template.loader import render_to_string

    html = render_to_string(
        "stewardship/setup-step.html",
        {"form": form, "step": step, "wizard": final(step)} | context,
    )
    (button,) = re.findall(r'<button [^>]*data-nav-slot="next".*?</button>', html, re.S)
    return [
        (text, " hidden" not in tag)
        for tag, text in re.findall(r"<span([^>]*)>([^<]+)</span>", button)
    ]


def test_a_steps_primary_starts_on_the_label_its_form_needs():
    """Rule 3 (#3806): Continue to the next step as drawn, Save and continue
    when a refused save drew the typed values again."""
    from parishkit.stewardship.accounts.setup_forms import FORMS

    fresh = FORMS["testing"](initial=VALUES["testing"])
    keep, save = "Continue to Test email", "Save and continue"
    assert saving_button(fresh) == [(keep, True), (save, False)]
    refused = FORMS["testing"]({"testing_recipient": "nobody"})
    assert saving_button(refused) == [(keep, False), (save, True)]


@pytest.mark.parametrize("ticked", [False, True])
@pytest.mark.parametrize(
    "step,skip",
    [
        ("backup", "Continue without off-site backups for now"),
        ("slack", "Continue without Slack for now"),
    ],
)
def test_an_optional_step_offers_its_skip_while_its_box_is_unticked(step, skip, ticked):
    """Rule 9: the box chooses between the skip and the pair of rule 3's
    labels, whose own switch stays inside it."""
    from parishkit.stewardship.accounts.setup_forms import STEP_FORMS

    form = STEP_FORMS[step](initial={"enabled": ticked})
    assert saving_button(form, step) == [
        ("Continue to Test email", True),
        ("Save and continue", False),
        (skip, not ticked),
    ]


def test_a_blocked_page_continues_where_its_summary_says():
    """Check parish data opened by address once the ParishSoft key needs
    entering again: its Continue agrees with "Next:", though the step after
    it is done (#3806)."""
    from django.template.loader import render_to_string

    wizard = build(
        draft(VALUES | {"branding": {}, "backup": {}}),
        "source",
        credentials={"google_workspace": True},
        tests=frozenset({"mail_test"}),
    )
    assert wizard.current.state == "blocked" and wizard.next.state == "done"
    row = render_to_string("stewardship/setup-navigation.html", {"wizard": wizard})
    assert 'href="/admin/setup/credentials/parishsoft">' in row
    assert "Continue to ParishSoft connection</a>" in row


def track_segments(html):
    """The step bar's ``<a ...>`` opening tags, in order."""
    import re

    track = html.split('<ol class="setup-track"')[1].split("</ol>")[0]
    return re.findall(r"<a [^>]*>", track)


def test_step_bar_links_each_open_step_and_explains_the_others():
    """Open steps are links; a blocked one is focusable, disabled and says why."""
    from django.template.loader import render_to_string

    wizard = build(draft({"mail": VALUES["mail"]}), "testing")
    html = render_to_string("stewardship/setup-wizard.html", {"wizard": wizard})
    segments = track_segments(html)
    assert len(segments) == len(wizard.steps) == 12
    for step, segment in zip(wizard.steps, segments, strict=True):
        if step.url:
            assert f'href="{step.url}"' in segment, step.key
            assert "aria-disabled" not in segment and "tabindex" not in segment
        else:
            assert "href=" not in segment, step.key
            assert 'role="link" aria-disabled="true" tabindex="0"' in segment
            assert "data-step-unavailable" in segment
            assert "Not available yet: " in segment
        assert ('aria-current="step"' in segment) is step.current
    # Parish profile is the first unfinished required step, so this page,
    # reached out of order, is listed but not linked, as in the list.
    assert [step.key for step in wizard.steps if step.url] == ["parish", "mail"]
    # The tooltip and the accessible name say the same; the current step
    # says so, and Back/Next are untouched (the bar saves nothing).
    current = segments[2]
    assert 'data-tip="Step 3 of 12: Testing recipient. Current step. ' in current
    assert (
        '<span class="setup-sr-only">Step 3 of 12: Testing recipient. Current step.'
        in html
    )
    assert 'data-tip="Step 2 of 12: Outgoing email settings. Completed"' in html
    assert " title=" not in html.split('<ol class="setup-track"')[1].split("</ol>")[0]


def test_step_bar_tooltips_anchor_by_third_as_the_family_bar_does():
    """First third starts, middle third centres, last third ends (#1402)."""
    from parishkit.stewardship.accounts.templatetags.stewardship import (
        step_tip_side,
    )

    assert [step_tip_side(number, 12) for number in range(1, 13)] == (
        ["start"] * 4 + ["middle"] * 4 + ["end"] * 4
    )
    assert [step_tip_side(number, 7) for number in range(1, 8)] == (
        ["start"] * 3 + ["middle"] * 2 + ["end"] * 2
    )


def test_both_admin_steppers_draw_the_shared_bar_and_list():
    """The setup wizard and Campaign setup share stepper-steps.html (#1402)."""
    from pathlib import Path

    import parishkit.stewardship.accounts as accounts

    folder = Path(accounts.__file__).parent / "templates" / "stewardship"
    for name in ("setup-wizard.html", "campaign-stepper.html"):
        text = (folder / name).read_text(encoding="utf-8")
        assert "{% include 'stewardship/stepper-steps.html'" in text, name
        assert "setup-track" not in text and "setup-steps" not in text, name


def test_every_setup_template_compiles():
    """Template syntax errors surface without PostgreSQL-backed view tests."""
    from pathlib import Path

    from django.template.loader import get_template

    import parishkit.stewardship.accounts as accounts

    folder = Path(accounts.__file__).parent / "templates" / "stewardship"
    names = sorted(path.name for path in folder.glob("setup*.html"))
    assert "setup-source.html" in names and "setup-unavailable.html" in names
    for name in names:
        get_template(f"stewardship/{name}")


def test_setup_limits_follow_the_admin_session_and_are_not_listed():
    """Setup idles out with the Admin session; wizard pages no longer list limits."""
    from datetime import timedelta
    from pathlib import Path

    import parishkit.stewardship.accounts as accounts
    from parishkit.stewardship.accounts.session_policy import ADMIN_ABSOLUTE, ADMIN_IDLE
    from parishkit.stewardship.accounts.setup_policy import IDLE_LIMIT, SOURCE_WATCHDOG

    assert timedelta(minutes=60) == IDLE_LIMIT == ADMIN_IDLE
    assert timedelta(hours=12) == ADMIN_ABSOLUTE
    assert timedelta(hours=2) == SOURCE_WATCHDOG
    folder = Path(accounts.__file__).parent / "templates" / "stewardship"
    for path in folder.glob("setup*.html"):
        text = path.read_text()
        assert "12 hours" not in text and "30 minutes" not in text, path.name


SLACK_ON = {"enabled": True, "channel_id": "C0123456789"}


@pytest.mark.parametrize(
    ("credentials", "checked"),
    [
        # Slack's token is stale (the step itself then needs it), the
        # parish data is checked.
        ({"parishsoft": True, "google_workspace": True, "slack": False}, True),
        # The Google Workspace key, an earlier step, is stale.
        ({"parishsoft": True, "google_workspace": False, "slack": True}, True),
        # No check yet, and the ParishSoft key is missing.
        ({"google_workspace": True, "slack": True}, False),
        # The check failed.
        ({"parishsoft": True, "google_workspace": True, "slack": True}, False),
    ],
)
def test_the_slack_step_is_linked_from_every_step_once_saved(credentials, checked):
    """Slack notifications (optional) has no prerequisite, so once saved it is
    a link from every step whatever else is stale or not done (#1499): that
    is where Slack is turned off. A later ordering change must not lock it."""
    sections = VALUES | {"branding": {"bundle_id": str(uuid4())}, "slack": SLACK_ON}
    saved = draft(sections, checked=checked)
    for page in PAGES:
        wizard = build(saved, page.key, credentials=credentials)
        step = wizard.step("slack")
        # Done once saved with a current token (#1578); either way a link.
        expected = "todo" if credentials.get("slack") is False else "done"
        assert step.state == expected, page.key
        assert step.url == "/admin/setup/slack", page.key


def test_an_unsaved_slack_step_asks_for_a_choice():
    """Slack is optional but its step must be saved, so until then its status
    asks for the choice; a saved step whose token went stale still reads Not
    done yet, and one saved off is Completed (#3778)."""
    before = {key: VALUES[key] for key in ("parish", "mail", "testing")}
    keys = {"google_workspace": True}

    def slack(sections, **credentials):
        """The Slack step's state and status words."""
        step = build(
            draft(sections), credentials=keys | credentials, tests={"mail_test"}
        ).step("slack")
        return step.state, str(step.status)

    assert slack(before) == ("todo", "Choose whether to use Slack")
    assert slack(before | {"slack": SLACK_ON}, slack=False) == ("todo", "Not done yet")
    assert slack(before | {"slack": VALUES["slack"]}) == ("done", "Completed")


def test_turning_slack_off_drops_its_test_and_finish_needs_no_slack_test():
    """With Slack off Test Slack is gone; the email test stays accepted, since
    turning Slack off changes none of its inputs (#1578), so the save opens
    Finish setup, which needs no Slack test (#1499)."""
    sections = VALUES | {"branding": {"bundle_id": str(uuid4())}}
    credentials = {"parishsoft": True, "google_workspace": True}
    off = draft(sections, checked=True)
    off.status.version = 4
    wizard = build(off, "slack", credentials=credentials)
    assert "slack_test" not in states(wizard)
    assert states(wizard)["slack"] == "done"
    # Without an accepted email test, Finish setup is blocked: the save
    # opens the test.
    assert wizard.onward.key == "mail_test"
    # Every other step done: the save opens Finish setup, open without a
    # Slack test (or, while it is not saved, Off-site backups, #2200).
    tested = build(off, "slack", credentials=credentials, tests={"mail_test"})
    assert tested.onward.key == "backup"
    assert states(tested)["finish"] == "todo"
    off.sections = sections | {"backup": BACKUP_OFF}
    tested = build(off, "slack", credentials=credentials, tests={"mail_test"})
    assert tested.onward.key == "finish"


def test_off_site_backups_is_optional_last_and_never_holds_finish_back():
    """Off-site backups (optional) comes just before Finish setup (#2200,
    Administrator 2026-10-26). Unsaved it reads Optional and Finish setup
    opens without it; saving Check parish data opens it, and saving it opens
    Finish setup. Its Back is Check parish data."""
    tests = frozenset({"mail_test"})
    unsaved = final("source", tests=tests, backup=False)
    step = unsaved.step("backup")
    assert step.state == "todo" and step.status == "Optional"
    assert step.url == "/admin/setup/backup"
    assert states(unsaved)["finish"] == "todo"
    assert unsaved.resume.key == "finish"
    assert unsaved.onward.key == "backup"
    on_backup = final("backup", tests=tests, backup=False)
    assert on_backup.previous.key == "source" and on_backup.next.key == "finish"
    assert on_backup.onward.key == "finish"
    saved = final("backup", tests=tests)
    assert saved.step("backup").state == "done"
    assert saved.onward.key == "finish"


def test_off_site_backups_waits_for_the_required_steps_before_it():
    """By the ordering rule the optional step opens only once every required
    step before it is done, and a save never detours to it while one still
    needs work: it opens the step needing work instead (#2200)."""
    sections = VALUES | {"branding": {"bundle_id": str(uuid4())}}
    # The parish data is not checked yet: Off-site backups waits for it.
    wizard = build(
        draft(sections),
        "parishsoft",
        credentials={"parishsoft": True, "google_workspace": True},
        tests=frozenset({"mail_test"}),
    )
    assert states(wizard)["backup"] == "locked"
    assert wizard.step("backup").url is None
    assert wizard.onward.key == "source"
    # Every later step but the optional one done, and the email test still
    # to do: the save opens the test, not the locked backups step.
    untested = build(
        draft(sections, checked=True),
        "access",
        credentials={"parishsoft": True, "google_workspace": True},
    )
    assert states(untested)["backup"] == "locked"
    assert untested.onward.key == "mail_test"


def test_back_passes_over_the_optional_step_while_it_cannot_open():
    """Finish setup's Back is Off-site backups once it can open, and Check
    parish data while it cannot (#2200): a Back link never disappears."""
    assert final("finish", tests=frozenset({"mail_test"})).previous.key == "backup"
    untested = final("finish", backup=False)
    assert states(untested)["backup"] == "locked"
    assert untested.previous.key == "source"
    assert untested.previous.url is not None


def test_a_steps_page_draws_the_campaign_wizards_discard_question():
    """Back, the step links and Leave setup ask in the dialog the
    campaign wizard uses (Wizards rule 6, #3782). The overview, which is no
    step and saves no typing, draws none."""
    from django.template.loader import render_to_string

    def page(current):
        """The stepper as ``current``'s page draws it."""
        wizard = build(draft({"mail": VALUES["mail"]}), current)
        return render_to_string("stewardship/setup-wizard.html", {"wizard": wizard})

    question = render_to_string("stewardship/step-discard.html")
    assert "Discard your changes and go back?" in question
    assert question.strip() in page("testing")
    assert "<dialog" not in page(None)


def test_a_blocked_credential_steps_link_is_one_of_the_ways_out():
    """Go to that step drops a pasted key like Back does, so the page script
    names its line's id among the links that ask (#3782)."""
    from pathlib import Path

    import parishkit.stewardship.accounts as accounts

    folder = Path(accounts.__file__).parent
    script = (folder / "static/stewardship/ui-v1.js").read_text(encoding="utf-8")
    template = (folder / "templates/stewardship/setup-credential.html").read_text(
        encoding="utf-8"
    )
    assert '"#credential-prerequisite a[href]")' in script
    assert template.count('id="credential-prerequisite"') == 2
    assert template.count('<a href="{{ prerequisite.1 }}">') == 2


def test_each_saving_step_form_is_marked_for_the_discard_question():
    """The forms whose typing a step saves are marked, and one that a refused
    save drew again says so: its drawn values were typed, not saved."""
    from django.template.loader import render_to_string

    from parishkit.stewardship.accounts.setup_forms import FORMS

    def form_tag(form):
        """The Testing recipient step's form, opening tag only."""
        html = render_to_string(
            "stewardship/setup-step.html",
            {"form": form, "step": "testing", "step_label": "Testing recipient"},
        )
        return html.split('name="version"')[0].rsplit("<form ", 1)[1].split(">")[0]

    fresh = form_tag(FORMS["testing"](initial=VALUES["testing"]))
    assert "data-setup-save " in fresh
    refused = form_tag(FORMS["testing"]({"testing_recipient": "nobody"}))
    assert 'data-setup-save="refused"' in refused
