"""Emails, charts and files drawn in a palette other than teal (#3012).

Everything is drawn in teal unless another palette is lent: each test here
draws one thing in another and looks for a colour of teal's. The rest is the
choice: the setting, who lends it, and the sheets a page loads.
``test_design_tokens.py`` and ``test_stewardship_accent.py`` check the values.
"""

import io
import json
import re
import zipfile
import zlib
from contextlib import nullcontext
from contextvars import Context
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.contrib.staticfiles import finders
from django.db import OperationalError
from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.config import ConfigError
from parishkit.stewardship import (
    family_delivery_process,
    family_delivery_worker,
    readiness_delivery_process,
    readiness_delivery_worker,
    update_notice,
)
from parishkit.stewardship.accounts import branding_context, ministry_leader_exports
from parishkit.stewardship.accounts.parish_views import ParishForm
from parishkit.stewardship.accounts.setup_forms import SetupParishForm
from parishkit.stewardship.archive.workbook import BAND_EDGES
from parishkit.stewardship.audit import log_reads
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery_worker import decode_session_request
from parishkit.stewardship.jobs import broker as broker_module
from parishkit.stewardship.jobs.broker import HINT_TASK
from parishkit.stewardship.mail_layout import email_document, palette_field
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.reports import (
    census_changes,
    chart_rendering,
    limitations,
    pledge_review_views,
    renewals,
)
from parishkit.stewardship.reports.charts import render_participation
from parishkit.stewardship.reports.comparison_charts import (
    day_charts,
    distribution_chart,
    final_charts,
)
from parishkit.stewardship.reports.comparison_documents import render_comparison
from parishkit.stewardship.reports.digest_comparison import (
    render_images,
    section,
    section_html,
)
from parishkit.stewardship.reports.directory_rendering import render_directory
from parishkit.stewardship.reports.information_rendering import render_information
from parishkit.stewardship.reports.report_blocks.compiler import compile_report
from parishkit.stewardship.reports.spreadsheets import participation_xlsx
from parishkit.stewardship.reports.timeline_pdf import render_timeline
from parishkit.stewardship.reports.weekly_digest import WEEKLY_BLOCKS
from parishkit.stewardship.web import design_tokens
from parishkit.stewardship.web.buttons import email_button, email_button_styles
from parishkit.stewardship.web.design_tokens import (
    CHART_COLORS,
    COLORS,
    PALETTES,
    TEAL,
    current_palette,
    palette_for,
    repaint,
    using_palette,
)
from parishkit.stewardship.web.report_markup import layout_attribute, styles
from parishkit.stewardship.web.security import login_denial
from parishkit.stewardship.web.weekly_digest_content import validate_weekly_body

from .comparison_samples import comparison
from .configuration_factory import configuration_document, configuration_version
from .digest_samples import document as daily
from .participation_samples import document as participation
from .test_broker import broker
from .test_comparison_exports import document as comparison_file
from .test_directory_rendering import document as directory
from .test_directory_rendering import item as family
from .test_family_delivery import SETTINGS as MAIL_SETTINGS
from .test_family_delivery import sample as family_mail
from .test_information_rendering import document as information
from .test_leader_emails import facts, render_leader_email
from .test_limitations_report import result as limitations_result
from .test_participation_rendering import summary
from .test_readiness_delivery import SETTINGS as SAMPLE_SETTINGS
from .test_readiness_delivery import sample as readiness_sample
from .test_timeline_pdf import document as timeline
from .test_weekly_digest_content import document as weekly

BROWN = PALETTES["brown"]
OTHERS = [palette for palette in PALETTES.values() if palette is not TEAL]
HEX = re.compile(r"#[0-9a-f]{6}\b")
ORIGIN = "https://campaign.example.org"
CTA = (
    '<p><strong><a href="https://example.org/f" rel="noopener noreferrer">Go</a>'
    '</strong></p><p><a href="https://example.org/">More</a></p>'
)


def teal_only(palette):
    """The light values of teal's that ``palette`` replaces and draws nowhere."""
    replaced = {TEAL.light[n] for n in TEAL.light if TEAL.light[n] != palette.light[n]}
    return replaced - set(palette.light.values())


def assert_drawn_in(palette, found, *names):
    """``found`` colours hold the palette's ``names`` and nothing of teal's."""
    assert found & teal_only(palette) == set()
    assert {palette.light[name] for name in names} <= found


