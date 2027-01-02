"""The Logs and Audit pages (#2215, tasks 4.1 and 4.2).

Sync UI spec, "Logs and Audit"; logging spec, "Search and export". Rules
cited: UI-R-002 (navigation), UI-R-003 (no raw errors), UI-R-010 (in
place), UI-R-013 (unavailable with a reason), UI-R-014 (conditional
fields), UI-R-015 (field errors), UI-R-018 (times), UI-R-022 (status words
and icons), UI-R-031 (empty tables say why).
"""

import ast
import importlib
import logging
import re
import time
from datetime import timedelta
from html import unescape
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

import parishkit.sync
from parishkit.sync import audit, logbook
from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import MIB, CoreSettings
from parishkit.sync.logbook import query, search, views
from parishkit.sync.logbook.models import LogRecord

from .leaks import leaked
from .lines import parts
from .planned_jobs import DOWNLOAD, GROUPS
from .runs_states import ended

pytestmark = pytest.mark.django_db

VIEWER = {"X-ParishKit-Inplace": "1", "X-ParishKit-Region": "logs-viewer"}
NEWER = {"X-ParishKit-Inplace": "1", "X-ParishKit-Region": "logs-newer"}
SCRIPT = {"X-ParishKit-Inplace": "1"}
SECRET = b"zq7hunter2wombatq9"


def log(message="m", *, ago=timedelta(minutes=1), level=20, **kw):
    """Add one log record ``ago`` before now; return it."""
    row = {"logger": "t", "source": "web", **kw}
    return LogRecord.objects.create(
        at=timezone.now() - ago, level=level, message=message, **row
    )


def html(response) -> str:
    """A response's text."""
    return response.content.decode()


def status_words(response) -> str:
    """The words the helper puts on the control's status line."""
    return unquote(response["X-ParishKit-Status"])


def messages(page: str) -> list[str]:
    """The Message column of a Logs page or region, top to bottom."""
    return [
        unescape(m) for m in re.findall(r'<td class="logs-message">(.*?)</td>', page)
    ]


def selected(page: str, field: str) -> str:
    """The value of ``field``'s selected option."""
    select = page.split(f'id="{field}"')[1].split("</select>")[0]
    return re.search(r'<option value="([^"]*)" selected>', select).group(1)


def tag(page: str, element_id: str) -> str:
    """The opening tag of the element with ``element_id``."""
    return re.search(rf'<[a-z]+ [^>]*id="{element_id}"[^>]*>', page).group(0)


def hidden(page: str, form_marker: str, name: str) -> str:
    """The value of hidden input ``name`` in the form containing ``form_marker``."""
    start = page.index(form_marker)
    form = page[page.rindex("<form", 0, start) : page.index("</form>", start)]
    return re.search(rf'name="{name}" value="([^"]*)"', form).group(1)


# ---- The pages ---------------------------------------------------------------


def test_the_logs_page_shows_records_with_level_words_and_icons(signed_in):
    """UI-R-022: each level is a word and an icon; times are local
    (``data-local-time``, with seconds); the page is the menu's Logs."""
    log("all good")
    log("look here", level=30)
    log("broken", level=40)
    page = html(signed_in.get("/logs/"))
    assert "<h1>Logs</h1>" in page
    assert re.search(r'href="/logs/" aria-current="page"', page)
    assert messages(page) == ["broken", "look here", "all good"]
    for word, icon in (("Error", "error"), ("Warning", "warning"), ("Info", "info")):
        assert f'#i-{icon}"/></svg>{word}</span>' in page
    assert 'data-local-time="seconds"' in page
    assert "Showing 1–3 of 3 records" in page


def test_a_rows_fields_are_escaped_and_nested_values_compact_json(signed_in):
    """The disclosure controls the row's field list, hidden at first; every
    value is escaped and a nested one is compact JSON."""
    record = log("m", fields={"group": "<b>x</b>", "counts": {"added": 5}}, run="7")
    page = html(signed_in.get("/logs/"))
    toggle = tag(page, f"lr-{record.id}-d").replace("<tr", "")
    assert "hidden" in toggle
    button = re.search(r"<button[^>]*data-logs-toggle[^>]*>", page).group(0)
    assert 'aria-expanded="false"' in button
    assert f'aria-controls="lr-{record.id}-d"' in button
    assert f'aria-label="Show fields of record {record.id}"' in button
    assert "<dt>group</dt><dd>&lt;b&gt;x&lt;/b&gt;</dd>" in page
    assert "<dt>counts</dt><dd>{&quot;added&quot;:5}</dd>" in page
    assert "<dt>run</dt><dd>7</dd>" in page and "<b>x</b>" not in page


