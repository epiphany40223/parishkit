"""Private directory parsing and native rendering without service startup."""

from datetime import UTC, datetime
from html import unescape
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from django.http import QueryDict
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import escape

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.audit.schemas import (
    DIRECTORY_RESPONSES,
    DIRECTORY_SORTS,
    ContextKind,
    sanitize,
)
from parishkit.stewardship.help import rendering
from parishkit.stewardship.reports.directories import (
    DIRECTORY_SORTING,
    FAMILY_RECORD,
    FAMILY_RECORD_NOTE,
    INVALID_EMAIL_NOTE,
    MISSING_NAME,
    RESPONSE_COLUMN_SETS,
    RESPONSE_COLUMNS,
    RESPONSES,
    DirectoryQuery,
    add_responses,
    address_lines,
    family_emails_text,
    family_record_emails,
    head_email_groups,
    head_emails_text,
    response_columns,
    row_name,
    selection_parameters,
)
from parishkit.stewardship.reports.directory_documents import ADDRESS_NOTE

from .directory_samples import RESPONSE_LIST_PRESETS, STAFF


def topic_text(slug="family-directory"):
    """A topic as Staff read it, its spaces folded: by default family-directory,
    the page's help since its About panel went (#3196)."""
    reader = Principal(uuid4(), frozenset({"staff"}))
    html = rendering.topic_html(slug, reader)
    return " ".join(unescape(html).split())


def test_a_search_of_spaces_is_no_filter():
    """Spaces at the ends of a search don't count (#4045)."""
    assert DirectoryQuery.parse({"search": " \t"}) == DirectoryQuery()
    assert DirectoryQuery.parse({"search": " O'Brien "}).search == "O'Brien"


def test_directory_filters_preserve_private_post_state():
    """Friendly codes canonicalize; page state never becomes identifying URLs."""
    query = DirectoryQuery.parse(
        QueryDict(
            "search=Example&exact_code=abcd-efgh&phone=yes&response=never-opened"
            "&check=envelope&responses=yes&sort=invited_desc&page=2"
        )
    )
    assert query.search == "Example" and query.exact_code == "ABCDEFGH"
    assert query.page == 2 and "page" not in query.form_values()
    assert "Example" not in repr(query) and "ABCDEFGH" not in repr(query)
    audit = sanitize(ContextKind.ACTION, query.audit_values())
    assert audit["search_used"] and audit["exact_code_used"]
    assert audit["directory_phone"] == "yes" and audit["page"] == 2
    # The Response, data check, response columns and order are closed (#933).
    assert audit["directory_response"] == "never-opened"
    assert audit["directory_data_check"] == "envelope"
    assert audit["directory_response_columns"] is True
    assert audit["directory_sort"] == "invited_desc"
    assert "Example" not in str(audit) and "ABCDEFGH" not in str(audit)
    # The response columns choose columns, not rows: they leave the filters
    # and travel beside them, like the mailing columns.
    parameters = selection_parameters(uuid4(), DirectoryQuery(), postal=False, mac=None)
    assert parameters["responses"] is False and "responses" not in parameters["filters"]
    assert parameters["filters"]["check"] == "any"
    on = DirectoryQuery(responses="yes", response="submitted")
    parameters = selection_parameters(uuid4(), on, postal=True, mac=None)
    assert parameters["responses"] is True and parameters["postal"] is True
    assert parameters["filters"]["response"] == "submitted"


@pytest.mark.parametrize(
    "response, dates, counts",
    [
        ("any", ["invited", "opened", "submitted"], ["submissions"]),
        ("submitted", ["submitted"], ["submissions"]),
        ("more-than-once", ["submitted", "last"], ["submissions"]),
        ("started", ["opened", "progressed"], []),
        ("opened-only", ["opened", "progressed"], []),
        ("never-opened", ["invited", "link"], []),
        ("link-not-followed", ["invited", "link"], []),
        ("not-submitted", ["invited", "opened", "progressed"], []),
        ("not-invited", ["link", "opened"], []),
    ],
)
def test_response_columns_follow_the_lists(response, dates, counts):
    """Each Response shows the columns its old list had, dates in event order."""
    shown = response_columns(response)
    assert [column.key for column in shown[0]] == dates
    assert [column.key for column in shown[1]] == counts
    assert all(not column.count for column in shown[0])


@pytest.mark.parametrize(
    "values, sort",
    [
        # Shown: the columns are on and the choice has the column.
        ("responses=yes&response=submitted&sort=submitted_desc", "submitted_desc"),
        ("responses=yes&sort=invited", "invited"),
        # Hidden: the columns are off, or the choice does not show it.
        ("response=submitted&sort=submitted_desc", "name"),
        ("sort=invited_desc", "name"),
        ("responses=yes&response=submitted&sort=invited_desc", "name"),
        ("responses=yes&response=not-invited&sort=submissions", "name"),
        # Family and DUID always show.
        ("sort=duid", "duid"),
        ("sort=duid_desc", "duid_desc"),
        ("response=submitted&sort=name_desc", "name_desc"),
        # So do envelope number, deliverable and Responded (#2996), with
        # or without the response columns.
        ("sort=envelope", "envelope"),
        ("responses=yes&response=submitted&sort=envelope_desc", "envelope_desc"),
        ("sort=deliverable", "deliverable"),
        ("response=not-invited&sort=deliverable_desc", "deliverable_desc"),
        ("sort=responded", "responded"),
        ("responses=yes&sort=responded_desc", "responded_desc"),
    ],
)
def test_a_hidden_response_column_falls_back_to_the_name_order(values, sort):
    """The page, the export and the audit never order by an unseen column."""
    query = DirectoryQuery.parse(QueryDict(values))
    assert query.sort == sort
    assert query.audit_values()["directory_sort"] == sort
    assert (
        selection_parameters(uuid4(), query, postal=False, mac=None)["filters"]["sort"]
        == sort
    )


def test_new_column_sorts_start_ascending():
    """Envelope number, deliverable and Responded: ascending, then descending.

    They are not times or counts, so the first click sorts ascending (#2996).
    """
    for key in ("envelope", "deliverable", "responded"):
        tokens = [
            token
            for token, (column, _) in DIRECTORY_SORTING.tokens.items()
            if column == key
        ]
        assert tokens == [key, f"{key}_desc"]
        assert DIRECTORY_SORTING.tokens[key] == (key, False)
        assert DIRECTORY_SORTING.tokens[f"{key}_desc"] == (key, True)
        # The audit entry admits them, and System logs words them.
        for token in (key, f"{key}_desc"):
            context = sanitize(ContextKind.ACTION, {"directory_sort": token})
            assert context == {"directory_sort": token}
    from parishkit.stewardship.audit.log_descriptions import field_value

    for token, words in (
        ("envelope", "Envelope number (ascending)"),
        ("deliverable_desc", "Campaign email deliverable (descending)"),
        ("responded", "Responded (ascending)"),
    ):
        assert str(field_value("directory_sort", token)) == words


