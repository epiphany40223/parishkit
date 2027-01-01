"""Each operational alert closes with a link to the Admin page to open (#3766)."""

import json
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.http import QueryDict
from django.urls import resolve, reverse

from parishkit.stewardship import operational_slack_worker
from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.jobs import operational_sources
from parishkit.stewardship.jobs.delivery_metadata import (
    STATE_LABELS,
    STUCK,
)
from parishkit.stewardship.jobs.models import NONTERMINAL_STATES, TASK_STATES
from parishkit.stewardship.jobs.operational_content import (
    AUTOMATION_KINDS,
    NO_PAGE,
    PAGES,
    TITLES,
    UPDATE_DOWN_TITLE,
    AlertPhase,
    IncidentKind,
    page_link,
    render_alert,
    usable_origin,
)
from parishkit.stewardship.jobs.operational_routing import mail_render, site_origin
from parishkit.stewardship.jobs.security_content import KINDS as SECURITY_TITLES
from parishkit.stewardship.jobs.task_reads import parse_window
from parishkit.stewardship.observability import Event
from parishkit.stewardship.operational_delivery import OperationalMail, OperationalSlack
from parishkit.stewardship.system_health import REGISTRY, tile_name
from parishkit.stewardship.web.namespaces import admin_return_path

from .test_operational_delivery import mail, slack, slack_request

ORIGIN = "https://stewardship.parish.example"
TEMPLATES = Path(navigation.__file__).parent / "templates/stewardship"
# Alerts of problems on System health that link the page to act on instead.
ACTED_ON = {
    IncidentKind.MAIL_PREPARATION_FAILED: ("production_progress", ""),
    IncidentKind.SEND_EMAILS_FAILED: ("deliveries", f"state={STUCK}"),
}
UNUSABLE = [
    None,
    "",
    7,
    ["https://parish.example"],
    "parish.example",
    "ftp://parish.example",
    "https://",
    "https://user:password@parish.example",
    "https://parish.example/admin",
    "https://parish.example?next=x",
    "https://parish.example#x",
    "https://parish.example|x",
    "https://parish.example>",
    'https://parish.example"',
    "https://parish.example\n",
    "https://parish.example\\x",
    "https://parish example",
    "https://" + "a" * 300,
]


def parts(message):
    """The plain text and the HTML of one email."""
    return tuple(
        message.get_body(preferencelist=(kind,)).get_content()
        for kind in ("plain", "html")
    )


def of_kind(message, kind, origin=ORIGIN, **changes):
    """``message`` about another kind, with the site's address."""
    alert = replace(message.alert, kind=kind, **changes)
    return replace(message, alert=alert, origin=origin)


def test_every_kind_has_a_page_or_is_listed_without_one():
    """A new kind must choose; only a site that does not answer has no page."""
    assert set(PAGES) | NO_PAGE == set(IncidentKind)
    assert not set(PAGES) & NO_PAGE
    assert {IncidentKind.WEB_UNHEALTHY} == NO_PAGE


@pytest.mark.parametrize("kind", list(PAGES))
def test_each_path_is_its_pages_real_address(kind):
    """The name is the page's own, and sign-in returns to the address."""
    name, path = PAGES[kind]
    address, _, part = path.partition("#")
    path = address.partition("?")[0]
    match = resolve(path)
    assert match.namespace == "admin" and not match.kwargs.get("task_id")
    assert reverse(f"admin:{match.url_name}") == path
    assert str(navigation.PAGES[match.url_name].label) == name
    # Sign-in keeps a filter; the browser never sends the part.
    assert admin_return_path(address) == address
    if match.url_name == "automation_access":
        assert part == "automation-notices"
    elif part:
        key = part.removeprefix("health-")
        assert match.url_name == "system_health" and part != key
        assert tile_name(key) and key in {row[0] for row in REGISTRY.values()}


