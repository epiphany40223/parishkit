"""The System health read model's pure parts (ADM-13 PR 2, #530).

Grouping status rows into processes (a restart's old row never shows as not
running, web processes are counted), the problems list, and the document
projection, without a database.
"""

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.deployment import SECRET_NAMES
from parishkit.stewardship.disk_space import GB, DiskSpace
from parishkit.stewardship.jobs.clock_health import ClockSetBack
from parishkit.stewardship.runtime_health import (
    FAMILY_LAG_MINUTES,
    FAMILY_SLOW_REQUESTS,
    FAMILY_SLOW_SECONDS,
    FAMILY_WINDOW_MINUTES,
    StepSpeed,
)
from parishkit.stewardship.service_boundaries import ROTATING_TARGETS
from parishkit.stewardship.source.data_age import Connection
from parishkit.stewardship.source.families_lost import FamiliesLost
from parishkit.stewardship.source.refresh_status import FullRefreshStatus
from parishkit.stewardship.system_health import (
    BACKUP_SUMMARIES,
    BANNER_PROBLEMS,
    BLOCKS_PAGE,
    DEBUG_SUMMARIES,
    INCIDENTS,
    LOADED_TILES,
    MAIL_SUMMARIES,
    REGISTRY,
    RESAVE_SUMMARIES,
    RUNBOOKS,
    SOURCE_FORM_SUMMARIES,
    SOURCE_SUMMARIES,
    TILES,
    VERSION_SUMMARIES,
    AcceptPreview,
    BackupPreview,
    BackupRequestStatus,
    DebugAllowPreview,
    DebugOffPreview,
    DebugSwitchStatus,
    DropAcceptanceStatus,
    DropCount,
    EndedMemberships,
    Problem,
    SlackFailure,
    SourceFault,
    Subject,
    SubmitFailures,
    SystemHealth,
    Unrecorded,
    _processes,
    attention,
    banner_tile,
    dashboard,
    find_problems,
    group_processes,
    loaded_query,
    loaded_states,
    parse_loaded,
    resave_tile,
    source_form_tile,
    tile_parts,
)
from parishkit.stewardship.update_notes import Choice, NewVersion
from parishkit.stewardship.update_status import RolledBack

NOW = datetime(2026, 10, 6, 15, 0, tzinfo=UTC)
TEMPLATES = (
    Path(__file__).parents[2]
    / "src/parishkit/stewardship/accounts/templates/stewardship"
)
# The page's Help topics, which took over its About panel (#3196).
HELP = Path(__file__).parents[2] / "src/parishkit/stewardship/help/en"


def topic_words(slug):
    """A help topic's Markdown, its lines joined with single spaces."""
    return " ".join((HELP / f"{slug}.md").read_text().split())


def row(service="web", process="main", *, age=0, started=600, **values):
    """A status row that last reported ``age`` seconds before NOW."""
    return {
        "service": service,
        "process": process,
        "target": None,
        "started_at": NOW - timedelta(seconds=started),
        "reported_at": NOW - timedelta(seconds=age),
        "application_version": "1.4.2",
        "debug_logging": False,
        "sender_state": "running" if service == "mail-dispatch" else None,
        "sender_since": None,
        "sender_until": None,
    } | values


def problems(processes=(), **values):
    """The problem codes for these processes and otherwise healthy inputs."""
    arguments = {
        "mode": "production",
        "processes": processes,
        "missing": (),
        "schema_current": True,
        "incidents": {},
        "refresh": None,
        "backup_at": None,
    } | values
    return [problem.kind for problem in find_problems(**arguments)]


def test_a_restart_replaces_the_old_row_instead_of_showing_it_stopped():
    """The newest-started row stands for its process; the old one is ignored."""
    lines = group_processes(
        [
            row("worker", age=900, started=4000),
            row("worker", age=10, started=300, application_version="1.4.3"),
        ],
        NOW,
    )
    assert len(lines) == 1
    assert lines[0].running and lines[0].version == "1.4.3"


def test_web_processes_are_counted_and_old_web_rows_ignored():
    """Several web workers share (web, main); only those reporting count."""
    lines = group_processes(
        [row(age=5), row(age=20, started=100), row(age=4000, started=9000)], NOW
    )
    assert [(line.service, line.live, line.running) for line in lines] == [
        ("web", 2, True)
    ]


@pytest.mark.parametrize(
    ("version", "left", "again"),
    [
        ("1.5.0", "version 1.5.0", "1.5.0 again by itself.<"),
        (None, "a newer version", "that newer version again by itself.<"),
    ],
)
def test_a_rollback_is_a_fact_of_the_version_panel_and_no_problem(version, left, again):
    """#3835: which version a person went back from; the tile stays Working."""
    assert "data-health-rolled-back" not in whole({"health": health()})
    model = health(rolled_back=RolledBack(NOW, version))
    _, tiles = page({"health": model})
    said = f"A person returned this site from {left} to an earlier one (recorded"
    assert said in tiles
    assert f"). The server will not install {again}" in tiles
    assert not model.problems


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("held", "Updates were on hold for the campaign when the server last looked ("),
        ("reporting", "Installing updates automatically is turned off (as of"),
        ("off", "Checking for updates is turned off (as of"),
        ("offsite", "Updates wait until off-site backup copies are set up."),
    ],
)
def test_updates_somebody_stopped_are_a_fact_of_the_version_panel(kind, words):
    """#3214: said in a sentence, and no problem."""
    assert "data-health-update-choice" not in whole({"health": health()})
    model = health(update_choice=Choice(kind, NOW))
    _, tiles = page({"health": model})
    assert words in tiles and "data-health-update-choice" in tiles
    said = tiles[tiles.index("data-health-update-choice") :].partition("</p>")[0]
    link = '<a href="/admin/system/updates/">See Updates</a>'
    assert (link in said) == (kind != "offsite")
    assert not model.problems


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("ready", "is ready for a person to install on the server (found <time"),
        ("found", "The server found version 1.62.0 (<time"),
        ("young", "Version 1.62.0 is not installed before <time"),
    ],
)
def test_the_version_that_waits_is_a_fact_of_the_version_panel(kind, words):
    """#3214: as Home names it, and no problem."""
    assert "data-health-new-version" not in whole({"health": health()})
    model = health(new_version=NewVersion(kind, "1.62.0", NOW))
    _, tiles = page({"health": model})
    assert words in tiles and f'data-health-new-version="{kind}"' in tiles
    assert not model.problems


def test_a_process_that_stopped_reporting_is_not_running():
    """Past three minutes without a report, the newest row shows not running."""
    (line,) = group_processes([row("scheduler", age=181)], NOW)
    assert not line.running
    assert problems((line,)) == ["not_running"]


def test_a_service_that_keeps_restarting_is_not_running_here_either():
    """The page, Home and /status read the processes through one function,
    which also leaves out a second process given up (#3764)."""
    starts = [row("worker", age=60 * n, started=60 * n + 5) for n in range(4)]
    processes, _ = _processes([row(), *starts], NOW)
    assert problems(processes) == ["not_running"]
    gone = row("mail-dispatch", "mail", age=900, started=4000)
    processes, _ = _processes([row("mail-dispatch"), gone], NOW)
    assert [(line.service, line.process) for line in processes] == [
        ("mail-dispatch", "main")
    ]


def test_an_installer_that_is_no_longer_started_is_not_shown():
    """Its last record stays for a day after the upgrade that stopped it
    (#3901), on the old version; that is no problem. One that should run is."""

    def installer(target, age):
        """A credential installer's record of the release before."""
        old = row("credential-installer", age=age, application_version="1.0.0")
        return old | {"target": target}

    for target in SECRET_NAMES - {"handoff_private"}:
        for age in (5, 4000):
            lines, _ = _processes([row(), installer(target, age)], NOW)
            shown = [one for one in lines if one.service == "credential-installer"]
            assert bool(shown) is (target in ROTATING_TARGETS), target
            assert all(line.running is (age == 5) for line in shown)


def test_processes_follow_the_deployments_order():
    """Services and processes sort in the deployment's order, not by arrival."""
    lines = group_processes(
        [
            row("mail-dispatch", "mail"),
            row("worker", "source"),
            row("mail-dispatch"),
            row("web"),
            row("worker"),
        ],
        NOW,
    )
    assert [(line.service, line.process) for line in lines] == [
        ("web", "main"),
        ("worker", "main"),
        ("worker", "source"),
        ("mail-dispatch", "main"),
        ("mail-dispatch", "mail"),
    ]
    assert [line.label for line in lines] == [
        "Web portal",
        "Background worker",
        "ParishSoft refresh worker",
        "Mail sender 1",
        "Mail sender 2",
    ]


def test_debug_logging_is_a_problem_only_in_production():
    """In Testing the deployment tool turns it on on purpose."""
    lines = group_processes([row(debug_logging=True)], NOW)
    assert problems(lines) == ["debug_logging"]
    assert problems(lines, mode="testing") == []


def test_sender_states_that_are_problems():
    """Halted and outage-paused senders are problems; limits are reasons to wait."""
    lines = group_processes(
        [
            row("mail-dispatch", sender_state="gmail_held"),
            row("mail-dispatch", "mail", sender_state="halted"),
        ],
        NOW,
    )
    assert problems(lines) == ["sender_halted"]
    (outage,) = group_processes(
        [row("mail-dispatch", sender_state="outage_paused")], NOW
    )
    assert problems((outage,)) == ["sender_outage"]
    for state in ("running", "daily_limit", "gmail_held"):
        lines = group_processes([row("mail-dispatch", sender_state=state)], NOW)
        assert problems(lines) == [], state


def test_mixed_versions_missing_services_and_schema_are_problems():
    """Every reporting process's version must agree, and the schema must match."""
    lines = group_processes(
        [row("web"), row("worker", application_version="1.4.1")], NOW
    )
    assert problems(lines, missing=("scheduler",), schema_current=False) == [
        "not_reported",
        "versions_differ",
        "schema_mismatch",
    ]


def test_parishsoft_and_backup_problems():
    """A failing connection, a late held refresh, incidents and backups."""
    refresh = FullRefreshStatus(
        None,
        NOW - timedelta(hours=3),
        False,
        connection=Connection("failing", NOW - timedelta(hours=2)),
        overdue_at=NOW - timedelta(hours=1),
        out_of_date=True,
    )
    backup_at = NOW - timedelta(days=2)
    found = find_problems(
        mode="production",
        processes=(),
        missing=(),
        schema_current=True,
        incidents={
            "backup_rpo_breach": NOW - timedelta(hours=1),
            "source_destructive_change": NOW - timedelta(hours=4),
            "mail_provider_unavailable": NOW,
        },
        refresh=refresh,
        backup_at=backup_at,
    )
    assert [problem.kind for problem in found] == [
        "mail_provider_unavailable",
        "source_failing",
        "source_late",
        "source_destructive_change",
        "backup_rpo_breach",
    ]
    # The overdue backup's sentence names when the newest backup finished.
    assert found[-1].at == backup_at
    # A refresh held for a send is not late, and a failure without a failing
    # connection is named on its own.
    held = FullRefreshStatus(None, NOW, False, out_of_date=True, held_for_send=True)
    assert problems(refresh=held) == ["source_failed"]


@pytest.mark.parametrize(
    ("refused", "said"),
    [
        (None, "did not finish."),
        ("open", "was refused because some counts fell too far."),
        ("accepted", "was refused because some counts fell too far."),
    ],
)
def test_the_failed_refresh_line_says_when_it_was_refused(refused, said):
    """#4451: the tile's own list agrees with the pages about the run."""
    (problem,) = find_problems(
        mode="production",
        processes=(),
        missing=(),
        schema_current=True,
        incidents={},
        refresh=FullRefreshStatus(None, NOW, False, failed_refused=refused),
        backup_at=NOW,
    )
    assert problem.kind == "source_failed"
    line = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert said in line
    assert ("did not finish" in line) is (refused is None)


def health(**values):
    """A healthy SystemHealth with ``values`` replaced."""
    return SystemHealth(
        **{
            "checked_at": NOW,
            "mode": "production",
            "problems": (),
            "processes": group_processes(
                [row(), row("mail-dispatch"), row("mail-dispatch", "mail")], NOW
            ),
            "missing_services": (),
            "versions": ("1.4.2",),
            "schema_current": True,
            "delivery_paused": False,
            "paused_at": None,
            "send_active": False,
            "planning_held": False,
            "retry_waiting": 0,
            "retry_waiting_other": 0,
            "next_retry_at": None,
            "daily_sent": 0,
            "daily_limit": 9550,
            "daily_resume_at": None,
            "incidents": {},
            "refresh": FullRefreshStatus(NOW, None, False),
            "refused_at": None,
            "refused_counts": (),
            "backup_at": NOW,
            "backup_key_matches": True,
            "backup_bytes": 3 * 1024 * 1024,
            "backup_version": "1.4.2",
            "backup_request": None,
            "offsite": None,
            "debug_switch": None,
        }
        | values
    )


def page(context, *, request=None):
    """The page's dashboard as the view draws it, without the Admin chrome.

    Returns ``(region, tiles)``: the polled status region (the overall line
    and the copies the poll carries), then the seven tiles with their
    details. ``context`` is the view's; its dashboard is built from
    ``health`` as the view builds it, unless given.
    """
    context = {"pause": None, "poll_interval": 10000} | context
    model = context["health"]
    context.setdefault("dashboard", dashboard(model))
    region = render_to_string(
        "stewardship/system-health-status.html", context, request=request
    )
    tiles = "".join(
        render_to_string(
            "stewardship/system-health-tile.html", context | {"tile": tile}, request
        )
        for tile in context["dashboard"].tiles
    )
    return region, tiles


def whole(context, *, request=None):
    """The region and the tiles as one string."""
    return "".join(page(context, request=request))


def section(body, marker):
    """``body`` from ``marker`` (such as 'id="accept-change"') to the end of
    the section it opens."""
    start = body.index(marker)
    return body[start : body.index("</section>", start)]


def test_every_problem_kind_has_one_home_tile_and_a_severity():
    """The registry covers every kind find_problems can return (#1214)."""
    kinds = {
        "sender_halted",
        "sender_outage",
        "refusal_unrecorded",
        "disk_low",
        "disk_nearly_full",
        "not_running",
        "not_reported",
        "submit_failed",
        "slack_alert_failed",
        "family_pages_slow",
        "source_failing",
        "source_failed",
        "source_late",
        "debug_logging",
        "versions_differ",
        "schema_mismatch",
        "workgroup_missing",
        "backup_key_mismatch",
        "backup_key_unchecked",
        "backup_key_unusable",
        "backup_request_failed",
        "offsite_missing",
        "families_lost",
        "clock_set_back",
        *INCIDENTS,
    }
    assert set(REGISTRY) == kinds
    for tile, severity in REGISTRY.values():
        assert tile in TILES and tile not in LOADED_TILES
        assert severity in {"warning", "error"}
    # The Administrator's severity map (decisions 4 and 11, 2026-10-13).
    assert REGISTRY["source_failed"] == ("source", "warning")
    assert REGISTRY["source_late"] == ("source", "warning")
    assert REGISTRY["debug_logging"] == ("debug", "warning")
    assert REGISTRY["backup_rpo_breach"] == ("backups", "error")
    assert REGISTRY["refusal_unrecorded"] == ("mail", "error")


def test_a_process_problem_is_split_between_mail_and_version():
    """Mail sender subjects go to Mail, the rest to Version and services,
    each part naming only its own subjects and its own last report; a part
    of installers alone is a warning. The problem itself stays one."""
    lines = group_processes(
        [
            row("web", age=900),
            row("mail-dispatch", age=600),
            row("config-installer", age=1200),
        ],
        NOW,
    )
    (problem,) = find_problems(
        mode="production",
        processes=lines,
        missing=(),
        schema_current=True,
        incidents={},
        refresh=None,
        backup_at=None,
    )
    assert problem.kind == "not_running"
    assert problem.tiles == ("mail", "version")
    assert problem.severity == "error"
    (mail, mail_severity, mail_part), (version, severity, part) = tile_parts(
        problem, lines
    )
    assert (mail, mail_severity) == ("mail", "error")
    assert mail_part.subjects == (Subject("mail-dispatch", "main"),)
    assert mail_part.at == NOW - timedelta(seconds=600)
    assert (version, severity) == ("version", "error")
    assert part.names == "The web portal and the settings installer"
    assert part.at == NOW - timedelta(seconds=900)
    installer = Problem("not_running", (Subject("config-installer", "main"),))
    assert tile_parts(installer) == (("version", "warning", installer),)
    assert installer.severity == "warning"
    # Unsplit, the group's own time stays.
    assert tile_parts(problem)[0][2].at == problem.at


def _tiles(**values):
    """The dashboard's tiles for a SystemHealth with ``values``, by key."""
    found = dashboard(health(**values))
    return found, {tile.key: tile for tile in found.tiles}


def test_a_healthy_system_is_all_working_in_seven_tiles():
    """Every tile is drawn, in the fixed order, closed and Working."""
    found, tiles = _tiles()
    assert tuple(tiles) == TILES
    assert found.state == "working" and found.icon == "ok"
    assert all(tile.state == "working" and not tile.open for tile in found.tiles)
    assert found.announcement == "System health: all working."
    assert [tile.name for tile in found.tiles] == [
        "Mail",
        "ParishSoft refresh",
        "Backups",
        "Debug logging",
        "Families the form cannot open",
        "Pages and emails to re-save",
        "Version and services",
    ]


def test_tiles_take_their_worst_problem_and_the_line_counts_tiles():
    """Two problems in one tile count once, under the worse; the summary
    names the most severe and how many more there are."""
    found, tiles = _tiles(
        problems=(
            Problem("sender_outage", (Subject("mail-dispatch", "main"),), at=NOW),
            Problem("backup_offsite_failed", at=NOW),
            Problem("backup_rpo_breach", at=NOW),
            Problem("schema_mismatch"),
        )
    )
    assert found.state == "error" and found.icon == "error"
    assert [tile.key for tile in found.errors] == ["backups", "version"]
    assert [tile.key for tile in found.warnings] == ["mail"]
    backups = tiles["backups"]
    assert backups.open and backups.icon == "error"
    assert backups.top.problem.kind == "backup_rpo_breach"
    assert backups.more == 1
    assert tiles["mail"].top.severity == "warning" and tiles["mail"].more == 0
    assert found.announcement == (
        "System health: 2 errors (Backups, Version and services) and 1 warning (Mail)."
    )
    alone = dashboard(health(problems=(Problem("debug_logging", (Subject("web"),)),)))
    assert alone.announcement == "System health: 1 warning (Debug logging)."


def test_an_accepted_refusal_is_shown_in_its_tile_but_not_counted():
    """The Administrator handled it; the tile lists it and stays Working."""
    accepted = DropAcceptanceStatus(
        id=UUID(int=5), created_at=NOW, expires_at=NOW + timedelta(hours=24), live=True
    )
    found, tiles = _tiles(
        problems=(Problem("source_destructive_change", at=NOW),),
        refused_at=NOW,
        refused_counts=(DropCount("email_eligible_families", 1084, 612, 25, True),),
        drop_acceptance=accepted,
    )
    source = tiles["source"]
    assert source.state == "working" and len(source.problems) == 1
    assert source.counted == () and source.top is None
    assert found.state == "working"


def failed_request(status="not_picked_up", at=NOW):
    """A Take a backup now request that ended without a backup."""
    return SimpleNamespace(status=status, created_at=at)


def test_the_new_shared_kinds_and_where_they_are_listed():
    """The four former page notices are shared problems (#1214, slice 1):
    after the other ParishSoft and backup problems, in the registry's
    order, each raising its tile; off-site copies only in Production."""
    found = find_problems(
        mode="production",
        processes=(),
        missing=(),
        schema_current=True,
        incidents={
            "source_retention_failing": NOW,
            "backup_rpo_breach": NOW,
            "backup_offsite_failed": NOW,
        },
        refresh=None,
        backup_at=NOW,
        families_lost=FamiliesLost(1500, 1380, NOW),
        workgroup_missing="No reminders",
        backup_key="mismatch",
        backup_request=failed_request(),
        offsite_set_up=False,
    )
    assert [problem.kind for problem in found] == [
        "source_retention_failing",
        "families_lost",
        "workgroup_missing",
        "backup_rpo_breach",
        "backup_offsite_failed",
        "backup_key_mismatch",
        "backup_request_failed",
        "offsite_missing",
    ]
    workgroup, request = found[2], found[6]
    assert (workgroup.workgroup, workgroup.detail) == ("No reminders", None)
    assert (request.at, request.detail) == (NOW, "not_picked_up")
    assert {problem.severity for problem in found[5:]} == {"warning"}
    tiles = {tile.key: tile for tile in dashboard(health(problems=found)).tiles}
    assert tiles["source"].state == "warning" and tiles["source"].more == 2
    assert tiles["backups"].state == "error" and tiles["backups"].more == 4
    # The words a tile shows when one of them leads it.
    words = {problem.kind: problem.summary for problem in found}
    assert (
        words["workgroup_missing"] == "No-reminders WorkGroup not found in ParishSoft"
    )
    assert words["families_lost"] == "fewer Families in the campaign"
    assert words["backup_key_mismatch"] == "last backup sealed to a different key"
    assert words["backup_request_failed"] == "requested backup did not complete"
    assert words["offsite_missing"] == "off-site copies not set up"
    # Off-site copies not set up are a problem in Production only, and a
    # request that is live or finished is none.
    assert problems(mode="testing", offsite_set_up=False) == []
    assert problems(offsite_set_up=False) == ["offsite_missing"]
    for status in ("waiting", "held", "running", "finished", "restored"):
        assert problems(backup_request=failed_request(status)) == [], status
    for status in ("failed", "did_not_finish", "not_picked_up"):
        assert problems(backup_request=failed_request(status)) == [
            "backup_request_failed"
        ], status


