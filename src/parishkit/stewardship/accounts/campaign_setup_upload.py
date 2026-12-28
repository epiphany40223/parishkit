"""Last year's starting file on a new site: checked, kept and shown (#527).

A site that is about to be taken down gives a starting file
(``campaign_setup_file``). Here an Administrator of the new site hands it in on
Create the campaign. ``keep`` stores the bytes, one file at a time, and ``look``
reads them again each time a page needs them, so a page always shows what this
release and this site's own data make of the file now. ``campaign_setup_create``
creates the campaign from it, and ``campaign_setup_mailings`` suggests its schedules
and report emails. ``forget_at_go_live`` deletes the file when the campaign goes live.

The file is not trusted. Its name and words are shown escaped, its texts are only
counted and named here, and no word of it goes into a log, an audit entry or an
address: those hold its size, its digest and, if it was refused, a fixed code.
"""

import logging
import time
from dataclasses import dataclass

from django.db import DatabaseError, connection, transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.active_roles import roster_roles
from parishkit.stewardship.campaigns.configuration import REMINDER_WORKGROUP
from parishkit.stewardship.campaigns.domain import CampaignModule
from parishkit.stewardship.campaigns.family_pages import own_pages
from parishkit.stewardship.source.ministry_catalog import configured_organization
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.design_tokens import PALETTES, TEAL

from . import families_choice, page_boxes, page_order
from .campaign_preview import MODULES
from .campaign_setup_compare import ParishSoft, compare
from .campaign_setup_reader import LABELS, read
from .campaign_setup_upload_models import ONLY, CampaignSetupUpload
from .hosted_file_models import HostedFile
from .hosted_files import public_origin

# Keys of their own among the session-level advisory locks (archive.imports,
# campaign_setup_file). The first is held for a whole upload, which may take minutes
# on a slow line, so that one file at a time lies in /tmp, which is memory. The second
# is held for the seconds that a file is read or stored: storing the largest one takes
# some 300 MB, since its bytes are written into the statement. An upload takes both,
# in this order, and a page only the second, so nobody's slow line closes the page.
UPLOAD_LOCK, READ_LOCK = (736252, 1), (736252, 2)

logger = logging.getLogger(__name__)

# How many names or things of a list are in sight. The others open below them.
SHOWN = 20


class FileBusy(Exception):
    """Another starting file is being received or read."""


class FileLock:
    """One starting file at a time on the whole site, for ``UPLOAD_LOCK`` or
    ``READ_LOCK``, waiting at most ``seconds`` for the one before."""

    def __init__(self, key, seconds=0):
        self.key, self.seconds = list(key), seconds

    def __enter__(self):
        """Take the lock, or refuse."""
        until = time.monotonic() + self.seconds
        while not self._ask("pg_try_advisory_lock"):
            if time.monotonic() >= until:
                raise FileBusy("Another starting file is being read.")
            time.sleep(0.2)
        return self

    def __exit__(self, *exc):
        """Give it back, whatever happened."""
        self._ask("pg_advisory_unlock")
        return False

    def _ask(self, function):
        """One of PostgreSQL's lock functions; whether it did it."""
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {function}(%s,%s)", self.key)
            return cursor.fetchone()[0]


def waiting():
    """The kept file without its bytes, or None."""
    return CampaignSetupUpload.objects.defer("data").filter(pk=ONLY).first()


def check(data):
    """The reader's ``Checked`` of these bytes on this site, or its refusal."""
    hosted = dict(HostedFile.objects.values_list("slug", "kind"))
    return read(data, hosted=hosted, origin=public_origin())


def _record(action, actor_id, outcome, **context):
    """One audit entry about a starting file: numbers, digests and codes only."""
    record_action(
        action,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=actor_id,
        current_parish=True,
        context={"outcome": outcome, **context},
    )


