"""A report email's source, capture and subject (report-emails spec, #1786).

A ``ReportDocument`` is drawn by the one compiler. Built from the same data
as a Daily or Weekly digest, it compiles to the digest's bytes, except the
Weekly's documented scope change ("N open requests", no corrections),
which is the conversion's gate (spec, "Gating tests") checked early. It
also draws what only a report email can: the opening line without a fact
block, a report as of when it is made, and each block's empty statement.
"""

import base64
import json
import re
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from parishkit.stewardship.digest_delivery import DigestDeliveryMail
from parishkit.stewardship.jobs.digest_content import identified_subject
from parishkit.stewardship.jobs.report_dispatch import _images, delivery_mail
from parishkit.stewardship.reports.daily_digest import (
    DAILY_BLOCKS,
    render_daily_digest,
)
from parishkit.stewardship.reports.digest_comparison import withheld
from parishkit.stewardship.reports.report_blocks.campaign_totals import (
    families_counted,
)
from parishkit.stewardship.reports.report_blocks.compared_with_past_campaigns import (
    FAMILIES_COUNTED as COMPARISON_COUNTED,
)
from parishkit.stewardship.reports.report_blocks.compiler import (
    capture_report,
    compile_report,
    has_content,
)
from parishkit.stewardship.reports.report_blocks.markup import plain, style
from parishkit.stewardship.reports.report_document import (
    PREVIOUS_DAY_END,
    SEND_TIME,
    OpenRequest,
    ReportDocument,
    report_subject,
    send_path,
)
from parishkit.stewardship.reports.report_email_capture import compile_report_email
from parishkit.stewardship.reports.report_email_fanout import recipient_render
from parishkit.stewardship.reports.weekly_digest import (
    WEEKLY_BLOCKS,
    render_weekly_digest,
)
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.digest_content import (
    CHART_ID,
    COMPARISON_CHART_IDS,
    FUNNEL_CHART_IDS,
    validate_digest_body,
)
from parishkit.stewardship.weekly_delivery import WeeklyDeliveryMail

from .digest_samples import document as daily_document
from .digest_samples import funnel_metrics
from .test_digest_comparison import png
from .test_report_blocks import (  # noqa: F401
    ORIGIN,
    recovery,
    renderer,
    with_comparison,
)
from .test_weekly_digest_content import INSTANT
from .test_weekly_digest_content import document as weekly_document

SEND = UUID(int=77)
CAMPAIGN = "Annual campaign"
PARISH = "Example Parish"


def from_daily(daily, **changes):
    """A report as of the end of the previous day, from a Daily's data."""
    last = daily.covered_dates[-1]
    zone = daily.participation.campaign_timezone
    end = datetime.combine(last + timedelta(days=1), time.min, ZoneInfo(zone))
    values = dict(
        send_id=SEND,
        name="Daily report",
        as_of=PREVIOUS_DAY_END,
        as_of_at=end,
        campaign_timezone=zone,
        mode=daily.mode or "production",
        covered_dates=daily.covered_dates,
        participation=daily.participation,
        funnel=daily.funnel,
        comparison=daily.comparison,
        recovery=len(daily.covered_dates) > 1,
        date_format=daily.date_format,
    )
    return ReportDocument(**(values | changes))


def from_weekly(weekly, **changes):
    """A report as of when it is made, from a Weekly's requests."""
    values = dict(
        send_id=SEND,
        name="Weekly report",
        as_of=SEND_TIME,
        as_of_at=weekly.observed_at,
        campaign_timezone=weekly.campaign_timezone,
        mode=weekly.mode or "production",
        funnel=weekly.funnel,
        # A report email's rows carry their stage (#2331): these are To
        # review, as a Weekly's actionable requests were.
        information=tuple(
            OpenRequest(
                row.item_id,
                row.family_duid,
                row.family_name,
                row.submitted_at,
                row.text,
            )
            for row in weekly.information
        ),
        manual=weekly.manual,
        date_format=weekly.date_format,
    )
    return ReportDocument(**(values | changes))