def test_the_palettes_are_offered_in_the_decided_order():
    """Administrator decision of 2026-12-25; teal, the default, is today's."""
    assert [(palette.code, palette.name) for palette in PALETTES.values()] == [
        ("teal", "Teal"),
        ("blue", "Deep blue"),
        ("burgundy", "Burgundy"),
        ("green", "Forest green"),
        ("purple", "Purple"),
        ("brown", "Bronze brown"),
    ]
    assert {
        name: TEAL.light[name] for name in (*COLORS, *CHART_COLORS)
    } == COLORS | CHART_COLORS
    assert palette_for("brown") is BROWN
    # None chosen, or a code from a version that knew more of them.
    assert palette_for(None) is palette_for("") is palette_for("pink") is TEAL


@pytest.mark.parametrize("palette", OTHERS, ids=lambda palette: palette.code)
def test_a_palette_sets_only_its_own_tokens(palette):
    """The neutrals, the status colours, the gold and the chart colours that
    tell data apart are the same in all six; a link is the accent (teal's
    stay blue); only Bronze brown has a "last year" line of its own."""
    assert palette.light.keys() == palette.dark.keys() == TEAL.light.keys()
    own = {f"chart-band-{band}" for band in range(1, 9)} | {
        *("accent", "accent-strong", "accent-soft", "accent-line"),
        *("selection", "link", "placeholder-bg"),
    }
    own |= {"chart-last-year"} if palette is BROWN else set()
    assert {n for n in TEAL.light if TEAL.light[n] != palette.light[n]} == own
    assert {n for n in TEAL.dark if TEAL.dark[n] != palette.dark[n]} == (
        own | {"accent-on"}
    )
    for colors in (palette.light, palette.dark):
        assert colors["link"] == colors["accent"] == colors["chart-band-7"]


# ---------------------------------------------------------------- emails


def test_an_email_is_drawn_in_the_palette():
    """Family mail's button and links, inline and in the <style> block."""
    with using_palette("brown"):
        html = email_document(CTA, family=True)
        assert email_button("Go", "https://example.org/f") in html
    assert_drawn_in(BROWN, set(HEX.findall(html)), "accent", "link")
    assert f".pk-body a{{color:{BROWN.light['link']};" in html
    # The palette changes the colours and nothing else.
    in_teal = email_document(CTA, family=True)
    assert HEX.sub("#", html) == HEX.sub("#", in_teal)


@pytest.mark.parametrize("palette", PALETTES.values(), ids=PALETTES)
def test_a_report_email_compiled_in_any_palette_is_accepted(palette):
    """The boundary knows no current palette, so a report compiled before the
    parish changed it is still sent or retried. Then its email, drawn in the
    new palette, leaves the compiled links and button as they are."""
    with using_palette(palette.code):
        report = compile_report(
            weekly(),
            WEEKLY_BLOCKS,
            public_origin=ORIGIN,
            copy_path=weekly().report_path,
        )
        _, leader, text, _ = render_leader_email(facts(), "ann@example.org")
    validate_weekly_body(report.html, report.text)
    validate_weekly_body(leader, text)
    for html in (report.html, leader):
        found = set(HEX.findall(html))
        if palette is TEAL:
            assert {TEAL.light["accent"], TEAL.light["link"]} <= found
        else:
            assert_drawn_in(palette, found, "accent", "link")
    with using_palette("brown"):
        sent = email_document(report.html, family=False)
    assert styles(palette)["link"] in sent
    assert email_button_styles("primary", palette)[1] in sent


def test_a_daily_report_and_its_comparison_are_drawn_in_the_palette(monkeypatch):
    """What only a report with facts has: the opening line's link, the
    dashboard button, and the comparison section with its images."""
    drawn = []
    monkeypatch.setattr(
        chart_rendering,
        "render_digest_chart",
        lambda spec, *, what, chart: drawn.append(spec) or b"png",
    )
    with using_palette("brown"):
        report = compile_report(
            replace(daily(), comparison=section(comparison())),
            ("campaign_totals", "compared_with_past_campaigns"),
            public_origin=ORIGIN,
        )
    assert len(drawn) == 2
    assert_drawn_in(BROWN, set(HEX.findall(report.html)), "accent", "link")
    assert_drawn_in(BROWN, set(HEX.findall(json.dumps(drawn))), "accent")


