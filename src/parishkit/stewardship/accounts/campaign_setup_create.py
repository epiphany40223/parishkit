"""The first campaign, created from last year's starting file (#527).

``campaign_create_views`` owns the page, the review and the confirmation. This
module has what the kept file adds to them:

- ``Start`` is the kept file as the page needs it: read, and held against this
  site's ParishSoft data. ``initial`` fills in the form from it.
- ``draft`` makes the one configuration change of the form's values and the file: the
  campaign, its texts and the look that the person chose.
- ``record`` stores the pictures and records that change, all or nothing.

**Read twice.** The change is too large to sign, so the review signs what it is made
from (the file's version and SHA-256, the campaign's values, the chosen look) and the
digest of the change. Apply reads the kept bytes again, makes the change again and
refuses one with another digest. Every ID in it is therefore worked out from the
campaign's own (``_id``), and a picture stands under its key until it is stored.

**All or nothing.** The logos and campaign images are staged as an upload of them is,
and scrubbed if the request is refused. The hosted files are rows of the request's own
transaction, so a refusal takes them along, and their bytes are removed.
"""

import hashlib
import json
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID, uuid4, uuid5

from django import forms
from django.db import DatabaseError
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.campaign_families import ADVANCED
from parishkit.stewardship.campaigns.configuration import (
    MINISTRY_INACTIVE_ROLES,
    MINISTRY_LEADER_ROLES,
    REMINDER_WORKGROUP,
)
from parishkit.stewardship.campaigns.family_pages import BOXES as FAMILY_BOXES
from parishkit.stewardship.campaigns.family_pages import KEY as FAMILY_PAGES
from parishkit.stewardship.campaigns.family_pages import QUESTIONS as FAMILY_QUESTIONS
from parishkit.stewardship.campaigns.intervals import financial_period_end
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.content import FILE_PLACEHOLDER, Graphic
from parishkit.stewardship.web.design_tokens import PALETTES, TEAL
from parishkit.stewardship.web.refusals import UserFacingStale

from . import campaign_setup_upload as files
from . import families_choice
from . import hosted_file_storage as storage
from .branding_models import BrandingAsset
from .branding_staging import cleanup_branding, stage_branding
from .branding_validation import validate_installation
from .campaign_setup_compare import ParishSoft, compare
from .campaign_setup_reader import LABELS, SetupFileRefused, refit, stored
from .content_forms import LEGACY_PAGE_REFERENCES, applicable_slots, default_values
from .content_models import ContentVersion
from .hosted_file_content import stored_files
from .hosted_file_models import MAX_FILES, MAX_LIBRARY_BYTES, HostedFile
from .hosted_files import add, derive_slug, media_root, placeholder

# The parts of the look that a person chooses, and the two answers.
LOOKS = ("palette", "date_format", "logos")
HERE, LAST_YEAR = "here", "last_year"
# A year of whole weeks, so that a Sunday stays a Sunday.
YEAR = timedelta(days=364)


@dataclass(frozen=True)
class Start:
    """The kept file for one request: its row without the bytes, and what the reader
    made of them, or None when this release refuses it."""

    kept: object
    checked: object

    @property
    def named(self):
        """What names this file wherever a page or a preview has to: both, always."""
        return {"version": self.kept.version, "sha256": self.kept.sha256}


def start():
    """The kept file, read, or None. The caller holds ``files.READ_LOCK``."""
    kept = files.CampaignSetupUpload.objects.first()
    if kept is None:
        return None
    data, kept.data = bytes(kept.data), None
    try:
        return Start(kept, files.check(data))
    except SetupFileRefused:
        return Start(kept, None)


def replaced():
    """The refusal when another file is kept than the one that the person saw."""
    return UserFacingStale(
        _("The starting file changed in another tab or session."),
        fix=_("Reload the page to see the one that is kept now."),
    )


def still_kept(named):
    """Whether the file that ``named`` says is the kept one now."""
    kept = files.waiting()
    return kept is not None and named == {
        "version": kept.version,
        "sha256": kept.sha256,
    }


# ------------------------------------------------------------ filling in the form


