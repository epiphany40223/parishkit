"""Attempt-history labels never present an Admin record as a provider outcome."""

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

import parishkit.stewardship.accounts as accounts
import parishkit.stewardship.help as help_package
from parishkit.stewardship.accounts import (
    campaign_family_test_views,
    setup_mail_views,
    setup_notification_views,
)
from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts.templatetags.delivery import (
    delivery_event_label,
    delivery_label,
    delivery_purpose_label,
    delivery_task_label,
)
from parishkit.stewardship.jobs.delivery_metadata import (
    OUTCOMES,
    PURPOSE_CHOICES,
    STATE_GROUPS,
    STATE_LABELS,
    STATES,
)
from parishkit.stewardship.jobs.models import TASK_STATES
from parishkit.stewardship.jobs.outbox_models import DELIVERY_PURPOSES
from parishkit.stewardship.jobs.stuck_mail import STUCK
from parishkit.stewardship.reports import timelines

TEMPLATES = Path(accounts.__file__).parent / "templates" / "stewardship"
HELP = Path(help_package.__file__).parent / "en"
SCHEMA = Path(accounts.__file__).parent.parent / "schema"


def test_admin_unsent_record_is_labelled_by_its_reason():
    """confirm_unsent reuses fail_unaccepted, so its reason names the event."""
    event = {"action": "fail_unaccepted", "reason": "admin_confirmed_unsent"}
    assert str(delivery_event_label(event)) == (
        "Not sent, per provider records; no resend"
    )


def test_provider_outcomes_keep_their_action_label():
    """A provider refusal or any reason without an Admin label shows its action."""
    refused = {"action": "fail_unaccepted", "reason": "smtp_permanent"}
    assert str(delivery_event_label(refused)) == "Not accepted; delivery failed"
    assert str(delivery_event_label({"action": "mark_unknown"})) == (
        "Acceptance unknown"
    )


def test_every_delivery_purpose_has_a_label():
    """No purpose falls back to the generic unknown-value label."""
    fallback = str(delivery_label("no-such-internal-value"))
    for purpose in PURPOSE_CHOICES:
        assert str(delivery_label(purpose)) != fallback, purpose
    assert str(delivery_label("weekly_digest")) == "Weekly Administrator report"
    assert str(delivery_label("security_event")) == "Security notice"


def test_delivery_states_use_the_family_timeline_words():
    """Sent mail names each state with the timeline's outcome (#589).

    The Timeline and the delivery labels read one table, and every
    state's label starts with its plain outcome; "Still sending" adds where
    the email is, so a retry stays visible.
    """
    assert timelines.OUTCOMES is OUTCOMES
    for state in STATES[1 + len(STATE_GROUPS) :]:
        assert str(delivery_label(state)).startswith(
            str(OUTCOMES.get(state, "Failed"))
        ), state
    assert [str(delivery_label(state)) for state in STATES] == [
        "All",
        # Sent mail's grouped choices (#1562).
        "Needs attention",
        "Not sure it arrived — review needed",  # #1576
        "Not delivered",
        "Still sending",
        "Not sure it arrived",
        "Failed",
        "Failed (before it was sent)",  # #3916
        "Failed (when it was sent)",
        "Still sending (queued)",
        "Still sending (waiting to retry)",
        "Still sending (handing to the mail service)",
        "Delivered",
        "Not sent (cancelled)",
    ]
    # An email nothing will send without a person (#3734) reads as Failed,
    # which lists it; its own choice serves the bulk Try again now (#3916).
    assert STUCK in STATES and str(OUTCOMES[STUCK]) == "Failed"
    assert str(delivery_label(STUCK)) == "Failed (before it was sent)"


def test_task_states_keep_their_own_words():
    """A background task's retry_wait or cancelled is not an email's outcome."""
    assert str(delivery_task_label("retry_wait")) == "Waiting to retry"
    assert str(delivery_task_label("cancelled")) == "Cancelled"
    assert str(delivery_task_label("abandoned")) == "Lease expired"
    for state in TASK_STATES:
        assert str(delivery_task_label(state)) != "Unknown status", state