@pytest.mark.parametrize("sort", ["responded", "responded_desc"])
def test_a_testing_view_never_orders_by_responded(sort):
    """A Testing page and export leave Responded out, so its sort falls back.

    The export form carries its mode, so ``parse`` falls back; the page
    learns its site mode after parsing, so ``in_mode`` does (#2996).
    """
    exported = DirectoryQuery.parse({"sort": sort, "mode": "testing"})
    assert exported.sort == "name"
    assert exported.audit_values()["directory_sort"] == "name"
    shown = DirectoryQuery.parse({"sort": sort})
    assert shown.in_mode("testing") == DirectoryQuery(mode="testing")
    assert shown.in_mode("production") == shown
    # The other new sorts read the same data in both modes, so they stay.
    for kept in ("envelope_desc", "deliverable"):
        assert DirectoryQuery(sort=kept).in_mode("testing").sort == kept
        assert DirectoryQuery.parse({"sort": kept, "mode": "testing"}).sort == kept


@pytest.mark.parametrize(
    "sort, column, state, target",
    [
        ("envelope", "envelope", "ascending", "envelope_desc"),
        ("envelope_desc", "envelope", "descending", "envelope"),
        ("deliverable", "deliverable", "ascending", "deliverable_desc"),
        ("deliverable_desc", "deliverable", "descending", "deliverable"),
        ("responded", "responded", "ascending", "responded_desc"),
        ("responded_desc", "responded", "descending", "responded"),
    ],
)
def test_new_sort_headings_mark_the_order_and_feed_the_export(
    sort, column, state, target
):
    """The sorted heading has ``aria-sort`` and offers the other direction.

    Every other new heading offers its first (ascending) order; the export
    form carries the sort, so the file lists the page's order; the address
    bar keeps it (``page_address``, #536).
    """
    from uuid import UUID

    from parishkit.stewardship.reports.directory_views import page_address

    query = DirectoryQuery(sort=sort)
    page = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=81),
            "metadata": {"source_generation": 1},
            "total": 1,
            "table": _table(
                [
                    {
                        "family_name": "Example",
                        "display_name": "Example",
                        "family_duid": 1,
                        "responded": True,
                        "reason": "deliverable",
                    }
                ],
                sort=sort,
            ),
            "query": query,
            "query_fields": query.form_values() | {"mailing": "no"},
            "report_url": "/families/",
            "page_address": page_address("/families/", query, postal=False),
            # The export form is offered only to readers who see codes (#3018).
            "show_codes": True,
        },
    )
    for key in ("envelope", "deliverable", "responded"):
        heading = page.split(f'data-sort-column="{key}">')
        assert len(heading) == 2, key
        opening = heading[0].rsplit("<th", 1)[1]
        cell = heading[1].split("</th>")[0]
        if key == column:
            assert f'aria-sort="{state}"' in opening
            assert f'name="sort" value="{target}"' in cell
        else:
            assert "aria-sort" not in opening
            assert f'name="sort" value="{key}"' in cell
        # Envelope number is a numeric column, aligned like Family DUID.
        assert ('class="numeric"' in opening) is (key == "envelope")
    export = page.split('id="table-export"')[1].split("</form>")[0]
    assert f'<input type="hidden" name="sort" value="{sort}">' in export
    assert f'href="/families/?sort={sort}" data-page-address' in page


def test_the_postal_address_limit_has_one_wording():
    """The mailing columns' tip and both help topics say whose address it is, in
    the words of the postal file (#4043)."""
    html = render_to_string(
        "stewardship/directory.html",
        {
            "query": DirectoryQuery(),
            "table": _table([]),
            "total": 0,
            "address_note": ADDRESS_NOTE,
        },
    )
    # Read once, as a browser does: a note escaped twice would still differ.
    tip = unescape(html.split('id="directory-mailing-tip"')[1].split("</div>")[0])
    assert f"a mail-merge file. {ADDRESS_NOTE}" in tip
    for slug in ("family-directory", "families-and-codes"):
        assert ADDRESS_NOTE in topic_text(slug), slug


def test_active_only_responses():
    """Any, Not submitted and No invitation delivered list active Families only."""
    choices = ("any", *RESPONSES)
    active = {key for key in choices if DirectoryQuery(response=key).active_only()}
    assert active == {"any", "not-submitted", "not-invited"}


def test_every_response_and_sort_is_a_closed_audit_value():
    """Python's vocabularies are exactly what the audit allowlist admits."""
    assert {"any", *RESPONSES} | {"yes", "no"} == DIRECTORY_RESPONSES
    assert set(DIRECTORY_SORTING.tokens) == DIRECTORY_SORTS
    assert set(RESPONSE_COLUMN_SETS) == {"any", *RESPONSES}
    # Every response column sorts both ways, newest or largest first.
    for key in RESPONSE_COLUMNS:
        assert DIRECTORY_SORTING.tokens[f"{key}_desc"] == (key, True)
        assert DIRECTORY_SORTING.tokens[key] == (key, False)


def test_response_rows_read_instants_checks_and_inactive_families():
    """ISO instants become datetimes; old captures read as nothing reached."""
    rows = [
        {
            "invited_at": "2026-10-01T09:00:00+00:00",
            "submitted_at": None,
            "submissions": 2,
            "active": False,
            "mailing_name_blank": True,
            "envelope_zero": True,
        },
        {},
    ]
    add_responses(rows)
    assert rows[0]["invited_at"] == datetime(2026, 10, 1, 9, tzinfo=UTC)
    assert rows[0]["submitted_at"] is None and rows[0]["submissions"] == 2
    assert rows[0]["checks"] == ["Blank mailing name", "Envelope number 0"]
    assert rows[0]["active"] is False
    assert rows[1]["active"] is True and rows[1]["checks"] == []
    assert rows[1]["link_at"] is None and rows[1]["submissions"] == 0
    # A download's rows are converted twice, which must change nothing (#4314).
    once = [dict(row) for row in rows]
    add_responses(rows)
    assert rows == once
    assert row_name({"family_name": None, "heads": []}) == MISSING_NAME


@pytest.mark.parametrize(
    "values",
    [
        "search=a&search=b",
        "secret=x",
        "page=0",
        "page=01",
        "page=10001",
        "exact_code=short",
        "exact_code=12345678",
        "exact_code=ＡＢＣＤＥＦＧＨ",
        "reason=private",
        "phone=maybe",
        "response=maybe",
        # The older Campaign response values are no longer choices (#933).
        "response=yes",
        "check=maybe",
        "responses=on",
        "sort=-submitted",
        "sort=sql",
        "search=" + "x" * 201,
        "search=%00",
    ],
)
def test_invalid_directory_filters_are_value_free(values):
    """Duplicate, unknown, malformed and oversized filters have safe errors."""
    with pytest.raises(ValueError):
        DirectoryQuery.parse(QueryDict(values))