def test_an_unknown_workgroup_is_an_error_while_reminders_are_scheduled():
    """#861: the next Reminder would reach Families meant to be skipped."""
    (scheduled,) = find_problems(
        mode="production",
        processes=(),
        missing=(),
        schema_current=True,
        incidents={},
        refresh=None,
        backup_at=NOW,
        workgroup_missing="No reminders",
        reminders_scheduled=True,
    )
    assert scheduled.detail == "reminders_scheduled"
    assert scheduled.severity == "error" and scheduled.tiles == ("source",)
    (_, source, *_) = dashboard(health(problems=(scheduled,))).tiles
    assert source.state == "error"
    details = source_details(tiles({"health": health(problems=(scheduled,))}))
    assert (
        '<li class="notice notice-danger" data-problem="workgroup_missing"' in details
    )
    assert "Reminders are still scheduled" in details
    # Nothing is missing: scheduled Reminders alone are no problem.
    assert problems(reminders_scheduled=True) == []


def test_one_backup_key_cause_gives_one_warning():
    """While the newest backup was sealed to another key than the configured
    one, the changed-key incident is not listed beside it."""
    incidents = {"backup_key_changed": NOW}
    assert problems(incidents=incidents) == ["backup_key_changed"]
    assert problems(incidents=incidents, backup_key="mismatch") == [
        "backup_key_mismatch"
    ]
    assert problems(backup_key="unchecked") == ["backup_key_unchecked"]


@pytest.mark.parametrize(
    ("configured", "fingerprint", "started", "key_set", "expected"),
    [
        # Sealed to another key, started after the configured key was set.
        ("aaaa", "bbbb", NOW, NOW - timedelta(hours=1), True),
        # The day between a key change and the next backup, or a backup
        # that started before the change and finished after it: no problem.
        ("aaaa", "bbbb", NOW - timedelta(hours=2), NOW - timedelta(hours=1), False),
        # A key set before any change event was recorded.
        ("aaaa", "bbbb", NOW, None, True),
        ("aaaa", "aaaa", NOW, None, False),
        # No configured key, or no backup yet.
        (None, "bbbb", NOW, None, False),
        ("aaaa", None, None, None, False),
    ],
)
def test_the_key_mismatch_rule(configured, fingerprint, started, key_set, expected):
    """``key_mismatch`` holds only for a backup started after the key was set
    (a backup reads its key as it starts)."""
    from parishkit.stewardship.system_health import key_mismatch

    facts = SimpleNamespace(
        backup_fingerprint=fingerprint,
        # Finished well after the key was set, whenever it started.
        backup_at=NOW + timedelta(hours=1),
        backup_started_at=started,
        key_set_at=key_set,
    )
    assert key_mismatch(configured, facts) is expected


def test_the_page_load_tiles_states_and_the_fragments_key():
    """Their states come from the page's reads, and travel as ?loaded=."""
    assert loaded_states(0, []) == {}
    assert loaded_states("no_data", "no_campaign") == {}
    assert loaded_states("no_campaign", "no_campaign") == {}
    assert loaded_states(3, [{"blocked": False}]) == {
        "source-form": "warning",
        "resave": "warning",
    }
    assert loaded_states(None, None) == {"source-form": "warning", "resave": "warning"}
    assert loaded_states(0, [{"blocked": False}, {"blocked": True}]) == {
        "resave": "error"
    }
    states = {"resave": "error", "source-form": "warning"}
    assert loaded_query(states) == "source-form:warning,resave:error"
    assert parse_loaded(loaded_query(states)) == states
    # Anything outside the closed set is ignored.
    assert parse_loaded("resave:working,mail:error,x,source-form:fine") == {}
    assert parse_loaded("") == {} and parse_loaded(None) == {}
    tiles = {tile.key: tile for tile in dashboard(health(), loaded=states).tiles}
    assert tiles["resave"].state == "error" and tiles["resave"].loaded
    assert tiles["source-form"].open


def test_nothing_waiting_and_everything_working_read_plainly():
    """A healthy system says so in the panel and the announcement."""
    healthy = health()
    assert not healthy.waiting
    assert dashboard(healthy).announcement == "System health: all working."
    paused = health(
        delivery_paused=True,
        problems=(Problem("schema_mismatch"), Problem("versions_differ")),
    )
    assert paused.waiting
    # Two problems in one tile are one Error tile (decision 2).
    assert dashboard(paused).announcement == (
        "System health: 1 error (Version and services)."
    )
    # The sentence follows the set of tiles, not only their number.
    swapped = health(
        problems=(Problem("sender_halted", (Subject("mail-dispatch", "mail"),)),)
    )
    assert dashboard(swapped).announcement == "System health: 1 error (Mail)."


def test_the_status_region_states_problems_and_panels_in_words():
    """The fragment renders every problem sentence and panel without errors."""
    codes = (
        "sender_halted",
        "sender_outage",
        "mail_provider_unavailable",
        "not_running",
        "not_reported",
        "source_failing",
        "source_failed",
        "source_late",
        "source_destructive_change",
        "source_tenant_mismatch",
        "source_retention_failing",
        "backup_rpo_breach",
        "backup_offsite_failed",
        "backup_key_changed",
        "workgroup_missing",
        "backup_key_mismatch",
        "backup_request_failed",
        "offsite_missing",
        "debug_logging",
        "versions_differ",
        "schema_mismatch",
    )
    shown = health(
        problems=tuple(
            Problem(code, (Subject("mail-dispatch", "main"),), at=NOW)
            if code.startswith("sender") or code in {"not_running", "debug_logging"}
            else Problem(
                code, (Subject("worker"),) if code == "not_reported" else (), at=NOW
            )
            for code in codes
        ),
        delivery_paused=True,
        paused_at=NOW,
        retry_waiting=3,
        retry_waiting_other=2,
        next_retry_at=NOW,
        daily_sent=9562,
        refused_at=NOW,
        refused_counts=(
            DropCount("email_eligible_families", 1084, 612, 25, True),
            DropCount("fund", None, 12, 25, False),
        ),
    )
    region, body = page(
        {
            "health": shown,
            "campaign_id": None,
            "pause": {"actor": "admin@example.org", "reason": "Fixing a typo"},
        }
    )
    # Each problem in its one tile: the line counts the tiles.
    assert body.count("data-problem=") == len(codes)
    line = region[: region.index("</h2>")]
    assert "4 errors" in line and "and 1 warning" in line
    assert "Mail sender 1 has stopped all Family email" in body
    assert "The background worker has not reported its status" in body
    assert "Families with an email address" in body
    assert "Fell too far (more than 25%)" in body
    # "Before" is the week's largest full-refresh count (#387), and says so.
    assert "highest value over the full refreshes of the past week" in body
    assert "Paused by admin@example.org" in body
    assert "Reason: Fixing a typo" in body
    assert "3 Family emails wait to retry" in body
    # The 24-hour count is shown with the limit it is compared with (2c).
    assert (
        "Emails went to 9,562 recipients in the last 24 hours. Family "
        "invitations, reminders and Family tests stop at 9,550." in body
    )
    # Each mode's count links Sent mail in its own mode, never summed (#1576).
    assert "?state=retry_wait&amp;purpose=family&amp;mode=production" in body
    assert "2 Testing Family emails wait to retry" in body
    assert (
        '?state=retry_wait&amp;purpose=family&amp;mode=testing">'
        "Sent mail: waiting to retry in Testing" in body
    )
    assert "All services run version 1.4.2." in body
    assert "stewardship-deployment-runbook.md" not in body  # no sender is stopped
    # How long ago the last backup finished is counted in the browser, so an
    # unchanged poll's markup stays the same.
    assert "data-live-since" in region and "Last checked" not in region
    # Internal names stay out of the words.
    assert "sender_halted<" not in body and "mail-dispatch<" not in body
    healthy = whole({"health": health(mode="testing")})
    assert "All working" in healthy
    assert "Nothing is holding Family email back." in healthy
    # Shown even when nothing waits, so the Administrator sees the limit coming.
    assert "Emails went to 0 recipients in the last 24 hours." in healthy
    assert "Debug logging is off in every service that reports." in healthy
    one = whole({"health": health(daily_sent=1)})
    assert "Emails went to 1 recipient in the last 24 hours." in one
    # Below the limit nothing waits for it, so no resume time is shown.
    assert "data-daily-resume" not in healthy and "data-daily-resume" not in one


def test_the_resume_time_shows_only_while_the_count_is_at_the_limit():
    """At the limit the count line says when sending resumes, as a local clock time."""
    resume = NOW + timedelta(hours=5, minutes=10)
    _, body = page({"health": health(daily_sent=9562, daily_resume_at=resume)})
    line = body.split("data-daily-count>", 1)[1].split("</p>", 1)[0]
    assert "Sending resumes at about" in line
    # The browser shows it in its own time zone as a clock time (it is always
    # within the next 24 hours); the server never labels it with a zone.
    stamp = resume.isoformat()
    assert (
        f'<time datetime="{stamp}" data-local-instant data-time-only data-time-day>'
        in line
    )
    assert "UTC" not in line


def test_the_daily_limit_shown_is_where_family_mail_stops():
    """The page's limit is the mail sender's: at it Family mail stops, below not."""
    from parishkit.stewardship.jobs.family_mail_dispatch import over_daily_limit

    limit = health().daily_limit
    assert over_daily_limit("initial", limit) is True
    assert over_daily_limit("initial", limit - 1) is False


def test_the_resume_function_uses_the_family_limit():
    """The resume function fixes the Family limit in its body; it must be the
    mail sender's.

    0076 created the function and 0209 (#2541) replaced it for the SMTP
    relay; the latest frozen file that defines it is the one installed.
    """
    from pathlib import Path

    from parishkit.stewardship.jobs import family_mail_dispatch as dispatch

    migrations = Path(dispatch.__file__).resolve().parents[1] / "schema/migrations"
    latest = [
        path
        for path in sorted(migrations.glob("*.sql"))
        if "FUNCTION public.stewardship_family_daily_resume_v1()"
        in path.read_text(encoding="utf-8")
    ][-1]
    assert latest.name == "0209_relay_daily_resume.sql"
    sql = latest.read_text(encoding="utf-8")
    limit = dispatch.DAILY_SEND_LIMIT - dispatch.RESERVED_SENDS
    # Twice in the body and once in the closing check, each way.
    assert sql.count(f"remaining<{limit}") == 2 and sql.count(f">={limit}") == 2
    assert limit == health().daily_limit


def test_a_stopped_mail_sender_links_the_deployment_runbook():
    """Only the server operator can start it, so the line says where to look."""
    stopped = health(
        processes=group_processes(
            [row(), row("mail-dispatch", age=600), row("mail-dispatch", "mail")], NOW
        )
    )
    body = whole({"health": stopped})
    assert "Not running." in body
    assert (
        'href="https://github.com/epiphany40223/parishkit/blob/main/docs/guides/'
        'stewardship-deployment-runbook.md"' in body
    )


# ------------------------------------------------- the Mail tile (slice 3)


def senders(main="running", mail="running", **values):
    """The two mail consumers' lines in these sender states, beside the web
    portal; ``values`` go to both rows."""
    return group_processes(
        [
            row(),
            row("mail-dispatch", sender_state=main, **values),
            row("mail-dispatch", "mail", sender_state=mail, **values),
        ],
        NOW,
    )


def mail_said(model):
    """The Mail tile's counted summary row text, without its markup."""
    tile = section(whole({"health": model}), 'id="health-mail"')
    counted = tile.split('class="health-said">', 1)[1].split("</span>", 1)[0]
    return re.sub(r"<[^>]+>", "", counted).strip()


def test_the_mail_summary_names_the_first_wait_that_holds():
    """Each Working summary in MAIL_SUMMARIES's order: a pause outranks every
    limit, a limit outranks held planning and retries, and Sending or
    Nothing due only when nothing waits (decision 3: waits stay Working)."""
    until = NOW + timedelta(minutes=40)
    cases = [
        (
            health(
                delivery_paused=True,
                paused_at=NOW,
                processes=senders("daily_limit"),
                planning_held=True,
            ),
            "paused",
            f"Paused by an Administrator since {NOW.isoformat()}",
        ),
        (
            health(
                missing_services=("worker", "scheduler"),
                processes=senders("daily_limit"),
            ),
            "scheduler",
            "Waiting for the scheduler",
        ),
        (
            health(missing_services=("worker",), links_missing=True),
            "worker",
            "Waiting for the background worker",
        ),
        (
            health(
                processes=senders("gmail_held", "daily_limit", sender_until=until),
                daily_resume_at=until,
                retry_waiting=2,
                # Prepared emails still go on at the limit's time (#4494).
                missing_services=("worker",),
            ),
            "daily_limit",
            f"Waiting for the daily limit until about {until.isoformat()}",
        ),
        (
            health(processes=senders("running", "gmail_held", sender_until=until)),
            "gmail_held",
            f"Held at Gmail's limit until {until.isoformat()}",
        ),
        (
            health(links_missing=True, planning_held=True, send_active=True),
            "links_missing",
            "Family links are not made yet",
        ),
        (
            health(preparation_failed=True, planning_held=True),
            "preparation_failed",
            "Preparing mail failed",
        ),
        (
            health(
                planning_held=True,
                retry_waiting=3,
                next_retry_at=NOW,
                send_active=True,
            ),
            "planning_held",
            "Planning is held",
        ),
        (
            health(retry_waiting=1, next_retry_at=NOW, send_active=True),
            "retry",
            "1 email waiting to retry",
        ),
        (
            health(retry_waiting=3, next_retry_at=NOW),
            "retry",
            "3 emails waiting to retry",
        ),
        # No next retry: the campaign's close left them only to cancel (#4426).
        (health(retry_waiting=1), "cancel", "1 email waiting to be cancelled"),
        (health(retry_waiting=3), "cancel", "3 emails waiting to be cancelled"),
        (health(send_active=True), "sending", "Sending"),
        (health(), "idle", "Nothing due"),
    ]
    assert {kind for _, kind, _ in cases} == set(MAIL_SUMMARIES)
    for model, kind, words in cases:
        assert model.mail_summary.kind == kind
        # Every wait is deliberate, so the tile stays Working and names it.
        assert dashboard(model).tiles[0].state == "working", kind
        assert mail_said(model) == words, kind


SCHEDULER_WAIT = "Invitations, reminders and confirmation emails may wait until"
WORKER_WAIT = "Invitations and reminders not prepared yet may wait until it runs"


@pytest.mark.parametrize(
    "stopped, said",
    [
        ((), ()),
        (("scheduler",), (SCHEDULER_WAIT,)),
        (("worker",), (WORKER_WAIT,)),
        (("scheduler", "worker"), (SCHEDULER_WAIT, WORKER_WAIT)),
        # The worker's second process only refreshes from ParishSoft.
        (("source",), ()),
        # A mail sender has its own line.
        (("mail-dispatch",), ()),
    ],
)
def test_the_mail_panel_names_a_stopped_scheduler_or_worker(stopped, said):
    """#4494: the panel gives the reason exactly while the problems name the
    part, and never says then that nothing holds email back."""

    def line(service, process="main", key=None):
        """The process's row, silent for ten minutes if it is stopped."""
        return row(service, process, age=600 if (key or service) in stopped else 0)

    rows = [line("worker"), line("worker", "source", "source"), line("scheduler")]
    rows += [line("mail-dispatch"), line("mail-dispatch", "mail")]
    processes = group_processes(rows, NOW)
    model = health(processes=processes)
    body = tiles({"health": model})
    listed = {
        subject.service
        for problem in find_problems(
            mode="production",
            processes=processes,
            missing=(),
            schema_current=True,
            incidents={},
            refresh=None,
            backup_at=NOW,
        )
        for subject in problem.subjects
        if subject.process == "main" and subject.service != "mail-dispatch"
    }
    assert {service for service, _ in model.stopped_parts} == listed
    assert body.count("data-mail-part=") == len(said)
    for words in (SCHEDULER_WAIT, WORKER_WAIT):
        assert (words in body) is (words in said)
    waits = bool(said) or "mail-dispatch" in stopped
    assert model.waiting is waits
    assert ("Nothing is holding Family email back." in body) is not waits


@pytest.mark.parametrize("age, held", [(179, False), (181, True)])
def test_a_part_that_restarts_is_not_named_before_the_problems_do(age, held):
    """An update's short gap names nothing: the panel waits the three minutes
    that the problems do (#4494)."""
    processes = group_processes([row("scheduler", age=age)], NOW)
    assert health(processes=processes).waiting is held
    assert ("not_running" in problems(processes)) is held
    # The new process's first report ends it at once.
    back = [row("scheduler", age=age), row("scheduler", started=1)]
    assert not health(processes=group_processes(back, NOW)).waiting


def test_a_part_that_never_reported_is_named_so():
    """Its line says what the problem does, not that it stopped (#4494)."""
    body = tiles({"health": health(missing_services=("worker", "scheduler"))})
    assert "The scheduler has not reported its status.</strong>" in body
    assert "The background worker has not reported its status.</strong>" in body
    assert "is not running.</strong>" not in body
    assert body.count("so don't send them again.") == 2
    # Mail that waits for a Retry does not go on by itself (#3724).
    failed = health(missing_services=("scheduler",), preparation_failed=True)
    body = tiles({"health": failed})
    assert SCHEDULER_WAIT in body and "so don't send them again." not in body


def test_the_panel_says_when_emails_only_wait_to_be_cancelled():
    """After the campaign's close the line keeps its count and its link, and
    promises no retry (#4426)."""
    link = "?state=retry_wait&amp;purpose=family&amp;mode=production"
    body = tiles({"health": health(retry_waiting=2)})
    assert "Waiting to be cancelled:" in body and link in body
    words = "2 Family emails won't be sent, because the campaign has closed. <a"
    assert words in body
    assert "Waiting to retry:" not in body and "wait to retry" not in body
    body = tiles({"health": health(retry_waiting=2, next_retry_at=NOW)})
    assert "Waiting to be cancelled:" not in body and link in body
    assert "2 Family emails wait to retry after a temporary refusal; " in body


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("state", [None, "preparing", "failed"])
def test_a_failed_go_live_preparation_is_not_a_send_in_progress(state, held):
    """After go-live's mail preparation fails nothing goes out until its
    Retry, so the Mail tile says that, never Sending (#3724)."""
    from parishkit.stewardship.system_health import _send_facts

    send = SimpleNamespace(active=True, counts=SimpleNamespace(held=held))
    failed = state == "failed"
    facts = _send_facts({"send": send, "preparation": state})
    assert facts == {
        "send_active": not failed,
        "planning_held": held,
        "preparation_failed": failed,
    }
    body = tiles({"health": health(**facts)})
    assert ("A Family email send is in progress." in body) is not failed
    assert ("Scheduled mail waits until you choose Retry on" in body) is failed
    if failed:
        assert f'href="{reverse("admin:production_progress")}"' in body
        assert "Nothing is holding Family email back" not in body


def test_no_family_send_and_no_preparation_say_nothing():
    """With no send, or the system unavailable, every fact is false; a
    failed preparation counts without a send too (#3724)."""
    from parishkit.stewardship.system_health import _send_facts

    for progress in (None, {"send": None, "preparation": None}):
        assert not any(_send_facts(progress).values())
    alone = _send_facts({"send": None, "preparation": "failed"})
    assert alone["preparation_failed"] and not alone["send_active"]


def test_mail_summary_times_are_browser_local_clock_times():
    """The summary's times read as a clock time (with "tomorrow" or the full
    date when another day), never with a zone label."""
    model = health(delivery_paused=True, paused_at=NOW)
    tile = section(whole({"health": model}), 'id="health-mail"')
    stamp = NOW.isoformat()
    assert (
        f'<time datetime="{stamp}" data-local-instant data-time-only data-time-day>'
        in tile
    )
    assert "UTC" not in tile


def test_gmails_limit_names_the_earliest_time_sending_resumes():
    """Both senders held at Gmail's limit until different times: the summary
    says the earlier, when sending resumes."""
    early, late = NOW + timedelta(hours=1), NOW + timedelta(hours=2)
    held = group_processes(
        [
            row("mail-dispatch", sender_state="gmail_held", sender_until=late),
            row("mail-dispatch", "mail", sender_state="gmail_held", sender_until=early),
        ],
        NOW,
    )
    summary = health(processes=held).mail_summary
    assert (summary.kind, summary.at) == ("gmail_held", early)


def test_a_limit_held_by_a_stopped_sender_is_not_named():
    """Only a running consumer's limit is a reason sends wait now."""
    stopped = group_processes(
        [row(), row("mail-dispatch", age=600, sender_state="gmail_held")], NOW
    )
    assert health(processes=stopped).mail_summary.kind == "idle"


def tiles(context):
    """The page's tiles alone, without the polled region's copies of them."""
    return page(context)[1]


def test_both_mail_senders_read_as_one_line_while_they_agree():
    """Two consumers in one state are one line; differing ones get a line
    each, and Why sends are waiting names a shared reason once."""
    agreed = tiles({"health": health()})
    assert agreed.count("data-sender=") == 1
    assert '<li data-sender="main-mail"><strong>Both mail senders:</strong>' in agreed
    since = NOW - timedelta(minutes=5)
    halted = tiles(
        {"health": health(processes=senders("halted", "halted", sender_since=since))}
    )
    assert "Both mail senders are halted." in halted
    assert halted.count("are halted.") == 1 and "is halted." not in halted
    differ = tiles({"health": health(processes=senders("halted", "running"))})
    assert differ.count("data-sender=") == 2
    assert "Mail sender 1 is halted." in differ
    assert '<li data-sender="mail"><strong>Mail sender 2:</strong>' in differ
    # Halts that began at different times are different lines.
    apart = health(
        processes=group_processes(
            [
                row("mail-dispatch", sender_state="halted", sender_since=since),
                row("mail-dispatch", "mail", sender_state="halted", sender_since=NOW),
            ],
            NOW,
        )
    )
    assert len(apart.sender_groups) == 2
    # A stopped consumer is always its own line, with its own last report,
    # even when both stopped reporting at once.
    stopped = health(
        processes=group_processes(
            [row("mail-dispatch", age=600), row("mail-dispatch", "mail", age=600)],
            NOW,
        )
    )
    assert len(stopped.sender_groups) == 2
    body = tiles({"health": stopped})
    assert body.count("Only the server operator can start it:") == 2


def tip_texts(body):
    """The text of every toggletip note in ``body``."""
    return re.findall(r'class="tip-note" id="[^"]+" hidden>([^<]*)<', body)


