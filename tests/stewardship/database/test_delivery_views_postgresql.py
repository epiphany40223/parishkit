"""Real-session Admin metadata, warning privacy, and verified-clearance forms."""

import re
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.db.models import F
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.utils.html import escape

from parishkit.stewardship.accounts.models import PortalSession, PortalUser
from parishkit.stewardship.audit.models import AuditEvent, OperationalLog
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
)
from parishkit.stewardship.jobs import delivery_views
from parishkit.stewardship.jobs.delivery_metadata import (
    DELIVERY_SORTING,
    with_name_keys,
)
from parishkit.stewardship.jobs.delivery_reads import (
    read_listing,
    read_refusals,
    with_family_names,
    with_refusal_counts,
)
from parishkit.stewardship.jobs.delivery_states import DeliveryAction
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    finish_submission,
)
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxEvent, OutboxMessage
from parishkit.stewardship.jobs.outbox_storage import change_message
from parishkit.stewardship.jobs.recipient_models import (
    RecipientRefusal,
    RecipientRefusalResolution,
)
from parishkit.stewardship.jobs.storage import change_run, retry_failed
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.source.snapshot_names import snapshot_family_names
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED
from parishkit.stewardship.web.presentation import instant

from ..policy_factory import address
from ..test_outbox_validation import rendering
from .auth_builders import signed_in
from .campaign_builders import campaign_clock, change
from .family_link_checks import link_reads, timeline_link
from .report_builders import DAILY_INSTANT as DIGEST_INSTANT
from .report_builders import allocated as daily_allocated
from .response_builders import activate_response_service, response_source
from .test_background_grants_postgresql import task_login
from .test_family_mail_dispatch_postgresql import claim, prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_outbox_postgresql import change as change_outbox
from .test_outbox_postgresql import claim as claim_task
from .test_outbox_postgresql import permit, provider_evidence, submit
from .test_recipient_suppressions_postgresql import email, refused, remember
from .test_source_families_postgresql import prepare as prepare_source
from .test_source_families_postgresql import promote

pytestmark = pytest.mark.django_db(transaction=True)