DAILY_CASES = {
    "single day": lambda: replace(
        daily_document(), funnel=funnel_metrics(), mode="production"
    ),
    "testing": lambda: replace(daily_document(), mode="testing"),
    "recovery range": lambda: replace(recovery(), mode="production"),
    "comparison": with_comparison,
    "pinned date format": lambda: replace(
        daily_document(), mode="production", date_format="eu_dot"
    ),
}


def without_families_counted(report, compiled):
    """``compiled``'s HTML and text without its Families counted lines.

    A report email names the Families its Campaign totals and its Compared
    with past campaigns block count (#2331), which a Daily digest never
    did; each line is required once and then taken out.
    """
    html, text = compiled.html, compiled.text
    with dates.using(report.date_format):
        lines = [families_counted(report)]
    if report.comparison is not None:
        lines.append(COMPARISON_COUNTED)
    for line in lines:
        drawn = f"<p{style('caption')}>{plain(line)}</p>"
        assert html.count(drawn) == 1 and text.count(line) == 1
        html = html.replace(drawn, "")
        text = text.replace(f"{line}\n", "").replace(f"\n{line}", "")
    return html, text


@pytest.mark.parametrize("case", DAILY_CASES)
def test_a_daily_report_draws_the_daily_digests_bytes(case, renderer):  # noqa: F811
    """The converted Daily's blocks draw today's Daily body, byte for byte,
    but for the Families counted lines a report email adds (#2331)."""
    daily = DAILY_CASES[case]()
    digest = render_daily_digest(daily, public_origin=ORIGIN)
    report = from_daily(daily)
    compiled = compile_report(report, DAILY_BLOCKS, public_origin=ORIGIN)
    assert without_families_counted(report, compiled) == (digest.html, digest.text)
    images = [(image.content_id, image.data) for image in compiled.images]
    assert images == [(digest.chart.content_id, digest.chart.data)] + [
        (image.content_id, image.data) for image in digest.comparison
    ]


@pytest.mark.parametrize("manual", [False, True])
def test_a_weekly_report_changes_only_the_documented_scope(manual):
    """The converted Weekly's body is the digest's with its stages named.

    The corrections section is gone and the heading counts the requests to
    review and to handle (decisions 14 and 15, #2331); every other byte is
    the Weekly digest's.
    """
    weekly = replace(weekly_document(), manual=manual)
    expected = render_weekly_digest(
        replace(weekly, corrections=()), public_origin=ORIGIN
    )
    report = from_weekly(weekly)
    compiled = compile_report(
        report, WEEKLY_BLOCKS, public_origin=ORIGIN, copy_path=report.report_path
    )
    old = "1 current actionable request" if manual else "1 new actionable request"
    path = weekly.report_path
    new = "To review 1 · To handle 0"
    assert compiled.html == expected.html.replace(old, new).replace(
        path, send_path(SEND)
    )
    assert compiled.text == expected.text.replace(old, new).replace(
        path, send_path(SEND)
    )


def test_blocks_with_nothing_to_show_draw_their_empty_statements():
    """No campaign day ended yet, no open request: one line each.

    The opening line still opens a report as of the end of the previous
    day, with no fact block too; Compared with past campaigns is left out.
    """
    report = ReportDocument(
        send_id=SEND,
        name="Morning report",
        as_of=PREVIOUS_DAY_END,
        as_of_at=datetime(2026, 10, 5, 4, tzinfo=UTC),
        campaign_timezone="America/New_York",
        mode="production",
    )
    keys = (
        "additional_information",
        "campaign_totals",
        "day_by_day",
        "compared_with_past_campaigns",
    )
    compiled = compile_report(
        report, keys, public_origin=ORIGIN, copy_path=report.report_path
    )
    assert compiled.text.startswith(
        "Here is yesterday’s report; all data is as of the end of October 4, "
        "2026 (EDT).\nOpen the Response dashboard"
    )
    assert (
        "Open additional information requests\nNone to review or to handle."
        in compiled.text
    )
    assert compiled.text.count("No campaign day has ended yet.") == 2
    assert "Compared with past campaigns" not in compiled.text
    assert compiled.html.count("No campaign day has ended yet.") == 2
    captured = capture_report(
        report, [{"block": key, "version": 1, "options": {}} for key in keys]
    )
    assert [item["data"] for item in captured] == [None] * 4
    assert has_content(captured)
    assert not has_content(captured[:1]) and not has_content(captured[3:])