@pytest.mark.parametrize(
    "context",
    [
        {"directory_reason": "private-address@example.org"},
        {"directory_phone": "202-555-0123"},
        {"directory_response": "ABCDEFGH"},
        {"directory_data_check": "Private Family"},
        {"directory_response_columns": "yes"},
        {"directory_sort": "Private Family"},
        {"directory_reach": "postal"},
        {"search_used": "Private Family"},
        {"exact_code_used": "ABCDEFGH"},
        {"matching_count": "Private Family"},
    ],
)
def test_directory_audit_rejects_private_filter_values(context):
    """New audit dimensions remain a closed enum/boolean/count contract."""
    with pytest.raises(ValueError):
        sanitize(ContextKind.ACTION, context)


def _table(rows, sort="name"):
    """The shared POST report table the view builds around one SQL page."""
    from parishkit.stewardship.reports.directories import DIRECTORY_SORTING
    from parishkit.stewardship.web.tables import report_table

    return report_table(
        rows,
        number=1,
        size=50,
        total=len(rows),
        carry=(("search", "private"),),
        sorting=DIRECTORY_SORTING,
        sort=sort,
        action="/admin/directory/",
        sizes=(50,),
    )


@pytest.mark.parametrize(
    "address, expected, label",
    [
        ({}, (), "Unavailable"),
        ({"primaryAddress1": None, "primaryCity": None}, (), "No address supplied"),
        ({"primaryAddress1": "  ", "primaryCity": ""}, (), "No address supplied"),
        (
            {
                "primaryAddress1": "1 Example St",
                "primaryAddress2": None,
                "primaryCity": "Town",
                "primaryState": "KY",
                "primaryPostalCode": "40000",
                "primaryZipPlus": "1234",
            },
            ("1 Example St", "Town KY 40000-1234"),
            "Town KY 40000-1234",
        ),
    ],
)
def test_primary_address_nulls_and_unavailable_state(address, expected, label):
    """Production HTML distinguishes a missing record from a known blank one."""
    from uuid import UUID

    lines = address_lines(address)
    assert lines == expected
    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 1,
            "table": _table(
                [
                    {
                        "family_name": "Example",
                        "display_name": "Example",
                        "family_duid": 1,
                        "address": address,
                        "address_lines": lines,
                    }
                ]
            ),
            "query": DirectoryQuery(),
        },
    )
    assert label in html and ">None<" not in html


@pytest.mark.parametrize("testing", [False, True])
def test_open_form_is_offered_in_both_modes_and_keeps_the_code_out_of_urls(testing):
    """Rows with a code post Open form's hand-off (#529, #205); no URL
    carries the code, and rows without a code never offer one.
    """
    from uuid import UUID

    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 2,
            "testing_codes": testing,
            "table": _table(
                [
                    {
                        "family_name": "Example",
                        "display_name": "Example, Anna and John",
                        "family_duid": 1,
                        "family_id": str(UUID(int=81)),
                        "code": "ABCD-EFGH",
                    },
                    {
                        "family_name": "Codeless",
                        "display_name": "Codeless",
                        "family_duid": 2,
                        "code": None,
                    },
                ]
            ),
            "query": DirectoryQuery(),
            # A viewer who may open the Timeline (#1570's shared link).
            "request": STAFF,
            # And who may see codes (#3018).
            "show_codes": True,
        },
    )
    action = (
        f'action="/admin/reports/families/{UUID(int=81)}/open-form/"'
        ' autocomplete="off" target="_blank" rel="noopener"'
        " data-open-form data-submit-repeatable>"
    )
    assert html.count(action) == 1
    assert "#code=" not in html
    # The Name cell and the contact-details summary show the surname and heads;
    # an Open form link names the Family for screen readers too.
    # A Family's name opens its timeline by its opaque campaign record id;
    # a row without one (none in practice) stays plain text. The Family cell
    # heads its row (#932).
    assert (
        '<th scope="row"><a href="'
        f'{reverse("admin:timeline", args=[UUID(int=81)])}">'
        '<span translate="no">Example, Anna and John</span></a></th>'
    ) in html
    assert '<th scope="row"><span translate="no">Codeless</span></th>' in html
    assert html.count("Example, Anna and John") == 3
    # The Open form explanation is page help, not a banner above the table
    # (#2143): the family-directory topic (#3196).
    assert "data-open-form-notice" not in html
    assert "signed in as that Family, in place of any other" in topic_text()
    assert ("These codes work now, in Testing" in html) is testing


def test_the_directory_says_once_why_open_form_is_unavailable():
    """#3142: one sentence above the table, and each row's button in its place,
    focusable but unavailable and described by that sentence."""
    from datetime import date
    from uuid import UUID

    from parishkit.stewardship.accounts.assisted_entry import Refusal
    from parishkit.stewardship.web.dates import using

    row = {
        "family_name": "Example",
        "display_name": "Example, Anna and John",
        "family_duid": 1,
        "family_id": str(UUID(int=81)),
        "code": "ABCD-EFGH",
    }
    values = {
        "campaign_id": UUID(int=80),
        "metadata": {"source_generation": 1},
        "total": 3,
        "table": _table(
            [
                row,
                row | {"family_duid": 2, "family_id": str(UUID(int=82))},
                # No code: no button, available or not.
                row | {"family_duid": 3, "code": None},
            ]
        ),
        "query": DirectoryQuery(),
        "request": STAFF,
        "show_codes": True,
        "open_form_refusal": Refusal("not_started", date(2027, 1, 5)),
    }
    sentence = "Not available until the campaign starts on January 5, 2027."
    with using("us_long"):
        html = render_to_string("stewardship/directory.html", values)
        without = render_to_string(
            "stewardship/directory.html", values | {"show_codes": False}
        )
    assert html.count(f'<span id="directory-open-form-reason">{sentence}</span>') == 1
    assert html.index("directory-open-form-reason") < html.index("<table")
    button = (
        '<button type="button" class="button-secondary button-small btn btn-sm"'
        ' aria-disabled="true"'
        ' aria-describedby="directory-open-form-reason"'
        f' data-unavailable-tip="{sentence}">'
        'Open form<span class="visually-hidden"> for Example, Anna and John</span>'
    )
    assert html.count(button) == 2
    assert "data-open-form " not in html and "/open-form/" not in html
    # A reader who may not open forms is told nothing of it.
    assert "campaign starts on" not in without and "open-form" not in without