def test_the_report_boundary_admits_no_other_colour():
    """Only each palette's own button and link, whole: no other token's
    colour in their place, not even another of the palette's."""
    for palette in PALETTES.values():
        background, cell, link = email_button_styles("primary", palette)
        text_link = styles(palette)["link"]
        assert layout_attribute("td", "bgcolor", background) == background
        for style in (cell, link, text_link):
            assert layout_attribute("a", "style", style) == style
        for name in ("accent-strong", "accent-soft", "gold"):
            other = palette.light[name]
            assert layout_attribute("td", "bgcolor", other) is None
            for style in (cell, text_link):
                changed = HEX.sub(other, style)
                assert layout_attribute("a", "style", changed) is None
        # The secondary button is no report's, in any palette.
        secondary = email_button_styles("secondary", palette)[1]
        assert layout_attribute("td", "style", secondary) is None


# ---------------------------------------------------------------- charts


def test_a_chart_is_repainted_in_the_palette():
    """Every colour of the comparison's charts, and nothing but colours."""
    built = comparison()
    charts = [
        *day_charts(built),
        *final_charts(built),
        distribution_chart(built.current, BAND_EDGES),
    ]
    specs = json.dumps([chart.spec for chart in charts])
    painted = json.dumps(repaint([chart.spec for chart in charts], BROWN))
    bands = (f"chart-band-{band}" for band in range(1, 9))
    found = set(HEX.findall(painted))
    assert_drawn_in(BROWN, found, "accent", "chart-last-year", "control-border", *bands)
    assert BROWN.light["gold"] not in found
    assert HEX.sub("#", painted) == HEX.sub("#", specs)
    # The specification itself is untouched, and teal's is its own.
    assert json.dumps([chart.spec for chart in charts]) == specs
    assert repaint(charts[0].spec, TEAL) is charts[0].spec


def test_repaint_reads_a_colour_however_it_is_written():
    """Upper case and three digits, as chart-v1.js does; no other text."""
    spec = {"a": ["#115E56", "#fff"], "b": "Band #115e56", "c": 7, "d": None}
    assert repaint(spec, BROWN) == spec | {"a": [BROWN.light["accent"], "#fff"]}


def test_an_emails_chart_and_section_are_drawn_in_the_palette(monkeypatch):
    """The section keeps the specification in teal's values, the names a
    saved copy's page draws by; the email's image is in the palette."""
    drawn = []
    monkeypatch.setattr(
        chart_rendering,
        "render_digest_chart",
        lambda spec, *, what, chart: drawn.append(spec) or b"png",
    )
    document = section(comparison())
    kept = json.dumps(document)
    with using_palette("brown"):
        render_images(document)
        html = section_html(document, "https://example.org/")
    assert len(drawn) == 2 and json.dumps(document) == kept
    found = set(HEX.findall(json.dumps(drawn)))
    assert_drawn_in(BROWN, found, "accent", "chart-last-year")
    assert_drawn_in(BROWN, set(HEX.findall(html)), "link")


# ----------------------------------------------------------------- files

NAMES = {
    "parish": "Sample Parish",
    "campaign": "Sample campaign",
    "as_of": datetime(2054, 10, 20, 14, 5, tzinfo=UTC),
}
ZONE = ZoneInfo("America/New_York")
EMPTY = {"rows": []}


def written(render, *arguments, **options):
    """The file a renderer writes to a stream."""
    output = io.BytesIO()
    render(*arguments, output, **options)
    return output.getvalue()


def shaped():
    """The Limitations report's rows."""
    return limitations.shape_result(limitations_result())


