"""The Go live page's Check step: its pure state and step bar (#1585)."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts import go_live_check
from parishkit.stewardship.accounts.go_live_check import Progress

TEMPLATES = Path(go_live_check.__file__).parent / "templates/stewardship"


@pytest.mark.parametrize(
    "problems, target, verified, state",
    [
        ((), "closed", True, "closed"),
        (("campaign_closed",), "closed", None, "closed"),
        (("full_refresh_required",), "active", True, "not_ready"),
        ((), "scheduled", None, "unchecked"),
        ((), "scheduled", False, "unchecked"),
        ((), "active", True, "passed"),
    ],
)
def test_readiness_state_needs_no_problem_and_a_kept_passing_check(
    problems, target, verified, state
):
    """Only a passing check for these exact inputs offers Start go-live."""
    assert go_live_check.check_state(problems, target, verified) == state


def test_bar_before_start_names_why_later_steps_wait():
    """Four steps, Check current and not done, each later one unavailable."""
    bar = go_live_check.bar("passed")
    assert [str(step.label) for step in bar.steps] == [
        "Check",
        "Prepare",
        "Confirm Production",
        "Activation",
    ]
    assert bar.current.key == "check" and bar.current.url == reverse("admin:go_live")
    assert bar.completed == 0 and bar.total == 4 and str(bar.next.label) == "Prepare"
    for step in bar.steps[1:]:
        assert step.url is None and step.state == "blocked"
        assert str(step.status) == (
            "Not available yet: Start go-live on the Check step first."
        )


@pytest.mark.parametrize("state", ["cleanup_running", "cleanup_complete"])
def test_bar_once_started_opens_the_step_in_progress(state):
    """Check is completed and Prepare opens the Prepare step (#1585 slice 3)."""
    row = SimpleNamespace(pk=UUID(int=7), state=state)
    stage = Progress("started", row)
    assert stage.in_progress_url == reverse("admin:go_live_prepare")
    bar = go_live_check.bar("started")
    assert bar.completed == 1 and bar.steps[0].state == "done"
    assert bar.steps[1].url == stage.in_progress_url
    assert str(bar.steps[1].status) == "In progress"
    assert bar.steps[2].url is None and bar.steps[2].state == "blocked"
    assert str(bar.steps[3].status) == "Not available yet: Confirm Production first."
    assert Progress("idle").in_progress_url is None


def test_bar_on_prepare_opens_confirm_production_once_the_links_are_ready():
    """Prepare is the current step; ready links complete it and open Confirm."""
    waiting = go_live_check.bar("started", current="prepare")
    assert waiting.current.key == "prepare" and waiting.current.number == 2
    assert str(waiting.next.label) == "Confirm Production"
    assert waiting.completed == 1 and waiting.step("confirm").url is None
    ready = go_live_check.bar("started", current="prepare", prepared=True)
    assert ready.completed == 2 and ready.step("prepare").state == "done"
    assert ready.step("confirm").url == "/admin/campaign/go-live/confirmation/"
    # On Confirm Production itself: Activation is next and still waits.
    confirm = go_live_check.bar("started", current="confirm", prepared=True)
    assert confirm.current.number == 3 and str(confirm.next.label) == "Activation"
    assert confirm.step("activate").state == "blocked"
    # Not started: Prepare is current but unavailable, with Check's reason.
    idle = go_live_check.bar("idle", current="prepare")
    assert idle.current.state == "blocked" and idle.current.url is None
    assert str(idle.current.status) == (
        "Not available yet: Start go-live on the Check step first."
    )


@pytest.mark.parametrize("current", ["prepare", "confirm"])
def test_bar_once_production_is_confirmed_completes_three_steps(current):
    """Prepare and Confirm Production after the confirmation: Check, Prepare
    and Confirm Production completed, Activation in progress and linked; no
    step says to start go-live first."""
    shown = SimpleNamespace(state="confirmed", started=False)
    bar = go_live_check.bar(go_live_check.bar_state(shown), current=current)
    assert bar.completed == 3 and bar.total == 4
    assert [step.state for step in bar.steps] == ["done", "done", "done", "todo"]
    assert bar.step("check").url is None
    assert bar.step("activate").url == reverse("admin:production_progress")
    assert str(bar.step("activate").status) == "In progress"
    assert all("Start go-live" not in str(step.status) for step in bar.steps)
    stopped = SimpleNamespace(state="stopped", started=False)
    assert go_live_check.bar_state(stopped) == "idle"


def test_retry_control_is_the_same_on_every_read_of_one_failure():
    """Unchanged between polls, so the live region is not replaced each time.

    A timestamped control would differ on every read and keep the Check
    step's watcher from ever reaching its give-up limit; another task
    version (a retry that failed again) is a different control.
    """
    actor = SimpleNamespace(identity=UUID(int=1))
    row = SimpleNamespace(pk=UUID(int=2))
    preparation = SimpleNamespace(pk=UUID(int=3))
    task = SimpleNamespace(pk=UUID(int=4), version=5)
    first = go_live_check.retry_control(actor, row, preparation, task)
    assert first == go_live_check.retry_control(actor, row, preparation, task)
    again = SimpleNamespace(pk=task.pk, version=6)
    assert first != go_live_check.retry_control(actor, row, preparation, again)


def test_kept_check_is_out_of_date_once_anything_it_checked_changes(monkeypatch):
    """Another campaign, Administrator, inputs or public address: not checked."""
    from parishkit.stewardship.accounts import go_live_commands
    from parishkit.stewardship.deployment import DeploymentProfile

    monkeypatch.setattr(
        go_live_commands,
        "configured_origin",
        lambda: ("https://example.org", DeploymentProfile("test")),
    )
    request = SimpleNamespace(session={})
    inputs = SimpleNamespace(digest="d1")
    assert go_live_check.kept_check(request, "c", "a", inputs) is None
    go_live_check.remember_check(
        request, "c", "a", inputs, True, "https://example.org", "test"
    )
    assert go_live_check.kept_check(request, "c", "a", inputs) is True
    assert go_live_check.kept_check(request, "c", "b", inputs) is None
    assert go_live_check.kept_check(request, "x", "a", inputs) is None
    assert (
        go_live_check.kept_check(request, "c", "a", SimpleNamespace(digest="d2"))
        is None
    )
    go_live_check.remember_check(
        request, "c", "a", inputs, False, "https://example.org", "test"
    )
    assert go_live_check.kept_check(request, "c", "a", inputs) is False
    go_live_check.remember_check(
        request, "c", "a", inputs, True, "https://old.example.org", "test"
    )
    assert go_live_check.kept_check(request, "c", "a", inputs) is None


def test_the_missing_test_says_how_to_send_it(monkeypatch):
    """Check's line for a missing test says to choose a real Family and where its
    email goes (#4168), and each email's link is "Test “…”" (#3226)."""
    from parishkit.stewardship.accounts import go_live_views

    revision = UUID(int=3227)
    monkeypatch.setattr(
        go_live_views,
        "_family_emails",
        lambda preview: [(revision, "Your 2027 stewardship response")],
    )
    preview = SimpleNamespace(
        problems=("family_test_mail_required",), mail_test_changed=False
    )
    (line,) = go_live_views._problems(preview)
    text = str(line["text"])
    assert text.startswith("Send yourself a test email of an invitation or")
    assert "choose a real Family" in text and "never to the Family" in text
    assert "sample" not in text
    # Shown only while none counts, so it is true of both ways back to Testing.
    assert "One sent before Stop go-live or Cancel go-live no longer counts." in text
    assert line["links"] == [
        (
            reverse("admin:campaign_mail", args=[revision]),
            "Test “Your 2027 stewardship response”",
        )
    ]
    # One that counted until something changed says so (#4020).
    preview.mail_test_changed = True
    (changed,) = go_live_views._problems(preview)
    assert str(changed["text"]) == (
        "People or settings changed, or go-live was stopped, since the test email: "
        "send one again, last of all."
    )
    assert changed["links"] == line["links"]


def test_an_ended_hold_names_the_buttons_own_words():
    """The refusal names the Prepare step's button as it reads (#3741)."""
    from pathlib import Path

    from parishkit.stewardship.accounts import go_live_views

    button = "Refresh and check again"
    assert button in str(go_live_views.PROBLEMS["go_live_hold_ended"])
    prepare = Path(go_live_views.__file__).parent / (
        "templates/stewardship/go-live-prepare.html"
    )
    assert f'{{% translate "{button}" %}}{{% endbutton %}}' in prepare.read_text()


def family_email_links(monkeypatch, *emails):
    """Go live's link names for ``emails`` (``(slot, subject)``, in writing
    order), all of them sent by schedules, in the emails' order."""
    from parishkit.stewardship.accounts import go_live_views

    owner = str(UUID(int=1))
    records = [
        {
            "id": str(UUID(int=number)),
            "values": {
                "campaign_id": owner,
                "kind": "email",
                "slot": slot,
                "subject": subject,
            },
        }
        for number, (slot, subject) in enumerate(emails, 2)
    ]
    parish = {"values": {"name": "Sample Parish", "website": "", "phone": ""}}
    dates = {"start_date": "2054-10-01", "end_date": "2054-10-31"}
    version = SimpleNamespace(
        pk=UUID(int=99),
        canonical_document={
            "sections": {
                "content": records,
                "parish": [parish],
                "campaigns": [{"id": owner, "values": dates}],
            }
        },
    )
    monkeypatch.setattr(go_live_views, "_applied_version", lambda: version)
    # Writing order is the list's order here (email_order reads history).
    monkeypatch.setattr(
        go_live_views, "creation_order", lambda version, campaign, emails: emails
    )
    monkeypatch.setattr(
        go_live_views,
        "sample_render",
        lambda content, **_: {
            "subject": content["subject"].replace("{{ campaign_year }}", "2055")
        },
    )
    templates = tuple(row["id"] for row in reversed(records))
    preview = SimpleNamespace(configuration=SimpleNamespace(family_templates=templates))
    names = dict(go_live_views._family_emails(preview))
    assert len(set(map(str, names.values()))) == len(emails)
    return [str(names[row["id"]]) for row in records]


def test_family_email_links_tell_same_subjects_apart(monkeypatch):
    """Two selected emails with one subject: the later's link reads "(copy 2)",
    as Pages and emails names it (#3421), never two identical links."""
    assert family_email_links(
        monkeypatch, ("reminder", "Same"), ("reminder", "Same")
    ) == ["Same", "Same (copy 2)"]


def test_family_email_links_are_numbered_as_they_read(monkeypatch):
    """Two templates that fill in alike are still two links (#3421)."""
    assert family_email_links(
        monkeypatch,
        ("reminder", "Respond {{ campaign_year }}"),
        ("reminder", "Respond 2055"),
    ) == ["Respond 2055", "Respond 2055 (copy 2)"]


def test_family_email_links_name_the_type_of_an_invitation_alike(monkeypatch):
    """An invitation and a reminder keep the numbers Pages and emails gives
    them, each type its own, so two that still read alike say their type."""
    assert family_email_links(
        monkeypatch,
        ("initial", "Same"),
        ("reminder", "Same"),
        ("reminder", "Same"),
    ) == ["Same — Initial invitation", "Same — Reminder", "Same (copy 2)"]


def item(number, blocked):
    """One row of ``resave_recommended``."""
    return {
        "id": number and str(UUID(int=number)),
        "label": "Reminder" if number else "Family welcome",
        "subject": f"Email {number}" if number else None,
        "url": f"/edit/{number}/",
        "blocked": blocked,
    }


def test_resave_groups_take_scheduled_from_the_readiness_check():
    """Each row is in one group, in order, and only the IDs the readiness
    check blocks on are scheduled (#3416)."""
    page, whole = item(None, False), item(3, False)
    blocking, draft = item(1, True), item(2, True)
    groups = go_live_check.resave_groups(
        (page, blocking, draft, whole), (blocking["id"],)
    )
    assert groups.scheduled == (blocking,)
    assert groups.unscheduled == (draft,)
    assert groups.recommended == (page, whole)
    assert groups and not go_live_check.resave_groups((), ())


def drawn(
    state,
    verified=None,
    resave=(),
    unsendable=(),
    target="active",
    code_emails=0,
    refresh=None,
    invitation=None,
):
    """The Check step as the template draws it, with readiness counts of 0."""
    from collections import defaultdict

    from django.template.loader import render_to_string

    from parishkit.stewardship.campaigns.domain import Percentage

    counts = defaultdict(int)
    return render_to_string(
        "stewardship/go-live-check.html",
        {
            "state": state,
            "stage": Progress("idle"),
            "wizard": go_live_check.bar(state),
            "problems": [{"text": "Fix it.", "links": []}]
            if state == "not_ready"
            else [],
            "preview": {
                "target_state": target,
                "digests": counts,
                "cleanup": {
                    "submissions": 0,
                    "families": 0,
                    "messages": 0,
                    "unresolved": 0,
                    "inventory": {"total": 0},
                },
            },
            "resave": go_live_check.resave_groups(resave, unsendable),
            "campaign": {
                "active_configuration": {"starts_at": datetime(2054, 10, 1, tzinfo=UTC)}
            },
            "counts": counts,
            "email_eligibility": Percentage(0, 0),
            "no_email": Percentage(0, 0),
            "origin_verified": verified,
            "warnings": {"refresh": refresh, "backup_at": None, "debug": False},
            "code_emails": code_emails,
            "invitation_at": invitation,
            "admin_chrome": {"testing_recipient": "test@example.org"}
            | dict.fromkeys(
                ("server_now", "idle_deadline", "absolute_deadline"),
                datetime(2054, 9, 1, tzinfo=UTC),
            ),
        },
    )


def code_email_notice(body):
    """The Check step's notice about test emails with real sign-in codes
    (#3234), None without one, as pk-admin reads it too."""
    from parishkit.automation.extract import extract
    from parishkit.stewardship.admin_automation import MARKUP

    if "data-go-live-code-emails" not in body:
        return None
    document = extract(body, markup=MARKUP, resolve_link=lambda url: {"href": url})
    (notice,) = [row for row in document["notices"] if "sign-in code" in row["text"]]
    assert notice["level"] == "info"
    # A long address wraps instead of widening a phone's page.
    assert '<span class="contact-email">test@example.org</span>' in body
    return notice["text"]


def test_no_notice_when_no_email_carried_a_real_code():
    """Nothing to delete, so nothing is said (#3234)."""
    body = drawn("passed", verified=True)
    assert code_email_notice(body) is None and "sign-in code" not in body


def test_one_email_with_a_real_code_is_said_in_the_singular():
    """One email, its code and the inbox to delete it from (#3234)."""
    assert code_email_notice(drawn("unchecked", code_emails=1)) == (
        "1 test email with a real Family's sign-in code was sent to "
        "test@example.org. The code keeps working after you go live, so delete "
        "that email from that inbox if you haven't yet."
    )


def test_several_emails_with_real_codes_are_counted_and_block_nothing():
    """The plural, and everything is still ready with Start go-live offered
    (#3234)."""
    body = drawn("passed", verified=True, code_emails=1200)
    assert code_email_notice(body) == (
        "1,200 test emails with real Families' sign-in codes were sent to "
        "test@example.org. The codes keep working after you go live, so delete "
        "those emails from that inbox if you haven't yet."
    )
    assert "Everything is ready." in body
    assert 'data-review-open="go-live-start-review"' in body


def test_a_refused_refresh_is_a_warning_beside_the_backup_line():
    """It links the tile that settles it and blocks nothing: everything else
    is still ready, with Start go-live offered (#4432)."""
    from parishkit.stewardship.accounts.go_live_views import REFUSED_REFRESHES

    assert "data-go-live-refused-refresh" not in drawn("passed", verified=True)
    for words in REFUSED_REFRESHES.values():
        body = drawn("passed", verified=True, refresh=words)
        lines = body.split('<ul class="go-live-warnings">')[1].split("</ul>")[0]
        line, backup = lines.split("</li>")[:2]
        assert str(words) in line.replace("&#x27;", "'")
        # True too once the cause is settled, until a full refresh is accepted.
        assert "stop at its own refresh too, unless this is settled." in line
        assert "Settle it, then refresh from ParishSoft." in line
        assert 'href="/admin/system/health/#health-source"' in line
        assert "No backup has completed yet." in backup
        assert "Everything is ready." in body
        assert 'data-review-open="go-live-start-review"' in body
    assert "Everything else is ready." in drawn("unchecked", refresh="Refused.")


def test_check_opens_without_the_refresh_warning_when_it_cannot_be_read(
    monkeypatch, caplog
):
    """A failed read is logged by its class alone and never closes Check."""
    from parishkit.stewardship.accounts import go_live_views

    class Broken:
        """A configuration that cannot be read."""

        @property
        def objects(self):
            """Every read fails."""
            raise RuntimeError("PRIVATE")

    monkeypatch.setattr(go_live_views, "SystemConfiguration", Broken())
    with caplog.at_level("WARNING", logger="parishkit.stewardship"):
        assert go_live_views._refused_refresh() is None
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert "PRIVATE" not in caplog.text


UNSCHEDULED = "Not scheduled: fix before you use them"


def test_the_page_lists_a_scheduled_email_only_as_something_to_fix():
    """A blocked scheduled email and a blocked draft are under headings of
    their own; with only the draft the step says everything is ready."""
    blocking, draft = item(1, True), item(2, True)
    body = drawn("not_ready", resave=(blocking, draft), unsendable=(blocking["id"],))
    scheduled, unscheduled = body.split('data-resave-group="unscheduled"')
    assert body.count('data-resave-group="scheduled"') == 1
    assert "Scheduled emails that can" in scheduled and "/edit/1/" in scheduled
    assert UNSCHEDULED in unscheduled and "/edit/2/" in unscheduled
    assert "/edit/2/" not in scheduled and "/edit/1/" not in unscheduled
    ready = drawn("passed", verified=True, resave=(draft,))
    assert "Everything is ready." in ready and UNSCHEDULED in ready
    assert 'data-resave-group="scheduled"' not in ready
    assert "don't stop you from going live" in ready.replace("&#x27;", "'")


def test_a_draft_that_only_needs_saving_is_not_said_to_be_sent():
    """The part that also holds old drafts never says Families get them
    (#3416): it says that being listed sends nothing."""
    body = drawn("passed", verified=True, resave=(item(3, False),))
    part = body.split('data-resave-group="recommended"')[1].split("</div>")[0]
    part = part.replace("&#x27;", "'")
    assert "An email isn't sent just because it is listed here" in part
    assert "cleaned whenever it is shown or sent" in part
    assert "Families get" not in part


@pytest.mark.parametrize("blocked, icon", [(True, "warning"), (False, "info")])
def test_a_state_has_one_icon_wherever_it_is_drawn(blocked, icon):
    """The lists' badge and the editor's notice draw the same icon and tone
    for each state (UI-R-022, #3416)."""
    from django.template.loader import render_to_string

    badge = render_to_string("stewardship/resave-state.html", {"blocked": blocked})
    assert f'class="badge badge-{icon}"' in badge and f"#i-{icon}" in badge
    editor = (TEMPLATES / "content-settings.html").read_text(encoding="utf-8")
    notice = editor.split("{% if stale is not None %}")[1].split("data-resave-notice")
    classes, rest = notice[0], notice[1].split("</svg>")[0]
    tones = "{% if stale.blocked %}notice-warning{% else %}notice-info{% endif %}"
    icons = "{% if stale.blocked %}i-warning{% else %}i-info{% endif %}"
    assert tones in classes and icons in rest


@pytest.mark.parametrize(
    "verified, outcome, tone, icon",
    [(True, "passed", "success", "ok"), (False, "failed", "danger", "error")],
)
def test_the_address_checks_result_stands_above_the_actions(
    verified, outcome, tone, icon
):
    """The result has its own icon, before the action row, and the outcome
    not shown is an invisible copy that keeps its room (UI-R-011)."""
    body = drawn("passed" if verified else "unchecked", verified=verified)
    before, after = body.split("data-go-live-actions")[:2]
    assert f'data-go-live-check-result="{outcome}"' in before
    assert "go-live-check-result" not in after
    result = before.split(f'data-go-live-check-result="{outcome}"')[1]
    (shown,) = [
        part.split("</div>")[0]
        for part in result.split('<div class="notice ')[1:]
        if "reserve-ghost" not in part.split(">")[0]
    ]
    assert shown.startswith(f'notice-{tone}"') and f"#i-{icon}" in shown
    assert result.count('reserve-ghost" aria-hidden="true"') == 1


@pytest.mark.parametrize("target", ["active", "scheduled"])
def test_an_invitation_still_ahead_is_said_once_after_what_going_live_does(target):
    """On the opening day "about 0 Family emails are sent" alone reads as if the
    invitation were lost (#4455); once its time has passed the count says it."""
    due = datetime(2054, 10, 1, 13, tzinfo=UTC)
    body = drawn("unchecked", target=target, invitation=due)
    words = "The invitation to Families is planned for"
    assert body.count(words) == 1 and "Mail is paused" not in body
    impact, ends = (body.index(f"{mark}>") for mark in ("-impact", "-ends-testing"))
    assert impact < body.index(words) < ends
    assert words not in drawn("unchecked", target=target)


def test_only_a_start_at_once_ends_testing_with_the_irreversible_caution():
    """A campaign that waits for its start can still go back (UI-R-024)."""
    caution = "data-irreversible-caution"
    now = drawn("unchecked").split('id="go-live-state"')[1].split("</section>")[0]
    assert caution in now and "Going live ends Testing for good" in now
    later = drawn("unchecked", target="scheduled")
    later = later.split('id="go-live-state"')[1].split("</section>")[0]
    assert caution not in later and "brings Testing back" in later