def test_the_street_sits_under_the_name():
    """Two Families of one name are told apart beside their codes (#4378), also one
    without a campaign record; a Family without a street has no line."""
    from uuid import UUID

    family = {"family_name": "O'Brien", "display_name": "O'Brien, John and Mary"}
    rows = [
        family | {"family_duid": 1, "family_id": UUID(int=1), "street": "9 <Elm> St"},
        family | {"family_duid": 2, "family_id": None, "street": "4 Oak Lane"},
        family | {"family_duid": 3, "family_id": UUID(int=3), "street": ""},
    ]
    html = render_to_string(
        "stewardship/directory.html",
        {
            "metadata": {"source_generation": 1},
            "total": 3,
            "table": _table(rows),
            "query": DirectoryQuery(),
            "request": STAFF,
        },
    )
    cells = [cell.split("</th>")[0] for cell in html.split('<th scope="row">')[1:]]
    assert len(cells) == 3
    for cell, street in zip(cells, ("9 &lt;Elm&gt; St", "4 Oak Lane"), strict=False):
        assert '<span translate="no">O&#x27;Brien, John and Mary</span>' in cell
        assert cell.endswith(
            '<span class="stack-line cell-detail family-street">'
            '<span class="visually-hidden">Street </span>'
            f'<span translate="no">{street}</span></span>'
        )
    assert "family-street" not in cells[2]


def test_a_reader_without_codes_sees_no_code_open_form_filter_or_download():
    """Staff without the Family pledges designation (#3018): the directory
    keeps its Families, with no Family code column, Exact Family code filter,
    Open form or downloads, and one line saying why the downloads are not
    offered."""
    from uuid import UUID

    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 1,
            "testing_codes": False,
            "table": _table(
                [
                    {
                        "family_name": "Example",
                        "display_name": "Example, Anna and John",
                        "family_duid": 1,
                        "family_id": str(UUID(int=81)),
                        "code": None,
                    }
                ]
            ),
            "query": DirectoryQuery(),
            "request": STAFF,
            "show_codes": False,
        },
    )
    assert "Example, Anna and John" in html
    assert "open-form" not in html
    assert 'id="exact-code"' not in html
    assert ">Family code<" not in html
    assert "Unavailable for this campaign" not in html
    assert 'id="table-export"' not in html
    assert (
        "Downloads hold Family codes, so they are offered only to people "
        "designated to see individual Family pledges."
    ) in html


@pytest.mark.parametrize("administrator", [False, True])
def test_testing_notice_links_the_test_page_only_when_given(administrator):
    """Staff get the notice without the Administrator-only test link (#591).

    The view passes the link only to Administrators; without it the notice
    keeps its explanation and tells Staff whom to ask instead.
    """
    from uuid import UUID

    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 0,
            "testing_codes": True,
            "testing_codes_administrator": administrator,
            "family_test_url": "/admin/test-send/" if administrator else None,
            "table": _table([]),
            "query": DirectoryQuery(),
        },
    )
    assert (
        "These codes work now, in Testing, and keep working after go-live. "
        "Answers entered in Testing are deleted at go-live, so don&#x27;t give "
        "codes to Families before go-live."
    ) in html.replace("don't", "don&#x27;t")
    assert ('<a href="/admin/test-send/">' in html) is administrator
    assert ("Try the Family form as a chosen Family" in html) is administrator
    assert ("send yourself a test invitation" in html) is administrator
    assert ("ask an Administrator for a test invitation" in html) is not administrator


@pytest.mark.parametrize("administrator", [False, True])
@pytest.mark.parametrize("reason", ["not_started", "dates_passed", "other"])
def test_testing_notice_never_says_codes_work_while_open_form_is_refused(
    administrator, reason
):
    """Before a Testing draft's start, after its end, and during go-live
    (OTHER, #3170), a Family's code is refused as Open form is (#3142): the
    notice keeps its warning, and says neither that codes work now, nor how
    to try the form now, nor that the scheduler is about to make a
    rehearsal."""
    from datetime import date
    from uuid import UUID

    from parishkit.stewardship.accounts.assisted_entry import Refusal

    refused = Refusal(reason, date(2027, 1, 5) if reason == "not_started" else None)
    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 0,
            "testing_codes": True,
            "testing_codes_refusal": refused,
            "testing_codes_administrator": administrator,
            "family_test_url": "/admin/test-send/" if administrator else None,
            "table": _table([]),
            "query": DirectoryQuery(),
            "show_codes": True,
            "open_form_refusal": refused,
        },
    ).replace("&#x27;", "'")
    notice = html[html.index("data-testing-codes") :].split("</p>")[0]
    assert "give codes to Families before go-live." in notice
    assert "work now" not in html and "test invitation" not in notice
    assert "/admin/test-send/" not in html
    assert "has not started yet" not in html and "within a few minutes" not in html
    line = html[html.index("data-open-form-refusal") :].split("</p>")[0]
    assert str(refused.sentence) in line


def test_testing_notice_says_the_codes_wait_for_the_rehearsal():
    """Before the campaign has its Testing rehearsal (#3154), the notice says
    the codes don't work yet, in the chosen-Family test page's words, and
    Open form's line says what the rehearsal waits for."""
    from uuid import UUID

    from parishkit.stewardship.accounts.assisted_entry import NO_REHEARSAL, Refusal

    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 0,
            "testing_codes": True,
            "testing_codes_refusal": Refusal(NO_REHEARSAL),
            "testing_codes_administrator": True,
            "family_test_url": "/admin/test-send/",
            "table": _table([]),
            "query": DirectoryQuery(),
            "show_codes": True,
            "open_form_refusal": Refusal(NO_REHEARSAL),
        },
    ).replace("&#x27;", "'")
    notice = html[html.index("data-testing-codes") :].split("</p>")[0]
    assert (
        "This campaign's Testing rehearsal has not started yet, so these codes "
        "don't work yet. Answers entered in Testing are deleted at go-live"
    ) in notice
    assert "work now" not in html and "/admin/test-send/" not in html
    reason = html[html.index("data-open-form-refusal") :].split("</p>")[0]
    assert (
        "Not available: this campaign's Testing rehearsal has not started yet. "
        "The scheduler makes it within a few minutes"
    ) in reason