def test_sent_mail_help_defines_the_plain_words():
    """Sent mail's Help topic, which took over its About panel (#3196),
    defines each word the state column and filter use."""
    source = (HELP / "sent-mail.md").read_text()
    for word in (
        "Delivered",
        "Not sure it arrived",
        "Failed",
        "Still sending",
        "Not sent (cancelled)",
    ):
        assert f"\n- {word}: " in source, word
    assert "Delivery unknown" not in source


# Pages that count or link to outbox states by name (#678). The Mail queue
# and Family email history name them in their status and table templates
# (above) and in their Help topics, which took over their About panels
# (#3196), as do Sent mail's topic and How campaign mail works, which
# defines the result words for every mail topic.
STATE_PAGES = (
    "admin-status.html",
    "admin-banners.html",
    "delivery-control.html",
    "family-send-progress.html",
    "family-email-sends-table.html",
)
STATE_TOPICS = (
    "mail-queue.md",
    "family-email-history.md",
    "sent-mail.md",
    "how-campaign-mail-works.md",
)
OLD_NAMES = (
    "Delivery unknown",
    "Already submitting",
    '"Uncertain',
    "failed or uncertain",
    "Review uncertain",
    "}} uncertain",
    "not sure to have",
)


def test_state_counts_use_the_plain_words_elsewhere():
    """The status bar, pause pages, the Mail queue and Family email history say
    "Not sure it arrived", the Sent mail filter's word, never the old
    names one click away from it (#678)."""
    sources = [TEMPLATES / name for name in STATE_PAGES]
    for path in sources + [HELP / name for name in STATE_TOPICS]:
        name = path.name
        source = path.read_text()
        assert str(OUTCOMES["delivery_unknown"]) in source, name
        for old in OLD_NAMES:
            assert old not in source, (name, old)
    for name in ("admin-banners.html", "delivery-control.html"):
        source = (TEMPLATES / name).read_text()
        assert str(STATE_LABELS["submitting"]) in source, name


def test_how_campaign_mail_works_names_every_outcome():
    """How campaign mail works says what each result the Timeline shows
    means (#3196), so Staff, who can't read Sent mail's topic, find every
    word there."""
    source = (HELP / "how-campaign-mail-works.md").read_text()
    for word in {str(label) for label in OUTCOMES.values()}:
        assert word in source, word


def test_test_email_results_use_the_shared_words():
    """Test-email results read like the same result on Sent mail (#678).

    A chosen-Family test is an outbox message, so it uses Sent mail's
    outcome words as they are (#3227: its badge, not the state's "where");
    setup's test states map to their nearest outbox words, and a Slack test
    names Slack rather than the mail service.
    """
    status = campaign_family_test_views._status
    # STUCK is among them: the page reads a test's shown state (#3741).
    for state, word in OUTCOMES.items():
        item = {"state": "prepared", "message_state": state, "behind_unknown": False}
        assert str(status(item)[1]) == str(word), state
    words = {str(label) for label in STATE_LABELS.values()}
    assert {str(label) for label in setup_mail_views.LABELS.values()} <= words
    assert str(setup_mail_views.LABELS["delivery_unknown"]) == "Not sure it arrived"
    assert str(setup_mail_views.LABELS["accepted"]) == "Delivered"
    slack = setup_notification_views.SLACK_LABELS
    assert str(slack["submitting"]) == "Still sending (handing to Slack)"
    assert all("mail" not in str(label) for label in slack.values())


def _inventory_purposes():
    """The outbox purposes Pause and resume mail's inventory view counts.

    Read from the view's definition in the schema source, so a purpose the
    view starts counting is checked here without anyone listing it.
    """
    source = (SCHEMA / "delivery_control.sql").read_text()
    view = source.split("VIEW public.stewardship_delivery_control_inventory AS", 1)[1]
    view = view.split(";", 1)[0]
    listed = re.search(r"purpose IN \(([^)]*)\)", view)
    assert listed, "the inventory view no longer lists its purposes"
    return re.findall(r"'([a-z_]+)'", listed.group(1))


def test_every_inventory_mail_type_has_a_name():
    """Live mail by type never prints a raw purpose (#3421, UI-R-003).

    Every purpose the inventory view can count has its own label, never the
    "Other email" fallback, and the page prints no kind but through it.
    """
    purposes = _inventory_purposes()
    assert {"receipt", "daily_digest", "weekly_digest"} <= set(purposes)
    fallback = str(delivery_purpose_label("no-such-internal-value"))
    assert fallback == "Other email"
    for purpose in purposes:
        label = str(delivery_purpose_label(purpose))
        assert label != fallback and label != purpose, purpose
    source = (TEMPLATES / "delivery-control.html").read_text()
    # A box's name and a comparison hold the key; text never does: the table,
    # and the preview's selected types, held counts and coverage.
    assert source.count("{{ kind|delivery_purpose_label }}") == 4
    assert "{{ kind }}" not in source
    assert "selection.types|" not in source