def test_a_report_as_of_when_it_is_made_opens_with_that_moment():
    """The opening line names the capture instant and its zone."""
    report = from_weekly(weekly_document(), as_of=SEND_TIME)
    assert report.opening == (
        "Here is the report; all data is as of 12:15 AM, November 2, 2026 (EST)."
    )
    held = from_daily(daily_document(), held=True)
    assert held.opening.startswith("Here is the report; all data is as of the end")


def test_captured_blocks_are_json_and_count_content(renderer):  # noqa: F811
    """Each block's data survives JSON, and list blocks count their items."""
    daily = with_comparison()
    entries = [
        {
            "block": key,
            "version": 1,
            "options": {"days": 3} if key == "day_by_day" else {},
        }
        for key in DAILY_BLOCKS
    ]
    captured = capture_report(from_daily(daily), entries)
    assert json.loads(json.dumps(captured)) == captured
    assert [item["block"] for item in captured] == list(DAILY_BLOCKS)
    assert len(captured[3]["data"]["rows"]) == 3
    weekly = from_weekly(weekly_document())
    info = capture_report(
        weekly, [{"block": "additional_information", "version": 1, "options": {}}]
    )
    assert info[0]["data"]["items"][0][:3] == [str(UUID(int=3)), 1234, "A & B"]
    assert has_content(info)
    assert not has_content(
        capture_report(
            from_weekly(weekly_document(), information=()),
            [{"block": "additional_information", "version": 1, "options": {}}],
        )
    )


@pytest.mark.parametrize(
    "authored",
    [
        "{{ campaign_name }}",
        "",
        "Annual campaign daily",
        "Morning summary",
        "Our weekly update",
        "x" * 260,
    ],
)
def test_the_subject_rule_matches_todays_digests(authored, renderer):  # noqa: F811
    """For the converted names the report subject is today's digest subject."""
    authored = authored.replace("{{ campaign_name }}", CAMPAIGN)
    daily = replace(daily_document(), mode="production")
    for value, report in (
        (daily, from_daily(daily)),
        (replace(recovery(), mode="production"), from_daily(recovery())),
    ):
        title = render_daily_digest(value, public_origin=ORIGIN).subject
        assert report_subject(
            authored, report, campaign=CAMPAIGN, parish=PARISH
        ) == identified_subject(authored, title, campaign=CAMPAIGN, parish=PARISH)
    for manual in (False, True):
        weekly = replace(weekly_document(), manual=manual)
        title = render_weekly_digest(weekly, public_origin=ORIGIN).subject
        assert report_subject(
            authored, from_weekly(weekly), campaign=CAMPAIGN, parish=PARISH
        ) == identified_subject(authored, title, campaign=CAMPAIGN, parish=PARISH)


def test_other_names_and_a_test_send():
    """A new report's name is appended in lower case; a test send says so."""
    report = from_weekly(weekly_document(), name="Finance council report")
    assert report_subject(CAMPAIGN, report, campaign=CAMPAIGN, parish=PARISH) == (
        "Annual campaign — finance council report, November 2, 2026 (Example Parish)"
    )
    assert report_subject(
        "Finance update", report, campaign=CAMPAIGN, parish=PARISH, test=True
    ) == (
        "Finance update — council report, November 2, 2026 (test, Annual "
        "campaign, Example Parish)"
    )
    assert INSTANT.date().isoformat() == "2026-11-02"


