"""The Users page (#952 slice 5), rendered from the real templates and helpers.

Each Users page is served with its three tabs (#3146): the path itself shows
Users, and ``LEADERS_TAB`` and ``EMAILS_TAB`` after it the other two
(``_pages``). The browser checks need no database:

- ``LIST``: four users, read by admin@example.org (``READER``), whose own
  row has no Delete. The Administrator signed in with one recorded
  identity; a Staff user has a long address and Name (cut short with an
  ellipsis); a Ministry leader has two identities; another Administrator
  never signed in. It is sorted by Email, and by Role descending at its
  Role heading's address. Its Delete posts to ``DELETE``, which answers as
  the server does: a redirect to the change's status page, here already
  Applied, after which the dialog redraws the table from ``LIST``'s refresh
  address, without the Ministry leader.
- ``SINGLE``: only the Administrator, who has no Delete, and no ParishSoft
  Ministry leader waiting for a user, so both Import buttons are
  unavailable with the reason.
- ``PENDING``: a change's status page still applying, for the follow-up's
  refused status read; ``LIST_PENDING`` is ``LIST`` whose Delete posts to
  ``DELETE_PENDING``, which redirects there.
- ``LIST``'s Leaders to add tab lists ``LEADERS``, three ParishSoft Ministry
  leaders without a user (#952 slice 6), and counts two with no email. Its
  Import selected and Import all post to ``IMPORT``, which answers with the
  Import Ministry leaders review fragment of two of them with one skipped,
  for the review dialog (#750), with one more hidden field (``extra``)
  besides its preview. Its Apply posts to ``APPLY``, which
  redirects to the Applied status page, after which the table is
  redrawn from ``LIST``'s refresh address. ``LIST_CONFIRM`` is the same
  page whose import posts to ``IMPORT_CONFIRM``, which answers as Import
  selected does when every ticked leader is imported: a confirmation
  (#1356) for one leader.
- ``LIST``'s Email leaders tab, Email Ministry leaders (#1592), lists
  ``EMAIL_ROWS``: one leader never emailed, one emailed and delivered. Its
  Email selected posts to ``EMAILS``, which answers with the
  review of two leaders' emails in Testing with one skipped; the dialog's
  Apply posts there too. ``LIST_EMAILS`` is ``LIST`` whose regions redraw
  from ``EMAILED``, where the never-emailed leader's email is queued;
  ``EMAILS_UNAVAILABLE`` has no current campaign with Ministries, so the
  section says so in place of the table.
- ``LIST_FOLLOW`` (#2419, "Import, then email"): ``LIST`` whose import
  posts to ``IMPORT_FOLLOW``, Step 1 of 2: a confirmation for Ann Jones
  naming its email step at ``STEP`` (its marker and a request key). Once
  Apply is applied the page is redrawn from ``FOLLOWED`` (Ann a Ministry
  leader user, never emailed) and the step posts to ``STEP``, which answers
  Step 2 of 2 for her with the See the email sample; its Send 1 email posts
  there too and redraws from ``FOLLOWED_EMAILED`` (her email queued).
  ``LIST_FOLLOW_ALL``'s Import all posts to ``IMPORT_FOLLOW_ALL``, the full
  review of all three leaders, whose step at ``STEP_ALL`` reviews three
  emails. ``LIST_FOLLOW_GONE`` redraws from ``FOLLOWED_GONE``, whose email
  section is unavailable (``EMAILS_UNAVAILABLE``'s). ``LIST_PAUSED``'s
  import (``IMPORT_PAUSED``) says mail is paused instead of naming a step;
  ``LIST_STEP_REFUSED``'s step (``STEP_REFUSED``) is refused as paused
  mail is after an applied import.
- ``LEADERS_WIDE``: ``LIST`` whose leaders table holds ``WIDE_LEADERS``
  (#2342): seven-digit Member DUIDs, and a leader of every Ministry in
  ``MANY_MINISTRIES``, whose whole list wraps within the row.
- ``NEW``: New user. Its Email lookup posts to ``NAMES``, which answers two
  ParishSoft names; ``NEW_TAKEN``'s posts to ``NAMES_TAKEN``, which answers
  that the address is already a user. Review posts to ``REVIEW_POST``, which
  answers with the New user review fragment; the dialog's Apply posts to
  ``APPLY`` (Applied at once), then returns to ``LIST``.
- ``NEW_PENDING``: New user whose Apply posts to ``APPLY_PENDING``, whose
  change stays Applying; ``NEW_INVALID``: Review posts to
  ``REVIEW_INVALID``, which answers 400 with the page drawn again with the
  Name's error and the summary; ``NEW_STALE``: Review posts to
  ``REVIEW_STALE``, which answers 409 with a refusal in the server's words;
  ``NEW_REFUSED``: Apply posts to ``APPLY_REFUSED``, which answers 400 with
  the request's own refusal (``APPLY_REFUSAL``), as a self-demotion is.
  ``NEW_REFUSED_FORM`` serves ``REVIEW_INVALID``'s page as a page of its
  own (#3073).
- ``NEW_BEHIND``: New user whose Review (``REVIEW_BEHIND``) says that an
  earlier change still waits (#4103).
- ``NEW_LEADS_NONE``: New user whose Review (``REVIEW_LEADS_NONE``) says that
  the new Ministry leader's address leads nothing (#4054); ``NO_CAMPAIGN_LIST``:
  Users with no campaign that asks about Ministries, so nobody to import.
- ``NEW_VOIDS`` and ``LIST_VOIDS``: New user, whose Review (``REVIEW_VOIDS``) says
  that the test email will no longer count, and Users, whose Delete dialog does
  (#4500).
- ``EDIT_ONLY``: Edit user for the only Administrator: the lower roles are
  unavailable with the reason; ``EDIT_OWN``: the reader's own Edit user
  while another Administrator remains, the same; ``EDIT``: Edit user for
  the Ministry leader, with two identities, one disabled, whose Review posts
  to ``EDIT_REVIEW``, which answers with the change of that user's role.
- ``LIST_PLEDGES``: Users with ``DESIGNATED``, a Staff user holding the
  Family pledges designation (#3018), whose Role cell has its chip, beside
  ``STAFF``, who has none. ``EDIT_PLEDGES``: Edit user for ``DESIGNATED``,
  whose Family pledges box is ticked; its Review posts to
  ``PLEDGES_REVIEW``, which answers with the box unticked: "Family pledges:
  Yes → No".
- ``HELP_LIST`` and ``HELP_NEW``: Users and New user drawn with their Help
  control (#3196), which opens the users topic.

``POSTS`` lists the fixture server's answers to the pages' POSTs; it is
filled in by ``components``, before the server starts.
"""

