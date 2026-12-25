"""Create the campaign's confirmation dialog (#142, #1356), as fixture pages.

The browser checks need no database. Every page is the real
``campaign-create.html`` (or its confirmation fragment):

- ``PAGE``: the empty creation form, posting to ``PAGE``, on step 1 of the
  campaign wizard (#1404 PR 3): the stepper with every later step
  unavailable, and Campaign settings' form, leader roles included. A test answers
  its Review with ``REVIEW`` (the real confirmation fragment) or
  ``REFUSED`` (the page drawn again with the name's error, status 400).
  ``REFUSED_TWICE`` is the page refused for two fields, the name and the
  start date, both left empty, so its error summary lists two links.
  ``ROLES_REFUSED`` is the page refused for Ministry stewardship with no
  leader role ticked (#3048), its require-one group of roles marked.
  ``MODULES_REFUSED`` is the page refused for no campaign module ticked,
  said at the module group (#3065). ``ROLE_GONE`` is the page refused for
  a ticked leader role the roster no longer offers (a ParishSoft refresh
  between drawing the page and posting it), Django's longer
  "not one of the available choices" (#3066 review).
- Apply posts to ``PAGE``, which the fixture server redirects to
  ``APPLIED``: the page naming its change, already applied, so the dialog
  stops following at once and redraws the page's region from that address:
  the campaign created, its status and the offer to load its ParishSoft data.

Each page carries the Make changes, Review, Apply step indicator as the view
places it: at Make changes, or at Apply on ``APPLIED``. Inside the wizard
(``PAGE`` and the refused pages) the template draws none of it, since the
stepper is the page's one step indicator (#2976); ``APPLIED``, with no
stepper, draws it.

``ONWARD`` is the confirmation the view now draws (#1404): it names the
next Campaign setup step, the stepper's Share options fixture page
(``stepper_components.PATH``), which the dialog opens once Apply is applied.

``POSTS`` lists the fixture server's answer to the page's Apply POST.

``HELP_PAGE`` is ``PAGE`` with its Help control, which opens the
campaign-settings topic at Create the campaign (#3196: no About panel).
"""

import json
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import (
    admin_navigation,
    campaign_wizard,
    setup_help,
)
from parishkit.stewardship.accounts.admin_editing import (
    receipt_status,
    summary_errors,
)
from parishkit.stewardship.accounts.campaign_forms import CampaignSettingsForm
from parishkit.stewardship.campaigns.active_roles import RosterRole
from parishkit.stewardship.campaigns.leader_roles import role_choices
from parishkit.stewardship.help import rendering

from .stepper_components import PATH as STEPPER

PAGE = "/campaign-create-confirm"
REVIEW = "/campaign-create-confirm-review"
REFUSED = "/campaign-create-confirm-refused"
REFUSED_TWICE = "/campaign-create-confirm-refused-twice"
ROLES_REFUSED = "/campaign-create-confirm-roles-refused"
MODULES_REFUSED = "/campaign-create-confirm-modules-refused"
ROLE_GONE = "/campaign-create-confirm-role-gone"
# The removed role's name in ROLE_GONE's refusal.
GONE_ROLE = "Retired coordinator of volunteers"
ONWARD = "/campaign-create-confirm-onward"
HELP_PAGE = "/page-help/campaign-create"
REQUEST = UUID("13560000-0000-4000-8000-000000001356")
APPLIED = f"{PAGE}?request={REQUEST}"
# The values a test types, which the confirmation must never repeat.
VALUES = {
    "name": "Annual stewardship",
    "start_date": "2054-10-01",
    "end_date": "2054-10-31",
}
POSTS = {PAGE: (303, APPLIED, "")}
ROLES = ["Chairperson", "Staff"]
# The roles in the data, drawn as boxes of their own (#3369).
ROSTER_ROLES = [
    RosterRole("Chairperson", 42, 38),
    RosterRole("Member", 1184, 902),
    RosterRole("Staff", 31, 1),
    RosterRole(None, 7, 7),
]
COUNTING = {
    "ministry_active_roles": ["Chairperson", "Member", "Staff", " "],
    "ministry_roles_offered": json.dumps(["Chairperson", "Member", "Staff", " "]),
}


