"""A campaign's saved emails in the order they were first written (#3421).

Two emails of one mail type may share a subject on purpose. The pages that
name emails tell them apart as "(copy 2)", "(copy 3)" in this order
(``schedule_forms.copy_numbers``), so the name says something a person
knows rather than the start of an ID (#878 used that).

Saving an email again replaces its record with a new ID
(``content_forms.revision_patch``), so the record alone says when the email
was last saved, not when it was first written: ordering by it would move
an edited email to the end and renumber it. The order instead follows each
email back through the applied configuration history, where every version
keeps a ``ContentVersion`` row per record: one email of a mail type
replaced by one other in a single version is an edit, and the new record
keeps the old one's place. Every other new record starts its own place,
at that version's position, with its ID breaking a tie between emails
written in one change (a new campaign's defaults).
"""

from collections import defaultdict
from uuid import UUID

from .configuration_models import AppliedConfigurationVersion
from .content_models import ContentVersion
from .schedule_forms import KINDS, email_names

# The place of a record no applied version holds: after every email's.
LAST = float("inf")


def _chain(version_id):
    """The applied configuration versions from the first to ``version_id``.

    Only the active version's own ancestry counts, so a version prepared
    but never applied (a failed activation) never gives an email a place.
    """
    predecessors = dict(
        AppliedConfigurationVersion.objects.values_list("id", "predecessor_id")
    )
    chain = []
    while version_id is not None:
        chain.append(version_id)
        version_id = predecessors.get(version_id)
    return chain[::-1]


def first_written(version_id, campaign_id):
    """Each of the campaign's saved emails' place in writing order, by ID.

    ``version_id`` is the applied configuration being read. A place is a
    ``(version position, record ID)`` pair: the version that first held the
    email (or the email an edit replaced), then that first record's ID.
    """
    held = defaultdict(lambda: defaultdict(set))
    for version, record, slot in ContentVersion.objects.filter(
        campaign_id=campaign_id, kind="email"
    ).values_list("configuration_id", "record_id", "slot"):
        held[version][slot].add(str(record))
    places, before = {}, {}
    for position, version in enumerate(_chain(version_id)):
        now = held.get(version, {})
        for slot in now.keys() | before.keys():
            added = now.get(slot, set()) - before.get(slot, set())
            gone = before.get(slot, set()) - now.get(slot, set())
            if len(added) == len(gone) == 1:
                # One email of the type replaced by one other: an edit,
                # which keeps the email's place.
                places[added.pop()] = places[gone.pop()]
            else:
                places.update((record, (position, record)) for record in added)
        before = now
    return places


def schedulable(records):
    """The invitations and reminders among ``records``, in the same order."""
    return [
        row
        for row in records
        if row["values"]["kind"] == "email" and row["values"]["slot"] in KINDS
    ]


def creation_order(version, campaign_id, records, places=None):
    """``records`` (the campaign's content) with its emails in writing order.

    ``version`` is the applied configuration the records come from. A
    record with no place (a page, or content a change adds before it is
    applied) comes after every email that has one, by ID. ``places`` are
    ``first_written``'s, from a caller that has read them.
    """
    if places is None:
        places = first_written(version.pk, campaign_id)
    return sorted(records, key=lambda row: places.get(row["id"], (LAST, row["id"])))


def latest_first(version, campaign_id, records, places=None):
    """``records`` with the email written last first, for where no schedule names one.

    The usual suggested schedules and the invitation to test
    (``campaign_wizard.invitation_to_test``) take the first of its type here, so
    they agree (#4189). A correction made on a schedule is a new email, written
    after the one it corrects, which stays saved. An email edited in place keeps
    the place of its first text (``first_written``).

    Only a starting file writes several of a type in one change, their IDs in
    last year's writing order. A campaign has one invitation, so its last is the
    corrected one; its reminders are meant to differ, so the first stays first.

    The history is read, in two queries, only when a type has more than one
    email and the caller has not read it (``places``, ``first_written``'s).
    """
    types = [row["values"]["slot"] for row in schedulable(records)]
    if len(types) == len(set(types)):
        return records
    if places is None:
        places = first_written(version.pk, campaign_id)

    def newest(row):
        """The latest version first; within it the last invitation, else the first."""
        position, written = places.get(row["id"], (LAST, row["id"]))
        number = UUID(written).int
        return -position, -number if row["values"]["slot"] == "initial" else number

    return sorted(records, key=newest)


def campaign_email_names(version, campaign_id, added=()):
    """Readable names of the campaign's invitations and reminders, by email ID.

    Every page that names a saved email reads this or the same numbering
    (``schedule_forms.copy_numbers``), so one email has one name everywhere.
    ``version`` is the applied configuration being read; ``added`` are
    content records a change under review adds, which are numbered last, as
    they will be once applied.
    """
    records = [
        row
        for row in (*version.canonical_document["sections"].get("content", []), *added)
        if row["values"]["campaign_id"] == str(campaign_id)
    ]
    return email_names(schedulable(creation_order(version, campaign_id, records)))