import json
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

from django import forms
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.change_waits import EarlierChange, MailWait
from parishkit.stewardship.accounts.leader_email_views import (
    IMPORTED,
    NO_CAMPAIGN,
    PAUSED,
    PAUSED_AGAIN_FIX,
    STEP_PAUSED,
    strip_links,
)
from parishkit.stewardship.accounts.leader_email_views import PREFIX as EMAIL_PREFIX
from parishkit.stewardship.accounts.leader_emails import (
    EMAIL_SORTING,
    LeaderFacts,
)
from parishkit.stewardship.accounts.leader_emails import (
    SKIP_REASONS as EMAIL_SKIP_REASONS,
)
from parishkit.stewardship.accounts.leader_import import (
    LEADER_SORTING,
    SKIP_REASONS,
)
from parishkit.stewardship.accounts.leader_import_views import LEADERS as UNREAD
from parishkit.stewardship.accounts.leader_import_views import PREFIX as LEADER_PREFIX
from parishkit.stewardship.accounts.user_changes import plan_changes, saved_users
from parishkit.stewardship.accounts.user_reads import USER_SORTING, user_list
from parishkit.stewardship.accounts.user_views import (
    DELETE_BODY,
    OWN_DELETE,
    PREFIX,
    TABS_ID,
    TEST_VOIDED,
    UserForm,
    _entry_context,
    never_signed_in,
    review_lines,
    table_rows,
    user_tabs,
)
from parishkit.stewardship.help import rendering
from parishkit.stewardship.jobs.leader_email_content import (
    LeaderEmailFacts,
    LeaderMinistry,
    render_leader_email,
)
from parishkit.stewardship.web.part_status import part_status
from parishkit.stewardship.web.tables import paginate

from ..policy_factory import user