def test_missing_family_links_are_named_in_place_of_held_planning():
    """A Testing draft without its links says so and where to make them; the
    held planning it causes is not listed as a second reason (#205)."""
    held = tiles({"health": health(links_missing=True, planning_held=True)})
    assert "The Family links are not made yet." in held
    assert "Planning is held." not in held
    assert 'aria-describedby="mail-links"' in held
    assert f'href="{reverse("admin:source_refresh")}"' in held
    assert any(
        "full ParishSoft refresh makes the links" in text for text in tip_texts(held)
    )
    assert "Nothing is holding Family email back" not in held
    assert "The Family links" not in tiles({"health": health()})


def test_mail_explanations_sit_in_toggletips_beside_their_reason():
    """Why each wait happens is one click away (ui-conventions "Page help");
    the reason, its time and its links stay visible."""
    until = NOW + timedelta(minutes=40)
    held = tiles(
        {
            "health": health(
                processes=senders("daily_limit", "outage_paused", sender_until=until),
                planning_held=True,
            )
        }
    )
    tips = " ".join(tip_texts(held))
    for words in (
        "Sending resumes by itself as the last 24 hours' count falls",
        "No new Family emails are being prepared right now",
        "After the email provider fails, sending pauses for a while",
    ):
        assert words in tips, words
        # The explanation is not also in the visible text.
        assert held.count(words) == 1, words
    assert "Waiting for the daily limit (Mail sender 1)." in held
    assert 'aria-controls="mail-wait-main-tip"' in held
    assert 'aria-describedby="mail-planning"' in held
    # The outage pause links its runbook, as the spec asks.
    assert "stewardship-launch-runbooks.md#mail-provider-outage" in held
    halted = tiles({"health": health(processes=senders("halted", "running"))})
    halted_tips = " ".join(tip_texts(halted))
    assert "A fault that waiting cannot fix stopped all sending" in halted_tips
    # The relay checks its rule only once mail is offered, so a wrong rule
    # shows only as this halt (#2541): its help names it.
    assert (
        "or a Google Workspace SMTP relay rule that doesn't allow this server."
        in halted_tips
    )
    assert 'id="mail-sender-main-tip"' in halted


def test_a_passed_mailbox_check_says_the_probe_tests_the_relay_rule():
    """A passed check proves only the sign-in, which the SMTP relay takes from
    any address (#2541), so the page says the probe email tests the relay
    rule; a refused check names the relay causes too."""

    def render(status):
        check = SimpleNamespace(live=False, status=status, finished_at=NOW)
        return render_to_string(
            "stewardship/system-health-clear-halt-check.html",
            {
                "clear_halt": SimpleNamespace(check=check, reason="check_needed"),
                "health": SimpleNamespace(runbooks={"mail_outage": "#runbook"}),
            },
        )

    # Kept to the two lines the status line reserves, so Confirm never moves.
    assert "The probe email tests the rest, including the SMTP relay rule." in render(
        "passed"
    )
    assert "does not list this server's public IP address" in render("refused").replace(
        "&#x27;", "'"
    )


def test_an_unrecorded_follow_up_refusal_is_a_problem_linking_its_email():
    """#1201: listed after the mail incidents while any address is counted,
    saying what to do and linking the newest email's Mail message page."""
    message = str(uuid4())
    assert "refusal_unrecorded" not in problems(unrecorded=Unrecorded(0, None, None))
    found = find_problems(
        mode="testing",
        processes=(),
        missing=(),
        schema_current=False,
        incidents={"mail_provider_unavailable": NOW},
        refresh=None,
        backup_at=None,
        unrecorded=Unrecorded(1, NOW, message),
    )
    assert [problem.kind for problem in found] == [
        "mail_provider_unavailable",
        "refusal_unrecorded",
        "schema_mismatch",
    ]
    one = render_to_string(
        "stewardship/system-health-problem.html", {"problem": found[1]}
    )
    assert "An address the mail service refused permanently could not" in one
    assert "open Did this email bounce? and use Report bounce to set it aside" in one
    assert f'href="/admin/mail/sent/{message}/">See the email</a>' in one
    several = Problem("refusal_unrecorded", at=NOW, count=3, message_id=message)
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": several}
    )
    assert "3 addresses the mail service refused permanently" in body
    assert "See the newest email</a>" in body
    assert several.summary == "refused address not set aside"


SLACK_SENTENCE = (
    f"The newest alert to Slack failed at {NOW.isoformat()}, so alerts may not "
    "be reaching your Slack channel. In Slack, check that the channel still "
    "exists and that your app is in it. If so, check the channel ID or replace "
    "the bot token: Slack notifications. This warning stays until a later alert "
    "arrives, even after a repair in Slack, or until you change the channel or "
    "the token. See the failed alert"
)


def test_a_failed_slack_alert_is_a_warning_that_says_what_to_do():
    """#3457: in Version and services, after its errors: what to check,
    where, and when it ends; never Slack's words, nor a promise of email."""
    assert "slack_alert_failed" not in problems()
    task = str(UUID(int=3457))
    found = find_problems(
        mode="production",
        processes=(),
        missing=(),
        schema_current=False,
        incidents={},
        refresh=None,
        backup_at=None,
        submit_failures=SubmitFailures(
            1, NOW - timedelta(hours=1), 1234567, "production", None
        ),
        slack_failure=SlackFailure(task, NOW),
    )
    assert [problem.kind for problem in found] == [
        "submit_failed",
        "slack_alert_failed",
        "schema_mismatch",
    ]
    problem = found[1]
    assert problem.tiles == ("version",) and problem.severity == "warning"
    assert problem.summary == "Slack alert failed"
    alone = dashboard(health(problems=(problem,)))
    assert (alone.state, alone.warnings[0].key) == ("warning", "version")
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert " ".join(re.sub(r"<[^>]+>", "", body).split()) == SLACK_SENTENCE
    assert re.findall(r'<a href="([^"]+)">([^<]+)</a>', body) == [
        ("/admin/system/integrations/slack/", "Slack notifications"),
        (f"/admin/system/background/{task}/", "See the failed alert"),
    ]


def step(name, *, count=FAMILY_SLOW_REQUESTS, slow=0, average=2.0):
    """One step's figures."""
    return StepSpeed(name, count, round(count * average * 1000), slow)


def slow_step(name):
    """A step whose every request was slow."""
    return replace(step(name, slow=FAMILY_SLOW_REQUESTS, average=7), mostly_slow=True)


SLOW_TIMES = {
    "form": "to open the form.",
    "submit": "to submit the form.",
    "both": "to open the form, and to submit it.",
}


@pytest.mark.parametrize("which", list(SLOW_TIMES))
def test_a_slow_family_form_is_a_warning_naming_the_slow_step(which):
    """#3802: in Version and services, saying which step, what to leave alone
    and what helps; it promises nothing of the pause."""
    speed = tuple(
        slow_step(name) if which in {name, "both"} else step(name)
        for name in ("form", "submit")
    )
    found = find_problems(
        mode="production",
        processes=(),
        missing=(),
        schema_current=False,
        incidents={},
        refresh=None,
        backup_at=None,
        slack_failure=SlackFailure(str(uuid4()), NOW),
        speed=speed,
    )
    assert [problem.kind for problem in found] == [
        "slack_alert_failed",
        "family_pages_slow",
        "schema_mismatch",
    ]
    problem = found[1]
    assert problem.tiles == ("version",) and problem.severity == "warning"
    assert problem.detail == which
    assert problem.summary == "The Family form is slow"
    assert "family_pages_slow" not in BANNER_PROBLEMS.values()
    alone = dashboard(health(problems=(problem,)))
    assert (alone.state, alone.warnings[0].key) == ("warning", "version")
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert " ".join(re.sub(r"<[^>]+>", "", body).split()) == (
        f"In about the last {FAMILY_WINDOW_MINUTES} minutes, most Families waited "
        f"longer than {FAMILY_SLOW_SECONDS} seconds {SLOW_TIMES[which]} This "
        "usually ends once invitations or reminders are sent; until then, don't "
        "change settings or refresh from ParishSoft. If Families call, you can pause "
        "all campaign email, confirmations included, and resume it later: Pause and "
        f"resume mail. If this still shows {FAMILY_LAG_MINUTES} minutes after the "
        "last email went out, tell the server operator."
    )
    href = reverse("admin:delivery_control")
    assert f'<a href="{href}">Pause and resume mail</a>' in body


def test_few_unknown_or_quick_family_requests_are_no_problem():
    """Not known is no problem, nor is too little to judge by."""
    few = FAMILY_SLOW_REQUESTS - 1
    for speed in (
        None,
        (step("form", count=0), step("submit", count=0)),
        (step("form", count=few, slow=few), step("submit", slow=5)),
        # Slow only in the running slot, which is not judged yet.
        (step("form", slow=FAMILY_SLOW_REQUESTS), step("submit")),
    ):
        assert "family_pages_slow" not in problems(speed=speed)


def speed_table(speed):
    """The version panel's speed rows as cell texts, and the line below."""
    body = render_to_string(
        "stewardship/system-health-panel-version.html",
        {"health": health(speed=speed)},
    )
    part = body[body.index("data-family-speed") :]
    assert part.count("Speed of the Family form, about the last 15 minutes") == 1
    rows = [
        [
            " ".join(re.sub(r"<[^>]+>", "", cell).split())
            for cell in re.findall(r"<t[hd][ >].*?</t[hd]>", row, re.DOTALL)
        ]
        for row in re.findall(r"<tr>.*?</tr>", part, re.DOTALL)
    ]
    return rows, " ".join(re.sub(r"<[^>]+>", "", part.split("</div>")[1]).split())


def test_the_speed_table_keeps_its_rows_in_every_state():
    """Figures, no Family yet, and not read: the same two rows (UI-R-011),
    the same line below, and what could not be read is never a 0."""
    measured = "Measured at the server. A slow phone or connection adds to it."
    head = ["Step", "How often", "On average", "Longer than 5 seconds"]
    figures = (step("form", count=1084, slow=6, average=2.84), slow_step("submit"))
    assert speed_table(figures) == (
        [
            head,
            ["Opening the form", "1,084", "2.8 seconds", "6"],
            ["Submit", "10", "7.0 seconds", "10"],
        ],
        measured,
    )
    none = (step("form", count=0), step("submit", count=0))
    assert speed_table(none) == (
        [
            head,
            ["Opening the form", "0", "None yet", "None yet"],
            ["Submit", "0", "None yet", "None yet"],
        ],
        measured,
    )
    unread = ["(not read)"] * 3
    assert speed_table(None) == (
        [head, ["Opening the form", *unread], ["Submit", *unread]],
        measured,
    )


MAIL_WORDS = {
    "mail_preparation_failed": (
        "error",
        "preparing mail failed",
        "Preparing the mail that was due when the campaign went live failed (since T). "
        "No invitation, reminder or report email goes out until it is done. Choose "
        "Retry on Production activation, if nobody has yet.",
        'href="/admin/campaign/production/"',
    ),
    "send_emails_failed": (
        "warning",
        "email failed before it was sent",
        "Email of a send failed before it was sent (since T). On Sent mail: failed "
        "before it was sent, select the emails and choose Try again now, if nobody "
        "has yet. If mail is paused, resume it first. "
        "One that could not be prepared is not listed there: retry its failed task on "
        "Background work. This ends by itself, 30 minutes after none is left.",
        'href="/admin/mail/sent/?state=stuck"',
    ),
}


@pytest.mark.parametrize("kind", list(MAIL_WORDS))
def test_mail_that_waits_for_a_person_is_a_problem_of_the_mail_tile(kind):
    """#3724, #3734: the open incident's row, with the page to act on."""
    severity, summary, sentence, link = MAIL_WORDS[kind]
    (problem,) = find_problems(
        mode="production",
        processes=(),
        missing=(),
        schema_current=True,
        incidents={kind: NOW},
        refresh=None,
        backup_at=None,
    )
    assert (problem.kind, problem.tiles, problem.severity, problem.detail) == (
        kind,
        ("mail",),
        severity,
        None,
    )
    assert problem.summary == summary
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert link in body
    body = re.sub(r"<time.*?</time>", "T", body)
    assert " ".join(re.sub(r"<[^>]+>", "", body).split()) == sentence


DISK_WORDS = {
    "disk_low": (
        9,
        "warning",
        "The server's disk is filling up",
        "The server's disk is filling up: 9 GB free of 1,080 GB. Backups and "
        "updates may soon fail. Ask the server operator to free some space or "
        "enlarge the disk.",
    ),
    "disk_nearly_full": (
        2,
        "error",
        "The server's disk is nearly full",
        "The server's disk is nearly full: 2 GB free of 1,080 GB. Backups and "
        "updates may fail, and the site may stop. Ask the server operator to free "
        "some space now.",
    ),
}


@pytest.mark.parametrize("kind", list(DISK_WORDS))
def test_a_full_disk_is_listed_before_the_services_it_stops(kind):
    """#3768: in Version and services, with the figures and what to do, and
    with no banner of its own."""
    free, severity, summary, sentence = DISK_WORDS[kind]
    disk = DiskSpace(1080 * GB, free * GB)
    found = find_problems(
        mode="production",
        processes=group_processes([row("worker", age=900)], NOW),
        missing=("scheduler",),
        schema_current=True,
        incidents={"mail_provider_unavailable": NOW},
        refresh=None,
        backup_at=None,
        disk=disk,
    )
    assert [problem.kind for problem in found] == [
        "mail_provider_unavailable",
        kind,
        "not_running",
        "not_reported",
    ]
    problem = found[1]
    assert (problem.tiles, problem.severity) == (("version",), severity)
    assert problem.summary == summary
    assert kind not in BANNER_PROBLEMS.values()
    alone = dashboard(health(problems=(problem,)))
    assert alone.state == severity
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert " ".join(body.split()) == sentence


def test_a_roomy_or_unread_disk_is_no_problem_and_a_large_backup_counts():
    """What is not known is no problem; an update needs room for two backups."""
    assert problems(disk=None) == problems(disk=DiskSpace()) == []
    roomy = DiskSpace(80 * GB, 13 * GB)
    assert problems(disk=roomy, backup_bytes=None) == []
    assert problems(disk=roomy, backup_bytes=4 * GB) == []
    assert problems(disk=roomy, backup_bytes=5 * GB) == ["disk_low"]


@pytest.mark.parametrize(
    "minutes,amount", [(60, "60 minutes"), (300, "5 hours"), (4320, "3 days")]
)
def test_a_clock_set_back_is_said_with_by_how_much_and_until_when(minutes, amount):
    """#4141: an error of Version and services, after the disk, with no banner of
    its own."""
    until = NOW + timedelta(minutes=minutes)
    found = find_problems(
        mode="production",
        processes=group_processes([row("worker", age=900)], NOW),
        missing=(),
        schema_current=True,
        incidents={"clock_set_back": NOW},
        refresh=None,
        backup_at=None,
        disk=DiskSpace(1080 * GB, 2 * GB),
        clock_set_back=ClockSetBack(NOW, until),
    )
    assert [problem.kind for problem in found] == [
        "disk_nearly_full",
        "clock_set_back",
        "not_running",
    ]
    problem = found[1]
    assert (problem.tiles, problem.severity) == (("version",), "error")
    assert problem.summary == "The server's clock was set back"
    assert "clock_set_back" not in BANNER_PROBLEMS.values()
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert f'<time datetime="{until:%Y-%m-%dT%H:%M:%S}' in body
    help_ = "Don't just wait that long: ask the server operator for help. "
    help_ = help_ if minutes > 1440 else ""
    assert " ".join(re.sub("<time.*?</time>", "TIME", body).split()) == (
        f"The server's clock went back by about {amount}. Ask the server operator to "
        "check the server's date and time now. If they are wrong, nobody can sign in "
        "here with Google, and email can be refused, until the operator corrects them, "
        "best with time synchronization. If they are right, Administrators may have to "
        "sign in again, and work and email queued before that start again by "
        f"themselves when the clock reaches TIME. {help_}The Family form keeps working."
    )


ELSEWHERE = "The {} on another path, which this page cannot measure."


@pytest.mark.parametrize(
    ("disk", "line"),
    [
        (DiskSpace(80 * GB, 41 * GB), "Server disk: 41 GB free of 80 GB."),
        (DiskSpace(), "Free disk space could not be read."),
        (
            DiskSpace(80 * GB, 41 * GB, backups_elsewhere=True),
            "Server disk: 41 GB free of 80 GB.",
        ),
        (
            DiskSpace(80 * GB, 41 * GB, database_elsewhere=True),
            "Server disk: 41 GB free of 80 GB.",
        ),
        (
            DiskSpace(database_elsewhere=True, backups_elsewhere=True),
            "Free disk space could not be read.",
        ),
    ],
)
def test_the_disks_line_is_drawn_in_every_state(disk, line):
    """One line whatever the reading, so a poll moves nothing (UI-R-011). That
    the database or the backups are elsewhere is said without one too."""
    body = render_to_string(
        "stewardship/system-health-panel-version.html", {"health": health(disk=disk)}
    )
    assert re.findall(r"<p [^>]*data-server-disk>(.*?)</p>", body) == [line]
    for what, told in (
        ("database is", disk.database_elsewhere),
        ("backups are", disk.backups_elsewhere),
    ):
        assert body.count(f"<p>{ELSEWHERE.format(what)}</p>") == int(told)


def test_a_failed_family_submit_is_a_problem_naming_the_family():
    """#3317: in Version and services, saying what happened, what to do, which
    Family, and when it was Testing."""
    assert "submit_failed" not in problems(submit_failures=SubmitFailures())
    (problem,) = [
        item
        for item in find_problems(
            mode="testing",
            processes=(),
            missing=(),
            schema_current=True,
            incidents={},
            refresh=None,
            backup_at=None,
            submit_failures=SubmitFailures(1, NOW, 1234567, "testing", None),
        )
        if item.kind == "submit_failed"
    ]
    assert problem.tiles == ("version",) and problem.severity == "error"
    assert banner_tile("family_submit_failed", None) == "version"
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert "Family DUID 1234567 pressed Submit and the system failed" in body
    assert "or after a day" in body
    assert "This was in Testing, with test answers." in body
    assert "Check the latest review decisions" in body
    # An Administrator's Family DUID links the Family's Timeline.
    admin = SimpleNamespace(principal=Principal(uuid4(), frozenset({"administrator"})))
    family = str(uuid4())
    body = render_to_string(
        "stewardship/system-health-problem.html",
        {"problem": replace(problem, family_id=family), "request": admin},
    )
    href = reverse("admin:timeline", args=[family])
    assert f'<a href="{href}">Family DUID 1234567</a> pressed Submit' in body
    # A response kept without its Ministry changes says what was lost (#3307).
    body = render_to_string(
        "stewardship/system-health-problem.html",
        {"problem": replace(problem, kept=True)},
    )
    assert (
        "Family DUID 1234567 pressed Submit, and their response was saved, except "
        "their Ministry changes" in body
    )
    assert "Ask the Family which Ministries" in body
    # Add takes no New Member, and a choice taken back needs Ignore.
    assert "add what is missing and ignore what they no longer want" in body
    assert "For a New Member, make the changes with Open form instead" in body
    assert "the system failed" not in body and "once the Family submits" not in body
    # The newest was lost whole, and an older one of the same Family in part.
    older = "An earlier response of theirs was saved, except their Ministry changes"
    assert older not in body
    body = render_to_string(
        "stewardship/system-health-problem.html",
        {"problem": replace(problem, also_kept=True)},
    )
    assert "their response was not saved" in body and older in body
    several = replace(problem, count=2, detail="production")
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": several}
    )
    assert "2 Families pressed Submit" in body and "Testing" not in body
    assert "The newest is Family DUID 1234567; System logs names the others" in body
    assert "for a Family whose whole response was lost, once it submits" in body


def test_an_unreadable_configured_backup_key_is_unavailable(monkeypatch):
    """A damaged applied key is a configuration error (503), not a bad request."""
    import pytest

    from parishkit.config import ConfigError
    from parishkit.stewardship import system_health
    from parishkit.stewardship.accounts import backup_key
    from parishkit.stewardship.jobs.backup_models import BackupRun

    newest = SimpleNamespace(first=lambda: (NOW, "0123456789abcdef", 1, 2, "1.4.2"))
    monkeypatch.setattr(
        BackupRun,
        "objects",
        SimpleNamespace(
            order_by=lambda *names: SimpleNamespace(values_list=lambda *f: newest)
        ),
    )
    monkeypatch.setattr(
        backup_key,
        "configured_key",
        lambda configuration: {"values": {"settings": {"public_key": "not a key"}}},
    )
    with pytest.raises(ConfigError):
        system_health._backup(object())


def test_a_condition_in_several_services_is_one_problem():
    """Debug logging, stopped and silent services and halts are listed once (#686).

    Each name keeps its own spelling wherever it falls in the list: the
    ParishSoft refresh worker is not first here.
    """
    rows = [
        row("web", debug_logging=True),
        row("worker", age=450),
        row("worker", "source", age=400),
        row("scheduler", debug_logging=True),
        row("mail-dispatch", debug_logging=True, sender_state="halted"),
        row("mail-dispatch", "mail", debug_logging=True, sender_state="halted"),
        row("config-installer", age=500),
    ]
    found = find_problems(
        mode="production",
        processes=group_processes(rows, NOW),
        missing=(),
        schema_current=True,
        incidents={},
        refresh=None,
        backup_at=None,
    )
    assert [problem.kind for problem in found] == [
        "sender_halted",
        "not_running",
        "debug_logging",
    ]
    halted, stopped, debug = found
    assert halted.names == "Both mail senders"
    assert stopped.names == (
        "The background worker, the ParishSoft refresh worker and the settings "
        "installer"
    )
    # The most recent report among the stopped processes.
    assert stopped.at == NOW - timedelta(seconds=400)
    assert debug.names_inline == "the web portal, the scheduler and both mail senders"
    _, body = page({"health": health(problems=found)})
    assert body.count('data-problem="debug_logging"') == 1
    assert (
        "Debug logging is on in Production in the web portal, the scheduler and "
        "both mail senders."
    ) in body
    assert "Both mail senders have stopped all Family email" in body
    assert (
        "The background worker, the ParishSoft refresh worker and the settings "
        "installer have not reported for more than three minutes"
    ) in body
    assert dashboard(health(problems=found)).announcement == (
        "System health: 2 errors (Mail, Version and services) and 1 warning "
        "(Debug logging)."
    )


