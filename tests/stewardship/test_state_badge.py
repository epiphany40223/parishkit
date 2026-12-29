"""A report email's and an integration's states as family badges (#3419).

Every state the code can produce shows its word once, an icon and a colour
(UI-R-022, UI-A-006). A state added without a badge fails here.
"""

import re
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import finish_campaign
from parishkit.stewardship.accounts import integration_views as integrations
from parishkit.stewardship.accounts.integration_forms import LABELS
from parishkit.stewardship.accounts.schedule_calendar_views import REPORT_RESULTS
from parishkit.stewardship.accounts.schedule_table import STATUS_LABELS
from parishkit.stewardship.backup_sealing import parse_stored_key
from parishkit.stewardship.jobs.delivery_metadata import OUTCOMES
from parishkit.stewardship.reports import report_email_list as reports
from parishkit.stewardship.system_health import REGISTRY, Problem, Subject

from .backup_keys import private_key, stored

SPINNER = "spinner"
# Each state's level and icon.
REPORT_STATUSES = {
    "upcoming": ("info", "clock"),
    "sending": ("info", SPINNER),
    "paused": ("warning", "warning"),
    "done": ("neutral", "check"),
    "attention": ("warning", "interrupted"),
}
SEND_RESULTS = {
    "sent": ("success", "ok"),
    "nothing": ("neutral", "skip"),
    "nobody": ("neutral", "stop"),
    "cancelled": ("neutral", "minus"),
    "failed": ("danger", "error"),
    "uncertain": ("warning", "warning"),
    "sending": ("info", SPINNER),
}
INTEGRATIONS = {
    "configured": ("success", "ok"),
    "installed": ("success", "ok"),
    "unused": ("info", "clock"),
    "attention": ("warning", "interrupted"),
    "unknown": ("neutral", "help"),
    "unset": ("neutral", "unset"),
}
# Finish the campaign's rows (#527).
FINISH = {
    "todo": ("warning", "warning"),
    "look": ("info", "eye"),
    "done": ("neutral", "check"),
    "unknown": ("neutral", "help"),
    "unset": ("neutral", "unset"),
}


def look(html):
    """The one badge in ``html``: its level, its icon and its words."""
    (level,) = re.findall(r'class="badge badge-(\w+)"', html)
    icons = re.findall(
        r'<svg class="icon" aria-hidden="true"><use href="[^"#]*#i-([\w-]+)"', html
    )
    icons += re.findall(r'<span class="(spinner)" aria-hidden="true">', html)
    (icon,) = icons
    return level, icon, re.sub(r"<[^>]+>", "", html).strip()


def badge(state, label):
    """The shared badge, drawn as both pages draw it."""
    return render_to_string(
        "stewardship/components/state-badge.html", {"state": state, "label": label}
    )


@pytest.mark.parametrize(
    ("labels", "looks"),
    [
        (reports.STATUS_LABELS, REPORT_STATUSES),
        (integrations.STATE_LABELS, INTEGRATIONS),
        (finish_campaign.STATES, FINISH),
    ],
)
def test_every_state_has_its_badge(labels, looks):
    """Each state the code names has a level, an icon and its word once."""
    assert set(labels) == set(looks)
    for state, label in labels.items():
        assert look(badge(state, label)) == (*looks[state], str(label))


def test_every_send_result_has_its_badge_and_the_command_lines_word():
    """Last send and Past sends draw each result with RESULT_LABELS's word."""
    assert set(reports.RESULT_LABELS) == set(SEND_RESULTS)
    for result, label in reports.RESULT_LABELS.items():
        html = render_to_string(
            "stewardship/components/report-result.html",
            {"send": SimpleNamespace(result=result, copy=False, id=UUID(int=1))},
        )
        assert look(html) == (*SEND_RESULTS[result], str(label))


def test_an_uncertain_send_looks_as_it_does_on_every_mail_page():
    """One word, icon and colour (UI-R-022), which name no page: Staff can't
    open Sent mail, and an Administrator gets its link beside them (#4195)."""
    send = SimpleNamespace(result="uncertain", copy=False, id=UUID(int=1))

    def drawn(administrator):
        return render_to_string(
            "stewardship/components/report-result.html",
            {"send": send, "administrator": administrator},
        )

    test_send = render_to_string(
        "stewardship/components/mail-test-badge.html",
        {"state": "delivery_unknown", "label": OUTCOMES["delivery_unknown"]},
    )
    assert look(drawn(False)) == look(test_send)
    assert "Sent mail" not in drawn(False)
    assert '<a href="/admin/mail/' in drawn(True) and "Sent mail</a>" in drawn(True)


def test_the_calendar_says_each_result_in_the_same_words():
    """The Campaign calendar's report sends read as Past sends does (R43)."""
    assert {
        result: str(STATUS_LABELS[status]) for result, status in REPORT_RESULTS.items()
    } == {result: str(label) for result, label in reports.RESULT_LABELS.items()}


def test_an_unknown_state_draws_no_icon():
    """So the tests above fail for a state with no badge of its own."""
    with pytest.raises(ValueError):
        look(badge("new", "New"))