# What opens a Users page's second and third tab (#3146).
LEADERS_TAB = "?tab=leaders"
EMAILS_TAB = "?tab=emails"
LIST = "/users"
SINGLE = "/users-single"
DELETED = "/users-one-deleted"
DELETE = "/users/deletion"
APPLIED = "/users-change-applied"
PENDING = "/users-change-pending"
LIST_PENDING = "/users-delete-pending"
DELETE_PENDING = "/users/deletion-pending"
NEW = "/user-new"
NEW_TAKEN = "/user-new-taken"
NAMES = "/user-names"
NAMES_TAKEN = "/user-names-taken"
REVIEW_POST = "/user-new/review"
REVIEW_LEADS_NONE = "/user-new/review-leads-none"
NEW_LEADS_NONE = "/user-new-leads-none"
# The portal's address in New user's dialog (#4330), long enough to break on
# a phone.
SIGN_IN_ADDRESS = "https://stewardship.a-long-parish-name.example.org/admin/"
REVIEW_BEHIND = "/user-new/review-behind"
NEW_BEHIND = "/user-new-behind"
NO_CAMPAIGN_LIST = "/users-no-campaign"
REVIEW_VOIDS = "/user-new/review-voids"
NEW_VOIDS = "/user-new-voids"
LIST_VOIDS = "/users-voids"
REVIEW_INVALID = "/user-new/review-invalid"
REVIEW_STALE = "/user-new/review-stale"
EDIT_REVIEW = "/user-edit/review"
NEW_PENDING = "/user-new-pending"
NEW_INVALID = "/user-new-invalid"
NEW_STALE = "/user-new-stale"
NEW_REFUSED = "/user-new-refused"
# New user drawn again with the Name's error and the summary, as
# REVIEW_INVALID answers it, served as a page of its own for the fit test
# (#3073).
NEW_REFUSED_FORM = "/user-new-refused-form"
APPLY_REFUSED = "/users/apply-refused"
APPLY_REFUSAL = "You can't remove your own Administrator role."
APPLY = "/users/apply"
APPLY_PENDING = "/users/apply-pending"
STALE_REFUSAL = "Another Administrator changed the users meanwhile."
EDIT = "/user-edit"
EDIT_ONLY = "/user-edit-only"
EDIT_OWN = "/user-edit-own"
# The Family pledges designation (#3018).
LIST_PLEDGES = "/users-pledges"
# Users with no address or Name too long for the table at laptop width (#3146).
LIST_ORDINARY = "/users-ordinary"
EDIT_PLEDGES = "/user-edit-pledges"
PLEDGES_REVIEW = "/user-edit-pledges/review"
# The signed-in Administrator the pages are drawn for.
READER = "admin@example.org"
IMPORT = "/users/leaders/import"
# The Users page whose leaders could not be read (#1863), and its
# notice's status answers: ready after the reader's own view, and still
# waiting for newer ParishSoft data.
LEADERS_UNREAD = "/users-leaders-unread"
LEADERS_READY = "/users-leaders-ready"
LEADERS_WAITING = "/users-leaders-waiting"
# Users whose import answers a confirmation (#1356): every ticked leader is
# imported, nobody skipped.
LIST_CONFIRM = "/users-import-confirm"
IMPORT_CONFIRM = "/users/leaders/import-confirm"
# Import, then email (#2419): the import's follow-on email review.
LIST_FOLLOW = "/users-import-then-email"
IMPORT_FOLLOW = "/users/leaders/import-follow"
FOLLOWED = "/users-imported"
FOLLOWED_EMAILED = "/users-imported-emailed"
STEP = "/users/leader-emails-step"
LIST_FOLLOW_ALL = "/users-import-all-then-email"
IMPORT_FOLLOW_ALL = "/users/leaders/import-follow-all"
FOLLOWED_ALL = "/users-imported-all"
STEP_ALL = "/users/leader-emails-step-all"
LIST_FOLLOW_GONE = "/users-import-then-unavailable"
FOLLOWED_GONE = "/users-imported-unavailable"
LIST_PAUSED = "/users-import-paused"
IMPORT_PAUSED = "/users/leaders/import-paused"
LIST_STEP_REFUSED = "/users-import-step-refused"
IMPORT_STEP_REFUSED = "/users/leaders/import-step-refused"
STEP_REFUSED = "/users/leader-emails-step-refused"
# Email Ministry leaders (#1592).
EMAILS = "/users/leader-emails"
LIST_EMAILS = "/users-emails"
EMAILED = "/users-emailed"
EMAILS_UNAVAILABLE = "/users-emails-unavailable"
# #3196: the pages drawn with their Help control.
HELP_LIST = "/page-help/users"
HELP_NEW = "/page-help/user-new"
LEADERS_WIDE = "/users-leaders-wide"
LONG_EMAIL = "a-very-long-address-for-the-parish-office-staff@stewardship.example.org"
LONG_NAME = "Montgomery-Fitzwilliam, Bartholomew Alexander Christopher"
SUGGESTED = ["Smith, Ann", "Smith, Bob"]
POSTS = {}

ADMIN = user("admin@example.org", "administrator", "Admin, Ada")
SECOND = user("second@example.org", "administrator", "Second, Sal")
STAFF = user(LONG_EMAIL, "staff", LONG_NAME)
LEADER = user("leader@example.org", "ministry_leader", "Leader, Lee")
# Wider than the 14rem the Users page once cut an address at (#3146).
PLEDGES_EMAIL = "pat.pledges@stewardship.example.org"
DESIGNATED = user(PLEDGES_EMAIL, "staff", "Pledges, Pat")
DESIGNATED["values"]["pledges"] = True
MOMENT = datetime(2026, 9, 19, 15, 4, tzinfo=UTC)