def _form(data=None, families=None):
    """The creation form as the view builds it, bound to ``data`` if given,
    with the Families section's fields over ``families`` (a Source) if
    given."""
    form = setup_help.apply(
        CampaignSettingsForm(
            data,
            initial={
                "timezone": "America/New_York",
                "census": True,
                "additional_information": True,
                "ministry_leader_roles": ROLES,
                "base_digest": "a" * 64,
            },
            previous={},
            ministries=[("4", "Community outreach"), ("5", "Choir")],
            funds=[("9", "Offertory")],
            leader_choices=role_choices(ROLES, ROSTER_ROLES),
            leader_roles=ROLES,
            roster_roles=ROSTER_ROLES,
        ),
        setup_help.ADMIN_CAMPAIGN,
        replace=True,
    )
    if families is not None:
        from parishkit.stewardship.accounts import families_choice as choice

        choice.add_fields(form, families)
    if data is not None:
        form.is_valid()
    return form


def components(context, admin):
    """Every page above, keyed by the exact path and query it is fetched at."""

    def page(form, receipt=None, *, created=False, chrome=admin):
        """Create the campaign around ``form``, or the status of ``receipt``,
        in the Admin ``chrome``."""
        return (
            "text/html",
            render_to_string(
                "stewardship/campaign-create.html",
                context
                | {
                    # Before the campaign exists the page is step 1; the
                    # status once it is created draws no stepper.
                    "admin_chrome": chrome
                    | {
                        "flow_steps": admin_navigation.steps(
                            SimpleNamespace(
                                flow="change", step="apply" if receipt else "edit"
                            )
                        )
                    }
                    | (
                        {}
                        if created
                        else {"campaign_wizard": campaign_wizard.creation()}
                    ),
                    "configuration": {
                        "mode": "testing",
                        "testing_recipient": "testing@example.org",
                    },
                    "form": form,
                    "created": created,
                    "page_url": PAGE,
                    "errors": summary_errors(form) if form.is_bound else [],
                    "refresh_key": "13560000-0000-4000-8000-00000000beef"
                    if receipt
                    else None,
                }
                | receipt_status(receipt),
            ),
        )

    applied = SimpleNamespace(state="applied", request_id=REQUEST, failure_code="")
    sent = {
        "timezone": "America/New_York",
        "census": "on",
        "additional_information": "on",
        "base_digest": "a" * 64,
        **VALUES,
        **COUNTING,
        "name": "",
    }
    helped = admin | {"page_help": rendering.topic_url("campaign-settings", "create")}
    return {
        PAGE: page(_form()),
        HELP_PAGE: page(_form(), chrome=helped),
        REVIEW: (
            "text/html",
            render_to_string(
                "stewardship/campaign-create-review.html",
                {"review": {"content": 7, "preview": "synthetic-signed-intent"}},
            ),
        ),
        ONWARD: (
            "text/html",
            render_to_string(
                "stewardship/campaign-create-review.html",
                {
                    "review": {
                        "content": 7,
                        "preview": "synthetic-signed-intent",
                        "next_url": STEPPER,
                    }
                },
            ),
        ),
        REFUSED: page(_form(sent)),
        REFUSED_TWICE: page(_form(sent | {"start_date": ""})),
        # Ministry stewardship on with no leader role: the form's own
        # refusal at the roles (CampaignSettingsForm.clean).
        ROLES_REFUSED: page(_form(sent | VALUES | {"ministry": "on"})),
        # No module ticked: the form's own refusal, said at the module
        # group (CampaignForm.clean, #3065).
        MODULES_REFUSED: page(
            _form(
                {
                    name: value
                    for name, value in (sent | VALUES).items()
                    if name != "census"
                }
            )
        ),
        # A ticked role the roster no longer has: Django's invalid choice.
        ROLE_GONE: page(
            _form(
                sent | VALUES | {"ministry": "on", "ministry_leader_roles": [GONE_ROLE]}
            )
        ),
        APPLIED: page(_form(), applied, created=True),
    }


# Families in this campaign (#1393): the page with the section drawn over a
# synthetic snapshot's groups and facts (families_choice.Source). The count
# preview's post is answered by the test (families_answer), from the same
# facts, so the page shows exactly what the server would count.
FAMILIES = "/campaign-create-families"
FAMILIES_PREVIEW = "/admin/campaign/first/families/"
# The section refused at a field as Review's 400 draws the page
# (campaign_create_views.families_rule, #3048): Advanced with no Family
# group ticked, Advanced with no Member status ticked (#3066), and Basic
# with no preset chosen (#3065).
FAMILIES_GROUPS_REFUSED = "/campaign-create-families-groups-refused"
FAMILIES_STATUSES_REFUSED = "/campaign-create-families-statuses-refused"
FAMILIES_PRESET_REFUSED = "/campaign-create-families-preset-refused"


