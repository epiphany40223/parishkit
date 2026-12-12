"""Synthetic Family and user timelines for the timeline tests."""

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

from parishkit.stewardship.accounts.user_timelines import (
    Person,
    UserTimeline,
    audit_lines,
    email_lines,
    ordered,
    role_changes,
    summarize,
)
from parishkit.stewardship.reports.timeline_views import Identity
from parishkit.stewardship.reports.timelines import (
    Email,
    Engagement,
    Submitted,
    Timeline,
    events,
    summary,
)

from .response_samples import START

CAMPAIGN = SimpleNamespace(
    pk=UUID(int=477), active_configuration=SimpleNamespace(name="Sample campaign")
)


FAMILY = UUID(int=6)


MINUTE = timedelta(minutes=1)


INVITATION = Email(UUID(int=1), "initial", "Invitation", "delivered", START, START)


REMINDER = Email(
    UUID(int=2), "reminder", "Reminder 1", "delivery_unknown", START + 60 * MINUTE
)


RECEIPT = Email(
    UUID(int=3),
    "receipt",
    "Submission receipt",
    "delivered",
    START + 90 * MINUTE,
    START + 91 * MINUTE,
)


FIRST = Submitted(UUID(int=10), START + 30 * MINUTE, no_receipt=True)


SECOND = Submitted(UUID(int=11), START + 90 * MINUTE, RECEIPT)


ENGAGEMENT = Engagement(
    START + 25 * MINUTE, "ministry", START + 28 * MINUTE, START + 92 * MINUTE
)


IDENTITY = Identity(1234, "Adams, Ann", 101, "ABCD-EFGH", True, "deliverable")


TIMELINE = Timeline(
    summary([INVITATION, REMINDER, RECEIPT], [FIRST, SECOND]),
    events([INVITATION, REMINDER, RECEIPT], [FIRST, SECOND], engagement=ENGAGEMENT),
    ENGAGEMENT,
)


USER = UUID(int=1866)


PERSON = Person(USER, "ann@example.org", "Adams, Ann", "staff")


# Three activated configurations: the user was added as a Ministry leader,
# made Staff, then removed.
CONFIGURATIONS = [UUID(int=number) for number in (1, 2, 3, 4)]


ACTIVATIONS = [
    (configuration, START + number * MINUTE)
    for number, configuration in enumerate(CONFIGURATIONS)
]


def email(number, purpose, state, *, mode="production", finished=True):
    """One outbox row as the email read gives it."""
    created = START + number * MINUTE
    return {
        "id": UUID(int=number),
        "purpose": purpose,
        "mode": mode,
        "state": state,
        "created_at": created,
        "finished_at": created + MINUTE if finished else None,
    }


def timeline(count=3):
    """A timeline of ``count`` sign-ins plus one email, one role change and
    one page view (listed only under Pages viewed)."""
    lines = ordered(
        [
            *role_changes(ACTIVATIONS[:1], {CONFIGURATIONS[0]: "staff"}),
            *audit_lines(
                [
                    *(
                        (START + number * MINUTE, "admin_login", None)
                        for number in range(count)
                    ),
                    (START + MINUTE / 2, "family_directory_viewed", None),
                ]
            ),
            *email_lines([email(9, "daily_digest", "delivered")]),
        ]
    )
    rows = [(line.at, "admin_login", None) for line in lines if line.kind == "sessions"]
    return UserTimeline(
        PERSON,
        summarize(rows, [email(9, "daily_digest", "delivered")], ("Choir",)),
        lines,
        ({"id": UUID(int=77), "disabled": False},),
    )