# Every download with a look, each drawn in the current palette.
PDFS = {
    "participation": lambda: written(
        render_participation, replace(participation(), summary=summary()), format="pdf"
    ),
    "comparison": lambda: written(render_comparison, comparison_file(), format="pdf"),
    "timeline": lambda: written(render_timeline, timeline(), format="pdf"),
    "directory": lambda: written(render_directory, directory([family()]), format="pdf"),
    "addresses": lambda: written(
        render_directory, directory([family()], postal=True), format="pdf"
    ),
    "information": lambda: written(render_information, information(), format="pdf"),
    "limitations": lambda: limitations.limitations_pdf(shaped(), ZONE, **NAMES),
    "census": lambda: census_changes.census_pdf(EMPTY, ZONE, **NAMES),
    "pledges": lambda: pledge_review_views.pledges_pdf([], ZONE, **NAMES),
    "renewals": lambda: renewals.renewals_pdf(
        [], ZONE, **NAMES, filters="Every status."
    ),
}
WORKBOOKS = {
    "participation": lambda: written(
        participation_xlsx, replace(participation(), summary=summary())
    ),
    "comparison": lambda: written(render_comparison, comparison_file(), format="xlsx"),
    "timeline": lambda: written(render_timeline, timeline(), format="xlsx"),
    "directory": lambda: written(
        render_directory, directory([family()]), format="xlsx"
    ),
    "information": lambda: written(render_information, information(), format="xlsx"),
    "limitations": lambda: limitations.limitations_xlsx(shaped(), ZONE, **NAMES),
    "census": lambda: census_changes.census_xlsx(EMPTY, ZONE, **NAMES),
    "pledges": lambda: pledge_review_views.pledges_xlsx([], ZONE, **NAMES),
    "renewals": lambda: renewals.renewals_xlsx(
        [], ZONE, **NAMES, filters="Every status."
    ),
    "leaders": lambda: ministry_leader_exports.export_body(
        "leaders", [], "xlsx", ZONE, **NAMES
    ),
    "logs": lambda: log_reads.export_body([], "xlsx", ZONE, as_of=NAMES["as_of"]),
}


def pdf_colours(data):
    """Every fill and line colour a PDF's pages set, as six-digit hex."""
    found = set()
    for stream in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        try:
            text = zlib.decompress(stream)
        except zlib.error:
            continue
        for match in re.findall(rb"([\d.]+) ([\d.]+) ([\d.]+) (?:rg|RG)\b", text):
            found.add(
                "#" + "".join(f"{round(float(part) * 255):02x}" for part in match)
            )
    return found


def workbook_colours(data):
    """Every colour of a workbook's styles, as six-digit hex."""
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        sheet = book.read("xl/styles.xml").decode()
    return {f"#{hex6.lower()}" for hex6 in re.findall(r'rgb="00(\w{6})"', sheet)}


@pytest.mark.parametrize("name", PDFS)
def test_every_pdf_is_drawn_in_its_palette(name):
    """The frame and the body; the gold mark stays gold in Bronze brown."""
    with using_palette("brown"):
        found = pdf_colours(PDFS[name]())
    assert_drawn_in(BROWN, found, "accent", "accent-strong")
    if name in {"timeline", "directory"}:
        assert BROWN.light["gold"] in found
    if name == "comparison":
        assert BROWN.light["chart-last-year"] in found


@pytest.mark.parametrize("name", WORKBOOKS)
def test_every_workbook_is_drawn_in_its_palette(name):
    """The header, its rule and the detail labels."""
    with using_palette("brown"):
        found = workbook_colours(WORKBOOKS[name]())
    assert_drawn_in(BROWN, found, "accent", "accent-strong", "accent-soft")


# --------------------------------------------------------------- lending


def request_with(work, monkeypatch, code):
    """Do ``work`` in a request whose parish has the palette ``code``."""
    monkeypatch.setattr(branding_context, "request_palette", lambda request: code)
    branding_context.DateFormatMiddleware(lambda _: work())(RequestFactory().get("/"))


def task_with(work, monkeypatch, code):
    """Do ``work`` in a worker task whose parish has the palette ``code``."""
    monkeypatch.setattr(branding_context, "active_palette", lambda: code)
    monkeypatch.setattr(broker_module, "consume_hint", lambda *a, **k: work())
    broker(ServiceRole.WORKER).app.tasks[HINT_TASK].run(str(uuid4()))


