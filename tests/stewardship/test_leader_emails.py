"""Ministry leader emails (#1592) without a database: content, routing, plans.

The email names no parishioner, says how to sign in with the shared Google
Account guidance, lists each Ministry's open requests in Home's words, and
in Testing goes to the Testing recipient and says so; its markup is the
report emails' closed set, which the private mail helper admits. The owner
is the third Administrator-notice owner, routed by mode. The facts
function's filters are the follow-up queue's own defaults.
"""

import hashlib
import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from uuid import uuid4

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import google_account_help
from parishkit.stewardship.accounts.leader_emails import (
    EMAIL_SORTING,
    LeaderFacts,
    _outcome,
    campaign_opening,
    facts_digest,
    plan_emails,
)
from parishkit.stewardship.jobs.delivery_metadata import STATE_LABELS
from parishkit.stewardship.jobs.leader_email_content import (
    LeaderEmailFacts,
    LeaderMinistry,
    counts_text,
    opens_on,
    portal_urls,
    recorded_ministries,
    render_leader_email,
)
from parishkit.stewardship.jobs.leader_email_models import REQUEST_LIMIT
from parishkit.stewardship.jobs.leader_email_owner import LEADER, leader_owner
from parishkit.stewardship.jobs.operational_owner import OPERATIONAL
from parishkit.stewardship.jobs.outbox_validation import DeliveryIdentity
from parishkit.stewardship.jobs.security_owner import SECURITY
from parishkit.stewardship.web.tables import whole_table
from parishkit.stewardship.web.weekly_digest_content import validate_weekly_body
from parishkit.stewardship.weekly_delivery import WeeklyDeliveryMail

ROOT = Path(__file__).resolve().parents[2]
FROZEN = ROOT / "src/parishkit/stewardship/schema/migrations/0120_leader_emails.sql"
RECIPIENTS = [
    {
        "email": "ann@example.org",
        "ministries": [
            {"duid": 4, "name": "Choir & <Bells>", "join": 2, "leave": 1},
            {"duid": 9, "name": "Food pantry", "join": 0, "leave": 0},
        ],
    },
    {"email": "bob@example.org", "ministries": []},
]


def facts(mode="production", testing=None):
    """One request's facts, as the guard records them."""
    return LeaderEmailFacts(
        parish="St. Example Parish",
        campaign="Stewardship 2027",
        public_origin="https://portal.example.org",
        mode=mode,
        testing_recipient=testing,
        ministries=recorded_ministries(RECIPIENTS),
    )


def test_a_production_email_says_how_to_sign_in_and_what_waits():
    """The sign-in link, the address, the guidance, each Ministry and a link."""
    subject, html, text, routed = render_leader_email(facts(), "ann@example.org")
    assert routed == "ann@example.org"
    assert subject == "Sign in to see your Ministry requests — St. Example Parish"
    assert "Sign in: https://portal.example.org/admin/login" in text
    assert "Your sign-in address is ann@example.org" in text
    for line in (
        google_account_help.WHICH_ADDRESS,
        google_account_help.STILL_STUCK,
    ):
        assert str(line) in text
    assert "support.google.com" not in text + html
    assert "- Choir & <Bells>: 2 asking to join · 1 asking to leave" in text
    assert "- Food pantry: None to review" in text
    assert (
        "Open Ministry requests: https://portal.example.org/admin/reports/ministries/"
        in text
    )
    # Names are escaped in the HTML, and the markup is the closed report set
    # the private mail helper admits unchanged.
    assert "Choir &amp; &lt;Bells&gt;" in html and "<Bells>" not in html
    validate_weekly_body(html, text)
    WeeklyDeliveryMail(
        uuid4(), "s@example.org", "r@example.org", (routed,), subject, html, text
    )
    assert "TEST" not in subject + text