def test_one_process_reads_as_its_own_phrase():
    """A single mail sender with debug logging on reads "in mail sender 1"."""
    (debug,) = find_problems(
        mode="production",
        processes=group_processes([row("mail-dispatch", debug_logging=True)], NOW),
        missing=(),
        schema_current=True,
        incidents={},
        refresh=None,
        backup_at=None,
    )
    body = whole({"health": health(problems=(debug,))})
    assert "Debug logging is on in Production in mail sender 1." in body
    assert "the mail sender 1" not in body


def test_a_requested_backup_reads_as_the_page_words_it():
    """Request mode's lapse rules apply on the page before the next poll."""
    from parishkit.stewardship.system_health import (
        BackupRequestStatus,
        request_status,
    )

    def status(state, *, age=0, held=None, claimed=None, done=None, kind=None):
        """The status of a request made ``age`` minutes before NOW."""

        def ago(minutes):
            """An instant ``minutes`` before NOW, or None."""
            return None if minutes is None else NOW - timedelta(minutes=minutes)

        return request_status(
            {
                "state": state,
                "created_at": ago(age),
                "held_at": ago(held),
                "claimed_at": ago(claimed),
                "finished_at": ago(done),
                "failure_kind": kind,
            },
            NOW,
        )

    assert status("waiting", age=5) == "waiting"
    assert status("waiting", age=40, held=2) == "held"
    assert status("waiting", age=31) == "not_picked_up"
    assert status("waiting", age=90, held=35) == "not_picked_up"
    assert status("running", age=10, claimed=9) == "running"
    assert status("running", age=200, claimed=121) == "did_not_finish"
    for state in ("finished", "failed"):
        assert status(state, age=5, claimed=4, done=1) == state
    assert status("failed", age=300, kind="did_not_finish") == "did_not_finish"
    # Expired by request mode after its 30 minutes, or by a restore (as of
    # its own creation).
    assert status("expired", age=40, done=5) == "not_picked_up"
    assert status("expired", age=40, done=40) == "restored"
    for code, words in (
        ("waiting", "is waiting for the server"),
        ("held", "is held while a Family email send is in progress"),
        ("not_picked_up", "The server did not pick up the backup requested at"),
        ("running", "and is running; it started at"),
        ("did_not_finish", "did not finish."),
        ("failed", "failed. Ask the server operator"),
        ("finished", "The backup requested at"),
        ("restored", "is no longer followed: the system was restored"),
    ):
        request = BackupRequestStatus(
            state="waiting",
            status=code,
            created_at=NOW,
            held_at=None,
            claimed_at=NOW,
            finished_at=NOW,
            failure_kind=None,
        )
        # A request that ended without a backup is the tile's problem.
        failed = code in {"not_picked_up", "did_not_finish", "failed"}
        listed = (Problem("backup_request_failed", at=NOW, detail=code),)
        body = whole(
            {
                "health": health(
                    backup_request=request, problems=listed if failed else ()
                )
            }
        )
        assert words in body, code
        assert f'data-backup-request="{code}"' in body
    body = whole({"health": health()})
    assert "Its size is 3.0" in body and "taken by version 1.4.2" in body


def backup_answer(**result):
    """Take a backup now's review dialog fragment for one step's result."""
    return render_to_string(
        "stewardship/system-health-backup-review.html",
        {"health": health(), "poll_interval": 10000, "backup_now": result},
    )


def test_take_a_backup_now_opens_its_confirmation_in_the_review_dialog():
    """The button posts the preview step to the page's review dialog (#1356),
    not in place, and the page draws that dialog, a confirmation redrawn from
    Apply's answer, with the region's status line after the region."""
    body = whole({"health": health()})
    region = section(body, 'id="backup-now"')
    assert 'data-review-open="backup-review"' in region
    assert 'value="preview"' in region and "data-in-place=" not in region
    assert 'action="/admin/system/health/"' in region
    assert 'id="backup-now-outcome"' in body
    assert body.index('id="backup-now-outcome"') > body.index('id="backup-now"')
    page = (TEMPLATES / "system-health.html").read_text()
    assert 'dialog_id="backup-review"' in page and "review=True" in page
    assert 'describedby="backup-review-summary"' in page
    assert 'outcome_id="backup-now-outcome"' in page and "redraw_body=True" in page
    assert 'translate "Take a backup now?" as backup_title' in page
    # The request's retention is in the page's Help topic, not the preview.
    assert "follows the usual retention rules" in topic_words("system-health")


def test_the_backup_confirmation_says_only_what_the_page_does_not():
    """One sentence, off-site or not; the held-send warning only when a send
    is in progress; the key Apply posts. Never the last backup's time or
    size, which the Backups details show."""
    preview = BackupPreview(
        key="k-9", backup_at=NOW, backup_bytes=1024, offsite=True, held=False
    )
    text = backup_answer(preview=preview)
    assert '<div data-review-answer data-review-done="Backup requested.">' in text
    assert (
        '<p id="backup-review-summary">This asks the server to take one backup soon,'
        " of the same kind as the scheduled ones, and to copy it off-site to"
        " Google Drive.</p>"
    ) in text
    assert 'name="key" value="k-9" data-review-preview' in text
    assert "The last backup finished" not in text and "1.0" not in text
    assert "Family email send is in progress" not in text
    held = backup_answer(
        preview=BackupPreview(
            key="k-9", backup_at=None, backup_bytes=None, offsite=False, held=True
        )
    )
    assert "off-site copies are not set up, so it stays on the server only" in held
    assert "A Family email send is in progress, so the backup will wait" in held
    assert f'<a href="{reverse("admin:mail_queue")}">' in held


def test_the_backup_request_and_refusals_answer_the_dialog():
    """Apply's answer draws the region again; each refusal is marked for the
    dialog to show as drawn, a session that ended meanwhile included."""
    done = backup_answer(requested=SimpleNamespace(created_at=NOW), created=True)
    assert 'id="backup-now"' in done and "data-review-answer" not in done
    for refused, words in (
        ("signed_out", "Your sign-in has ended"),
        ("busy", "A backup is already requested"),
        ("denied", "The server refused this backup request"),
        ("invalid", "That request could not be read."),
    ):
        text = backup_answer(refused=refused)
        assert text.strip().startswith("<div data-review-refusal>"), refused
        assert f'data-backup-refused="{refused}"' in text and words in text
        assert 'id="backup-now"' not in text
    ended = backup_answer(refused="signed_out")
    assert "Sign in again" in ended and "Nothing was requested." in ended
    assert "Confirm with Google" not in ended


def debug_page(
    *, switch=None, debug=True, actor="admin@example.org", mode="production", **values
):
    """Render the dashboard, whose Debug logging tile holds Turn off debug
    logging.

    ``switch`` is the newest debug-off switch; ``debug`` whether the web
    portal reports debug logging in effect; ``mode`` the global mode. ``values``
    are the view's other context (a step's ``debug_off`` result).
    """
    processes = group_processes([row(debug_logging=debug)], NOW)
    context = {
        "health": health(processes=processes, debug_switch=switch, mode=mode),
        "pause": None,
        "debug_actor": actor if switch is not None and switch.active else None,
        "poll_interval": 10000,
    } | values
    return whole(context)


def test_turn_off_debug_logging_is_offered_while_a_service_has_it_on():
    """The button posts the preview step to the page's review dialog
    (#1356); help says who clears it."""
    body = debug_page()
    assert 'value="debug_off_preview"' in body
    assert 'data-review-open="debug-off-review"' in body
    assert 'data-in-place="debug-off-preview"' not in body
    assert body.index('id="debug-off-outcome"') > body.index('id="debug-off"')
    page = (TEMPLATES / "system-health.html").read_text()
    assert 'dialog_id="debug-off-review"' in page
    assert 'apply_action="debug_off_confirm"' in page
    assert 'describedby="debug-off-review-summary"' in page
    assert 'translate "Turn off debug logging?" as debug_off_title' in page
    # What the switch leaves alone is in the page's Help topic.
    assert "before it first reads the switch" in topic_words("system-health")
    # The polled copy carries the same enabled button for the mirror.
    assert '<template data-live-mirror="debug-off-button">' in body
    # The intro's toggletip says what the switch does, not how a set switch
    # is cleared, and names no Allow button (not drawn yet).
    assert "each service reads within about a minute" in body
    intro = section(body, 'id="debug-off"')
    assert "Allow debug logging again" not in intro
    assert "those whose server setting is still on" not in intro
    testing = section(debug_page(mode="testing"), 'id="debug-off"')
    assert "Allow debug logging again" not in testing
    # In Production the debug_logging problem says what to do; the panel
    # does not say it again.
    assert "Debug logging must be off in Production" not in body


def test_a_set_switch_shows_only_who_and_when():
    """Who set it and when (browser-local), and that the setting still says
    on; no Turn off button, greyed or not (Administrator, 2026-10-15)."""
    switch = DebugSwitchStatus(set_at=NOW, cleared_at=None, cleared_by=None)
    body = debug_page(switch=switch)
    assert 'value="debug_off_preview"' not in body
    assert "debug-off-reason" not in body and "debug-allow-reason" not in body
    assert "Turn debug logging off in every service now" not in body
    assert 'data-debug-status="set"' in body
    assert "Debug logging was turned off by admin@example.org at" in body
    assert f'<time datetime="{NOW.isoformat()}" data-local-instant>' in body
    assert 'data-debug-switch="set"' in body
    assert "The setting on the server still says “on”." in body
    # Once no service reports debug logging, the line still says who and when.
    quiet = debug_page(switch=switch, debug=False)
    assert "Debug logging was turned off by admin@example.org at" in quiet
    assert 'data-debug-switch="set"' in quiet
    # No switch and no service in debug form: the plain status line only.
    unset = debug_page(debug=False)
    assert 'value="debug_off_preview"' not in unset
    assert "debug-off-reason" not in unset
    assert 'data-debug-status="off"' in unset
    assert "Debug logging is off in every service that reports." in unset
    assert "Turn debug logging off in every service now" not in unset
    # The controls' target waits while the pointer is over the grid, since
    # its states differ in height.
    target = '<div data-live-mirror-target="debug-off-button" data-live-mirror-hold>'
    assert target in body and target in unset


def test_a_cleared_switch_is_named_only_while_debug_logging_is_back():
    """The operator's clear is stated while it matters, not forever."""
    cleared = DebugSwitchStatus(
        set_at=NOW - timedelta(hours=2), cleared_at=NOW, cleared_by="operator"
    )
    body = debug_page(switch=cleared)
    assert "The server operator cleared the debug-off switch at" in body
    assert 'value="debug_off_preview"' in body
    assert "cleared the debug-off switch" not in debug_page(switch=cleared, debug=False)


def debug_off_answer(**result):
    """Turn off debug logging's review dialog fragment for one step's result."""
    return render_to_string(
        "stewardship/system-health-debug-off-review.html",
        {
            "health": health(
                processes=group_processes([row(debug_logging=True)], NOW),
                debug_switch=DebugSwitchStatus(
                    set_at=NOW, cleared_at=None, cleared_by=None
                ),
            ),
            "debug_actor": "admin@example.org",
            "poll_interval": 10000,
            "debug_off": result,
        },
    )


def test_the_debug_off_confirmation_and_each_refusal_answer_the_dialog():
    """The preview is one sentence naming the services with debug logging on,
    never the fixed bullets the About panel holds; Apply's answer draws the
    region again, with its status line; each refusal is marked for the dialog."""
    preview = DebugOffPreview(key="k-1", processes=("the web portal",))
    text = debug_off_answer(preview=preview)
    assert (
        '<div data-review-answer data-review-done="Debug logging turned off.">'
    ) in text
    assert (
        '<p id="debug-off-review-summary">This turns debug logging off now in the'
        " services that have it on (the web portal), without restarting them,"
        " until the debug-off switch is cleared.</p>"
    ) in text
    assert 'name="key" value="k-1" data-review-preview' in text
    for words in ("Lines already written", "still says", "Confirm: turn off"):
        assert words not in text, words
    quiet = debug_off_answer(preview=DebugOffPreview(key="k-1", processes=()))
    assert "No service reports debug logging right now" in quiet
    done = debug_off_answer(requested=SimpleNamespace(set_at=NOW), created=True)
    assert 'id="debug-off"' in done and "data-review-answer" not in done
    assert 'data-debug-status="set"' in done
    for refused, words in (
        ("signed_out", "Your sign-in has ended"),
        ("busy", "Debug logging has already been turned off"),
        ("denied", "The server refused to turn off debug logging"),
        ("invalid", "That request could not be read."),
    ):
        answer = debug_off_answer(refused=refused)
        assert answer.strip().startswith("<div data-review-refusal>"), refused
        assert f'data-debug-off-refused="{refused}"' in answer
        assert words in answer, refused


# ------------------------------------------------- accept this change once

FAILED = (
    DropCount("family", 1084, 612, 25, True),
    DropCount("member", 3000, 2900, 25, False),
    DropCount("email_eligible_families", 900, 500, 25, True),
)
ACCEPTANCE = UUID("00000000-0000-4000-8000-0000000000a5")
# The refused attempt the panel shows.
REFUSED_ATTEMPT = UUID("00000000-0000-4000-8000-0000000000a6")
# The problem that refusal opened, and an unrelated one.
DROP_PROBLEM = Problem("source_destructive_change", at=NOW)
LATE_PROBLEM = Problem("source_late", at=NOW)


def accepted(*, live=True):
    """An acceptance of the refusal shown, given at NOW."""
    return DropAcceptanceStatus(
        id=ACCEPTANCE, created_at=NOW, expires_at=NOW + timedelta(hours=24), live=live
    )


def accept_page(
    counts=FAILED,
    acceptance=None,
    actor="admin@example.org",
    request=None,
    problems=(),
    **values,
):
    """Render the dashboard, whose ParishSoft refresh tile holds the Accept
    this change once region under the refusal.

    ``values`` are the view's other context (a step's ``accept`` result, the
    page's ``status_url``).
    """
    context = {
        "health": health(
            refused_at=NOW,
            refused_counts=counts,
            drop_acceptance=acceptance,
            problems=problems,
        ),
        "pause": None,
        "accept_actor": actor if acceptance is not None and acceptance.live else None,
        "refused_attempt": REFUSED_ATTEMPT if counts else None,
        "poll_interval": 10000,
    } | values
    return whole(context, request=request)


def test_which_refusals_can_be_accepted_once():
    """Open only for a refusal with a failing count, no acceptance yet and
    Families and Members in the load; otherwise the reason it cannot be."""
    assert health().accept_state == "none"
    assert health(refused_counts=FAILED).accept_state == "open"
    assert health(refused_counts=FAILED, drop_acceptance=accepted()).accept_state == (
        "accepted"
    )
    lapsed = health(refused_counts=FAILED, drop_acceptance=accepted(live=False))
    assert lapsed.accept_state == "lapsed"
    empty = (DropCount("family", 1084, 0, 25, True),)
    assert health(refused_counts=empty).accept_state == "empty"
    no_members = (*FAILED[:1], DropCount("member", 3000, 0, 25, True))
    assert health(refused_counts=no_members).accept_state == "empty"


def test_how_far_a_count_fell_is_rounded_up():
    """Rounded up, so a count past the limit never reads as the limit."""
    assert DropCount("family", 1000, 749, 25, True).fell_percent == 26
    assert DropCount("family", 1084, 612, 25, True).fell_percent == 44
    assert DropCount("family", 1000, 1000, 25, False).fell_percent is None
    assert DropCount("family", 1000, 1200, 25, False).fell_percent is None
    assert DropCount("family", None, 10, 25, False).fell_percent is None
    assert DropCount("family", 0, 0, 25, True).fell_percent is None


def test_accept_this_change_once_is_offered_for_an_open_refusal():
    """The button posts the preview step in place; help is in a toggletip."""
    body = accept_page()
    assert 'value="accept_preview"' in body
    assert 'data-in-place="accept-preview"' in body
    assert 'action="/admin/system/health/#accept-change"' in body
    assert '<template data-live-mirror="accept-offer">' in body
    assert 'data-live-mirror-target="accept-offer"' in body
    assert 'aria-controls="accept-change-intro-tip"' in body
    assert "accepted once with Accept this change once just below" in body
    assert "reload System health" not in body
    # The emergency path stays the operator's, named in the help.
    assert "the server operator can still let a change through" in body


def test_the_accept_region_sits_right_under_the_refusal():
    """In the ParishSoft refresh tile's details, directly after its problems,
    which end with the refused change's counts (#1214), outside the polled
    region; its heading is a subheading of the tile's. The polled copy of
    its section carries no CSRF token, so polls compare equal; the page's
    own copy does. With no refusal only the empty region and its mirror
    target are drawn, for a poll to fill (batch 24a)."""
    import re

    from django.test import RequestFactory

    request = RequestFactory().get("/admin/system/health/")
    region, tiles = page(
        {
            "health": health(refused_at=NOW, refused_counts=FAILED),
            "refused_attempt": REFUSED_ATTEMPT,
            "status_url": "/admin/system/health/status/",
        },
        request=request,
    )
    details = tiles[tiles.index('id="health-source-details"') :]
    before, after = details.split('<div data-live-keyed="accept-change">', 1)
    # The refusal's counts end the problems (their notice's body, the notice
    # and the problems' target close after them), then at once the region.
    assert before.rstrip().endswith(
        "</tbody></table></div>\n</div>\n</div></div>\n</div>"
    )
    assert "data-refused-change" in before
    assert after.startswith(
        '<div id="accept-change" data-in-place-region>'
        '<div data-live-mirror-target="accept-offer" data-live-mirror-hold>'
        '<section class="panel" aria-labelledby="accept-change-heading">'
    )
    assert '<h3 id="accept-change-heading">Accept this change once</h3>' in after
    assert tiles.count('id="accept-change"') == 1
    assert 'id="accept-change"' not in region
    token = r'name="csrfmiddlewaretoken" value="([^"]*)"'
    assert re.search(token, section(tiles, 'id="accept-change"')).group(1)
    polled = region[region.index('<template data-live-mirror="accept-offer">') :]
    assert re.search(token, polled).group(1) == ""
    # The region names the refusal shown, for an open preview's check.
    assert f'data-live-key-value="{REFUSED_ATTEMPT}"' in region
    # With no refusal nothing is drawn: the region and its target are empty,
    # and so is the polled copy, until a poll shows a refusal.
    empty = accept_page(counts=())
    assert (
        '<div id="accept-change" data-in-place-region>'
        '<div data-live-mirror-target="accept-offer" data-live-mirror-hold></div>'
    ) in empty
    assert '<template data-live-mirror="accept-offer"></template>' in empty
    shown = empty[: empty.index('<template data-live-mirror="accept-button">')]
    shown += empty[empty.index('<template data-live-mirror="backup-now-button">') :]
    assert "accept-change-heading" not in shown
    assert "data-accept-state" not in shown
    assert 'data-live-key="accept-change" data-live-key-value=""' in empty
    assert "data-refused-change" not in empty


def test_no_accept_section_while_parishsoft_is_healthy():
    """A healthy ParishSoft refresh has nothing to accept, so neither the
    page nor the polled copy draws Accept this change once (batch 24a)."""
    region, tiles = page({"health": health()})
    assert '<template data-live-mirror="accept-offer"></template>' in region
    assert "Accept this change once" not in tiles
    assert "accept-change-heading" not in tiles
    assert "data-accept-state" not in tiles
    assert 'value="accept_preview"' not in tiles


def test_an_accepted_refusal_is_listed_but_not_counted():
    """Accepted once, the refusal's problem says by whom and that the next
    full refresh is awaited, and no longer counts as needing attention;
    every other problem still does (#530)."""
    both = (LATE_PROBLEM, DROP_PROBLEM)
    open_ = health(refused_counts=FAILED, problems=both)
    assert open_.attention == both
    done = health(refused_counts=FAILED, problems=both, drop_acceptance=accepted())
    assert done.attention == (LATE_PROBLEM,)
    assert dashboard(done).announcement == (
        "System health: 1 warning (ParishSoft refresh)."
    )
    alone = health(
        refused_counts=FAILED, problems=(DROP_PROBLEM,), drop_acceptance=accepted()
    )
    assert alone.attention == ()
    assert dashboard(alone).announcement == "System health: all working."
    # A lapsed acceptance is not an answer: the refusal counts again.
    lapsed = health(
        refused_counts=FAILED,
        problems=(DROP_PROBLEM,),
        drop_acceptance=accepted(live=False),
    )
    assert lapsed.attention == (DROP_PROBLEM,)

    def source(body):
        """The ParishSoft refresh tile's summary row."""
        return section(body, 'id="health-source"')

    body = accept_page(acceptance=accepted(), problems=both)
    assert "health-counted status-warning" in source(body)
    line = body[body.index('data-problem="source_destructive_change"') :]
    line = line[: line.index("</li>")]
    assert "data-problem-handled" in line and "notice-danger" not in line
    assert (
        "The refused ParishSoft change was accepted once by admin@example.org; "
        "waiting for the next full refresh." in line
    )
    assert "refused because some counts fell too far" not in line
    body = accept_page(acceptance=accepted(), problems=(DROP_PROBLEM,))
    assert "health-counted status-working" in source(body)
    assert 'data-problem="source_destructive_change"' in body
    # Not yet accepted: the refusal's own sentence, counted as an error.
    body = accept_page(problems=(DROP_PROBLEM,))
    assert "health-counted status-error" in source(body)
    assert "refused because some counts fell too far" in body


def test_the_preview_and_the_panel_name_the_refusal():
    """The refusal notice and the kept element name the refusal shown; the
    preview names the one it reviews, with a reserved line and a Confirm
    that live-status-v1.js holds once they differ."""
    preview = AcceptPreview(
        token="signed", attempt_id=uuid4(), refused_at=NOW, counts=FAILED
    )
    body = accept_page(accept={"preview": preview})
    assert f'data-refused-attempt="{REFUSED_ATTEMPT}"' in body
    assert f'data-live-key-value="{REFUSED_ATTEMPT}"' in body
    region = section(body, 'id="accept-change"')
    assert f'data-live-keep-for="{preview.attempt_id}"' in region
    assert (
        '<p class="reserve-lines-wrap" role="status" data-live-stale-note='
        '"This changed since you looked; review it again."></p>' in region
    )
    confirm = region[: region.index("Confirm: accept this change once")]
    assert "data-live-stale-holds" in confirm[confirm.rindex("<button") :]
    # No refusal shown: the key is empty, so any open preview is stale.
    assert 'data-live-key-value=""' in accept_page(counts=())


