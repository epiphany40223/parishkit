"""The applied versions of each page and email of a campaign (#4402).

Every applied configuration keeps a ``ContentVersion`` row for each text it
holds, and a changed text is a new record with a new ID, whose words never
change afterwards. So a text's versions are its records, each from the first
applied configuration that holds it. Nothing is stored for this: the history is
read from what the configurations keep, and goes when they go.

Which records are one text:

- A page, and the confirmation email, has one text at a time, so its place
  (``slot``) names it, also after it was removed and written again.
- A campaign has several invitations and reminders. One replaced by one other of
  its type in a single change is an edit (``email_order.first_written``, which
  numbers the look-alikes on Pages and emails by the same rule). Never the
  subject: two emails may share one, and an edit may change it. Where one change
  held more than that, no link is guessed and each record starts its own text.
  An email corrected on its schedule is a new email, and the old one stays
  saved (``schedule_email.copy``), so those are two texts.
"""

from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from django.db.models import CharField, F, Func

from parishkit.stewardship.campaigns.family_pages import KEY, own_pages
from parishkit.stewardship.campaigns.models import CampaignConfiguration

from .content_models import ContentVersion
from .email_order import first_written

# The path from a text's row to the activation of the configuration that holds it.
_APPLIED = "configuration__configurationactivation__"


class Digest(Func):
    """A text's SHA-256 by PostgreSQL itself.

    Django's own ``SHA256`` calls the pgcrypto extension, which no
    installation has.
    """

    template = "encode(sha256(convert_to(%(expressions)s, 'UTF8')), 'hex')"
    output_field = CharField()


@dataclass(frozen=True)
class Version:
    """One applied version of a text; ``authority`` says who may be named."""

    id: str
    configuration_id: UUID
    kind: str
    slot: str
    subject: str | None
    applied_at: datetime
    # When the next version was applied; None for the newest. A page's text may
    # have been removed before that, so this isn't the end of its use.
    replaced_at: datetime | None = None
    actor_id: UUID | None = None
    # The change request's: "admin", or an operator's on the server. None
    # for the configuration that the site started with.
    authority: str | None = None
    # What the reader would see change: a digest of the HTML and of the plain
    # text, so that no text is read for the list.
    words: tuple = ()

    @property
    def by_operator(self):
        """Whether a server operator's command applied it, not a portal user."""
        return self.authority is not None and self.authority != "admin"


def read_versions(campaign_id, sequence):
    """Each record of the campaign as it was first applied, oldest first.

    One statement, whatever the number of configurations. ``sequence`` is the
    activation of the campaign's own retained configuration: nothing applied
    after it is this campaign's. A configuration that was prepared and never
    applied has no activation, so its texts are left out.
    """
    held = ContentVersion.objects.filter(
        campaign_id=campaign_id, **{f"{_APPLIED}sequence__lte": sequence}
    )
    # The inner read touches no text; only the rows it chooses are digested.
    first = (
        held.order_by("record_id", f"{_APPLIED}sequence")
        .distinct("record_id")
        .values("pk")
    )
    rows = (
        ContentVersion.objects.filter(pk__in=first)
        .annotate(html_digest=Digest("html"), text_digest=Digest("text"))
        .order_by(f"{_APPLIED}sequence", "record_id")
        .values_list(
            "record_id",
            "configuration_id",
            "kind",
            "slot",
            "subject",
            f"{_APPLIED}created_at",
            f"{_APPLIED}request__actor_id",
            f"{_APPLIED}request__authority",
            "html_digest",
            "text_digest",
        )
    )
    return [
        Version(
            str(record),
            configuration,
            kind,
            slot,
            subject,
            applied_at,
            actor_id=actor,
            authority=authority,
            words=(html, text),
        )
        for (
            record,
            configuration,
            kind,
            slot,
            subject,
            applied_at,
            actor,
            authority,
            html,
            text,
        ) in rows
    ]


def text_key(kind, slot, record_id, places):
    """What names one text among the campaign's records (the module's docstring)."""
    if kind == "page" or slot == "confirmation":
        return kind, slot
    return kind, places.get(record_id, record_id)


def texts_of(versions, places):
    """Each text's versions, oldest first, by ``text_key``.

    ``versions`` are ``read_versions``'s, ``places`` ``first_written``'s. A
    record with the words and subject of the one before it (removed, then
    written again) is no new version: the text keeps the earlier time and
    person, under the later record's ID, which is the one in force.
    """
    texts = {}
    for version in versions:
        key = text_key(version.kind, version.slot, version.id, places)
        kept = texts.setdefault(key, [])
        if kept:
            last = kept[-1]
            if (last.subject, last.words) == (version.subject, version.words):
                kept[-1] = replace(
                    last, id=version.id, configuration_id=version.configuration_id
                )
                continue
            kept[-1] = replace(last, replaced_at=version.applied_at)
        kept.append(version)
    return texts


def changed_since(version_id, campaign_id, slot, record_id, current):
    """Whether ``record_id`` is an earlier text of an email the campaign still has.

    ``version_id`` is the applied configuration being read, and ``current`` the IDs
    of its emails of the type ``slot``. An ID that was never applied for this
    campaign as such an email, or whose email was deleted, is none (#4493). The
    history is read only for an ID the campaign knew.
    """
    record_id = str(record_id)
    if not ContentVersion.objects.filter(
        campaign_id=campaign_id, kind="email", slot=slot, record_id=record_id
    ).exists():
        return False
    places = first_written(version_id, campaign_id)
    key = text_key("email", slot, record_id, places)
    return record_id in places and any(
        text_key("email", slot, other, places) == key for other in current
    )


def version_values(campaign_id, version):
    """One version's stored values, as a configuration's document holds them."""
    row = ContentVersion.objects.get(
        campaign_id=campaign_id,
        configuration_id=version.configuration_id,
        record_id=version.id,
    )
    return {
        "campaign_id": str(campaign_id),
        "kind": row.kind,
        "slot": row.slot,
        "subject": row.subject,
        "html": row.html,
        "text": row.text,
    }


def last_titles(campaign_id, sequence):
    """The last title of every own page the campaign ever had, by its slot.

    A deleted page is in no current value, and its ID is never given again.
    Only the pages' design is read of each applied configuration.
    """
    path = "configuration__configurationactivation__sequence"
    titles = {}
    for design in (
        CampaignConfiguration.objects.filter(
            record_id=campaign_id, **{f"{path}__lte": sequence}
        )
        .order_by(path)
        .values_list(F(f"values__{KEY}"), flat=True)
    ):
        titles |= own_pages({KEY: design})
    return titles