def leader_row(email, name, duid, ministries):
    """One leaders-table row as ``leader_import.table_rows`` shapes it."""
    return {
        "email": email,
        "name": name,
        "member_duid": duid,
        "ministries": list(range(1, len(ministries) + 1)),
        "ministry_names": ministries,
    }


# A leader of many Ministries, in table_rows' alphabetical order (#2342):
# the Ministries led cell lists all of them, so its row grows taller.
MANY_MINISTRIES = [
    "Altar servers",
    "Bereavement ministry",
    "Catechists",
    "Choir",
    "Food pantry",
    "Greeters",
    "Homebound visitors",
    "Hospitality",
    "Lectors",
    "Marriage preparation",
    "Prayer shawl ministry",
    "St. Vincent de Paul",
    "Ushers",
    "Youth ministry",
]
WIDE_LEADERS = [
    leader_row("ana@example.org", "Garcia, Ana", 1234567, ["Choir"]),
    leader_row("many@example.org", "Many, Mary", 7654321, MANY_MINISTRIES),
]

LEADERS = [
    leader_row("ann.jones@example.org", "Jones, Ann", 901, ["Choir"]),
    leader_row(
        "bob.smith@example.org",
        "Smith, Bob",
        902,
        ["Choir", "Food pantry", "Lectors", "Ushers", "Youth ministry"],
    ),
    leader_row("cy.young@example.org", "Young, Cy", 903, ["Ushers"]),
]


def email_row(email, name, *, login=None, emailed=None, label="Never"):
    """One Email Ministry leaders row as ``leader_emails.leader_rows`` shapes it."""
    return {
        "email": email,
        "name": name,
        "last_login": login,
        "last_emailed": emailed,
        "emailed_label": label,
        "emailed_failed": label.startswith("Failed"),
    }


EMAIL_ROWS = [
    email_row("leader@example.org", "Leader, Lee"),
    email_row(
        "cy.young@example.org",
        "Young, Cy",
        login=MOMENT,
        emailed=MOMENT,
        label="Delivered",
    ),
]
# EMAIL_ROWS once Ann Jones is imported (#2419), then once she is emailed.
IMPORTED_ROWS = [email_row("ann.jones@example.org", "Jones, Ann"), *EMAIL_ROWS]
IMPORTED_EMAILED_ROWS = [
    email_row(
        "ann.jones@example.org",
        "Jones, Ann",
        emailed=MOMENT,
        label="Still sending (queued)",
    ),
    *EMAIL_ROWS,
]
# EMAIL_ROWS once the never-emailed leader's email is queued.
QUEUED_ROWS = [
    email_row(
        "leader@example.org",
        "Leader, Lee",
        emailed=MOMENT,
        label="Still sending (queued)",
    ),
    EMAIL_ROWS[1],
]


def identity(email, number=0, *, login=None, disabled=False):
    """One recorded identity as ``policy_identities`` reads it."""
    return {
        "id": uuid5(NAMESPACE_URL, f"{email}/{number}"),
        "email": email,
        "hosted_domain": None,
        "disabled": disabled,
        "last_login": login,
    }


IDENTITIES = [
    identity("admin@example.org", login=MOMENT),
    identity(LONG_EMAIL, login=MOMENT),
    identity("leader@example.org", 0),
    identity("leader@example.org", 1, disabled=True),
]


class Request:
    """Just what ``_entry_context`` reads from a request: its path."""

    def __init__(self, path):
        """Keep the page's own address."""
        self.path = path


def _list(
    path,
    values,
    records,
    *,
    tab="users",
    sort="email",
    refresh=LIST,
    delete=DELETE,
    leaders=LEADERS,
    import_url=IMPORT,
    emails=EMAIL_ROWS,
    emails_unavailable=None,
    leaders_status=None,
):
    """The Users page at ``path`` for ``records``, sorted by ``sort``, with
    ``leaders`` and the Email Ministry leaders rows ``emails``, drawn at
    ``tab``; ``leaders_status`` instead says the leaders could not be read
    (#1863)."""
    rows = user_list(records, IDENTITIES)
    email_table = paginate(
        emails,
        {f"{EMAIL_PREFIX}sort": "name"},
        prefix=EMAIL_PREFIX,
        carry=[("tab", "emails")],
        sorting=EMAIL_SORTING,
    )
    leader_table = paginate(
        leaders,
        {f"{LEADER_PREFIX}sort": "name"},
        prefix=LEADER_PREFIX,
        carry=[("tab", "leaders")],
        sorting=LEADER_SORTING,
    )
    table = paginate(
        table_rows(rows, saved_users(records), READER),
        {f"{PREFIX}sort": sort},
        prefix=PREFIX,
        carry=[("tab", "users")],
        sorting=USER_SORTING,
    )
    drawn = {
        "users": table,
        "leaders": None if leaders_status else leader_table,
        "emails": None if emails_unavailable else email_table,
    }
    return (
        "text/html",
        render_to_string(
            "stewardship/users.html",
            values
            | {
                "tabs": user_tabs(path, {"tab": tab}, drawn),
                "tabs_id": TABS_ID,
                "table": table,
                "base_digest": "a" * 64,
                "refresh_url": refresh if tab == "users" else f"{refresh}?tab={tab}",
                "new_url": NEW,
                "delete_url": delete,
                "delete_reason": OWN_DELETE,
                "delete_body": DELETE_BODY,
                "never_signed_in": never_signed_in(rows),
                "leaders": leader_table,
                "leaders_unreachable": 2 if leaders else 0,
                "import_url": import_url,
                "apply_url": APPLY,
                "emails": email_table,
                "emails_unavailable": emails_unavailable,
                "emails_url": EMAILS,
            }
            | (
                {
                    "leaders": None,
                    "leaders_unavailable": True,
                    "leaders_status": leaders_status,
                }
                if leaders_status
                else {}
            ),
        ),
    )