def test_an_acceptance_greys_the_button_with_who_when_and_until_when():
    """Who accepted, when and when it expires, in browser-local time, and
    that the next full refresh will use it."""
    body = accept_page(acceptance=accepted())
    assert 'value="accept_preview"' not in body
    assert 'disabled aria-describedby="accept-change-reason"' in body
    assert 'data-accept-state="accepted"' in body
    assert "Accepted by admin@example.org at" in body
    assert f'<time datetime="{NOW.isoformat()}" data-local-instant>' in body
    expires = (NOW + timedelta(hours=24)).isoformat()
    assert f'<time datetime="{expires}" data-local-instant>' in body
    assert "The next full refresh will use it" in body


def unacceptable_page(*, acceptance=None, counts=FAILED, problems=(DROP_PROBLEM,)):
    """``(region, tiles)`` for a refusal that cannot be accepted, rendered
    as the page draws it, with the refusal's problem open by default."""
    return page(
        {
            "health": health(
                refused_at=NOW,
                refused_counts=counts,
                drop_acceptance=acceptance,
                problems=problems,
            ),
            "refused_attempt": REFUSED_ATTEMPT,
        }
    )


def assert_no_accept_section(region, tiles):
    """Neither the page's tile nor the polled copy draws Accept this change
    once: the region and its mirror target stay empty (2026-10-15)."""
    assert (
        '<div id="accept-change" data-in-place-region>'
        '<div data-live-mirror-target="accept-offer" data-live-mirror-hold></div>'
    ) in tiles
    assert '<template data-live-mirror="accept-offer"></template>' in region
    assert "accept-change-heading" not in tiles
    assert "data-accept-state" not in tiles
    assert 'value="accept_preview"' not in tiles
    assert "accepted once with Accept this change once" not in tiles


def test_a_lapsed_acceptance_draws_no_section_and_says_why():
    """A refusal is accepted once: once its acceptance lapsed unused there is
    nothing to accept, so no section is drawn, and the problem line says
    when it was accepted, why it cannot be again, and links Refresh now's
    page for a new refusal (Administrator, 2026-10-15)."""
    region, tiles = unacceptable_page(acceptance=accepted(live=False))
    assert_no_accept_section(region, tiles)
    line = tiles[tiles.index('data-problem="source_destructive_change"') :]
    line = line[: line.index("data-refused-change")]
    assert 'data-accept-unavailable="lapsed"' in line
    assert "It was accepted once at" in line
    assert f'<time datetime="{NOW.isoformat()}" data-local-instant>' in line
    assert "the acceptance ended before a full refresh used it" in line
    assert (
        "refused too until the drop is fixed in ParishSoft; Refresh now gets a "
        "new refusal to review and accept." in line
    )
    assert 'href="/admin/parish/parishsoft-refresh/"' in line
    # The polled copy of the problems says the same, so a poll keeps it.
    assert 'data-accept-unavailable="lapsed"' in region
    # With the problem no longer open, the counts' own notice says why.
    region, tiles = unacceptable_page(acceptance=accepted(live=False), problems=())
    assert_no_accept_section(region, tiles)
    assert 'data-accept-unavailable="lapsed"' in tiles
    assert "Accept this change once just below" not in tiles


def test_an_empty_load_draws_no_section_and_says_why():
    """Refused at any setting, by design: no section, and the problem line
    says it can never be accepted (Administrator, 2026-10-15)."""
    for counts in (
        (DropCount("family", 1084, 0, 25, True),),
        (DropCount("member", 3000, 0, 25, True),),
    ):
        region, tiles = unacceptable_page(counts=counts)
        assert_no_accept_section(region, tiles)
        line = tiles[tiles.index('data-problem="source_destructive_change"') :]
        line = line[: line.index("data-refused-change")]
        assert 'data-accept-unavailable="empty"' in line
        assert "can never be accepted" in line
        assert 'href="/admin/parish/parishsoft-refresh/"' in line


def test_home_keeps_the_refusal_sentence_for_an_unacceptable_refusal():
    """Home has no ``health``, so it keeps the refusal's own sentence; the
    reason is the System health page's (slice 7 reworks Home)."""
    body = render_to_string(
        "stewardship/system-health-problem.html", {"problem": DROP_PROBLEM}
    )
    assert "data-accept-unavailable" not in body
    assert "refused because some counts fell too far" in body


def test_a_step_result_stays_when_the_refusal_cannot_be_accepted():
    """A step's result is the Administrator's own answer, so it stays; in
    place of the button one line points at the problem line's reason."""
    body = accept_page(
        acceptance=accepted(live=False),
        problems=(DROP_PROBLEM,),
        accept={"refused": "busy"},
    )
    region = section(body, 'id="accept-change"')
    assert 'data-accept-refused="changed"' in region
    assert 'data-accept-state="lapsed"' in region
    assert "This refusal cannot be accepted; the refused change above says why." in (
        region
    )
    assert "<button" not in region
    # Its height changes with the state, so it waits while the pointer is
    # over the grid, as the problems do.
    assert (
        '<div data-live-mirror-target="accept-button" data-live-mirror-hold>' in region
    )


def test_the_preview_lists_the_counts_and_waits_for_the_tick_box():
    """Every count with before, after and how far it fell, the failing ones
    marked; Confirm waits for "I checked this in ParishSoft"."""
    preview = AcceptPreview(
        token="signed-binding", attempt_id=uuid4(), refused_at=NOW, counts=FAILED
    )
    body = accept_page(accept={"preview": preview})
    region = body[body.index('id="accept-change"') :]
    assert region.count("data-accept-failed") == 2
    for words in (
        "Families with an email address",
        "1,084",
        "612",
        "44%",
        "Fell too far (more than 25%)",
        "Within the limit",
        "Records missing from ParishSoft leave the campaign",
        "Confirming also asks for a full refresh now.",
        "I checked this in ParishSoft, and the change is real.",
        "Confirm: accept this change once",
    ):
        assert words in region, words
    assert 'name="token" value="signed-binding"' in region
    assert 'name="checked" value="yes" required data-acknowledgment' in region
    assert 'value="accept_confirm"' in region and 'value="accept_cancel"' in region
    assert 'aria-controls="accept-change-rules-tip"' in region
    # The preview replaces the region's button, so a poll cannot discard it.
    assert "data-live-mirror-target" not in section(body, 'id="accept-change"')


def test_the_preview_lists_example_families_under_each_failing_count():
    """PR 5c: name and Family DUID under the failing count; a failing
    Family, Member or contact count without examples says none could be
    recorded; a passing count, or a ministry count, lists nothing."""
    counts = (*FAILED, DropCount("ministry", 40, 20, 25, True))
    preview = AcceptPreview(
        token="signed-binding",
        attempt_id=uuid4(),
        refused_at=NOW,
        counts=counts,
        examples={"family": ((1201, "Example, Ann & Bob"), (1202, "Sample, Carol"))},
    )
    body = accept_page(accept={"preview": preview})
    region = body[body.index('id="accept-change"') :]
    family = region[region.index('data-accept-examples="family"') :]
    family = family[: family.index("</table>")]
    assert "Examples to check in ParishSoft:" in family
    # The name is escaped, and the DUID has its own column.
    assert '<td>Example, Ann &amp; Bob</td><td class="numeric">1201</td>' in family
    assert '<td>Sample, Carol</td><td class="numeric">1202</td>' in family
    email = region[region.index('data-accept-examples="email_eligible_families"') :]
    assert "No example Families are available for this count." in email
    assert 'data-accept-examples="member"' not in region
    assert 'data-accept-examples="ministry"' not in region
    assert 'aria-controls="accept-change-examples-tip"' in region
    assert "deleted when the change is accepted" in region


@pytest.mark.parametrize(
    "failed, said",
    [
        ({"roster"}, True),
        *(({"roster", other}, False) for other in ("family", "member", "ministry")),
        ({"roster", "valid_email_contacts"}, False),
        ({"family"}, False),
    ],
)
def test_memberships_alone_get_a_sentence_on_what_to_compare(failed, said):
    """The day after many memberships end, only their count falls too far (#4239).
    The sentence sends the reader to the end dates first, since a real loss looks
    the same, and leaves the tick box empty and required."""
    preview = AcceptPreview(
        token="signed-binding",
        attempt_id=uuid4(),
        refused_at=NOW,
        counts=tuple(
            DropCount(
                measure, 1600, 900 if measure in failed else 1600, 25, measure in failed
            )
            for measure in (
                "family",
                "member",
                "ministry",
                "roster",
                "valid_email_contacts",
            )
        ),
    )
    region = section(accept_page(accept={"preview": preview}), 'id="accept-change"')
    assert ("data-accept-memberships" in region) is said
    assert ("compare the missing ones with their end dates" in region) is said
    assert ("the After count is about what should be left" in region) is said
    unknown = replace(
        preview, counts=(replace(preview.counts[0], before=None), *preview.counts[1:])
    )
    assert not unknown.only_memberships
    [box] = re.findall(r'<input type="checkbox"[^>]*>', region)
    attributes = re.sub(r'"[^"]*"', "", box).strip("<>").split()
    assert "required" in attributes and "checked" not in attributes
    assert "is expected" not in region
    # The sentence names the count as the table does.
    assert "Ministry roster entries</th>" in region


def test_the_memberships_sentence_gives_the_number_to_compare_after_with():
    """How many had an end date that had passed, and so what is left (#4463)."""
    preview = AcceptPreview(
        token="signed-binding",
        attempt_id=uuid4(),
        refused_at=NOW,
        counts=(DropCount("roster", 1600, 390, 25, True),),
        ended=EndedMemberships(1580, 1190, date(2026, 7, 1)),
    )
    region = section(accept_page(accept={"preview": preview}), 'id="accept-change"')
    assert (
        "The data in use has 1,580. On July 1, 2026, when the refresh was refused, the "
        "end date of 1,190 of them had passed, so about 390 should be left."
    ) in region
    plain = replace(preview, ended=None)
    region = section(accept_page(accept={"preview": plain}), 'id="accept-change"')
    assert "The data in use has" not in region


def test_a_change_accepted_in_vain_names_what_fell_since():
    """Under the refused counts, with both numbers and what to do (#4463)."""
    fell = DropCount("valid_email_contacts", 330, 321, 25, False)
    model = health(
        refused_at=NOW,
        refused_counts=(*FAILED, fell),
        problems=(DROP_PROBLEM,),
        fell_since=((fell, 322),),
    )
    body = whole({"health": model, "refused_attempt": REFUSED_ATTEMPT})
    [line] = set(re.findall(r"<p data-fell-since>(.*?)</p>", body))
    assert "wasn't used" in line
    assert "Valid email addresses: 322 accepted, then 321." in line
    assert f'<a href="{reverse("admin:source_refresh")}">Refresh from' in line
    assert "data-fell-since" not in accept_page(problems=(DROP_PROBLEM,))


@pytest.mark.parametrize("state", ["open", "accepted", "lapsed", "empty"])
def test_what_fell_since_is_named_only_while_there_is_something_to_accept(state):
    """The line says to accept this refusal. Once that is done, ran out or can't
    be, it would contradict the words above it (#4463)."""
    fell = DropCount("member", 330, 0 if state == "empty" else 321, 25, False)
    given = state in {"accepted", "lapsed"}
    acceptance = accepted(live=state == "accepted") if given else None
    model = health(
        refused_at=NOW,
        refused_counts=(*FAILED, fell),
        problems=(DROP_PROBLEM,),
        fell_since=((fell, 322),),
        drop_acceptance=acceptance,
    )
    assert model.accept_state == state
    body = whole({"health": model, "refused_attempt": REFUSED_ATTEMPT})
    assert ("data-fell-since" in body) is (state == "open")
    if state == "open":
        assert "If this refusal is more than an hour or two old, choose Refresh" in body


def test_the_examples_help_shows_only_when_a_failing_count_gets_examples():
    """A refusal whose only failing count is a ministry count lists no
    examples, so the page does not explain them."""
    preview = AcceptPreview(
        token="signed-binding",
        attempt_id=uuid4(),
        refused_at=NOW,
        counts=(
            DropCount("family", 1084, 1000, 25, False),
            DropCount("ministry", 40, 20, 25, True),
        ),
    )
    body = accept_page(accept={"preview": preview})
    region = body[body.index('id="accept-change"') :]
    assert "data-accept-examples" not in region
    assert "accept-change-examples-tip" not in region
    assert "example Families show where to look" not in region


@pytest.mark.parametrize(
    ("refused", "marker", "words"),
    [
        ("signed_out", "signed_out", "Your sign-in has ended"),
        ("busy", "changed", "This changed since you looked; review it again."),
        ("denied", "denied", "The server refused this acceptance"),
        ("invalid", "invalid", "or the box was not ticked"),
    ],
)
def test_each_refusal_reads_in_the_region(refused, marker, words):
    """Never the database's words: "no longer the newest" is "changed"."""
    body = accept_page(accept={"refused": refused})
    region = body[body.index('id="accept-change"') :]
    assert f'data-accept-refused="{marker}"' in region
    assert words in region
    assert "no longer the newest" not in region


def test_the_confirmation_says_a_full_refresh_was_requested():
    """Or, when it could not be, that the next full refresh uses it."""
    done = accept_page(
        acceptance=accepted(),
        accept={"requested": SimpleNamespace(), "created": True, "refresh": uuid4()},
    )
    assert "data-accept-done" in done and "A full refresh was requested" in done
    assert "Accepted by admin@example.org at" in done
    missed = accept_page(
        acceptance=accepted(),
        accept={"requested": SimpleNamespace(), "created": True, "refresh": None},
    )
    assert "A full refresh could not be requested right now" in missed
    assert "the acceptance stands" in missed
    assert "Nothing was accepted" not in missed


def test_the_binding_is_the_reviewers_own_and_unaltered(settings, monkeypatch):
    """An altered binding or another Administrator's is invalid; an expired
    one is "changed" (review it again)."""
    from django.core import signing

    from parishkit.stewardship import system_health
    from parishkit.stewardship.storage import StaleRecordError

    actor = SimpleNamespace(identity=uuid4())
    key, attempt = uuid4(), uuid4()
    token = system_health._sign(actor, key, attempt, FAILED)
    found = system_health._unsign(actor, token)
    assert found[:2] == (key, attempt)
    assert found[2]["family"] == {"before": 1084, "after": 612, "failed": True}
    with pytest.raises(ValueError):
        system_health._unsign(actor, token + "x")
    with pytest.raises(ValueError):
        system_health._unsign(SimpleNamespace(identity=uuid4()), token)
    with pytest.raises(ValueError):
        system_health._unsign(actor, signing.dumps({"key": "x"}, salt="other"))
    monkeypatch.setattr(system_health, "ACCEPT_MAX_AGE", -1)
    with pytest.raises(StaleRecordError):
        system_health._unsign(actor, token)


def test_the_binding_lasts_the_shared_preview_lifetime():
    """Fifteen minutes, as every configuration-change preview."""
    from parishkit.stewardship import system_health
    from parishkit.stewardship.web.refusals import PREVIEW_MAX_AGE

    assert system_health.ACCEPT_MAX_AGE == PREVIEW_MAX_AGE == 15 * 60


SET = DebugSwitchStatus(set_at=NOW, cleared_at=None, cleared_by=None)


def test_allow_debug_logging_again_is_offered_only_in_testing_while_set():
    """Testing with the switch set: the button posts the preview to its
    review dialog (#1356), and the polled copy carries it. Otherwise it is
    not drawn at all (Administrator, 2026-10-15): never in Production, nor
    without a switch."""
    body = debug_page(switch=SET, debug=False, mode="testing")
    assert 'value="debug_allow_preview"' in body
    assert 'data-review-open="debug-allow-review"' in body
    assert "data-in-place=" not in section(body, 'id="debug-off"')
    page = (TEMPLATES / "system-health.html").read_text()
    assert 'dialog_id="debug-allow-review"' in page
    assert 'apply_action="debug_allow_confirm"' in page
    assert 'describedby="debug-allow-review-summary"' in page
    assert 'translate "Allow debug logging again?" as debug_allow_title' in page
    assert body.count('value="debug_allow_preview"') == 2  # region and mirror
    assert "In Testing, Allow debug logging again on this page clears" in body
    production = debug_page(switch=SET, debug=False)
    assert 'value="debug_allow_preview"' not in production
    assert ">Allow debug logging again<" not in production
    assert "debug-allow-reason" not in production
    # The status line's toggletip says only the server operator clears it.
    assert "using pk-stewardship debug-off-clear; this page cannot." in production
    unset = debug_page(mode="testing")
    assert 'value="debug_allow_preview"' not in unset
    assert ">Allow debug logging again<" not in unset
    assert "The debug-off switch is not set." not in unset


def debug_allow_answer(**result):
    """Allow debug logging again's review dialog fragment for one result."""
    cleared = DebugSwitchStatus(
        set_at=NOW - timedelta(hours=1), cleared_at=NOW, cleared_by="administrator"
    )
    return render_to_string(
        "stewardship/system-health-debug-allow-review.html",
        {
            "health": health(debug_switch=cleared, mode="testing"),
            "debug_actor": None,
            "poll_interval": 10000,
            "debug_off": {"allow": True} | result,
        },
    )


def test_the_allow_confirmation_result_and_refusals_answer_the_dialog():
    """Allow debug logging again's preview is one sentence that keeps the
    personal-information caution, never the switch's set time the page
    shows; Apply's answer draws Turn off debug logging's region again; each
    refusal is marked for the dialog, in its own words."""
    preview = DebugAllowPreview(key="k-2", set_at=NOW)
    text = debug_allow_answer(preview=preview)
    assert (
        '<div data-review-answer data-review-done="Debug logging allowed again.">'
    ) in text
    assert (
        '<p id="debug-allow-review-summary">This clears the debug-off switch:'
        " within about a minute, services started with debug logging on log in"
        " debug form again, which can record Families' personal"
        " information.</p>"
    ) in text
    assert 'name="key" value="k-2" data-review-preview' in text
    assert "set at" not in text and NOW.isoformat() not in text
    assert "Confirm: allow debug logging again" not in text
    done = debug_allow_answer(allowed=SimpleNamespace(cleared_at=NOW), created=True)
    assert 'id="debug-off"' in done and "data-review-answer" not in done
    for refused, words in (
        ("signed_out", "Your sign-in has ended"),
        ("busy", "The debug-off switch is no longer set"),
        ("production", "In Production only the server operator can clear"),
        ("denied", "The server refused to allow debug logging again"),
        ("invalid", "That request could not be read."),
    ):
        answer = debug_allow_answer(refused=refused)
        assert answer.strip().startswith("<div data-review-refusal>"), refused
        assert f'data-debug-allow-refused="{refused}"' in answer
        assert words in answer, refused


# ------------------------------------- the ParishSoft refresh tile (slice 4)


def source_said(model, **context):
    """The ParishSoft refresh tile's counted summary row text, without markup."""
    tile = section(whole({"health": model} | context), 'id="health-source"')
    counted = tile.split('class="health-said">', 1)[1].split("</span>", 1)[0]
    return re.sub(r"<[^>]+>", "", counted).strip()


def test_the_source_summary_names_the_first_that_holds():
    """Each Working summary in SOURCE_SUMMARIES's order: an accepted refusal
    outranks a hold, a hold catching up after its send outranks one still
    held, a hold a running refresh, a running refresh a go-live's hold
    (#3793), and the data's age with the connection comes only when nothing
    else holds."""
    before = NOW - timedelta(hours=2)
    until = NOW + timedelta(hours=1)
    working = Connection("working", NOW)

    def status(**values):
        """A refresh status with data as of ``before`` and these values."""
        running = values.pop("running", False)
        return FullRefreshStatus(
            before, None, running, data_as_of=before, connection=working, **values
        )

    cases = [
        (
            health(
                refresh=status(held_for_send=True, resume_at=until, running=True),
                refused_counts=FAILED,
                problems=(DROP_PROBLEM,),
                drop_acceptance=accepted(),
            ),
            "accepted",
            "Change accepted once; waiting for the next full refresh",
        ),
        (
            health(
                refresh=status(
                    held_for_send=True,
                    out_of_date=True,
                    overdue_at=before,
                    resume_at=until,
                    running=True,
                )
            ),
            "held",
            f"Refreshes held during the email send until about {until.isoformat()}",
        ),
        (
            health(
                refresh=status(
                    held_for_send=True,
                    catching_up=True,
                    out_of_date=True,
                    overdue_at=before,
                    # The resume time has passed, so it is never named.
                    resume_at=NOW - timedelta(minutes=5),
                    running=True,
                )
            ),
            "catching_up",
            "Catching up after the email send",
        ),
        (
            health(refresh=status(running=True, go_live_hold_end=until)),
            "running",
            "Full refresh running",
        ),
        (
            # A send holds the refresh too; the go-live's hold is named.
            health(
                refresh=status(
                    held_for_send=True, resume_at=until, go_live_hold_end=until
                )
            ),
            "go_live",
            f"Data as of {before.isoformat()}; scheduled refreshes held while "
            "the site goes live",
        ),
        (
            health(
                refresh=FullRefreshStatus(None, None, False, go_live_hold_end=until)
            ),
            "go_live",
            "Scheduled refreshes held while the site goes live",
        ),
        (
            health(refresh=status()),
            "data",
            f"Data as of {before.isoformat()}; connection working",
        ),
        (
            health(refresh=FullRefreshStatus(None, None, False)),
            "none",
            "No ParishSoft data yet",
        ),
    ]
    assert {kind for _, kind, _ in cases} == set(SOURCE_SUMMARIES)
    for model, kind, words in cases:
        assert model.source_summary.kind == kind
        assert dashboard(model).tiles[1].state == "working", kind
        assert source_said(model) == words, kind
    assert health(refresh=None).source_summary.kind == "none"
    # A lapsed acceptance is no answer: the refusal counts again, so the
    # summary is the refusal's own words.
    lapsed = health(
        refused_counts=FAILED,
        problems=(DROP_PROBLEM,),
        drop_acceptance=accepted(live=False),
    )
    assert lapsed.source_summary.kind != "accepted"
    assert dashboard(lapsed).tiles[1].state == "error"