def _moved(value, today):
    """Last year's day a year of whole weeks later, or None once that is past or is
    a day that no calendar has (a file may say 9999)."""
    try:
        day = date.fromisoformat(value) + YEAR if value else None
    except OverflowError:
        return None
    return day if day is not None and day >= today else None


def _next_period(start):
    """The period of a year after the one that began on ``start``, as its first and
    last day, or None where the calendar ends. It leaves no day out."""
    try:
        first = financial_period_end(date.fromisoformat(start)) + timedelta(days=1)
        return first, financial_period_end(first)
    except (OverflowError, ValueError):
        return None


def _is_year(label):
    """Whether a year label is a plain year, which can be counted on."""
    return label is not None and label.isascii() and label.isdecimal()


def initial(setup, source, today):
    """The form's first values from a checked ``setup``.

    ``source`` is this site's ``ParishSoft`` data, or None: a Ministry, fund or Family
    group is ticked only where its number and name are still the same. ``today`` is the
    parish's own day. The dates are last year's, a year later. A start that would be in
    the past is left empty, and everything else still moves on. Once the end would be
    past too, there is no date, year label or period: the file is older than a year
    then (#4171). Nothing here is applied without the person.
    """
    campaign = setup["campaign"]
    same = compare(setup, source or ParishSoft()).numbers
    modules, financial = campaign["modules"], campaign["financial"]
    label, name = campaign["year_label"], campaign["name"]
    start_date, end_date = (
        _moved(campaign[key], today) if campaign["start_date"] else None
        for key in ("start_date", "end_date")
    )
    old = bool(campaign["start_date"]) and start_date is None and end_date is None
    following = str(int(label) + 1) if _is_year(label) and not old else None
    if name and following:
        name = name.replace(label, following)
    values = {
        "name": name,
        "year_label": following,
        "timezone": campaign["timezone"],
        "start_date": start_date,
        "end_date": end_date,
        "census": "census" in modules,
        "ministry": "ministry" in modules,
        "financial_enabled": "financial" in modules,
        "additional_information": campaign["additional_information"],
        "ministry_duids": same["ministries"],
    }
    if financial:
        values |= {
            "fund_duids": same["funds"],
            "comparison_fund_duids": same["comparison_funds"],
        }
        for field, key in (
            ("financial", "start"),
            ("comparison", "comparison_start"),
        ):
            period = None if old else _next_period(financial[key])
            if period:
                values[f"{field}_start"], values[f"{field}_end"] = period
    return {key: value for key, value in values.items() if value is not None} | (
        _families(campaign.get("families"), same["family_groups"])
    )


def _families(rule, groups):
    """The Families section as last year's rule has it, over today's ``groups``."""
    if rule is None:
        return {}
    if rule["rule"] != ADVANCED:
        return {families_choice.MODE: "basic", families_choice.PRESET: rule["rule"]}
    return {
        families_choice.MODE: "advanced",
        families_choice.REGISTERED: (
            "required" if rule["registered"] else "not_required"
        ),
        families_choice.GROUPS: [str(number) for number in groups],
        families_choice.STATUSES: rule["member_statuses"],
    }


# What the page of a form that was filled in from the file sends beside the campaign's
# own fields: which file, last year's No-reminders WorkGroup, and the look.
VERSION, SHA256, WORKGROUP = "setup_version", "setup_sha256", "setup_workgroup"
FIELDS = (VERSION, SHA256, WORKGROUP, *(f"look_{part}" for part in LOOKS))


def named_in(data):
    """The file that a posted form names, as ``Start.named``, or None for a form that
    starts fresh. Raises ``ValueError`` for half a name."""
    version, sha256 = data.get(VERSION), data.get(SHA256)
    if version is None and sha256 is None:
        return None
    if not version or not sha256 or not version.isdecimal():
        raise ValueError("A starting file is named by its version and digest.")
    return {"version": int(version), "sha256": sha256}


