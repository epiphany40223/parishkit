"""The declarative Admin navigation covers every route and yields sound trails."""

import json
import logging
import re
from contextlib import nullcontext
from datetime import UTC, datetime
from html.parser import HTMLParser
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.template.loader import render_to_string
from django.urls import get_resolver, reverse

from parishkit.stewardship.accounts import admin_context
from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.content_tabs import tab_query

from .family_pages_cases import asked, tick

# The campaigns' end, far from now: nothing here is about its passing.
END = datetime(2154, 11, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _downloaded(monkeypatch):
    """ParishSoft data has been downloaded, unless a test says otherwise.

    The menu reads it from the database (``admin_context.menu_state``);
    these tests run without one.
    """
    from parishkit.stewardship.accounts import admin_context

    monkeypatch.setattr(admin_context, "parishsoft_downloaded", lambda: True)


def _admin_patterns():
    """Every named route in the Admin namespace, with its converter types."""
    admin = next(
        pattern
        for pattern in get_resolver().url_patterns
        if getattr(pattern, "namespace", None) == navigation.NAMESPACE
    )
    return {
        pattern.name: re.findall(r"<(\w+):(\w+)>", str(pattern.pattern))
        for pattern in admin.url_patterns
        if getattr(pattern, "name", None)
    }


ROUTES = _admin_patterns()


def _arguments(name):
    """Plausible arguments for a route and its ancestors: UUIDs and strings.

    A page's ancestors may need arguments its own route lacks (a test email
    names no slot); its view supplies those, so the whole chain's are given.
    """
    return {
        parameter: uuid4() if converter == "uuid" else "parishsoft"
        for page in navigation._chain(name)
        for converter, parameter in ROUTES[page]
    }


def _items(arguments=None):
    """Every menu entry, available, as if the actor could open everything.

    Each entry's URL is the page's own, built from ``arguments`` where its
    route needs them, so trails may link it.
    """
    return [
        navigation.MenuItem(
            navigation.PAGES[entry.name].section,
            entry.name,
            navigation.PAGES[entry.name].label,
            navigation._link(entry.name, arguments or {}) or f"/nav/{entry.name}",
        )
        for entry in navigation.MENU
    ]


def test_every_admin_route_is_either_a_page_or_explicitly_not_one():
    """A new Admin route must be placed in the navigation or listed as a non-page."""
    pages = set(navigation.PAGES)
    assert not pages & navigation.NON_PAGES
    assert not (pages | navigation.NON_PAGES) & navigation.SLASHLESS
    known = pages | navigation.NON_PAGES | navigation.SLASHLESS
    assert set(ROUTES) == known, set(ROUTES) ^ known


def test_pages_form_acyclic_trees_within_known_sections():
    """Parents exist, chains end at a root, and children share their section."""
    sections = {section.key for section in navigation.SECTIONS}
    for name, page in navigation.PAGES.items():
        assert page.section is None or page.section in sections, name
        if page.parent is not None:
            parent = navigation.PAGES[page.parent]
            assert parent.section == page.section, name
        assert navigation._chain(name)[-1] == name


def test_route_parameters_match_the_resolver():
    """Ancestor links are reversed with exactly the arguments each route needs."""
    parameters = navigation.route_parameters()
    for name, converters in ROUTES.items():
        assert parameters[name] == tuple(parameter for _, parameter in converters)


@pytest.mark.parametrize("name", sorted(navigation.PAGES))
def test_every_admin_page_renders_a_breadcrumb_trail(name):
    """Home first, then the section and ancestors, ending at the current page."""
    arguments = _arguments(name)
    match = SimpleNamespace(
        url_name=name, namespace=navigation.NAMESPACE, kwargs=arguments
    )
    sections, trail = navigation.build(match, _items(arguments))
    page = navigation.PAGES[name]
    assert trail[0]["label"] == navigation.PAGES["index"].label
    assert trail[-1] == {"label": page.label, "url": None}
    if name == "index":
        assert len(trail) == 1
        return
    labels = [crumb["label"] for crumb in trail]
    if page.section:
        assert labels[1] == navigation.SECTION_LABELS[page.section]
        assert any(section["current"] for section in sections)
    # Each ancestor links to a real Admin URL built from this page's arguments.
    chain = navigation._chain(name)
    # The trail ends with the chain: its ancestors, then the current page.
    for ancestor, crumb in zip(chain[:-1], trail[-len(chain) : -1], strict=True):
        assert crumb["label"] == navigation.PAGES[ancestor].label
        needed = navigation.route_parameters()[ancestor]
        # Pages and emails opens at the tab that lists the page's subject (#1063).
        query = (
            "?" + tab_query(arguments["kind"], arguments["slot"])
            if ancestor == "content_catalog" and "slot" in arguments
            else ""
        )
        # A POST-only review page is named but never linked.
        assert crumb["url"] == (
            reverse(f"admin:{ancestor}", kwargs={key: arguments[key] for key in needed})
            + query
            if navigation.PAGES[ancestor].linkable
            else None
        )
    html = render_to_string(
        "stewardship/admin-breadcrumbs.html",
        {"admin_chrome": {"breadcrumbs": trail}},
    )
    assert 'aria-label="Breadcrumb"' in html
    assert html.count('aria-current="page"') == 1
    assert str(page.label) in html


def test_current_item_and_section_follow_the_page_chain():
    """Editing an email highlights Campaign › Pages and emails in the sidebar."""
    campaign = uuid4()
    match = SimpleNamespace(
        url_name="content_edit",
        namespace=navigation.NAMESPACE,
        kwargs={"campaign_id": campaign, "kind": "email", "slot": "initial"},
    )
    sections, trail = navigation.build(match, _items({"campaign_id": campaign}))
    current = [section for section in sections if section["current"]]
    assert [section["key"] for section in current] == ["campaign"]
    # The listed ancestor is marked as the current location, not the page.
    assert [
        (item["label"], item["current"])
        for item in current[0]["items"]
        if item["current"]
    ] == [(navigation.PAGES["content_catalog"].label, "true")]
    assert [crumb["label"] for crumb in trail] == [
        navigation.PAGES["index"].label,
        navigation.SECTION_LABELS["campaign"],
        navigation.PAGES["content_catalog"].label,
        navigation.PAGES["content_edit"].label,
    ]
    assert trail[2]["url"] == reverse("admin:content_catalog") + "?tab=emails"


@pytest.mark.parametrize(
    "name",
    [
        "report_emails",
        "report_email_new",
        "report_email_edit",
        "report_email_send",
        "report_email_send_item",
        "daily_digest_snapshot",
        "weekly_digest_snapshot",
        "weekly_digest_item",
    ],
)
def test_report_emails_pages_open_reports_and_queries(name):
    """The menu's open group and the trail agree, whatever the address (#4526)."""
    arguments = _arguments(name)
    match = SimpleNamespace(
        url_name=name, namespace=navigation.NAMESPACE, kwargs=arguments
    )
    sections, trail = navigation.build(match, _items(arguments))
    [current] = [section for section in sections if section["current"]]
    assert current["label"] == trail[1]["label"] == "Reports and queries"
    marked = [item["name"] for item in current["items"] if item["current"]]
    assert marked == ["report_emails"]


def test_sections_without_visible_entries_are_omitted():
    """Capability filtering happens upstream: an unlisted section never appears."""
    match = SimpleNamespace(url_name="reports", namespace="admin", kwargs={})
    items = [("reports", "reports", "Campaign reports", "/r")]
    sections, trail = navigation.build(match, items)
    assert [section["key"] for section in sections] == ["reports"]
    assert trail[1] == {"label": navigation.SECTION_LABELS["reports"], "url": "/r"}


def test_breadcrumb_label_overrides_only_the_current_page():
    """A view can name the specific email while ancestors keep their labels."""
    trail = [
        {"label": "Home", "url": "/admin/"},
        {"label": "Campaign", "url": "/c"},
        {"label": "Edit page or email", "url": None},
    ]
    html = render_to_string(
        "stewardship/admin-breadcrumbs.html",
        {"admin_chrome": {"breadcrumbs": trail}, "breadcrumb_label": "Reminder"},
    )
    assert '<span aria-current="page">Reminder</span>' in html
    assert "Edit page or email" not in html


def test_non_admin_and_unknown_routes_yield_no_trail():
    """Family pages and unclassified matches never get Admin breadcrumbs."""
    for match in (
        None,
        SimpleNamespace(url_name="index", namespace="family", kwargs={}),
        SimpleNamespace(url_name="logout", namespace="admin", kwargs={}),
    ):
        _, trail = navigation.build(match, _items())
        assert trail == []


def test_exact_page_entry_is_marked_as_the_current_page():
    """On a sidebar entry's own page, its link is aria-current="page"."""
    match = SimpleNamespace(
        url_name="response_dashboard",
        namespace="admin",
        kwargs={"campaign_id": uuid4()},
    )
    sections, _ = navigation.build(match, _items())
    marked = [
        item for section in sections for item in section["items"] if item["current"]
    ]
    assert [(item["label"], item["current"]) for item in marked] == [
        (navigation.PAGES["response_dashboard"].label, "page")
    ]


def test_a_step_of_a_guided_page_marks_that_page_and_never_repeats_it():
    """Go live's Prepare step is the Go live page: same name, its menu entry
    is aria-current="page", and the trail names Go live once (``step_of``)."""
    match = SimpleNamespace(url_name="go_live_prepare", namespace="admin", kwargs={})
    sections, trail = navigation.build(match, _items())
    marked = [
        (item["name"], item["current"])
        for section in sections
        for item in section["items"]
        if item["current"]
    ]
    assert marked == [("go_live", "page")]
    assert [section["key"] for section in sections if section["current"]] == [
        "campaign"
    ]
    labels = [str(crumb["label"]) for crumb in trail]
    assert labels == [
        str(navigation.PAGES["index"].label),
        str(navigation.SECTION_LABELS["campaign"]),
        "Go live",
    ]
    assert (
        navigation.PAGES["go_live_prepare"].label == navigation.PAGES["go_live"].label
    )
    html = render_to_string(
        "stewardship/admin-breadcrumbs.html", {"admin_chrome": {"breadcrumbs": trail}}
    )
    assert html.count("Go live") == 1
    assert html.count('aria-current="page"') == 1


def test_retained_content_trail_avoids_the_current_campaign_editor():
    """Historical content links back through Campaign settings, not the editor."""
    assert navigation._chain("content_history_revision") == [
        "campaign_settings",
        "content_history",
        "content_history_revision",
    ]


@pytest.mark.parametrize(
    "state,ever_active,locked,mode,modules,offered",
    [
        ("draft", False, False, "testing", ["financial"], True),
        ("draft", False, False, "testing", ["census"], False),
        # A fixed structure still edits its short labels (#1569).
        ("draft", False, True, "testing", ["financial"], True),
        ("draft", True, False, "testing", ["financial"], True),
        ("active", True, True, "production", ["financial"], True),
        ("draft", False, False, "production", ["financial"], True),
        ("archived", True, False, "production", ["financial"], False),
    ],
)
def test_share_options_is_offered_only_where_it_can_be_edited(
    monkeypatch, state, ever_active, locked, mode, modules, offered
):
    """The sidebar never links to share options the page would refuse: it
    edits a draft's whole list, a live campaign's short labels, and never
    an archived campaign's."""
    from parishkit.stewardship.accounts import admin_context

    monkeypatch.setattr(admin_context, "allows", lambda *args, **kwargs: True)
    campaign = SimpleNamespace(
        pk=uuid4(),
        state=state,
        ever_active=ever_active,
        structural_locked=locked,
        active_configuration=SimpleNamespace(values={"modules": modules}, ends_at=END),
    )
    items = admin_context._navigation_items(
        SimpleNamespace(ministries=()), True, campaign, SimpleNamespace(mode=mode)
    )
    # The entry stays in the menu either way; it is linked only when offered.
    (share,) = [item for item in items if item.name == "share_settings"]
    assert (share.url is not None) is offered
    assert (share.reason is None) is offered


def _match(name, **kwargs):
    """A resolver-match stand-in for an Admin page."""
    return SimpleNamespace(url_name=name, namespace=navigation.NAMESPACE, kwargs=kwargs)


def test_a_test_email_trail_names_its_email_editor():
    """Preview and test email sits under the revision it sends, by name."""
    revision = uuid4()
    placed = navigation.Placement(
        arguments={"kind": "email", "slot": "initial"},
        labels={"content_revision": "Initial invitation"},
    )
    match = _match("campaign_mail_families", revision_id=revision)
    _, trail = navigation.build(match, _items(), placed)
    assert [crumb["label"] for crumb in trail][2:] == [
        navigation.PAGES["content_catalog"].label,
        "Initial invitation",
        navigation.PAGES["campaign_mail"].label,
        navigation.PAGES["campaign_mail_families"].label,
    ]
    assert trail[3]["url"] == reverse(
        "admin:content_revision", args=["email", "initial", revision]
    )
    assert trail[4]["url"] == reverse("admin:campaign_mail", args=[revision])
    assert navigation.back(match, placed)["url"] == trail[4]["url"]


def test_a_timeline_export_trail_keeps_the_family():
    """A placed query reaches the ancestor's crumb and back link, nothing else.

    The Timeline export's trail runs through its Family's Timeline (#1570).
    """
    family = uuid4()
    placed = navigation.Placement(
        parent="timeline",
        arguments={"family_id": family},
        queries={"timeline": "sort=when"},
    )
    match = _match("report_export", request_id=uuid4())
    _, trail = navigation.build(match, _items(), placed)
    timeline = reverse("admin:timeline", args=[family])
    assert [crumb["label"] for crumb in trail][2:] == [
        navigation.PAGES["family_directory"].label,
        navigation.PAGES["timeline"].label,
        navigation.PAGES["report_export"].label,
    ]
    assert navigation.PAGES["timeline"].label == "Timeline"
    assert trail[2]["url"] == reverse("admin:family_directory")
    assert trail[3]["url"] == timeline + "?sort=when"
    assert navigation.back(match, placed)["url"] == timeline + "?sort=when"


def test_a_placed_configuration_change_joins_its_origin_section():
    """A change confirmed on an editor shows that editor's trail and section."""
    campaign, request_id = uuid4(), uuid4()
    placed = navigation.Placement(
        parent="content_edit",
        arguments={"campaign_id": campaign, "kind": "email", "slot": "initial"},
        flow="change",
        step="apply",
    )
    match = _match("configuration_request", request_id=request_id)
    sections, trail = navigation.build(match, _items(), placed)
    assert [crumb["label"] for crumb in trail] == [
        navigation.PAGES["index"].label,
        navigation.SECTION_LABELS["campaign"],
        navigation.PAGES["content_catalog"].label,
        navigation.PAGES["content_edit"].label,
        navigation.PAGES["configuration_request"].label,
    ]
    edit = reverse("admin:content_edit", args=["email", "initial"])
    assert trail[3]["url"] == edit
    assert [section["key"] for section in sections if section["current"]] == [
        "campaign"
    ]
    assert navigation.back(match, placed) == {
        "label": navigation.PAGES["content_edit"].label,
        "url": edit,
    }


def test_an_unplaced_configuration_change_returns_home():
    """Without a remembered origin, the status page stands under Home."""
    match = _match("configuration_request", request_id=uuid4())
    _, trail = navigation.build(match, _items())
    assert [crumb["label"] for crumb in trail] == [
        navigation.PAGES["index"].label,
        navigation.PAGES["configuration_request"].label,
    ]
    assert navigation.back(match) == {
        "label": navigation.PAGES["index"].label,
        "url": reverse("admin:index"),
    }


def test_a_user_deletion_returns_to_users_not_the_post_only_action():
    """Delete user cannot be opened by a link, so Return goes to Users (#952)."""
    placed = navigation.Placement(parent="user_delete", flow="change", step="apply")
    match = _match("configuration_request", request_id=uuid4())
    _, trail = navigation.build(match, _items(), placed)
    assert trail[-2] == {"label": navigation.PAGES["user_delete"].label, "url": None}
    assert navigation.back(match, placed)["url"] == reverse("admin:users")


def test_an_unknown_placed_parent_is_ignored():
    """A parent that is not a registered page leaves the static chain."""
    match = _match("configuration_request", request_id=uuid4())
    placed = navigation.Placement(parent="login")
    _, trail = navigation.build(match, _items(), placed)
    assert len(trail) == 2


@pytest.mark.parametrize(
    "step,states",
    [
        ("edit", ["current", "upcoming", "upcoming"]),
        ("review", ["done", "current", "upcoming"]),
        ("apply", ["done", "done", "current"]),
    ],
)
def test_flow_steps_mark_done_current_and_upcoming(step, states):
    """The indicator shows every step of the flow and where the Admin is."""
    shown = navigation.steps(navigation.Placement(flow="change", step=step))
    assert [item["state"] for item in shown] == states
    assert [item["label"] for item in shown] == [
        label for _key, label in navigation.FLOWS["change"]
    ]
    html = render_to_string(
        "stewardship/admin-flow-steps.html", {"admin_chrome": {"flow_steps": shown}}
    )
    assert html.count('aria-current="step"') == 1
    assert html.count("(done)") == states.count("done")


def test_flow_steps_are_absent_without_a_known_flow_and_step():
    """Pages outside a flow, or naming an unknown step, show no indicator."""
    for placed in (
        None,
        navigation.Placement(),
        navigation.Placement(flow="change", step="nonsense"),
        navigation.Placement(flow="nonsense", step="edit"),
    ):
        assert navigation.steps(placed) == []
    assert "<ol" not in render_to_string(
        "stewardship/admin-flow-steps.html", {"admin_chrome": {"flow_steps": []}}
    )


def test_flow_steps_give_way_to_the_campaign_setup_stepper():
    """Inside the Campaign setup wizard the stepper is the one step indicator.

    A placed flow still draws its steps outside the wizard; with
    ``campaign_wizard`` set (any wizard object) it draws nothing (#2976).
    """
    shown = navigation.steps(navigation.Placement(flow="change", step="edit"))
    assert 'id="flow-steps"' in render_to_string(
        "stewardship/admin-flow-steps.html",
        {"admin_chrome": {"flow_steps": shown, "campaign_wizard": None}},
    )
    assert "<ol" not in render_to_string(
        "stewardship/admin-flow-steps.html",
        {"admin_chrome": {"flow_steps": shown, "campaign_wizard": object()}},
    )


def test_change_origins_are_remembered_per_request_and_bounded():
    """The session maps recent change requests to the editor they came from."""
    editor = reverse("admin:content_edit", args=["email", "initial"])
    request = SimpleNamespace(session={}, path=editor)
    first = uuid4()
    navigation.remember_origin(request, first)
    assert navigation.change_origin(request, first) == (
        "content_edit",
        {"kind": "email", "slot": "initial"},
    )
    assert navigation.change_origin(request, uuid4()) is None
    for _ in range(navigation.ORIGINS_KEPT):
        navigation.remember_origin(request, uuid4())
    assert len(request.session[navigation.ORIGINS_KEY]) == navigation.ORIGINS_KEPT
    assert navigation.change_origin(request, first) is None


@pytest.mark.parametrize(
    "path",
    [
        "/family/",
        "/admin/no-such-page",
        "/admin/logout",
        # An old address (#864), remembered before its page moved.
        "/admin/configuration/integrations/parishsoft",
        # A fixed id keeps the test ID the same wherever it is collected.
        "/admin/changes/00000000-0000-4000-8000-000000000001/",
        None,
    ],
)
def test_change_origins_accept_only_registered_admin_pages(path):
    """A remembered path that is not an Admin page only loses the trail."""
    request_id = uuid4()
    request = SimpleNamespace(session={navigation.ORIGINS_KEY: {str(request_id): path}})
    assert navigation.change_origin(request, request_id) is None


def test_another_administrators_change_stands_under_system_logs():
    """Another Administrator's change, which only System logs links to,
    returns there, even when this session remembers an origin (#2874)."""
    request_id = uuid4()
    editor = reverse("admin:campaign_settings")
    request = SimpleNamespace(
        session={navigation.ORIGINS_KEY: {str(request_id): editor}}
    )
    assert navigation.change_origin(request, request_id, others=True) == ("logs", {})
    assert navigation.change_origin(request, request_id) == ("campaign_settings", {})


def test_change_origins_need_a_session():
    """Requests without a session (scripts, tests) neither store nor read."""
    request = SimpleNamespace(path="/admin/users")
    navigation.remember_origin(request, uuid4())
    assert navigation.change_origin(request, uuid4()) is None


def test_going_live_draws_only_its_own_step_bar():
    """Going live has no numbered flow list: every Go live step, Production
    activation included (#1585 slice 5), draws the Go live step bar instead,
    whose last step is Activation."""
    from parishkit.stewardship.accounts.go_live_check import STEPS

    assert "go_live" not in navigation.FLOWS
    assert [str(label) for _key, label in STEPS][-1] == "Activation"


@pytest.mark.parametrize("offered", [True, False])
def test_a_sidebar_page_is_linked_only_while_the_sidebar_offers_it(offered):
    """A remembered origin the sidebar no longer offers is named, not linked.

    Share options, say, refuses once its campaign is locked, and the sidebar
    then hides it; the trail and Return link follow the sidebar (#196).
    """
    campaign = uuid4()
    share = reverse("admin:share_settings")
    items = [
        ("campaign", "campaign_settings", "Campaign settings", "/c"),
        *([("campaign", "share_settings", "Share options", share)] if offered else []),
    ]
    placed = navigation.Placement(
        parent="share_settings", arguments={"campaign_id": campaign}
    )
    match = _match("configuration_request", request_id=uuid4())
    _, trail = navigation.build(match, items, placed)
    assert trail[-2] == {
        "label": navigation.PAGES["share_settings"].label,
        "url": share if offered else None,
    }
    assert navigation.back(match, placed, items)["url"] == (
        share if offered else reverse("admin:index")
    )


def test_an_error_page_shows_no_step_or_placed_trail():
    """A view that recorded a step and then failed a recheck shows neither."""
    from parishkit.stewardship.web.error_pages import ERROR_PAGE_ATTRIBUTE

    request = SimpleNamespace()
    navigation.place(request, flow="export", step="prepare")
    assert navigation.placement(request).step == "prepare"
    setattr(request, ERROR_PAGE_ATTRIBUTE, True)
    assert navigation.placement(request) is None


# Stable menu shape (ADM-12.02 to .04; admin-portal spec, "Stable menu shape").


def _principal(role):
    """A real principal for a role; a Ministry leader holds one Ministry.

    ``designated`` is Staff with the Family pledges designation (#3018).
    """
    from parishkit.stewardship.accounts.policy import Principal

    designated = role == "designated"
    return Principal(
        uuid4(),
        frozenset({"staff" if designated else role}),
        frozenset({9}) if role == "ministry_leader" else frozenset(),
        pledges=designated,
    )


def _campaign(state="draft", modules=("financial", "ministry"), **facts):
    """A current-campaign stand-in carrying only what the menu reads."""
    values = {"modules": list(modules)} | facts.get("values", {})
    return SimpleNamespace(
        pk=uuid4(),
        state=state,
        ever_active=facts.get("ever_active", state != "draft"),
        structural_locked=facts.get("locked", state != "draft"),
        active_configuration=SimpleNamespace(values=values, ends_at=END),
    )


# Every campaign situation the chrome can be in: no current campaign, each
# lifecycle state, each module set, and a locked or once-live draft.
CAMPAIGNS = {
    "none": None,
    "draft": _campaign(),
    "locked draft": _campaign(locked=True),
    "once-live draft": _campaign(ever_active=True),
    "census only": _campaign(modules=("census",)),
    "financial only": _campaign(modules=("financial",)),
    "ministry only": _campaign(modules=("ministry",)),
    "with questions": _campaign(values={"family_questions": asked(tick(1))}),
    "with none left": _campaign(values={"family_questions": asked(last=1)}),
    **{
        state: _campaign(state)
        for state in ("scheduled", "active", "closed", "archived", "purging")
    },
}
ROLES = ("administrator", "designated", "staff", "ministry_leader")
# Which entries each role sees, whatever the mode or campaign state: Review
# work, then Reports and queries (R39 findings 1 and 4).
REPORTS = [
    "review_wizard",
    "census_changes",
    "ministry_report",
    "pledges_to_enter",
    "information_queue",
    "limitations_report",
    "response_dashboard",
    "campaign_comparison",
    "financial_report",
    "question_answers",
    "family_directory",
    "memberships_to_renew",
    "report_emails",
]
# The Administrator's menu in the spec's order (admin-portal spec, "Menu
# groups"), written out so that reordering MENU fails here. Entries for pages
# that do not exist yet are absent.
SPEC_ORDER = [
    # Campaign setup
    "campaign_settings",
    "content_catalog",
    "artwork_settings",
    "schedule_settings",
    "share_settings",
    "reminder_workgroup",
    "go_live",
    "production_progress",
    "finish_campaign",
    # Mail and Family portal
    "delivery_control",
    "mail_queue",
    "family_email_sends",
    "deliveries",
    "family_portal",
    "presence",
    # Review work
    "review_wizard",
    "census_changes",
    "ministry_report",
    "pledges_to_enter",
    "information_queue",
    "limitations_report",
    # Reports and queries
    "response_dashboard",
    "campaign_comparison",
    "financial_report",
    "question_answers",
    "family_directory",
    "memberships_to_renew",
    "report_emails",
    # Parish data
    "parish_settings",
    "branding_settings",
    "ministries",
    "hosted_files",
    "past_campaigns",
    "source_refresh",
    "parishsoft_fixes",
    # Users and access
    "users",
    "signed_in_sessions",
    "automation_access",
    # System
    "system_health",
    "updates",
    "integrations",
    "background",
    "logs",
]
SHAPES = {
    "administrator": SPEC_ORDER,
    # Staff see Parish data with its one entry for them (#1011), and nothing
    # of Mail and Family portal (#4526).
    "designated": [*REPORTS, "parishsoft_fixes"],
    # Without the Family pledges designation, no Pledges (#3018); Financial
    # stewardship stays, for its totals and charts.
    "staff": [
        *(name for name in REPORTS if name != "pledges_to_enter"),
        "parishsoft_fixes",
    ],
    "ministry_leader": ["review_wizard", "ministry_report"],
}


def _menu(role, campaign, mode, parishsoft_data=True):
    """The menu items ``portal_chrome`` would build for this situation."""
    from parishkit.stewardship.accounts import admin_context
    from parishkit.stewardship.accounts.policy import Capability, allows

    actor = _principal(role)
    return admin_context._navigation_items(
        actor,
        allows(actor, Capability.CONFIGURE),
        campaign,
        SimpleNamespace(mode=mode),
        parishsoft_data,
    )


@pytest.mark.parametrize("role", ROLES)
def test_each_role_has_one_menu_shape_in_every_mode_and_campaign_state(role):
    """Only the role hides an entry: the mode and the campaign only grey one out. But
    Answers to your questions is there only for a campaign that asks some (#1063)."""
    for mode in ("testing", "production"):
        for name, campaign in CAMPAIGNS.items():
            items = _menu(role, campaign, mode)
            shape = [
                entry
                for entry in SHAPES[role]
                if entry != "question_answers" or name in ("none", "with questions")
            ]
            assert [item.name for item in items] == shape, (mode, name)
            # Each entry sits in its page's group, in the menu's group order.
            order = [section.key for section in navigation.SECTIONS]
            assert [order.index(item.section) for item in items] == sorted(
                order.index(item.section) for item in items
            )
            for item in items:
                # Available with a URL, or greyed out with a reason: never both.
                assert (item.url is None) == bool(item.reason), (mode, name, item)


def test_every_campaign_entry_is_greyed_out_without_a_current_campaign():
    """No campaign: the campaign's pages say so instead of disappearing."""
    items = _menu("administrator", None, "testing")
    # Campaign pages, whose URLs name no campaign (#525, #865), still need one.
    needs = {
        "campaign_settings",
        "content_catalog",
        "artwork_settings",
        "schedule_settings",
        "share_settings",
        "reminder_workgroup",
        "go_live",
        "production_progress",
        "finish_campaign",
        "delivery_control",
        "family_email_sends",
        "report_emails",
        "response_dashboard",
        "campaign_comparison",
        "financial_report",
        "question_answers",
        "pledges_to_enter",
        "limitations_report",
        "census_changes",
        "information_queue",
        "ministry_report",
        "family_directory",
        "memberships_to_renew",
        "review_wizard",
    }
    for item in items:
        if item.name in needs:
            assert (item.url, item.reason) == (None, navigation.NO_CAMPAIGN), item
        else:
            assert item.url and item.reason is None, item


@pytest.mark.parametrize(
    "campaign,mode,name,reason",
    [
        # Pause and resume mail works in Testing too (#531); only an
        # archived campaign greys it out.
        ("archived", "testing", "delivery_control", "The campaign is archived"),
        (
            "draft",
            "testing",
            "production_progress",
            "Production has not been confirmed for this campaign; start at Go live",
        ),
        # Production mode set without a confirmation: the draft never went live.
        (
            "draft",
            "production",
            "production_progress",
            "Production has not been confirmed for this campaign; start at Go live",
        ),
        (
            "active",
            "production",
            "go_live",
            "Only a draft campaign can go live; this one already has",
        ),
        # Nothing is finished while the campaign runs (#527).
        (
            "active",
            "production",
            "finish_campaign",
            "The campaign has not closed yet",
        ),
        # Gone live but not started: Cancel go-live still returns it to
        # Testing, so the reason says where (#3226).
        (
            "scheduled",
            "production",
            "go_live",
            "This campaign has gone live and is waiting for its start; until "
            "then, Cancel go-live on Production activation returns it to Testing",
        ),
        # A live campaign's Share options edit only short labels (#1569);
        # only archiving closes the page.
        ("archived", "production", "share_settings", "The campaign is archived"),
        ("archived", "production", "content_catalog", "The campaign is archived"),
        ("archived", "production", "artwork_settings", "The campaign is archived"),
        # Its schedules never send, so they are not edited either (#1258).
        ("archived", "production", "schedule_settings", "The campaign is archived"),
        (
            "census only",
            "testing",
            "financial_report",
            "This campaign does not include Financial stewardship",
        ),
        (
            "census only",
            "testing",
            "ministry_report",
            "This campaign does not include Ministry stewardship",
        ),
    ],
)
def test_unavailable_entries_carry_their_plain_language_reason(
    campaign, mode, name, reason
):
    """Each greyed entry says why, in the words its tip shows."""
    (item,) = [
        item
        for item in _menu("administrator", CAMPAIGNS[campaign], mode)
        if item.name == name
    ]
    assert (item.url, str(item.reason)) == (None, reason)


def test_available_campaign_entries_link_the_current_campaign():
    """Production with a live campaign opens Pause and resume mail and activation."""
    campaign = CAMPAIGNS["active"]
    urls = {
        item.name: item.url for item in _menu("administrator", campaign, "production")
    }
    assert urls["delivery_control"] == reverse("admin:delivery_control")
    assert urls["production_progress"] == reverse("admin:production_progress")
    # The Response dashboard has its own entry (#522).
    assert urls["response_dashboard"] == reverse("admin:response_dashboard")
    assert urls["deliveries"] == reverse("admin:deliveries")


# A greyed-out page opened directly (ui-conventions, "Unavailable menu pages",
# #1128).
REASONS = (
    navigation.NO_CAMPAIGN,
    navigation.ARCHIVED,
    navigation.FINANCIAL_MISSING,
    navigation.MINISTRY_MISSING,
    navigation.CENSUS_MISSING,
    navigation.ALREADY_LIVE,
    navigation.CANCEL_GO_LIVE_FIRST,
    navigation.NOT_CONFIRMED,
    navigation.NO_SOURCE_DATA,
    navigation.NOT_CLOSED,
    navigation.CLOSE_FAILED,
)


def test_finish_the_campaign_opens_only_once_it_has_closed():
    """Greyed with its reason in every state before the close, then a link (#527)."""
    opened = set()
    for name, campaign in CAMPAIGNS.items():
        (item,) = [
            item
            for item in _menu("administrator", campaign, "production")
            if item.name == "finish_campaign"
        ]
        if item.url:
            opened.add(name)
            assert item.url == "/admin/campaign/finish/"
        elif campaign is not None:
            assert item.reason is navigation.NOT_CLOSED
    assert opened == {"closed", "archived", "purging"}


def test_a_failed_close_is_the_reason_and_leads_to_its_task():
    """Only then is the reason another one, and its page links the task (#4074)."""
    task = uuid4()
    state = navigation.MenuState(
        CAMPAIGNS["active"], "production", lambda: True, lambda: task
    )
    reason = navigation.MENU_REASONS["finish_campaign"](state)
    assert reason is navigation.CLOSE_FAILED
    greyed = navigation.Greyed("Finish the campaign", reason, None)
    label, url = navigation.failed_close_link(greyed, state).forward
    assert (str(label), url) == (
        "the failed task",
        reverse("admin:background_task_page", args=[task]),
    )
    closed = state._replace(campaign=CAMPAIGNS["closed"])
    assert navigation.MENU_REASONS["finish_campaign"](closed) is None
    other = greyed._replace(reason=navigation.NOT_CLOSED)
    assert navigation.failed_close_link(other, state) is other


def _situations():
    """Every (mode, campaign name, campaign) the chrome can be in."""
    return [
        (mode, name, campaign)
        for mode in ("testing", "production")
        for name, campaign in CAMPAIGNS.items()
    ]


def test_every_greyable_entry_has_a_direct_url_reason():
    """Guard: each entry that can be greyed out shows its reason when opened.

    A new entry with a reason check is covered without a list to update:
    its route answers at the entry's own URL name (which the access gate
    matches), it is a page rather than a non-page, and in some situation its
    page's refusal carries the menu's reason word for word. Every reason a
    check returns is one of the named strings, which the way-forward links
    match by identity.
    """
    greyable = {
        entry.name for entry in navigation.MENU if entry.reason is not navigation._never
    }
    assert greyable >= {"share_settings", "go_live", "delivery_control"}
    shown = set()
    for (mode, name, campaign), data in product(_situations(), (True, False)):
        items = _menu("administrator", campaign, mode, data)
        for item in items:
            greyed = navigation.greyed_entry(item.name, items)
            if item.reason is None:
                assert greyed is None
                continue
            assert any(item.reason is reason for reason in REASONS), item
            assert item.name in greyable
            assert greyed.reason is item.reason, (mode, name, data, item)
            refusal = greyed.refusal().refusal
            assert str(refusal.message).rstrip(".") == str(item.reason)
            assert str(refusal.title) == f"{item.label} isn't available right now"
            shown.add(item.name)
    assert shown == greyable
    for entry_name in greyable:
        assert get_resolver().resolve(reverse(f"admin:{entry_name}")).url_name == (
            entry_name
        )
        assert entry_name in navigation.PAGES
        assert entry_name not in navigation.NON_PAGES


def test_way_forward_links_only_entries_the_viewer_is_offered():
    """A missing module leads to Campaign settings, Production to Go-live
    readiness, a live campaign to its activation; never to a greyed entry."""
    targets = {page for _reason, page in navigation.FORWARD}
    assert targets <= navigation.MENU_NAMES
    census = _menu("administrator", CAMPAIGNS["census only"], "testing")
    greyed = navigation.greyed_entry("financial_report", census)
    assert greyed.forward == ("Campaign settings", reverse("admin:campaign_settings"))
    assert greyed.refusal().refusal.link == reverse("admin:campaign_settings")
    assert str(greyed.refusal().refusal.link_label) == "Go to Campaign settings"
    # Pause and resume mail works on a Testing draft too (#531).
    draft = _menu("administrator", CAMPAIGNS["draft"], "testing")
    assert navigation.greyed_entry("delivery_control", draft) is None
    live = _menu("administrator", CAMPAIGNS["active"], "production")
    assert navigation.greyed_entry("go_live", live).forward == (
        "Production activation",
        reverse("admin:production_progress"),
    )
    # A scheduled one leads there too, where Cancel go-live is (#3226).
    scheduled = _menu("administrator", CAMPAIGNS["scheduled"], "production")
    assert navigation.greyed_entry("go_live", scheduled).forward == (
        "Production activation",
        reverse("admin:production_progress"),
    )
    # A live campaign's Share options edit its short labels (#1569), so the
    # entry is not greyed; an archived campaign: nothing undoes it.
    assert navigation.greyed_entry("share_settings", live) is None
    archived = _menu("administrator", CAMPAIGNS["archived"], "production")
    assert navigation.greyed_entry("content_catalog", archived).forward is None
    assert navigation.greyed_entry("share_settings", archived).forward is None
    # Staff are never offered Campaign settings, so their page has no link.
    staff = _menu("staff", CAMPAIGNS["census only"], "testing")
    assert navigation.greyed_entry("financial_report", staff).forward is None
    assert (
        navigation.greyed_entry("financial_report", staff).refusal().refusal.link
        is None
    )
    # No ParishSoft data yet: Refresh from ParishSoft fetches it (#1242),
    # offered to Administrators only.
    empty = _menu("administrator", CAMPAIGNS["draft"], "testing", False)
    for name in ("ministries", "family_directory", "information_queue"):
        assert navigation.greyed_entry(name, empty).forward == (
            "Refresh from ParishSoft",
            reverse("admin:source_refresh"),
        )
    empty = _menu("staff", CAMPAIGNS["draft"], "testing", False)
    assert navigation.greyed_entry("family_directory", empty).forward is None


def test_pages_listing_parishsoft_data_wait_for_the_first_download():
    """Before the first download the pages that list ParishSoft data are
    greyed out with one reason, after any campaign reason (#1242)."""
    needs = {"ministries", "family_directory", "information_queue"}
    for campaign in (CAMPAIGNS["draft"], None):
        with_data = {i.name: i for i in _menu("administrator", campaign, "testing")}
        without = {
            i.name: i for i in _menu("administrator", campaign, "testing", False)
        }
        for name, item in without.items():
            if name not in needs:
                assert item == with_data[name], name
            elif campaign is None and name != "ministries":
                assert item.reason is navigation.NO_CAMPAIGN, name
            else:
                assert item.reason is navigation.NO_SOURCE_DATA, name
                assert with_data[name].url, name
    state = navigation.MenuState(None, "testing", lambda: False)
    assert navigation.PAGE_REASONS["source_form"](state) is navigation.NO_SOURCE_DATA


def test_menu_link_escapes_and_checks_only_known_pages():
    """``menu_link`` escapes its label, plain-texts a page the viewer's menu
    hides, and refuses a page it has no reason check for (#1242)."""
    from django.template import engines

    def render(source, chrome=None):
        """Render ``source`` with the stewardship tags and optional chrome."""
        template = engines["django"].from_string("{% load stewardship %}" + source)
        context = {"label": "<b>&</b>"}
        return template.render(context | ({"admin_chrome": chrome} if chrome else {}))

    # A label from the view (template literals are trusted, as in Django).
    label = '{% menu_link "family_directory" label %}'
    assert render(label) == (
        '<a href="/admin/reports/families/">&lt;b&gt;&amp;&lt;/b&gt;</a>'
    )
    # The viewer's menu has no directory entry: text, no link, no control.
    assert render(label, {"entries": {}}) == "&lt;b&gt;&amp;&lt;/b&gt;"
    with pytest.raises(ValueError, match="cannot check"):
        render('{% menu_link "delivery_refusals" "Refused" %}')


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_an_entry_hidden_by_role_is_never_explained(role):
    """A page the role may not open keeps its view's own refusal (403): the
    reason page is only for an entry the viewer's menu shows greyed out."""
    for mode, name, campaign in _situations():
        items = _menu(role, campaign, mode)
        for entry_name in navigation.MENU_NAMES - set(SHAPES[role]):
            assert navigation.greyed_entry(entry_name, items) is None, (mode, name)


def test_menu_entries_and_groups_follow_the_spec():
    """Eight groups in campaign order; every entry is a page in its group."""
    assert [str(section.label) for section in navigation.SECTIONS] == [
        "Campaign setup",
        "Mail and Family portal",
        "Review work",
        "Reports and queries",
        "Parish data",
        "Users and access",
        "System",
    ]
    assert len(navigation.MENU_NAMES) == len(navigation.MENU)
    for entry in navigation.MENU:
        assert navigation.PAGES[entry.name].parent is None, entry.name
        assert entry.name in ROUTES, entry.name


class _Menu(HTMLParser):
    """Collect the sidebar menu's anchors, reasons, groups and headings by
    attribute (admin-shell.html, #2662)."""

    def __init__(self):
        """Start with nothing collected."""
        super().__init__()
        self.anchors, self.reasons, self.groups, self.headings = [], {}, [], {}
        self.lists, self._reason = [], None

    def handle_starttag(self, tag, attrs):
        """Record each element of interest with its attributes."""
        attrs = dict(attrs)
        if tag == "a":
            self.anchors.append(attrs)
        elif tag == "span" and attrs.get("class") == "nav-reason":
            self._reason = attrs["id"]
            self.reasons[self._reason] = {"attrs": attrs, "text": ""}
        elif tag == "div" and attrs.get("class") == "nav-group":
            self.groups.append(attrs)
        elif tag == "h2" and attrs.get("class") == "nav-heading":
            self.headings[attrs["id"]] = attrs
        elif tag == "ul" and "aria-labelledby" in attrs:
            self.lists.append(attrs["aria-labelledby"])

    def handle_endtag(self, tag):
        """A reason's text ends with its span."""
        if tag == "span":
            self._reason = None

    def handle_data(self, data):
        """Gather a reason's text."""
        if self._reason:
            self.reasons[self._reason]["text"] += data


def _shell(chrome):
    """The sidebar and top bar for this chrome."""
    return render_to_string("stewardship/admin-shell.html", {"admin_chrome": chrome})


def _render(items, match=None):
    """The sidebar's menu (its Administration navigation) for these menu
    items on the given page."""
    sections, _trail = navigation.build(match, items)
    html = _shell({"home_url": "/admin/", "sections": sections})
    start = html.index('<nav class="nav"')
    return html[start : html.index("</nav>", start)]


def test_greyed_entries_are_focusable_links_without_href_described_by_their_reason():
    """No href; role, aria-disabled, tabindex and aria-describedby naming
    the reason, which is in view under the entry's name (UI-R-013)."""
    items = _menu("administrator", None, "testing")
    parsed = _Menu()
    parsed.feed(_render(items))
    greyed = [anchor for anchor in parsed.anchors if "aria-disabled" in anchor]
    assert len(greyed) == sum(1 for item in items if item.url is None) > 0
    for anchor in greyed:
        assert "href" not in anchor
        assert anchor["role"] == "link"
        assert anchor["aria-disabled"] == "true"
        assert anchor["tabindex"] == "0"
        reason = parsed.reasons[anchor["aria-describedby"]]
        assert reason["text"] == str(navigation.NO_CAMPAIGN)
    available = [anchor for anchor in parsed.anchors if "href" in anchor]
    # Home, then every available entry; none of them is marked unavailable.
    assert len(available) == 1 + sum(1 for item in items if item.url)
    assert not any("role" in anchor or "tabindex" in anchor for anchor in available)
    # Reason ids are unique, so each entry announces its own reason.
    assert len(parsed.reasons) == len(greyed)


def test_groups_are_headings_that_name_their_lists():
    """Each group's heading names its list of entries, in the registry's
    order; the current entry stays marked on the link to its catalog."""
    campaign = CAMPAIGNS["draft"]
    match = _match("content_edit", campaign_id=campaign.pk, kind="email", slot="x")
    parsed = _Menu()
    parsed.feed(_render(_menu("administrator", campaign, "testing"), match))
    assert list(parsed.headings) == [
        f"nav-{section.key}" for section in navigation.SECTIONS
    ]
    assert len(parsed.groups) == len(parsed.headings)
    assert parsed.lists == list(parsed.headings)
    assert {"href", "aria-current"} <= set(
        next(anchor for anchor in parsed.anchors if anchor.get("aria-current"))
    )


@pytest.mark.parametrize("pending", [False, True])
def test_the_sidebar_ends_with_sign_out(pending):
    """Sign out is the sidebar's last control, after the menu and
    Appearance, during setup as well."""
    html = _shell(
        {
            "setup_pending": pending,
            "setup_url": "/admin/setup",
            "home_url": "/admin/",
            "sections": navigation.build(None, _items())[0],
        }
    )
    sidebar = html[html.index('<aside class="sidebar"') : html.index("</aside>")]
    assert sidebar.rindex("Sign out") > sidebar.rindex("</nav>")
    assert sidebar.rindex("Sign out") > sidebar.rindex('name="pk-appearance"')
    assert (
        '<form class="account-signout" method="post" action="/admin/logout"'
        ' autocomplete="off">' in sidebar
    )


def test_appearance_is_at_the_sidebars_foot():
    """The Appearance choice (#1264) is a fieldset named Appearance at the
    sidebar's foot, before the account: three radios (sun, moon, monitor),
    each with an accessible name and a matching tooltip. Nothing is checked
    in the markup, since only the browser knows the choice. Sign-in has the
    bare shell and no choice, and Family pages have none."""
    html = _shell({"setup_pending": True, "setup_url": "/admin/setup"})
    sidebar = html[html.index('<aside class="sidebar"') : html.index("</aside>")]
    switch = sidebar[sidebar.index('<div class="appearance">') :]
    assert sidebar.index("</nav>") < sidebar.index('<div class="appearance">')
    assert switch.index("</fieldset>") < switch.index('<div class="account">')
    assert "<legend>Appearance</legend>" in switch
    labels = re.findall(
        r'<label title="([^"]+)"><input type="radio" name="pk-appearance" '
        r'value="(\w+)" autocomplete="off"><svg class="icon" aria-hidden="true">'
        r'<use href="/static/parishkit/icons.svg#i-(\w+)"/></svg>'
        r'<span class="visually-hidden">([^<]+)</span></label>',
        switch,
    )
    assert labels == [
        ("Light", "light", "sun", "Light"),
        ("Dark", "dark", "moon", "Dark"),
        ("Match this device", "auto", "monitor", "Match this device"),
    ]
    assert "checked" not in switch
    assert "pk-appearance" not in render_to_string("stewardship/login.html", {})
    assert "appearance" not in render_to_string("stewardship/family-login.html", {})
    static = Path(navigation.__file__).parent / "static" / "stewardship"
    gate = (static / "admin-gate-v1.js").read_text(encoding="utf-8")
    assert '"pk-admin-appearance"' in gate and 'input[name="pk-appearance"]' in gate


def test_admin_pages_load_the_menu_script_and_family_pages_do_not():
    """admin-menu-v1.js loads deferred on Admin pages only, apart from ui-v1.js."""
    script = '<script src="/static/stewardship/admin-menu-v1.js" defer></script>'
    assert script in render_to_string("stewardship/login.html", {})
    assert "admin-menu-v1.js" not in render_to_string(
        "stewardship/family-login.html", {}
    )
    static = Path(navigation.__file__).parent / "static" / "stewardship"
    assert "data-menu-tip" not in (static / "ui-v1.js").read_text(encoding="utf-8")
    assert "data-menu-tip" in (static / "admin-menu-v1.js").read_text(encoding="utf-8")


def test_the_menu_state_script_runs_right_after_the_sidebar():
    """admin-menu-state-v1.js loads without defer straight after the sidebar.

    It restores the menu's scroll position (#620) before the page content is
    parsed, so the menu does not visibly jump; in the head the menu would not
    exist yet, and deferred it would run after the page shows. The groups no
    longer collapse (#2662), so nothing remembers them.
    """
    html = _shell({"setup_pending": True, "setup_url": "/admin/setup"})
    assert html.rstrip().endswith(
        '</aside>\n<script src="/static/stewardship/admin-menu-state-v1.js"></script>'
    )
    static = Path(navigation.__file__).parent / "static" / "stewardship"
    state = (static / "admin-menu-state-v1.js").read_text(encoding="utf-8")
    assert "sessionStorage" in state and 'getElementById("sidebar")' in state
    for script in ("admin-menu-state-v1.js", "admin-menu-v1.js", "ui-v1.js"):
        text = (static / script).read_text(encoding="utf-8")
        assert "pk-admin-menu-group:" not in text and "data-admin-menu" not in text


@pytest.mark.parametrize("role", ROLES)
def test_a_trail_links_only_pages_the_viewer_may_open(role):
    """No breadcrumb links a menu page the viewer's menu does not offer (#457 L3).

    The menu applies each page's own capability, so a crumb for a menu page,
    or for a report root that only redirects to one, is linked only when the
    menu offers it. Every page is checked for each role, with an active
    campaign so that each role's whole menu is available.
    """
    campaign = CAMPAIGNS["active"]
    items = _menu(role, campaign, "production")
    offered = {item.name: item.url for item in items if item.url}
    for name in sorted(navigation.PAGES):
        arguments = {**_arguments(name), "campaign_id": campaign.pk}
        _, trail = navigation.build(_match(name, **arguments), items)
        chain = navigation._chain(name)
        for ancestor, crumb in zip(chain[:-1], trail[-len(chain) : -1], strict=True):
            gate = navigation.PAGES[ancestor].entry or ancestor
            if crumb["url"] and gate in navigation.MENU_NAMES:
                assert gate in offered, (role, name, ancestor)


def test_a_ministry_leaders_export_names_the_dashboard_without_a_link():
    """A Ministry leader may open their export, but not the Response dashboard."""
    campaign = CAMPAIGNS["active"]
    for role, linked in (("ministry_leader", False), ("staff", True)):
        items = _menu(role, campaign, "production")
        # Every export shares one page (NAV-12).
        match = _match("report_export", request_id=uuid4())
        _, trail = navigation.build(match, items)
        assert trail[-2]["label"] == navigation.PAGES["response_dashboard"].label
        assert (trail[-2]["url"] == reverse("admin:reports")) is linked


# A Ministry leader's name for Ministry requests (#2393; admin-portal spec,
# "Menu groups"): leaders have one stream, so it pairs with Review one at a
# time; Staff and Administrators keep the stream's name.
BULK = "Review in bulk"
REQUESTS = "Ministry requests"


@pytest.mark.parametrize(
    ("roles", "name"),
    [
        ({"ministry_leader"}, BULK),
        ({"staff"}, REQUESTS),
        # A Staff member who also leads a Ministry is Staff.
        ({"staff", "ministry_leader"}, REQUESTS),
        ({"administrator"}, REQUESTS),
        ({"administrator", "staff", "ministry_leader"}, REQUESTS),
    ],
)
def test_only_a_ministry_leader_knows_ministry_requests_as_review_in_bulk(roles, name):
    """The menu entry and ``page_label`` name the page by the viewer's role,
    and every other entry keeps its registry name; the order is unchanged."""
    from parishkit.stewardship.accounts.policy import Capability, Principal, allows

    actor = Principal(uuid4(), frozenset(roles), frozenset({9}))
    assert str(navigation.page_label("ministry_report", actor)) == name
    items = admin_context._navigation_items(
        actor,
        allows(actor, Capability.CONFIGURE),
        CAMPAIGNS["active"],
        SimpleNamespace(mode="production"),
        True,
    )
    labels = {item.name: str(item.label) for item in items}
    assert labels["ministry_report"] == name
    for entry, label in labels.items():
        if entry != "ministry_report":
            assert label == str(navigation.PAGES[entry].label), entry


def test_without_an_admin_principal_the_registry_name_stays():
    """An error page drawn before sign-in, or a Family, gets the usual name."""
    from parishkit.stewardship.accounts.policy import Principal

    family = Principal(uuid4(), frozenset(), family_id=uuid4())
    for principal in (None, family):
        assert navigation.viewer_labels(principal) == {}
        assert navigation.page_label("ministry_report", principal) == REQUESTS
    # Pages a leader has no other name for keep theirs.
    leader = _principal("ministry_leader")
    assert navigation.page_label("review_wizard", leader) == "Review one at a time"


@pytest.mark.parametrize(
    ("role", "name"), [("ministry_leader", BULK), ("staff", REQUESTS)]
)
def test_the_trail_and_return_to_name_ministry_requests_as_the_menu_does(role, name):
    """The page's last crumb, a Follow-up request's parent crumb and its
    "Return to" all use the viewer's menu name (navigation rule 4)."""
    items = _menu(role, CAMPAIGNS["active"], "production")
    _, trail = navigation.build(_match("ministry_report"), items)
    assert trail[-1] == {"label": name, "url": None}
    match = _match("ministry_followup_item", request_id=uuid4())
    _, trail = navigation.build(match, items)
    assert trail[-2] == {"label": name, "url": reverse("admin:ministry_report")}
    assert navigation.back(match, None, items) == trail[-2]
    # The menu's own entry, too.
    sections, _ = navigation.build(match, items)
    review = next(section for section in sections if section["key"] == "review")
    entry = next(item for item in review["items"] if item["name"] == "ministry_report")
    assert str(entry["label"]) == name and entry["current"] == "true"


@pytest.mark.parametrize(
    ("role", "name"), [("ministry_leader", BULK), ("staff", REQUESTS)]
)
def test_a_greyed_ministry_requests_is_named_as_the_menu_names_it(role, name):
    """Opened while the campaign has no Ministry module, the page's refusal
    names it as the viewer's menu does."""
    items = _menu(role, _campaign("active", modules=("financial",)), "production")
    greyed = navigation.greyed_entry("ministry_report", items)
    assert str(greyed.label) == name
    assert str(greyed.refusal().refusal.title) == f"{name} isn't available right now"


def test_open_counts_read_once_per_request_and_only_for_offered_entries(
    monkeypatch, settings
):
    """One statement for every count, none without a counted link (#585).

    Census changes' groups (#1590) are counted at the worklist's To review
    and Conflict stages, for Staff and Administrators alike (Administrator
    decision, 2026-10-18); nothing ready to update, published, ignored or
    superseded.
    """
    from parishkit.stewardship.accounts import admin_context
    from parishkit.stewardship.reports.ministry_followup import FollowupQuery

    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    statements = []
    # The Ministries the follow-up selection reports it read (#389 L3).
    selected = [9]
    # Census changes' groups: handling, entity kind, decision, execution and
    # rows. An automatic change and a By hand Family change no one reviewed
    # (both To review), a Conflict, an approved change Ready to update, and
    # stages the count leaves out.
    groups = [
        ["api", "member", "unreviewed", "pending", 2],
        ["manual", "family", "unreviewed", "pending", 1],
        ["api", "member", "approved", "conflict", 4],
        ["api", "member", "approved", "pending", 8],
        ["api", "member", "approved", "published", 5],
        ["manual", "member", "ignored", "pending", 6],
        ["api", "member", "approved", "superseded", 7],
    ]
    # Additional information's groups (follow-up needed, completed, ignored
    # by Staff, rows) and Limitations' (decision, in force, rows), #2101:
    # 3 and 4 To review, with stages the count leaves out.
    information = [[False, False, False, 3], [True, False, False, 5]]
    information += [[False, False, True, 1]]
    limitations = [[None, False, 3], ["accepted", True, 2], ["none", True, 1]]

    class Cursor:
        """Records each statement and answers both counts."""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, parameters):
            statements.append(parameters)

        def fetchone(self):
            return (
                json.dumps(information) if statements[-1]["information"] else None,
                2 if statements[-1]["ministry"] else None,
                selected if statements[-1]["ministry"] else None,
                json.dumps(groups) if statements[-1]["census"] else None,
                6 if statements[-1]["roster"] else None,
                [] if statements[-1]["roster"] else None,
                json.dumps(limitations) if statements[-1]["limitations"] else None,
                5 if statements[-1]["pledges"] else None,
                0,
            )

    monkeypatch.setattr(
        admin_context,
        "connection",
        SimpleNamespace(cursor=lambda: Cursor(), in_atomic_block=False),
    )
    active = _campaign("active")
    census = _campaign("active", modules=("ministry", "census"))
    draft = _campaign("draft")
    # Limitations (R39 finding 10) is counted for Administrators and Staff.
    queues = {"information_queue": 3, "ministry_report": 2, "limitations_report": 4}
    # Pledges (#2125) is counted where the campaign runs Financial
    # stewardship (not the census campaign below).
    pledges = {**queues, "pledges_to_enter": 5}
    cases = (
        # Both queues and the To enter by hand count (ENTRY_COUNT, which
        # replaced Roster changes to enter's, R39) for Staff: every Ministry.
        ("designated", active, {**pledges, "ministry_entry": 6}),
        # Staff without the Family pledges designation have no Pledges
        # entry, so its count is not read (#3018).
        ("staff", active, {**queues, "ministry_entry": 6}),
        # A draft has nothing to enter yet, so its roster count is not read.
        ("designated", draft, pledges),
        # With the census: Staff and an Administrator both count To review
        # and Conflict, never Ready to update.
        (
            "staff",
            census,
            {"census_changes": 7, **queues, "ministry_entry": 6},
        ),
        (
            "administrator",
            census,
            {"census_changes": 7, **queues, "ministry_entry": 6},
        ),
        # Without Ministries, Limitations is still counted (#3895).
        (
            "staff",
            _campaign("active", modules=("census",)),
            {
                "census_changes": 7,
                "information_queue": 3,
                "limitations_report": 4,
            },
        ),
        # A leader has no Census changes entry and never sees To enter by
        # hand, so neither count is read.
        ("ministry_leader", census, {"ministry_report": 2}),
        # A leader only has Ministry requests, scoped to their Ministry.
        ("ministry_leader", active, {"ministry_report": 2}),
        # Greyed out (no Ministry module) or absent: no count, no query.
        ("ministry_leader", _campaign("active", modules=("census",)), {}),
        ("staff", None, {}),
    )
    for role, campaign, expected in cases:
        statements.clear()
        actor = _principal(role)
        items = _menu(role, campaign, "production")
        request = SimpleNamespace()
        counts = admin_context._open_counts(request, actor, items, campaign)
        assert counts == expected, role
        assert len(statements) == (1 if expected else 0), role
        # The same read by stage is left for My review work's cards (#2101).
        stages = request._stewardship_open_stages
        if "census_changes" in expected:
            assert stages["census_changes"] == {
                "to_review": 3,
                "conflict": 4,
                "ready_to_update": 8,
                "updated": 5,
                "ignored": 6,
                "history": 7,
            }
        if "information_queue" in expected:
            assert stages["information_queue"] == {
                "to_review": 3,
                "to_handle": 5,
                "ignored": 1,
            }
            assert stages["limitations_report"] == {"to_review": 4, "to_handle": 2}
        # A second chrome render in the same request reuses the counts.
        assert admin_context._open_counts(request, actor, items, campaign) == counts
        assert len(statements) == (1 if expected else 0), role
        if expected:
            # SQL derives the scope from the viewer alone (#389 L3).
            assert "operational" not in statements[0]
            assert "scope" not in statements[0]
            assert statements[0]["campaign"] == campaign.pk
            # The count runs the follow-up page's own default filters, which
            # leave out Members no longer in ParishSoft (#1217).
            assert json.loads(statements[0]["filters"]) == (
                FollowupQuery().form_values()
                | {"assignee": "any", "presence": "current"}
            )
            assert statements[0]["viewer"] == actor.identity
            # The roster count runs Ministry requests' To enter by hand
            # selection only past go-live, for Administrators and Staff.
            assert statements[0]["roster"] is (
                role != "ministry_leader"
                and campaign.state != "draft"
                and "ministry" in campaign.active_configuration.values["modules"]
            )
            assert json.loads(statements[0]["roster_filters"]) == (
                FollowupQuery(state="resolved", history="all").form_values()
                | {"assignee": "any", "presence": "any"}
            )
            assert statements[0]["roster_outcomes"] == ["joined", "leave_confirmed"]
            # Limitations runs its page's selection with the page's defaults,
            # the Members left out where the page leaves them out (#3895).
            assert statements[0]["limitations"] is (role != "ministry_leader")
            # With Pledges in the menu, Limitations' count adds the Cannot
            # contribute answers at To review (R39 finding 11).
            assert statements[0]["pledges"] is any(
                item.name == "pledges_to_enter" and item.url for item in items
            )
            assert json.loads(statements[0]["limitation_filters"]) == {
                "search": "",
                "show": "any"
                if "ministry" in campaign.active_configuration.values["modules"]
                else "cannot_attend",
            }
    # With the site's ParishSoft update off, a person enters the approved change
    # (#3713), so the menu's own numbers stay and Staff's card counts it.
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = False
    request = SimpleNamespace()
    items = _menu("staff", census, "production")
    counts = admin_context._open_counts(request, _principal("staff"), items, census)
    assert counts["census_changes"] == 7
    placed = request._stewardship_open_stages["census_changes"]
    assert placed["to_enter_by_hand"] == 8 and "ready_to_update" not in placed
    # A count over a Ministry outside the leader's own scope is drift the
    # follow-up page refuses, so the menu shows no number either.
    selected[:] = [9, 77]
    role = "ministry_leader"
    counts = admin_context._open_counts(
        SimpleNamespace(), _principal(role), _menu(role, active, "production"), active
    )
    assert counts == {}


