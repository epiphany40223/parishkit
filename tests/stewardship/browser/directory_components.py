"""Synthetic directory data rendered with production templates and native forms."""

from dataclasses import replace
from datetime import UTC, date, datetime
from urllib.parse import urlencode
from uuid import UUID

from django.http import QueryDict
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts.assisted_entry import Refusal
from parishkit.stewardship.accounts.campaign_family_test import FamilyChoice
from parishkit.stewardship.accounts.family_link_email_views import ALLOWANCE_USED
from parishkit.stewardship.help import rendering
from parishkit.stewardship.reports.directories import (
    CHECKS,
    CODE_MESSAGE,
    DIRECTORY_SORTING,
    INACTIVE,
    MISSING_NAME,
    REACH,
    REASONS,
    RESPONSES,
    DirectoryQuery,
    head_email_groups,
    response_columns,
)
from parishkit.stewardship.reports.directory_documents import ADDRESS_NOTE
from parishkit.stewardship.reports.directory_views import (
    FIELD_IDS,
    FIELD_LINES,
    page_address,
)
from parishkit.stewardship.source.family_names import family_heads_name
from parishkit.stewardship.web.filter_errors import FilterError, error_context
from parishkit.stewardship.web.tables import report_table

from ..directory_samples import RESPONSE_LIST_PRESETS
from ..directory_samples import STAFF as VIEWER


def _table(rows, total, mailing, query=None):
    """The shared POST report table the view builds around one SQL page."""
    query = query or DirectoryQuery(search="Example")
    return report_table(
        rows,
        number=1,
        size=50,
        total=total,
        carry=[
            *(
                (key, value)
                for key, value in query.form_values().items()
                if key != "sort"
            ),
            ("mailing", mailing),
        ],
        sorting=DIRECTORY_SORTING,
        sort=query.sort,
        action=reverse("admin:family_directory"),
        sizes=(50,),
    )


# The directory before the campaign starts (#3142): Open form is unavailable.
NOT_STARTED = "/family-directory-not-started"
# Four Families of one name (#4378): a street, a long one, one without a campaign
# record, and one without a street.
TWINS = "/family-directory-twins"
# Send to the Testing recipient (#3235) in an Administrator's Testing draft:
# LINK_ROWS Families, the last of which can't be sent now.
LINK_EMAIL = "/family-directory-link-email"
LINK_ROWS = 12
LINK_REASON = "Can't be sent: waiting for the next ParishSoft update."
# The dialog's answers, which a test's route gives its POSTs.
LINK_REVIEW = "/family-link-email-review"
LINK_FULL = "/family-link-email-full"
LINK_SENT = "/family-link-email-sent"
# A Family whose only email address stands on its ParishSoft Family record (#4473).
FAMILY_RECORD_PAGE = "/directory-family-record"
LONG_EMAIL = "the.whole.example.family.at.home.on.a.long.lane@mail.example.org"
# Batch 3 of #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/family-directory"