def test_a_saved_comparison_shows_only_the_line_its_email_drew():
    """A report email's comparison keeps its Families counted line (#2331).

    The saved copy shows the kept line; a section captured before 0196
    kept none, and its copy shows none, as its email did.
    """
    from parishkit.stewardship.reports.report_blocks import REGISTRY

    report = from_daily(with_comparison())
    (captured,) = capture_report(
        report, [{"block": "compared_with_past_campaigns", "version": 1, "options": {}}]
    )
    data = json.loads(json.dumps(captured["data"]))
    assert data["families_counted"] == COMPARISON_COUNTED
    older = {key: value for key, value in data.items() if key != "families_counted"}
    assert older == json.loads(json.dumps(report.comparison))
    copy = REGISTRY["compared_with_past_campaigns"].copy
    assert copy(data, None)["comparison_population"] == COMPARISON_COUNTED
    assert copy(older, None)["comparison_population"] == ""


# ------------------------------------------------ the two parts with images

PARTICIPATION, COMPARISON = "participation_charts", "compared_with_past_campaigns"


def sent_mail(report, blocks):
    """The mail one recipient of ``report`` gets: its snapshot row and envelope.

    The real way from a document to the adapter, without a database: the
    compile, the images as the snapshot stores them (JSON), the recipient's
    render and the mail worker's envelope, which validates the body.
    """
    compiled = compile_report_email(
        report,
        {
            "blocks": [{"block": key, "version": 1, "options": {}} for key in blocks],
            "subject": "",
            "intro_html": "",
            "intro_text": "",
        },
        public_origin=ORIGIN,
        names={},
    )
    stored = [
        [image.content_id, base64.b64encode(image.data).decode("ascii")]
        for image in compiled.images
    ]
    snapshot = SimpleNamespace(
        subject=compiled.subject,
        html=compiled.html,
        text=compiled.text,
        images=json.loads(json.dumps(stored)),
    )
    render = recipient_render(
        snapshot,
        {"address": "admin@example.org", "kind": "group", "ref": "administrators"},
        configuration_id=UUID(int=1),
        email=SimpleNamespace(
            settings={"sender": "a@example.org", "reply_to": "b@example.org"}
        ),
        mode="production",
        testing=None,
    )
    return snapshot, delivery_mail(UUID(int=9), render, _images(snapshot))


@pytest.mark.parametrize("years", [True, False], ids=["years", "no-years"])
@pytest.mark.parametrize(
    "parts",
    [(), (PARTICIPATION,), (COMPARISON,), (PARTICIPATION, COMPARISON)],
    ids=["neither", "participation", "comparison", "both"],
)
def test_a_report_with_any_of_the_two_parts_becomes_a_mail(parts, years, renderer):  # noqa: F811
    """Each choice of the parts with images is sent, with exactly its images.

    Compared with past campaigns without Participation charts was refused
    by the mail worker, so such a report was never sent (#3729). With no
    imported year the comparison is left out and adds no image.
    """
    report = from_daily(with_comparison())
    if not years:
        report = replace(report, comparison=None)
    snapshot, mail = sent_mail(report, ("campaign_totals", *parts))
    expected = [CHART_ID] if PARTICIPATION in parts else []
    if COMPARISON in parts and years:
        expected += COMPARISON_CHART_IDS
    assert [name for name, _ in snapshot.images] == expected
    assert re.findall(r'src="cid:([^"]+)"', mail.html) == expected
    again = type(mail).from_payload(json.loads(json.dumps(mail.payload())))
    assert again == mail
    assert isinstance(mail, DigestDeliveryMail if expected else WeeklyDeliveryMail)
    assert [
        (part["Content-ID"].strip("<>"), part.get_payload(decode=True))
        for part in again.message().walk()
        if part.get_content_type() == "image/png"
    ] == list(_images(snapshot))