def add_fields(form, begun, parish):
    """Add to a creation form what only a start from last year's file asks.

    ``begun`` is the ``Start`` and ``parish`` the applied parish section's values. This
    site's own look is chosen, and the WorkGroup isn't: last year's Families may still
    be in it.
    """
    setup = begun.checked.setup
    form.setup = setup
    form.look = look_parts(setup, parish, begun.checked.left)
    for name, value in ((VERSION, begun.kept.version), (SHA256, begun.kept.sha256)):
        form.fields[name] = forms.CharField(widget=forms.HiddenInput, initial=value)
    for part in form.look:
        form.fields[f"look_{part.name}"] = forms.ChoiceField(
            label=part.label,
            choices=[(HERE, part.here[1]), (LAST_YEAR, part.last_year[1])],
            initial=HERE,
            widget=forms.RadioSelect,
        )
    form.workgroup = setup["campaign"].get(REMINDER_WORKGROUP)
    if form.workgroup:
        form.fields[WORKGROUP] = forms.BooleanField(
            label=_("Use “%(name)s” as the No-reminders WorkGroup")
            % {"name": form.workgroup},
            help_text=_(
                "Families in it get no reminders. Last year's Families may still be "
                "in it, so look at it in ParishSoft first. You can choose it later."
            ),
            required=False,
        )


def look_choices(form):
    """Each ``Part`` of the look with its field, or nothing for a fresh start."""
    return [(part, form[f"look_{part.name}"]) for part in getattr(form, "look", ())]


def compared(form, state):
    """Last year's choices against ParishSoft now (``Compared``), for the page of a
    form that starts from the file. ``state`` is the editing state."""
    document = state[0].active_configuration.canonical_document
    return compare(form.setup, files.parishsoft(document, state[2]) or ParishSoft())


def also(held):
    """How many Ministries and funds ParishSoft has that last year's campaign didn't
    choose, in words, or nothing: some may be new, and the form leaves them out."""
    counts = {line.label: len(line.words) for line in held.others}
    ministries = counts.pop(str(LABELS["ministries"]), 0)
    funds = sum(counts.values())
    words = (
        ngettext("%(count)s Ministry", "%(count)s Ministries", ministries),
        ngettext("%(count)s fund", "%(count)s funds", funds),
    )
    said = zip(words, (ministries, funds), strict=True)
    return _(" and ").join(word % {"count": count} for word, count in said if count)


def chosen_look(form):
    """The parts of last year's look that a valid form chose."""
    return [
        part.name
        for part in form.look
        if form.cleaned_data[f"look_{part.name}"] == LAST_YEAR
    ]


def workgroup(form):
    """The No-reminders WorkGroup as a campaign's value, if it was ticked."""
    ticked = form.workgroup and form.cleaned_data[WORKGROUP]
    return {REMINDER_WORKGROUP: form.workgroup} if ticked else {}


def roles(setup):
    """The Ministry roles that lead and that don't count, as a campaign's values."""
    keys = (MINISTRY_LEADER_ROLES, MINISTRY_INACTIVE_ROLES)
    return {key: setup["campaign"][key] for key in keys if key in setup["campaign"]}


# ------------------------------------------------------------------- the change


@dataclass(frozen=True)
class Draft:
    """The change that creates the campaign, before anything of it is stored.

    ``patch`` names each logo and campaign image by its key in the file. ``adds`` are
    ``(picture, slug)`` for the hosted files that this site doesn't have, ``images``
    the logos and campaign images by key, and ``full`` says that Hosted files has no
    room for the first. ``left`` are lines about what the modules chosen leave out.
    ``written`` and ``usual`` count the texts from last year and those in this
    release's words.
    """

    patch: list
    adds: tuple
    images: dict
    left: tuple
    written: int
    usual: int
    full: bool

    @property
    def digest(self):
        """What this change is, with the files it adds: the same for the same."""
        added = [(slug, one.sha256) for one, slug in self.adds]
        shown = [(key, one.sha256) for key, one in self.images.items()]
        whole = json.dumps([self.patch, added, shown], sort_keys=True)
        return hashlib.sha256(whole.encode()).hexdigest()

    def with_images(self, target, references=None):
        """The patch with each picture's ID, or with one that only has an ID's form,
        to hold the change against the site's rules before anything is stored."""
        patch = deepcopy(self.patch)
        for operation in patch:
            values = operation["values"]
            for places in (
                values.get("branding", {}),
                values.get("artwork", {}).get("images", {}),
            ):
                for place, key in places.items():
                    places[place] = (
                        references[key] if references is not None else _id(target, key)
                    )
        return patch


