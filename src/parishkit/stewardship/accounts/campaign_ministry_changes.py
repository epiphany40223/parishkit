"""A live campaign's Ministry change: what may be added, its impact and audit.

A live campaign's structural settings are locked, except its Ministry
selections (#342, ``campaigns/live_ministries``). Campaign settings leaves the
Ministry list open while the campaign is scheduled or active (#1119) and
reviews a change of it in the shared review dialog. Its review counts what a
change touches, and confirming it records an ordinary configuration request
plus an audit event naming the Administrator, the selections before and after,
and the Ministries added and removed. Nothing here deletes or rewrites an
answer: a removed Ministry's requests stay in reports and follow-up, marked as
no longer in the campaign, and show unmarked again if it is added back.
"""

from django.utils import timezone

from parishkit.stewardship.audit.schemas import Action, ActorKind
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.active_roles import inactive_keys
from parishkit.stewardship.responses.models import FamilyFormBaseline, Submission
from parishkit.stewardship.source.version_models import SnapshotMinistry, SnapshotRoster
from parishkit.stewardship.workflows.followup import set_aside
from parishkit.stewardship.workflows.models import MinistryRequest

# A live Ministry change's previews are signed apart from the page's other
# changes, so only they carry and record the audit companion (``audit``).
SALT = "stewardship-live-ministries-preview-v1"
# Request states that still need Staff follow-up, as in Ministry follow-up.
OPEN_REQUEST_STATES = ("new", "assigned", "in_progress")


def listed(source):
    """The DUIDs (strings) in the current ParishSoft catalog; none without one."""
    if source is None or source.snapshot_id is None:
        return set()
    return {
        str(int(row.source_key))
        for row in SnapshotMinistry.objects.filter(
            snapshot_id=source.snapshot_id
        ).select_related("payload")
        if row.payload.payload.get("catalog_present") is True
    }


def addable(choices, source, selected):
    """Keep current selections plus Ministries ParishSoft still lists.

    The settings catalog offers every snapshot Ministry, even one marked
    "Not in ParishSoft data". The installer and SQL refuse to add such a
    Ministry to a live campaign, so the live list never offers it.
    """
    keep = listed(source) | {str(duid) for duid in selected}
    return [row for row in choices if row[0] in keep]


def impact(campaign, duids):
    """What changing these Ministries touches: open forms and retained answers.

    Every open Family form lists every offered Ministry, so the number of
    Families with a form open now is the same for each changed Ministry. Their
    Submit leaves out a Ministry removed meanwhile (#3371). Per Ministry,
    ``answers`` counts current join and stop requests (not ones a Family later
    replaced or withdrew, or set aside with an ignored New Member, #3307), and
    ``open`` those still awaiting Staff follow-up.
    """
    open_forms = (
        FamilyFormBaseline.objects.filter(
            family__campaign_id=campaign.pk,
            mode="live",
            state="open",
            expires_at__gt=timezone.now(),
        )
        .values("family_id")
        .distinct()
        .count()
    )
    requests = MinistryRequest.objects.filter(
        submission__campaign_id=campaign.pk,
        submission__mode="live",
        ministry_duid__in=duids,
    ).exclude(state__in=("cancelled", "superseded"))
    counts = {duid: {"answers": 0, "open": 0} for duid in duids}
    rows = list(requests.values_list("pk", "entity_kind", "ministry_duid", "state"))
    aside = set(set_aside([pk for pk, kind, *_ in rows if kind == "proposed_member"]))
    for pk, _, duid, state in rows:
        if pk not in aside:
            counts[duid]["answers"] += 1
            counts[duid]["open"] += state in OPEN_REQUEST_STATES
    return open_forms, counts


def renewals_missed(campaign, added, source):
    """Whether Memberships to renew leaves out answers for an ``added`` Ministry.

    That report reads a Family's responses under the configuration each was
    submitted with, so a Family none of whose forms had the Ministry gets no row
    for it (#4079, #4263). True when some Family's live responses all lack one
    that has a membership with an end date in the current ParishSoft data
    (``source``): a parish whose memberships never end has none to renew.
    """
    from parishkit.stewardship.reports.renewals import form_settings, held

    if not added or source is None or source.snapshot_id is None:
        return False
    families = {}
    for family, configuration in (
        Submission.objects.filter(campaign_id=campaign.pk, mode="live")
        .order_by()
        .values_list("family_id", "configuration_id")
        .distinct()
    ):
        families.setdefault(family, set()).add(configuration)
    forms = form_settings(campaign.pk, set().union(*families.values()))
    # What each Family was asked about. Most have the same forms: look once.
    asked = [
        frozenset().union(*(forms[form][0] for form in used if form in forms))
        for used in {frozenset(used) for used in families.values()}
    ]
    lacking = [
        str(duid) for duid in added if any(str(duid) not in shown for shown in asked)
    ]
    if not lacking:
        return False
    rows = SnapshotRoster.objects.filter(
        snapshot_id=source.snapshot_id, payload__ministry_key__in=lacking
    ).select_related("payload")
    memberships = held(
        [row.payload.payload for row in rows],
        inactive_keys(campaign.active_configuration.values),
        upcoming=True,
    )
    return any(membership.end is not None for membership in memberships.values())


def review(campaign, names, before, after, source):
    """The impact review of changing ``before`` to ``after`` (sorted DUIDs).

    ``names`` maps each offered DUID (a string) to its display name, and
    ``source`` is the promoted ParishSoft data the configuration can use, or
    None. Returns the Ministries to add and to remove, each with its counts,
    whether one to remove can't be added back (``listed``), whether one to add
    has memberships that Memberships to renew leaves out (``renewals_missed``),
    the Families with a form open now, and the audit companion the signed
    preview carries.
    """
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    open_forms, counts = impact(campaign, added + removed)

    def rows(duids):
        """One review row per changed Ministry, with its display name and counts."""
        return [
            {"duid": duid, "name": names.get(str(duid), duid), **counts[duid]}
            for duid in duids
        ]

    return {
        "added": rows(added),
        "removed": rows(removed),
        "no_way_back": bool(removed) and not {*map(str, removed)} <= listed(source),
        "renewals_missed": renewals_missed(campaign, added, source),
        "open_forms": open_forms,
    }, {
        "campaign_id": str(campaign.pk),
        "before": list(before),
        "after": list(after),
        "added": added,
        "removed": removed,
    }


def audit(request, extra):
    """Record who asked for which change, in the request's own transaction."""
    record_action(
        Action.CAMPAIGN_MINISTRIES_REQUESTED,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=request.actor_id,
        subject_id=request.pk,
        campaign_id=extra["campaign_id"],
        current_parish=True,
        context={
            "previous_ministry_duids": extra["before"],
            "ministry_duids": extra["after"],
            "added_ministry_duids": extra["added"],
            "removed_ministry_duids": extra["removed"],
        },
    )
