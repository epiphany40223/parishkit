"""Render real pause/resume/closed templates with nonprivate sample projections."""

from types import SimpleNamespace as Value
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.change_waits import EarlierChange, MailWait
from parishkit.stewardship.accounts.delivery_control_commands import (
    CAUTIONS,
    COVERAGE_LABELS,
    resolution_choices,
)
from parishkit.stewardship.accounts.delivery_control_views import DONE
from parishkit.stewardship.help import rendering

HELP_PAGE = "/page-help/delivery-control"
# Why a preview or a confirmation was refused, as the view passes it (#4450).
REFUSALS = {
    "changed": {"outdated": "The numbers changed, so nothing was sent."},
    "busy": {"site_busy": {"message": "Another change is applied.", "fix": "Wait."}},
    "resume": {"resume_refused": [{"kind": "unknown", "count": 2}]},
    "sender": {
        "sender_check_refused": True,
        "health": {"ready": False, "required": True, "trouble": "test_failed"},
    },
}


def components(context, admin):
    """Keep browser checks independent of costly database and provider startup."""
    inventory = {
        "queued": 1234,
        "held": 1234,
        "submitting": 1,
        "unknown": 2,
        "stranded": 3,
        # Failed before they were sent, two of them held (#3741).
        "failed": 2,
        "failed_held": 2,
        # Daily reports still have mail being handed over or uncertain, so
        # Cancel cannot take them (#563); receipts and weekly reports can.
        "types": {
            kind: {"queued": 1234, "held": 1234, "submitting": 0, "unknown": 0}
            | ({"submitting": 1, "unknown": 2} if kind == "daily_digest" else {})
            | ({"failed": 2, "failed_held": 2} if kind == "receipt" else {})
            for kind in ("receipt", "daily_digest", "weekly_digest")
        },
    }
    values = context | {
        "admin_chrome": admin,
        "available": True,
        # The preview panels' cautions and coverage labels, as page() gives.
        "cautions": CAUTIONS,
        "coverage_labels": COVERAGE_LABELS,
        "inventory": inventory,
        # A sender check is required (#1288) and has not passed.
        "health": {"ready": False, "required": True, "trouble": "test_failed"},
        "next_due": {"at": context["deadline"].isoformat(), "count": 2},
        "control_token": "synthetic-pause-preview",
    }
    responses = {}
    # Closed-campaign resolution variants (#563): the provider and sender
    # check passed; nothing but stranded Family mail held (only Clear); the
    # same with an uncertain email; and held reports that all have uncertain
    # mail before the check: nothing can be resolved yet in the last two.
    counts = {"queued": 0, "held": 0, "submitting": 0, "unknown": 0}
    stranded = counts | {"held": 3, "stranded": 3, "types": {}}
    made = EarlierChange(context["server_now"], url="/configuration/requests/1/")
    waiting = MailWait(1, "/mail/sent/1/", earlier=made)
    late = MailWait(known=False, earlier=made, overdue=True)
    ready = {
        "health": {"ready": True},
        "inventory": inventory | {"types": {"receipt": counts | {"held": 5}}},
    }
    variants = {
        # An ordinary pause needs no sender check (#1288); after a provider
        # failure Resume waits for one, shown unavailable with its reason.
        "resume": {"health": {"ready": True, "required": False}},
        "resume-check": {},
        # Emails to settle first (#4111): unavailable, with the reason and a link.
        "resume-blocked": {
            "health": {"ready": True, "required": False},
            "resume_blocks": [{"kind": "unknown", "count": 2}],
        },
        # A correction that was not applied, and one that still isn't (#4122).
        "resume-lost": {
            "health": {"ready": True, "required": False},
            "lost_changes": [made],
            "resume_change": late,
        },
        # A release waits for a change to the email; Cancel stays (#4122).
        "resolve-waits": ready | {"release_change": waiting},
        "resolve-late": ready | {"release_change": late},
        "resolve-ready": {
            "health": {"ready": True},
            "inventory": inventory
            | {
                "types": {
                    "receipt": counts | {"held": 5},
                    "daily_digest": counts | {"held": 4, "submitting": 1},
                    "weekly_digest": counts,
                },
            },
        },
        "resolve-stranded": {"inventory": stranded},
        "resolve-blocked": {"inventory": stranded | {"unknown": 1}},
        "resolve-stuck": {
            "inventory": inventory
            | {
                "types": {
                    "daily_digest": counts | {"held": 4, "unknown": 1},
                    "weekly_digest": counts | {"held": 2, "submitting": 1},
                },
            },
        },
    }
    for variant in (values, *variants.values()):
        current = variant.get("inventory", inventory)
        proof = variant.get("health", values["health"])
        change = variant.get("release_change")
        waits = change is not None and not change.overdue
        variant["resolution"] = resolution_choices(current, proof, waits=waits)
    # A Testing pause and resume (#531): no sender check (ready exactly while
    # paused), no recovery panels, and a Resume that releases everything.
    testing = {"testing": True, "health": {"ready": True, "required": False}}
    variants["testing-pause"] = testing | {"health": {"ready": False}}
    variants["testing-resume"] = testing
    for action in ("pause", "resolve", *variants):
        campaign = Value(
            pk=UUID(int=62),
            active_configuration=Value(name="Annual campaign"),
            delivery_paused=not action.endswith("pause"),
            pause_reason="Review sender settings",
            paused_at=context["server_now"],
        )
        resumes = action.endswith("resume") or action.startswith("resume")
        selection = {
            "plan": "testing"
            if action == "testing-resume"
            else "before_start"
            if resumes
            else "closed",
            "decision": "cancel",
            "types": ["receipt", "weekly_digest"],
            "coverage": {"receipt": {"items": 1234, "daily_ranges": 0}},
        }
        shown = (
            values
            | variants.get(action, {})
            | {
                "campaign": campaign,
                "resume_available": resumes,
                "resolve_available": action.startswith("resolve"),
                "preview": {
                    "action": "resolve"
                    if action.startswith("resolve")
                    else action.removeprefix("testing-"),
                    "reason": "Inspect delivery",
                    "selection": selection,
                    "inventory": inventory,
                },
            }
        )
        responses[f"/delivery-{action}"] = (
            "text/html",
            render_to_string("stewardship/delivery-control.html", shown),
        )
        if action == "pause":
            # #3196: the pause page drawn again with its Help control.
            helped = admin | {"page_help": rendering.topic_url("pause-and-resume-mail")}
            responses[HELP_PAGE] = (
                "text/html",
                render_to_string(
                    "stewardship/delivery-control.html",
                    shown | {"admin_chrome": helped},
                ),
            )
    # The page after a confirmed pause or resume (#4422), or a resolution of some
    # or the last held messages (#4439): its address's mark draws the line, and the
    # address without it, which a reload asks for, none.
    for name, done, paused in (
        ("pause", "pause", True),
        ("resume", "resume", False),
        ("resolve", "resolve", True),
        ("resolve-last", "resolve", False),
    ):
        campaign = Value(
            pk=UUID(int=62),
            active_configuration=Value(name="Annual campaign"),
            delivery_paused=paused,
            pause_reason="Review sender settings",
            paused_at=context["server_now"],
        )
        after = (
            values
            | variants["resolve-ready" if done == "resolve" else "resume"]
            | {
                "campaign": campaign,
                "resume_available": done == "pause",
                "resolve_available": done == "resolve" and paused,
            }
        )
        for query, said in ((f"?{DONE[done]}", done), ("", None)):
            responses[f"/delivery-after-{name}{query}"] = (
                "text/html",
                render_to_string(
                    "stewardship/delivery-control.html", after | {"done": said}
                ),
            )
        if name != "pause":
            continue
        # The page drawn again by a refused preview or confirmation (#4450).
        for refused, extra in REFUSALS.items():
            responses[f"/delivery-refused-{refused}"] = (
                "text/html",
                render_to_string("stewardship/delivery-control.html", after | extra),
            )
    return responses