def _pages(path, values, records, **choices):
    """The Users page at ``path`` with each of its tabs, by address: the path
    itself draws the default, Users, as does that tab's own address."""
    tabs = {"": "users", "?tab=users": "users"}
    tabs |= {LEADERS_TAB: "leaders", EMAILS_TAB: "emails"}
    return {
        path + view: _list(path, values, records, tab=tab, **choices)
        for view, tab in tabs.items()
    }


def _entry(
    values,
    records,
    *,
    record=None,
    names_url=NAMES,
    post=REVIEW_POST,
    apply=APPLY,
    form=None,
    errors=None,
):
    """New user, or Edit user for ``record``; ``form`` and ``errors`` draw a
    refused Review as ``user_views._entry_page`` does."""
    users = saved_users(records)
    current = None if record is None else users[record["id"]]
    initial = (
        {"role": "ministry_leader"}
        if record is None
        else {
            "name": current["name"],
            "role": current["role"],
            "pledges": current.get("pledges") is True,
        }
    )
    # The page reads the identities from PortalUser; here, from the sample.
    known = [
        {"id": str(item["id"]), "disabled": item["disabled"]}
        for item in IDENTITIES
        if current is not None and item["email"] == current["email"]
    ]
    context = _entry_context(
        Request(post),
        form or UserForm(initial=initial, new=record is None),
        user=current,
        user_id=None if record is None else record["id"],
        users=users,
        digest="a" * 64,
        identities=known,
        own_email=READER,
    )
    context |= {
        "post_url": post,
        "list_url": LIST,
        "names_url": names_url,
        "apply_url": apply,
    }
    if errors:
        context["errors"] = errors
    return (
        "text/html",
        render_to_string("stewardship/user-entry.html", values | context),
    )


def sample(email, name, ministries):
    """The See the email sample (#2419) of ``email``'s email, in Testing,
    compiled by the send's own renderer as the review's view does."""
    subject, html, _text, _routed = render_leader_email(
        LeaderEmailFacts(
            parish="St. Example Parish",
            campaign="Stewardship 2027",
            public_origin="https://stewardship.example",
            mode="testing",
            testing_recipient="test@example.org",
            ministries={email: ministries},
        ),
        email,
    )
    return {"name": name, "subject": subject, "html": strip_links(html)}


def email_step(leaders):
    """Step 2 of 2 for ``leaders`` just imported (#2419): one Choir each, in
    Testing, with the See the email sample."""
    ministries = (LeaderMinistry(4, "Choir", 2, 1),)
    return render_to_string(
        "stewardship/user-leader-emails.html",
        {
            "emailed": [
                {
                    "email": row["email"],
                    "name": row["name"],
                    "facts": LeaderFacts(row["email"], ministries),
                }
                for row in leaders
            ],
            "skipped": [],
            "remaining": 0,
            "testing_recipient": "test@example.org",
            "preview": "synthetic-preview",
            "imported": len(leaders),
            "sample": sample(leaders[0]["email"], leaders[0]["name"], ministries),
        },
    )


