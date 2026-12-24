"""New Members whom Staff entered and the Family's form does not list yet (#3738).

From the moment Staff mark a New Member Entered by hand, the form leaves the
person out (``reviewed.census_entries``), and the next ParishSoft refresh brings
them as a Member. In between, the page for adding people names them, so that the
Family neither misses them nor adds them again (parishioner portal spec,
"Proposed Members").

Nothing here is an answer: it is not in the baseline, a shown item or a Submit.
"""

from typing import NamedTuple

from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.source.models import SourceSnapshot
from parishkit.stewardship.workflows.models import RefreshCheckStart

from .effective import ENTERED_EXECUTIONS
from .models import AddedMemberLink, ProposalResolution, ProposedChange, Submission
from .refresh_checks import start_row

# What the page says of each, as the Thank You page's notes do (``stale``).
WORDS = (
    "The parish has added {} to its records. This form will list them soon; you "
    "don't need to add them again."
)


class Entered(NamedTuple):
    """One New Member marked Entered by hand.

    ``name`` is as the Family typed it. ``member`` is the ParishSoft Member they
    became: the Member DUID that Staff gave, or the one a refresh linked; None
    when nobody knows. ``overdue`` is whether as many full refreshes have ended
    since the mark as Not seen in ParishSoft takes. ``household`` are the Members
    the Family had when it added the person.
    """

    name: str
    member: str | None = None
    overdue: bool = False
    household: frozenset = frozenset()


def still_awaited(people, listed):
    """The names of the ``people`` (each an ``Entered``) to tell the Family about.

    ``listed`` are the Members the form lists. A person whose DUID is known has
    arrived when that Member is listed. For the others, the Members who are new
    since the Family added the person, and are nobody else's, are counted: with
    one for each person added to that same household, all of those have arrived.
    With fewer, nobody knows who is missing, so each stays named. People added at
    other times are counted apart: a later one's household already has those who
    arrived before, so their arrival is not among the new Members.
    """
    known = {person.member for person in people if person.member}

    def arrived(person):
        """Whether the form already lists ``person`` as a Member."""
        if person.member:
            return person.member in listed
        alike = sum(
            other.member is None and other.household == person.household
            for other in people
        )
        return len(listed - known - person.household) >= alike

    return [
        person.name for person in people if not person.overdue and not arrived(person)
    ]


def _households(prior):
    """The Members the Family had when it first added each New Member, by local id."""
    seen, found = set(), {}
    for members, added in (
        Submission.objects.filter(
            family_id=prior.family_id,
            campaign_id=prior.campaign_id,
            mode=prior.mode,
            rehearsal_epoch_id=prior.rehearsal_epoch_id,
            family_version__lte=prior.family_version,
        )
        .order_by("family_version")
        .values_list("answers__members", "answers__proposed_members")
    ):
        seen.update(members or ())
        for key in added or ():
            found.setdefault(key, frozenset(seen))
    return found


def _overdue_since():
    """The end of the full refresh that makes an earlier mark Not seen, or None.

    The same number of full refreshes as Not seen in ParishSoft takes (two),
    counted from the refreshes themselves: a mark without a Member DUID gets no
    refresh check. The number stays when that flag is turned off.
    """
    after = (start_row() or RefreshCheckStart()).not_seen_after
    ended = list(
        SourceSnapshot.objects.filter(kind="full", promoted_at__isnull=False)
        .order_by("-promoted_at")
        .values_list("promoted_at", flat=True)[:after]
    )
    return ended[-1] if len(ended) == after else None


def members_on_the_way(prior, member_duids):
    """A line for each entered New Member not listed yet, in the order added.

    ``prior`` is the Family's latest response and ``member_duids`` the Members
    its form lists. Only a person's newest change counts, so somebody the Family
    took off since is not named. One query for a Family with nobody entered.
    """
    require_work_order()
    if prior is None:
        return []
    newest = (
        ProposedChange.objects.filter(
            submission__family_id=prior.family_id,
            submission__campaign_id=prior.campaign_id,
            submission__mode=prior.mode,
            submission__rehearsal_epoch_id=prior.rehearsal_epoch_id,
            submission__family_version__lte=prior.family_version,
            entity_kind="proposed_member",
            field="new_member",
        )
        .order_by("entity_key", "-submission__family_version")
        .distinct("entity_key")
    )
    rows = [
        row
        for row in newest
        if row.execution in ENTERED_EXECUTIONS and row.submitted_value is not None
    ]
    if not rows:
        return []
    # The last mark of each: a corrected Member DUID is a mark of its own.
    marks = {
        mark.proposal_id: mark
        for mark in ProposalResolution.objects.filter(
            proposal__in=rows, action="entered"
        ).order_by("expected_version")
    }
    links = dict(
        AddedMemberLink.objects.filter(family_id=prior.family_id).values_list(
            "proposed_key", "member_key"
        )
    )
    since, households = _overdue_since(), _households(prior)
    people = []
    for row in rows:
        mark = marks.get(row.pk)
        given = str(mark.member_duid) if mark and mark.member_duid else None
        linked = links.get(row.entity_key)
        people.append(
            Entered(
                " ".join(
                    row.submitted_value[part].strip()
                    for part in ("first_name", "last_name")
                ),
                member=linked or given,
                # A link says that a refresh listed the person once.
                overdue=bool(
                    linked or mark is None or (since and since > mark.created_at)
                ),
                household=households.get(row.entity_key, frozenset()),
            )
        )
    listed = frozenset(map(str, member_duids))
    return [WORDS.format(name) for name in still_awaited(people, listed)]