@pytest.mark.parametrize("reason", [None, "no_rehearsal", "dates_passed", "other"])
def test_export_status_notice_says_what_the_directory_says(reason):
    """The export status page's Testing notice follows the directory's rule
    (#3170): codes work now only while Open form would open; before the
    rehearsal it says they don't work yet and what the rehearsal waits for
    (it has no Open form line to say it, #3154); for a draft past its end
    or during go-live (OTHER) it keeps only the warning."""
    from types import SimpleNamespace
    from uuid import UUID

    from parishkit.stewardship.accounts.assisted_entry import Refusal

    job = SimpleNamespace(
        pk=UUID(int=20),
        format="csv",
        requester_id=UUID(int=21),
        parameters={"population_scope": "current"},
        fact_set=SimpleNamespace(source_generation=3, submission_watermark=4),
        created_at=datetime(2026, 9, 29, 22, 0, tzinfo=UTC),
        browser_timezone="UTC",
        report="family_directory",
    )
    html = render_to_string(
        "stewardship/report-export.html",
        {
            "job": job,
            "status": {"state": "succeeded"},
            "mutable": True,
            "report_url": "/directory",
            "testing_codes": True,
            "testing_codes_refusal": reason and Refusal(reason),
            "testing_codes_administrator": True,
            "family_test_url": "/admin/test-send/",
        },
    ).replace("&#x27;", "'")
    notice = html[html.index("data-testing-codes") :].split("</p>")[0]
    warning = (
        "Answers entered in Testing are deleted at go-live, so don't give codes "
        "to Families before go-live."
    )
    assert warning in notice
    assert ("These codes work now" in notice) is (reason is None)
    assert ("/admin/test-send/" in notice) is (reason is None)
    waiting = (
        "This campaign's Testing rehearsal has not started yet, so these codes "
        "don't work yet. The scheduler makes it within a few minutes when the "
        "campaign's dates haven't passed and the parish data from ParishSoft is "
        "up to date."
    )
    assert (waiting in notice) is (reason == "no_rehearsal")
    if reason in {"dates_passed", "other"}:
        assert notice.split('class="notice-body">')[1].strip() == warning + "</span>"


@pytest.mark.parametrize(
    "mode, refused, rehearsal, expected",
    [
        ("production", None, "no_rehearsal", None),
        ("testing", None, None, None),
        ("testing", None, "no_rehearsal", "no_rehearsal"),
        ("testing", None, "other", "other"),
        ("testing", "dates_passed", "no_rehearsal", "dates_passed"),
    ],
)
def test_open_form_waits_for_the_testing_rehearsal(
    monkeypatch, mode, refused, rehearsal, expected
):
    """Open form's campaign rule also needs the rehearsal in Testing (#3154).

    It reads the rehearsal only in Testing and only once the dates and state
    admit Open form; a reason from the dates or state comes first.
    """
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import assisted_entry
    from parishkit.stewardship.campaigns.lifecycle import StaffEntryRefusal

    reads = []
    monkeypatch.setattr(assisted_entry, "campaign_facts", lambda *_: None)
    monkeypatch.setattr(assisted_entry, "_now", lambda: None)
    monkeypatch.setattr(
        assisted_entry,
        "staff_entry_refusal",
        lambda *_: refused and StaffEntryRefusal(refused),
    )
    monkeypatch.setattr(
        assisted_entry,
        "rehearsal_refusal",
        lambda pk: (
            reads.append(pk) or (rehearsal and assisted_entry.Refusal(rehearsal))
        ),
    )
    campaign = SimpleNamespace(pk="campaign")
    found = assisted_entry.campaign_refusal(campaign, SimpleNamespace(mode=mode))
    assert (found and found.reason) == expected
    assert reads == (["campaign"] if mode == "testing" and not refused else [])


@pytest.mark.parametrize(
    "row, expected",
    [
        (None, "no_rehearsal"),
        ((False, None), "no_rehearsal"),
        ((False, "invalidated"), "no_rehearsal"),
        ((False, "active"), None),
        # Start go-live closed the gate: the scheduler makes no rehearsal
        # until Stop or Cancel go-live, so the go-live words, not the
        # wait's (#3170).
        ((True, None), "other"),
    ],
)
def test_the_rehearsal_rule_names_go_live_apart_from_the_wait(
    monkeypatch, row, expected
):
    """The rehearsal's reason comes from one read of the credential state."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import assisted_entry

    reads = []

    def values_list(*fields):
        """The one read: the gate and the pointed-at rehearsal's state."""
        reads.append(fields)
        return SimpleNamespace(first=lambda: row)

    monkeypatch.setattr(
        assisted_entry.CampaignCredentialState,
        "objects",
        SimpleNamespace(filter=lambda **_: SimpleNamespace(values_list=values_list)),
    )
    found = assisted_entry.rehearsal_refusal("campaign")
    assert (found and found.reason) == expected
    assert reads == [("go_live_gate", "rehearsal_epoch__state")]
    if expected == "no_rehearsal":
        assert "within a few minutes" in found.sentence
    if expected == "other":
        assert found.sentence == "Not available for this campaign now."


@pytest.mark.parametrize(
    "response, active",
    [
        ("any", True),
        ("not-submitted", True),
        ("not-invited", True),
        ("submitted", False),
    ],
)
def test_population_header_follows_the_response_choice(response, active):
    """The header drops "Active registered" when inactive Families may be listed.

    It names neither the campaign (#1125) nor the internal data load number.
    """
    from uuid import UUID

    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"name": "Campaign", "source_generation": 3},
            "total": 0,
            "table": _table([]),
            "query": DirectoryQuery(response=response),
        },
    )
    header = html.split('<p id="directory-population" data-table-sync>')[1]
    header = header.split("</p>")[0]
    assert ("Campaign Families from ParishSoft data as of" in header) is active
    assert "Families from ParishSoft data as of" in header
    # The campaign's name ("Campaign") is not in it; "Campaign Families" is.
    shown = header.replace("Campaign Families", "")
    assert "Campaign" not in shown and "data load" not in header


@pytest.mark.parametrize(
    "response, population",
    [
        ("any", "In this campaign today"),
        ("not-submitted", "In this campaign today"),
        ("not-invited", "In this campaign today"),
        ("submitted", "Including Families that left"),
    ],
)
def test_count_line_names_the_families_it_counts(response, population):
    """The count names its set in the Families counted words (#2324).

    The default lists today's campaign Families; a list that matches a
    Response dashboard tile also lists Families that left (#933).
    """
    from uuid import UUID

    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"name": "Campaign", "source_generation": 3},
            "total": 7,
            "table": _table([]),
            "query": DirectoryQuery(response=response),
        },
    )
    line = html.split("<p data-report-population>")[1].split("</p>")[0]
    assert line == f"Matching Families: 7. Families counted: {population}."


def test_directory_headings_and_pages_post_private_filters():
    """Family and DUID headings sort through the installed selection's closed
    vocabulary; every control is a POST form, so the private search never
    reaches a URL, and the page shows how many Families it lists."""
    from uuid import UUID

    from parishkit.stewardship.reports.report_paging import pop_page_size

    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 1,
            "table": _table(
                [{"family_name": "A", "display_name": "A", "family_duid": 1}]
            ),
            "query": DirectoryQuery(search="private"),
            "csrf_token": "token",
        },
    )
    assert 'aria-sort="ascending"' in html and "Showing 1–1 of 1" in html
    assert '<input type="hidden" name="sort" value="name_desc">' in html
    assert '<input type="hidden" name="sort" value="duid">' in html
    assert "private" not in "".join(
        part.split('"')[0] for part in html.split("href=")[1:]
    )
    assert html.count("aria-sort") == 1
    for size in ("25", "5x", "050"):
        with pytest.raises(ValueError):
            pop_page_size(QueryDict(f"size={size}").copy(), (50,))
    assert pop_page_size(QueryDict("size=50").copy(), (50,)) == 50