def uncertain(harness):
    """Create actual unknown provider state, not an unconstrained ORM fixture."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(message)
            begin_submission(
                message.pk,
                execution.claim,
                private=harness.rings.private,
                public_origin="http://localhost:8000",
            )
            finish_submission(
                message.pk,
                execution.claim,
                FamilyDeliveryResult(FamilyDeliveryStatus.UNKNOWN, 1),
            )
    message.refresh_from_db()
    return message


def test_uncertainty_warns_once_and_admin_metadata_never_discloses_payload(
    family_mail,  # noqa: F811
    google,
):
    """The persistent warning survives finished/failed Task status independently."""
    message = uncertain(family_mail)
    warning = OperationalLog.objects.get(event="delivery_unknown")
    assert warning.level == "WARNING"
    assert warning.context == {"message_id": str(message.pk)}
    # The low-level journal's exact command replay also cannot duplicate warnings.
    event = OutboxEvent.objects.get(message=message, action="mark_unknown")
    from parishkit.stewardship.jobs.outbox_validation import DeliveryEvidence

    change_message(
        message_id=message.pk,
        action=DeliveryAction.MARK_UNKNOWN,
        command_id=event.command_id,
        expected_version=event.version - 1,
        actor_id=event.actor_id,
        correlation_id=event.correlation_id,
        evidence=DeliveryEvidence(
            **{
                key: getattr(event, key)
                for key in DeliveryEvidence.__dataclass_fields__
            }
        ),
        admit=lambda *args: True,
    )
    assert OperationalLog.objects.filter(event="delivery_unknown").count() == 1
    browser, _ = signed_in()
    activity = PortalSession.objects.get().last_activity_at
    with task_login(ServiceRole.WEB, exact=True):
        for path in (
            "/admin/",
            "/admin/mail/sent/",
            f"/admin/mail/sent/{message.pk}/",
        ):
            response = browser.get(path)
            assert response.status_code == 200
            # The status bar, Sent mail and the Mail message page all
            # name the state in the plain words (#589, #678).
            assert b"Not sure it arrived" in response.content
            assert b"Delivery unknown" not in response.content
            assert family_mail.code.encode() not in response.content
            assert message.sealed_substitutions.encode() not in response.content
            assert b"sealed_substitutions" not in response.content
        listing = browser.get("/admin/mail/sent/?state=all&size=25")
        assert listing.status_code == 200
        assert b'class="table-nav"' in listing.content
        assert b'<input type="hidden" name="state" value="all">' in listing.content
        refusals = browser.get("/admin/mail/refusals/")
        assert refusals.status_code == 200
        assert b'class="table-nav"' in refusals.content
        result = browser.get("/admin/background/counts")
        assert result.json()["delivery_unknown"] == 1
    # Dashboard is activity; the status pages themselves must remain passive.
    assert activity < PortalSession.objects.get().last_activity_at
    before = PortalSession.objects.get().last_activity_at
    for path in ("/admin/mail/sent/", f"/admin/mail/sent/{message.pk}/"):
        assert browser.get(path).status_code == 200
        assert PortalSession.objects.get().last_activity_at == before


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_delivery_pages_and_warning_are_admin_only(
    family_mail,  # noqa: F811
    google,
    role,
    monkeypatch,
):
    """Neither direct UUID navigation nor raw page chrome grants Ministry access."""
    message = uncertain(family_mail)
    store = family_mail.service.store
    change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "add",
                "section": "login_rules",
                **address("reader@example.org", roles=(role,)),
            }
        ],
    )
    google[0]["email"] = "reader@example.org"
    browser, _ = signed_in()
    name = family_name(message).encode()
    # The role check comes first: a refused viewer never reads a snapshot.
    names = []
    monkeypatch.setattr(delivery_views, "with_family_names", names.append)
    for path in (
        "/admin/mail/sent/",
        f"/admin/mail/sent/{message.pk}/",
        "/admin/mail/refusals/",
        # A refusal's page names its Family too (#935); unknown or not,
        # the role check refuses it first.
        f"/admin/mail/refusals/{uuid4()}/",
    ):
        response = browser.get(path)
        assert response.status_code == 403
        # Sent mail's Family names (#931) are the page's, not the error's.
        assert name not in response.content
    assert names == []
    assert b"data-delivery-warning" not in browser.get("/admin/").content


def family_name(message):
    """The Family name Sent mail shows for ``message``, from the snapshot."""
    duid = FamilyCampaign.objects.get(pk=message.family_id).family_duid
    snapshot = SourceCurrent.objects.values_list("snapshot_id", flat=True).first()
    return snapshot_family_names(snapshot, [duid], NAME_NOT_RECORDED)[duid]


def test_sent_mail_names_each_family_with_its_duid(family_mail, google):  # noqa: F811
    """#931, #1562: When heads the row and opens the email; Recipient names
    the Family with its DUID below and lists that Family's email. Recipient
    sorts on the server, and When is the one time of the email's current
    state (its last change), not when it was created."""
    message = uncertain(family_mail)
    assert message.updated_at != message.created_at
    duid = FamilyCampaign.objects.get(pk=message.family_id).family_duid
    name = family_name(message)
    assert name and name != NAME_NOT_RECORDED
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True):
        # The fixture's email is a Testing rehearsal's (Production is the
        # page's default view, #1562).
        response = browser.get(
            "/admin/mail/sent/", {"sort": "-name", "mode": "testing"}
        )
    assert response.status_code == 200
    html = response.content.decode()
    # Recipient posts the Family's DUID, never a link (#1562).
    assert (
        f'<input type="hidden" name="recipient" value="{duid}">'
        '<input type="hidden" name="mode" value="testing">'
    ) in html
    assert f">{escape(name)}</button></form></td>" in html
    assert f'<td class="numeric nowrap">{duid}</td>' in html
    # Recipient is the sorted heading (token name).
    heading = html.split('aria-sort="descending"')[1].split("</th>")[0]
    assert "Recipient" in heading
    # When: one time, the last change, heading the row and opening the email.
    when = (
        f'<th scope="row" class="nowrap"><a href="/admin/mail/sent/{message.pk}/">'
        f'<time datetime="{instant(message.updated_at)}"'
    )
    assert when in html
    assert f'datetime="{instant(message.created_at)}"' not in html
    assert "Changed" not in html
    with task_login(ServiceRole.WEB, exact=True):
        default = browser.get("/admin/mail/sent/").content.decode()
    heading = default.split('aria-sort="descending"')[1].split("</th>")[0]
    assert ">When<" in heading
    # The name is only shown, never searched: the filter stays exact.
    assert browser.get("/admin/mail/sent/", {"recipient": name}).status_code == 400
    # The retired search parameter is refused, not ignored.
    assert browser.get("/admin/mail/sent/", {"q": str(duid)}).status_code == 400
    # Family DUID's sort token is duid; the older recipient is not kept.
    assert browser.get("/admin/mail/sent/", {"sort": "recipient"}).status_code == (400)
    # The email's own page is named after the email and its Family (#1015),
    # names the Family beside its DUID and reads in the requested order;
    # the browser title leaves the name out.
    with task_login(ServiceRole.WEB, exact=True):
        own = browser.get(f"/admin/mail/sent/{message.pk}/").content.decode()
    assert f"<h1>Initial invitation to {escape(name)}</h1>" in own
    assert f"Family: {escape(name)} · Family DUID: {duid}" in own
    assert escape(name) not in own.split("<title>")[1].split("</title>")[0]
    places = [
        own.index(label)
        for label in (
            f"<h1>Initial invitation to {escape(name)}</h1>",
            "<p>Initial invitation · ",
            f"Family: {escape(name)} · Family DUID: {duid}",
            '<h2 id="attempt-history-heading">Attempt history</h2>',
            "Latest background task</a>",
            "<h2>Admin evidence and decisions</h2>",
        )
    ]
    assert places == sorted(places)


def test_outgoing_mail_names_reports_and_families_no_longer_in_the_data(
    family_mail,  # noqa: F811
    google,
):
    """#931, #1562: an Administrator's report email names its user by the
    Users page Name (report emails exist only in the users form, #1786),
    and a Family the latest ParishSoft data no longer has is said so,
    through the real snapshot read, which takes at most two queries however
    many rows."""
    message = uncertain(family_mail)
    with campaign_clock(DIGEST_INSTANT):
        daily_allocated(family_mail)
    digest = OutboxMessage.objects.get(purpose="admin_report")
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True):
        response = browser.get("/admin/mail/sent/", {"mode": "testing"})
    assert response.status_code == 200
    html = response.content.decode()
    # The Administrator is a current user, so the name links that user's
    # Timeline by the record id (#1885) and posts no in-place filter.
    assert re.search(
        r'<a href="/admin/users/[0-9a-f-]{36}/timeline/">admin</a></td>', html
    )
    assert 'name="recipient" value="admin@example.org"' not in html
    assert escape(family_name(message)) in html

    # The listed rows, plus one whose Family DUID the snapshot lacks.
    data = read_listing({})
    rows = data["rows"]
    assert data["snapshot"] == SourceCurrent.objects.get().snapshot_id
    duid = FamilyCampaign.objects.get(pk=message.family_id).family_duid
    gone = next(row for row in rows if row["id"] == message.pk) | {
        "id": uuid4(),
        "family__family_duid": duid + 1_000_000,
    }
    with CaptureQueriesContext(connection) as queries:
        named = with_family_names([*rows, gone], data["snapshot"])
    assert len(queries) <= 2
    assert {row["id"]: row["family_name"] for row in named} == {
        message.pk: family_name(message),
        digest.pk: None,
        gone["id"]: None,
    }

    # Recipient sorts the whole list by name: the Administrator's report,
    # which has no Family, comes last in both directions.
    with task_login(ServiceRole.WEB, exact=True):
        for sort in ("name", "-name"):
            assert [
                row["id"] for row in read_listing(QueryDict(f"sort={sort}"))["rows"]
            ] == [
                message.pk,
                digest.pk,
            ]
            response = browser.get(
                "/admin/mail/sent/", {"sort": sort, "mode": "testing"}
            )
            assert response.status_code == 200
            html = response.content.decode()
            assert html.index(escape(family_name(message))) < html.index(">admin</a>")


def test_family_name_sort_keys_match_the_shown_names(response_service):
    """#931: the SQL name keys Sent mail sorts by are exactly the names the
    page shows (snapshot_family_names), lowercased, and order Families by
    surname, then the whole name, as the Family codes directory does."""
    data = response_source()

    def family(duid, **values):
        """One more active parishioner Family, like the fixture's first."""
        data.families[duid] = (
            data.families[1]
            | {
                "familyDUID": duid,
                "familyID": duid + 100,
                "firstName": "",
                "mailingName": "",
            }
            | values
        )

    def member(duid, family_duid, first, last, kind="Head", **values):
        """One more active Member of ``family_duid``."""
        data.members[duid] = (
            data.members[3]
            | {
                "memberDUID": duid,
                "familyDUID": family_duid,
                "firstName": first,
                "lastName": last,
                "memberType": kind,
                "emailAddress": "",
            }
            | values
        )

    family(20, lastName="Smith")
    member(2001, 20, "Carl", "Smith")
    family(21, lastName="smith")
    member(2102, 21, "Bob", "Jones", "Husband")
    member(2101, 21, "Ann", "smith", "Wife")
    member(2103, 21, "Cy", "smith", "Wife", memberStatus="Inactive")
    family(22, lastName="Adams")
    family(23, lastName="", mailingName="Zed Household")
    family(24, lastName="", firstName="Yolanda")
    member(2401, 24, "", "")
    snapshot, claim = prepare_source(data)
    promote(snapshot, claim, response_service.campaign, response_service.rings)
    current = SourceCurrent.objects.get().snapshot_id
    keyed = with_name_keys(
        FamilyCampaign.objects.filter(campaign=response_service.campaign),
        current,
        duid="family_duid",
    )
    with task_login(ServiceRole.WEB, exact=True):
        rows = list(
            # The name column's surname and whole-name keys, then the DUID
            # (FamilyCampaign's own column, as the outbox's family__family_duid).
            keyed.order_by(*DELIVERY_SORTING.orders["name"][:2], "family_duid").values(
                "family_duid", "family_sort_surname", "family_sort_name"
            )
        )
    shown = snapshot_family_names(current, [row["family_duid"] for row in rows])
    assert [row["family_sort_name"] for row in rows] == [
        shown[row["family_duid"]].lower() for row in rows
    ]
    assert {row["family_duid"]: shown[row["family_duid"]] for row in rows} == {
        1: "Example, Member",
        2: "Empty",
        20: "Smith, Carl",
        21: "smith / Jones, Ann / Bob",
        22: "Adams",
        23: "Zed Household",
        24: "Yolanda",
    }
    # Surname first, then the whole name: both Smiths sort by "smith".
    assert [row["family_duid"] for row in rows] == [22, 2, 1, 20, 21, 24, 23]


def test_tied_family_names_keep_each_familys_emails_together(response_service):
    """#931: two Families that show the same name sort by Family DUID under
    Family, as the Family codes directory orders tied names, so each
    Family's emails stay together in both directions. Under Family and
    Family DUID, each Family's emails read newest change first in either
    direction (#934), not in id order."""
    data = response_source()
    for duid in (20, 30):
        data.families[duid] = data.families[1] | {
            "familyDUID": duid,
            "familyID": duid + 100,
            "firstName": "",
            "mailingName": "",
            "lastName": "Smith",
        }
        data.members[duid * 100] = data.members[3] | {
            "memberDUID": duid * 100,
            "familyDUID": duid,
            "firstName": "Carl",
            "lastName": "Smith",
            "memberType": "Head",
            "emailAddress": "",
        }
    snapshot, claim = prepare_source(data)
    promote(snapshot, claim, response_service.campaign, response_service.rings)
    current = SourceCurrent.objects.get().snapshot_id
    assert snapshot_family_names(current, [20, 30]) == {
        20: "Smith, Carl",
        30: "Smith, Carl",
    }
    harness = activate_response_service(response_service)
    # Interleaved, so neither creation order nor ids group them by chance.
    created = [email(harness, duid=duid) for duid in (30, 20, 30, 20, 30, 20)]
    # Each Family's middle email changes last, so its newest-change-first
    # order (middle, last, first) is neither id order nor its reverse.
    for status in created[2:4]:
        submit(status)
    newest = {
        30: [created[index].message_id for index in (2, 4, 0)],
        20: [created[index].message_id for index in (3, 5, 1)],
    }
    with task_login(ServiceRole.WEB, exact=True):
        for sort, first, second in (
            ("name", 20, 30),
            ("-name", 30, 20),
            ("duid", 20, 30),
            ("-duid", 30, 20),
        ):
            rows = read_listing(QueryDict(f"sort={sort}"))["rows"]
            assert [row["id"] for row in rows] == newest[first] + newest[second], sort


def test_refused_addresses_sort_by_family_name(response_service, google):
    """#935: Refused addresses' Family column sorts on the server by the
    Family's name (surname, whole name, Family DUID, then address), so each
    Family's addresses stay together, as Sent mail's Family column."""
    harness = activate_response_service(response_service)
    for duid, mailbox in (
        (1, "b@example.org"),
        (2, "c@example.org"),
        (1, "a@example.org"),
    ):
        remember(refused(harness, address=mailbox, duid=duid), address=mailbox)
    snapshot = SourceCurrent.objects.values_list("snapshot_id", flat=True).first()
    assert snapshot_family_names(snapshot, [1, 2]) == {
        1: "Example, Member",
        2: "Empty",
    }

    def addresses(sort):
        """The refused addresses in the order one page lists them."""
        rows = read_refusals(QueryDict(f"sort={sort}"))["rows"]
        return [row["address"] for row in rows]

    with task_login(ServiceRole.WEB, exact=True):
        assert addresses("name") == ["c@example.org", "a@example.org", "b@example.org"]
        assert addresses("-name") == ["b@example.org", "a@example.org", "c@example.org"]
        assert addresses("duid") == ["a@example.org", "b@example.org", "c@example.org"]
        browser, _ = signed_in()
        html = browser.get("/admin/mail/refusals/", {"sort": "name"}).content.decode()
    heading = html.split('aria-sort="ascending"')[1].split("</th>")[0]
    assert ">Family<" in heading
    assert html.index("c@example.org") < html.index("a@example.org")


def test_outgoing_mail_and_refused_addresses_lead_to_each_other(
    response_service, google
):
    """#935: Sent mail marks each email with an unresolved refused address
    and counts them in its link line; Refused addresses names the Family
    beside its own Family DUID column and links the recording email; and a
    cleared refusal drops out of both."""
    harness = activate_response_service(response_service)
    events = {
        mailbox: refused(harness, address=mailbox)
        for mailbox in ("head@example.org", "spouse@example.org")
    }
    refusals = {
        mailbox: remember(event, address=mailbox) for mailbox, event in events.items()
    }
    snapshot = SourceCurrent.objects.values_list("snapshot_id", flat=True).first()
    name = snapshot_family_names(snapshot, [1], NAME_NOT_RECORDED)[1]
    assert name
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        html = browser.get("/admin/mail/sent/", {"state": "all"}).content.decode()
        assert "Review refused addresses (2 unresolved)</a>" in html
        marker = '<a href="/admin/mail/refusals/?duid=1">1 address refused</a>'
        assert html.count(marker) == 2

        with CaptureQueriesContext(connection) as queries:
            listing = browser.get("/admin/mail/refusals/", {"duid": "1"})
        assert listing.status_code == 200
        # The Family's name opens its Timeline (#1570), its record id read
        # once for the page's two rows.
        assert len(link_reads(queries)) == 1
        html = listing.content.decode()
        # Dates first, then the Family's name, then its own DUID column
        # (#932), then the address and the recording email.
        headings = ["Refused at", "Family", "Family DUID", "Address", "Email"]
        thead = html.split("<thead>")[1].split("</thead>")[0]
        places = [thead.index(f">{heading}<") for heading in headings]
        assert places == sorted(places)
        link = timeline_link(harness.campaign, 1, name)
        assert html.count(f'<th scope="row">{link}</th>') == 2
        assert '<td class="numeric nowrap">1</td>' in html
        for mailbox, refusal in refusals.items():
            message = events[mailbox].message_id
            assert f'<a href="/admin/mail/refusals/{refusal.pk}/">{mailbox}</a>' in html
            assert f'<a href="/admin/mail/sent/{message}/">Open email</a>' in html
        # The name is shown, not searched: the filter stays an exact DUID.
        assert browser.get("/admin/mail/refusals/", {"duid": name}).status_code == 400

        refusal = refusals["head@example.org"]
        path = f"/admin/mail/refusals/{refusal.pk}/"
        html = browser.get(path).content.decode()
        assert f"{refusal.address} · {link} · " in html
        assert (
            f'<a href="/admin/mail/sent/{events["head@example.org"].message_id}/">'
        ) in html
        assert '<a href="/admin/mail/refusals/?duid=1">' in html
        assert 'data-in-place="refusal-clear"' in html
        current = SourceCurrent.objects.get()
        cleared = browser.post(
            path + "clearance/",
            dict(
                command_id=str(uuid4()),
                source_snapshot_id=str(current.snapshot_id),
                source_generation=str(current.generation),
                verified="yes",
                note="Called the Family; the mailbox works again.",
            ),
            HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
        )
        assert cleared.status_code == 302 and cleared["Location"] == path
        html = browser.get("/admin/mail/sent/", {"state": "all"}).content.decode()
        assert "Review refused addresses (1 unresolved)</a>" in html
        assert html.count(marker) == 1
        html = browser.get("/admin/mail/refusals/").content.decode()
        assert "head@example.org" not in html and "spouse@example.org" in html

    # One grouped query counts the shown page's refusals, however many rows.
    rows = [dict(id=event.message_id) for event in events.values()]
    rows.append(dict(id=uuid4()))
    with CaptureQueriesContext(connection) as queries:
        counted = with_refusal_counts(rows)
    assert len(queries) == 1
    assert [row["refused"] for row in counted] == [0, 1, 0]


def test_outgoing_mail_always_links_refused_addresses(response_service, google):
    """#935: an Administrator always sees the Review refused addresses link
    on Sent mail, with nothing refused and under any state filter or
    sort, not only when refusals exist."""
    activate_response_service(response_service)
    browser, _ = signed_in()
    link = '<a href="/admin/mail/refusals/">Review refused addresses</a>'
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for query in ({}, {"state": "all"}, {"state": "delivered"}, {"sort": "name"}):
            response = browser.get("/admin/mail/sent/", query)
            assert response.status_code == 200, query
            assert link in response.content.decode(), query


def test_an_email_counts_each_refused_address_once(response_service, google):
    """#935: an email to both heads with both addresses refused shows "2
    addresses refused"; a retry refused again at the same address records a
    second refusal against the same email, which still counts once."""
    harness = activate_response_service(response_service)
    heads = ("head@example.org", "spouse@example.org")
    first = refused(harness, address=heads[0], intended=heads, routed=heads)
    for mailbox in heads:
        remember(first, address=mailbox)

    # Retry the failed email, then have the provider refuse it again.
    failed = OutboxMessage.objects.get(pk=first.message_id)
    run = TaskRun.objects.get(pk=failed.task_id)
    failed = SimpleNamespace(
        message_id=failed.pk, version=failed.version, worker_id=failed.worker_id
    )
    change_run(
        run_id=run.pk,
        expected_version=run.version,
        action="permanent_failure",
        actor_id=run.worker_id,
        fence=run.fence,
        correlation_id=uuid4(),
        admit=permit,
    )
    render = rendering(
        configuration_id=harness.campaign.active_configuration.configuration_id,
        intended_recipients=heads,
        routed_recipients=heads,
    )
    with work_transaction():
        retry = retry_failed(
            run_id=run.pk,
            command_id=uuid4(),
            actor_id=uuid4(),
            correlation_id=uuid4(),
            admit=permit,
        )
        pending = change_outbox(failed, DeliveryAction.RETRY_FAILED, render=render)
    submitted = submit(pending, task=claim_task(pending, run_id=retry.run_id))
    again = change_outbox(
        submitted,
        DeliveryAction.FAIL_UNACCEPTED,
        evidence=replace(provider_evidence(), reason="recipient_refused"),
    )
    second = OutboxEvent.objects.get(message_id=again.message_id, version=again.version)
    assert second.pk != first.pk
    remember(second, address=heads[0])
    assert RecipientRefusal.objects.filter(address=heads[0]).count() == 2

    assert [
        row["refused"] for row in with_refusal_counts([{"id": first.message_id}])
    ] == [2]
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        html = browser.get("/admin/mail/sent/", {"state": "all"}).content.decode()
        own = browser.get(f"/admin/mail/sent/{first.message_id}/")
    assert '<a href="/admin/mail/refusals/?duid=1">2 addresses refused</a>' in html
    # The email's own page lists each refused address once, linking its
    # newest refusal (#1015): in the outcome panel of a delivered or failed
    # email (#1563).
    newest = RecipientRefusal.objects.filter(address=heads[0]).latest("created_at")
    links = [
        f'<a href="/admin/mail/refusals/{newest.pk}/">{heads[0]}</a>',
        f'<a href="/admin/mail/refusals/'
        f'{RecipientRefusal.objects.get(address=heads[1]).pk}/">{heads[1]}</a>',
    ]
    page = own.content.decode()
    assert f"{links[0]}, {links[1]}" in page
    assert page.count(f">{heads[0]}</a>") == 1


@pytest.mark.parametrize(
    "query",
    [
        "state=arbitrary",
        "q=invalid",
        "page=0",
        "size=501",
        "state=all&state=pending",
        "token=private",
        "sort=created_at",
        "sort=pk",
        "sort=family__family_duid",
        "sort=created&sort=-created",
    ],
)
def test_delivery_filters_are_closed(auth_service, google, query):
    """Unknown/duplicate fields, raw column names as sorts and unbounded
    pagination fail before reads."""
    browser, _ = signed_in()
    assert browser.get("/admin/mail/sent/?" + query).status_code == 400
    assert browser.get("/admin/mail/refusals/?" + query).status_code == 400


def test_delivery_lists_sort_on_the_server_and_count_pages(response_service, google):
    """Every column heading re-sorts the whole list; the navigator says
    "Page N of M" from a bounded count and keeps the sort on its links."""
    harness = activate_response_service(response_service)
    for mailbox in ("b@example.org", "a@example.org", "c@example.org"):
        remember(refused(harness, address=mailbox), address=mailbox)
    browser, _ = signed_in()
    path = "/admin/mail/refusals/"

    def addresses(**query):
        """The refused addresses in the order one page lists them."""
        html = browser.get(path, query).content.decode()
        return [
            mailbox
            for _, mailbox in sorted(
                (html.index(f">{mailbox}<"), mailbox)
                for mailbox in ("a@example.org", "b@example.org", "c@example.org")
                if f">{mailbox}<" in html
            )
        ]

    assert addresses(sort="address") == [
        "a@example.org",
        "b@example.org",
        "c@example.org",
    ]
    assert addresses(sort="-address") == [
        "c@example.org",
        "b@example.org",
        "a@example.org",
    ]
    assert addresses(sort="-address", size=25, page=1)[0] == "c@example.org"
    html = browser.get(path, {"sort": "-address"}).content.decode()
    assert 'aria-sort="descending"' in html and "Page 1 of 1" in html
    assert "Showing 1–3 of 3" in html
    assert '<input type="hidden" name="sort" value="-address">' in html
    listing = browser.get("/admin/mail/sent/", {"sort": "-purpose", "state": "all"})
    assert listing.status_code == 200
    html = listing.content.decode()
    assert 'aria-sort="descending"' in html and "Page 1 of 1" in html
    # Its headings are POST forms carrying the filters (#1562).
    assert (
        '<input type="hidden" name="state" value="all">'
        '<input type="hidden" name="size" value="25">'
        '<input type="hidden" name="sort" value="purpose">'
    ) in html
    # The command line's tokens of columns Sent mail no longer shows still
    # sort it (#1562); no heading is then marked sorted.
    listing = browser.get("/admin/mail/sent/", {"sort": "-attempts"})
    assert listing.status_code == 200
    assert "aria-sort" not in listing.content.decode()


def test_authority_is_rechecked_after_render(family_mail, google, monkeypatch):  # noqa: F811
    """An in-flight revocation cannot reveal even operational Family identities."""
    from parishkit.stewardship.jobs import delivery_views

    message = uncertain(family_mail)
    browser, _ = signed_in()
    original = delivery_views.render

    def revoked(*args, **kwargs):
        """Complete rendering then revoke the actual current principal."""
        result = original(*args, **kwargs)
        PortalUser.objects.update(disabled=True, version=F("version") + 1)
        return result

    monkeypatch.setattr(delivery_views, "render", revoked)
    response = browser.get(f"/admin/mail/sent/{message.pk}/")
    assert response.status_code == 403
    assert str(message.pk).encode() not in response.content
    assert not AuditEvent.objects.filter(event_type="delivery_viewed").exists()


def test_a_page_load_revoked_mid_request_keeps_the_sign_in_page(
    family_mail,  # noqa: F811
    google,
    monkeypatch,
):
    """A browser's page load revoked after admission goes to sign-in.

    The view admitted the session, so its principal is still on the request
    when the post-render recheck refuses it. The page load is sent to the
    sign-in page as an ended session, never drawn as a signed-in refusal
    (#2165).
    """
    from parishkit.stewardship.jobs import delivery_views

    message = uncertain(family_mail)
    browser, _ = signed_in()
    original = delivery_views.render

    def revoked(*args, **kwargs):
        """Complete rendering then revoke the actual current principal."""
        result = original(*args, **kwargs)
        PortalUser.objects.update(disabled=True, version=F("version") + 1)
        return result

    monkeypatch.setattr(delivery_views, "render", revoked)
    response = browser.get(
        f"/admin/mail/sent/{message.pk}/",
        headers={"Accept": "text/html", "Sec-Fetch-Mode": "navigate"},
    )
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login?ended=1&")
    assert str(message.pk).encode() not in response.content
    assert not AuditEvent.objects.filter(event_type="delivery_viewed").exists()


def test_web_cannot_read_render_or_sealed_substitution(family_mail):  # noqa: F811
    """Metadata grants do not quietly become general outbox read authority.

    The Mail message page's recipient addresses come only through the narrow
    definer function (#1024); the table grant is unchanged, so the web login
    still cannot select any rendering column, recipients included.
    """
    uncertain(family_mail)
    from django.db import DatabaseError

    with task_login(ServiceRole.WEB, exact=True):
        for sql in (
            "SELECT sealed_substitutions FROM stewardship_outbox_message",
            "SELECT html FROM stewardship_outbox_render",
            "SELECT intended_recipients FROM stewardship_outbox_render",
            "SELECT routed_recipients FROM stewardship_outbox_render",
            "SELECT evidence_note FROM stewardship_outbox_event",
        ):
            with (
                pytest.raises(DatabaseError) as error,
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(sql)
            assert error.value.__cause__.sqlstate == "42501"


RECIPIENTS = "SELECT kind, address FROM stewardship_delivery_recipients_v1(%s,%s)"


def recipients_as(service, message_id, actor_id, *, exact=True):
    """Call the recipients function as ``service``'s login; its rows or SQLSTATE."""
    from django.db import DatabaseError

    with task_login(service, exact=exact):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(RECIPIENTS, (message_id, actor_id))
                return cursor.fetchall()
        except DatabaseError as error:
            return error.__cause__.sqlstate


def test_mail_message_page_shows_only_the_recipient_addresses(
    family_mail,  # noqa: F811
    google,
):
    """#1024: the web login reads one email's recipient addresses through the
    definer function, for an Administrator only, and nothing else of its
    rendering; the Mail message page shows them under the Family line."""
    from parishkit.stewardship.jobs.outbox_models import OutboxRender

    message = uncertain(family_mail)
    render = OutboxRender.objects.filter(message=message).latest("created_at")
    expected = [("intended", value) for value in render.intended_recipients] + [
        ("routed", value) for value in render.routed_recipients
    ]
    assert render.intended_recipients
    browser, _ = signed_in()
    admin = PortalUser.objects.get(email="admin@example.org").pk
    # Only the addresses, as (kind, address) rows in stored order.
    assert recipients_as(ServiceRole.WEB, message.pk, admin) == expected
    assert recipients_as(ServiceRole.WEB, uuid4(), admin) == []
    # A Staff user, an unknown or missing actor, and a disabled
    # Administrator are refused, as are logins without EXECUTE and a login
    # that has EXECUTE but is not the web login.
    rule = address("staff@example.org", ("staff",))
    change(
        family_mail.service.store,
        family_mail.service.store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **rule}],
    )
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    signed_in()
    staff = PortalUser.objects.get(email="staff@example.org").pk
    for actor in (staff, uuid4(), None):
        assert recipients_as(ServiceRole.WEB, message.pk, actor) == "42501"
    for service in (ServiceRole.WORKER, ServiceRole.MAIL_DISPATCH):
        assert recipients_as(service, message.pk, admin) == "42501"
    assert recipients_as(ServiceRole.WEB, message.pk, admin, exact=False) == "42501"
    # The page names them under the Family line, before the attempt history.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        page = browser.get(f"/admin/mail/sent/{message.pk}/")
    assert page.status_code == 200
    html = page.content.decode()
    # Each address the email was sent to is followed by its latest attempt's
    # outcome (#806): this email's provider could not say whether it
    # arrived. In Production that is the To: line; in Testing mode, the
    # Testing line.
    production = render.routed_recipients == render.intended_recipients
    suffix = " (not sure it arrived)"
    line = (
        '<p id="email-recipients">To: '
        + ", ".join(
            escape(value) + (suffix if production else "")
            for value in render.intended_recipients
        )
        + "</p>"
    )
    assert line in html
    assert html.index("Family DUID:") < html.index(line) < html.index("Attempt history")
    assert render.subject not in html
    # Routed elsewhere only in Testing mode.
    assert (render.routed_recipients != render.intended_recipients) == (
        'id="email-routed"' in html
    )
    if not production:
        assert (
            '<p id="email-routed">Testing mode sends it to: '
            + ", ".join(escape(value) + suffix for value in render.routed_recipients)
            + "</p>"
        ) in html
    PortalUser.objects.filter(pk=admin).update(disabled=True, version=F("version") + 1)
    assert recipients_as(ServiceRole.WEB, message.pk, admin) == "42501"