def test_the_source_summary_states_the_connection_line():
    """The data's age carries the connection line's state in words, or
    nothing when the status has none."""
    since = NOW - timedelta(hours=5)

    def said(connection):
        """The summary for data as of NOW with this connection."""
        refresh = FullRefreshStatus(
            NOW, None, False, data_as_of=NOW, connection=connection
        )
        return source_said(health(refresh=refresh))

    stamp = NOW.isoformat()
    assert said(Connection("not_checked", since)) == (
        f"Data as of {stamp}; connection not checked since {since.isoformat()}"
    )
    assert said(Connection("unknown")) == (
        f"Data as of {stamp}; connection not checked yet"
    )
    assert said(Connection("failing", since)) == (
        f"Data as of {stamp}; connection failing since {since.isoformat()}"
    )
    assert said(None) == f"Data as of {stamp}"


def test_source_summary_times_are_browser_local_clock_times():
    """ "Data as of 6:02 AM": a clock time today, the full date otherwise,
    never a zone label."""
    refresh = FullRefreshStatus(
        NOW, None, False, data_as_of=NOW, connection=Connection("working", NOW)
    )
    tile = section(whole({"health": health(refresh=refresh)}), 'id="health-source"')
    assert (
        f'<time datetime="{NOW.isoformat()}" data-local-instant data-time-only '
        "data-time-day>" in tile
    )
    assert "UTC" not in tile


def source_details(body):
    """The ParishSoft refresh tile's details band, up to the next tile."""
    start = body.index('id="health-source-details"')
    return body[start : body.index('id="health-backups"', start)]


def test_the_refusal_holds_its_counts_and_ends_the_problems():
    """The refused change's item holds the counts table and comes after the
    other problems and the unknown WorkGroup, so Accept this change once
    follows the counts directly; its explanations sit in a toggletip and
    the page drops the item's self-link."""
    listed = (
        DROP_PROBLEM,
        LATE_PROBLEM,
        Problem("source_tenant_mismatch", at=NOW),
        Problem("source_retention_failing", at=NOW),
    )
    listed += (Problem("workgroup_missing", workgroup="No reminders"),)
    model = health(refused_at=NOW, refused_counts=FAILED, problems=listed)
    (_, source, *_) = dashboard(model).tiles
    assert [part.problem.kind for part in source.listed] == [
        "source_late",
        "source_tenant_mismatch",
        "source_retention_failing",
        "workgroup_missing",
    ]
    assert source.refusal.problem == DROP_PROBLEM
    details = source_details(
        tiles({"health": model, "refused_attempt": REFUSED_ATTEMPT})
    )
    order = re.findall(r'data-problem="([a-z_]+)"', details)
    assert order == [
        "source_late",
        "source_tenant_mismatch",
        "source_retention_failing",
        "workgroup_missing",
        "source_destructive_change",
    ]
    item = details[details.index('data-problem="source_destructive_change"') :]
    item, after = item.split("</li>", 1)
    assert "data-refused-change" in item and "Families with an email address" in item
    assert after.lstrip().startswith(
        '</ul>\n\n</div>\n<div data-live-keyed="accept-change">'
    )
    # The WorkGroup item matches its tile's Warning, with its setting's link.
    workgroup = details[details.index('data-problem="workgroup_missing"') :]
    workgroup = workgroup[: workgroup.index("</li>")]
    assert (
        '<li class="notice notice-warning" data-problem="workgroup_missing"' in details
    )
    assert "Check the No-reminders WorkGroup setting" in workgroup
    # A missing name keeps the set applied before (#1305).
    assert (
        "Until a refresh finds it, only the Families skipped before stay skipped."
    ) in workgroup
    # Said once: the sentence states the refusal and what to do.
    assert details.count("refused because some counts fell too far") == 1
    assert "Check these numbers" not in details
    assert "See the counts" not in details
    tip = " ".join(tip_texts(details))
    assert "highest value over the full refreshes of the past week" in tip
    assert "the system keeps using the data it had" in tip
    assert details.count("highest value over") == 1
    assert 'aria-describedby="refused-counts-caption"' in details


def test_home_keeps_the_refusals_link_to_its_counts():
    """Home's sentence, drawn without the page's model, still links the tile."""
    line = render_to_string(
        "stewardship/system-health-problem.html", {"problem": DROP_PROBLEM}
    )
    assert 'href="/admin/system/health/#health-source">See the counts</a>' in line


def test_the_source_panel_repeats_no_problem_sentence():
    """A refused organization, old copies not removed, a failed and a late
    refresh are each said once, by the tile's problems; the panel links the
    runbook those sentences name and keeps the failure's details link."""
    task = uuid4()
    refresh = FullRefreshStatus(
        NOW - timedelta(days=1),
        NOW - timedelta(hours=1),
        False,
        failed_task_id=task,
        overdue_at=NOW - timedelta(hours=2),
        out_of_date=True,
        late_minutes=90,
    )
    model = health(
        refresh=refresh,
        incidents={
            "source_tenant_mismatch": NOW,
            "source_retention_failing": NOW,
        },
        problems=find_problems(
            mode="production",
            processes=(),
            missing=(),
            schema_current=True,
            incidents={
                "source_tenant_mismatch": NOW,
                "source_retention_failing": NOW,
            },
            refresh=refresh,
            backup_at=NOW,
            organization="St. Example Parish (1234)",
        ),
    )
    details = source_details(tiles({"health": model}))
    for words in (
        "The ParishSoft key no longer reaches St. Example Parish (1234)",
        "Old ParishSoft copies are not being removed",
        "did not finish",
        "is late",
    ):
        assert details.count(words) == 1, words
    assert "minutes late" not in details
    assert "stewardship-launch-runbooks.md#parishsoft-outage" in details
    assert f"/admin/system/background/{task}/" in details
    assert "appear after the next one" in details
    # Elsewhere the shared refresh status keeps its notices.
    shared = render_to_string(
        "stewardship/full-refresh-status.html",
        {"status": refresh, "can_view_task": True},
    )
    assert "did not finish" in shared and "minutes late" in shared
    # Without either incident, no runbook line.
    assert "parishsoft-outage" not in source_details(tiles({"health": health()}))


def test_a_failed_refresh_stays_in_the_tile_while_parishsoft_is_not_answering():
    """With the connection failing, ``source_failing`` is listed instead of
    ``source_failed``, so the panel keeps the failed refresh's own notice;
    once only the failure is listed, the panel shortens it."""
    task = uuid4()
    failed_at = NOW.replace(hour=2)

    def details(connection):
        """The ParishSoft refresh tile's details for a 2 AM failure."""
        refresh = FullRefreshStatus(
            NOW - timedelta(days=1),
            failed_at,
            False,
            failed_task_id=task,
            connection=connection,
        )
        found = find_problems(
            mode="production",
            processes=(),
            missing=(),
            schema_current=True,
            incidents={},
            refresh=refresh,
            backup_at=NOW,
        )
        model = health(refresh=refresh, problems=found)
        return model, source_details(tiles({"health": model}))

    model, failing = details(Connection("failing", failed_at))
    assert [problem.kind for problem in model.problems] == ["source_failing"]
    assert not model.failed_listed
    assert "ParishSoft refreshes have not finished since" in failing
    assert failing.count("did not finish") == 1
    # A failed reload is the family's error notice (#3100).
    assert 'class="notice notice-danger" role="status"' in failing
    assert f"/admin/system/background/{task}/" in failing
    model, failed = details(Connection("working", NOW))
    assert model.failed_listed
    assert failed.count("did not finish") == 1
    assert 'class="notice notice-danger" role="status"' not in failed
    assert f"/admin/system/background/{task}/" in failed


def test_an_organization_mismatch_is_never_said_as_could_not_be_reached():
    """A refresh refused because the key sees another organization reached
    ParishSoft: System health names the mismatch, not "ParishSoft refresh
    did not finish", though its refreshes fail (#1492). Without the mismatch,
    a failing connection is still said so."""
    failed_at = NOW.replace(hour=2)
    refresh = FullRefreshStatus(
        NOW - timedelta(days=1),
        failed_at,
        False,
        failed_task_id=uuid4(),
        connection=Connection("failing", failed_at),
    )

    def kinds(incidents):
        """The listed problem kinds for these open incidents."""
        found = find_problems(
            mode="production",
            processes=(),
            missing=(),
            schema_current=True,
            incidents=incidents,
            refresh=refresh,
            backup_at=NOW,
        )
        return [problem.kind for problem in found]

    assert kinds({"source_tenant_mismatch": NOW}) == [
        "source_failed",
        "source_tenant_mismatch",
    ]
    words = [
        Problem(kind, at=NOW).summary for kind in kinds({"source_tenant_mismatch": NOW})
    ]
    assert "ParishSoft organization does not match" in words
    # Named once the loaded organization is known (#1554); the banner keeps
    # the shared words above.
    named = Problem("source_tenant_mismatch", at=NOW, organization="Ours (1)")
    assert named.summary == "The ParishSoft key does not reach Ours (1)"
    assert "ParishSoft refresh did not finish" not in words
    assert kinds({}) == ["source_failing"]
    # A real outage after the key is fixed opens the provider-failure incident
    # while the mismatch one still waits for a good refresh: said as before.
    outage = kinds({"source_tenant_mismatch": NOW, "source_refresh_failed": NOW})
    assert "source_failing" in outage


@pytest.mark.parametrize(
    ("connection", "incidents", "listed"),
    [
        ("working", ("source_destructive_change",), "source_failed"),
        ("failing", ("source_destructive_change",), "source_failing"),
        (
            "failing",
            ("source_destructive_change", "source_refresh_failed"),
            "source_failing",
        ),
        ("failing", ("source_refresh_failed",), "source_failing"),
    ],
    ids=["refused", "outage since", "outage since, alerted", "outage alone"],
)
def test_a_refused_change_is_not_said_as_an_outage(connection, incidents, listed):
    """ParishSoft answered the refused refresh, so its connection reads working
    (``data_age``) and nobody is sent after an outage (#4152). A failure since
    then is said beside the refusal, whether or not an alert is open for it."""
    failed_at = NOW.replace(hour=2)
    found = find_problems(
        mode="production",
        processes=(),
        missing=(),
        schema_current=True,
        incidents=dict.fromkeys(incidents, NOW),
        refresh=FullRefreshStatus(
            NOW - timedelta(days=1),
            failed_at,
            False,
            failed_task_id=uuid4(),
            connection=Connection(connection, failed_at),
        ),
        backup_at=NOW,
    )
    refusal = [kind for kind in incidents if kind == "source_destructive_change"]
    assert [problem.kind for problem in found] == [listed, *refusal]


# ------------------------------ the Backups and Debug logging tiles (slice 5)


def said(tile_id, model, **context):
    """A tile's counted summary row text, without markup."""
    tile = section(whole({"health": model} | context), f'id="{tile_id}"')
    counted = tile.split('class="health-said">', 1)[1].split("</span>", 1)[0]
    return re.sub(r"<[^>]+>", "", counted).strip()


def backup_request(status, *, at=NOW):
    """A Take a backup now request made at ``at``, in page status ``status``."""
    return BackupRequestStatus(
        state="waiting",
        status=status,
        created_at=at,
        held_at=None,
        claimed_at=at,
        finished_at=at,
        failure_kind=None,
    )


def offsite(last_copy_at=NOW, kind="uploaded"):
    """An off-site copy status, as Home shows it."""
    return SimpleNamespace(
        kind=kind,
        message="The newest copy finished.",
        at=NOW,
        last_copy_at=last_copy_at,
    )


def test_the_backup_summary_names_the_first_that_holds():
    """Each Working summary in BACKUP_SUMMARIES's order: a live request,
    running before held before waiting, then the newest backup's age with
    its off-site copy, and finally no backup at all."""
    before = NOW - timedelta(hours=3)
    stamp = NOW.isoformat()
    cases = [
        (
            health(backup_request=backup_request("running"), offsite=offsite()),
            "running",
            f"Backup requested at {stamp} is running",
        ),
        (
            health(backup_request=backup_request("held"), offsite=offsite()),
            "held",
            f"Backup requested at {stamp} is held during the email send",
        ),
        (
            health(backup_request=backup_request("waiting"), offsite=offsite()),
            "waiting",
            f"Backup requested at {stamp} is waiting",
        ),
        (
            health(backup_at=before, offsite=offsite(before)),
            "backup",
            f"Last backup {before.isoformat()}; off-site copy {before.isoformat()}",
        ),
        (
            health(backup_at=None, offsite=offsite()),
            "none",
            "No backup recorded yet",
        ),
    ]
    assert {kind for _, kind, _ in cases} == set(BACKUP_SUMMARIES)
    for model, kind, words in cases:
        assert model.backup_summary.kind == kind
        found = dashboard(model)
        assert found.tiles[2].state == "working", kind
        assert said("health-backups", model) == words, kind
    # A finished, restored or failed request is no longer what the tile
    # waits on; a failed one is the tile's problem instead.
    for status in ("finished", "restored", "failed"):
        model = health(backup_request=backup_request(status), offsite=offsite())
        assert model.backup_summary.kind == "backup", status
    # The off-site part: set up but not copied yet, or (Testing only, as
    # Production makes it the offsite_missing problem) not set up.
    assert said("health-backups", health(offsite=offsite(None))) == (
        f"Last backup {stamp}; no off-site copy yet"
    )
    testing = health(mode="testing")
    assert said("health-backups", testing) == (
        f"Last backup {stamp}; off-site copies not set up"
    )


def test_backup_summary_times_are_browser_local():
    """A request's time is a browser-local clock time (the full date on
    another day); the last backup's age is counted in the browser."""
    model = health(backup_request=backup_request("running"), offsite=offsite())
    tile = section(whole({"health": model}), 'id="health-backups"')
    assert (
        f'<time datetime="{NOW.isoformat()}" data-local-instant data-time-only '
        "data-time-day>" in tile
    )
    tile = section(whole({"health": health(offsite=offsite())}), 'id="health-backups"')
    assert f'<time datetime="{NOW.isoformat()}" data-live-since>' in tile
    assert "UTC" not in tile


def backups_details(body):
    """The Backups tile's details band, up to the next tile."""
    start = body.index('id="health-backups-details"')
    return body[start : body.index('id="health-debug"', start)]


def request_problem(status):
    """The ``backup_request_failed`` problem for a request in ``status``."""
    return Problem("backup_request_failed", at=NOW, detail=status)


def test_the_new_backup_problems_are_warning_items_after_the_others():
    """A backup sealed to another key, a requested backup that ended without
    one and, in Production, no off-site copies follow the other problems as
    Warning items, each with its sentence and link; Take a backup now
    follows them."""
    model = health(
        backup_key_matches=False,
        backup_request=backup_request("not_picked_up"),
        problems=(
            Problem("backup_rpo_breach", at=NOW),
            Problem("backup_key_mismatch"),
            request_problem("not_picked_up"),
            Problem("offsite_missing"),
        ),
    )
    details = backups_details(tiles({"health": model}))
    assert re.findall(r'data-problem="([a-z_]+)"', details) == [
        "backup_rpo_breach",
        "backup_key_mismatch",
        "backup_request_failed",
        "offsite_missing",
    ]
    for kind, link in (
        ("backup_key_mismatch", "/admin/system/integrations/backup_key/"),
        ("backup_request_failed", "stewardship-backup-runbook.md#the-nightly-backup"),
        ("offsite_missing", "/admin/system/integrations/backup/"),
    ):
        item = details[details.index(f'data-problem="{kind}"') :]
        item = item[: item.index("</li>")]
        assert 'data-severity="warning"' in item and link in item, kind
    problem = '<li class="notice notice-warning" data-problem="backup_key_mismatch"'
    assert problem in details
    assert 'data-backup-request="not_picked_up"' in details
    problems_end = details.index("</ul>")
    assert details.index('id="backup-now"') > problems_end
    # Each failed request's own sentence.
    for status, words in (
        ("did_not_finish", "did not finish. Ask the server operator"),
        ("failed", "failed. Ask the server operator"),
    ):
        model = health(
            backup_request=backup_request(status), problems=(request_problem(status),)
        )
        details = backups_details(tiles({"health": model}))
        assert details.count(words) == 1, status
        assert f'data-backup-request="{status}"' in details
        assert "stewardship-backup-runbook.md#checking" in details, status


def test_the_backups_panel_repeats_no_problem_sentence():
    """An overdue backup, a failed off-site copy, a changed key and each
    finding are said once, by the tile's problems; the panel keeps the
    facts and their links."""
    incidents = {"backup_offsite_failed": NOW, "backup_key_changed": NOW}
    model = health(
        backup_key_matches=False,
        backup_request=backup_request("failed"),
        offsite=offsite(kind="failed"),
        incidents=incidents,
        problems=(
            Problem("backup_rpo_breach", at=NOW),
            Problem("backup_offsite_failed", at=NOW),
            Problem("backup_key_changed", at=NOW),
            Problem("backup_key_mismatch"),
            request_problem("failed"),
        ),
    )
    details = backups_details(tiles({"health": model}))
    for words in (
        "No backup has finished since",
        "Copying backups off-site has failed since",
        "different encryption key than the backup before it",
        "sealed to a different key than the backup encryption key",
        "failed. Ask the server operator",
    ):
        assert details.count(words) == 1, words
    for gone in (
        "A required backup is overdue.",
        "An off-site backup copy failed.",
        "A recent backup used a different encryption key",
    ):
        assert gone not in details
    assert "Off-site copy: The newest copy finished." in details
    # The problem's link and the panel's, each to the off-site settings.
    assert details.count("/admin/system/integrations/backup/") == 2
    # Without the incident, a failed copy is still a notice in the panel.
    quiet = backups_details(tiles({"health": health(offsite=offsite(kind="failed"))}))
    assert '<p class="notice-body">Off-site copy:' in quiet
    assert '<div class="notice notice-warning">' in quiet
    # Testing: no off-site copies is a panel fact with its setup link.
    testing = backups_details(tiles({"health": health(mode="testing")}))
    assert "data-problem" not in testing
    assert "Off-site copies are not set up." in testing
    assert "Set up off-site backups" in testing


def test_a_held_request_explains_itself_in_a_toggletip():
    """Why a held request can outlast the send is one click away."""
    model = health(backup_request=backup_request("held"), offsite=offsite())
    details = backups_details(tiles({"health": model}))
    assert "is held while a Family email send is in progress." in details
    tip = " ".join(tip_texts(details))
    assert "can still show for a few minutes after the send ends" in tip
    assert details.count("can still show for a few minutes") == 1
    assert 'aria-describedby="backup-held"' in details


def test_every_backup_request_line_keeps_its_room():
    """No layout shift: the line under Take a backup now has reserved room
    in every state, including none, and its mirror target waits for the
    pointer (data-live-mirror-hold); the held and did_not_finish lines
    render (#1317)."""
    for status, words in (
        ("held", "is held while a Family email send is in progress."),
        ("did_not_finish", "did not complete; the Backups problems above"),
        ("waiting", "is waiting for the server"),
        ("finished", "finished at"),
    ):
        details = backups_details(
            tiles({"health": health(backup_request=backup_request(status))})
        )
        region = details[details.index('id="backup-now"') :]
        region = region[: region.index("</section>")]
        assert words in region, status
        line = re.search(r'<p class="help reserve-lines-wrap backup-line"', region)
        assert line, status
    none = backups_details(tiles({"health": health(backup_request=None)}))
    assert (
        'class="help reserve-lines-wrap backup-line" data-backup-request-none' in none
    )
    assert 'data-live-mirror-target="backup-now-button" data-live-mirror-hold' in none


def test_the_debug_summary_names_the_first_that_holds():
    """Each Working summary in DEBUG_SUMMARIES's order: a set switch with who
    set it, then Testing's debug logging, then Off."""
    stamp = NOW.isoformat()
    on = group_processes(
        [row(debug_logging=True), row("worker", debug_logging=True)], NOW
    )
    cases = [
        (
            health(debug_switch=SET, processes=on, mode="testing"),
            {"debug_actor": "admin@example.org"},
            "switch",
            f"Turned off from this page by admin@example.org at {stamp}",
        ),
        (
            health(processes=on, mode="testing"),
            {},
            "testing",
            "On in 2 services, as expected in Testing",
        ),
        (health(mode="testing"), {}, "off", "Off"),
    ]
    assert {kind for _, _, kind, _ in cases} == set(DEBUG_SUMMARIES)
    for model, context, kind, words in cases:
        assert model.debug_summary.kind == kind
        assert dashboard(model).tiles[3].state == "working", kind
        assert said("health-debug", model, **context) == words, kind
    # Without the address (it could not be read), only the time.
    assert said("health-debug", health(debug_switch=SET)) == (
        f"Turned off from this page at {stamp}"
    )
    tile = section(whole({"health": health(debug_switch=SET)}), 'id="health-debug"')
    assert f'datetime="{stamp}" data-local-instant data-time-only data-time-day' in tile
    # In Production debug logging in effect is the problem's words instead.
    production = health(
        processes=on, problems=(Problem("debug_logging", (Subject("web"),)),)
    )
    assert dashboard(production).tiles[3].state == "warning"


def debug_details(body):
    """The Debug logging tile's details band, up to the next tile."""
    start = body.index('id="health-debug-details"')
    return body[start : body.index('id="health-source-form"', start)]


def test_the_debug_panel_repeats_no_sentence():
    """In Production the problem names the services; who set the switch and
    when, and that it is off everywhere, are said once, by the greyed
    button's reason."""
    on = group_processes([row(debug_logging=True)], NOW)
    problem = Problem("debug_logging", (Subject("web"),))
    details = debug_details(
        tiles({"health": health(processes=on, problems=(problem,))})
    )
    assert details.count("Debug logging is on in Production in") == 1
    assert "Debug logging is on in Web portal." not in details
    assert "Debug logging must be off in Production" not in details
    # Testing lists the services, which no problem names there.
    testing = debug_details(tiles({"health": health(processes=on, mode="testing")}))
    assert "Debug logging is on in Web portal." in testing
    assert "That is expected in Testing" in testing
    # A set switch: who and when once, then that the server still says on.
    context = {"health": health(debug_switch=SET), "debug_actor": "admin@example.org"}
    details = debug_details(tiles(context))
    assert details.count("turned off by admin@example.org at") == 1
    assert "The setting on the server still says “on”." in details
    assert details.count("pk-stewardship debug-off-clear") == 1  # the toggletip
    # Off everywhere: said once, as the region's status line.
    quiet = debug_details(tiles({"health": health()}))
    assert quiet.count("Debug logging is off in every service that reports.") == 1


