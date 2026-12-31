"""Limitations (#1685): the review worklist, as the view renders it.

Each fixture path renders the real page through the view's own sorting,
``limitation_worklist.worklist_page`` and the real templates, from placed
answers, so the headings', navigator's and dialogs' POST forms carry exactly
what the production page would. Each test answers a POST with the fixture
page after it, as the view answers with its page redrawn.
"""

from datetime import UTC, datetime
from uuid import UUID

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.help import rendering
from parishkit.stewardship.pipeline import (
    cannot_participate_placement,
    financial_placement,
)
from parishkit.stewardship.reports.limitation_worklist import (
    SORTING,
    WorklistQuery,
    answer_rows,
    at_stage,
    worklist_page,
)
from parishkit.stewardship.reports.limitations import LimitationsQuery
from parishkit.stewardship.web.tables import paginate

CAMPAIGN = UUID(int=90)
# The page's own path: what every heading, navigator, filter and dialog
# posts back to, and what the tests route.
PATH = reverse("admin:limitations_report")
# Batch 2 of #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/limitations-report"
# The answers the tests receive after a decision, and their notices.
ACCEPTED = "/limitations-report-accepted"
ACCEPTED_NOTICE = "The answer of Family DUID 2 accepted. Now at To handle."
# Baker's answer marked Handled, and the page after its undo (#1840).
HANDLED = "/limitations-report-handled"
UNDONE = "/limitations-report-undone"
UNDONE_NOTICE = "The answer of Family DUID 2 sent back to To handle."
# A Family's Cannot contribute financially answer, decided on Pledges.
CONTRIBUTION = "/limitations-report-cannot-contribute"
# The current Testing rehearsal's answers (#3151).
TESTING = "/limitations-report-testing"
# A campaign that doesn't ask about Ministries: Families only (#3895).
NO_MINISTRIES = "/limitations-report-no-ministries"
PLEDGES_LINK = reverse("admin:pledges_to_enter") + "?stage=to_review"


def answer(kind, family, duid, *, member=None, key="", decision=None, when=None):
    """One answer as ``limitations_report`` returns it, placed in its stage."""
    row = {
        "kind": kind,
        "member_key": key,
        "family_name": family,
        "family_duid": duid,
        "family_id": None,
        "submitted_at": when,
        "version": 1 if decision else 0,
        "decision": decision,
        "in_force": bool(decision),
        "decided_by": "staff@example.org" if decision else None,
        "decided_at": when if decision else None,
        "note": "Called <them>" if decision else None,
    }
    if kind != "family":
        row |= {
            "member_name": member,
            "member_duid": int(key) if kind == "member" else None,
            "proposed": kind == "proposed_member",
            "cannot_serve": True,
        }
    row["placement"] = cannot_participate_placement(
        decision=decision, in_force=bool(decision)
    )
    return row


def components(context, admin):
    """The worklist under each choice the tests step through."""
    when = datetime(2026, 9, 20, 12, tzinfo=UTC)
    proposed = str(UUID(int=91))

    def result(accepted=False, handled=False):
        """The report's answers: two Members and two Families (Baker's
        accepted when ``accepted``, marked Handled when ``handled``)."""
        decision = "handled" if handled else "accepted" if accepted else None
        return {
            "metadata": {"name": "Sample campaign"},
            "members": [
                answer("member", "Baker", 2, member="Zed Able", key="7", when=when),
                answer(
                    "proposed_member",
                    "Carter",
                    1,
                    member="Amy Young",
                    key=proposed,
                    when=when,
                ),
            ],
            "families": [
                answer(
                    "family",
                    "Baker",
                    2,
                    decision=decision,
                    when=when,
                ),
                answer("family", "Carter", 1, when=when),
            ],
        }

    def page(
        paging,
        notice=None,
        *,
        data=None,
        chosen=None,
        stage="all",
        testing=False,
        chrome=None,
        no_ministries=False,
    ):
        """Render the worklist with the table sorted as ``paging`` says, from
        ``data`` under the filters ``chosen`` at ``stage``; ``testing`` says
        they are a Testing rehearsal's (#3151). ``chrome``, when given, is the
        Admin chrome in place of the fixture's (``HELP_PAGE``'s);
        ``no_ministries`` says the campaign doesn't ask about Ministries."""
        query = WorklistQuery(stage=stage, limitations=chosen or LimitationsQuery())
        shown, counts = at_stage(answer_rows(data or result()), stage)
        table = paginate(
            shown, paging, carry=list(query.form_values().items()), sorting=SORTING
        )
        worklist, table = worklist_page(
            counts,
            query,
            table,
            PATH,
            mutable=True,
            testing=testing,
            no_ministries=no_ministries,
        )
        return (
            "text/html",
            render_to_string(
                "stewardship/limitations-report.html",
                context
                | {"admin_chrome": chrome or admin}
                | {
                    "worklist": worklist,
                    "table": table,
                    "campaign_id": CAMPAIGN,
                    "query": query,
                    "query_fields": query.form_values(),
                    "notice": notice,
                    "mutable": True,
                    "no_ministries": no_ministries,
                },
            ),
        )

    nobody = {"metadata": {"name": "Sample campaign"}, "members": [], "families": []}
    # Dalton cannot contribute financially: a Limitations row at its Pledges
    # stage, with a link to Pledges and no action (R39 finding 11).
    contribution = nobody | {
        "contributions": [
            {
                "kind": "cannot_give",
                "member_key": "",
                "family_name": "Dalton",
                "family_duid": 3,
                "family_id": None,
                "submitted_at": when,
                "pledge_item": str(UUID(int=92)),
                "version": 0,
                "placement": financial_placement(),
                "in_force": False,
                "decided_by": "",
                "decided_at": None,
                "note": "",
                "pledges_url": PLEDGES_LINK,
            }
        ]
    }
    narrowed = result()
    narrowed = narrowed | {
        "members": narrowed["members"][1:],
        "families": narrowed["families"][1:],
    }
    return {
        "/limitations-report": page({}),
        PATH: page({}),
        HELP_PAGE: page(
            {}, chrome=admin | {"page_help": rendering.topic_url("limitations")}
        ),
        "/limitations-report-families-desc": page({"sort": "-family"}),
        "/limitations-report-member": page({"sort": "member"}),
        ACCEPTED: page({}, ACCEPTED_NOTICE, data=result(accepted=True)),
        HANDLED: page({}, data=result(handled=True)),
        UNDONE: page({}, UNDONE_NOTICE, data=result(accepted=True)),
        CONTRIBUTION: page({}, data=contribution, stage="to_review"),
        TESTING: page({}, testing=True),
        NO_MINISTRIES: page({}, data=result() | {"members": []}, no_ministries=True),
        # Nobody has a limitation yet, and a Stage with nothing at it: the
        # two empty states differ (#227).
        "/limitations-report-none": page({}, data=nobody),
        "/limitations-report-none-searched": page(
            {}, data=nobody, chosen=LimitationsQuery(search="Nobody"), stage="ignored"
        ),
        # What Show "Cannot participate in Ministries" returns (#484), here
        # narrowed as a search would be: one Member and one Family.
        "/limitations-report-cannot-serve": page(
            {}, data=narrowed, chosen=LimitationsQuery(show="cannot_serve")
        ),
    }