def keep(actor_id, *, name, data, sha256, to_check, left_out):
    """Keep a checked file in place of the one before it, with its audit entry.

    The caller owns the transaction and has admitted the first campaign under its
    lock; the table's guard admits it again. The lock makes two uploads take turns,
    so a row is either there or not.
    """
    values = {
        "name": name,
        "data": data,
        "sha256": sha256,
        "uploaded_by": actor_id,
    }
    # Asked first, so that the bytes are sent once.
    row = CampaignSetupUpload.objects.filter(pk=ONLY)
    if row.exists():
        row.update(**values)
    else:
        CampaignSetupUpload.objects.create(**values)
    _record(
        Action.CAMPAIGN_SETUP_FILE_CHECKED,
        actor_id,
        Outcome.SUCCEEDED,
        file_size=len(data),
        file_fingerprint=sha256,
        matching_count=to_check,
        count=left_out,
    )


def record_refusal(actor_id, code, *, size, sha256=None):
    """The audit entry of a refused file: why, by the reader's code."""
    known = {"file_fingerprint": sha256} if sha256 else {}
    _record(
        Action.CAMPAIGN_SETUP_FILE_REFUSED,
        actor_id,
        Outcome.DENIED,
        review_reason=code,
        file_size=size,
        **known,
    )


def discard(actor_id, version, sha256):
    """Forget the kept file, if it is still the one that the person saw.

    The version alone doesn't say so: it starts again at 1 when a file is kept after
    one was forgotten. Whatever names a kept file has both.
    """
    kept = waiting()
    if kept is None or (kept.version, kept.sha256) != (version, sha256):
        raise StaleRecordError("Another starting file is kept now.")
    CampaignSetupUpload.objects.filter(pk=ONLY, version=version, sha256=sha256).delete()
    _record(
        Action.CAMPAIGN_SETUP_FILE_DISCARDED,
        actor_id,
        Outcome.SUCCEEDED,
        file_fingerprint=kept.sha256,
    )


def forget_at_go_live(actor_id):
    """Delete the kept file, in the transaction that takes its campaign live.

    Nothing reads it any more, and it may be 28 MB in every backup. Going live never
    fails or waits because of it: a row that somebody holds is left alone, and what the
    database refuses is logged and undone by itself. Only a lost connection is raised.
    """
    try:
        with transaction.atomic():
            sha256 = (
                CampaignSetupUpload.objects.select_for_update(skip_locked=True)
                .filter(pk=ONLY)
                .values_list("sha256", flat=True)
                .first()
            )
            if sha256 is None:
                return
            CampaignSetupUpload.objects.filter(pk=ONLY).delete()
            _record(
                Action.CAMPAIGN_SETUP_FILE_DISCARDED,
                actor_id,
                Outcome.SUCCEEDED,
                file_fingerprint=sha256,
            )
    except DatabaseError:
        if connection.needs_rollback:
            raise  # The connection ended: going live is lost too (#4097).
        logger.exception("Last year's starting file is still kept after go-live.")


# ------------------------------------------------------------- what a page shows


def parishsoft(document, source):
    """This site's ParishSoft names for ``compare``, or None while there are none.

    ``document`` is the applied configuration, and ``source`` the promoted
    snapshot's pointer (``campaign_views._state``). Data of another organization
    counts as none, as in the campaign's own form.
    """
    from parishkit.stewardship.source.version_models import (
        SnapshotFund,
        SnapshotMinistry,
    )

    if (
        source is None
        or source.snapshot_id is None
        or str(source.organization_id) != configured_organization(document)
    ):
        return None

    def names(model):
        """This kind's active rows, by number."""
        rows = model.objects.filter(snapshot_id=source.snapshot_id)
        payloads = {
            int(row.source_key): row.payload.payload
            for row in rows.select_related("payload")
        }
        return {
            number: payload.get("name")
            for number, payload in payloads.items()
            # Only a fund's own flag counts (campaign_views._catalog).
            if model is SnapshotMinistry or payload.get("active", True) is not False
        }

    families = families_choice.source()
    return ParishSoft(
        ministries=names(SnapshotMinistry),
        funds=names(SnapshotFund),
        family_groups={
            group.id: group.name
            for group in (families.groups if families else ())
            if group.id != families_choice.NO_FAMILY_GROUP_ID
        },
        roles=tuple(role.label for role in roster_roles()),
    )