@pytest.mark.parametrize("lend", [request_with, task_with])
def test_a_lent_palette_reaches_everything_and_is_gone_afterwards(monkeypatch, lend):
    """An email, a chart, a PDF and a workbook, drawn in a request and in a
    task; afterwards, and after a failure too, everything is teal again."""
    specs, found = [], {}
    monkeypatch.setattr(
        chart_rendering,
        "render_digest_chart",
        lambda spec, *, what, chart: specs.append(spec) or b"png",
    )
    document = section(comparison())

    def draw():
        specs.clear()
        found["email"] = set(HEX.findall(email_document(CTA, family=True)))
        render_images(document)
        found["chart"] = set(HEX.findall(json.dumps(specs)))
        found["pdf"] = pdf_colours(PDFS["renewals"]())
        found["workbook"] = workbook_colours(WORKBOOKS["renewals"]())

    def fail():
        found["palette"] = current_palette()
        raise ValueError("Synthetic failure.")

    lend(draw, monkeypatch, "brown")
    for colours in found.values():
        assert_drawn_in(BROWN, colours, "accent")
    assert current_palette() is TEAL
    # A task's failure is logged and kept in; a request's goes on.
    with pytest.raises(ValueError) if lend is request_with else nullcontext():
        lend(fail, monkeypatch, "brown")
    assert found.pop("palette") is BROWN and current_palette() is TEAL
    monkeypatch.undo()
    draw_teal = set(HEX.findall(email_document(CTA, family=True)))
    assert TEAL.light["accent"] in draw_teal


def in_helper(decode, raw, position):
    """The colours of the email a mail helper draws from its request: a new
    process, so nothing lent here is known there (an empty context)."""

    def draw():
        message = decode(raw)[position].message()
        return set(HEX.findall(message.get_body(("html",)).get_content()))

    return Context().run(draw)


@pytest.mark.parametrize("code", ["teal", "brown"])
def test_a_mail_helpers_request_names_the_palette(monkeypatch, code):
    """The helper draws the email, in a process of its own: one message, one
    of a session's, and a readiness sample. Teal adds nothing to a request."""
    sent = {}

    def private(payload, *, helper, **_):
        sent[helper] = payload
        return DeliveryOutcome.UNKNOWN

    def exchange(header, request, *_):
        sent["session"] = request
        return DeliveryOutcome.UNKNOWN

    for module in (family_delivery_process, readiness_delivery_process):
        monkeypatch.setattr(module, "_submit_private", private)
    session = family_delivery_process.FamilyMailSession(spawn=object)
    for name, stub in (("_exchange", exchange), ("_start_reaper", lambda: None)):
        monkeypatch.setattr(session, name, stub)
    monkeypatch.setattr(session, "_retire", lambda reason: None)
    options = {"seconds": 5, "check": lambda: None}
    with using_palette(code):
        for chosen in (None, session):
            family_delivery_process.submit_family(
                b"key", MAIL_SETTINGS, family_mail(), session=chosen, **options
            )
        readiness_delivery_process.submit_sample(
            b"key", SAMPLE_SETTINGS, readiness_sample(), **options
        )
    session.process = None  # The stand-in needs no closing.
    session_mail = partial(decode_session_request, settings=MAIL_SETTINGS)
    link = PALETTES[code].light["link"]
    for helper, decode, position in (
        ("family_delivery_worker", family_delivery_worker.decode_request, 2),
        ("session", session_mail, 1),
        ("readiness_delivery_worker", readiness_delivery_worker.decode_request, 2),
    ):
        request = json.loads(sent[helper])
        assert request.get("palette", "teal") == code
        assert ("palette" in request) == (code != "teal")
        assert link in in_helper(decode, sent[helper], position)
        for unknown in ("pink", 7, None, []):
            changed = json.dumps(request | {"palette": unknown}).encode()
            with pytest.raises(ValueError):
                in_helper(decode, changed, position)


# ---------------------------------------------------------- the choice


def request_of(palette):
    """A request whose verified configuration's parish has ``palette``."""
    request = RequestFactory().get("/")
    request._stewardship_display_configuration = SimpleNamespace(
        restore_review_required=False,
        active_configuration=SimpleNamespace(
            parish=SimpleNamespace(configuration=SimpleNamespace(palette=palette))
        ),
    )
    return request


@pytest.fixture
def configured(monkeypatch):
    """The portal is set up; what reads its configuration is counted."""
    service = Mock()
    service.configured.return_value = True
    monkeypatch.setattr(branding_context, "runtime", lambda: service)
    read = Mock(side_effect=OperationalError("synthetic outage"))
    monkeypatch.setattr(branding_context, "coherent_configuration", read)
    return read


def lent_in(request):
    """The palette code current while ``request`` is answered."""
    seen = []
    branding_context.DateFormatMiddleware(
        lambda _: seen.append(current_palette().code)
    )(request)
    return seen[0]