def _id(target, key):
    """The ID of one thing of the new campaign ``target``, by its key in the file.

    The same again for the same campaign, so Apply makes the change that was reviewed,
    and a schedule of the file finds the email it sends (``text_id``). Emails that one
    change writes stand in the order of their IDs (``email_order``), so the number of
    an invitation or reminder comes first in its ID.
    """
    made, number = uuid5(UUID(target), key), key.rpartition(".")[2]
    if key.startswith("email.") and number.isdecimal():
        place = min(int(number), 0xFFFF).to_bytes(2, "big")
        made = UUID(bytes=place + made.bytes[2:])
    return str(made)


def text_id(campaign_id, key):
    """The record that a text of the file (``email.reminder.2``) became when this
    campaign was created. An edit of the text since has given it another."""
    return _id(str(campaign_id), key)


def made_from_file(campaign):
    """Whether ``campaign`` is a draft that was created from a starting file.

    Every campaign has had a Confirmation email since it was created, and only one that
    came from a file has it under the ID that ``text_id`` gives.
    """
    return (
        campaign is not None
        and campaign.state == "draft"
        and ContentVersion.objects.filter(
            campaign_id=campaign.pk,
            record_id=text_id(campaign.pk, "email.confirmation"),
        ).exists()
    )


def to_check_later(campaign):
    """Whether the page of the kept file still shows what to check in ``campaign``: a
    draft made from it, until go-live deletes the file."""
    return files.waiting() is not None and made_from_file(campaign)


def _hosted(pictures):
    """How the file's hosted files come to this site: ``(slugs, adds, full)``.

    ``slugs`` is the placeholder name here of each file whose name changes. The same
    name with the same bytes is the file that is there. A picture is encoded again when
    it is uploaded, which changes a JPEG's bytes, so the old site's digest counts as
    well. The same name with other bytes gets a free name.
    """
    rows = {row.slug: row for row in HostedFile.objects.all()}
    there = {row.slug for row in stored_files(rows.values())}
    wanted = [one for one in pictures if one.key.startswith("file.")]
    taken = rows.keys() | {one.key[5:] for one in wanted}
    slugs, adds = {}, []
    for one in wanted:
        slug = one.key[5:]
        row = rows.get(slug)
        if row is not None:
            if slug in there and row.sha256 in (one.sha256, one.source_sha256):
                continue
            slugs[slug] = slug = derive_slug(slug, taken)
            taken.add(slug)
        adds.append((one, slug))
    size = sum(row.size for row in rows.values()) + sum(
        len(one.data) for one, _slug in adds
    )
    full = len(rows) + len(adds) > MAX_FILES or size > MAX_LIBRARY_BYTES
    return slugs, tuple(adds), bool(adds) and full


def _renamed(value, slugs):
    """``value`` with the placeholder of each file whose name changes."""
    return FILE_PLACEHOLDER.sub(
        lambda found: placeholder(slugs[found[1]]) if found[1] in slugs else found[0],
        value,
    )


def _content(target, values, texts, slugs):
    """``(records, written)``: the texts of the new campaign, and how many of them a
    person wrote last year.

    A text that was taken away stays away. A page or email that the file says nothing
    about gets this release's default, as in a campaign that starts fresh.
    """
    records, written = [], 0
    for entry in texts:
        if entry["removed"]:
            continue
        if entry["default"]:
            made = default_values(entry["kind"], entry["slot"], campaign_id=target)
        else:
            written += 1
            made = {
                "campaign_id": target,
                "kind": entry["kind"],
                "slot": entry["slot"],
                "subject": entry["subject"],
                "html": _renamed(entry["html"], slugs),
                "text": _renamed(entry["text"], slugs),
            }
        records.append({"id": _id(target, entry["key"]), "values": made})
    said = {(entry["kind"], entry["slot"]) for entry in texts}
    for kind, slot in applicable_slots(values):
        if (kind, slot) not in said:
            made = default_values(kind, slot, campaign_id=target)
            records.append({"id": _id(target, f"{kind}.{slot}"), "values": made})
    return records, written