def test_filters_come_from_the_address(signed_in, fake_module):
    """A reload or a shared link shows the same view: each filter as the
    address says, and the results filtered by it."""
    log(
        "old warning", level=30, ago=timedelta(days=3), module="fake-module", job="sync"
    )
    log("new info", module="fake-module", job="sync")
    log("other module", level=30, ago=timedelta(days=3))
    page = html(
        signed_in.get(
            "/logs/?range=7d&level=warning&module=fake-module&job=sync&run=12&q=warn*"
        )
    )
    assert selected(page, "lf-range") == "7d"
    assert selected(page, "lf-level") == "warning"
    assert selected(page, "lf-module") == "fake-module"
    assert selected(page, "lf-job") == "sync"
    assert 'id="lf-run" name="run"' in page and 'value="12"' in tag(page, "lf-run")
    assert 'value="warn*"' in tag(page, "lf-q")
    # The jobs are each module's, under its title.
    assert '<optgroup label="Fake module"><option value="sync"' in page
    assert ">Weekly report</option>" in page
    # The run filter leaves nothing; without it, the module's warning.
    assert messages(page) == []
    page = html(signed_in.get("/logs/?range=7d&level=warning&module=fake-module"))
    assert messages(page) == ["old warning"]
    assert ">Fake module</td>" in page and ">Sync</td>" in page


def test_the_step_filter_lists_the_runs_steps(signed_in, planned):
    """By their jobs. Without a run there are none, and its help says why; a
    step chosen in the address stays when its run is deleted."""

    def shown(**filters):
        """The choices below Any step, the one chosen, and the help."""
        page = unescape(html(signed_in.get("/logs/", filters)))
        found = re.search(r'id="lf-step".*?</select>', page, re.S)[0]
        options = re.findall(r'value="(.*?)"( selected)?>(.*?)<', found)
        assert options[0] == ("", "", "Any step")
        words = re.search(r'id="lf-step-help">(.*?)<', page)[1]
        return [(value, text) for value, _, text in options[1:]], words

    assert shown() == ([], "Enter a run first.")
    assert shown(run="  ") == ([], "Enter a run first.")
    assert shown(run="x") == ([], "Enter a run first.")  # it is no run's number
    assert shown(run="7") == ([], "Sync has no such run any more.")
    run = ended((DOWNLOAD, "succeeded", 5, {}), (GROUPS, "succeeded", 5, {}))
    first, second = (str(step.pk) for step in run.steps.order_by("position"))
    steps = [(first, "ParishSoft download"), (second, "Google Groups sync")]
    assert shown(run=run.pk, step=second) == (steps, f"The steps of run {run.pk}.")
    page = html(signed_in.get("/logs/", {"run": run.pk, "step": second}))
    assert f'value="{second}" selected' in page
    number = run.pk
    run.delete()
    gone = ([(second, second)], "Sync has no such run any more.")
    assert shown(run=number, step=second) == gone


def test_the_custom_range_is_sent_with_its_offset_and_kept_as_sent(signed_in):
    """UI-R-018: the form sends the custom range's ends with the browser's
    offset (logs.js writes them into these hidden fields), and the page
    gives them back as sent for logs.js to show in local time. Outside a
    custom range they are not sent (UI-R-014; logs.js disables them)."""
    inside = log("inside", ago=timedelta(days=2))
    log("outside", ago=timedelta(days=5))
    start = (inside.at - timedelta(hours=1)).isoformat()
    end = (
        (inside.at + timedelta(hours=1))
        .astimezone(timezone.get_fixed_timezone(-300))
        .isoformat()
    )
    page = html(signed_in.get("/logs/", {"range": "custom", "from": start, "to": end}))
    assert messages(page) == ["inside"]
    assert f'name="from" value="{start}"' in unescape(page)
    assert f'name="to" value="{end}"' in unescape(page)
    assert 'data-local-for="lf-from-value"' in page
    assert (
        '<p class="help" id="lf-from-help" data-hint="For a custom range."'
        f" data-line-parts>{parts('lf-from-help', outcome='For a custom range.')}</p>"
    ) in page
    page = html(signed_in.get("/logs/", {"range": "24h", "from": start}))
    assert 'name="from" value=""' in page