@pytest.mark.parametrize(
    ("routing", "html", "text"),
    [
        (
            (),
            "104b1eec416d67b964ada535b6c1b2630ddd7b316256e4a7dbf99c377cbfe6c4",
            "127467892a309071a7beeba35a6db8e641a549d2208e2f0da660a187bc5ccc91",
        ),
        (
            ("testing", "test@example.org"),
            "8f2f58388e844418652c7864e5c469af936dd783f1b42e4b3bedec712fe4fc62",
            "db10959850d738542b3f015af8edb2e3963ef3f7874891fae1db437cddf257e9",
        ),
    ],
)
def test_the_email_of_an_open_campaign_is_byte_for_byte_the_old_one(
    routing, html, text
):
    """#3891 changed only the email sent before the opening. The digests are of
    the bodies compiled before it."""
    _subject, drawn, plain, _routed = render_leader_email(
        facts(*routing), "ann@example.org"
    )
    assert hashlib.sha256(drawn.encode()).hexdigest() == html
    assert hashlib.sha256(plain.encode()).hexdigest() == text


def unopened(join=0):
    """Ann's facts before the campaign opens, with ``join`` practice requests."""
    waiting = [
        {
            "email": "ann@example.org",
            "ministries": [
                {"duid": 4, "name": "Choir & <Bells>", "join": join, "leave": 0},
                {"duid": 9, "name": "Food pantry", "join": 0, "leave": 0},
            ],
        }
    ]
    return replace(
        facts(), ministries=recorded_ministries(waiting), opens_on="January 5, 2027"
    )


def test_before_the_opening_the_email_says_when_and_that_no_email_follows():
    """No counts and no requests "made" yet (#3891), in both bodies."""
    _subject, html, text, routed = render_leader_email(unopened(), "ann@example.org")
    assert (
        "Once the stewardship campaign “Stewardship 2027” opens, you can see there "
        "the requests parishioners make to join or leave the Ministries you lead, "
        "and follow them up." in text
    )
    assert (
        "\n\nWhen the campaign opens\n\nThe campaign opens on January 5, 2027. There "
        "is nothing to review yet: requests appear once Families answer.\n\n"
        "The portal sends no email when a request arrives, so sign in now and then "
        "to look.\n\nThe Ministries you lead:\n- Choir & <Bells>\n- Food pantry\n\n"
        "Open Ministry requests: " in text
    )
    assert (
        "<ul><li><strong>Choir &amp; &lt;Bells&gt;</strong></li>"
        "<li><strong>Food pantry</strong></li></ul>" in html
    )
    for body in (html, text):
        for absent in (
            "None to review",
            "Waiting in your",
            "requests parishioners made",
        ):
            assert absent not in body
    validate_weekly_body(html, text)
    WeeklyDeliveryMail(
        uuid4(), "s@example.org", "r@example.org", (routed,), "S", html, text
    )


def test_practice_requests_before_the_opening_are_still_counted():
    """ "Nothing to review yet" would be wrong for them."""
    _subject, _html, text, _routed = render_leader_email(unopened(3), "ann@example.org")
    assert "- Choir & <Bells>: 3 asking to join · 0 asking to leave" in text
    assert "When the campaign opens" not in text


@pytest.mark.parametrize(
    ("state", "before"),
    [
        ("draft", True),
        ("scheduled", True),
        ("active", False),
        ("closed", False),
        ("archived", False),
    ],
)
def test_the_campaigns_state_decides_whether_it_opened(state, before):
    """Never a clock: the start date may be past or to come."""
    start = date(2027, 1, 5)
    campaign = SimpleNamespace(
        state=state, active_configuration=SimpleNamespace(start_date=start)
    )
    assert campaign_opening(campaign) == (start if before else None)
    assert campaign_opening(None) is None


def test_the_opening_date_is_in_the_parishs_form():
    """The parish's own date form, or the default when it chose none."""
    start = date(2027, 1, 5)
    for form, expected in (
        (None, "January 5, 2027"),
        ("eu_long", "5 January 2027"),
        ("iso", "2027-01-05"),
    ):
        assert opens_on(start, SimpleNamespace(date_format=form)) == expected
    assert opens_on(None, SimpleNamespace(date_format=None)) is None


