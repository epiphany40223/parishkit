"""The one mapping from a refusal's HTTP status to its notice's level (#3100).

ParishKit's UI-R-025 (refusal levels; Stewardship's application is in its
UX conventions, "Accessibility and client behavior"): a refusal that only
waiting can clear (an outage, 503, or too many
attempts, 429) is the family's warning notice with the warning icon and
``role="status"``; every other refusal is the family's error notice with
the error icon and ``role="alert"``. Its word, icon shape and colour agree
(UI-R-022), and the role agrees with the level, so a screen reader hears a
temporary refusal politely and a failure at once.

Every Admin error page draws its refusal through
``stewardship/components/refusal-notice.html``, which reads its level from
:func:`refusal_level` (the ``refusal_level`` template filter); the Family
error page and the Admin sign-in refusal read the same mapping.
``tests/stewardship/test_refusal_levels.py`` pins it.
"""

from dataclasses import dataclass

# The statuses whose refusal only waiting clears: the service is
# unavailable for now (503) or has had too many requests (429).
TEMPORARY_STATUSES = frozenset({429, 503})


@dataclass(frozen=True)
class RefusalLevel:
    """How a refusal at one level is drawn.

    ``tone`` is the family notice's class suffix (``notice-<tone>``),
    ``icon`` the family sprite's icon (``#i-<icon>``) and ``role`` the
    notice's live-region role.
    """

    temporary: bool
    tone: str
    icon: str
    role: str


WARNING = RefusalLevel(temporary=True, tone="warning", icon="warning", role="status")
ERROR = RefusalLevel(temporary=False, tone="danger", icon="error", role="alert")


def refusal_level(status):
    """The level of a refusal answered with HTTP ``status``.

    A status that is not a temporary one, or none at all, is an error, so a
    page that forgets to pass its status still says something failed.
    """
    return WARNING if status in TEMPORARY_STATUSES else ERROR