def test_the_audit_page_reads_who_did_what(signed_in, fake_module):
    """Actor, what happened (the action in words, then its target),
    outcome (a word and an icon) and module; details in the fields."""
    audit.record(
        "credential.revealed",
        actor="admin@example.org",
        target="parishsoft.api_key",
        details={"fingerprint": "SHA256:3f9a"},
        module="fake-module",
    )
    audit.record("sign_in", outcome="refused")
    page = html(signed_in.get("/audit/"))
    assert "<h1>Audit</h1>" in page
    assert re.search(r'href="/audit/" aria-current="page"', page)
    for heading in ("Actor", "What happened", "Outcome", "Module"):
        assert f'<th scope="col">{heading}</th>' in page
    assert messages(page) == ["Sign in", "Credential revealed: parishsoft.api_key"]
    assert '#i-ok"/></svg>Succeeded</span>' in page
    assert '#i-error"/></svg>Refused</span>' in page
    assert '<span class="subtle">Not recorded</span>' in page
    assert ">Fake module</td>" in page and ">Sync itself</td>" in page
    assert "<dt>action</dt><dd>credential.revealed</dd>" in page
    assert "<dt>fingerprint</dt><dd>SHA256:3f9a</dd>" in page
    # Audit has no log-only filters.
    for field in ("lf-level", "lf-job", "lf-run", "lf-step", "logs-newer"):
        assert f'id="{field}"' not in page


def test_the_actor_filter_offers_everyone_and_each_administrator(signed_in):
    """Everyone, then each allowlisted address (the actor sign-in, Settings
    and the credential actions record), then Sync itself: the scheduler and
    the host."""
    AllowlistEntry.objects.create(address="second@example.org")
    audit.record("job.pause", actor="schedule")
    audit.record("keyring.rotate", actor="host", details={"key_id": "k3"})
    audit.record("allowlist.add", actor="admin@example.org")
    page = html(signed_in.get("/audit/"))
    actor = page.split('id="lf-actor"')[1].split("</select>")[0]
    assert re.findall(r'<option value="([^"]*)"', actor) == [
        "",
        "admin@example.org",
        "second@example.org",
        "sync",
    ]
    assert ">Everyone</option>" in actor
    assert ">Sync (on a schedule or the host)</option>" in actor
    assert ">host</td>" in page
    syncs = html(signed_in.get("/audit/?actor=sync"))
    assert sorted(messages(syncs)) == ["Job pause", "Keyring rotate"]
    assert selected(syncs, "lf-actor") == "sync"
    found = html(signed_in.get("/audit/?q=rotate"))
    assert messages(found) == ["Keyring rotate"]
    # An actor in the address but not on the list is offered as itself.
    page = html(signed_in.get("/audit/?actor=host"))
    assert selected(page, "lf-actor") == "host"


def fixed_actors():
    """Every actor that Sync's code names itself: each ``actor=`` of a call
    that is text, or a constant of its module."""
    root = Path(parishkit.sync.__file__).parent
    found = set()
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.keyword) or node.arg != "actor":
                continue
            if isinstance(node.value, ast.Constant):
                found.add(node.value.value)
            elif isinstance(node.value, ast.Name) and node.value.id.isupper():
                name = ".".join(path.relative_to(root).with_suffix("").parts)
                module = importlib.import_module(f"parishkit.sync.{name}")
                found.add(getattr(module, node.value.id))
    return found - {""}


def test_the_filter_knows_every_actor_that_is_no_person():
    """One that is added in the code belongs in the filter's choice for Sync."""
    assert fixed_actors() == set(query.SYNCS_ACTORS)


def test_the_retention_lines(signed_in):
    """Each page's heading says how long its records are kept, and links to
    the Settings section that changes it."""
    link = '<a href="/settings/logs/">Change in Settings</a>'
    page = html(signed_in.get("/logs/"))
    assert f"Kept 90 days, or less once Sync&#x27;s data reaches 1 GB. {link}" in page
    assert ">Everything</option>" in page  # a phone would cut a longer choice
    page = html(signed_in.get("/audit/"))
    assert (
        "Kept 2 years; nothing else removes them, and nobody can edit or "
        f"delete them. {link}" in page
    )
    assert ">Everything</option>" in page
    settings = CoreSettings.load()
    settings.log_max_age_days, settings.log_size_cap_bytes = 1, 250 * MIB
    settings.audit_max_age_days = 400
    settings.save()
    assert "Kept 1 day, or less once Sync&#x27;s data reaches 250 MB." in html(
        signed_in.get("/logs/")
    )
    assert "Kept 400 days; nothing" in html(signed_in.get("/audit/"))


# ---- The line about the results (#2517) --------------------------------------


def about_results(page: str) -> str:
    """The line above the table, as text."""
    line = page.split('<p class="logs-summary">')[1].split("</p>")[0]
    return unescape(re.sub(r"<[^>]+>", "", line)).strip()