def test_a_testing_email_goes_to_the_testing_recipient_and_says_so():
    """Only the Testing recipient; subject and both bodies name the leader."""
    subject, html, text, routed = render_leader_email(
        facts("testing", "test@example.org"), "ann@example.org"
    )
    assert routed == "test@example.org"
    assert subject.startswith("[TEST] Sign in to see your Ministry requests")
    banner = (
        "TEST — sent to test@example.org instead of Ministry leader ann@example.org."
    )
    assert text.startswith(banner)
    assert html.startswith("<h2>TEST</h2><p>" + banner + "</p>")
    validate_weekly_body(html, text)


@pytest.mark.parametrize(
    "mode, testing", [("testing", None), ("production", "t@example.org"), ("x", None)]
)
def test_mode_and_testing_recipient_must_agree(mode, testing):
    """A Testing email always has a Testing recipient, a Production one never."""
    with pytest.raises(ValueError):
        facts(mode, testing)


def test_only_a_recorded_leader_can_be_rendered():
    """An address the request did not record is refused."""
    with pytest.raises(ValueError):
        render_leader_email(facts(), "stranger@example.org")


@pytest.mark.parametrize(
    "value",
    [
        {"duid": 4, "name": "Choir", "join": -1, "leave": 0},
        {"duid": "4", "name": "Choir", "join": 0, "leave": 0},
        {"duid": 4, "name": "Choir", "join": 0, "leave": 0, "member": "Ann"},
        {"duid": 4, "join": 0, "leave": 0},
    ],
)
def test_a_recorded_ministry_has_a_closed_shape(value):
    """Facts are counts and a name only; anything more is refused."""
    with pytest.raises(ValueError):
        LeaderMinistry.from_fact(value)


def test_the_counts_read_in_plain_words():
    """A Ministry's requests To review in plain words, "None to review" for none."""
    assert counts_text(LeaderMinistry(1, "A", 0, 0)) == "None to review"
    assert counts_text(LeaderMinistry(1, "A", 1, 0)) == (
        "1 asking to join · 0 asking to leave"
    )


def test_links_require_a_public_http_origin():
    """Both links share the report links' origin checks."""
    assert portal_urls("https://portal.example.org/") == (
        "https://portal.example.org/admin/login",
        "https://portal.example.org/admin/reports/ministries/",
    )
    for origin in ("ftp://x.example", "https://user:pw@x.example", None):
        with pytest.raises(ValueError):
            portal_urls(origin)


def test_a_long_parish_name_keeps_the_subject_within_its_limit():
    """The subject never passes the room the "[TEST] " prefix leaves."""
    subject, *_ = render_leader_email(
        replace(facts(), parish="P" * 400), "ann@example.org"
    )
    assert len(subject) == 247 and subject.endswith("…")


def test_the_owner_is_routed_by_mode_and_distinct():
    """The third owner: its own purpose, Task type, namespace and tables."""
    assert LEADER.routing("testing") == "testing_override"
    assert LEADER.routing("production") == "production"
    assert LEADER.routings == ("testing_override", "production")
    assert OPERATIONAL.routings == SECURITY.routings == ("operational",)
    for other in (OPERATIONAL, SECURITY):
        for name in ("purpose", "task_type", "namespace", "cohort_table"):
            assert getattr(LEADER, name) != getattr(other, name)
    assert LEADER.keeps_content and not SECURITY.keeps_content
    # Only the leader email owner is routed by mode.
    with pytest.raises(TypeError):
        replace(SECURITY, testing_routed=True)
    with pytest.raises(TypeError):
        replace(LEADER, testing_routed=False)
    # The scheduler's and mail dispatch's owner compiles no link.
    with pytest.raises(PermissionError):
        LEADER.alert(None, "production")
    assert leader_owner("https://portal.example.org").purpose == LEADER.purpose


def identity(**changes):
    """A Ministry leader email's delivery identity."""
    values = dict(
        scope_id=uuid4(),
        semantic_key=uuid4(),
        mode="production",
        routing="production",
        purpose="leader_email",
    )
    return DeliveryIdentity(**(values | changes))


def test_the_delivery_identity_is_parish_scoped_and_routed_by_mode():
    """No campaign or Family; Testing only to the Testing override."""
    identity()
    identity(mode="testing", routing="testing_override")
    for changes in (
        {"routing": "operational"},
        {"mode": "testing"},
        {"campaign_id": uuid4()},
        {"family_id": uuid4()},
    ):
        with pytest.raises(ValueError):
            identity(**changes)