def test_open_counts_read_pledge_stages_once():
    """Pledges and Limitations share one costly pledge stage read (#2125)."""
    from parishkit.stewardship.accounts import admin_context

    assert admin_context.OPEN_COUNTS.count("stewardship_pledge_stages_v2(") == 1


def test_open_counts_are_plain_numbers_with_screen_reader_words():
    """A count shows after the name, read with the stages it adds up, "(To
    review: N)" (#2331); zero shows none (#585)."""
    campaign = _campaign("active")
    items = _menu("staff", campaign, "production")
    sections, _trail = navigation.build(None, items)
    counts = {"information_queue": 1234, "ministry_report": 0}
    admin_context.attach_counts(sections, counts)
    html = _shell({"home_url": "/admin/", "sections": sections})
    information = reverse("admin:information_queue")
    assert (
        f'<a href="{information}">Additional information '
        '<span class="nav-todo" aria-hidden="true"'
        ' title="To review: 1,234">1,234</span>'
        '<span class="visually-hidden">(To review: 1,234)</span></a>'
    ) in html
    assert html.count("nav-todo") == 1


def test_a_failed_open_counts_query_leaves_the_menu_without_numbers(monkeypatch):
    """A database error in the counts is logged and the menu shows no count.

    The counts only decorate the menu (#585), so an error in their statement
    (for example inside the follow-up selection) must not break the page:
    the chrome gets no numbers, the failure is logged at WARNING to the
    process log and System logs, and the empty result is kept for the
    request, so the failing statement is not retried within it.
    """
    from django.db import DatabaseError

    from parishkit.stewardship.accounts import admin_context
    from parishkit.stewardship.observability import Event

    class Cursor:
        """Fails the counts statement as the selection would."""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, parameters):
            raise DatabaseError("invalid input syntax for type bigint")

    calls = []
    monkeypatch.setattr(
        admin_context,
        "connection",
        SimpleNamespace(cursor=lambda: Cursor(), in_atomic_block=True),
    )
    # Inside a view's transaction the count takes a savepoint; no database
    # here, so it is a recorded no-op stand-in.
    savepoints = []

    def atomic():
        """Record the savepoint the count takes."""
        savepoints.append(True)
        return nullcontext()

    monkeypatch.setattr(admin_context, "transaction", SimpleNamespace(atomic=atomic))
    monkeypatch.setattr(
        admin_context,
        "emit_failure",
        lambda error, **details: calls.append(("emit", details)),
    )
    campaign = _campaign("active")
    items = _menu("staff", campaign, "production")
    request = SimpleNamespace()
    actor = _principal("staff")
    assert admin_context._open_counts(request, actor, items, campaign) == {}
    assert admin_context._open_counts(request, actor, items, campaign) == {}
    (emit,) = calls
    # Only the count's own savepoint: the failure is a process-log line.
    assert savepoints == [True]
    assert emit[1]["event"] is Event.REPORT_SHAPING_FAILED
    assert emit[1]["level"] == logging.WARNING