def _email(value, valid=True):
    """One canonical contact email entry."""
    return {"value": value, "valid": valid}


ANNA = {"name": "Anna Example", "emails": [_email("family@example.org")]}
BEN = {"name": "Ben Example", "emails": [_email(" FAMILY@Example.org ")]}
CARA = {"name": "Cara Example", "emails": [_email("cara@example.org")]}
DAN = {"name": "Dan Example", "emails": []}


@pytest.mark.parametrize(
    "heads, expected",
    [
        # A shared address once, with both heads.
        (
            [ANNA, ANNA | {"name": "Ben Example"}],
            "Anna Example and Ben Example: family@example.org",
        ),
        # Mixed case and stray spaces are the same address; the first
        # spelling seen is shown.
        ([ANNA, BEN], "Anna Example and Ben Example: family@example.org"),
        # One shared and one distinct address, in head order.
        (
            [ANNA, BEN | {"emails": [*BEN["emails"], _email("ben@example.org")]}],
            "Anna Example and Ben Example: family@example.org; "
            "Ben Example: ben@example.org",
        ),
        # Heads without an email are still listed, in their place.
        (
            [DAN, ANNA, DAN | {"name": "Eve Example"}, CARA],
            "Dan Example: (no email); Anna Example: family@example.org; "
            "Eve Example: (no email); Cara Example: cara@example.org",
        ),
        # Two case variants held by one head name that head once.
        (
            [{"name": "Gus Example", "emails": [_email("G@x"), _email("g@x")]}],
            "Gus Example: G@x",
        ),
        (
            [{"name": "Hal Example", "emails": [_email("hal at home", False)]}],
            "Hal Example: hal at home (not a valid address; fix in ParishSoft)",
        ),
        # An export's current data no longer has this head at all.
        (
            [ANNA, DAN | {"missing": True}],
            "Anna Example: family@example.org; Dan Example: (Not in ParishSoft)",
        ),
        ([], ""),
    ],
)
def test_head_emails_are_listed_once_per_address(heads, expected):
    """Shared head addresses are de-duplicated case-insensitively (#604)."""
    assert head_emails_text(heads) == expected


HOME = _email("home@example.org")
BROKEN = _email("home at example", False)


@pytest.mark.parametrize(
    "heads, reason, emails, shown",
    [
        # No head has an address, or there is no head at all.
        ([DAN], "no_address", [HOME], [HOME]),
        ([], "no_head", [HOME], [HOME]),
        # A head's address that isn't valid is no usable one.
        ([DAN | {"emails": [BROKEN]}], "invalid_address", [HOME], [HOME]),
        # One valid head's address is enough to hide it.
        ([DAN, ANNA], "deliverable", [HOME], []),
        # Every head's address was refused; the same address is no news.
        ([ANNA], "provider_refused", [HOME], [HOME]),
        ([ANNA], "provider_refused", [_email("FAMILY@example.org ")], []),
        ([DAN | {"emails": [BROKEN]}], "invalid_address", [BROKEN], []),
        # Its own address isn't valid: kept, to be marked.
        ([DAN], "no_address", [BROKEN], [BROKEN]),
        ([DAN], "no_address", [], []),
    ],
)
def test_the_family_records_address_shows_only_without_a_usable_head_one(
    heads, reason, emails, shown
):
    """It is worth a look only when campaign mail can use no head's (#4473)."""
    row = {"heads": heads, "reason": reason}
    assert family_record_emails(row, {"emails": emails}) == shown
    # A Family record without a contact has none.
    assert family_record_emails(row, None) == []


def test_the_family_records_address_ends_the_code_lists_emails():
    """The cell names whose address it is and that mail doesn't use it (#4473)."""
    note = (
        "(not used for campaign email: add it to a head's record in ParishSoft "
        "only if it is that head's)"
    )
    row = {"heads": [DAN], "family_record_emails": [HOME]}
    assert family_emails_text(row) == (
        f"Dan Example: (no email); Family record: home@example.org {note}"
    )
    assert family_emails_text(row | {"heads": []}) == (
        f"Family record: home@example.org {note}"
    )
    assert family_emails_text(row | {"family_record_emails": [HOME, BROKEN]}) == (
        "Dan Example: (no email); Family record: home@example.org, home at example "
        f"(not a valid address; fix in ParishSoft) {note}"
    )
    for none in ({"heads": [DAN]}, row | {"family_record_emails": []}):
        assert family_emails_text(none) == "Dan Example: (no email)"


def test_contact_details_list_each_address_with_its_heads():
    """The pane folds emails into the heads entry: one line per address (#604).

    Valid addresses are mailto links; a head without one reads "No email on
    file"; source text that is not a valid address is shown for correction
    but never linked; a local part that would start a mailto query is
    percent-encoded.
    """
    from uuid import UUID

    def pane(heads, record=()):
        """Render one row's heads-and-emails entry for the given heads."""
        html = render_to_string(
            "stewardship/directory.html",
            {
                "campaign_id": UUID(int=80),
                "metadata": {"source_generation": 1},
                "total": 1,
                "table": _table(
                    [
                        {
                            "family_name": "Example",
                            "display_name": "Example",
                            "family_duid": 1,
                            "heads": heads,
                            "head_emails": head_email_groups(heads),
                            "family_record_emails": record,
                        }
                    ]
                ),
                "query": DirectoryQuery(),
            },
        )
        assert html.count("Active heads and emails") == 1
        return html.split('<dd class="head-emails">')[1].split("</dd>")[0]

    html = pane(
        [
            ANNA | {"emails": [*ANNA["emails"], _email("not-an-address", False)]},
            BEN,
            {"name": "Cara Example", "emails": [_email("a?b@example.org")]},
            DAN,
        ]
    )
    assert html == (
        'Anna Example and Ben Example — <a href="mailto:family@example.org">'
        "family@example.org</a>"
        "<br>Anna Example — not-an-address "
        "<small>(not a valid address; fix in ParishSoft)</small>"
        '<br>Cara Example — <a href="mailto:a%3Fb@example.org">a?b@example.org</a>'
        "<br>Dan Example — No email on file"
    )
    assert pane([]) == "No active head"
    # The Family record's own address (#4473): escaped, never a link, marked
    # like a head's when it isn't valid, and in the files' words.
    note = f"<small>({FAMILY_RECORD_NOTE})</small></div>"
    assert pane([DAN], [HOME, _email("<b>home</b>", False)]) == (
        "Dan Example — No email on file"
        f'<div class="family-record">{FAMILY_RECORD} — '
        '<span translate="no">home@example.org</span>, '
        f'<span translate="no">{escape("<b>home</b>")}</span> '
        f"<small>({INVALID_EMAIL_NOTE})</small> {note}"
    )