def test_a_live_request_is_stated_once_in_the_band():
    """The request's progress is one line, under Take a backup now's button
    (#1317): when it was made and its state (and when it started); the
    panel does not repeat it, nor does Apply's answer, the region drawn
    again for the review dialog (#1356), whose status line says only that
    the backup was requested."""
    made = NOW - timedelta(minutes=12)
    started = NOW - timedelta(minutes=2)
    for status in ("waiting", "held", "running"):
        request = BackupRequestStatus(
            state="waiting",
            status=status,
            created_at=made,
            held_at=None,
            claimed_at=started,
            finished_at=None,
            failure_kind=None,
        )
        model = health(backup_request=request, offsite=offsite())
        details = backups_details(tiles({"health": model}))
        assert details.count(f'datetime="{made.isoformat()}"') == 1, status
        assert "A backup was requested at" in details, status
        confirmed = backups_details(
            tiles(
                {
                    "health": model,
                    "backup_now": {"requested": SimpleNamespace(created_at=made)},
                }
            )
        )
        assert confirmed.count(f'datetime="{made.isoformat()}"') == 1, status
        assert details.count("data-backup-request=") == 1, status
        line = confirmed[confirmed.index('id="backup-now-reason"') :]
        assert f'data-backup-request="{status}"' in line[: line.index(">")]
    assert details.count(f'datetime="{started.isoformat()}"') == 1


def test_an_ended_request_is_said_under_the_offered_button():
    """Once the request has ended, the button is offered again and the line
    under it says how it ended; a failure points to the tile's problems,
    which explain it (#1317)."""
    for status, words in (
        ("finished", "The backup requested at"),
        ("restored", "is no longer followed: the system was restored"),
        ("failed", "did not complete; the Backups problems above say what to do"),
        ("not_picked_up", "did not complete; the Backups problems above"),
    ):
        details = backups_details(
            tiles({"health": health(backup_request=backup_request(status))})
        )
        region = details[details.index('id="backup-now"') :]
        region = region[: region.index("</section>")]
        assert 'value="preview"' in region and words in region, status
        panel = details[details.index("</section>") :]
        assert words not in panel, status


def test_the_backup_region_checks_the_status_again_once_answered():
    """Its answer replaces only the region, so the page checks the status at
    once (data-live-recheck) and the progress line follows (#1317)."""
    details = backups_details(tiles({"health": health()}))
    region = details[details.index('id="backup-now"') :]
    assert (
        'data-in-place-region data-live-recheck="system-health"'
        in (region[: region.index(">")])
    )


def test_the_debug_regions_answers_point_where_things_are_said():
    """After turning it off, nothing points to a service list the
    Production panel no longer has; Apply's answer redraws the region with
    its status line; a repeated request, refused in the review dialog
    (#1356), points to that line, which says who and when (no "below" in a
    dialog); the Testing note about the button is left out while the
    switch is set and the button is not drawn."""
    body = debug_off_answer(requested=SimpleNamespace(set_at=NOW))
    assert 'data-debug-status="set"' in body
    assert "details below show when" not in body
    busy = debug_off_answer(refused="busy")
    assert "The line under Turn off debug logging says who did it and when." in busy
    assert "below" not in busy
    assert "Turn off debug logging works here too" in debug_page(mode="testing")
    assert "works here too" not in debug_page(switch=SET, mode="testing")


def test_the_debug_region_checks_the_status_again_once_answered():
    """Its answer replaces only the region, so the page checks the status at
    once (data-live-recheck) and the tile and both buttons follow (#1317)."""
    for body in (
        debug_page(),
        debug_page(switch=SET, debug_off={"requested": SimpleNamespace(set_at=NOW)}),
    ):
        region = body[body.index('id="debug-off"') :]
        assert region[: region.index(">")].endswith(
            'data-in-place-region data-live-recheck="system-health" '
            'aria-labelledby="debug-off-heading"'
        )


# ------------------------------- the page-load and services tiles (slice 6)

BLOCKED = {
    "label": "Initial invitation",
    "subject": "Hi",
    "url": "/e/",
    "blocked": True,
}
RECOMMENDED = {
    "label": "Family welcome",
    "subject": None,
    "url": "/p/",
    "blocked": False,
}


def loaded_page(source_form=0, resave=(), model=None, **context):
    """The dashboard with the page-load tiles read as ``source_form`` and
    ``resave`` (``source_form_summary``'s and ``resave_summary``'s answers),
    as the view draws it."""
    model = model or health()
    resave = list(resave) if isinstance(resave, tuple) else resave
    return whole(
        {
            "health": model,
            "dashboard": dashboard(model, loaded=loaded_states(source_form, resave)),
            "source_form_count": source_form,
            "resave": resave,
            "source_form_tile": source_form_tile(source_form),
            "resave_tile": resave_tile(resave),
        }
        | context
    )


def band(body, tile, following):
    """The tile's details band, up to the next tile ``following`` (or the end)."""
    start = body.index(f'id="health-{tile}-details"')
    end = body.index(f'id="health-{following}"', start) if following else len(body)
    return body[start:end]


def counted_words(body, tile):
    """A tile's counted summary row text, without markup."""
    tile_body = section(body, f'id="health-{tile}"')
    counted = tile_body.split('class="health-said">', 1)[1].split("</span>", 1)[0]
    return re.sub(r"<[^>]+>", "", counted).strip()


def test_the_source_form_summary_names_the_first_that_holds():
    """Each summary in SOURCE_FORM_SUMMARIES's order, with its state, which
    loaded_states takes from the same choice."""
    cases = [
        (None, "unchecked", "warning", "Could not be checked"),
        (3, "families", "warning", "3 Families cannot open the form"),
        (1, "families", "warning", "1 Family cannot open the form"),
        ("no_data", "no_data", "working", "No ParishSoft data yet"),
        ("no_campaign", "no_campaign", "working", "No current campaign"),
        (0, "none", "working", "Every Family can open the form"),
    ]
    assert {kind for _, kind, _, _ in cases} == set(SOURCE_FORM_SUMMARIES)
    for answer, kind, state, words in cases:
        summary = source_form_tile(answer)
        assert (summary.kind, summary.state) == (kind, state), answer
        assert loaded_states(answer, []).get("source-form", "working") == state
        assert counted_words(loaded_page(answer), "source-form") == words, answer


def test_the_resave_summary_names_the_first_that_holds():
    """Each summary in RESAVE_SUMMARIES's order: a blocked email is an Error
    named with how many other items follow it."""
    cases = [
        (None, "unchecked", "warning", "Could not be checked"),
        (
            [RECOMMENDED, BLOCKED, RECOMMENDED],
            "blocked",
            "error",
            "1 email cannot be sent until it is fixed and 2 more",
        ),
        (
            [BLOCKED, BLOCKED],
            "blocked",
            "error",
            "2 emails cannot be sent until they are fixed",
        ),
        ([RECOMMENDED, RECOMMENDED], "recommended", "warning", "2 to re-save"),
        ("no_campaign", "no_campaign", "working", "No current campaign"),
        ([], "none", "working", "Nothing to re-save"),
    ]
    assert {kind for _, kind, _, _ in cases} == set(RESAVE_SUMMARIES)
    for answer, kind, state, words in cases:
        summary = resave_tile(answer)
        assert (summary.kind, summary.state) == (kind, state), answer
        assert loaded_states(0, answer).get("resave", "working") == state
        assert counted_words(loaded_page(resave=answer), "resave") == words, kind


def test_a_source_form_finding_is_its_tiles_problem_item_with_the_link():
    """Families listed, or a check that could not run, are the Warning
    tile's problem item, linking the list; otherwise a plain line with no
    link, since the list would be empty (conditional fields)."""
    link = 'href="/admin/system/source-form/"'
    for answer in (2, None):
        details = band(loaded_page(answer), "source-form", "resave")
        assert 'data-problem="source_form" data-severity="warning"' in details
        assert link in details
        assert 'aria-controls="source-form-tip"' in details
    for answer in (0, "no_data", "no_campaign"):
        details = band(loaded_page(answer), "source-form", "resave")
        assert "data-problem" not in details and link not in details, answer
        assert 'aria-controls="source-form-tip"' in details


def test_a_resave_finding_is_its_tiles_problem_item_with_the_list():
    """A blocked email is an error notice, other items a warning; each is
    followed by the linked list and links Pages and emails, which a Working
    tile leaves out."""
    catalog = 'href="/admin/campaign/content/"'
    error = band(loaded_page(resave=[BLOCKED, RECOMMENDED]), "resave", "version")
    assert (
        'class="notice notice-danger" data-problem="resave" data-severity="error"'
        in error
    )
    assert "1 email cannot be sent until it is fixed" in error
    assert "1 other saved page or email should be re-saved." in error
    assert error.count('href="/e/"') == 1 and error.count('href="/p/"') == 1
    assert catalog in error
    warning = band(loaded_page(resave=[RECOMMENDED]), "resave", "version")
    item = 'class="notice notice-warning" data-problem="resave"'
    assert f'{item} data-severity="warning"' in warning
    assert catalog in warning
    # True of a page, and of a draft that nothing sends (#3416).
    assert "some of its markup is now cleaned whenever it is shown or sent" in warning
    unchecked = band(loaded_page(resave=None), "resave", "version")
    assert 'data-severity="warning"' in unchecked and catalog in unchecked
    for answer in ([], "no_campaign"):
        working = band(loaded_page(resave=answer), "resave", "version")
        assert "data-problem" not in working and catalog not in working
        assert "resave-list" not in working
        assert 'aria-controls="resave-tip"' in working


def test_the_page_load_tips_and_about_say_why_the_tiles_do_not_follow_the_poll():
    """A toggletip beside each sentence, and the page's Help topic (#3196)
    links the one that explains what keeps a Family from the form. Nothing
    tells the reader to reload the page (#1790): the tiles are checked again
    about every 5 minutes."""
    page_body = loaded_page(2, [RECOMMENDED])
    tip = "This is checked about every 5 minutes, not every 10 seconds"
    tiles = page_body[page_body.index('id="health-source-form"') :]
    assert tiles.count(tip) == 2
    assert "Reload the page" not in page_body
    health = topic_words("system-health")
    assert "(help:families-the-form-cannot-open)" in health
    assert "after the next refresh" in topic_words("families-the-form-cannot-open")
    assert "are checked about every 5 minutes" in health


def test_the_page_load_tiles_follow_only_a_slow_recheck():
    """#1790: the page and a slow recheck draw lasting copies of the two
    page-load tiles' summary rows and panels for their mirror targets, and
    ask for the recheck every 5 minutes; an ordinary poll (loaded_echoed)
    draws no copies, so the page keeps the last ones."""
    from parishkit.stewardship.accounts.system_health_views import (
        RECHECK_MILLISECONDS,
    )

    assert RECHECK_MILLISECONDS == 300_000
    reads = {
        "health": health(),
        "dashboard": dashboard(health(), loaded=loaded_states(2, [RECOMMENDED])),
        "source_form_count": 2,
        "resave": [RECOMMENDED],
        "source_form_tile": source_form_tile(2),
        "resave_tile": resave_tile([RECOMMENDED]),
        "recheck_interval": RECHECK_MILLISECONDS,
    }
    body = loaded_page(2, [RECOMMENDED], recheck_interval=RECHECK_MILLISECONDS)
    region = body[: body.index('id="health-mail"')]
    assert 'data-live-slow-every="300000"' in region
    for tile in ("source-form", "resave"):
        for part in ("summary", "panel"):
            name = f"health-{tile}-{part}"
            assert f'<template data-live-mirror="{name}" data-live-mirror-lasting>' in (
                region
            )
            assert f'data-live-mirror-target="{name}"' in body[len(region) :]
    copy = region.split('data-live-mirror="health-source-form-summary"', 1)[1]
    assert "2 Families cannot open the form" in copy.split("</template>", 1)[0]
    status = render_to_string("stewardship/system-health-status.html", reads)
    assert status.count("data-live-mirror-lasting") == 4
    echoed = render_to_string(
        "stewardship/system-health-status.html", reads | {"loaded_echoed": True}
    )
    assert "data-live-mirror-lasting" not in echoed
    assert "health-resave-panel" not in echoed
    assert 'data-live-slow-every="300000"' in echoed


def test_the_version_summary_names_the_first_that_holds():
    """Each Working summary in VERSION_SUMMARIES's order."""
    cases = [
        (health(), "version", "Version 1.4.2, Production, all services running"),
        (
            health(mode="testing"),
            "version",
            "Version 1.4.2, Testing, all services running",
        ),
        (health(versions=()), "none", "No service has reported its version"),
    ]
    assert {kind for _, kind, _ in cases} == set(VERSION_SUMMARIES)
    for model, kind, words in cases:
        assert model.version_summary.kind == kind
        assert said("health-version", model) == words, words


def test_the_version_panel_repeats_no_problem():
    """Different versions and a database that does not match are the tile's
    problems, said once; the panel keeps the facts."""
    model = health(
        versions=("1.4.1", "1.4.2"),
        schema_current=False,
        problems=(Problem("versions_differ"), Problem("schema_mismatch")),
    )
    body = whole({"health": model})
    details = band(body, "version", None)
    assert details.count("The services run different versions") == 1
    assert details.count("The database does not match") == 1
    assert 'data-problem="versions_differ"' in details
    assert 'data-problem="schema_mismatch"' in details
    assert "The database matches" not in details
    assert "All services run version" not in details
    assert "Mode:" in details and "<caption>Services</caption>" in details
    healthy = band(whole({"health": health()}), "version", None)
    assert "All services run version 1.4.2." in healthy
    assert "The database matches the version that is running." in healthy
    assert "data-problem" not in healthy
    # The polled copy is the same panel.
    region = page({"health": model})[0]
    copy = region.split('data-live-mirror="health-version-panel">', 1)[1]
    assert "The services run different versions" not in copy.split("</template>")[0]


def test_accept_this_change_once_draws_its_offer_once():
    """An open refusal's offer is its one button, whatever the sign-in's age
    (#1547): no step-up copy, and the polled copy leaves its CSRF token
    empty."""
    body = accept_page()
    offer = section(body, 'id="accept-change"')
    assert offer.count('value="accept_preview"') == 1
    assert "accept-when" not in offer and "For security" not in offer
    model = health(refused_at=NOW, refused_counts=FAILED)
    region = page({"health": model, "refused_attempt": REFUSED_ATTEMPT})[0]
    copy = region.split('data-live-mirror="accept-offer">', 1)[1].split("</template>")[
        0
    ]
    assert 'value="accept_preview"' in copy
    assert 'name="csrfmiddlewaretoken" value=""' in copy


def test_no_page_or_fragment_judges_the_sign_in():
    """System health never reads the sign-in's age (#1547)."""
    from pathlib import Path

    from parishkit.stewardship.accounts import system_health_views

    source = Path(system_health_views.__file__).read_text()
    assert "freshness" not in source and 'context["fresh"]' not in source
    template = (
        Path(system_health_views.__file__).parent
        / "templates/stewardship/system-health.html"
    ).read_text()
    assert "data-health-fresh" not in template


@pytest.mark.parametrize(
    ("kind", "tile", "link", "following"),
    [
        ("versions_differ", "version", "See Version", None),
        ("mail_provider_unavailable", "mail", "See Mail sender", "source"),
    ],
)
def test_a_sentence_links_its_tile_only_off_the_page(kind, tile, link, following):
    """#1385: inside its own tile the sentence draws no link to that tile;
    Home, which has no ``health``, keeps it."""
    problem = Problem(kind, at=NOW)
    model = health(problems=(problem,), incidents={kind: NOW})
    details = band(whole({"health": model}), tile, following)
    assert f'data-problem="{kind}"' in details
    assert link not in details
    home = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert f'#health-{tile}">{link}</a>' in home


def test_a_refused_key_is_not_said_as_no_answer():
    """#3765: while the newest refresh failure is ParishSoft refusing the key,
    the tile says so and links where the key is replaced; waiting would not
    help. An entry older than the failures shown says nothing of them."""
    since = NOW - timedelta(hours=5)
    refresh = FullRefreshStatus(
        None, NOW, False, connection=Connection("failing", since)
    )

    def details(refused_at):
        """The problem found, and the tile's details and summary row."""
        [problem] = find_problems(
            mode="production",
            processes=(),
            missing=(),
            schema_current=True,
            incidents={},
            refresh=refresh,
            backup_at=NOW,
            offsite_set_up=True,
            source_fault=refused_at and SourceFault("key_refused", refused_at),
        )
        assert (problem.kind, problem.severity) == ("source_failing", "warning")
        model = health(refresh=refresh, problems=(problem,))
        body = whole({"health": model})
        item = body[body.rindex('data-problem="source_failing"') :]
        return problem, item[: item.index("</li>")], said("health-source", model)

    refused = NOW - timedelta(hours=1)
    problem, item, summary = details(refused)
    assert problem.at == refused
    assert "ParishSoft refuses this site's API key (most recently at" in item
    assert (
        "so no new data comes in. Waiting will not fix this. Replace the key if "
        "you have not already, then refresh." in item
    )
    assert 'href="/admin/system/integrations/parishsoft/"' in item
    assert '</a> · <a href="/admin/parish/parishsoft-refresh/"' in item
    assert "have not finished" not in item
    assert summary == "ParishSoft API key was refused"
    for other in (None, since - timedelta(minutes=1)):
        problem, item, summary = details(other)
        assert problem.at == since and problem.detail is None
        assert "ParishSoft refreshes have not finished since" in item
        # True of no answer and of one that came too slowly (#4440).
        assert (
            "ParishSoft may not be answering, or may be answering too slowly." in item
        )
        assert '<a href="/admin/system/logs/">System logs</a> says what' in item
        assert "API key" not in item
        assert summary == "ParishSoft refresh did not finish"


def test_data_the_site_cannot_use_is_not_said_as_no_answer():
    """#4438: while the newest refresh failure is a record the site can't use,
    the tile says so, names the runbook and links it; an accepted refresh ends
    it, and an entry older than the failures shown says nothing of them."""
    since = NOW - timedelta(hours=5)

    def found(connection, at):
        """The model whose problems come from a fault logged at ``at``."""
        refresh = FullRefreshStatus(
            None, None, False, connection=Connection(connection, since)
        )
        problems = find_problems(
            mode="production",
            processes=(),
            missing=(),
            schema_current=True,
            incidents={},
            refresh=refresh,
            backup_at=NOW,
            source_fault=SourceFault("invalid_data", at),
        )
        return health(refresh=refresh, problems=tuple(problems))

    at = NOW - timedelta(hours=1)
    model = found("failing", at)
    [problem] = model.problems
    assert (problem.kind, problem.severity) == ("source_failing", "warning")
    assert (problem.detail, problem.at) == ("invalid_data", at)
    body = whole({"health": model})
    item = body[body.rindex('data-problem="source_failing"') :]
    item = item[: item.index("</li>")].replace("&#x27;", "'")
    assert "ParishSoft sent data this site can't use (most recently at" in item
    assert "Later ones are refused too while ParishSoft still sends it." in item
    assert "Ask the server operator to follow “ParishSoft outage”" in item
    assert 'href="/admin/parish/parishsoft-refresh/"' in item
    assert "have not finished" not in item and "API key" not in item
    summary = said("health-source", model).replace("&#x27;", "'")
    assert summary == "ParishSoft sent data this site can't use"
    assert RUNBOOKS["source_outage"] in body
    outage = found("failing", since - timedelta(minutes=1))
    assert [problem.detail for problem in outage.problems] == [None]
    body = whole({"health": outage})
    assert "ParishSoft refreshes have not finished since" in body
    assert RUNBOOKS["source_outage"] not in body
    assert found("working", at).problems == ()


def halted_item(**context):
    """The Mail tile's item for two halted senders, as the page draws it."""
    problem = Problem(
        "sender_halted",
        (Subject("mail-dispatch", "main"), Subject("mail-dispatch", "mail")),
        at=NOW,
    )
    body = whole({"health": health(problems=(problem,))} | context)
    item = body[body.rindex('data-problem="sender_halted"') :]
    return item[: item.index("</li>")]


def test_a_halted_sender_says_what_to_check_and_names_clear_the_halt():
    """#3765: the cause first, then the button right below, what it does, and
    what happens if the cause is still there; the server operator is last.
    A halt with a recorded reason (#3744) keeps its own words."""
    recorded = SimpleNamespace(
        halt=SimpleNamespace(halt_id=uuid4(), refusal=None), phase="recorded"
    )
    for item in (halted_item(), halted_item(clear_halt=recorded)):
        assert "Both mail senders have stopped all Family email" in item
        words = [
            "The cause is usually in Google Workspace: the sending mailbox, its key,",
            "Clear the halt, below, first checks the mailbox; nothing starts until",
            "Fix the cause before that, or sending stops again.",
            "If you cannot find it, ask the server operator (",
        ]
        places = [item.index(text) for text in words]
        assert places == sorted(places)
    known = SimpleNamespace(halt=SimpleNamespace(halt_id=uuid4(), refusal=object()))
    item = halted_item(clear_halt=known)
    assert "Clear the halt below says what to do." in item
    assert "The cause is usually in Google Workspace" not in item


@pytest.mark.parametrize(
    ("phase", "words"),
    [
        ("clearing", "The halt was cleared, and sending starts again by itself."),
        ("unrecorded", "What to do shows here once the halt is recorded,"),
        # Its button stays greyed, so only the server operator can help.
        ("stuck", "Ask the server operator to follow the “Mail-provider outage”"),
    ],
)
def test_a_halt_with_no_record_never_names_a_button_that_cannot_work(phase, words):
    """#3765: Clear the halt is greyed while no halt is recorded, so the
    sentence neither sends the reader to it nor guesses the cause."""
    item = halted_item(clear_halt=SimpleNamespace(halt=None, phase=phase))
    assert "Both mail senders have stopped all Family email" in item
    assert words in item
    assert "Google Workspace" not in item and "Clear the halt" not in item


