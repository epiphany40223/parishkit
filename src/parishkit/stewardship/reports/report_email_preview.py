"""Preview of a report email: drawn from current data, never sent (#1786, #2035).

The report-emails spec's "Preview": the Report emails row action (in a
browser or through ``pk-admin post``) and the editor's Preview of the
unsaved form compile the report with the one compiler a send uses
(``report_email_capture.compile_report_email``), from what a send would
read now:

- the as-of moment and report day follow from the report's as-of choice
  and the database clock, derived as a Send now records them
  (``report_email_inputs.send_inputs`` with no covered slot);
- the open requests and the funnel come from the readers a send uses,
  the funnel over the campaign Families the drawn figures count (#3731);
- the fact blocks read one ready fact generation, never built or pinned
  here (``select_facts``): the one a send would build now when it is ready,
  else the newest ready one, cut at the report day and marked Updating. It
  counts today's campaign Families, as a send's does (#2331); the Compared
  with past campaigns block reads a historical generation chosen the same
  way.

In Testing the preview counts the answers that count now, the current
rehearsal's (``counted_now``, #3151), as a Testing send does: its figures
are calculated from them as it is drawn (``testing_figures``), so it names
no generation and is never Updating, and the comparison block is left out.

Nothing is written but the caller's audit event: no occurrence, outbox
row, snapshot or fact pin. The page's content policy admits no inline
image data, so the dialog's chart images are drawn again by
``preview_image`` from a short-lived signed recipe (``image_token``) that
names the same generation, as-of moment and block options.

A preview has no saved copy, so its "Open protected report" button goes
to the Report emails page and its request links to the live requests
(spec, "Shared email layout").
"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from django.core import signing
from django.urls import reverse

from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.jobs.campaign_mail_values import (
    campaign_values,
    document_parish,
)
from parishkit.stewardship.web.digest_content import CHART_ID, COMPARISON_CHART_IDS

from .chart_rendering import ChartRenderError
from .documents import participation_document
from .facts import FactBusy, FactUnavailable, read_fact_set
from .inputs import FactInputs
from .models import CampaignDailyFactSet
from .report_blocks import participation_charts
from .report_blocks.compiler import compile_report
from .report_document import ReportDocument
from .report_email_capture import (
    COMPARISON_BLOCK,
    COMPARISON_SCOPE,
    comparison_for,
    compile_report_email,
    observe,
    open_requests,
    without_chart,
)
from .report_email_cohort import frozen_cohort
from .report_email_inputs import report_days, report_start, send_inputs
from .response_dashboard import counted_now
from .response_metrics import ResponseScope, response_metrics
from .testing_figures import testing_participation

# The population a report's fact blocks count (the preparations' scope,
# today's campaign Families since #2331).
SCOPE = "current"
# The blocks whose drawing carries an inline image the dialog redraws.
IMAGE_BLOCKS = ("participation_charts", "compared_with_past_campaigns")
# How long a preview's image addresses stay valid: a dialog left open
# longer shows its images' alt text instead.
IMAGE_SECONDS = 15 * 60
# The content ids a preview's images may have: anything else is refused
# before the recipe is read or a block is drawn.
IMAGE_IDS = (CHART_ID, *COMPARISON_CHART_IDS)
# The report name the redrawn images' document carries: the recipe holds
# no free text, and the images never draw the name.
IMAGE_NAME = "Preview"


class NoSource(FactUnavailable):
    """No ParishSoft data has been promoted yet, so nothing can be drawn."""


@dataclass(frozen=True, repr=False)
class Preview:
    """One report drawn now: its email, who it would go to, and its facts.

    ``recipients`` is the cohort a send would freeze now (``[{address,
    kind, ref}]``); ``updating`` says the figures are not the generation a
    send would build now (or there is none); ``fact_set_id`` names the
    generation drawn (None without one); ``observed_at`` is the database
    clock the as-of moment was derived from, and ``watermark`` the live
    submission watermark observed with it, which holds the report end
    (#2298). ``comparison_fact_set_id`` is the historical generation the
    Compared with past campaigns block drew (None without one, #2331).
    """

    subject: str
    html: str
    text: str
    images: tuple
    recipients: list
    as_of: str
    as_of_at: datetime
    updating: bool
    fact_set_id: UUID | None
    observed_at: datetime
    covered_dates: tuple
    mode: str
    watermark: int | None = None
    comparison_fact_set_id: UUID | None = None
    # Whose answers were counted and the ParishSoft data read: a Testing
    # preview's figures are calculated from them again for its images.
    answers: ResponseScope | None = None
    source_id: UUID | None = None


def _observe(scope):
    """The database clock, the promoted source, and the answers' and review
    watermarks."""
    observed = observe(scope)
    if observed is None:
        raise NoSource("A preview needs a promoted ParishSoft source.")
    instant, source_id, watermark, reviews = observed
    return instant.astimezone(UTC), source_id, watermark, reviews


def select_facts(campaign_id, expected):
    """The ready generation a preview draws, and whether it is Updating.

    ``expected`` are the inputs a send would record now (``FactInputs``),
    in the scope the block reads. Their exact ready generation is current;
    otherwise the newest ready generation of the campaign in that scope (by
    source, then responses, then last day) is drawn, Updating. Returns
    ``(fact_set_id, updating)``, ``(None, True)`` when no generation is
    ready.
    """
    ready = CampaignDailyFactSet.objects.filter(
        campaign_id=campaign_id,
        population_scope=expected.population_scope,
        state="ready",
    )
    exact = (
        ready.filter(
            source_id=expected.source_id,
            submission_watermark=expected.submission_watermark,
            review_watermark=expected.review_watermark,
            timezone_configuration_id=expected.timezone_configuration_id,
            through_date=expected.through_date,
        )
        .values_list("id", flat=True)
        .first()
    )
    if exact is not None:
        return exact, False
    newest = (
        ready.order_by(
            "-source_generation",
            "-submission_watermark",
            "-review_watermark",
            "-through_date",
        )
        .values_list("id", flat=True)
        .first()
    )
    return newest, True


def _cut(document, last):
    """The participation document's days through ``last`` (None if none)."""
    days = tuple(day for day in document.days if day.local_date <= last)
    if not days:
        return None
    return replace(document, days=days, last_date=days[-1].local_date)


def _participation(fact_set_id, report_day, *, parish_name, requested_at):
    """The generation's participation document, cut at the report day, and
    its ParishSoft source.

    ``(None, None)`` when the generation is gone or has no day by the report
    day. The
    generation is read under its shared read protection and detached, so
    the compiler draws from memory. A generation locked just now
    (``FactBusy``) is raised, not drawn as missing, so the caller can say
    to try again.
    """

    def admit(action, inputs):
        """Only a read of a report's scope, or its comparison's."""
        return action == "read" and inputs.population_scope in (
            SCOPE,
            COMPARISON_SCOPE,
        )

    try:
        with read_fact_set(fact_set_id, admit=admit) as facts:
            projection = CampaignConfiguration.objects.get(
                pk=facts.timezone_configuration_id
            )
            document = participation_document(
                facts,
                parish_name=parish_name,
                browser_timezone=projection.timezone,
                requested_at=requested_at,
            )
            source_id = facts.source_id
    except FactBusy:
        raise
    except FactUnavailable:
        return None, None
    document = _cut(document, report_day)
    return document, None if document is None else source_id


def build_document(
    values,
    campaign,
    version,
    *,
    mode,
    observed_at,
    source_id=None,
    fact_set_id=None,
    lists=True,
    watermark=None,
    comparison_fact_set_id=None,
    answers=None,
):
    """The report's source as a send now would draw it (``ReportDocument``).

    ``campaign`` is the campaign row (its active configuration gives the
    dates and zone), ``version`` the applied configuration (the parish's
    name and date format). ``fact_set_id`` is the generation to draw (None:
    no facts). ``lists`` False leaves out the funnel and the open requests,
    which only the dialog's email draws, never its redrawn images.
    ``watermark`` is the observed submission watermark the report end is
    counted under (#2298), the Preview's own for its redrawn images; None
    counts every live response. ``comparison_fact_set_id`` is the
    historical generation the Compared with past campaigns block reads
    (None: the block is left out). ``answers`` is whose answers are counted
    (None: the live ones); a rehearsal's are calculated here, from
    ``source_id``, and read no generation (#3151).
    """
    projection = campaign.active_configuration
    answers = answers or ResponseScope(campaign.pk)
    start = report_start(projection, answers, watermark)
    inputs = send_inputs(
        values,
        (),
        observed_at,
        projection,
        campaign_id=campaign.pk,
        watermark=watermark,
        scope=answers,
    )
    covered = report_days(values, (), inputs, start)
    participation, drawn_source = None, None
    if inputs.through_date is not None and answers.mode == "testing":
        participation = testing_participation(
            answers,
            projection,
            source_id=source_id,
            watermark=watermark,
            start=start,
            through=inputs.through_date,
            parish_name=version.parish.name,
            at=observed_at,
        )
    elif inputs.through_date is not None and fact_set_id is not None:
        participation, drawn_source = _participation(
            fact_set_id,
            inputs.through_date,
            parish_name=version.parish.name,
            requested_at=observed_at,
        )
    if participation is not None and participation.last_date != covered[-1]:
        # An older generation ends before the report day: its own last day
        # is the one reported, which the Updating notice explains.
        covered = (participation.last_date,)
    keys = {entry["block"] for entry in values["blocks"]}
    document = ReportDocument(
        # A preview is no send: its id is never linked, because the
        # preview's compile points the links elsewhere (``preview_report``).
        send_id=uuid4(),
        name=values["name"],
        as_of=values["as_of"],
        as_of_at=inputs.as_of,
        campaign_timezone=projection.timezone,
        mode=mode,
        covered_dates=covered,
        participation=participation,
        # The Families the figures above it count: an older generation's,
        # while the newest is being prepared, are its own source's (#3731).
        # Its pin keeps that source from compaction.
        funnel=response_metrics(
            answers, inputs.as_of, source_id=drawn_source or source_id
        )
        if lists and "response_funnel" in keys
        else None,
        information=open_requests(answers, source_id, inputs.as_of)
        if lists and "additional_information" in keys
        else (),
        held=inputs.held,
        date_format=version.parish.date_format,
    )
    cohort = None
    if (
        COMPARISON_BLOCK in keys
        and inputs.through_date is not None
        and comparison_fact_set_id is not None
    ):
        cohort, _source = _participation(
            comparison_fact_set_id,
            inputs.through_date,
            parish_name=version.parish.name,
            requested_at=observed_at,
        )
    if cohort is not None:
        local_day = inputs.as_of.astimezone(ZoneInfo(projection.timezone)).date()
        document = replace(
            document,
            comparison=comparison_for(cohort, projection, values, local_day),
        )
    return document


def placeholders(version, campaign):
    """The public campaign and parish values a subject and introduction may use."""
    return campaign_values(
        parish=document_parish(version.canonical_document),
        campaign=campaign.active_configuration.values,
    )


def preview_report(values, system, campaign, *, public_origin):
    """Draw the report ``values`` from current data (spec, "Preview").

    ``system`` is the configuration row (its active version and mode),
    ``campaign`` the current campaign. Run inside one read snapshot; the
    caller records the audit event. Raises ``NoSource`` before any
    ParishSoft data is promoted, ``FactBusy`` (or another
    ``FactUnavailable``) when the figures are locked or replaced while
    they are read, and the chart renderer's error when a comparison chart
    cannot be drawn. A participation chart that cannot be drawn is left out
    at once, with the line a send would have in its place (#3731); the
    Administrator reads that line, so nothing is logged.
    """
    answers = counted_now(campaign.pk, system.mode)
    observed_at, source_id, watermark, reviews = _observe(answers)
    projection = campaign.active_configuration
    inputs = send_inputs(
        values,
        (),
        observed_at,
        projection,
        campaign_id=campaign.pk,
        watermark=watermark,
        scope=answers,
    )
    fact_set_id, updating, comparison_id = None, False, None
    if inputs.through_date is not None and answers.mode == "production":
        expected = FactInputs(
            campaign.pk,
            SCOPE,
            source_id,
            watermark,
            projection.pk,
            inputs.through_date,
            review_watermark=reviews,
        )
        fact_set_id, updating = select_facts(campaign.pk, expected)
        if any(entry["block"] == COMPARISON_BLOCK for entry in values["blocks"]):
            comparison_id, comparison_updating = select_facts(
                campaign.pk, replace(expected, population_scope=COMPARISON_SCOPE)
            )
            # The comparison's figures are Updating too when its exact
            # historical generation is not ready (or none is).
            updating = updating or comparison_updating
    version = system.active_configuration
    document = build_document(
        values,
        campaign,
        version,
        mode=system.mode,
        observed_at=observed_at,
        source_id=source_id,
        fact_set_id=fact_set_id,
        watermark=watermark,
        comparison_fact_set_id=comparison_id,
        answers=answers,
    )
    if document.participation is None and fact_set_id is not None:
        # The generation vanished or ends before the campaign's first day.
        fact_set_id, updating = None, True
    compile_email = partial(
        compile_report_email,
        values=values,
        public_origin=public_origin,
        names=placeholders(version, campaign),
        # No saved copy: the button goes to the Report emails page and each
        # request link to the live request (spec, "Shared email layout").
        copy_path=reverse("admin:report_emails"),
        requests_path=reverse("admin:information_queue"),
    )
    try:
        compiled = compile_email(document)
    except ChartRenderError as error:
        if error.chart != participation_charts.CHART_FAILURE:
            raise
        compiled = compile_email(without_chart(document, error))
    return Preview(
        subject=compiled.subject,
        html=compiled.html,
        text=compiled.text,
        images=compiled.images,
        recipients=frozen_cohort(values, system.active_configuration_id),
        as_of=values["as_of"],
        as_of_at=document.as_of_at,
        updating=updating,
        fact_set_id=fact_set_id,
        observed_at=observed_at,
        covered_dates=document.covered_dates,
        mode=system.mode,
        watermark=watermark,
        comparison_fact_set_id=comparison_id,
        answers=answers,
        source_id=source_id,
    )


def _salt(actor_id):
    """The image recipe's signing salt, bound to one Administrator."""
    return f"stewardship.report-email-preview-image:{actor_id}"


def image_token(preview, values, campaign_id, actor_id):
    """A short-lived signed recipe for the preview's chart images, or None.

    It names the generation (and the comparison's historical one, #2331),
    the observed clock and submission watermark
    (so a response entered after the close between the Preview and the
    image's fetch cannot move its report day, #2298) and the image-drawing
    blocks with their options, so ``preview_image`` draws the same images
    again; they hold only aggregate figures. The token is signed, not
    encrypted, and travels in the image's path, so it holds no free text
    (not even the report's name). A Testing preview has no generation, so
    its recipe names the rehearsal and the ParishSoft data its figures are
    calculated from (#3151). None for a preview that drew no figures or has
    no such block.
    """
    entries = [item for item in values["blocks"] if item["block"] in IMAGE_BLOCKS]
    answers = preview.answers
    testing = answers is not None and answers.mode == "testing"
    if not entries or (preview.fact_set_id is None and not testing):
        return None
    if testing:
        figures = {
            "e": str(answers.rehearsal_epoch_id),
            "s": str(preview.source_id),
        }
    else:
        figures = {
            "f": str(preview.fact_set_id),
            "h": None
            if preview.comparison_fact_set_id is None
            else str(preview.comparison_fact_set_id),
        }
    return signing.dumps(
        {
            "c": str(campaign_id),
            **figures,
            "t": preview.observed_at.isoformat(),
            "w": preview.watermark,
            "a": values["as_of"],
            "b": entries,
        },
        salt=_salt(actor_id),
        compress=True,
    )


def _comparison_generation(recipe):
    """The historical generation an image recipe's comparison chart reads.

    A recipe signed since #2331 names it (``h``, None without one). One
    signed before has no ``h``; its own generation (``f``) was the
    historical one then, which its comparison read, so a dialog opened
    before the deploy keeps its comparison chart.
    """
    found = recipe["h"] if "h" in recipe else recipe["f"]
    return UUID(found) if found else None


def preview_image(token, actor_id, system, campaign, name):
    """Draw one chart image of a preview again from its signed recipe.

    ``name`` is the image's content id: the participation chart's, or one
    of the comparison block's. Only the block that draws it is compiled.
    Raises ``signing.BadSignature`` (an expired or altered recipe, or
    another Administrator's) and ``LookupError`` when the recipe draws no
    such image, for example a generation compacted since. An unknown
    ``name`` is refused before the recipe is read or anything is drawn.
    """
    if name not in IMAGE_IDS:
        raise LookupError("No such preview image.")
    recipe = signing.loads(token, salt=_salt(actor_id), max_age=IMAGE_SECONDS)
    if recipe["c"] != str(campaign.pk):
        raise LookupError("The preview image belongs to another campaign.")
    owner = "participation_charts" if name == CHART_ID else IMAGE_BLOCKS[1]
    entry = next((item for item in recipe["b"] if item["block"] == owner), None)
    if entry is None:
        raise LookupError("The preview draws no such image.")
    values = {"name": IMAGE_NAME, "as_of": recipe["a"], "blocks": [entry]}
    # Whose answers the preview counted must still count: go-live ends the
    # rehearsal and deletes them (#3151).
    answers = counted_now(campaign.pk, system.mode)
    if recipe.get("e") != (
        str(answers.rehearsal_epoch_id) if answers.mode == "testing" else None
    ):
        raise LookupError("The preview counted other answers than count now.")
    figures = (
        {"source_id": UUID(recipe["s"])}
        if "e" in recipe
        else {
            "fact_set_id": UUID(recipe["f"]),
            "comparison_fact_set_id": _comparison_generation(recipe),
        }
    )
    document = build_document(
        values,
        campaign,
        system.active_configuration,
        mode=system.mode,
        observed_at=datetime.fromisoformat(recipe["t"]),
        lists=False,
        watermark=recipe.get("w"),
        answers=answers,
        **figures,
    )
    if document.participation is None:
        raise LookupError("The preview's facts are no longer kept.")
    report = compile_report(
        document,
        [owner],
        # Only the images are kept; the drawn links are thrown away.
        public_origin="https://preview.invalid",
        options={owner: entry.get("options", {})},
    )
    for image in report.images:
        if image.content_id == name:
            return image.data
    raise LookupError("No such preview image.")