@pytest.mark.parametrize(
    ("looks", "shared"),
    [
        (REPORT_STATUSES, set()),
        (SEND_RESULTS, set()),
        # Both mean the integration is set up.
        (INTEGRATIONS, {"ok"}),
        (FINISH, set()),
    ],
)
def test_states_side_by_side_have_icons_of_their_own(looks, shared):
    """UI-R-022: in one column, only words of one outcome share an icon."""
    icons = [icon for _level, icon in looks.values()]
    assert {icon for icon in icons if icons.count(icon) > 1} == shared


OWN, HEALTH, HOME = (
    "Check it on its page",
    "Check it on System health",
    "Check it on Home",
)


def state(target, *, configured=True, reasons=(), unproved=frozenset()):
    """``target``'s state when set up and healthy, but for what is given."""
    return integrations.integration_state(
        target, configured=configured, reasons=reasons, unproved=unproved
    )


def reasons(*, set_up=frozenset(LABELS), unfinished=(), **evidence):
    """Each integration that needs attention, with its link's words."""
    found = integrations.attention_reasons(
        set_up=set_up, unfinished=unfinished, **evidence
    )
    return {target: str(reason["label"]) for target, reason in found.items()}


@pytest.mark.parametrize("target", sorted(LABELS))
def test_a_failing_integration_never_reads_as_set_up(target):
    """Set up and healthy is Configured; with a reason it needs attention."""
    assert state(target) == integrations.CONFIGURED
    assert state(target, reasons={target}) == integrations.ATTENTION
    assert state(target, unproved={target}) == integrations.UNUSED
    both = state(target, reasons={target}, unproved={target})
    assert both == integrations.ATTENTION
    others = set(LABELS) - {target}
    assert state(target, reasons=others, unproved=others) == integrations.CONFIGURED


@pytest.mark.parametrize("target", sorted(LABELS))
def test_unread_health_facts_never_read_as_success(target):
    """Nothing set up claims to work; a known reason still shows."""
    assert state(target, unproved=None) == integrations.UNKNOWN
    known = state(target, reasons={target}, unproved=None)
    assert known == integrations.ATTENTION


@pytest.mark.parametrize("target", sorted(set(LABELS) - {"backup_key"}))
def test_an_integration_not_set_up(target):
    """Not set up, whether or not the health facts were read; a first key
    left half switched needs attention."""
    assert state(target, configured=False) == integrations.UNSET
    assert state(target, configured=False, unproved=None) == integrations.UNSET
    half = state(target, configured=False, reasons={target})
    assert half == integrations.ATTENTION


def test_the_installed_backup_key():
    """The operator's key is in use until one is set, proved by a backup."""
    key = {"target": "backup_key", "configured": False}
    assert state(**key) == integrations.INSTALLED
    assert state(**key, unproved={"backup_key"}) == integrations.UNUSED
    assert state(**key, unproved=None) == integrations.UNKNOWN
    assert state(**key, reasons={"backup_key"}) == integrations.ATTENTION


# Every System health problem an integration answers for, whose it is and
# where the list sends the reader. A kind left out is not an integration's.
PROBLEMS = {
    "sender_halted": ("google_workspace", HEALTH, "mail"),
    "sender_outage": ("google_workspace", HEALTH, "mail"),
    "mail_provider_unavailable": ("google_workspace", HEALTH, "mail"),
    "not_running": ("google_workspace", HEALTH, "mail"),
    "not_reported": ("google_workspace", HEALTH, "mail"),
    "source_failing": ("parishsoft", HEALTH, "source"),
    "source_failed": ("parishsoft", HEALTH, "source"),
    "source_tenant_mismatch": ("parishsoft", HEALTH, "source"),
    "slack_alert_failed": ("slack", HEALTH, "version"),
    "backup_offsite_failed": ("backup", HEALTH, "backups"),
    "backup_key_unusable": ("backup_key", HEALTH, "backups"),
    "backup_key_changed": ("backup_key", HEALTH, "backups"),
    "backup_key_mismatch": ("backup_key", HEALTH, "backups"),
    "backup_key_unchecked": ("backup_key", HOME, None),
}


@pytest.mark.parametrize("kind", sorted(REGISTRY))
def test_each_system_health_problem_marks_its_own_integration(kind):
    """Exactly one row, linked to the place that explains it, or none."""
    problem = Problem(kind, (Subject("mail-dispatch", "main"),))
    found = integrations.attention_reasons(
        set_up=LABELS.keys(), unfinished=(), problems=[problem]
    )
    if kind not in PROBLEMS:
        assert found == {}
        return
    target, label, tile = PROBLEMS[kind]
    address = f"/admin/system/health/#health-{tile}" if tile else "/admin/"
    assert found == {target: {"url": address, "label": label}}
    # An old problem is not that of an integration no longer set up.
    others = LABELS.keys() - {target}
    assert reasons(set_up=others, problems=[problem]) == {}