def leaders(*emails):
    """Users-page rows of Ministry leader users."""
    return [{"email": email, "name": email.split("@")[0].title()} for email in emails]


def test_the_plan_emails_leaders_and_skips_the_rest():
    """Chosen non-leaders and leaders of nothing are skipped, with why."""
    found = {
        "ann@example.org": LeaderFacts(
            "ann@example.org", (LeaderMinistry(9, "F", 1, 0),)
        ),
        "bob@example.org": LeaderFacts("bob@example.org", ()),
    }
    plan = plan_emails(
        leaders("bob@example.org", "ann@example.org"),
        found,
        ["ann@example.org", "bob@example.org", "admin@example.org"],
    )
    assert [item["email"] for item in plan.emailed] == ["ann@example.org"]
    assert plan.skipped == [
        {"email": "bob@example.org", "reason": "no_ministry"},
        {"email": "admin@example.org", "reason": "not_leader"},
    ]
    assert plan.remaining == 0 and plan.addresses == ["ann@example.org"]
    # Email all takes every Ministry leader user.
    assert plan_emails(leaders("ann@example.org"), found).addresses == [
        "ann@example.org"
    ]


def test_one_apply_emails_at_most_the_request_limit():
    """The first leaders by Name are emailed; the rest are counted."""
    emails = [f"leader{index:03}@example.org" for index in range(REQUEST_LIMIT + 5)]
    found = {
        email: LeaderFacts(email, (LeaderMinistry(9, "F", 0, 0),)) for email in emails
    }
    plan = plan_emails(leaders(*emails), found)
    assert len(plan.emailed) == REQUEST_LIMIT and plan.remaining == 5
    assert plan.emailed[0]["email"] == "leader000@example.org"


def test_the_table_sorts_by_its_columns_only():
    """Name by default; Last emailed newest first on the first choice."""
    assert EMAIL_SORTING.parse({}, "emails_") == "name"
    assert EMAIL_SORTING.parse({"emails_sort": "-last_emailed"}, "emails_")
    with pytest.raises(ValueError):
        EMAIL_SORTING.parse({"emails_sort": "role"}, "emails_")


def test_the_facts_filters_are_the_follow_up_queues_defaults():
    """The SQL literal is selection_filters(FollowupQuery()), key for key."""
    from parishkit.stewardship.reports.ministry_followup import (
        FollowupQuery,
        selection_filters,
    )

    text = FROZEN.read_text(encoding="utf-8")
    literal = re.search(r"'(\{\"search\".*?\})'::jsonb", text)[1]
    assert json.loads(literal) == json.loads(selection_filters(FollowupQuery()))


def test_recorded_facts_read_back_in_order():
    """Each address's Ministries in the order the request recorded them."""
    ministries = recorded_ministries(RECIPIENTS)
    assert isinstance(ministries, MappingProxyType)
    assert [item.duid for item in ministries["ann@example.org"]] == [4, 9]
    assert ministries["bob@example.org"] == ()
    with pytest.raises(ValueError):
        recorded_ministries([RECIPIENTS[0], RECIPIENTS[0]])


def test_the_review_digest_matches_only_the_same_recorded_facts():
    """Apply compares the guard's recorded facts with the reviewed ones.

    The review's plan and the request's recorded facts digest alike exactly
    when every email would state the same Ministries and counts.
    """
    ministries = recorded_ministries(RECIPIENTS[:1])
    plan = plan_emails(
        leaders("ann@example.org"),
        {
            "ann@example.org": LeaderFacts(
                "ann@example.org", ministries["ann@example.org"]
            )
        },
    )
    assert plan.digest == facts_digest(ministries)
    changed = json.loads(json.dumps(RECIPIENTS[:1]))
    changed[0]["ministries"][1]["join"] = 1
    assert plan.digest != facts_digest(recorded_ministries(changed))
    fewer = json.loads(json.dumps(RECIPIENTS[:1]))
    del fewer[0]["ministries"][0]
    assert plan.digest != facts_digest(recorded_ministries(fewer))
    # The campaign opening, or another opening date, changes the emails too.
    before = replace(plan, opening=date(2027, 1, 5))
    assert before.digest == facts_digest(ministries, date(2027, 1, 5))
    assert before.digest != plan.digest
    assert before.digest != replace(plan, opening=date(2027, 1, 6)).digest