def test_a_problem_of_system_health_links_its_own_tile():
    """The tile that lists it, by the registry the page itself uses."""
    listed = {kind for kind in PAGES if kind.value in REGISTRY} - set(ACTED_ON)
    # The page may not open without a usable key: System logs, below.
    listed -= {IncidentKind.BACKUP_KEY_UNUSABLE}
    assert IncidentKind.MAIL_PROVIDER_UNAVAILABLE in listed and len(listed) == 10
    tiles = {kind: REGISTRY[kind.value][0] for kind in listed} | {
        # The page lists these under another name.
        IncidentKind.SOURCE_REFRESH_FAILED: REGISTRY["source_failed"][0],
        IncidentKind.SOURCE_STALE: REGISTRY["source_late"][0],
        IncidentKind.FAMILY_SUBMIT_FAILED: REGISTRY["submit_failed"][0],
        IncidentKind.RETRY_REFUSAL_UNRECORDED: REGISTRY["refusal_unrecorded"][0],
    }
    for kind, tile in tiles.items():
        assert PAGES[kind][1] == f"/admin/system/health/#health-{tile}", kind


def test_mail_that_waits_for_a_person_links_where_a_person_acts():
    """Retry, and the emails with Try again now; System health lists both on its
    Mail tile (#3724, #3734)."""
    for kind, (page, query) in ACTED_ON.items():
        path, _, found = PAGES[kind][1].partition("?")
        assert (path, found) == (reverse(f"admin:{page}"), query)
        assert REGISTRY[kind.value][0] == "mail"
    assert query == f"state={STUCK}" and STUCK in STATE_LABELS
    # The words name the choice that the link opens (#4433).
    words = said(mail(), kind, AlertPhase.OPENED)
    assert f"Open Sent mail: {STATE_LABELS[STUCK]} lists each one" in words
    assert "Needs attention" not in words


def test_only_the_failed_send_alert_names_trying_many_again_at_once():
    """By email and in Slack, with the page's own words, and not once it has
    ended (#3938). A mail service that refuses or halts has another alert."""
    page = navigation.PAGES["deliveries"].label
    source = (TEMPLATES / "deliveries.html").read_text(encoding="utf-8")
    assert '<label for="delivery-state">{% translate "Delivery" %}</label>' in source
    assert 'value="retry_unsent"' in source and '"Try again now" %}' in source
    advice = (
        "Once the cause is fixed, you can try many again at once: "
        f"on {page}, choose {STATE_LABELS[STUCK]} under Delivery, select the emails "
        "and choose Try again now."
    )
    for kind in IncidentKind:
        for phase in (AlertPhase.OPENED, AlertPhase.REPEATED, AlertPhase.RESOLVED):
            told = kind is IncidentKind.SEND_EMAILS_FAILED
            told = told and phase is not AlertPhase.RESOLVED
            sent = of_kind(mail(), kind, phase=phase)
            posted = of_kind(slack(), kind, phase=phase).message()["text"]
            assert (advice in render_alert(sent.alert).text) is told, kind
            assert (advice in posted) is told, kind


def said(message, kind, phase):
    """What an alert of ``kind`` says between its title and its facts, the same by
    email and in Slack."""
    alert = of_kind(message, kind, phase=phase).alert
    text = render_alert(alert).text
    assert text in replace(slack(), alert=alert).message()["text"]
    return text.split("\n\n")[1]


# The kinds with a text of their own since #4195, with the tile it names.
LIKELY = {
    IncidentKind.TASK_FAILED: None,
    IncidentKind.SOURCE_REFRESH_FAILED: "source",
    IncidentKind.SOURCE_STALE: "source",
    IncidentKind.SOURCE_DESTRUCTIVE_CHANGE: "source",
    IncidentKind.SOURCE_TENANT_MISMATCH: "source",
    IncidentKind.BACKUP_RPO_BREACH: "backups",
    IncidentKind.BACKUP_OFFSITE_FAILED: "backups",
}


@pytest.mark.parametrize("kind", list(IncidentKind))
def test_an_alert_names_no_page_that_does_not_exist(kind):
    """No page is called the operational log, and the automation notices are not on
    Home (#4195)."""
    for phase in AlertPhase:
        if phase is not AlertPhase.ESCALATED:
            words = said(mail(), kind, phase)
            assert "operational log" not in words and "dashboard" not in words


