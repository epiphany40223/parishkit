"""Render the real Restore review template with sample states (#537).

The page is served at its real address, so the answers to its POSTs (at the
same address in the real app) are swapped in place by ui-v1.js; the browser
test routes each POST, by its action, to one of these answers.
"""

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import restore_review_views
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.campaigns.restore_review import HeldGroup, ReviewState
from parishkit.stewardship.help import control

PAGE = "/admin/maintenance"
LISTED = "/restore-review-listed"
GROUP_PREVIEW = "/restore-review-group-preview"
SETTLED = "/restore-review-settled"
RELEASE_PREVIEW = "/restore-review-release-preview"
# A release preview refused because the session ended meanwhile (#1547).
SIGNED_OUT = "/restore-review-signed-out"
CHANGED = "/restore-review-changed"
SUPERSEDED = "/restore-review-superseded"
RESEND_PREVIEW = "/restore-review-resend-preview"
# Held emails found earlier, with no step outcome shown.
REVIEWING = "/restore-review-reviewing"
# "Send these again" unavailable on each send, with its reason; one send's
# schedule was removed (no due time).
BLOCKED = "/restore-review-blocked"
INERT_PREVIEW = "/restore-review-inert-preview"
# The page before anything was found, in Testing (nothing is ever held).
TESTING = "/restore-review-testing"
# In Production with no current campaign: nothing to decide either (#3961).
NO_CAMPAIGN = "/restore-review-no-campaign"
# Nothing needs a hold, but a campaign change is still running (#1331).
RELEASE_BLOCKED = "/restore-review-release-blocked"
# The other refused steps (#3119): a send an earlier restore still holds, a
# request that could not be read, a session that ended at a send's decision,
# and a release refused while emails need a hold or a campaign change runs.
HELD_ELSEWHERE = "/restore-review-held-elsewhere"
INVALID = "/restore-review-invalid"
DECISION_SIGNED_OUT = "/restore-review-decision-signed-out"
RELEASE_NEEDS_HOLDS = "/restore-review-release-needs-holds"
RELEASE_REFUSED = "/restore-review-release-refused"

INVITATION = UUID(int=537)
ADMINISTRATOR = Principal(UUID(int=1), frozenset({"administrator"}))
REMINDER = UUID(int=538)


def review_chrome(admin):
    """An Administrator's chrome during a review, from the ordinary one.

    As ``admin_context._review_chrome`` builds it (#3961): the menu's one
    entry is Restore review, no Help in the sidebar's foot, since the help
    centre is closed, no counts, and the review's notice links the release.
    The page's own Help control opens Held emails' Restore review section
    (#3196), as control.page_help gives an Administrator.
    """
    match = SimpleNamespace(url_name="maintenance", namespace="admin", kwargs={})
    return admin | {
        "admin": False,
        "home_url": PAGE,
        "home_label": "Restore review",
        "home_current": True,
        "sections": [],
        "breadcrumbs": [],
        "background": None,
        "testing": False,
        "restored": True,
        "review_url": f"{PAGE}#restore-release",
        "help_url": None,
        "page_help": control.page_help(ADMINISTRATOR, match, "maintenance"),
    }


def review(now, *, groups=(), mode="production", needed=0, campaign=True):
    """A review of a backup taken 14 hours before the restore."""
    return ReviewState(
        restore_id=UUID(int=1),
        runtime_version=12,
        backup_at=now - timedelta(hours=15),
        restored_at=now - timedelta(hours=1),
        mode=mode,
        campaign_name="2054 Stewardship" if campaign else None,
        campaign_state="active" if campaign else None,
        listed=bool(groups),
        groups=tuple(groups),
        in_flight=2 if groups else 0,
        needed=needed,
    )


def components(context, admin):
    """The page, and each answer its steps get."""
    now = context["server_now"]
    found = (
        # Two of the invitations are for Families that cannot be emailed now.
        HeldGroup(
            INVITATION, "initial", now - timedelta(days=4), unreviewed=12, reachable=10
        ),
        HeldGroup(
            REMINDER, "reminder", now - timedelta(hours=3), unreviewed=40, reachable=40
        ),
    )
    settled = (
        HeldGroup(INVITATION, "initial", now - timedelta(days=4), assumed=12),
        found[1],
    )
    inert = (HeldGroup(INVITATION, "initial", now - timedelta(days=4), unreviewed=3),)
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
    chrome = review_chrome(admin)

    def page(state, release_refusal="", **step):
        """The page as the view renders it after one step.

        ``step["panel"]`` names the panel whose control was used (held emails
        or release), where the view draws the step's outcome, and
        ``release_refusal`` is the view's ``release_refusal()`` answer.
        """
        refusal = "needs_holds" if state.needed else release_refusal
        # A refused step carries the status the view answers it with, which
        # picks its notice's level (#3186).
        if "refused" in step:
            step["status"] = restore_review_views._REFUSALS[step["refused"]]
        values = {
            "review": state,
            "step": step,
            "release_ready": not refusal,
            "release_refusal": refusal,
            "page_url": PAGE,
        }
        return (
            "text/html",
            render_to_string(
                "stewardship/restore-review.html",
                context
                | {"admin_chrome": chrome | {"testing": state.mode == "testing"}}
                | values,
            ),
        )

    return {
        # Before anything is found: 52 emails still need a hold.
        PAGE: page(review(now, needed=52)),
        TESTING: page(review(now, mode="testing")),
        NO_CAMPAIGN: page(review(now, campaign=False)),
        LISTED: page(review(now, groups=found), listed=52, panel="emails"),
        GROUP_PREVIEW: page(
            review(now, groups=found), group=found[0], group_action="assume"
        ),
        # Every undecided hold of this send would send nothing now.
        INERT_PREVIEW: page(
            review(now, groups=inert), group=inert[0], group_action="resend"
        ),
        SETTLED: page(review(now, groups=settled), settled=12, panel="emails"),
        RELEASE_PREVIEW: page(
            review(now, groups=settled), release=True, key=UUID(int=9), panel="release"
        ),
        # A release preview whose session ended: the refusal after its button.
        SIGNED_OUT: page(
            review(now, groups=found), refused="signed_out", panel="release"
        ),
        RELEASE_BLOCKED: page(review(now, groups=settled), release_refusal="blocked"),
        CHANGED: page(review(now, groups=found), refused="changed", panel="emails"),
        REVIEWING: page(review(now, groups=found)),
        BLOCKED: page(review(now, groups=blocked)),
        RESEND_PREVIEW: page(
            review(now, groups=found), group=found[1], group_action="resend"
        ),
        SUPERSEDED: page(
            review(now, groups=found), refused="superseded", panel="emails"
        ),
        HELD_ELSEWHERE: page(
            review(now, groups=blocked), refused="held_elsewhere", panel="emails"
        ),
        INVALID: page(review(now, groups=found), refused="invalid", panel="emails"),
        DECISION_SIGNED_OUT: page(
            review(now, groups=found), refused="signed_out", panel="emails"
        ),
        RELEASE_NEEDS_HOLDS: page(
            review(now, groups=found, needed=3), refused="needs_holds", panel="release"
        ),
        RELEASE_REFUSED: page(
            review(now, groups=settled),
            release_refusal="blocked",
            refused="blocked",
            panel="release",
        ),
    }