SETTINGS_TEMPLATE = (
    Path(navigation.__file__).parent / "templates/stewardship/campaign-settings.html"
)


def test_campaign_settings_body_links_no_menu_entry():
    """Campaign settings' body never repeats a menu entry as a link (#1118).

    The menu is how the Administrator moves between pages; the body links
    only pages the menu does not offer, such as Content history, its child.
    """
    source = SETTINGS_TEMPLATE.read_text()
    linked = set(re.findall(r"""\{% url ['"]admin:(\w+)['"]""", source))
    assert linked, "the template's links were not found"
    assert not linked & navigation.MENU_NAMES
    assert "content_history" in linked
    assert "linked above" not in source


@pytest.mark.parametrize(
    "name,campaign,mode",
    [
        # Each page Campaign settings' body used to link, in a state where the
        # body showed that link: the menu now offers it there instead.
        ("content_catalog", "draft", "testing"),
        ("content_catalog", "active", "production"),
        ("schedule_settings", "draft", "testing"),
        ("schedule_settings", "closed", "production"),
        ("share_settings", "draft", "testing"),
        ("go_live", "draft", "testing"),
        ("production_progress", "active", "production"),
        ("production_progress", "scheduled", "production"),
    ],
)
def test_pages_campaign_settings_no_longer_links_stay_in_the_menu(name, campaign, mode):
    """Each removed body link's page is an available menu entry where it was."""
    urls = {
        item.name: item.url
        for item in _menu("administrator", CAMPAIGNS[campaign], mode)
    }
    assert urls[name] == reverse(f"admin:{name}")