@pytest.mark.parametrize("kind", list(IncidentKind))
def test_the_general_sentence_names_the_page_the_alert_links(kind):
    """System logs only when that is the page, or when there is no link."""
    page = PAGES.get(kind, ("System logs", ""))[0]
    for phase, general in (
        (AlertPhase.OPENED, f"Administrator attention is required. Open {page} for"),
        (AlertPhase.RESOLVED, f"This condition has recovered. Open {page} if"),
    ):
        words = said(mail(), kind, phase)
        if "Administrator attention" in words or "has recovered" in words:
            assert words.startswith(general)


@pytest.mark.parametrize("kind", list(LIKELY))
def test_a_likely_alert_says_what_works_and_what_its_page_always_has(kind):
    """The page it links, by name, and nothing that the page offers only at times."""
    words = said(mail(), kind, AlertPhase.OPENED)
    assert "This does not stop " in words or "The site keeps using the " in words
    assert f"Open {PAGES[kind][0]}" in words
    # The failed refresh has one sentence more (#4457).
    limit = 360 if kind is IncidentKind.SOURCE_REFRESH_FAILED else 300
    assert len(words) < limit
    tile = LIKELY[kind]
    if tile:
        assert f"its {tile_name(tile)} tile says" in words
    for button in ("Take a backup now", "Refresh now", "Accept this change once"):
        assert button not in words
    for link, panel in (
        ("Refresh from ParishSoft", "source"),
        ("Off-site backups (Google Drive)", "backups"),
    ):
        if link in words:
            assert tile == panel
            page = f"system-health-panel-{panel}.html"
            assert link in (TEMPLATES / page).read_text(encoding="utf-8")


def test_a_refresh_waits_until_the_families_emails_are_sent():
    """As Help says of a failed or late refresh; the site may recover by itself."""
    for kind in (IncidentKind.SOURCE_REFRESH_FAILED, IncidentKind.SOURCE_STALE):
        words = said(mail(), kind, AlertPhase.OPENED)
        assert "going out, look into it once they are sent" in words
    topic = (
        Path(navigation.__file__).parents[1] / "help/en/when-something-goes-wrong.md"
    )
    assert "Look into it once the emails are sent." in topic.read_text(encoding="utf-8")


def test_only_the_failed_refresh_names_go_live_by_the_menus_name():
    """While a go-live is open, a person may have to act (#4457)."""
    name = navigation.PAGES["go_live"].label
    for kind in IncidentKind:
        words = said(mail(), kind, AlertPhase.OPENED)
        named = f"If you are going live, also open {name}: it says whether" in words
        assert named is (kind is IncidentKind.SOURCE_REFRESH_FAILED)


def test_the_off_site_alert_names_the_settings_own_button_and_never_a_recovery():
    """Test access is on the page it names. The alert also ends without a copy."""
    kind = IncidentKind.BACKUP_OFFSITE_FAILED
    source = (TEMPLATES / "integration-settings.html").read_text(encoding="utf-8")
    assert "Choose Test access there." in said(mail(), kind, AlertPhase.OPENED)
    assert '{% translate "Test access" %}' in source
    ended = said(mail(), kind, AlertPhase.RESOLVED)
    assert "recovered" not in ended and "still waits for its copy" in ended


def test_the_automation_alerts_name_the_page_that_lists_the_notices():
    """Home only counts them (#1673)."""
    for kind in AUTOMATION_KINDS:
        name = PAGES[kind][0]
        assert name == "Automation access"
        for phase in (AlertPhase.OPENED, AlertPhase.RESOLVED):
            words = said(mail(), kind, phase)
            assert f"Review the automation notices on {name}" in words


def test_a_failed_cleanup_links_the_step_that_can_retry_it():
    """It fails before Production is confirmed: a draft, still in Testing."""
    path = PAGES[IncidentKind.PRODUCTION_CLEANUP_FAILED][1]
    assert path == reverse("admin:go_live_prepare")
    campaign = SimpleNamespace(state="draft")
    state = navigation.MenuState(campaign, "testing", lambda: True)
    assert navigation.MENU_REASONS["go_live"](state) is None
    refused = navigation.MENU_REASONS["production_progress"](state)
    assert refused is navigation.NOT_CONFIRMED