def components(context, admin):
    """Browser tests share the existing server/process pool; no provider is used."""
    campaign = UUID(int=80)
    query = DirectoryQuery(search="Example")
    heads = [
        {
            "name": "Example Head",
            "emails": [{"value": "head@example.org", "valid": True}],
        }
    ]
    values = {
        "campaign_id": campaign,
        "metadata": {
            "name": "Sample campaign",
            "source_generation": 1234,
            "source_as_of": datetime(2026, 9, 19, tzinfo=UTC),
        },
        "table_rows": [
            {
                "family_name": "Example <Family>",
                "display_name": family_heads_name("Example <Family>", heads),
                "family_duid": 12345,
                # Open form posts its hand-off for this Family (#529).
                "family_id": UUID(int=81),
                "code": "ABCDEFGH",
                "reason_label": REASONS["provider_refused"],
                "email_eligible": True,
                "email_deliverable": False,
                "responded": True,
                "envelope": "0123",
                "heads": heads,
                "head_emails": head_email_groups(heads),
                "phones": [
                    {"owner": "Example Head", "kind": "home", "value": "202-555-0123"}
                ],
                "address": {
                    "primaryAddress1": "1 Example Street",
                    "primaryAddress2": "Apt 2",
                    "primaryCity": "Town",
                    "primaryState": "KY",
                    "primaryPostalCode": "40000",
                },
                "address_lines": ("1 Example Street", "Apt 2", "Town KY 40000"),
                "mailable": True,
                "addressee": "Example Head",
            }
        ],
        "query": query,
        "query_fields": query.form_values(),
        "reasons": REASONS,
        "reaches": REACH,
        "responses": RESPONSES,
        "checks": CHECKS,
        "column_count": 7,
        "report_url": reverse("admin:family_directory"),
        # A search is applied, so the address bar is the bare page.
        "page_address": page_address(
            reverse("admin:family_directory"), query, postal=False
        ),
        "total": 51,
        "mutable": True,
        "request_key": UUID(int=81),
    }
    # The one directory page without and with its mailing columns.
    code_list = {
        "mailing": False,
        "query_fields": query.form_values() | {"mailing": "no"},
        "table": _table(values["table_rows"], 51, "no"),
    }
    mailing = {
        "mailing": True,
        "query_fields": query.form_values() | {"mailing": "yes"},
        "unreachable_total": 2,
        "column_count": 9,
        "unreachable_url": reverse("admin:family_directory") + "?reach=neither",
        "table": _table(values["table_rows"], 51, "yes"),
    }
    # Three heads (#604): Anna and Ben share an address (in different case),
    # Anna also has invalid source text, and John has no email.
    heads = [
        {
            "name": "Anna Example",
            "first": "Anna",
            "last": "Example",
            "emails": [
                {"value": "anna@example.org", "valid": True},
                {"value": "not-an-address", "valid": False},
            ],
        },
        {
            "name": "Ben Example",
            "first": "Ben",
            "last": "Example",
            "emails": [{"value": "Anna@Example.org", "valid": True}],
        },
        {"name": "John Example", "first": "John", "last": "Example", "emails": []},
    ]
    head_emails = values["table_rows"][0] | {
        "family_name": "Example",
        "display_name": family_heads_name("Example", heads),
        "heads": heads,
        "head_emails": head_email_groups(heads),
        # The Family name links to its timeline (#590) beside the pane.
        "family_id": UUID(int=82),
    }
    # No head has a usable address, so the Family record's shows (#4473), one
    # too long for a phone's column and one that isn't valid.
    family_record = head_emails | {
        "heads": heads[2:],
        "head_emails": head_email_groups(heads[2:]),
        "family_record_emails": [
            {"value": LONG_EMAIL, "valid": True},
            {"value": "home at example", "valid": False},
        ],
    }
    # The Response filter with its response columns and a data check
    # (#933): a never-opened Family that followed its link, one the current
    # ParishSoft data no longer has, and one it marks inactive.
    responding = DirectoryQuery(
        search="Example", response="link-followed", responses="yes", check="anything"
    )
    dates, counts = response_columns("link-followed")
    invited = datetime(2026, 10, 1, 13, 5, tzinfo=UTC)
    listed = values["table_rows"][0] | {
        "family_id": UUID(int=83),
        "active": True,
        "date_cells": [(dates[0], invited), (dates[1], invited)],
        "count_cells": [],
        "checks": ["Envelope number 0"],
    }
    gone = listed | {
        "family_id": UUID(int=84),
        "family_name": None,
        "display_name": MISSING_NAME,
        "family_duid": 777,
        "active": False,
        "reason": "inactive",
        "reason_label": MISSING_NAME,
        "code": "HGFEDCBA",
        "date_cells": [(dates[0], invited), (dates[1], None)],
        "checks": [],
        "heads": [],
        "head_emails": [],
        "phones": [],
        "address": {},
        "address_lines": (),
        "mailable": False,
    }
    # A Family the data still has but marks inactive: its name and the
    # shared No longer in this campaign badge beside it (#1216, #1393).
    faded = gone | {
        "family_id": UUID(int=85),
        "family_name": "Faded",
        "display_name": "Faded, Old Head",
        "reason_label": INACTIVE,
        "family_duid": 778,
        "code": None,
    }
    responses = {
        "query": responding,
        "query_fields": responding.form_values() | {"mailing": "no"},
        "metadata": values["metadata"] | {"counted_at": invited},
        "date_columns": dates,
        "count_columns": counts,
        "column_count": 7 + len(dates) + len(counts) + 1,
        "table": _table([listed, gone, faded], 3, "no", responding),
        "total": 3,
    }
    pages = {
        "/directory-responses": values | code_list | responses,
        "/directory-head-emails": values
        | code_list
        | {"table": _table([head_emails], 1, "no"), "total": 1},
        FAMILY_RECORD_PAGE: values
        | code_list
        | {"table": _table([family_record], 1, "no"), "total": 1},
        "/directory-gated": values | code_list | {"mutable": False},
        "/family-directory": values | code_list | {"page_path": "/family-directory"},
        # Batch 3 of #3196: the page drawn with its Help control.
        HELP_PAGE: values
        | code_list
        | {
            "page_path": HELP_PAGE,
            "admin_chrome": admin
            | {"page_help": rendering.topic_url("family-directory")},
        },
        NOT_STARTED: values
        | code_list
        | {
            "page_path": NOT_STARTED,
            # The issue's own case, a Testing draft, so its notice shows too.
            "testing_codes": True,
            "testing_codes_administrator": True,
            "family_test_url": "/admin/test-send/",
            "open_form_refusal": Refusal("not_started", date(2027, 1, 5)),
            "testing_codes_refusal": Refusal("not_started", date(2027, 1, 5)),
        },
        "/postal-directory": values | mailing,
        # The directory as first opened, with no filter applied: its Filters
        # panel starts closed (#227).
        "/directory-unfiltered": values
        | code_list
        | {
            "query": DirectoryQuery(),
            "query_fields": DirectoryQuery().form_values() | {"mailing": "no"},
            "table": _table(values["table_rows"], 51, "no", DirectoryQuery()),
        },
        "/directory-empty": values
        | mailing
        | {"table": _table([], 0, "yes"), "total": 0},
    }
    # A malformed Exact Family code the server refused at its field (#1332):
    # the form shows what was sent, with the code marked and the message in
    # the gate's hint row, and the results are those for no filters.
    sent = DirectoryQuery(search="Example", exact_code="ABCD-EFG", phone="yes")
    pages["/directory-refused-code"] = (
        values
        | code_list
        | {
            "query": DirectoryQuery(),
            "query_fields": DirectoryQuery().form_values() | {"mailing": "no"},
            "table": _table(values["table_rows"], 51, "no", DirectoryQuery()),
            "page_address": reverse("admin:family_directory"),
        }
        | error_context(
            FilterError("exact_code", CODE_MESSAGE, sent), FIELD_IDS, FIELD_LINES
        )
        | {
            "filter_query": sent,
            "filter_sizes": {"directory-filters": CODE_MESSAGE},
        }
    )
    linked = [
        values["table_rows"][0]
        | {
            "family_id": UUID(int=900 + number),
            "display_name": f"Example {number}, Anna",
            "family_duid": 900 + number,
            "link_email_reason": LINK_REASON if number == LINK_ROWS else None,
        }
        for number in range(1, LINK_ROWS + 1)
    ]
    pages[LINK_EMAIL] = (
        values
        | code_list
        | {
            "table": _table(linked, LINK_ROWS, "no"),
            "total": LINK_ROWS,
            "link_email": True,
            "link_email_dialog": True,
            "testing_codes": True,
            "testing_codes_administrator": True,
            "family_test_url": "/admin/test-send/",
        }
    )
    twin = values["table_rows"][0] | {
        "display_name": "O'Brien, John and Mary",
        "family_id": UUID(int=86),
        "family_duid": 9007,
        "envelope": 412,
        "street": "12 Rose Lane",
    }
    twins = [
        twin,
        twin
        | {
            "family_id": UUID(int=87),
            "family_duid": 9120,
            "envelope": 0,
            "street": "4120 North Saint Bartholomew Parkway, Building 12",
            "code": "HGFEDCBA",
        },
        twin
        | {"family_id": None, "family_duid": 9200, "code": None, "street": "7 Elm"},
        twin | {"family_id": UUID(int=88), "family_duid": 9300, "street": ""},
    ]
    pages[TWINS] = (
        values | code_list | {"table": _table(twins, len(twins), "no"), "total": 4}
    )
    pages.update(preset_pages(values | code_list, invited))
    pages.update(sorted_pages(values | code_list))
    result = {
        path: (
            "text/html",
            render_to_string(
                "stewardship/directory.html",
                # The viewer may open each Family's Timeline (#1570's link).
                # ... and may see codes (#3018) unless the page says not.
                context
                | {"admin_chrome": admin, "request": VIEWER, "show_codes": True}
                | {"address_note": ADDRESS_NOTE}
                | data,
            ),
        )
        for path, data in pages.items()
    }
    result |= link_email_answers(context)
    # The refusal page, on the converted base too (#2760); its other
    # refusals differ only in their words.
    result["/directory-error-400"] = (
        "text/html",
        render_to_string(
            "stewardship/directory-error.html",
            context | {"admin_chrome": admin, "status": 400},
        ),
    )
    return result