@pytest.mark.parametrize(("join", "tells"), [(0, True), (1, False)])
def test_the_plan_knows_whether_an_email_gives_the_opening_date(join, tells):
    """Only before the opening, and only for a leader with nothing to review."""
    found = {
        "ann@example.org": LeaderFacts(
            "ann@example.org", (LeaderMinistry(9, "F", join, 0),)
        )
    }
    rows = leaders("ann@example.org")
    assert plan_emails(rows, found, None, date(2027, 1, 5)).tells_opening is tells
    assert plan_emails(rows, found).tells_opening is False


@pytest.mark.parametrize(
    ("state", "preparation", "words", "failed"),
    [
        (None, None, "Still sending (queued)", False),
        (None, "running", "Still sending (queued)", False),
        (None, "retry_wait", "Still sending (queued)", False),
        (None, "abandoned", "Still sending (queued)", False),
        (None, "failed", "Failed (before it was sent)", True),
        (None, "cancelled", "Cancelled: the mode or Testing recipient changed", False),
        ("stuck", "succeeded", "Failed (before it was sent)", True),
        ("permanent_failure", "succeeded", "Failed", True),
        ("delivered", "succeeded", "Delivered", False),
        # A failed preparation's own emails never go out: they wait for the
        # complete set, then mail dispatch cancels them.
        ("pending", "failed", "Failed (before it was sent)", True),
        ("retry_wait", "failed", "Failed (before it was sent)", True),
        ("stuck", "failed", "Failed (before it was sent)", True),
        ("cancelled", "failed", "Failed (before it was sent)", True),
        # Otherwise an email that was made speaks for itself.
        ("pending", "succeeded", "Still sending (queued)", False),
        ("cancelled", "succeeded", str(STATE_LABELS["cancelled"]), False),
        # A leader who may have the email is never told to send a new one.
        ("delivered", "failed", "Delivered", False),
        ("submitting", "failed", str(STATE_LABELS["submitting"]), False),
        ("delivery_unknown", "failed", "Not sure it arrived", False),
    ],
)
def test_last_emailed_says_when_an_email_failed_for_good(
    state, preparation, words, failed
):
    """A preparation that ended as failed sends none of its emails, so every
    leader of the request reads Failed, never Still sending (#3741)."""
    label, gone = _outcome(state, preparation)
    assert (str(label), gone) == (words, failed)


@pytest.mark.parametrize("failed", [True, False])
def test_a_failed_leader_email_says_how_to_send_a_new_one(failed):
    """No page sends it again, so the row names the one thing that works."""
    leader = {
        "name": "Jones, Ann",
        "email": "ann@example.org",
        "last_login": None,
        "last_emailed": None,
        "emailed_label": "Outcome",
        "emailed_failed": failed,
    }
    html = render_to_string(
        "stewardship/users-emails.html",
        {
            "emails": whole_table([leader], sorting=EMAIL_SORTING, sort="name"),
            "emails_url": "/emails",
        },
    )
    hint = "To send a new one, select this leader and use Email selected."
    assert "Outcome" in html and (hint in html) is failed


def review(**context):
    """The Email Ministry leaders review fragment for two leaders (#1592)."""
    ministries = recorded_ministries(RECIPIENTS[:1])["ann@example.org"]
    emailed = [
        {
            "email": email,
            "name": name,
            "facts": LeaderFacts(email, ministries),
        }
        for email, name in (("ann@example.org", "Jones, Ann"), ("cy@example.org", "Y"))
    ][: context.pop("count", 2)]
    return render_to_string(
        "stewardship/user-leader-emails.html",
        {"emailed": emailed, "skipped": [], "remaining": 0, "preview": "signed"}
        | context,
    )


