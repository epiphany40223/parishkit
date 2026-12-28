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
    STATE_GROUPS,
    STATE_LABELS,
    STUCK,
)
from parishkit.stewardship.jobs.models import NONTERMINAL_STATES, TASK_STATES
from parishkit.stewardship.jobs.operational_content import (
    NO_PAGE,
    PAGES,
    AlertPhase,
    IncidentKind,
    page_link,
    render_alert,
    usable_origin,
)
from parishkit.stewardship.jobs.operational_routing import mail_render, site_origin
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
    IncidentKind.SEND_EMAILS_FAILED: ("deliveries", "state=needs_attention"),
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
    assert query == "state=needs_attention" and "needs_attention" in STATE_GROUPS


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


def test_a_failed_cleanup_links_the_step_that_can_retry_it():
    """It fails before Production is confirmed: a draft, still in Testing."""
    path = PAGES[IncidentKind.PRODUCTION_CLEANUP_FAILED][1]
    assert path == reverse("admin:go_live_prepare")
    campaign = SimpleNamespace(state="draft")
    state = navigation.MenuState(campaign, "testing", lambda: True)
    assert navigation.MENU_REASONS["go_live"](state) is None
    refused = navigation.MENU_REASONS["production_progress"](state)
    assert refused is navigation.NOT_CONFIRMED


def test_a_failed_task_links_the_list_that_shows_it():
    """Unfiltered, Background work lists only tasks not finished yet."""
    path, _, query = PAGES[IncidentKind.TASK_FAILED][1].partition("?")
    assert path == reverse("admin:background") and query == "state=failed"
    assert "failed" in TASK_STATES and "failed" not in NONTERMINAL_STATES
    assert parse_window(QueryDict(query), listing=True)[1] == "failed"


@pytest.mark.parametrize(
    "event",
    [
        Event.DUE_WORK_LAG,
        Event.BOUNDARY_LAG,
        Event.FACT_DRIFT,
        Event.BACKUP_KEY_UNUSABLE,
        Event.CONFIG_MISMATCH,
    ],
)
def test_a_problem_only_system_logs_is_sure_to_show_links_it(event, monkeypatch):
    """System health lists no late work, and may not open without a key."""
    seen = []
    monkeypatch.setattr(
        operational_sources,
        "record_observation",
        lambda kind, *args, **options: seen.append(kind),
    )
    operational_sources.critical_log(event)
    (kind,) = seen
    assert PAGES[kind] == ("System logs", reverse("admin:logs"))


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
        IncidentKind.SEND_EMAILS_FAILED: "?state=needs_attention",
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