def components(context, admin):
    """Every page above, and the POST answers (see the module docstring)."""
    values = context | {"admin_chrome": admin}
    records = [ADMIN, SECOND, STAFF, LEADER]
    (change,), _patch = plan_changes(
        records,
        [{"email": "new@example.org", "name": "Smith, Ann", "role": "staff"}],
    )
    review = render_to_string(
        "stewardship/user-review.html",
        {
            "change": change,
            "lines": [],
            "preview": "synthetic-preview",
            "sign_in_address": SIGN_IN_ADDRESS,
        },
    )
    # The notice as the review's Apply form draws it for a signed-in reader.
    waiting = MailWait(
        1,
        "/live-change-email",
        earlier=EarlierChange(
            datetime(2026, 12, 28, 15, 42, tzinfo=UTC), url="/live-change-first"
        ),
    )
    notice = render_to_string(
        "stewardship/review-earlier-change.html", {"wait": waiting, "may_settle": True}
    )
    behind_review = review.replace("<form", f"{notice}<form", 1)
    voids_review = render_to_string(
        "stewardship/user-review.html",
        {
            "change": change,
            "lines": [],
            "preview": "synthetic-preview",
            "sign_in_address": SIGN_IN_ADDRESS,
            "test_voided": TEST_VOIDED,
        },
    )
    (leads_none,), _patch = plan_changes(
        records,
        [{"email": "n@example.org", "name": "Smith, Ann", "role": "ministry_leader"}],
    )
    leads_none_review = render_to_string(
        "stewardship/user-review.html",
        {
            "change": leads_none,
            "lines": [],
            "preview": "synthetic-preview",
            "leads_none": True,
            "sign_in_address": SIGN_IN_ADDRESS,
        },
    )
    (edited,), _patch = plan_changes(
        records, [{"id": LEADER["id"], "name": "Leader, Lee", "role": "staff"}]
    )
    edit_review = render_to_string(
        "stewardship/user-review.html",
        {
            "change": edited,
            "lines": review_lines(edited),
            "preview": "synthetic-preview",
        },
    )
    # Unticking the Family pledges designation (#3018).
    (unticked,), _patch = plan_changes(
        [*records, DESIGNATED], [{"id": DESIGNATED["id"], "pledges": False}]
    )
    pledges_review = render_to_string(
        "stewardship/user-review.html",
        {
            "change": unticked,
            "lines": review_lines(unticked),
            "preview": "synthetic-preview",
        },
    )
    # New user refused for its Name, drawn again as the server draws it.
    invalid = UserForm({"email": "new@example.org", "name": " ", "role": "staff"})
    assert invalid.is_valid()
    invalid.add_error(
        "name", forms.ValidationError("Enter a name.", code="name_required")
    )
    leader_review = render_to_string(
        "stewardship/user-leader-import.html",
        {
            "added": LEADERS[:2],
            "skipped": [
                {
                    "email": "cy.young@example.org",
                    "reason": "user",
                    "reason_label": SKIP_REASONS["user"],
                }
            ],
            "remaining": 0,
            "limit": 100,
            "preview": "synthetic-preview",
        },
    )
    # Another hidden field, as a later editor's version would be: Apply
    # posts every hidden field of the review, not only its preview.
    leader_review = leader_review.replace(
        "data-review-preview>",
        'data-review-preview><input type="hidden" name="extra" value="kept">',
    )
    leader_confirm = render_to_string(
        "stewardship/user-leader-import.html",
        {
            "added": LEADERS[:1],
            "skipped": [],
            "remaining": 0,
            "limit": 100,
            "preview": "synthetic-preview",
            "confirmation": True,
        },
    )

    # Import, then email (#2419): Step 1 of 2 for Ann Jones, for all three,
    # and with mail paused; and their steps.
    def leader_step(added, url, *, confirmation=True, blocked=None):
        """An import review naming its email step at ``url`` (or ``blocked``)."""
        return render_to_string(
            "stewardship/user-leader-import.html",
            {
                "added": added,
                "skipped": [],
                "remaining": 0,
                "limit": 100,
                "preview": "synthetic-preview",
                "confirmation": confirmation,
                "next_step": None if blocked else {"url": url, "key": uuid4()},
                "step_blocked": blocked,
            },
        )

    leader_follow = leader_step(LEADERS[:1], STEP)
    leader_follow_all = leader_step(LEADERS, STEP_ALL, confirmation=False)
    leader_paused = leader_step(LEADERS[:1], None, blocked=STEP_PAUSED)
    leader_step_refused = leader_step(LEADERS[:1], STEP_REFUSED)
    step_review = email_step(LEADERS[:1])
    step_all_review = email_step(LEADERS)
    email_review = render_to_string(
        "stewardship/user-leader-emails.html",
        {
            "emailed": [
                {
                    "email": "leader@example.org",
                    "name": "Leader, Lee",
                    "facts": LeaderFacts(
                        "leader@example.org",
                        (
                            LeaderMinistry(4, "Choir", 2, 1),
                            LeaderMinistry(9, "Food pantry", 0, 0),
                        ),
                    ),
                },
                {
                    "email": "cy.young@example.org",
                    "name": "Young, Cy",
                    "facts": LeaderFacts(
                        "cy.young@example.org", (LeaderMinistry(5, "Ushers", 0, 3),)
                    ),
                },
            ],
            "skipped": [
                {
                    "email": "ann.jones@example.org",
                    "reason": "no_ministry",
                    "reason_label": EMAIL_SKIP_REASONS["no_ministry"],
                }
            ],
            "remaining": 0,
            "testing_recipient": "test@example.org",
            "preview": "synthetic-preview",
            "sample": sample(
                "leader@example.org",
                "Leader, Lee",
                (
                    LeaderMinistry(4, "Choir", 2, 1),
                    LeaderMinistry(9, "Food pantry", 0, 0),
                ),
            ),
        },
    )
    status = render_to_string(
        "stewardship/configuration-request.html",
        values | {"receipt": {"request_id": uuid4(), "state": "applied"}},
    )
    pending = render_to_string(
        "stewardship/configuration-request.html",
        values | {"receipt": {"request_id": uuid4(), "state": "validating"}},
    )

    def helped(*topic):
        """The page's context with the Help control opening ``topic``."""
        return context | {
            "admin_chrome": admin | {"page_help": rendering.topic_url(*topic)}
        }

    responses = {
        **_pages(LIST, values, records, refresh=DELETED),
        HELP_LIST: _list(LIST, helped("users"), records, refresh=DELETED),
        HELP_NEW: _entry(helped("users", "change"), records),
        # A heading keeps the table's page size and starts at page 1.
        f"{LIST}?tab=users&users_size=50&users_sort=-role": _list(
            LIST, values, records, sort="-role"
        ),
        f"{LIST}?tab=users&users_size=50&users_sort=email": _list(
            LIST, values, records
        ),
        **_pages(DELETED, values, [ADMIN, SECOND, STAFF], refresh=DELETED),
        **_pages(SINGLE, values, [ADMIN], refresh=SINGLE, leaders=[], emails=[]),
        **_pages(LIST_EMAILS, values, records, refresh=EMAILED),
        **_pages(EMAILED, values, records, refresh=EMAILED, emails=QUEUED_ROWS),
        **_pages(EMAILS_UNAVAILABLE, values, records, emails_unavailable=NO_CAMPAIGN),
        NEW: _entry(values, records),
        NEW_TAKEN: _entry(values, records, names_url=NAMES_TAKEN),
        EDIT: _entry(values, records, record=LEADER, post=EDIT_REVIEW),
        NEW_PENDING: _entry(values, records, apply=APPLY_PENDING),
        NEW_INVALID: _entry(values, records, post=REVIEW_INVALID),
        NEW_STALE: _entry(values, records, post=REVIEW_STALE),
        NEW_LEADS_NONE: _entry(values, records, post=REVIEW_LEADS_NONE),
        NEW_BEHIND: _entry(values, records, post=REVIEW_BEHIND),
        NEW_VOIDS: _entry(values, records, post=REVIEW_VOIDS),
        LIST_VOIDS: _list(LIST_VOIDS, values | {"test_voided": TEST_VOIDED}, records),
        **_pages(
            NO_CAMPAIGN_LIST,
            values | {"leaders_no_campaign": True},
            [ADMIN],
            refresh=NO_CAMPAIGN_LIST,
            leaders=[],
            emails_unavailable=NO_CAMPAIGN,
        ),
        NEW_REFUSED: _entry(values, records, apply=APPLY_REFUSED),
        NEW_REFUSED_FORM: _entry(
            values,
            records,
            post=REVIEW_INVALID,
            form=invalid,
            errors=[{"message": "Enter a name.", "field_id": "id_name"}],
        ),
        EDIT_ONLY: _entry(values, [ADMIN, STAFF], record=ADMIN, post=EDIT_ONLY),
        EDIT_OWN: _entry(values, records, record=ADMIN, post=EDIT_OWN),
        **_pages(
            LIST_PLEDGES,
            values,
            [ADMIN, DESIGNATED, STAFF],
            refresh=LIST_PLEDGES,
            emails=[],
        ),
        **_pages(
            LIST_ORDINARY, values, [ADMIN, DESIGNATED, LEADER], refresh=LIST_ORDINARY
        ),
        EDIT_PLEDGES: _entry(
            values, [*records, DESIGNATED], record=DESIGNATED, post=PLEDGES_REVIEW
        ),
        APPLIED: ("text/html", status),
        PENDING: ("text/html", pending),
        **_pages(LIST_PENDING, values, records, delete=DELETE_PENDING),
        **_pages(LIST_CONFIRM, values, records, import_url=IMPORT_CONFIRM),
        **_pages(
            LIST_FOLLOW, values, records, import_url=IMPORT_FOLLOW, refresh=FOLLOWED
        ),
        **_pages(
            FOLLOWED,
            values,
            records,
            refresh=FOLLOWED_EMAILED,
            leaders=LEADERS[1:],
            emails=IMPORTED_ROWS,
        ),
        **_pages(
            LIST_FOLLOW_ALL,
            values,
            records,
            import_url=IMPORT_FOLLOW_ALL,
            refresh=FOLLOWED_ALL,
        ),
        **_pages(
            FOLLOWED_ALL,
            values,
            records,
            refresh=FOLLOWED_EMAILED,
            leaders=[],
            emails=IMPORTED_ROWS,
        ),
        **_pages(
            LIST_FOLLOW_GONE,
            values,
            records,
            import_url=IMPORT_FOLLOW,
            refresh=FOLLOWED_GONE,
        ),
        **_pages(
            FOLLOWED_GONE,
            values,
            records,
            refresh=FOLLOWED_GONE,
            leaders=LEADERS[1:],
            emails_unavailable=NO_CAMPAIGN,
        ),
        **_pages(LIST_PAUSED, values, records, import_url=IMPORT_PAUSED),
        **_pages(
            LIST_STEP_REFUSED,
            values,
            records,
            import_url=IMPORT_STEP_REFUSED,
            refresh=FOLLOWED,
        ),
        **_pages(
            FOLLOWED_EMAILED,
            values,
            records,
            refresh=FOLLOWED_EMAILED,
            leaders=LEADERS[1:],
            emails=IMPORTED_EMAILED_ROWS,
        ),
        **_pages(
            LEADERS_WIDE, values, records, refresh=LEADERS_WIDE, leaders=WIDE_LEADERS
        ),
        **_pages(
            LEADERS_UNREAD,
            values,
            records,
            refresh=LEADERS_UNREAD,
            leaders_status=part_status(UNREAD, shown=3, retry=True),
        ),
        LEADERS_READY: (
            "text/html",
            render_to_string(
                "stewardship/components/part-status.html",
                {"part_status": part_status(UNREAD, shown=3, ready=True)},
            ),
        ),
        LEADERS_WAITING: (
            "text/html",
            render_to_string(
                "stewardship/components/part-status.html",
                {"part_status": part_status(UNREAD, shown=3, retry=True)},
            ),
        ),
    }
    POSTS.update(
        {
            DELETE: (303, APPLIED, ""),
            DELETE_PENDING: (303, PENDING, ""),
            NAMES: (200, None, json.dumps({"error": None, "names": SUGGESTED})),
            NAMES_TAKEN: (
                200,
                None,
                json.dumps(
                    {
                        "error": "This address is already a user. Choose Edit on "
                        "that user's row instead.",
                        "names": [],
                    }
                ),
            ),
            REVIEW_POST: (200, None, review),
            REVIEW_LEADS_NONE: (200, None, leads_none_review),
            REVIEW_BEHIND: (200, None, behind_review),
            REVIEW_VOIDS: (200, None, voids_review),
            EDIT_REVIEW: (200, None, edit_review),
            PLEDGES_REVIEW: (200, None, pledges_review),
            REVIEW_INVALID: (
                400,
                None,
                _entry(
                    values,
                    records,
                    post=REVIEW_INVALID,
                    form=invalid,
                    errors=[{"message": "Enter a name.", "field_id": "id_name"}],
                )[1],
            ),
            REVIEW_STALE: (
                409,
                None,
                json.dumps(
                    {
                        "errors": [{"code": "stale"}],
                        "refusal": {
                            "message": STALE_REFUSAL,
                            "fix": "Reload the page to start again.",
                        },
                    }
                ),
            ),
            APPLY: (303, APPLIED, ""),
            APPLY_PENDING: (303, PENDING, ""),
            APPLY_REFUSED: (
                400,
                None,
                json.dumps(
                    {
                        "errors": [{"code": "invalid"}],
                        "refusal": {
                            "message": APPLY_REFUSAL,
                            "fix": "Nothing was changed.",
                        },
                    }
                ),
            ),
            IMPORT: (200, None, leader_review),
            IMPORT_CONFIRM: (200, None, leader_confirm),
            IMPORT_FOLLOW: (200, None, leader_follow),
            STEP: (200, None, step_review),
            IMPORT_FOLLOW_ALL: (200, None, leader_follow_all),
            STEP_ALL: (200, None, step_all_review),
            IMPORT_PAUSED: (200, None, leader_paused),
            IMPORT_STEP_REFUSED: (200, None, leader_step_refused),
            STEP_REFUSED: (
                400,
                None,
                json.dumps(
                    {
                        "errors": [{"code": "invalid"}],
                        "refusal": {
                            "message": f"{IMPORTED} {PAUSED}",
                            "fix": str(PAUSED_AGAIN_FIX),
                        },
                    }
                ),
            ),
            EMAILS: (200, None, email_review),
        }
    )
    return responses