def test_a_request_has_its_parishs_palette(configured):
    """None chosen is teal, and so is a restore review or an outage, which
    is asked about once however often the page asks."""
    assert lent_in(request_of("brown")) == "brown"
    assert lent_in(request_of(None)) == "teal"
    held = request_of("brown")
    held._stewardship_display_configuration.restore_review_required = True
    assert lent_in(held) == "teal"
    assert configured.call_count == 0
    outage = RequestFactory().get("/")
    assert lent_in(outage) == "teal"
    assert branding_context.parish_branding(outage) == {}
    assert configured.call_count == 1
    # A configuration a view verified and lends later is used all the same.
    outage._stewardship_display_configuration = request_of(
        "brown"
    )._stewardship_display_configuration
    assert lent_in(outage) == "brown"


@pytest.mark.parametrize("code", PALETTES)
@pytest.mark.parametrize("base", ["admin-page", "family-base"])
def test_a_page_loads_its_palettes_sheets(base, code):
    """Both bases, drawn without the request: one accent sheet. A page with
    charts loads the palette's other sheet right after the charts' own; teal
    has none."""
    other = "" if code == "teal" else f"stewardship/palettes/charts-editor-{code}.css"
    accent = (
        "stewardship/stewardship-accent.css"
        if code == "teal"
        else f"stewardship/palettes/accent-{code}.css"
    )
    with using_palette(code):
        page = render_to_string(f"stewardship/{base}.html", {})
        charts = render_to_string("stewardship/components/chart-scripts.html")
    sheets = re.findall(r'href="/static/(\S*(?:accent|palettes)\S*\.css)"', page)
    assert sheets == [accent] and finders.find(accent)
    links = re.findall(r'<link rel="stylesheet" href="/static/([^"]+)">', charts)
    assert links == ["stewardship/chart-v1.css", *filter(None, [other])]
    assert not other or finders.find(other)


def test_an_outages_refusal_reads_nothing():
    """A 503, and a Family's 429 (a throttled personal link's too), is drawn
    in teal without asking for the palette; any other refusal has the
    parish's."""
    asked = []
    token = design_tokens.use_palette(lambda: asked.append(1) or "brown")
    try:
        for admin in (True, False):
            page = login_denial(admin=admin, status=503, kind="unavailable")
            assert b"stewardship-accent.css" in page.content
        link = {"kind": "busy_link", "link_address": "/access/synthetic"}
        named = [{"kind": kind} for kind in ("unavailable", "wrong_codes", "code")]
        for kind in (link, *named):
            page = login_denial(status=429, **kind)
            assert b"stewardship-accent.css" in page.content
        assert asked == []
        page = login_denial(kind="code")
        assert b"palettes/accent-brown.css" in page.content
    finally:
        design_tokens.reset_palette(token)


def test_a_mail_task_reads_the_palette_before_its_work(monkeypatch):
    """The mail helper's request is built once a send is recorded, where
    nothing may be read, so the read comes first, and one that fails ends the
    task before it began. Another worker reads it only if it draws."""
    order = []

    def read():
        order.append("read")
        return "brown"

    def work(*_, **__):
        order.append("work")
        order.append(palette_field())

    monkeypatch.setattr(branding_context, "active_palette", read)
    monkeypatch.setattr(broker_module, "consume_hint", work)
    broker(ServiceRole.MAIL_DISPATCH).app.tasks[HINT_TASK].run(str(uuid4()))
    assert order == ["read", "work", {"palette": "brown"}]
    order.clear()
    broker(ServiceRole.WORKER).app.tasks[HINT_TASK].run(str(uuid4()))
    assert order == ["work", "read", {"palette": "brown"}]
    order.clear()
    monkeypatch.setattr(
        branding_context, "active_palette", Mock(side_effect=OperationalError("gone"))
    )
    broker(ServiceRole.MAIL_DISPATCH).app.tasks[HINT_TASK].run(str(uuid4()))
    assert order == []


def test_the_failed_updates_notice_is_sent_in_the_palette(monkeypatch):
    """Its command has no request and no task, so it lends the palette."""
    telling = update_notice.Telling(None, SimpleNamespace(run=uuid4()))
    seen = []

    def begin():
        telling.palette = "purple"
        return None, []

    monkeypatch.setattr(telling, "_begin", begin)
    monkeypatch.setattr(telling, "_send", lambda _: seen.append(current_palette().code))
    telling.run()
    assert seen == ["purple"] and current_palette() is TEAL