def provider_words(state=None, *, age=0, paused=False, **context):
    """The Mail tile for an unavailable provider while its one mail sender is
    ``state`` (None: none has reported): the problem's item, and the panel."""
    rows = [] if state is None else [row("mail-dispatch", age=age, sender_state=state)]
    processes = group_processes(rows, NOW)
    incidents = {"mail_provider_unavailable": NOW}
    found = find_problems(
        mode="production",
        processes=processes,
        missing=(),
        schema_current=True,
        incidents=incidents,
        refresh=None,
        backup_at=NOW,
    )
    model = health(
        problems=found,
        processes=processes,
        incidents=incidents,
        delivery_paused=paused,
    )
    tile = band(whole({"health": model} | context), "mail", "source")
    item = tile[tile.index('data-problem="mail_provider_unavailable"') :]
    end = item.index("</li>")
    return item[:end], item[end:]


def test_an_unavailable_provider_says_what_happens_and_when_it_ends():
    """#3765: waiting emails are tried again by themselves, what to do if it
    lasts, and that it ends after emails go through. With no sender at work,
    or mail paused, nothing is tried by itself, so it does not say so. After a
    halt only a Family or report email ends it (#3866)."""
    ends = "This ends by itself after emails go through again"
    for state in ("running", "outage_paused"):
        item, _ = provider_words(state)
        assert "Waiting emails are tried again by themselves; an email" in item
        assert "marked Failed on Sent mail is not." in item
        assert "If they still wait after an hour, ask the server operator (" in item
        assert f"{ends}, so it can stay a while when none is due." in item
    stopped = {"state": "running", "age": 600}
    halted = (
        "This ends by itself once the halt is cleared and the mail service "
        "accepts a Family or report email."
    )
    for values, end in (
        ({"state": "halted"}, halted),
        (stopped, f"{ends}."),
        ({"state": None}, f"{ends}."),
    ):
        for paused in (False, True):
            item, _ = provider_words(**values, paused=paused)
            assert end in item
            assert "tried again" not in item and "paused" not in item
    item, _ = provider_words("running", paused=True)
    assert "Mail is paused, so Family emails wait until it is resumed." in item
    assert f"{ends}." in item and "tried again" not in item


def test_a_mail_service_that_refuses_the_emails_is_not_called_unavailable():
    """#3744, #3765, #3791: the tile's other problem and its panel name the
    open alert by its title, whatever the cause. While such a halt stands, the
    problem says that only a Family or report email ends it."""
    halt = SimpleNamespace(
        halt_id=uuid4(), refusal=SimpleNamespace(families=3, code="550 5.7.1")
    )
    state = SimpleNamespace(halt=halt, phase="recorded", check=None, reason="ready")
    alert = "The alert “Email sending failed” has been open since"
    item, panel = provider_words("halted", clear_halt=state)
    assert alert in item and alert in panel
    assert "The mail service works, but refuses the emails." in item
    assert "after it accepts a Family or report email." in item
    item, panel = provider_words("halted")
    assert alert in item and alert in panel
    assert "The mail service works" not in item


def test_one_function_counts_the_problems_for_both_pages(monkeypatch):
    """#3765: Home leaves out a refused change accepted once, as System health
    does, and counts it while no acceptance is live."""
    from parishkit.stewardship import system_health

    both = (LATE_PROBLEM, DROP_PROBLEM)
    monkeypatch.setattr(system_health, "shared_inputs", lambda *a, **k: {})
    monkeypatch.setattr(system_health, "find_problems", lambda **values: both)
    for live in (True, False):
        expected = (LATE_PROBLEM,) if live else both
        assert attention(both, accepted=live) == expected
        page_counts = health(
            refused_counts=FAILED, problems=both, drop_acceptance=accepted(live=live)
        ).attention
        refresh = SimpleNamespace(health=SimpleNamespace(change_accepted=live))
        assert system_health.home_problems(None, NOW, refresh) == expected
        assert page_counts == expected


MAILER = Subject("mail-dispatch", "mail")


@pytest.mark.parametrize("kind", sorted(BLOCKS_PAGE))
def test_a_problem_that_blocks_the_page_keeps_its_own_line_on_home(kind):
    """A problem that keeps System health from opening is not counted on
    Home (#1673): its line shows the registry's icon and state word beside
    the page's sentence, and links nothing, since the page cannot open."""
    problem = Problem(kind, at=NOW)
    line = render_to_string(
        "stewardship/system-health-home-line.html", {"problem": problem}
    )
    severity = REGISTRY[kind][1]
    assert f'data-severity="{severity}"' in line
    assert f"level-icon-{severity}" in line
    word = {"warning": "Warning", "error": "Error"}[severity]
    assert f'<span class="status-word">{word}</span>' in line
    # The family notice for its level (#2757): danger for an error.
    look = {"warning": "notice-warning", "error": "notice-danger"}
    assert look[severity] in line
    assert all(other not in line for other in set(look.values()) - {look[severity]})
    assert "System health cannot be shown" in line
    assert "<a " not in line


def test_severity_and_tiles_for_a_split_process_problem():
    """A stopped installer alone is a warning on the Version tile; with a
    mail sender it is an error, shown first on the Mail tile."""
    installer = Problem("not_running", (Subject("config-installer"),), NOW)
    assert (installer.severity, installer.tiles) == ("warning", ("version",))
    both = replace(installer, subjects=(MAILER, Subject("config-installer")))
    assert (both.severity, both.tiles[0]) == ("error", "mail")


def refresh_block(**context):
    """Home's ParishSoft refresh block with a failed and a late full refresh."""
    status = FullRefreshStatus(
        NOW - timedelta(hours=8),
        NOW - timedelta(hours=1),
        False,
        failed_task_id=uuid4(),
        overdue_at=NOW - timedelta(minutes=30),
        out_of_date=True,
        late_minutes=30,
    )
    return render_to_string(
        "stewardship/full-refresh-status.html",
        {
            "status": status,
            "can_view_task": True,
            "can_refresh": True,
            "refresh_key": "key",
        }
        | context,
    )


def test_a_listed_refresh_problem_shows_once_and_keeps_its_link():
    """#1214: with ``source_failed`` and ``source_late`` listed (System
    health's ParishSoft refresh panel), the refresh block leaves both
    notices out but keeps "See what went wrong". Without them both notices
    stay, each once with Run a full refresh now."""
    listed = refresh_block(failed_listed=True, problems_listed=True)
    assert "notice-error" not in listed and "notice-danger" not in listed
    assert "did not finish" not in listed and "minutes late" not in listed
    assert "See what went wrong" in listed
    assert "Run a full refresh now" not in listed
    # Only the failure listed (the late refresh is not): the late notice
    # keeps the button, and the failure's plain line adds none.
    failed = refresh_block(failed_listed=True)
    assert failed.count("notice-warning") == 1 and "minutes late" in failed
    assert "notice-danger" not in failed and "notice-error" not in failed
    assert failed.count("Run a full refresh now") == 1
    plain = refresh_block()
    # The late notice, the family warning notice, and the failed reload's
    # family error notice (#3100).
    assert plain.count("notice-warning") == 1 and "did not finish" in plain
    assert plain.count("notice-danger") == 1 and "notice-error" not in plain
    assert plain.count("Run a full refresh now") == 1


def home_page(dashboard):
    """Home's page body as the index view draws it for ``dashboard``."""
    from parishkit.stewardship.accounts.backup_destination import OffsiteStatus

    status = FullRefreshStatus(
        NOW - timedelta(days=1), NOW - timedelta(hours=1), False, failed_task_id=uuid4()
    )
    return render_to_string(
        "stewardship/home.html",
        {
            "admin_chrome": {"admin": True},
            "suppress_admin_session_chrome": True,
            "dashboard": {
                "full_refresh": status,
                "can_view_task": True,
                "can_refresh": True,
                "refresh_key": "key",
                "offsite": OffsiteStatus(
                    "failed", "Copying the newest backup failed.", NOW, NOW, None
                ),
            }
            | dashboard,
        },
    )


def test_home_counts_problems_in_one_line_linking_system_health():
    """Home shows only the count of System health problems, in the danger
    notice when any is an error, else the warning one (#2757), linking
    System health (#1673), which carries the problem sentences, the refresh
    block and the off-site line."""
    assert "data-home-health" not in home_page({})
    problems = (
        Problem("source_failed", at=NOW - timedelta(hours=1)),
        Problem("backup_offsite_failed", at=NOW),
    )
    admin = home_page({"health_problems": problems, "health_severity": "warning"})
    line = re.search(r"<li [^>]*data-home-health>.*?</li>", admin, re.S).group(0)
    assert 'class="notice notice-warning" data-home-health' in line
    assert "2 system problems." in line
    assert 'href="/admin/system/health/">See System health</a>' in line
    assert "The most recent full ParishSoft reload" not in admin
    assert "Copying the newest backup failed." not in admin
    assert "Run a full refresh now" not in admin
    assert '<span class="status-word">Warning</span>' in line
    errors = home_page({"health_problems": problems[:1], "health_severity": "error"})
    assert 'class="notice notice-danger" data-home-health' in errors
    assert "1 system problem." in errors


def test_home_states_a_problem_that_keeps_system_health_from_opening():
    """While the backup key cannot be read, System health answers 503, so
    Home shows that problem's own sentence, with no link, and the count
    line for the other problems links nothing either (#1673)."""
    page = home_page(
        {
            "health_lines": [Problem("backup_key_unchecked")],
            "health_problems": [Problem("source_failed", at=NOW)],
            "health_severity": "warning",
        }
    )
    row = re.search(r'<ul class="home-alerts".*?</ul>', page, re.S).group(0)
    assert 'data-problem="backup_key_unchecked"' in row
    assert "so System health cannot be shown" in row
    assert "1 system problem." in row
    assert "<a " not in row
    alone = home_page({"health_lines": [Problem("backup_key_unchecked")]})
    assert 'data-problem="backup_key_unchecked"' in alone
    assert "data-home-health" not in alone


def test_every_home_problem_line_leads_with_its_state():
    """Each Home line that reports a problem is a status indicator (#1673,
    ui-conventions "Overview pages"): the failed tasks line leads with the
    error icon and word."""
    page = home_page({"failed_tasks": 2})
    line = re.search(r"<li [^>]*data-home-failed-tasks>.*?</li>", page, re.S).group(0)
    assert "level-icon-error" in line
    assert '<span class="status-word">Error</span>' in line


@pytest.mark.parametrize(
    ("status", "backup_after", "listed"),
    [
        # A newer finished backup clears a request that failed or did not
        # finish: backups work again.
        ("failed", True, False),
        ("did_not_finish", True, False),
        ("failed", False, True),
        ("did_not_finish", False, True),
        # A request never picked up stays: a good nightly backup does not
        # prove the server checks for requests.
        ("not_picked_up", True, True),
        ("not_picked_up", False, True),
    ],
)
def test_when_a_failed_request_clears(status, backup_after, listed):
    """B1 of #1461: the tiles table and the backups panel's rule."""
    backup_at = NOW + timedelta(hours=1) if backup_after else NOW - timedelta(hours=1)
    found = problems(backup_request=failed_request(status), backup_at=backup_at)
    assert found == (["backup_request_failed"] if listed else []), status


def test_waiting_to_retry_counts_sent_mails_family_group():
    """#1632: Waiting to retry counts and links Sent mail's Family group, so
    the group must be exactly the Family purposes this panel is about."""
    from parishkit.stewardship import system_health
    from parishkit.stewardship.jobs.delivery_metadata import PURPOSE_GROUPS

    assert PURPOSE_GROUPS["family"] == system_health.FAMILY_PURPOSES


def test_the_source_panel_counts_the_organizations_a_key_reaches():
    """#1554: a key that reaches several organizations says how many, and how
    many records the last load left out, in counts only; one that reaches
    the configured organization alone adds nothing."""
    line = "At the last load from ParishSoft, this key reached 3 organizations."
    ours = "St. Example Parish (1234)"
    counts = {"reached": 3, "skipped": 12, "organization": ours}
    drawn = whole({"health": health(), "organizations": counts})
    assert line in drawn
    # The loaded organization is named "Name (ID)" (#1554); the others never.
    assert f"Only the data of {ours} is loaded;" in drawn
    assert "Records of other organizations left out by that load: 12." in drawn
    counts = {"reached": 2, "skipped": 0, "organization": ours}
    quiet = whole({"health": health(), "organizations": counts})
    assert "this key reached 2 organizations" in quiet
    assert "left out by that load" not in quiet
    assert "data-parishsoft-organizations" not in whole({"health": health()})


def test_the_source_panel_names_giving_left_out_for_an_unlisted_family():
    """#2921: a load that left giving out because it names a Family or Member
    ParishSoft does not list says how many, and lists each record in staff
    terms (staff cannot see ParishSoft's record ids, the Administrator): a
    contribution's amount, fund and date, a pledge's fund and start date,
    and the DUIDs it names. A load that left nothing out draws nothing."""
    from datetime import date

    gift = {
        "date": date(2026, 7, 1),
        "fund": "Home Together",
        "family": 999,
        "member": None,
        "amount": "$1,250.00",
    }
    one = {
        "total": 1,
        "limit": 20,
        "pledge": {"count": 0, "records": []},
        "contribution": {"count": 1, "records": [gift]},
    }
    drawn = whole({"health": health(), "unlisted_giving": one})
    assert "data-parishsoft-unlisted-giving" in drawn
    assert (
        "Gifts and pledges naming a Family or Member no longer in ParishSoft's "
        "lists (1): not attached to any Family, like anonymous gifts."
    ) in drawn
    assert "not counted" not in drawn
    assert (
        'Gift of <span class="money">$1,250.00</span> to Home Together '
        "on July 1, 2026, naming Family DUID 999"
    ) in drawn
    assert "Pledge to" not in drawn and "Only the first" not in drawn
    pledge = {
        "date": date(2027, 1, 1),
        "fund": "Building",
        "family": 12,
        "member": 34,
        "amount": None,
    }
    many = {
        "total": 1236,
        # Not 20: the notice must say the limit it is given.
        "limit": 7,
        "pledge": {"count": 2, "records": [pledge, pledge | {"family": None}]},
        "contribution": {"count": 1234, "records": [gift] * 7},
    }
    drawn = whole({"health": health(), "unlisted_giving": many})
    assert "no longer in ParishSoft's lists (1,236): not attached" in drawn
    assert (
        "Pledge to Building starting January 1, 2027, naming Family DUID 12 and "
        "Member DUID 34"
    ) in drawn
    assert "starting January 1, 2027, naming Member DUID 34" in drawn
    assert "Only the first 7 of each kind are listed." in drawn
    assert "data-parishsoft-unlisted-giving" not in whole({"health": health()})


def test_the_source_panel_names_memberships_parishsoft_holds_twice():
    """#4157: how many, and the first few by Member DUID and Ministry, so
    that staff can delete the extra row; a load without any draws nothing."""
    one = {
        "count": 1,
        "limit": 20,
        "records": [{"member": 34, "ministry": "Music & <Choir>"}],
    }
    drawn = whole({"health": health(), "doubled_memberships": one})
    assert (
        "Ministry memberships that ParishSoft holds more than once (1): the site "
        "uses the one that ends last. Delete the extra one in ParishSoft."
    ) in drawn
    assert "<li>Member DUID 34 in Music &amp; &lt;Choir&gt;</li>" in drawn
    assert "are listed" not in drawn
    # Not 20: the notice must say the limit it is given.
    many = one | {"count": 1234, "limit": 7, "records": one["records"] * 7}
    drawn = whole({"health": health(), "doubled_memberships": many})
    assert "more than once (1,234): the site" in drawn
    assert "Only the first 7 are listed." in drawn
    assert "data-parishsoft-doubled-memberships" not in whole({"health": health()})


def test_a_backup_refused_for_its_key_is_a_backups_error():
    """#2548: a ``backup_key_unusable`` entry newer than the newest backup is
    the Backups tile's error, right after an overdue backup, with the
    banner's words; a backup that finished since ends it."""
    from parishkit.stewardship.system_health import (
        BANNER_PROBLEMS,
        HealthFacts,
        _key_unusable,
    )

    refused = NOW - timedelta(hours=2)
    found = problems(
        incidents={"backup_rpo_breach": NOW - timedelta(days=1)},
        key_unusable_at=refused,
    )
    assert found == ["backup_rpo_breach", "backup_key_unusable"]
    assert REGISTRY["backup_key_unusable"] == ("backups", "error")
    assert BANNER_PROBLEMS["backup_key_unusable"] == "backup_key_unusable"
    problem = Problem("backup_key_unusable", at=refused)
    assert problem.summary == "Backup refused: no usable backup encryption key"
    sentence = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert "no usable backup encryption key is installed" in sentence
    assert "backup runbook describes under Installing the public key" in sentence
    # The time is the newest refusal's, so it is never called a start; every
    # cause the backup worker refuses for is named.
    assert "(most recently at <time" in sentence and "since" not in sentence
    assert "missing, damaged or holds a key in the old format" in sentence

    def facts(backup_at, refused_at):
        """Only the two times the problem reads."""
        return HealthFacts(
            [],
            {},
            True,
            backup_at,
            None,
            None,
            None,
            None,
            None,
            None,
            False,
            refused_at,
        )

    assert _key_unusable(facts(None, refused)) == refused
    assert _key_unusable(facts(refused - timedelta(hours=1), refused)) == refused
    assert _key_unusable(facts(refused + timedelta(minutes=1), refused)) is None
    assert _key_unusable(facts(NOW, None)) is None


def outcome_markers(text):
    """The outcome markers (``data-pk-outcome``) an answer carries."""
    return re.findall(r'data-pk-outcome="(\w+)"', text)


def test_each_applied_action_marks_its_answer_saved_and_no_preview_does():
    """An action's Apply answers in place with 200, not a redirect, so the
    answer carries the outcome marker the command line's post reads as
    saved (AUTO-R-018); a preview or a refusal carries none, so it reads as
    the page's own outcome."""
    preview = SimpleNamespace(key=uuid4(), offsite=False, held=False, processes=())
    applied = {
        "backup": backup_answer(requested=SimpleNamespace(), created=True),
        "debug off": debug_off_answer(requested=SimpleNamespace(), created=True),
        "debug allow": debug_allow_answer(allowed=SimpleNamespace(), created=True),
        "accept": accept_page(
            acceptance=accepted(),
            accept={"requested": SimpleNamespace(), "created": True, "refresh": None},
        ),
        "clear": render_to_string(
            "stewardship/system-health-clear-halt.html",
            {"clear": {"cleared": SimpleNamespace(), "created": True}},
        ),
    }
    for name, text in applied.items():
        assert outcome_markers(text) == ["saved"], name
    assert (
        '<p hidden data-pk-outcome="saved">Backup requested.</p>' in (applied["backup"])
    )
    unchanged = [
        backup_answer(preview=preview),
        backup_answer(refused="busy"),
        debug_off_answer(preview=preview),
        debug_allow_answer(preview=preview),
        accept_page(accept={"refused": "busy"}),
        accept_page(),
        render_to_string(
            "stewardship/system-health-clear-halt.html",
            {"clear": {"refused": "denied"}},
        ),
    ]
    for text in unchanged:
        assert outcome_markers(text) == []


def test_a_halt_for_refused_emails_says_so_where_it_is_cleared():
    """#3744: the Clear the halt section and its preview say how many emails
    were refused, the code, the likely cause and what goes out afterwards; the
    tile's problem points there. Any other halt keeps its own words."""
    from parishkit.stewardship.jobs.mail_halt import refusal_halt_id
    from parishkit.stewardship.mail_halt_clear import Halt

    def words(halt_id, **more_facts):
        """The offer, the preview and the problem's sentence for a halt."""
        halt = Halt(halt_id, "before_data", NOW)
        state = SimpleNamespace(halt=halt, phase=None, check=None, reason="ready")
        preview = SimpleNamespace(
            **dict(halt=halt, waiting=5, paused=False, unsettled=0, token="signed")
            | more_facts
        )
        problem = SimpleNamespace(
            kind="sender_halted", names="Mail senders", subjects=("a", "b"), at=NOW
        )
        facts = {
            "clear_halt": state,
            "health": SimpleNamespace(runbooks={"mail_outage": "#runbook"}),
        }
        return [
            " ".join(render_to_string(f"stewardship/{name}.html", facts | more).split())
            for name, more in (
                ("system-health-clear-halt-offer", {}),
                ("system-health-clear-halt", {"clear": {"preview": preview}}),
                ("system-health-problem", {"problem": problem}),
            )
        ]

    offer, preview, problem = words(refusal_halt_id(3, "550 5.7.1"))
    for text in (offer, preview):
        assert (
            "The mail service refused the emails to 3 Families in a row, with the "
            "code 550 5.7.1, and accepted none in between. None of them was sent. "
            "The text of the email or the sender's settings may be the cause."
        ) in text
        assert "a few more Families are refused before sending halts again." in text
        assert "every Family that is still due it gets it with the new text" in text
        assert "those that failed must be sent again on Sent mail." in text
        # The toggletip doesn't contradict the list: with a changed text the
        # failed emails need nobody.
        assert "Nothing is resent" not in text
    assert "to three more Families in a row, sending halts again." in offer
    assert "Clear the halt below says what to do." in problem
    assert "server operator" not in problem
    offer, preview, problem = words(uuid4())
    assert "data-halt-refusal" not in offer + preview
    assert "Nothing is resent, and failed emails stay failed until" in offer
    assert "The email provider refused the email before it was sent" in preview
    assert "Ask the server operator" in problem
    # What waits then goes out by itself, and how to hold it: each said once, and
    # only while something waits and mail isn't paused (#4372).
    goes = "Waiting email that still applies goes out by itself once sending works."
    hold = "To hold it, pause mail first."
    assert f"5 emails are waiting to be sent. {goes} {hold}</li>" in preview
    _, preview, _ = words(refusal_halt_id(3, "550 5.7.1"))
    assert goes not in preview and f"waiting to be sent. {hold}</li>" in preview
    for quiet in ({"paused": True}, {"waiting": 0}):
        _, preview, _ = words(uuid4(), **quiet)
        assert goes not in preview and hold not in preview