def test_a_report_with_charts_and_a_very_long_list_becomes_a_mail(renderer):  # noqa: F811
    """1,500 open requests pass 1 MiB, the old limit beside an image (#3734)."""
    rows = tuple(
        OpenRequest(UUID(int=n), n, "Example", INSTANT, "Please call us. " * 8)
        for n in range(1, 1501)
    )
    report = replace(from_daily(with_comparison()), information=rows)
    _, mail = sent_mail(report, (PARTICIPATION, COMPARISON, "additional_information"))
    assert isinstance(mail, DigestDeliveryMail)
    assert len(mail.html.encode()) > 1024 * 1024
    assert "1500. " in mail.text


def test_a_comparison_alone_without_its_charts_is_still_sent(renderer):  # noqa: F811
    """Its charts withheld on the last attempt (#477), it has no image left."""
    report = from_daily(with_comparison())
    report = replace(report, comparison=withheld(report.comparison))
    snapshot, mail = sent_mail(report, (COMPARISON,))
    assert snapshot.images == [] and isinstance(mail, WeeklyDeliveryMail)
    assert "Compared with past campaigns" in mail.text


def test_the_checks_of_a_comparison_alone_stay(renderer):  # noqa: F811
    """Known images only, each once, in order, sized, and all the body shows."""
    report = from_daily(with_comparison())
    snapshot, mail = sent_mail(report, (COMPARISON,))
    _, both = sent_mail(report, (PARTICIPATION, COMPARISON))
    families, pledges = images = _images(snapshot)
    body = (mail.html, mail.text)
    validate_digest_body(*body, b"", images)
    for wrong in (
        (),
        (families,),
        (pledges, families),
        (families, families),
        (families, pledges, pledges),
        ((families[0], png(width=1440)), pledges),
        ((families[0], png(height=100)), pledges),
        ((families[0], b""), pledges),
        (("other@parishkit", families[1]), pledges),
        ((CHART_ID, both.chart), families, pledges),
        list(images),
    ):
        with pytest.raises(ValueError):
            validate_digest_body(*body, b"", wrong)
    # A participation chart the body does not show, or one that is no image.
    for chart in (both.chart, None, "", b"not an image"):
        with pytest.raises(ValueError):
            validate_digest_body(*body, chart, images)
    # A body that shows the participation chart is refused without it.
    with pytest.raises(ValueError):
        validate_digest_body(both.html, both.text, b"", both.images)
    # The retired digests' funnel charts travelled only beside it.
    funnel = tuple((name, png()) for name in FUNNEL_CHART_IDS)
    tags = "".join(
        f'<img src="cid:{name}" alt="Chart." width="880">' for name in FUNNEL_CHART_IDS
    )
    with pytest.raises(ValueError):
        validate_digest_body(f"<p>Report</p>{tags}", "Report", b"", funnel)
    # The envelope is chosen by the first image, and admits no other order.
    chart = (CHART_ID, both.chart)
    for wrong in (
        (families, pledges, chart),
        (chart, chart, families, pledges),
        (("other@parishkit", families[1]),),
    ):
        with pytest.raises(ValueError):
            delivery_mail(UUID(int=9), snapshot_render(both), wrong)
    # A chart lost or cut on the way never goes out as a report without one,
    # and a comparison alone comes back from the private format as it was sent.
    for sent, chart in (
        (both, ""),
        (both, both.payload()["chart"][:400]),
        (mail, "\n"),
    ):
        with pytest.raises(ValueError):
            DigestDeliveryMail.from_payload(sent.payload() | {"chart": chart})
    assert DigestDeliveryMail.from_payload(mail.payload()) == mail


def snapshot_render(mail):
    """The render ``delivery_mail`` reads, with ``mail``'s own values."""
    return SimpleNamespace(
        sender=mail.sender,
        reply_to=mail.reply_to,
        routed_recipients=mail.recipients,
        subject=mail.subject,
        html=mail.html,
        text=mail.text,
    )