@pytest.mark.parametrize(
    "address, words",
    [
        ("", "2 records in the last 24 hours showing 1–2"),
        ("range=1h", "2 records in the last hour showing 1–2"),
        ("range=7d", "2 records in the last 7 days showing 1–2"),
        ("range=30d", "2 records in the last 30 days showing 1–2"),
        ("range=all", "2 records in everything kept showing 1–2"),
        (
            "range=custom&from=2026-01-01T00:00Z",
            "2 records in the custom range showing 1–2",
        ),
        ("module=core", "1 record from Sync itself in the last 24 hours showing 1–1"),
        (
            "module=fake-module&range=all",
            "1 record from Fake module in everything kept showing 1–1",
        ),
        ("run=42", "No records of run 42 in the last 24 hours"),
        ("run=42&range=all", "No records of run 42"),
        ("run=42&module=core&range=all", "No records of run 42 from Sync itself"),
        (
            "run=42&module=core",
            "No records of run 42 from Sync itself in the last 24 hours",
        ),
        ("level=error", "No matching records in the last 24 hours"),
        ("job=x", "No matching records in the last 24 hours"),
        (
            "run=42&step=9",
            "No matching records of run 42 in the last 24 hours",
        ),
        ("q=Sync", "1 matching record in the last 24 hours showing 1–1"),
        # A search of only a space is none.
        ("q=%20", "2 records in the last 24 hours showing 1–2"),
    ],
)
def test_the_results_line_says_what_is_shown(signed_in, fake_module, address, words):
    """The count, the run and the module if the results are of one, the time
    range, and the rows shown. Any other filter makes them "matching" ones:
    there are more in that time. (The dot before "showing" is the style's.)"""
    log("of Sync")
    log("of a module", module="fake-module")
    assert about_results(html(signed_in.get(f"/logs/?{address}"))) == words


def test_audits_results_line_is_about_audits_filters(signed_in):
    """An actor is one that it doesn't name."""
    audit.record("sign_in", outcome="refused")
    words = about_results(html(signed_in.get("/audit/?range=all")))
    assert words == "1 record in everything kept showing 1–1"
    words = about_results(html(signed_in.get("/audit/?actor=host")))
    assert words == "No matching records in the last 7 days"


def test_the_results_line_of_a_later_page(signed_in):
    """Which of the records are on it."""
    for n in range(60):
        log(f"m{n}")
    before = hidden(html(signed_in.get("/logs/")), 'id="logs-next"', "before")
    words = about_results(html(signed_in.get(f"/logs/?before={before}")))
    assert words == "60 records in the last 24 hours showing 51–60"


def test_a_refused_apply_leaves_the_results_line_to_its_results(signed_in):
    """The line is about the records shown, those of the last filters that
    worked, not about the filters just refused."""
    log("kept")
    page = html(
        signed_in.get(
            "/logs/?run=abc&range=1h&shown=range%3D7d%26level%3Dinfo", headers=VIEWER
        )
    )
    assert about_results(page) == "1 record in the last 7 days showing 1–1"


# ---- More filters (#2517) ----------------------------------------------------


@pytest.mark.parametrize(
    "address, count",
    [
        ("", 0),
        ("level=error&q=x&range=7d", 0),
        ("module=core", 1),
        ("range=custom&from=2026-01-01T00:00Z&to=2026-02-01T00:00Z", 1),
        ("range=custom&module=core&job=x&run=7&step=9", 5),
    ],
)
def test_more_filters_counts_those_set_in_it_and_starts_closed(
    signed_in, address, count
):
    """A closed band never hides that it narrows the results: its button has
    the count, and its name has it in words. The bar's own filters don't
    count; a custom range counts once."""
    page = html(signed_in.get(f"/logs/?{address}"))
    button = page.split('id="lf-more-toggle"')[1].split("</button>")[0]
    shown = re.search(r'data-more-count aria-hidden="true">([^<]*)<', button)[1]
    words = re.search(r"data-more-words>([^<]*)<", button)[1]
    assert (shown, words) == ((str(count), f" ({count} set)") if count else ("", ""))
    assert 'aria-expanded="false"' in button
    assert 'aria-controls="lf-more"' in button
    assert " hidden" in tag(page, "lf-more")


@pytest.mark.parametrize(
    "address, opened",
    [
        ("run=abc", True),
        ("range=custom&from=x", True),
        ("range=custom&to=x", True),
        ("q=%22open", False),
    ],
)
def test_more_filters_opens_for_an_error_in_it(signed_in, address, opened):
    """A field marked in a closed band would be an error nobody sees."""
    page = html(signed_in.get(f"/logs/?{address}"))
    assert (" hidden" not in tag(page, "lf-more")) is opened
    assert f'aria-expanded="{str(opened).lower()}"' in tag(page, "lf-more-toggle")


def test_audits_more_filters_holds_from_to_and_module(signed_in):
    """Audit has no job, run or step to filter by, so it counts none that its
    address has."""
    page = html(signed_in.get("/audit/?run=42&step=3&job=x"))
    assert re.search(r'data-more-count aria-hidden="true">([^<]*)<', page)[1] == ""
    page = html(signed_in.get("/audit/"))
    band = page.split('id="lf-more"')[1].split("</form>")[0]
    assert re.findall(r'name="([a-z]+)"', band) == ["from", "to", "module", "shown"]
    bar = page.split('id="lf-form"')[1].split('id="lf-more"')[0]
    assert re.findall(r' name="([a-z]+)"', bar) == ["q", "range", "actor"]