def test_a_refused_recipient_read_leaves_the_page_to_its_recheck(
    family_mail,  # noqa: F811
    google,
    monkeypatch,
):
    """#1024: when the recipients function refuses (the Administrator was
    demoted after the page admitted them), the read returns None inside a
    savepoint, so the page is not a database error: its final authority
    recheck refuses the answer instead, and nothing is audited."""
    from parishkit.stewardship.jobs import delivery_views
    from parishkit.stewardship.jobs.delivery_reads import email_recipients

    message = uncertain(family_mail)
    browser, _ = signed_in()
    admin = PortalUser.objects.get(email="admin@example.org").pk
    # Directly: a refused actor gives None and the transaction stays usable.
    with task_login(ServiceRole.WEB, exact=True), transaction.atomic():
        assert email_recipients(message.pk, uuid4(), message.state) is None
        assert OutboxMessage.objects.filter(pk=message.pk).exists()
    original = delivery_views.read_detail

    def demoted(*args, **kwargs):
        """Read the page, then disable its Administrator before the recipients."""
        result = original(*args, **kwargs)
        PortalUser.objects.filter(pk=admin).update(
            disabled=True, version=F("version") + 1
        )
        return result

    monkeypatch.setattr(delivery_views, "read_detail", demoted)
    response = browser.get(f"/admin/mail/sent/{message.pk}/")
    assert response.status_code == 403
    assert str(message.pk).encode() not in response.content
    assert not AuditEvent.objects.filter(event_type="delivery_viewed").exists()


