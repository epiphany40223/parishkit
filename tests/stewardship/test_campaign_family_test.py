"""Pure chosen-Family test rules: bounded input, closed bindings, task routing."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core import signing

from parishkit.stewardship.accounts import campaign_family_test as intake
from parishkit.stewardship.jobs import family_mail_test_tasks as tasks
from parishkit.stewardship.storage import StaleRecordError


def test_family_duids_are_bounded_distinct_and_exact():
    """Grouped digits are accepted; names, duplicates and long lists are not."""
    assert intake.parse_family_duids("1\n2,345 \n 7") == (1, 2345, 7)
    assert intake.parse_family_duids("") == ()
    for value in ("1 1", " ".join(str(n) for n in range(1, 12)), "Smith", None, "0"):
        with pytest.raises(ValueError):
            intake.parse_family_duids(value)


def binding(**changes):
    """A complete signed review with every key the confirmation must repeat."""
    values = {
        "actor": str(uuid4()),
        "key": str(uuid4()),
        "campaign": str(uuid4()),
        "template": str(uuid4()),
        "digest": "abc:1",
        "epoch": str(uuid4()),
        "recipient": "test@example.org",
        "families": ["1", "2"],
    }
    return signing.dumps(values | changes, salt=intake.SALT)


@pytest.mark.parametrize(
    "token",
    [
        None,
        "x" * 4097,
        binding(families=[]),
        binding(families=[1]),
        binding(extra="field"),
        signing.dumps({"actor": "a"}, salt=intake.SALT),
        signing.dumps("private", salt=intake.SALT),
        binding() + "changed",
    ],
    # Signed tokens embed random UUIDs and a timestamp; fixed ids keep test
    # collection identical between the host and the image (test_compose).
    ids=[
        "missing",
        "oversized",
        "no-families",
        "integer-family",
        "extra-field",
        "missing-keys",
        "not-a-mapping",
        "bad-signature",
    ],
)
def test_malformed_or_forged_preview_never_reaches_the_database(token):
    """Shape and signature are checked before any session or campaign read."""
    with pytest.raises((ValueError, signing.BadSignature)):
        intake._binding(token)


def test_expired_preview_is_rejected(monkeypatch):
    """A reviewed list is good for fifteen minutes, then must be reviewed again."""
    token = binding()
    assert intake._binding(token)["families"] == ["1", "2"]
    now = signing.time.time()
    monkeypatch.setattr(signing.time, "time", lambda: now + 901)
    # Expiry is now the plain, recoverable "out of date" refusal (a 409).
    with pytest.raises(StaleRecordError, match="out of date"):
        intake._binding(token)


def test_confirm_takes_the_signed_review_and_refuses_an_acknowledgement():
    """Send needs no acknowledgement checkbox (#3227), and refuses one.

    Confirm posts only the signed review; the retired ``acknowledge`` field
    is now an unexpected field, refused before any value is read.
    """
    from django.test import RequestFactory

    from parishkit.stewardship.accounts import campaign_family_test_views as views
    from parishkit.stewardship.web.refusals import UserFacingError

    confirm = {"action": "confirm", "preview": binding()}
    assert views._action(RequestFactory().post("/", confirm)) == "confirm"
    assert views.FamilyTestConfirmForm(confirm).is_valid()
    assert list(views.FamilyTestConfirmForm.base_fields) == ["preview"]
    stray = RequestFactory().post("/", confirm | {"acknowledge": "on"})
    with pytest.raises(UserFacingError) as raised:
        views._action(stray)
    assert raised.value.reason == "unexpected_fields"


def test_sql_recovery_budget_mirrors_the_python_attempt_budget():
    """Lowering either budget without the other must fail here, not in production."""
    from pathlib import Path

    from parishkit.stewardship.jobs import family_mail_delivery_tasks as delivery

    text = (
        Path(delivery.__file__).parents[1] / "schema" / "family_dispatch.sql"
    ).read_text()
    assert f"t.attempt>={delivery.MAX_ATTEMPTS} AND own.purpose='family_test'" in text
    assert text.count("t.attempt>=") == 1
    # A report email test's recovery cancel (#2036, frozen file 0173).
    test = (
        Path(delivery.__file__).parents[1]
        / "schema"
        / "migrations"
        / "0173_report_email_test.sql"
    ).read_text()
    assert f"(task.attempt>={delivery.MAX_ATTEMPTS} AND" in test
    assert test.count("task.attempt>=") == 1


def test_form_reports_bad_duid_lists_as_field_errors():
    """The page re-renders with the typed list and a message, not a generic error."""
    from parishkit.stewardship.accounts.campaign_family_test_views import FamilyTestForm

    valid = FamilyTestForm({"families": "1\n2,345"})
    assert valid.is_valid() and valid.cleaned_data["families"] == (1, 2345)
    for value in ("1 1", "Smith", " ".join(str(n) for n in range(1, 12))):
        form = FamilyTestForm({"families": value})
        assert not form.is_valid() and form.errors["families"]
        assert form["families"].value() == value


def test_scheduler_cannot_execute_and_worker_needs_every_dependency():
    """Only the general worker, with its keyrings and origin, may prepare a test."""
    with pytest.raises(TypeError):
        tasks.family_test_handler(general=object(), public=object())
    handler = tasks.family_test_handler(scheduler=True)
    with pytest.raises(PermissionError):
        handler.execute(object())


@pytest.mark.parametrize(
    "state,scope_live,attempt,expected",
    [
        ("prepared", True, 1, "recovery_complete"),
        ("cancelled", True, 1, "recovery_cancel"),
        ("queued", False, 1, "recovery_cancel"),
        ("queued", True, 1, "recovery_retry"),
        ("queued", True, 5, "recovery_fail"),
    ],
)
def test_recovery_follows_the_ticket_not_the_exception(
    monkeypatch, state, scope_live, attempt, expected
):
    """Abandoned work completes only from a committed receipt, never a resend."""
    ticket = SimpleNamespace(state=state)
    monkeypatch.setattr(tasks, "owned_test", lambda status: ticket)
    monkeypatch.setattr(tasks, "_attempts", lambda status: status.attempt)
    monkeypatch.setattr(
        tasks,
        "disposition",
        lambda row, source_check=False: {
            "prepared": "complete",
            "cancelled": "safe_cancel",
        }.get(row.state, None if scope_live else "safe_cancel"),
    )
    plan = tasks.recover_test(SimpleNamespace(state="abandoned", attempt=attempt))
    assert plan.action == expected
    with pytest.raises(PermissionError):
        tasks.recover_test(SimpleNamespace(state="running", attempt=1))


@pytest.mark.parametrize(
    "action,terminal,expected",
    [
        ("complete", "complete", True),
        ("complete", None, False),
        ("safe_cancel", "safe_cancel", True),
        ("safe_cancel", "complete", False),
        ("claim", None, True),
        ("effect", "complete", True),
        ("retryable_failure", None, True),
        ("progress", "complete", True),
        ("explicit_retry", None, False),
        ("lease_expired", None, True),
    ],
)
def test_admission_requires_matching_terminal_evidence(
    monkeypatch, action, terminal, expected
):
    """Completion and cancellation need their exact proof; ordinary steps do not."""
    monkeypatch.setattr(tasks, "owned_test", lambda status: SimpleNamespace())
    monkeypatch.setattr(
        tasks, "disposition", lambda ticket, source_check=False: terminal
    )
    assert tasks.admit_test(action, SimpleNamespace(state="running")) is expected


def test_held_ticket_is_skipped_at_claim_but_deferred_during_execution(monkeypatch):
    """A temporary gate denies claiming quietly and surfaces as a hold mid-effect."""

    def held(ticket, source_check=False):
        raise tasks.FamilyTestHeld("synthetic gate")

    monkeypatch.setattr(tasks, "owned_test", lambda status: SimpleNamespace())
    monkeypatch.setattr(tasks, "disposition", held)
    status = SimpleNamespace(state="running")
    assert tasks.admit_test("claim", status) is False
    assert tasks.admit_test("hint", status) is False
    with pytest.raises(tasks.FamilyTestHeld):
        tasks.admit_test("effect", status)
    with pytest.raises(tasks.FamilyTestHeld):
        tasks.admit_test("safe_cancel", status)
    assert tasks.recover_test(SimpleNamespace(state="abandoned", attempt=1)) is None


def test_family_name_is_shown_but_not_part_of_the_review_binding():
    """A renamed Family is the same Family: its name never invalidates a review."""
    named = intake.FamilyChoice(1, None, "unknown", name="Squyres, Tracy and Jeff")
    assert named.name == "Squyres, Tracy and Jeff"
    assert intake.FamilyChoice(1, None, "unknown").name == ""
    assert intake._family_names(None, (1,)) == {}


def test_renaming_a_family_does_not_change_the_review_binding():
    """Two reviews that differ only in the shown Family names bind identically."""
    context = {
        "campaign": SimpleNamespace(pk=uuid4(), readiness_revision=3),
        "template": SimpleNamespace(record_id=uuid4()),
        "configuration": SimpleNamespace(digest="abc"),
        "request_key": uuid4(),
        "actor_id": uuid4(),
        "epoch_id": None,
        "in_progress": 0,
        "testing_recipient": "test@example.org",
    }
    before, after = (
        intake.FamilyTestPreview(
            families=(intake.FamilyChoice(1, None, "eligible", name=name),),
            **context,
        )
        for name in ("Squyres, Tracy and Jeff", "Squyres-Smith, Tracy and Jeff")
    )
    assert before.binding() == after.binding()
    assert "Squyres" not in json.dumps(before.binding())


def ticket(state="prepared", message=None, behind=False):
    """A recent test as recent_tickets returns it."""
    return {
        "state": state,
        "message_state": message,
        "behind_unknown": behind,
        "name": "Sample, Carol",
        "duid": 5678,
    }


@pytest.mark.parametrize(
    ("item", "badge", "label", "help_key"),
    [
        (ticket(message="delivered"), "accepted", "Delivered", "delivered"),
        (ticket(message="pending"), "queued", "Still sending", "sending"),
        (ticket(message="retry_wait"), "queued", "Still sending", "sending"),
        (ticket(message="submitting"), "queued", "Still sending", "sending"),
        (ticket("queued"), "queued", "Still sending", "sending"),
        (
            ticket(message="delivery_unknown"),
            "delivery_unknown",
            "Not sure it arrived",
            "unknown",
        ),
        (ticket(message="pending", behind=True), "waiting", "Waiting", "waiting"),
        (ticket(message="permanent_failure"), "not_sent", "Failed", "failed"),
        # Failed before it was sent, or before its email was made (#3741).
        (ticket(message="stuck"), "not_sent", "Failed", "stuck"),
        (ticket("failed"), "not_sent", "Failed", "unmade"),
        (ticket(message="cancelled"), "cancelled", "Not sent (cancelled)", "cancelled"),
        (ticket("cancelled"), "cancelled", "Not sent (cancelled)", "cancelled"),
        (ticket("prepared"), "cleaned", "Removed by Testing cleanup", None),
    ],
)
def test_each_test_has_a_badge_word_and_help(item, badge, label, help_key):
    """Each test reads as a sample test does (#3227 D11, UI-R-022): the
    shared badge's state, Sent mail's outcome word, and which help line the
    page draws; a test waiting behind an uncertain email says Waiting."""
    from parishkit.stewardship.accounts import campaign_family_test_views as views

    shown = views.listed(item)
    assert (shown["badge"], str(shown["label"]), shown["help"]) == (
        badge,
        label,
        help_key,
    )
    assert shown["name"] == "Sample, Carol"


def test_the_flow_has_two_steps_and_no_review():
    """Choose and send, then Open and try (#3227 D10): no Review step."""
    from parishkit.stewardship.accounts.admin_navigation import FLOWS

    assert [(key, str(label)) for key, label in FLOWS["family_test"]] == [
        ("choose", "Choose and send"),
        ("send", "Open and try"),
    ]


def test_the_sent_step_stays_until_try_more_families():
    """The Open and try step is this email's last send, kept on a reload
    and cleared by a check (Try more Families); another email's send, or an
    older page's bare count, is not shown."""
    from parishkit.stewardship.accounts import campaign_family_test_views as views

    revision = uuid4()
    sent = {"count": 2, "key": str(uuid4()), "revision": str(revision)}
    request = SimpleNamespace(session={views.SENT_KEY: sent})
    assert views._sent(request, revision, keep=True) == sent
    assert views._sent(request, uuid4(), keep=True) is None
    assert views._sent(request, revision, keep=True) == sent
    assert views._sent(request, revision, keep=False) is None
    assert views.SENT_KEY not in request.session
    request.session[views.SENT_KEY] = 2
    assert views._sent(request, revision, keep=True) is None


def test_a_reload_draws_the_families_last_checked():
    """Choose and send keeps the list each valid check asked for, per email,
    so a reload draws the same Chosen Families (UI-R-012); a refused check
    keeps nothing, another email's list or a value that no longer parses
    draws none, and an empty check (Try more Families) keeps an empty
    list."""
    from parishkit.stewardship.accounts import campaign_family_test_views as views

    revision = uuid4()
    request = SimpleNamespace(session={})
    form = views.FamilyTestForm({"families": "101 102"})
    assert views._chosen(request, revision, form) == (101, 102)
    assert views._chosen(request, revision, None) == (101, 102)
    assert views._chosen(request, uuid4(), None) == ()
    refused = views.FamilyTestForm({"families": "101 101"})
    assert views._chosen(request, revision, refused) == ()
    assert views._chosen(request, revision, None) == (101, 102)
    empty = views.FamilyTestForm({"families": ""})
    assert views._chosen(request, revision, empty) == ()
    assert views._chosen(request, revision, None) == ()
    for kept in ("101", {"revision": str(revision), "families": "abc"}):
        request.session[views.CHOSEN_KEY] = kept
        assert views._chosen(request, revision, None) == ()


def test_a_row_without_a_name_is_called_by_its_duid():
    """Remove's name and the page script's data-family-name call a Family
    with no name by its Family DUID (UI-R-032, UI-R-050)."""
    from parishkit.stewardship.accounts import campaign_family_test_views as views

    named = views._row(
        SimpleNamespace(name="Sample, Carol", duid=7, eligible=True, reason="eligible")
    )
    assert (named["called"], str(named["remove"])) == (
        "Sample, Carol",
        "Remove Sample, Carol",
    )
    unnamed = views._row(
        SimpleNamespace(name=None, duid=7, eligible=False, reason="unknown")
    )
    assert str(unnamed["called"]) == "Family DUID 7"
    assert str(unnamed["remove"]) == "Remove Family DUID 7"


def test_an_empty_list_is_a_check_of_no_family():
    """Removing the last Family (or Try more Families) posts an empty list,
    which is checked as no Family rather than refused (#3227 D6)."""
    from parishkit.stewardship.accounts.campaign_family_test_views import FamilyTestForm

    form = FamilyTestForm({"families": ""})
    assert form.is_valid() and form.cleaned_data["families"] == ()