# ---- Field errors (UI-R-015) -------------------------------------------------


@pytest.mark.parametrize(
    "address, field, message",
    [
        ("range=custom&from=2026-11-28T13:05", "lf-from", "Enter a date and time."),
        (
            "range=custom&from=2026-11-28T13:05Z&to=2026-11-27T13:05Z",
            "lf-to",
            "Choose a time after From.",
        ),
        ("run=abc", "lf-run", "Enter a run number, such as 42."),
        ("q=%22lectors", "lf-q", search.UNBALANCED),
        ("q=-+*", "lf-q", search.NOTHING),
    ],
)
def test_a_bad_value_is_marked_at_its_field_not_a_400_page(
    signed_in, address, field, message
):
    """The page answers 200 with the field marked, its message on its line,
    and a summary linking to it; the results leave the bad value out."""
    log("still shown")
    response = signed_in.get(f"/logs/?{address}")
    page = html(response)
    assert response.status_code == 200
    assert 'aria-invalid="true"' in tag(page, field)
    error = page.split(f'id="{field}-error">')[1].split("</p>")[0]
    assert unescape(error).endswith(message)
    assert f'<a href="#{field}" data-error-for="{field}">' in page
    assert "The filters weren't applied" in page
    assert "The results below leave out the values marked." in page
    assert messages(page) == ["still shown"]


def test_a_search_sqlite_refuses_is_marked_at_the_search_field(signed_in, monkeypatch):
    """Never a 500: SQLite refusing the expression is the plain message at
    the search box, and the results without the search."""
    log("shown anyway")
    monkeypatch.setattr(search, "to_match", lambda text: '"unterminated')
    page = html(signed_in.get("/logs/?q=x"))
    assert 'aria-invalid="true"' in tag(page, "lf-q")
    assert search.FAILED.replace("'", "&#x27;") in page
    assert messages(page) == ["shown anyway"]


# ---- In place (UI-R-010) -----------------------------------------------------


def test_the_viewer_region_answers_in_place_with_the_views_address(signed_in):
    """The helper gets only the region, its id echoed, the result on the
    status line and the address logs.js writes back."""
    log("one", level=30)
    log("two")
    response = signed_in.get("/logs/?level=warning&module=&job=&q=", headers=VIEWER)
    page = html(response)
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "logs-viewer"
    assert "<html" not in page
    assert "logs-page-actions" not in page and "Change in Settings" not in page
    assert status_words(response) == "Showing 1–1 of 1 record."
    assert 'data-query="range=24h&amp;level=warning"' in page
    assert messages(page) == ["one"]
    # Every control of the viewer is a GET form sent in place to this region.
    forms = re.findall(r"<form [^>]*>", page)
    assert len(forms) == 6
    assert all(
        'method="get"' in form and 'data-inplace-region="logs-viewer"' in form
        for form in forms
    )


def test_a_refused_apply_keeps_the_last_results_that_worked(signed_in):
    """400 with the region: the fields marked, the summary says so (the
    bar's line is left to Search's error), and the results, the address and
    what an export sends are the last filters that worked, which the form
    carries as ``shown``."""
    log("warning", level=30)
    log("info")
    response = signed_in.get(
        "/logs/?level=error&q=%22open&shown=range%3D24h%26level%3Dwarning",
        headers=VIEWER,
    )
    page = html(response)
    assert response.status_code == 400
    assert "X-ParishKit-Status" not in response
    assert "The filters weren't applied" in page
    assert 'aria-invalid="true"' in tag(page, "lf-q")
    assert selected(page, "lf-level") == "error"
    assert 'value="&quot;open"' in tag(page, "lf-q")
    assert messages(page) == ["warning"]
    assert 'data-query="range=24h&amp;level=warning"' in page
    assert 'data-filters="range=24h&amp;level=warning"' in page
    assert "The results below are from the last filters that worked." in page


def test_a_search_sqlite_refuses_on_an_in_place_apply_keeps_the_last_results(
    signed_in, monkeypatch
):
    """Filters that parse, with a search SQLite refuses: the Apply is
    refused, so the results, ``shown`` and the address stay those of the
    last filters that worked, as the note under the summary says; none
    of the new filters (the level here) is half-applied."""
    log("warning", level=30)
    log("info")
    monkeypatch.setattr(search, "to_match", lambda text: '"unterminated')
    response = signed_in.get(
        "/logs/?range=24h&level=warning&q=x&shown=range%3D24h%26level%3Dinfo",
        headers=VIEWER,
    )
    page = html(response)
    assert response.status_code == 400
    assert "X-ParishKit-Status" not in response
    assert "The filters weren't applied" in page
    assert 'aria-invalid="true"' in tag(page, "lf-q")
    assert selected(page, "lf-level") == "warning"
    assert messages(page) == ["info", "warning"]
    assert 'data-query="range=24h&amp;level=info"' in page
    assert 'name="shown" value="range=24h&amp;level=info"' in page
    assert "The results below are from the last filters that worked." in page