def link_email_answers(context):
    """Send to the Testing recipient's review, ready and at the allowance, and
    its Send's answer, as accounts/family_link_email_views.py draws them."""
    review = {
        "family": FamilyChoice(907, UUID(int=907), "eligible", "Example 7, Anna"),
        "testing_recipient": "tests@example.org",
        "preview": "signed-review",
        "unavailable": None,
    }
    full = {"preview": None, "unavailable": ALLOWANCE_USED}
    return {
        path: (
            "text/html",
            render_to_string(
                "stewardship/family-link-email-review.html", context | review | values
            ),
        )
        for path, values in ((LINK_REVIEW, {}), (LINK_FULL, full))
    } | {
        LINK_SENT: ("text/html", '<p data-pk-outcome="saved">Test email requested.</p>')
    }


# The directory as a site in Testing mode shows it (#2324): the started
# list's preset (in the address, so the page counts as opened filtered and
# Clear filters has something to do), and the unfiltered view Clear filters
# asks for from there.
TESTING_DIRECTORY = "/family-directory-testing?" + urlencode(
    RESPONSE_LIST_PRESETS["started"]
)
TESTING_DIRECTORY_ALL = "/family-directory-testing-all"


def preset_pages(values, counted):
    """The directory as each response dashboard list link opens it (#933).

    Keyed by the link's own address (the directory with its closed presets
    in the query), so a click on the dashboard lands here. Each page is
    shaped from the preset the view would parse: its Response and data
    check choices, its response columns and one Family with those values.
    The started list and the unfiltered view are also served as a site in
    Testing mode draws them (``TESTING_DIRECTORY``, ``TESTING_DIRECTORY_ALL``):
    the site's mode decides, so no address carries a mode (#2324).
    """
    pages = {}
    for preset, testing, url in (
        *(
            (preset, False, reverse("admin:family_directory") + "?" + urlencode(preset))
            for preset in RESPONSE_LIST_PRESETS.values()
        ),
        (RESPONSE_LIST_PRESETS["started"], True, TESTING_DIRECTORY),
        ({}, True, TESTING_DIRECTORY_ALL),
    ):
        query = DirectoryQuery.parse(QueryDict(urlencode(preset)))
        if testing:
            query = replace(query, mode="testing")
        dates, counts = (
            response_columns(query.response) if query.responses == "yes" else ((), ())
        )
        checks = query.check != "any"
        row = values["table_rows"][0] | {
            "date_cells": [(column, counted) for column in dates],
            "count_cells": [1 for _ in counts],
            "checks": ["Envelope number 0"] if checks else [],
        }
        pages[url] = values | {
            "query": query,
            "query_fields": query.form_values() | {"mailing": "no"},
            "metadata": values["metadata"]
            | {"counted_at": counted if query.response != "any" else None},
            "date_columns": dates,
            "count_columns": counts,
            "column_count": (6 if testing else 7)
            + len(dates)
            + len(counts)
            + int(checks),
            "testing_responses": testing,
            "table": _table([row], 1, "no", query),
            "total": 1,
            "page_address": page_address(
                reverse("admin:family_directory"), query, postal=False
            ),
        }
    return pages