def test_a_failed_cleanup_says_what_to_do_and_what_has_not_gone_out():
    """Retry only if the page offers it, and never that nothing has gone out:
    letters may have (#4488)."""
    kind = IncidentKind.PRODUCTION_CLEANUP_FAILED
    words = said(mail(), kind, AlertPhase.OPENED)
    page = (TEMPLATES / "go-live-prepare.html").read_text(encoding="utf-8")
    assert '{% translate "Retry" %}' in page
    assert f"Open {PAGES[kind][0]} and choose Retry once, if the page offers it" in (
        words
    )
    # The page's own sentence (#4479).
    sentence = "No invitation email has gone to any Family."
    assert sentence in words and sentence in page
    assert "fails again, call your IT person." in page
    assert words.endswith("fails again, call your IT person.")
    assert len(words) < 300
    # Its repeats say the same; its end says neither.
    assert said(mail(), kind, AlertPhase.REPEATED) == words
    assert "Retry" not in said(mail(), kind, AlertPhase.RESOLVED)


def test_mail_that_waits_for_a_person_names_whom_its_page_names():
    """One name for one person, on the page or in its help (#4493). System health's
    help on both alerts has it too."""
    topics = Path(navigation.__file__).parents[1] / "help/en"
    named = {
        IncidentKind.MAIL_PREPARATION_FAILED: TEMPLATES / "production-progress.html",
        IncidentKind.SEND_EMAILS_FAILED: topics / "sent-mail.md",
    }
    assert set(named) == set(ACTED_ON)
    for kind, page in named.items():
        for phase in (AlertPhase.OPENED, AlertPhase.REPEATED):
            words = said(mail(), kind, phase)
            assert "fails again, ask your IT person." in words
            assert "operator" not in words
        source = page.read_text(encoding="utf-8")
        assert "your IT person" in source and "operator" not in source
    topic = (topics / "system-health.md").read_text(encoding="utf-8")
    section = topic.split("{#mail-waits}")[1].split("\n## ")[0]
    assert section.count("your IT person") == 3 and "operator" not in section


def test_a_failed_task_links_the_list_that_shows_it():
    """Unfiltered, Background work lists only tasks not finished yet."""
    path, _, query = PAGES[IncidentKind.TASK_FAILED][1].partition("?")
    assert path == reverse("admin:background") and query == "state=failed"
    assert "failed" in TASK_STATES and "failed" not in NONTERMINAL_STATES
    assert parse_window(QueryDict(query), listing=True)[1] == "failed"
    # That page and the task's name nobody, so the alert says it as other pages (#4493).
    words = said(mail(), IncidentKind.TASK_FAILED, AlertPhase.OPENED)
    assert words.endswith("If it has no Retry button, ask your IT person.")


@pytest.mark.parametrize(
    "event",
    [
        Event.FACT_DRIFT,
        Event.BACKUP_KEY_UNUSABLE,
        Event.CONFIG_MISMATCH,
    ],
)
def test_a_problem_only_system_logs_is_sure_to_show_links_it(event, monkeypatch):
    """System health may not open without a key."""
    assert PAGES[opened(event, monkeypatch)] == ("System logs", reverse("admin:logs"))


def opened(event, monkeypatch):
    """The kind of alert that one logged event opens."""
    seen = []
    monkeypatch.setattr(
        operational_sources,
        "record_observation",
        lambda kind, *args, **options: seen.append(kind),
    )
    operational_sources.critical_log(event)
    (kind,) = seen
    return kind


@pytest.mark.parametrize("event", [Event.DUE_WORK_LAG, Event.BOUNDARY_LAG])
def test_late_work_links_the_page_that_counts_the_emails_waiting(event, monkeypatch):
    """It may be a send or anything else, so the words are true of both, and System
    logs, which says what is late, is named too (#4257)."""
    kind = opened(event, monkeypatch)
    assert PAGES[kind] == ("Mail queue", reverse("admin:mail_queue"))
    words = said(mail(), kind, AlertPhase.OPENED)
    # The label of the one number that also counts emails not prepared yet, and the
    # page's own words where there is no send.
    panel = (TEMPLATES / "family-send-progress.html").read_text(encoding="utf-8")
    assert '<dt>{% translate "Remaining" %}</dt>' in panel
    assert "not prepared yet" in panel
    assert "No Family email send is in progress right now" in panel
    assert "Open Mail queue: Remaining says how many" in words
    assert "says that no send is in progress, something else is late" in words
    # A pause and a limit hold emails up without a fault, in the page's own words.
    holds = (TEMPLATES / "delivery-holds.html").read_text(encoding="utf-8")
    assert "Sending is paused after" in holds and "own sending limit" in holds
    assert "names no pause and no sending limit" in words
    assert "If an invitation or a reminder is going out" in words
    assert "System logs says what" in words
    ended = said(mail(), kind, AlertPhase.RESOLVED)
    assert "recovered" not in ended and "Remaining on Mail queue" in ended