def test_clear_filters_is_unavailable_at_the_defaults(signed_in):
    """UI conventions, Clear filters: unavailable, with its reason, while
    every filter is at its default; its form asks for the defaults."""
    page = html(signed_in.get("/logs/"))
    clear = tag(page, "lf-clear")
    assert 'aria-disabled="true"' in clear and 'form="lf-clear-form"' in clear
    reason = parts("lf-clear-reason", reason="Filters are at their defaults.")
    assert f'<span id="lf-clear-reason" data-line-parts>{reason}</span>' in page
    assert re.search(r'<form id="lf-clear-form" method="get" action="/logs/"', page)
    page = html(signed_in.get("/logs/?level=error"))
    assert "aria-disabled" not in tag(page, "lf-clear")


def test_empty_tables_say_why(signed_in):
    """UI-R-031: no records at all, or none matching, each with what next;
    the filtered one offers Clear filters."""
    page = html(signed_in.get("/logs/"))
    assert "<strong>No logs yet</strong>" in page
    assert "<strong>No audit records yet</strong>" in html(signed_in.get("/audit/"))
    log("info only")
    page = html(signed_in.get("/logs/?level=error"))
    assert "<strong>No records match these filters</strong>" in page
    assert 'id="lf-empty-clear" type="submit" form="lf-clear-form"' in page
    log("old", ago=timedelta(days=2))
    LogRecord.objects.filter(message="info only").delete()
    page = html(signed_in.get("/logs/"))
    assert "Choose a longer time range or a lower level." in page
    assert '<th scope="col">Message</th>' in page


def test_the_pager_follows_keyset_cursors(signed_in):
    """Next asks for the records before the last row, Previous for those
    after the first; the address keeps the cursor; rows per page carry
    the filters."""
    made = [log(f"r{n}") for n in range(30)]
    page = html(signed_in.get("/logs/?size=25"))
    assert "Showing 1–25 of 30 records" in page
    assert 'aria-disabled="true"' in tag(page, "logs-prev")
    before = hidden(page, 'id="logs-next"', "before")
    assert before == str(made[5].id)
    assert hidden(page, 'id="logs-next"', "size") == "25"
    response = signed_in.get(
        f"/logs/?range=24h&level=info&size=25&before={before}", headers=VIEWER
    )
    second = html(response)
    assert status_words(response) == "Showing 26–30 of 30 records."
    assert messages(second) == [f"r{n}" for n in range(4, -1, -1)]
    assert (
        f'data-query="range=24h&amp;level=info&amp;size=25&amp;before={before}"'
        in second
    )
    assert 'aria-disabled="true"' in tag(second, "logs-next")
    assert hidden(second, 'id="logs-prev"', "after") == str(made[4].id)
    # Newer records is for the first page only (UI-R-013).
    assert 'aria-disabled="true"' in tag(second, "logs-newer")
    assert "Go to the first page to see newer records." in second
    # Rows per page sends the filters without the size or a cursor.
    sizes = second.split('id="logs-size-form"')[1].split("</form>")[0]
    assert re.findall(r'name="([^"]*)" value', sizes) == ["range", "level"]


# ---- Newer records -----------------------------------------------------------


def test_newer_records_answers_the_rows_after_the_newest_shown(signed_in):
    """The rows after ``after`` that the filters match, newest first, with
    the id to ask after next."""
    first = log("first")
    page = html(signed_in.get("/logs/"))
    assert f'data-newest="{first.id}"' in tag(page, "logs-newer")
    later = [log(f"later {n}", level=30) for n in range(3)]
    log("quiet")
    response = signed_in.get(f"/logs/?level=warning&after={first.id}", headers=NEWER)
    answer = html(response)
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "logs-newer"
    assert messages(answer) == ["later 2", "later 1", "later 0"]
    assert f'data-last="{later[-1].id}"' in answer and "data-more" not in answer
    assert status_words(response) == "3 newer records added at the top."


def test_newer_records_says_when_too_many_are_waiting(signed_in, monkeypatch):
    """More than one answer holds: no rows, and ``data-more``."""
    monkeypatch.setattr(query, "TAIL_LIMIT", 2)
    for n in range(3):
        log(f"r{n}")
    answer = html(signed_in.get("/logs/?after=0", headers=NEWER))
    assert "data-more" in answer and messages(answer) == []