def _words(html):
    """The text a reader sees or hears: every attribute and tag dropped but
    the ones that are read (a tip, an accessible name)."""
    said = re.findall(r'(?:title|aria-label|data-missing-hint)="([^"]*)"', html)
    return " ".join([re.sub(r"<[^>]*>", " ", html), *said])


@pytest.mark.parametrize("decision", ["release", "cancel", "clear"])
def test_resolving_held_mail_names_every_type(decision):
    """Resolve held messages and its preview never print a purpose (#3421).

    Every type the server can resolve is held, offered, selected and covered
    (and, uncertain, named as one Cancel can't take); none of the outbox's
    purposes appears in the page's words, and the decision reads as its
    choice does. Clear selects no type, so it names none.
    """
    held = {"queued": 0, "held": 3, "submitting": 0, "unknown": 1}
    types = {kind: held for kind in commands.RESOLVABLE_ORDER}
    inventory = held | {"stranded": 0, "types": types}
    selected = [] if decision == "clear" else sorted(types)
    preview = {
        "action": "resolve",
        "reason": "Reviewed",
        "inventory": inventory,
        "selection": {
            "decision": decision,
            "types": selected,
            "coverage": {kind: {"items": 1, "daily_ranges": 1} for kind in selected},
        },
    }
    html = render_to_string(
        "stewardship/delivery-control.html",
        {
            "campaign": SimpleNamespace(
                active_configuration=None,
                delivery_paused=True,
                paused_at=datetime(2054, 10, 20, tzinfo=UTC),
            ),
            "available": True,
            "health": {"ready": True},
            "inventory": inventory,
            "next_due": {},
            "resolve_available": True,
            "resolution": commands.resolution_choices(inventory, {"ready": True}),
            "coverage_labels": commands.COVERAGE_LABELS,
            "cautions": commands.CAUTIONS,
            "preview": preview,
        },
    )
    text = _words(html)
    # "receipt" is a purpose and a word of its own name: the names go first.
    for kind in types:
        text = text.replace(str(delivery_purpose_label(kind)), "")
    found = {kind for kind in DELIVERY_PURPOSES if re.search(rf"\b{kind}\b", text)}
    assert not found
    shown = html.split('id="resolve-preview-heading"', 1)[1].split("</section>", 1)[0]
    for kind in types:
        name = str(delivery_purpose_label(kind))
        # Once each: the selected types, the held count and the coverage.
        assert shown.count(name) == (3 if selected else 0), name
        assert f"> {name} (3)</label>" in html
    assert {
        "release": "Decision: Release selected held messages.",
        "cancel": "Decision: Cancel selected held messages.",
        "clear": "Decision: Clear a fully resolved pause.</p>",
    }[decision] in shown


def test_live_mail_by_type_names_each_type():
    """The table's rows read the mail types' names, not their keys."""
    counts = dict.fromkeys(("queued", "held", "submitting", "unknown"), 1)
    inventory = dict.fromkeys(("queued", "held", "submitting", "unknown"), 3)
    inventory["types"] = {
        kind: counts for kind in ("daily_digest", "receipt", "weekly_digest")
    }
    campaign = SimpleNamespace(active_configuration=None, delivery_paused=False)
    html = render_to_string(
        "stewardship/delivery-control.html",
        {"campaign": campaign, "inventory": inventory, "next_due": {}},
    )
    for name in (
        "Daily Administrator report",
        "Submission receipt",
        "Weekly Administrator report",
    ):
        assert f'<th scope="row">{name}</th>' in html, name
    for kind in ("daily_digest", "receipt", "weekly_digest"):
        assert f'<th scope="row">{kind}</th>' not in html, kind