def test_verified_clearance_form_is_audited_and_replay_safe(response_service, google):
    """The form carries current source identity and never places notes in URLs."""
    harness = activate_response_service(response_service)
    refusal = remember(refused(harness))
    browser, _ = signed_in()
    path = f"/admin/mail/refusals/{refusal.pk}/"
    current = SourceCurrent.objects.get()
    values = dict(
        command_id=str(uuid4()),
        source_snapshot_id=str(current.snapshot_id),
        source_generation=str(current.generation),
        verified="yes",
        note="Verified with the Family <script>not executable</script>",
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        activity = PortalSession.objects.get().last_activity_at
        with CaptureQueriesContext(connection) as queries:
            page = browser.get(path)
        assert page.status_code == 200 and b"csrfmiddlewaretoken" in page.content
        # The Family's name opens its Timeline (#1570), its record id read once.
        assert len(link_reads(queries)) == 1
        assert PortalSession.objects.get().last_activity_at == activity
        assert browser.post(path + "clearance/", values).status_code == 403
        for _ in range(2):
            result = browser.post(
                path + "clearance/",
                values,
                HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
            )
            assert result.status_code == 302 and result["Location"] == path
        result = browser.get(path)
        assert b"&lt;script&gt;not executable&lt;/script&gt;" in result.content
        assert b"<script>not executable</script>" not in result.content
    assert RecipientRefusalResolution.objects.count() == 1


@pytest.mark.parametrize(
    "action",
    ["note", "accept", "confirm_unsent", "resend", "retry_failed", "retry_unsent"],
)
def test_delivery_forms_apply_once_with_current_session_and_csrf(
    family_mail,  # noqa: F811
    google,
    monkeypatch,
    settings,
    action,  # noqa: F811
):
    """Actual evidence forms bind exact state and never perform provider work."""
    from parishkit.stewardship.accounts import family_authentication
    from parishkit.stewardship.campaigns.schedule_models import (
        ScheduleFulfillment,
        ScheduleOccurrence,
    )
    from parishkit.stewardship.jobs.delivery_resolution_models import DeliveryResolution
    from parishkit.stewardship.jobs.models import TaskRun

    from .test_delivery_resolution_postgresql import failed_delivery

    settings.STEWARDSHIP_PUBLIC_ORIGIN = "http://localhost:8000"
    monkeypatch.setattr(family_authentication, "runtime", lambda: family_mail.rings)
    status = {
        "retry_failed": FamilyDeliveryStatus.PERMANENT,
        "retry_unsent": None,
    }.get(action, FamilyDeliveryStatus.UNKNOWN)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = failed_delivery(family_mail, status)
        old_version, old_attempt = message.version, message.attempt
        browser, _ = signed_in()
        path = f"/admin/mail/sent/{message.pk}/"
        values = dict(
            command_id=str(uuid4()),
            expected_version=str(message.version),
            action=action,
            note="Independent confirmation <script>evidence</script>",
        )
        if action == "resend":
            values["duplicate_acknowledged"] = "yes"
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = browser.get(path)
            assert page.status_code == 200
            # The outcome panel asks its question first, its answer for
            # this action's form above the Admin evidence (#1563).
            html = page.content.decode()
            panel = html.index('id="outcome-heading"')
            form = html.index(f'<input type="hidden" name="action" value="{action}">')
            assert panel < form < html.index("Admin evidence and decisions")
            assert browser.post(path + "resolution/", values).status_code == 403
            for _ in range(2):
                response = browser.post(
                    path + "resolution/",
                    values,
                    HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
                )
                assert response.status_code == 302 and response["Location"] == path
            result = browser.get(path)
            assert b"&lt;script&gt;evidence&lt;/script&gt;" in result.content
            assert b"<script>evidence</script>" not in result.content
            # The provider's "not sure it arrived" follows the address only
            # while the email still is; any resolution but a note settles it
            # (#806).
            assert (b"(not sure it arrived)" in result.content) == (action == "note")
            if action == "accept":
                assert b"Sending it again is not available" not in result.content
                # The heading is the state's icon and word (#2770).
                assert re.search(
                    rb"data-in-place-focus><svg [^>]*>.*?</svg>Delivered</h2>",
                    result.content,
                )
            if action == "confirm_unsent":
                # The Admin record is not presented as a provider refusal.
                assert b"Not sent, per provider records; no resend" in result.content
                assert b"Not accepted; delivery failed" not in result.content
        assert DeliveryResolution.objects.count() == 1
        message.refresh_from_db()
        command = DeliveryResolution.objects.get()
        assert command.preparation is None
        assert message.attempt == old_attempt
        retrying = action in {"resend", "retry_failed", "retry_unsent"}
        assert message.state == (
            "pending"
            if retrying
            else "delivered"
            if action == "accept"
            else "permanent_failure"
            if action == "confirm_unsent"
            else "delivery_unknown"
        )
        assert message.version == old_version + (
            0 if action == "note" else 2 if action == "resend" else 1
        )
        assert TaskRun.objects.get(pk=message.task_id).state == "failed"
        assert TaskRun.objects.filter(root_id=message.task_id).count() == (
            2 if retrying else 1
        )
        if retrying:
            child = TaskRun.objects.get(pk=command.retry_task_id)
            assert child.state == "queued" and child.parent_id == message.task_id
        assert ScheduleFulfillment.objects.count() == (1 if action == "accept" else 0)
        if action in {"accept", "confirm_unsent"}:
            assert ScheduleOccurrence.objects.get(pk=message.semantic_key).state == (
                "succeeded" if action == "accept" else "failed"
            )
        assert AuditEvent.objects.filter(subject_id=command.pk).count() == 1
        if action != "note":
            stale = values | {"command_id": str(uuid4())}
            assert (
                browser.post(
                    path + "resolution/",
                    stale,
                    HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
                ).status_code
                == 409
            )
            assert DeliveryResolution.objects.count() == 1


def test_invalid_form_has_private_accessible_recovery(family_mail, google):  # noqa: F811
    """Validation errors are navigable HTML, not JSON or an echo of private data."""
    message = uncertain(family_mail)
    browser, _ = signed_in()
    path = f"/admin/mail/sent/{message.pk}/"
    with task_login(ServiceRole.WEB, exact=True):
        assert browser.get(path).status_code == 200
        response = browser.post(
            path + "resolution/",
            dict(
                command_id="invalid",
                expected_version="1",
                action="accept",
                note="private-evidence-marker",
            ),
            HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
        )
    assert response.status_code == 400
    assert response["Content-Type"].startswith("text/html")
    assert b'role="alert"' in response.content
    assert b'"/admin/mail/sent/"' in response.content
    assert b"private-evidence-marker" not in response.content
    assert response["Cache-Control"] == "no-store"


def test_preparation_retry_form_preserves_failed_task_and_hides_stale_action(
    family_mail,  # noqa: F811
    google,
):
    """Explicit local preparation retry creates one child, not a second ticket."""
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.storage import _status

    from .test_family_mail_preparation_postgresql import allocate
    from .test_taskrun_postgresql import act

    browser, _ = signed_in()
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        ticket = allocate()
        act(
            act(_status(TaskRun.objects.get(pk=ticket.task_id)), "claim"),
            "permanent_failure",
        )
        page_path = f"/admin/system/background/{ticket.task_id}/"
        values = {"command_id": str(uuid4())}
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = browser.get(page_path)
            assert (
                page.status_code == 200 and b"family-preparation-retry/" in page.content
            )
            assert (
                browser.post(
                    page_path + "family-preparation-retry/", values
                ).status_code
                == 403
            )
            # A field the form does not have (a stale page) says to reload,
            # not the closed "Check this value." (#1401); nothing is retried.
            stale = browser.post(
                page_path + "family-preparation-retry/",
                values | {"extra": "x"},
                HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
            )
            assert stale.status_code == 400
            assert b"the page changed after you opened it" in stale.content
            assert b"Open the page again, then try again." in stale.content
            assert (
                f'<a href="{page_path}">Return to the previous page</a>'.encode()
                in stale.content
            )
            assert b"Check this value." not in stale.content
            for _ in range(2):
                result = browser.post(
                    page_path + "family-preparation-retry/",
                    values,
                    HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
                )
                assert result.status_code == 302
            assert b"family-preparation-retry/" not in browser.get(page_path).content
            conflict = browser.post(
                page_path + "family-preparation-retry/",
                {"command_id": str(uuid4())},
                HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
            )
            assert conflict.status_code == 409
        assert TaskRun.objects.get(pk=ticket.task_id).state == "failed"
        assert TaskRun.objects.filter(root_id=ticket.task_id).count() == 2


def hold_campaign_work():
    """Leave a campaign work gate running on the current campaign, so other
    campaign work holds it (loaded as offline input, as the restore review
    tests do)."""
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.campaigns.runtime_models import CampaignWorkGate

    campaign = SystemConfiguration.objects.get().current_campaign_id
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        CampaignWorkGate.objects.create(
            campaign_id=campaign,
            request_id=uuid4(),
            state="running",
            correlation_id=uuid4(),
        )
        cursor.execute("SET LOCAL session_replication_role = origin")


def test_held_decisions_are_shown_unavailable_and_still_refused(
    family_mail,  # noqa: F811
    google,
    monkeypatch,
    settings,
):
    """While other campaign work holds the email, its decisions are drawn
    unavailable, named by the held notice; a posted one is still refused
    (#1331)."""
    from parishkit.stewardship.accounts import family_authentication
    from parishkit.stewardship.jobs.delivery_resolution_models import DeliveryResolution

    from .test_delivery_resolution_postgresql import failed_delivery

    settings.STEWARDSHIP_PUBLIC_ORIGIN = "http://localhost:8000"
    monkeypatch.setattr(family_authentication, "runtime", lambda: family_mail.rings)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = failed_delivery(family_mail, FamilyDeliveryStatus.UNKNOWN)
        browser, _ = signed_in()
        hold_campaign_work()
        path = f"/admin/mail/sent/{message.pk}/"
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            html = browser.get(path).content.decode()
            response = browser.post(
                path + "resolution/",
                dict(
                    command_id=str(uuid4()),
                    expected_version=str(message.version),
                    action="accept",
                    note="Seen in the provider's log.",
                ),
                HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
            )
    section = html[html.index('id="outcome-heading"') :].split("</section>")[0]
    assert 'id="reason-found-held"' in section
    # Every answer, the resend's among them, is held, named by the same
    # notice (#1331, #1563), with no form to send.
    for value in ("sent", "not_sent", "unsure"):
        assert (
            f'name="found" value="{value}" disabled '
            'aria-describedby="reason-found-held">'
        ) in section
    assert "<form" not in section
    assert response.status_code != 302
    assert DeliveryResolution.objects.count() == 0


def test_clear_is_unavailable_while_campaign_work_holds_it(response_service, google):
    """The Refused address page names why Clear is unavailable, and a posted
    clearance is still refused (#1331)."""
    harness = activate_response_service(response_service)
    refusal = remember(refused(harness))
    browser, _ = signed_in()
    path = f"/admin/mail/refusals/{refusal.pk}/"
    current = SourceCurrent.objects.get()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        assert b"Describe how you verified the mailbox" in browser.get(path).content
    hold_campaign_work()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        html = browser.get(path).content.decode()
        response = browser.post(
            path + "clearance/",
            dict(
                command_id=str(uuid4()),
                source_snapshot_id=str(current.snapshot_id),
                source_generation=str(current.generation),
                verified="yes",
                note="Called the Family.",
            ),
            HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
        )
    assert 'id="refusal-clear-unavailable"' in html
    assert "other campaign work" in html
    assert (
        'aria-disabled="true" aria-describedby="refusal-clear-unavailable" '
        'class="btn btn-primary">Clear verified refusal</button>'
    ) in html
    assert response.status_code != 302
    assert RecipientRefusalResolution.objects.count() == 0


@pytest.mark.parametrize(
    ("change_sql", "words"),
    [
        (
            "UPDATE stewardship_campaign_credentials SET population_dirty=true",
            "it needs up-to-date parish data from ParishSoft",
        ),
        (
            "UPDATE stewardship_campaign SET state='archived'",
            "the current campaign is archived",
        ),
        (
            "UPDATE stewardship_system_configuration SET current_campaign_id=NULL",
            "there is no current campaign",
        ),
    ],
)
def test_clear_names_each_missing_condition(
    response_service, google, change_sql, words
):
    """Stale ParishSoft data, an archived campaign or no current campaign each
    show Clear unavailable with that reason; a posted clearance is still
    refused (#1331). The state is loaded as offline input."""
    harness = activate_response_service(response_service)
    refusal = remember(refused(harness))
    browser, _ = signed_in()
    path = f"/admin/mail/refusals/{refusal.pk}/"
    current = SourceCurrent.objects.get()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(change_sql)
        cursor.execute("SET LOCAL session_replication_role = origin")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        html = browser.get(path).content.decode()
        response = browser.post(
            path + "clearance/",
            dict(
                command_id=str(uuid4()),
                source_snapshot_id=str(current.snapshot_id),
                source_generation=str(current.generation),
                verified="yes",
                note="Called the Family.",
            ),
            HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
        )
    assert words in html
    assert (
        'aria-disabled="true" aria-describedby="refusal-clear-unavailable" '
        'class="btn btn-primary">Clear verified refusal</button>'
    ) in html
    assert response.status_code != 302
    assert RecipientRefusalResolution.objects.count() == 0