class Listed(tuple):
    """A list on the page: the first ``SHOWN`` in sight, and the rest one step away."""

    __slots__ = ()

    @property
    def first(self):
        """What is in sight."""
        return self[:SHOWN]

    @property
    def rest(self):
        """What "And N more" opens."""
        return self[SHOWN:]


@dataclass(frozen=True)
class Named:
    """Some names, or sentences, under one label."""

    label: str
    names: Listed


def groups(lines):
    """The reader's lines as ``Named``, lines about one thing together."""
    found = {}
    for line in lines:
        found.setdefault(str(line.label), []).extend(str(word) for word in line.words)
    return Listed(Named(label, Listed(words)) for label, words in found.items())


def _day(value):
    """A date of the file in this site's format, or None."""
    return dates.format_date(dates.date.fromisoformat(value)) if value else None


def _look(setup, parish, left):
    """The look on both sites: each part's name, this site's and the file's.

    A site that has chosen no colors or date format has the default ones, unless
    the file's are among the ``left`` lines: this release lacks them. Without every
    size of a logo the file has none.
    """
    theirs = setup["parish"]
    formats = dict(dates.CHOICES)

    def last_year(label, words):
        """The file's own, as far as this release has it."""
        gone = any(line.label.startswith(f"{label}: ") for line in left)
        return _("Not in this release") if gone else words

    colors, day = _("Colors"), _("Date format")
    parts = (
        (
            colors,
            PALETTES.get(parish.get("palette"), TEAL).name,
            last_year(colors, PALETTES.get(theirs["palette"], TEAL).name),
        ),
        (
            day,
            formats[parish.get("date_format") or dates.DEFAULT],
            last_year(day, formats[theirs["date_format"] or dates.DEFAULT]),
        ),
        (
            _("Logos"),
            _("This site's logos"),
            _("Last year's logos") if theirs["logos"] else _("Not in the file"),
        ),
    )
    return tuple(
        (part, here, _("The same") if there == here else there)
        for part, here, there in parts
    )


@dataclass(frozen=True)
class Setting:
    """One setting of last year's campaign in words. ``fixed`` ones can't change once
    the campaign is created."""

    label: str
    words: str
    fixed: bool = False


# The emails that can go without the banner.
_EMAILS = {
    "initial": gettext_lazy("Invitations"),
    "reminder": gettext_lazy("Reminders"),
    "confirmation": gettext_lazy("Confirmation email"),
}