# The page drawn at each sort of the three columns #2996 made sortable, and
# at the default name order: SORTED_DIRECTORY + token. A route answers a
# heading's POST with the page at the sort it sent, as the view would.
SORTED_DIRECTORY = "/directory-sorted-"
NEW_SORTS = ("envelope", "deliverable", "responded")


def sorted_pages(values):
    """The code-list page at the name order and at each new column sort.

    The private search travels with each heading's form, as on the real
    page; the export form carries the sort.
    """
    pages = {}
    for token in (
        "name",
        *(f"{key}{end}" for key in NEW_SORTS for end in ("", "_desc")),
    ):
        query = DirectoryQuery(search="Example", sort=token)
        pages[SORTED_DIRECTORY + token] = values | {
            "query": query,
            "query_fields": query.form_values() | {"mailing": "no"},
            "table": _table(values["table_rows"], 51, "no", query),
        }
    return pages


def open_form_posts(context, admin):
    """Open form's two POSTs (#529), answered as the real views answer them.

    The Admin route returns the hand-off page, whose script posts the
    hand-off to the Family route at once; that route signs in by redirecting
    to the Family portal (``/family/``, a plain fixture page here).
    """
    handoff = render_to_string(
        "stewardship/open-form-handoff.html",
        context
        | {
            "admin_chrome": admin,
            "secret": "A" * 43,
            "action": reverse("family:assisted"),
            "return_url": reverse("admin:family_directory"),
        },
    )
    return {
        reverse("admin:family_open_form", args=[UUID(int=81)]): (200, None, handoff),
        reverse("family:assisted"): (303, "/family/", ""),
    }