def test_directory_audit_records_every_reach_choice():
    """Each reach word is audited and admitted by the closed schema (#388 L1)."""
    for reach in ("any", "email", "mail", "neither"):
        values = DirectoryQuery(reach=reach).audit_values()
        assert values["directory_reach"] == reach
        assert sanitize(ContextKind.ACTION, values)["directory_reach"] == reach


@pytest.mark.parametrize("reach", ["any", "email", "mail", "neither"])
def test_mail_merge_always_lists_by_postal_mail_only(reach):
    """Postal invitations are only for Families without deliverable email (#951).

    Whatever reach is asked for, mailing columns use "By postal mail only"
    and keep every other filter; the code list keeps the asked-for reach.
    """
    from uuid import uuid4

    query = DirectoryQuery(
        reach=reach, phone="yes", response="not-submitted", sort="duid"
    )
    assert query.postal() == DirectoryQuery(
        reach="mail", phone="yes", response="not-submitted", sort="duid"
    )
    campaign = uuid4()
    postal = selection_parameters(campaign, query, postal=True, mac=None)
    listed = selection_parameters(campaign, query, postal=False, mac=None)
    assert postal["filters"] == listed["filters"] | {"reach": "mail"}
    assert listed["filters"]["reach"] == reach and postal["postal"]


def test_page_address_keeps_only_link_safe_presets():
    """The address bar after an in-place answer carries closed presets only.

    A preset link's query would otherwise stay in the address bar, so a
    Reload or Back would bring it back after the reader changed a filter
    (#933). Search text or an exact code makes it the bare page; the page
    number is never carried.
    """
    from parishkit.stewardship.reports.directory_views import (
        LINK_PRESETS,
        page_address,
    )

    route = reverse("admin:family_directory")
    assert page_address(route, DirectoryQuery(), postal=False) == route
    # Each list's link query comes back unchanged.
    for preset in RESPONSE_LIST_PRESETS.values():
        query = DirectoryQuery.parse(QueryDict(urlencode(preset)))
        address = page_address(route, query, postal=False)
        assert QueryDict(address.partition("?")[2]).dict() == preset
    query = DirectoryQuery(response="started", reach="mail", page=3)
    address = page_address(route, query, postal=True)
    assert address == route + "?response=started&reach=mail&mailing=yes"
    assert set(QueryDict(address.partition("?")[2])) <= LINK_PRESETS
    for private in (
        DirectoryQuery(response="started", search="Adams"),
        DirectoryQuery(response="started", exact_code="ABCDEFGH"),
    ):
        assert page_address(route, private, postal=True) == route


def test_directory_tags_a_current_response_staff_entered():
    """Responded says "entered by Staff" only for the rows the view marks (#529).

    The view marks a Family whose effective (latest) response Staff entered
    through Open form; every other responded row just says Yes.
    """
    from uuid import UUID

    rows = [
        {
            "family_name": name,
            "display_name": name,
            "family_duid": duid,
            "family_id": str(UUID(int=duid)),
            "code": None,
            "responded": True,
        }
        for name, duid in (("Assisted", 1), ("Own", 2))
    ]
    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 2,
            "table": _table(rows),
            "query": DirectoryQuery(),
            "staff_entered": frozenset({str(UUID(int=1))}),
        },
    )
    assert html.count("(entered by Staff)") == 1
    assert html.index("Assisted") < html.index("(entered by Staff)")
    assert html.index("(entered by Staff)") < html.index(">Own<")


def test_testing_mode_follows_the_site_and_is_audited(monkeypatch):
    """The directory's mode follows the site's (#2324): no link preset or
    page address carries it, the query still holds and audits it (the
    export form and the command line send it), and a Testing read is
    admitted only while the site shows Testing answers, for every reader
    (#3151; Administrators only before, #933).
    """
    from parishkit.stewardship.reports import response_dashboard
    from parishkit.stewardship.reports.directories import NoRehearsal, admit_mode
    from parishkit.stewardship.reports.directory_views import (
        LINK_PRESETS,
        page_address,
    )

    assert "mode" not in LINK_PRESETS
    assert DirectoryQuery.parse(QueryDict("")).mode == "production"
    query = DirectoryQuery.parse(QueryDict("response=submitted&mode=testing"))
    assert query.mode == "testing"
    with pytest.raises(ValueError):
        DirectoryQuery.parse(QueryDict("mode=live"))
    with pytest.raises(ValueError):
        DirectoryQuery.parse(QueryDict("mode=testing&mode=testing"))
    values = query.audit_values()
    assert values["report_mode"] == "testing"
    assert sanitize(ContextKind.ACTION, values)["report_mode"] == "testing"
    assert DirectoryQuery().audit_values()["report_mode"] == "production"
    route = reverse("admin:family_directory")
    assert page_address(route, query, postal=False) == route + "?response=submitted"
    assert page_address(route, DirectoryQuery(mode="testing"), postal=False) == route
    campaign = uuid4()
    monkeypatch.setattr(response_dashboard, "shown_mode", lambda campaign: "testing")
    admit_mode(campaign, "testing")
    admit_mode(campaign, "production")
    # Once the site no longer shows Testing answers (it left Testing mode,
    # or the rehearsal ended), a Testing read is refused; Production never.
    # The refusal is NoRehearsal, the page's "no rehearsal" answer, never an
    # access refusal: the reader may still open the page (#3151 review).
    monkeypatch.setattr(response_dashboard, "shown_mode", lambda campaign: "production")
    admit_mode(campaign, "production")
    with pytest.raises(NoRehearsal) as refused:
        admit_mode(campaign, "testing")
    assert not isinstance(refused.value, PermissionError)


@pytest.mark.parametrize("site", ["production", "testing"])
@pytest.mark.parametrize("rehearsal", [False, True])
def test_shown_mode_is_testing_in_testing_mode_with_a_rehearsal(
    monkeypatch, site, rehearsal
):
    """Whose responses the pages show (#2324, #3151): the answers that count
    now, the same for every reader: the rehearsal's in Testing mode with an
    active rehearsal, Production otherwise. The rehearsal is read only in
    Testing mode."""
    from uuid import UUID

    from parishkit.stewardship.reports import response_dashboard

    reads = []
    monkeypatch.setattr(response_dashboard, "site_mode", lambda: site)
    monkeypatch.setattr(
        response_dashboard,
        "rehearsal_epoch",
        lambda campaign_id: (
            reads.append(campaign_id) or (UUID(int=7) if rehearsal else None)
        ),
    )
    testing = site == "testing" and rehearsal
    shown = response_dashboard.shown_mode(UUID(int=1))
    assert shown == ("testing" if testing else "production")
    scope = response_dashboard.counted_now(UUID(int=1))
    assert scope.rehearsal_epoch_id == (UUID(int=7) if testing else None)
    assert scope.response_mode == ("test" if testing else "live")
    assert bool(reads) is (site == "testing")