def _artwork(campaign):
    """The campaign images by their keys and the emails without the banner, without
    what is empty, or no value."""
    artwork = campaign.get("artwork") or {}
    return {name: value for name, value in artwork.items() if value}


def draft(checked, values, look, *, target, parish_id):
    """The ``Draft`` of a campaign with these ``values``, started from a file.

    ``values`` are the form's, complete and canonical; the file adds what the form
    doesn't ask. ``look`` has the parts of last year's look that the person chose, and
    ``parish_id`` is the record that they change.
    """
    setup = checked.setup
    modules, additional = values["modules"], values["additional_information"]
    campaign, texts, left = refit(setup, modules, additional)
    slugs, adds, full = _hosted(checked.pictures)
    values = values | {
        key: value
        for key, value in (
            stored(name, campaign[name])
            for name in (FAMILY_PAGES, FAMILY_BOXES, FAMILY_QUESTIONS)
            if name in campaign
        )
    }
    if "financial" in modules and "financial" in setup["campaign"]["modules"]:
        _key, options = stored("share_options", campaign["share_options"])
        values["share_options"] = [
            row | {"id": _id(target, f"share_option.{number}")}
            for number, row in enumerate(options, 1)
        ]
    if artwork := _artwork(campaign):
        values["artwork"] = artwork
    records, written = _content(target, values, texts, slugs)
    values["content_versions"] = {
        row["values"]["slot"]: row["id"]
        for row in records
        if row["values"]["kind"] == "page"
        and row["values"]["slot"] in LEGACY_PAGE_REFERENCES
    }
    chosen = _chosen(setup["parish"], look)
    patch = [
        *(
            [
                {
                    "operation": "update",
                    "section": "parish",
                    "id": parish_id,
                    "values": chosen,
                }
            ]
            if chosen
            else []
        ),
        {"operation": "add", "section": "campaigns", "id": target, "values": values},
        *({"operation": "add", "section": "content", **row} for row in records),
    ]
    wanted = {*chosen.get("branding", {}).values(), *artwork.get("images", {}).values()}
    images = {one.key: one for one in checked.pictures if one.key in wanted}
    usual = len(records) - written
    return Draft(patch, adds, images, left, written, usual, full)


def _chosen(theirs, look):
    """The parish's values for the parts of last year's look in ``look``. A site that
    chose no colors or date format had the usual ones."""
    values = {
        "palette": theirs["palette"] or TEAL.code,
        "date_format": theirs["date_format"] or dates.DEFAULT,
        "branding": theirs["logos"],
    }
    names = {"logos": "branding"}
    return {names.get(part, part): values[names.get(part, part)] for part in look}


# -------------------------------------------------------------------- the look


@dataclass(frozen=True)
class Part:
    """One part of the look that differs: this site's own and last year's, each as
    ``(code, words)``."""

    name: str
    label: str
    here: tuple
    last_year: tuple


def look_parts(setup, parish, left=()):
    """The parts of the look to choose, those that are the same on both sites left
    out. ``parish`` is the applied parish section's values. What the reader's ``left``
    lines name isn't in this release, so there is nothing of last year's to choose."""
    theirs, formats = setup["parish"], dict(dates.CHOICES)
    colors = [one.get("palette") or TEAL.code for one in (parish, theirs)]
    days = [one.get("date_format") or dates.DEFAULT for one in (parish, theirs)]

    def both(codes, names):
        """Each site's code with the words of its choice."""
        here, there = codes
        return (
            (here, _("This site: %(name)s") % {"name": names[here]}),
            (there, _("Last year: %(name)s") % {"name": names[there]}),
        )

    def differs(codes, label):
        """Whether last year's is another one that this release has."""
        lacking = any(line.label.startswith(f"{label}: ") for line in left)
        return codes[0] != codes[1] and not lacking

    parts = []
    if differs(colors, _("Colors")):
        names = {code: palette.name for code, palette in PALETTES.items()}
        parts.append(Part("palette", _("Colors"), *both(colors, names)))
    if differs(days, _("Date format")):
        parts.append(Part("date_format", _("Date format"), *both(days, formats)))
    if theirs["logos"]:
        parts.append(
            Part(
                "logos",
                _("Logos"),
                (parish["branding"]["large"], _("This site's logos")),
                (None, _("Last year's logos")),
            )
        )
    return tuple(parts)