def families_source():
    """The synthetic snapshot: three Active-group Families, one Staff, one
    Inactive and one with no group."""
    from datetime import UTC, datetime

    from parishkit.stewardship.accounts import families_choice as choice

    groups = (
        choice.Group(7, "Active", 3),
        choice.Group(8, "Staff", 1),
        choice.Group(9, "Inactive", 1),
        choice.Group(0, "(No Family Group)", 1),
    )
    active, emailed = frozenset({"Active"}), frozenset({"Active"})
    facts = (
        (True, 7, "Active", active, emailed),
        (True, 7, "Active", active, emailed),
        (True, 7, "Active", active, frozenset()),
        (True, 8, "Staff", active, emailed),
        (True, 9, "Inactive", frozenset({"Unknown"}), frozenset({"Unknown"})),
        (True, None, None, active, emailed),
    )
    return choice.Source(None, datetime(2054, 9, 1, 6, 5, tzinfo=UTC), groups, facts)


def posted_fields(request):
    """A Playwright request's posted form fields, each name to its values.

    The page script posts ``FormData``, which the browser sends as
    multipart/form-data, so that is parsed as the view's request would be;
    a urlencoded body is read too.
    """
    from email.parser import BytesParser
    from email.policy import default
    from urllib.parse import parse_qs

    body = request.post_data_buffer or b""
    kind = request.headers.get("content-type", "")
    if not kind.startswith("multipart/form-data"):
        return parse_qs(body.decode(), keep_blank_values=True)
    message = BytesParser(policy=default).parsebytes(
        b"Content-Type: " + kind.encode() + b"\r\n\r\n" + body
    )
    fields = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        fields.setdefault(name, []).append(part.get_content())
    return fields


def families_answer(posted):
    """The count preview's JSON answer for posted fields (as the view)."""
    from parishkit.stewardship.accounts import families_choice as choice

    data = families_source()
    form = choice.SectionForm(
        {
            name: values
            if len(values) > 1 or name in (choice.GROUPS, choice.STATUSES)
            else values[0]
            for name, values in posted.items()
            if name in choice.FIELDS
        },
        source=data,
    )
    form.is_valid()
    return choice.posted_line(data, form.cleaned_data)


def families_page(context, admin):
    """Create the campaign with its Families section, as the view draws it,
    and refused for its Family groups, its Member statuses or its Basic
    preset."""

    from parishkit.stewardship.accounts import families_choice as choice
    from parishkit.stewardship.accounts.campaign_create_views import families_rule

    def draw(form):
        """The page around ``form``, with its error summary once refused."""
        return (
            "text/html",
            render_to_string(
                "stewardship/campaign-create.html",
                context
                | {
                    "admin_chrome": admin
                    | {"campaign_wizard": campaign_wizard.creation()},
                    "configuration": {
                        "mode": "testing",
                        "testing_recipient": "testing@example.org",
                    },
                    "form": form,
                    "families": choice.section_context(form),
                    "created": False,
                    "page_url": FAMILIES,
                    "errors": summary_errors(form) if form.is_bound else [],
                },
            ),
        )

    def refused(posted):
        """The page as a Review of ``posted`` Families fields draws it."""
        sent = {
            "timezone": "America/New_York",
            "census": "on",
            "additional_information": "on",
            "base_digest": "a" * 64,
            **VALUES,
            **posted,
        }
        form = _form(sent, families=families_source())
        assert families_rule(form) is None
        return draw(form)

    return {
        FAMILIES: draw(_form(families=families_source())),
        FAMILIES_GROUPS_REFUSED: refused(
            {
                choice.MODE: "advanced",
                choice.REGISTERED: "required",
                choice.STATUSES: ["Active"],
            }
        ),
        FAMILIES_STATUSES_REFUSED: refused(
            {
                choice.MODE: "advanced",
                choice.REGISTERED: "required",
                choice.GROUPS: ["7"],
            }
        ),
        FAMILIES_PRESET_REFUSED: refused({choice.MODE: "basic"}),
    }