def test_newer_records_refuses_bad_filters_as_json(signed_in):
    """The helper gets JSON for a refusal, never a page."""
    response = signed_in.get("/logs/?after=x", headers=NEWER)
    assert response.status_code == 400 and response.json()["error"] == "bad_filters"


# ---- Exports -----------------------------------------------------------------


def test_the_viewer_carries_the_results_filters_for_the_exports(signed_in):
    """The exports stand in the heading, which no answer replaces, so they
    name only their addresses; the filters, those of the results, are the
    viewer's, without the cursor of a later page (logs.js joins them)."""
    for n in range(30):
        log(f"lectors {n}", level=30)
    page = html(signed_in.get("/logs/?level=warning&q=lectors&size=25"))
    before = hidden(page, 'id="logs-next"', "before")
    page = html(
        signed_in.get(f"/logs/?level=warning&q=lectors&size=25&before={before}")
    )
    assert 'data-export-url="/logs/export.csv"' in tag(page, "logs-export-csv")
    filters = "range=24h&amp;level=warning&amp;q=lectors&amp;size=25"
    assert f'data-query="{filters}&amp;before={before}"' in page
    assert f'data-filters="{filters}"' in page
    heading = page.split('<div class="page-header">')[1].split('id="logs-viewer"')[0]
    assert heading.count("data-export-url") == 2 == page.count("data-export-url")
    for button in ("logs-export-csv", "logs-export-jsonl"):  # why it waits
        described = 'aria-describedby="logs-export-status-reason"'
        assert described in tag(page, button)
    assert 'id="logs-export-status-reason"' in heading
    page = html(signed_in.get("/audit/"))
    assert 'data-export-url="/audit/export.jsonl"' in tag(page, "logs-export-jsonl")
    assert 'data-filters="range=7d"' in page


@pytest.mark.parametrize("headers", [SCRIPT, {}])
def test_the_export_check_answers_the_filename_and_count_unaudited(signed_in, headers):
    """``check=1``: JSON with the filename and the record count, nothing
    streamed and nothing audited."""
    log("one")
    log("two")
    response = signed_in.get("/logs/export.csv?check=1", headers=headers)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    answer = response.json()
    assert answer["records"] == 2
    assert re.fullmatch(r"sync-logs-\d{4}-\d\d-\d\d\.csv", answer["filename"])
    assert not AuditRecord.objects.filter(action__endswith=".exported").exists()


@pytest.mark.parametrize("kind", ["logs", "audit"])
def test_an_exports_date_is_the_parishs(signed_in, kind):
    """Not UTC's, in a zone where it is another day now: one of these two is,
    at any hour."""
    utc = timezone.now().date()
    zone, day = next(
        (name, day)
        for name in ("Pacific/Kiritimati", "Pacific/Niue")
        if (day := timezone.localdate(timezone=ZoneInfo(name))) != utc
    )
    CoreSettings.load()
    CoreSettings.objects.update(timezone=zone)
    answer = signed_in.get(f"/{kind}/export.csv?check=1").json()
    assert answer["filename"] == f"sync-{kind}-{day}.csv"
    assert "note" not in answer
    response = signed_in.get(f"/{kind}/export.csv")
    assert answer["filename"] in response["Content-Disposition"]


@pytest.mark.parametrize("kind", ["logs", "audit"])
@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
def test_an_export_in_an_unknown_time_zone_has_utcs_date(signed_in, kind, fmt):
    """An update's zone data can drop the saved zone: the export still comes,
    dated in UTC, and its check says so (#4512)."""
    url = f"/{kind}/export.{fmt}"
    assert "note" not in signed_in.get(f"{url}?check=1").json()
    CoreSettings.objects.update(timezone="America/Nowhere")
    before = timezone.now().date()
    answer = signed_in.get(f"{url}?check=1").json()
    response = signed_in.get(url)
    assert response.status_code == 200
    days = {before, timezone.now().date()}  # midnight may pass meanwhile
    names = [f"sync-{kind}-{day}.{fmt}" for day in days]
    assert answer["filename"] in names
    assert any(name in response["Content-Disposition"] for name in names)
    assert answer["note"] == views.UNKNOWN_ZONE


@pytest.mark.parametrize("headers", [SCRIPT, {}])
def test_the_export_check_refuses_bad_filters_as_json(signed_in, headers):
    """The check's refusal is JSON with the message, for the status line."""
    response = signed_in.get("/audit/export.jsonl?check=1&q=%22open", headers=headers)
    assert response.status_code == 400
    assert response.json()["message"] == search.UNBALANCED
    assert not AuditRecord.objects.filter(action__endswith=".exported").exists()


# ---- Sign-in, maintenance and secrets ----------------------------------------