@pytest.mark.parametrize("value", PALETTES)
def test_the_configuration_accepts_each_palette(value):
    """The key is optional; when present it names a known palette."""
    document = configuration_document()
    document["sections"]["parish"][0]["values"]["palette"] = value
    configuration_version(document)


@pytest.mark.parametrize("value", [None, "", "Teal", "pink", 7, ["teal"]])
def test_the_configuration_refuses_any_other_palette(value):
    """An unset palette is spelled by omitting the key."""
    document = configuration_document()
    document["sections"]["parish"][0]["values"]["palette"] = value
    with pytest.raises(ConfigError):
        configuration_version(document)


PROFILE = {
    "name": "Sample Parish",
    "website": "https://parish.example.org/",
    "timezone": "America/New_York",
    "phone": "+12125551234",
    "base_digest": "a" * 64,
}


def test_parish_settings_offers_the_palettes_with_their_previews():
    """By name, in order, the saved one chosen; a post without the field (an
    older page's) keeps teal. The setup wizard has no such choice."""
    form = ParishForm(initial=PROFILE | {"palette": "green"})
    html = str(form["palette"].as_field_group())
    assert re.findall(r'<span class="palette-name">([^<]+)</span>', html) == [
        palette.name for palette in PALETTES.values()
    ]
    assert re.findall(r'data-palette="(\w+)"', html) == list(PALETTES)
    assert re.findall(r'value="(\w+)"[^>]* checked', html) == ["green"]
    # The preview is for the eye: the name alone names the choice.
    assert html.count('aria-hidden="true"') == len(PALETTES)
    form = ParishForm(PROFILE)
    assert form.is_valid() and form.cleaned_data["palette"] == "teal"
    assert not ParishForm(PROFILE | {"palette": "pink"}).is_valid()
    assert "palette" not in SetupParishForm.base_fields


# ----------------------------------------------------------- the guard

TEMPLATES = Path(branding_context.__file__).parent / "templates/stewardship"
COMMENT = re.compile(r"{%\s*comment.*?{%\s*endcomment\s*%}|{#.*?#}", re.S)
# What holds teal's own values and needs the palette's after it.
IN_TEAL = re.compile(r"(?:chart|content-editor)-v1\.css' %}\">(.{0,19})", re.S)


def palette_problems(text):
    """How a template would draw a page in teal whatever the parish chose."""
    text = COMMENT.sub("", text)
    problems = re.findall(r"stewardship-accent\.css|palettes/(?!previews)\S*", text)
    problems += [
        after for after in IN_TEAL.findall(text) if after != "{% palette_sheet %}"
    ]
    return problems


def test_no_page_is_left_in_teal():
    """Every page's accent comes from ``accent_sheet``, which both bases link,
    and each sheet with teal's chart or editor colours is followed by
    ``palette_sheet``. Only ``base.html`` (``ui-v1.css``) is teal always: the
    pages outside both portals, shown before a parish may be."""
    texts = {
        str(path.relative_to(TEMPLATES)): path.read_text(encoding="utf-8")
        for path in TEMPLATES.rglob("*.html")
    }
    assert {
        name: found for name, text in texts.items() if (found := palette_problems(text))
    } == {}
    assert {name for name, text in texts.items() if "{% accent_sheet %}" in text} == {
        "admin-page.html",
        "family-base.html",
    }
    assert {name for name, text in texts.items() if "ui-v1.css' %}" in text} == {
        "base.html"
    }
    assert (
        sum(len(IN_TEAL.findall(COMMENT.sub("", text))) for text in texts.values()) == 4
    )


@pytest.mark.parametrize(
    "text",
    [
        "<link href=\"{% static 'stewardship/stewardship-accent.css' %}\">",
        "<link href=\"{% static 'stewardship/palettes/accent-blue.css' %}\">",
        "<link href=\"{% static 'stewardship/chart-v1.css' %}\">\n<script>",
        "<link href=\"{% static 'stewardship/content-editor-v1.css' %}\">",
    ],
)
def test_the_guard_finds_a_page_left_in_teal(text):
    """Mutation check of ``palette_problems``."""
    assert palette_problems(text)