def test_only_a_stopped_mail_sender_is_mails():
    """Another stopped service is no integration's own problem."""
    worker = Subject("worker", "source")
    stopped = Problem("not_running", (worker,))
    assert reasons(problems=[stopped]) == {}
    both = Problem("not_running", (worker, Subject("mail-dispatch", "mail")))
    assert reasons(problems=[both]) == {"google_workspace": HEALTH}


def test_the_pages_that_explain_the_other_reasons():
    """An unfinished switch, even before setup, and an unlisted failed copy
    are said on their own pages."""
    found = integrations.attention_reasons(
        set_up={"backup"},
        unfinished=["slack"],
        offsite="failed",
    )
    assert {t: (r["url"], str(r["label"])) for t, r in found.items()} == {
        "slack": ("/admin/system/integrations/slack/", OWN),
        "backup": ("/admin/system/integrations/backup/", OWN),
    }
    for kind in ("uploaded", "disabled", "none", None):
        assert reasons(offsite=kind) == {}
    # What must be done comes first, then what System health explains.
    halted = Problem("sender_halted", (Subject("mail-dispatch", "main"),))
    first = reasons(unfinished=["google_workspace"], problems=[halted])
    assert first == {"google_workspace": OWN}
    listed = reasons(problems=[Problem("backup_offsite_failed")], offsite="failed")
    assert listed == {"backup": HEALTH}


FOLDER_A, FOLDER_B = "folder-a-synthetic", "folder-b-synthetic"


def applied(*records):
    """A configuration with these (kind, settings) integrations applied."""
    document = {
        "sections": {
            "integrations": [
                {"values": {"kind": kind, "settings": settings}}
                for kind, settings in records
            ]
        }
    }
    return SimpleNamespace(
        active_configuration=SimpleNamespace(canonical_document=document)
    )


def folder(identifier):
    """The off-site backups integration set to one Drive folder."""
    link = f"https://drive.google.com/drive/folders/{identifier}"
    return "backup", {"target": link}


@pytest.mark.parametrize(
    ("saved", "used", "unproved"),
    [
        (FOLDER_A, FOLDER_A, set()),
        (FOLDER_B, FOLDER_A, {"backup"}),  # changed since the newest copy
        (FOLDER_A, None, {"backup"}),  # no copy yet, or copies were off
    ],
)
def test_a_folder_is_proved_by_the_newest_copy(saved, used, unproved):
    """Another folder's copy says nothing of the one now set."""
    found = integrations.unproved_targets(
        applied(folder(saved)),
        offsite=SimpleNamespace(folder_id=used),
        used_key="d" * 16,
    )
    assert found == unproved


def test_an_unreadable_folder_is_unproved():
    """No folder in the link never matches "no copy yet"."""
    found = integrations.unproved_targets(
        applied(("backup", {"target": "not a link"})),
        offsite=SimpleNamespace(folder_id=None),
        used_key="d" * 16,
    )
    assert found == {"backup"}


def test_a_backup_key_is_proved_by_the_newest_backup():
    """One rule for both kinds: the newest backup was sealed to the key now
    in use; the installed one's is the newest backup's, as far as the web
    can tell."""
    text = stored(private_key())
    own = parse_stored_key(text).fingerprint
    key = applied(("backup_key", {"public_key": text}))

    def unproved(configuration, used):
        return integrations.unproved_targets(configuration, offsite=None, used_key=used)

    assert unproved(key, own) == set()
    assert unproved(key, "d" * 16) == unproved(key, None) == {"backup_key"}
    assert unproved(applied(), "d" * 16) == set()
    assert unproved(applied(), None) == {"backup_key"}
    damaged = applied(("backup_key", {"public_key": "damaged"}))
    assert unproved(damaged, own) == {"backup_key"}


def drawn(**row):
    """Integrations' one row, drawn by the page's own template."""
    target = row.setdefault("target", "backup")
    html = render_to_string(
        "stewardship/integrations.html",
        {
            "integrations": [
                {"label": LABELS[target], "configured": True, "reason": None}
                | row
                | {"state_label": integrations.STATE_LABELS[row["state"]]}
            ]
        },
    )
    (cell,) = re.findall(r'<div class="integration-state">(.*?)</div>', html, re.S)
    return look(cell[: cell.index("</span>") + 7]), re.findall(
        r'<a href="([^"]+)">([^<]+)</a>', cell
    )


def test_the_integrations_row_draws_its_badge_and_its_links():
    """The badge, then why, then the usual link unless it is the same page."""
    page = "/admin/system/integrations/backup/"
    badge_, links = drawn(state="configured")
    assert badge_ == ("success", "ok", "Configured")
    assert links == [(page, "Change")]
    why = {"url": "/admin/system/health/#health-backups", "label": HEALTH}
    badge_, links = drawn(state="attention", reason=why)
    assert badge_ == ("warning", "interrupted", "Needs attention")
    assert links == [(why["url"], HEALTH), (page, "Change")]
    _badge, links = drawn(state="attention", reason={"url": page, "label": OWN})
    assert links == [(page, OWN)]