# The kinds that 0299 (#4257) gave words of their own.
CURED = (
    IncidentKind.SCHEDULER_LAG,
    IncidentKind.LIMITER_UNAVAILABLE,
    IncidentKind.LIMITER_STATE_LOST,
    IncidentKind.ADMIN_ABUSE,
    IncidentKind.FAMILY_ABUSE,
    IncidentKind.STORAGE_INTEGRITY,
    IncidentKind.WEB_UNHEALTHY,
)


@pytest.mark.parametrize("kind", CURED)
def test_an_alert_says_when_to_call_the_it_person_and_holds_no_command(kind):
    """Short enough for a phone, and nothing to type that fails as written."""
    words = said(mail(), kind, AlertPhase.OPENED)
    assert "your IT person" in words and len(words) < 520
    assert "docker" not in words and "Family ID" not in words


def test_the_web_servers_alert_names_a_step_that_restarts_it():
    """The guide's title, the section's and the step, which has the whole command."""
    words = said(mail(), IncidentKind.WEB_UNHEALTHY, AlertPhase.OPENED)
    assert "Stewardship launch runbooks, section Outside monitor, step 4" in words
    guide = Path(__file__).parents[2] / "docs/guides/stewardship-launch-runbooks.md"
    text = guide.read_text(encoding="utf-8")
    assert text.startswith("# Stewardship launch runbooks\n")
    section = text.split("\n## Outside monitor\n")[1].split("\n## ")[0]
    step = section.split("\n4. ")[1].split("\n5. ")[0]
    assert "logs" in step and "restart" in step and "-f COMPOSE_FILE -p PROJECT" in step


def test_the_guide_lists_every_alert_by_its_title():
    """The table at its start, for the person who is called (#4257)."""
    guide = Path(__file__).parents[2] / "docs/guides/stewardship-operational-alerts.md"
    section = guide.read_text(encoding="utf-8").split("\n## ")[1]
    rows = [line for line in section.splitlines() if line.startswith("| ")][2:]
    assert all(line.count("|") == 5 for line in rows)
    listed = [line.split(" | ")[0].removeprefix("| ") for line in rows]
    listed += re.findall("“(.+?)”", section.split("Nothing raises these yet:")[1])
    titles = (*TITLES.values(), *SECURITY_TITLES.values(), UPDATE_DOWN_TITLE)
    assert sorted(listed) == sorted(titles)


def test_the_topic_for_a_bad_day_names_these_alerts():
    """By the titles they have (#4257)."""
    topic = (
        Path(navigation.__file__).parents[1] / "help/en/when-something-goes-wrong.md"
    )
    text = " ".join(topic.read_text(encoding="utf-8").split())
    # The topic, which is not for IT staff, has no server.
    assert "An alert says that the site is not responding" in text
    for kind in CURED[:-1]:
        assert f'"{TITLES[kind]}"' in text, kind


@pytest.mark.parametrize("kind", list(PAGES))
@pytest.mark.parametrize("phase", [AlertPhase.OPENED, AlertPhase.RESOLVED])
def test_the_link_closes_the_email_and_the_slack_message(kind, phase):
    """Everything before it is what an alert without a link says."""
    name, path = PAGES[kind]
    url = ORIGIN + path
    sample = of_kind(mail(), kind, phase=phase)
    text, html = parts(sample.message())
    plain, _ = parts(replace(sample, origin=None).message())
    assert text.rstrip("\n") == plain.rstrip("\n") + f"\n\nOpen {name}: {url}"
    assert html.count("href=") == 1
    assert f'href="{url}"' in html and f">{url}</a>" in html
    assert html.index("</dl>") < html.index("href=")

    notice = of_kind(slack(), kind, phase=phase)
    message, bare = notice.message(), replace(notice, origin=None).message()
    assert message["text"] == bare["text"] + f"\n\nOpen {name}: <{url}>"
    assert message | {"text": ""} == bare | {"text": ""}