@pytest.mark.parametrize(
    ("count", "send", "leaders"),
    [(1, "Send 1 email", "1 leader"), (2, "Send 2 emails", "2 leaders")],
)
def test_the_email_review_asks_and_accepts_with_the_send(count, send, leaders):
    """The table's own review (#2419 critique): its question, its accept
    label naming the send (UX conventions, an accept label that names a
    send), its done line in plain words with the time, and the re-send
    warning; no step, no Not now."""
    text = review(count=count)
    noun = "Ministry leader" if count == 1 else "Ministry leaders"
    assert f'data-review-title="Email {count} {noun}?"' in text
    assert f'data-review-accept="{send}"' in text
    assert f'data-review-done="{leaders} emailed at {{time}}."' in text
    assert (
        f"Nothing is sent until you choose {send}. Each one sends again, so "
        "check Last emailed first." in text
    )
    for absent in ("data-review-step", "data-review-cancel", "queued", "Apply"):
        assert absent not in text


def test_the_review_says_when_the_emails_give_the_opening_date():
    """Before the opening the counts are not what the email says (#3891)."""
    text = review(opening=date(2027, 1, 5))
    assert (
        "which Ministries they lead. The campaign opens on January 5, 2027. Leaders "
        "with nothing to review yet are told that date."
    ) in text
    assert "and the open requests in their Ministries, as listed" not in text
    opened = review(opening=None)
    assert "and the open requests in their Ministries, as listed" in opened
    assert "The campaign opens on" not in opened


@pytest.mark.parametrize(("count", "leaders"), [(1, "1 leader"), (2, "2 leaders")])
def test_an_imports_email_step_says_the_import_first(count, leaders):
    """Step 2 of 2 (#2419): the import's result and the question in its
    title, Not now keeping them as users, no re-send warning (they were
    never emailed), and both times in its done line."""
    text = review(count=count, imported=count)
    assert 'data-review-step="Step 2 of 2: Email"' in text
    assert (
        f'data-review-title="{leaders} imported. Email them now about how to '
        'sign in?"' in text
    )
    assert 'data-review-cancel="Not now"' in text
    assert 'data-review-describedby="leader-emails-context"' in text
    assert (
        '<p id="leader-emails-context">They are users now. Not now keeps them '
        "as users and sends nothing.</p>" in text
    )
    assert (
        f'data-review-done="{leaders} imported at {{imported}} and emailed at '
        '{time}."' in text
    )
    assert "Each one sends again" not in text and "Last emailed" not in text
    # A leader the review skipped is said in the done line.
    fewer = review(count=1, imported=2)
    assert 'data-review-done="2 leaders imported at {imported}; 1 emailed' in fewer


def test_an_imports_email_step_warns_again_once_one_was_emailed():
    """#2547's review: a step whose leaders have had an email request since
    the import (another tab, or a Send whose answer was lost) keeps the
    table's re-send warning."""
    text = review(count=2, imported=2, resend=True)
    assert 'data-review-step="Step 2 of 2: Email"' in text
    assert (
        "Nothing is sent until you choose Send 2 emails. Each one sends again, "
        "so check Last emailed first." in text
    )


def test_nobody_to_email_brings_the_lists_up_to_date_in_place():
    """No preview: no accept label, and closing it redraws in place."""
    text = review(count=0, preview=None)
    assert "data-review-refresh" in text and "data-review-accept" not in text
    assert "Closing this brings the lists up to date." in text
    assert "reload" not in text


def test_the_sample_email_is_collapsed_at_the_end_of_the_review():
    """See the email: one sample, last, in a light card, its height kept."""
    sample = {"name": "Jones, Ann", "subject": "Sign in — X", "html": "<p>Hi</p>"}
    text = review(sample=sample)
    details = text[text.index("<details") :]
    assert details.startswith(
        '<details class="disclosure email-sample" data-keep-dialog-height>'
    )
    assert "<summary>See the email</summary>" in details
    assert "the email to Jones, Ann" in details
    assert "<span data-sample-subject>Sign in — X</span>" in details
    # Autoescaped unless the view marks the compiled markup safe.
    assert "&lt;p&gt;Hi&lt;/p&gt;" in details
    assert text.rstrip().endswith("</details>\n</div>")
    assert "<details" not in review()
