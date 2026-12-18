"""Render the real Held emails template with sample states (#757).

The page is served at its real address, so the answers to its POSTs (at the
same address in the real app) are swapped in place by ui-v1.js; the browser
test routes each POST, by its action, to one of these answers.
"""

from datetime import timedelta
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import restore_review_views
from parishkit.stewardship.campaigns.restore_review import HeldEmails, HeldGroup
from parishkit.stewardship.help import rendering

PAGE = "/admin/mail/held-emails/"
# #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/held-emails"
PREVIEW = "/held-emails-preview"
# The other send's preview: its button is low enough on the page that focus
# returning to it scrolls nothing (#3117).
PREVIEW_SECOND = "/held-emails-preview-second"
SETTLED = "/held-emails-settled"
# A step refused because the session ended meanwhile (#1547).
SIGNED_OUT = "/held-emails-signed-out"
CHANGED = "/held-emails-changed"
# A refused confirm whose send can no longer be confirmed, so its button is
# unavailable: another Administrator decided it, a later reminder overtook
# it, or an earlier restore still holds it. And a request that could not be
# read (#3119).
DECIDED = "/held-emails-decided"
SUPERSEDED = "/held-emails-superseded"
HELD_ELSEWHERE = "/held-emails-held-elsewhere"
INVALID = "/held-emails-invalid"
# "Send these again" unavailable on each send, with its reason.
BLOCKED = "/held-emails-blocked"
# No restore held anything for the current campaign.
NONE = "/held-emails-none"
# A step refused once no send is left to list (its send gone): the page
# still says why (#3360).
NONE_REFUSED = "/held-emails-none-refused"

INVITATION = UUID(int=757)
REMINDER = UUID(int=758)


def components(context, admin):
    """The page, and each answer its steps get."""
    now = context["server_now"]
    held = (
        # Two of the invitations are for Families that cannot be emailed now.
        HeldGroup(
            INVITATION, "initial", now - timedelta(days=4), unreviewed=12, reachable=10
        ),
        HeldGroup(
            REMINDER, "reminder", now - timedelta(hours=3), unreviewed=40, reachable=30
        ),
    )
    settled = (
        HeldGroup(INVITATION, "initial", now - timedelta(days=4), assumed=12),
        held[1],
    )
    blocked = (
        HeldGroup(
            INVITATION,
            "initial",
            now - timedelta(days=4),
            unreviewed=2,
            reachable=2,
            resend_blocked="held_elsewhere",
        ),
        HeldGroup(
            REMINDER, "reminder", None, unreviewed=1, resend_blocked="superseded"
        ),
    )
    chrome = admin | {"sections": [], "breadcrumbs": []}

    def page(groups, blocked_reminders=0, shown_in=chrome, **step):
        """The page as the view renders it after one step, in the Admin
        chrome ``shown_in``."""
        # A refused step carries the status the view answers it with, which
        # picks its notice's level (#3186).
        if "refused" in step:
            step["status"] = restore_review_views._REFUSALS[step["refused"]]
        values = {
            "held": HeldEmails(groups=groups, reminders_blocked=blocked_reminders),
            "step": step,
            "page_url": PAGE,
        }
        return (
            "text/html",
            render_to_string(
                "stewardship/held-emails.html",
                context | {"admin_chrome": shown_in} | values,
            ),
        )

    return {
        PAGE: page(held, 10),
        PREVIEW: page(held, 10, group=held[0], group_action="assume"),
        PREVIEW_SECOND: page(held, 10, group=held[1], group_action="assume"),
        SETTLED: page(settled, settled=12),
        SIGNED_OUT: page(held, 10, refused="signed_out"),
        CHANGED: page(held, 10, refused="changed"),
        DECIDED: page(settled, refused="changed"),
        SUPERSEDED: page(blocked, 2, refused="superseded"),
        HELD_ELSEWHERE: page(blocked, 2, refused="held_elsewhere"),
        INVALID: page(held, 10, refused="invalid"),
        BLOCKED: page(blocked, 2),
        NONE: page(()),
        NONE_REFUSED: page((), refused="invalid"),
        HELP_PAGE: page(
            held, 10, chrome | {"page_help": rendering.topic_url("held-emails")}
        ),
    }