@pytest.mark.parametrize("origin", UNUSABLE)
def test_an_alert_without_a_usable_address_goes_out_without_a_link(origin):
    """Exactly the message and the payload it had before links."""
    assert usable_origin(origin) is None
    for sample in (mail(), slack()):
        changed = replace(sample, origin=origin)
        assert changed == sample
        assert changed.payload() == sample.payload()
        assert "origin" not in changed.payload()
        # A helper that is handed a bad one sends the alert too.
        assert type(sample).from_payload(sample.payload() | {"origin": origin}) == (
            sample
        )
    text, html = parts(replace(mail(), origin=origin).message())
    assert "http" not in text and "href=" not in html
    assert "http" not in replace(slack(), origin=origin).message()["text"]


def test_a_kind_without_a_page_gets_no_link():
    """The web server that does not answer."""
    for kind in NO_PAGE:
        assert page_link(kind, ORIGIN) is None
        text, html = parts(of_kind(mail(), kind).message())
        assert "http" not in text and "href=" not in html
        assert "http" not in of_kind(slack(), kind).message()["text"]


@pytest.mark.parametrize(
    "origin",
    [ORIGIN, "http://localhost:8000", "http://[::1]:8000", "https://192.0.2.1"],
)
def test_every_form_of_a_deployments_address_is_usable(origin):
    """What ``deployment._origin`` admits; a trailing slash is not doubled."""
    assert usable_origin(origin) == usable_origin(origin + "/") == origin
    link = page_link(IncidentKind.TASK_FAILED, origin + "/")
    path = "/admin/system/background/?state=failed"
    assert link == ("Background work", origin + path)


def test_the_address_crosses_the_pipe_and_a_retry_sends_the_same():
    """The helper has no settings; it rebuilds one message from one payload."""
    for sample in (replace(mail(), origin=ORIGIN), replace(slack(), origin=ORIGIN)):
        payload = json.loads(json.dumps(sample.payload()))
        assert payload["origin"] == ORIGIN
        again = type(sample).from_payload(payload)
        assert again == sample
        with pytest.raises(ValueError):
            type(sample).from_payload(payload | {"path": "/admin/"})
    first = replace(mail(), origin=ORIGIN)
    again = OperationalMail.from_payload(first.payload())
    assert parts(first.message()) == parts(again.message())
    assert first.message()["Message-ID"] == again.message()["Message-ID"]
    notice = replace(slack(), origin=ORIGIN)
    assert OperationalSlack.from_payload(notice.payload()).message() == notice.message()
    assert operational_slack_worker.decode_request(slack_request(notice))[1] == notice


def test_the_link_holds_only_the_address_and_a_fixed_page():
    """No incident or recipient in any kind's address; two fixed filters."""
    filters = {
        IncidentKind.TASK_FAILED: "?state=failed",
        IncidentKind.SEND_EMAILS_FAILED: f"?state={STUCK}",
    }
    for kind, (_, path) in PAGES.items():
        path = path.removesuffix(filters.get(kind, ""))
        assert re.fullmatch(r"/admin/(?:[a-z-]+/)*(?:#[a-z-]+)?", path), kind


def test_the_kept_copy_has_no_link_and_the_message_takes_the_setting(settings):
    """SQL compares the kept copy with its own content, which has no address."""
    sample = mail()

    def built():
        """The message and its kept copy, as dispatch builds them."""
        return mail_render(
            configuration_id=sample.semantic_key,
            sender=sample.sender,
            reply_to=sample.reply_to,
            address=sample.recipients[0],
            semantic_key=sample.semantic_key,
            alert=sample.alert,
        )

    settings.STEWARDSHIP_PUBLIC_ORIGIN = ORIGIN
    message, kept = built()
    assert message.origin == ORIGIN
    content = render_alert(sample.alert)
    assert (kept.html, kept.text) == (content.html, content.text)
    assert "http" not in kept.text and "href=" not in kept.html
    del settings.STEWARDSHIP_PUBLIC_ORIGIN
    assert site_origin() is None
    assert built() == (sample, kept)