@pytest.mark.parametrize(
    "url, headers",
    [
        ("/logs/", VIEWER),
        ("/audit/", VIEWER),
        ("/logs/?after=0", NEWER),
        ("/logs/export.csv?check=1", SCRIPT),
    ],
)
def test_sign_in_is_required(client, url, headers):
    """Signed out: a browser is sent to sign in; the helper gets 401."""
    response = client.get(url)
    assert response.status_code == 302 and "/sign-in/" in response["Location"]
    response = client.get(url, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"


def test_the_pages_are_served_during_maintenance(signed_in, maintenance_flag):
    """Reads are never refused by the barrier; the forms are GETs, so
    sync.js leaves them available."""
    maintenance_flag.write_text("Updating\n")
    for url, headers in (
        ("/logs/", {}),
        ("/audit/", VIEWER),
        ("/logs/?after=0", NEWER),
    ):
        assert signed_in.get(url, headers=headers).status_code == 200
    assert signed_in.get("/logs/export.csv?check=1").status_code == 200


def test_only_reads_are_answered(signed_in):
    """GET only; a POST is refused."""
    assert signed_in.post("/logs/").status_code == 405
    assert signed_in.post("/audit/").status_code == 405


def test_no_page_or_answer_holds_a_secret(signed_in):
    """Log fields (redacted by the handler) and audit details (redacted by
    the safety net) never reach the pages, the regions, Newer records or
    the export check, in any encoding."""
    value = SECRET.decode()
    logging.getLogger("parishkit.sync.tests").warning(
        "stored", extra={"fields": {"password": value, "nested": {"api_key": value}}}
    )
    assert logbook.flush()
    audit.record("credential.set", details={"token": value, "value": value})
    texts = [
        html(signed_in.get("/logs/")),
        html(signed_in.get("/audit/")),
        html(signed_in.get("/logs/?level=warning", headers=VIEWER)),
        html(signed_in.get("/audit/?q=credential", headers=VIEWER)),
        html(signed_in.get("/logs/?after=0", headers=NEWER)),
        html(signed_in.get("/logs/export.jsonl?check=1&q=stored")),
    ]
    assert "[redacted]" in texts[0] and "[redacted]" in texts[1]
    assert leaked(SECRET, *texts) == []


# ---- Scale -------------------------------------------------------------------

SCALE = 100_000
# Only a real regression (a full scan or OFFSET walk per request) comes
# near this; shared CI runners vary too much for a tight bound. The
# deterministic checks are the queries: no OFFSET, keyset cursors.
BOUND_SECONDS = 10.0


def test_the_logs_page_at_a_hundred_thousand_records(signed_in):
    """With 100,000 records: the page, a filtered view (level, module and
    search) and a page several Nexts deep each answer within the bound,
    and no query uses OFFSET (keyset pages only). Each time is printed."""
    now = timezone.now()
    stamp = connection.ops.adapt_datetimefield_value
    began = time.perf_counter()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO sync_logs_logrecord (at, level, logger, module, job, run, "
            "step, source, message, fields) VALUES (%s, %s, 't', %s, '', '', '', "
            "'web', %s, '{}')",
            [
                (
                    stamp(now - timedelta(seconds=n)),
                    30 if n % 10 == 0 else 20,
                    "groups" if n % 2 == 0 else "",
                    f"record {n} {'lectors' if n % 7 == 0 else 'ushers'}",
                )
                # Oldest first, as a log grows: ids rise with time, so the
                # 24-hour window's moving edge drops only the oldest rows and
                # never shifts a page's position between requests.
                for n in reversed(range(SCALE))
            ],
        )
    print(f"inserted {SCALE:,} records in {time.perf_counter() - began:.2f} s")

    def timed(url: str, headers=None):
        """GET ``url``; its text, after checking the time it took."""
        began = time.perf_counter()
        response = signed_in.get(url, headers=headers or {})
        took = time.perf_counter() - began
        print(f"{url}: {took:.3f} s")
        assert response.status_code == 200, url
        assert took < BOUND_SECONDS, f"{url}: {took:.2f} s"
        return html(response)

    with CaptureQueriesContext(connection) as seen:
        page = timed("/logs/")
        assert re.search(r"Showing 1–50 of \d\d,\d{3} records", page)
        filtered = timed("/logs/?level=warning&module=groups&q=lectors", VIEWER)
        assert messages(filtered) and all("lectors" in m for m in messages(filtered))
        deep = page
        for _ in range(5):
            before = hidden(deep, 'id="logs-next"', "before")
            deep = timed(f"/logs/?range=24h&level=info&before={before}", VIEWER)
        assert "Showing 251–300 of " in deep
    assert not [q["sql"] for q in seen.captured_queries if "OFFSET" in q["sql"].upper()]