def _settings(setup, compared):
    """Last year's settings in groups, each a heading and its ``Setting`` rows.

    Every setting that comes along is here or, when it is a list of names, among what
    comes along (the reader's ``taken``). ``test_every_setting_is_named`` holds that.
    """
    campaign = setup["campaign"]
    modules = campaign["modules"]
    ministry = CampaignModule.MINISTRY.value in modules
    financial = (
        campaign["financial"] if CampaignModule.FINANCIAL.value in modules else None
    ) or {}
    rule = campaign.get("families")
    additional = campaign["additional_information"]

    def count(key, rows):
        """How many Ministries or funds, and how many of them are the same here."""
        if compared is None:
            return _("%(chosen)s last year") % {"chosen": len(rows)}
        return _("%(same)s of %(chosen)s unchanged in ParishSoft") % {
            "same": len(compared.numbers[key]),
            "chosen": len(rows),
        }

    groups = (
        (
            _("Name and dates"),
            (LABELS["name"], campaign["name"]),
            (LABELS["year_label"], campaign["year_label"]),
            (LABELS["start_date"], _period(campaign, "start_date", "end_date")),
            (LABELS["timezone"], campaign["timezone"]),
            (_("Scheduled emails"), len(setup["schedules"]) or None),
        ),
        (
            _("Who is asked"),
            (LABELS["families"], rule and _families(rule), True),
            (LABELS[REMINDER_WORKGROUP], campaign.get(REMINDER_WORKGROUP)),
        ),
        (
            _("What Families are asked"),
            (LABELS["modules"], ", ".join(str(MODULES[one]) for one in modules)),
            (_("Additional information"), _("Asked") if additional else _("Not asked")),
            (
                LABELS["ministries"],
                count("ministries", campaign["ministries"]) if ministry else None,
            ),
            (_("Commitment period"), _period(financial, "start", "end")),
            (
                _("Pledge funds"),
                count("funds", financial["funds"]) if financial else None,
            ),
            (
                _("Comparison financial period"),
                _period(financial, "comparison_start", "comparison_end"),
            ),
            (
                _("Comparison financial period funds"),
                count("comparison_funds", financial["comparison_funds"])
                if financial
                else None,
            ),
        ),
        (_("Pages and emails"), *_page_settings(campaign)),
    )
    named = (
        (title, tuple(Setting(str(row[0]), *row[1:]) for row in rows if row[1]))
        for title, *rows in groups
    )
    return tuple((title, rows) for title, rows in named if rows)


def _period(values, first, last):
    """Two dates of the file as a period, or None without them."""
    days = [_day(values.get(key)) for key in (first, last)]
    return (
        _("%(first)s to %(last)s") % {"first": days[0], "last": days[1]}
        if all(days)
        else None
    )


def _families(rule):
    """The Families rule as Campaign settings says it."""
    groups = [
        {
            "id": row["number"],
            "name": row["name"] or _("Family group %(number)s") % row,
        }
        for row in rule.get("family_groups", ())
    ]
    return families_choice.describe(rule | {"family_groups": groups})


def _page_settings(campaign):
    """The order of the pages, where "Cannot attend Mass" is, and the banner."""
    names = page_order.NAMES | own_pages(campaign)
    order = (campaign.get("family_pages") or {}).get("order", ())
    boxes = campaign.get("family_boxes") or {"off": [], "attend_page": "welcome"}
    box, page = page_boxes.NAMES["cannot_attend"], boxes["attend_page"]
    without = (campaign.get("artwork") or {}).get("hide_banner", ())
    return (
        (LABELS["family_pages"], ", ".join(str(names[one]) for one in order)),
        (
            _("Page of “%(box)s”") % {"box": box},
            None
            if page == "welcome" or "cannot_attend" in boxes["off"]
            else page_boxes.page_names(names)[page],
        ),
        (
            _("Emails without the banner"),
            ", ".join(str(_EMAILS[one]) for one in without),
        ),
    )


@dataclass(frozen=True)
class Look:
    """What the check page shows of a kept file, as plain words to escape."""

    made_by: str
    made_on: str
    year: str
    taken: tuple
    look: tuple
    settings: tuple
    check: tuple
    left: tuple
    compared: bool
    gone: tuple
    others: tuple


def look(checked, parish, source):
    """The ``Look`` of a checked file on a site.

    ``parish`` is the values of its applied parish section, and ``source`` its
    ``ParishSoft`` names, or None while they aren't loaded.
    """
    setup = checked.setup
    compared = None if source is None else compare(setup, source)
    return Look(
        made_by=setup["made_by"],
        made_on=_day(setup["made_on"]),
        year=setup["campaign_year"],
        taken=groups(checked.taken),
        look=_look(setup, parish, checked.left),
        settings=_settings(setup, compared),
        check=groups(checked.check),
        left=groups(checked.left),
        compared=compared is not None,
        gone=groups(compared.gone) if compared else (),
        others=groups(compared.others) if compared else (),
    )