# ------------------------------------------------------------------ the request


def _graphics(images):
    """Each bundle to stage: ``(the keys of its pictures by label, its graphics)``.
    The logos are one bundle, and each campaign image is one of its own."""
    logos, bundles = {}, []
    for key, one in images.items():
        place, _dot, name = key.partition(".")
        graphic = Graphic(name, "image/png", one.data, one.width, one.height)
        if place == "logo":
            logos[name] = (key, graphic)
        else:
            label = "banner" if name == "banner" else "section"
            bundles.append({label: (key, graphic)})
    return [logos, *bundles] if logos else bundles


def _scrub(root, bundles):
    """Take back what was staged for a request that wasn't recorded. A bundle that
    can't be scrubbed now expires within a day, as any upload does."""
    for bundle_id, owner in bundles:
        try:
            cleanup_branding(root, bundle_id, admit=lambda row: True, actor_id=owner)
        except Exception:  # noqa: BLE001 - the refusal itself is what is raised
            continue


def record(request, service, actor, made, *, target, base, named, send):
    """Store the pictures of the ``Draft`` ``made`` and record its change, or nothing.

    ``base`` is the applied configuration and ``named`` the kept file that ``made`` was
    read from. ``send(patch, prepare)`` records the request
    (``admin_editing.record_intent``) and gives its receipt.
    """
    root, staged, references = media_root(), [], {}
    try:
        for bundle in _graphics(made.images):
            identifier = stage_branding(
                request,
                service,
                root,
                {label: graphic for label, (_key, graphic) in bundle.items()},
                base_digest=base.digest,
                # Its sizes needn't come from one image, so Parish logos opens in
                # the mode that shows each.
                mode="advanced" if len(bundle) > 1 else None,
            )
            staged.append((identifier, actor.identity))
            assets = BrandingAsset.objects.filter(bundle_id=identifier)
            for label, key in assets.values_list("label", "pk"):
                references[bundle[label][0]] = str(key)
        patch = made.with_images(target, references)
        # A refusal of this kind would otherwise come from the installer, once the
        # request is recorded.
        _installable(base, patch, actor)
        return _with_files(root, actor, made.adds, named, patch, send)
    except BaseException:
        _scrub(root, staged)
        raise


def _installable(base, patch, actor):
    """Hold the change against the rules that need the staged pictures."""
    from .request_patch import build_candidate

    made = build_candidate(base, patch, candidate_id=uuid4())
    validate_installation(made.candidate.document(), actor_id=actor.identity)


def _with_files(root, actor, adds, named, patch, send):
    """Record ``patch`` with the hosted files of ``adds`` in its transaction."""
    written = []

    def prepare():
        """Inside the request's transaction, under the work order: the file is still
        the kept one, and its hosted files are there before the texts name them."""
        if not still_kept(named):
            raise replaced()
        for one, slug in adds:
            row = add(root, actor, one, name=one.name, slug=slug)
            written.append(row.pk)

    # The rows are seen by nobody until the transaction ends, so the lock holds off
    # another upload's sweep until then.
    with storage.storage_lock(root) if adds else nullcontext():
        try:
            return send(patch, prepare)
        except BaseException:
            _unwrite(root, written)
            raise


def _unwrite(root, written):
    """Remove the bytes of hosted files whose rows were rolled back. What can't be
    removed now is swept by the next upload, as nothing names it."""
    try:
        kept = set(HostedFile.objects.filter(pk__in=written).values_list("pk"))
        for key in written:
            if (key,) not in kept:
                storage.remove(root, key)
    except (ConfigError, DatabaseError):
        return