def test_testing_selection_pins_the_active_rehearsal(monkeypatch):
    """A Testing selection names its rehearsal; Production keeps its shape.

    The page and the export capture read the same parameters, so one result
    never mixes modes (#933). With no active rehearsal there is nothing to
    read, and the selection is refused rather than shown as Production.
    """
    from uuid import UUID

    from parishkit.stewardship.reports import response_dashboard
    from parishkit.stewardship.reports.directories import NoRehearsal

    epoch = UUID(int=7)
    monkeypatch.setattr(response_dashboard, "rehearsal_epoch", lambda campaign: epoch)
    campaign = uuid4()
    production = selection_parameters(
        campaign, DirectoryQuery(response="submitted"), postal=False, mac=None
    )
    assert "mode" not in production and "epoch" not in production
    assert "mode" not in production["filters"]
    testing = selection_parameters(
        campaign,
        DirectoryQuery(response="submitted", mode="testing"),
        postal=False,
        mac=None,
    )
    assert testing == production | {"mode": "testing", "epoch": str(epoch)}
    # An export form names the rehearsal its page showed: that one, or none.
    testing_query = DirectoryQuery(response="submitted", mode="testing")
    assert (
        selection_parameters(
            campaign, testing_query, postal=False, mac=None, rehearsal=epoch
        )
        == testing
    )
    with pytest.raises(NoRehearsal):
        selection_parameters(
            campaign, testing_query, postal=False, mac=None, rehearsal=UUID(int=8)
        )
    monkeypatch.setattr(response_dashboard, "rehearsal_epoch", lambda campaign: None)
    with pytest.raises(NoRehearsal):
        selection_parameters(
            campaign, DirectoryQuery(mode="testing"), postal=False, mac=None
        )


@pytest.mark.parametrize("testing", [False, True])
def test_testing_view_is_labelled_and_leaves_out_production_responses(testing):
    """A Testing page says so and drops Responded, which reads Production.

    There is no switch (#2324): the site's mode decides, so neither the page
    nor its filter form draws or sends a mode; only the export form names
    the mode the page showed.
    """
    from uuid import UUID

    query = DirectoryQuery(mode="testing" if testing else "production")
    page = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 1,
            "table": _table(
                [
                    {
                        "family_name": "Example",
                        "display_name": "Example",
                        "family_duid": 1,
                        "responded": True,
                    }
                ]
            ),
            "query": query,
            "query_fields": query.form_values() | {"mailing": "no"},
            "report_url": "/families/",
            "testing_responses": testing,
        },
    )
    for gone in ("directory-mode", "segmented-choice", "Responses shown"):
        assert gone not in page, gone
    filters = page.split('id="table-filters"')[1].split("</form>")[0]
    assert 'name="mode"' not in filters
    assert ("data-testing-responses" in page) is testing
    assert ('data-sort-column="responded"' in page) is not testing
    # Why Responded goes is the family-directory topic's to say (#3196).
    assert "So the Responded column, which shows live responses" in topic_text()


@pytest.mark.parametrize("mode", [None, "production", "testing"])
def test_directory_exports_audit_and_admit_their_mode(monkeypatch, mode):
    """Each directory export's audit names its mode; any mode downloads.

    Captures from before the Testing switch have no ``mode`` and are
    Production (#933). A Testing file is the page's view, so a Staff
    requester downloads it as an Administrator does, while its rehearsal
    still counts (#3151).
    """
    from types import SimpleNamespace

    from parishkit.stewardship.audit.schemas import Action
    from parishkit.stewardship.reports import export_services, response_dashboard
    from parishkit.stewardship.reports.export_models import ExportRequest
    from parishkit.stewardship.reports.testing_files import RehearsalEnded

    parameters = {"filters": {}, "postal": False, "exact": False, "family_id": None}
    epoch = uuid4()
    if mode is not None:
        parameters["mode"] = mode
    if mode == "testing":
        parameters["epoch"] = str(epoch)
    monkeypatch.setattr(response_dashboard, "rehearsal_epoch", lambda campaign: epoch)
    requester = uuid4()
    request = ExportRequest(
        campaign_id=uuid4(),
        report="family_directory",
        format="csv",
        parameters=parameters,
        requester_id=requester,
    )
    recorded = []
    monkeypatch.setattr(
        export_services,
        "record_action",
        lambda action, **evidence: recorded.append(evidence["context"]),
    )
    export_services.audit(Action.EXPORT_REQUESTED, request, requester, outcome="x")
    shown = mode or "production"
    # The report kind and format too (#1398).
    assert recorded == [
        {"outcome": "x", "report": "family_directory", "format": "csv"}
        | {"report_mode": shown}
    ]
    assert sanitize(ContextKind.ACTION, {"report_mode": shown})
    monkeypatch.setattr(export_services, "allows", lambda principal, need: True)
    for roles, admitted in (({"administrator"}, True), ({"staff"}, True)):
        principal = SimpleNamespace(identity=requester, roles=frozenset(roles))
        monkeypatch.setattr(
            export_services,
            "current_principal",
            lambda store, user, principal=principal: principal,
        )
        if admitted:
            assert export_services.authorize(None, requester, request=request)
        else:
            with pytest.raises(PermissionError):
                export_services.authorize(None, requester, request=request)
    # Go-live, or a new rehearsal, ends the file with its answers.
    monkeypatch.setattr(response_dashboard, "rehearsal_epoch", lambda campaign: None)
    if mode == "testing":
        with pytest.raises(RehearsalEnded):
            export_services.authorize(None, requester, request=request)
    else:
        assert export_services.authorize(None, requester, request=request)


@pytest.mark.parametrize(
    "report, mode, name",
    [
        ("family_directory", None, "family_directory.csv"),
        ("family_directory", "production", "family_directory.csv"),
        ("family_directory", "testing", "family_directory-testing.csv"),
        ("postal_outreach", "testing", "postal_outreach-testing.csv"),
        ("financial", "testing", "financial-testing.csv"),
        ("family_timeline", "testing", "family_timeline-testing.csv"),
        ("family_timeline", "production", "family_timeline.csv"),
        ("participation", "testing", "participation-testing.csv"),
        ("additional_information", None, "additional_information.csv"),
    ],
)
def test_a_testing_export_says_so_in_its_file_name(report, mode, name):
    """Every Testing export's name carries the mode (#933, #3151)."""
    from parishkit.stewardship.reports.export_models import ExportRequest
    from parishkit.stewardship.reports.export_views import file_name

    parameters = {"filters": {}} | ({"mode": mode} if mode else {})
    job = ExportRequest(report=report, format="csv", parameters=parameters)
    assert file_name(job) == name