def _failing():
    """An inventory with 5 held emails, 2 of them failed for good."""
    counts = {"queued": 5, "held": 5, "submitting": 1, "unknown": 0}
    types = {
        "initial": counts | {"queued": 4, "held": 4, "submitting": 0},
        "receipt": counts | {"queued": 1, "held": 1},
    }
    current = counts | {"stranded": 0, "types": types}
    return current, {"initial": {"queued": 2, "held": 2}}


def test_an_email_that_failed_before_it_was_sent_is_not_held():
    """It leaves the queued and held counts, in total and by type, for a
    count of its own (#3741), and the inventory that a preview binds and the
    choices read is left as it was."""
    current, failed = _failing()
    shown = commands.shown_inventory(current, failed)
    names = ("queued", "held", "submitting", "failed", "failed_held")
    assert [shown[name] for name in names] == [3, 3, 1, 2, 2]
    kinds = shown["types"]
    assert [kinds["initial"][name] for name in names] == [2, 2, 0, 2, 2]
    assert [kinds["receipt"][name] for name in names] == [1, 1, 1, 0, 0]
    assert shown["stranded"] == 0
    assert current == _failing()[0]
    # Without one, only the zero counts are new.
    plain = commands.shown_inventory(current, {})
    assert (plain["queued"], plain["held"], plain["failed"]) == (5, 5, 0)


@pytest.mark.parametrize("action", ["resume", "release"])
def test_the_pause_page_says_what_resuming_does_not_send(action):
    """The facts, the table and the previews count a failed email apart and
    link to it on Sent mail; without one the sentences are not drawn."""
    resolving = action == "release"
    selection = (
        {"decision": "release", "types": ["initial"], "coverage": {}}
        if resolving
        else {
            "plan": "family",
            "family": {"selected": 4, "coalesced": 0, "skipped": 0},
            "digests": {"selected": 0, "slots": 0},
        }
    )

    def page(failed):
        """The page with ``failed`` counted apart."""
        inventory = commands.shown_inventory(_failing()[0], failed)
        return render_to_string(
            "stewardship/delivery-control.html",
            {
                "campaign": SimpleNamespace(
                    active_configuration=None,
                    delivery_paused=True,
                    paused_at=datetime(2054, 10, 20, tzinfo=UTC),
                ),
                "available": True,
                "health": {"ready": True},
                "inventory": inventory,
                "next_due": {},
                "resume_available": not resolving,
                "resolve_available": resolving,
                "resolution": commands.resolution_choices(
                    _failing()[0], {"ready": True}, failed
                ),
                "coverage_labels": commands.COVERAGE_LABELS,
                "cautions": commands.CAUTIONS,
                "preview": {
                    "action": "resolve" if resolving else "resume",
                    "reason": "Reviewed",
                    "inventory": inventory,
                    "selection": selection,
                },
            },
        )

    html = page(_failing()[1])
    said = (
        "Releasing does not send an email that failed before it was sent."
        if resolving
        else "Resuming does not send these. The numbers of emails to send above "
        "can include them."
    )
    link = '/admin/mail/sent/?state=stuck&amp;mode=production">Sent mail'
    assert "Failed before they were sent" in html
    assert link in html and said in html
    # A choice counts every held email, which it acts on, and says how many
    # of them the Held count leaves out.
    html = page({"receipt": {"queued": 1, "held": 1}})
    including = "(1, including 1 that failed before being sent)</label>"
    assert (including in html) is resolving
    plain = page({})
    # The fact and the column stay, so that a count never moves the page.
    assert "Failed before they were sent" in plain
    assert link not in plain and said not in plain
    assert "including" not in plain and ("(1)</label>" in plain) is resolving


@pytest.mark.parametrize("failed", [0, 2])
def test_the_pause_banner_says_how_many_emails_failed(failed):
    """Every Admin page's banner leaves them out of Held, so it counts them
    apart, and says nothing of them when there is none (#3741)."""
    html = render_to_string(
        "stewardship/admin-banners.html",
        {
            "suppress_admin_session_chrome": True,
            "admin_chrome": {
                "paused": True,
                "delivery_pause": {
                    "inventory": commands.shown_inventory(
                        _failing()[0], _failing()[1] if failed else {}
                    ),
                    "since": datetime(2054, 10, 20, tzinfo=UTC),
                    "url": "/delivery-control",
                },
            },
        },
    )
    assert f"Held messages: {5 - failed}." in html
    assert ("Failed before they were sent: 2." in html) is bool(failed)
