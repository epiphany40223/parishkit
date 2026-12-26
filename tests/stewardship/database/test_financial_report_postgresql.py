"""Financial stewardship detail under the real web role, with exact money."""

import json
import logging
from dataclasses import asdict, replace
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.family_identity import code_context
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.family_mail_dispatch import finish_submission
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.reports import financial_views
from parishkit.stewardship.reports.financial import (
    PAGE_SIZE,
    FinancialQuery,
    financial_page,
    giving_proof,
)
from parishkit.stewardship.responses.models import SubmissionReceiptOccurrence
from parishkit.stewardship.source.leases import release_source
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.source.snapshot_names import snapshot_family_names
from parishkit.stewardship.source.snapshots import promote_snapshot
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED

from ..financial_factory import record
from ..test_financial_answers import CHECK, OPTIONS, OTHER
from .auth_builders import signed_in, unguarded
from .campaign_builders import campaign_clock, change, close_campaign, command
from .family_mail_builders import claim
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    respond,
    response_source,
)
from .response_builders import login as family_login
from .role_grants import web_login
from .source_builders import permit, prepare
from .task_logins import task_login
from .taskrun_builders import act
from .test_admin_refusal_log_postgresql import entries as refusals
from .test_financial_source_postgresql import financial_source
from .test_information_followup_postgresql import search
from .test_ministry_responses_postgresql import revisit
from .test_receipt_dispatch_postgresql import begin
from .test_report_workspace_postgresql import read as get

pytestmark = pytest.mark.django_db(transaction=True)

# Staff with the Family pledges designation (#3018), who see each Family's
# pledge as every Staff member did before it.
STAFF = Principal(uuid4(), frozenset({"staff"}), frozenset(), pledges=True)
# The fixture campaign's zone, which the date filter cases below send.
NY = "America/New_York"
# The Family status refinements of the historical population (#2324).
REFINEMENTS = ("inactive", "unavailable")


def pledge(harness, form, **financial):
    """Submit one complete live response carrying this financial answer."""
    answers = answers_for(form)
    answer = dict(annual_pledge="1,234.5", frequency="monthly") | financial
    # A positive pledge must name a share method whenever any are offered.
    positive = answer["annual_pledge"] not in {"0", "0.00"}
    offered = [
        option["id"]
        for option in form["financial"]["options"]
        if not option["free_text"]
    ]
    answer.setdefault("shares", {offered[0]: ""} if positive and offered else {})
    answers["financial"] = answer
    return respond(harness, form, answers)


PROVE = object()


def report(harness, *, principal=STAFF, proof=PROVE, page_size=PAGE_SIZE, **values):
    """Read through actual restricted SQL grants, not the migration owner.

    Every responding Family is read (Including Families that left, #2324)
    unless ``values`` names another population: these cases test the
    selection over Families whatever their status, while the page's own
    default is today's campaign Families.
    """
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=harness.campaign.pk
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        return financial_page(
            campaign.pk,
            FinancialQuery.parse({"scope": "historical"} | values),
            principal,
            proof=giving_proof(campaign) if proof is PROVE else proof,
            parish_name="Sample Parish",
            configuration=campaign.active_configuration.values,
            page_size=page_size,
        )


def family_session(harness, duid):
    """Sign another real household in with its own live campaign credential."""
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=duid)
    code = harness.rings.general.decrypt(
        family.code_ciphertext, context=code_context(family.pk)
    ).decode()
    client, response = family_login(code)
    assert response.status_code == 302
    return replace(harness, code=code, client=client, request=response.wsgi_request)


def test_effective_response_exact_money_filters_and_privacy(response_service):
    """One row per effective live response, with only its own source money.

    The exact totals are the proof: another Family's decoy rows, if wrongly
    admitted, would be summed into them rather than shown beside them.
    """
    harness = response_service
    financial_source(harness, modules=["financial"], options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        first = pledge(
            harness, load_form(harness), shares={CHECK: "", OTHER: "Stock gift"}
        )
    page = report(harness)
    assert page["total"] == 1 and len(page["rows"]) == 1
    row = page["rows"][0]
    assert row["annual"].display == "$1,234.50"
    # 1,234.50 / 12 is 102.875: the exact helper rounds half up, no float drift.
    assert row["installment"].display == "$102.88"
    assert row["frequency_label"] == "Monthly" and row["family_version"] == 1
    assert [share["text"] for share in row["shares"]] == ["", "Stock gift"]
    assert all(share["label"] != "Unavailable share method" for share in row["shares"])
    # The harness source holds 1,200.00 pledged and 100.00 contributed for this
    # Family's mapped comparison funds; the 9,999.00 and 8,888.00 rows belong to
    # another Family and would change these exact totals if they were admitted.
    assert row["source_pledge"].display == "$1,200.00"
    assert row["source_contributions"].display == "$100.00"
    summary = page["summary"]
    assert summary["families"] == 1
    assert summary["annual_total"].display == "$1,234.50"
    assert dict(summary["frequencies"])["Monthly"] == 1
    assert summary["no_share"] == 0 and len(summary["shares"]) == 2
    assert page["metadata"]["giving_through"] is not None

    # Without the completeness proof, source money is unavailable, never zero.
    proven = giving_proof(
        Campaign.objects.select_related("active_configuration").get(
            pk=harness.campaign.pk
        )
    )
    assert proven is not None
    # A proof of any other snapshot or configuration withholds too: the proof is
    # separate statements away from the report, so a change in between must not
    # attribute another snapshot's money to this window.
    for proof in (
        None,
        proven | {"snapshot": str(uuid4())},
        proven | {"configuration": str(uuid4())},
    ):
        withheld = report(harness, proof=proof)
        row = withheld["rows"][0]
        assert not row["source_pledge"].available
        assert row["source_pledge"].display == "Unavailable"
        assert not row["source_contributions"].available
        assert row["annual"].display == "$1,234.50"
        assert withheld["metadata"]["giving_through"] is None

    for values, found in (
        ({"amount": "nonzero"}, 1),
        ({"amount": "zero"}, 0),
        ({"pledge_min": "1234.50", "pledge_max": "1234.50"}, 1),
        ({"pledge_max": "1234.49"}, 0),
        ({"pledge_min": "1234.51"}, 0),
        ({"frequency": "monthly"}, 1),
        ({"frequency": "weekly"}, 0),
        ({"frequency": "none"}, 0),
        ({"share": CHECK}, 1),
        ({"share": "none"}, 0),
        ({"share": str(uuid4())}, 0),
        ({"search": "no such family"}, 0),
        ({"search": str(row["family_duid"])}, 1),
        ({"active": "inactive"}, 0),
        ({"latest_start": "2000-01-01", "latest_end": "2999-12-31", "zone": NY}, 1),
        ({"first_end": "2000-01-01", "zone": NY}, 0),
    ):
        assert report(harness, **values)["total"] == found, values

    # A replacement keeps one row: the latest intent with its first-response date.
    with web_login():
        second = pledge(harness, revisit(harness), annual_pledge="0", frequency="")
    replaced = report(harness)
    assert replaced["total"] == 1
    current = replaced["rows"][0]
    assert current["id"] == str(second.pk) and current["family_version"] == 2
    assert current["first_submitted_at"] == first.submitted_at
    assert current["annual"].display == "$0.00"
    # This zero pledge omitted its frequency, so there is no installment.
    assert not current["installment"].available
    assert current["frequency_label"] == "No frequency" and current["shares"] == []
    assert replaced["summary"]["no_share"] == 1
    assert report(harness, amount="zero", frequency="none", share="none")["total"] == 1

    outsider = Principal(uuid4(), frozenset({"ministry_leader"}), frozenset({9}))
    with pytest.raises(PermissionError):
        report(harness, principal=outsider)


def test_unproven_giving_and_closed_parameters(response_service):
    """An incomplete giving read withholds money; SQL refuses unknown parameters."""
    harness = response_service
    financial_source(harness, covered=False)
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness))
    row = report(harness)["rows"][0]
    assert not row["source_pledge"].available
    assert not row["source_contributions"].available
    assert report(harness)["metadata"]["giving_through"] is None

    neutral = {"filters": FinancialQuery().sql_filters(), "proof": None}
    identity = str(uuid4())
    invalid = (
        # Wrong containers: the closed refusal, never a container operator's own
        # error for a scalar, an array or a JSON null where an object belongs.
        5,
        [],
        None,
        neutral | {"filters": None},
        neutral | {"filters": "any"},
        neutral | {"filters": []},
        neutral | {"proof": []},
        neutral | {"proof": "proof"},
        neutral | {"proof": True},
        neutral | {"proof": {"snapshot": identity}},
        neutral | {"proof": {"snapshot": identity, "configuration": identity, "x": 1}},
        neutral | {"proof": {"snapshot": identity.upper(), "configuration": identity}},
        neutral | {"proof": {"snapshot": identity, "configuration": 7}},
        neutral | {"extra": 1},
        {"filters": neutral["filters"]},
        neutral | {"filters": neutral["filters"] | {"pledge_min": "1,234"}},
        neutral | {"filters": neutral["filters"] | {"pledge_min": "12.5"}},
        neutral
        | {"filters": neutral["filters"] | {"pledge_min": "9", "pledge_max": "1"}},
        neutral | {"filters": neutral["filters"] | {"latest_start": "2026-02-30"}},
        neutral | {"filters": neutral["filters"] | {"sort": "random"}},
        neutral | {"filters": neutral["filters"] | {"amount": "all"}},
        neutral | {"filters": neutral["filters"] | {"share": "no-such-option"}},
        # Both bounds present with one malformed: the closed refusal, never a
        # cast error that would echo the submitted value.
        neutral
        | {"filters": neutral["filters"] | {"pledge_min": "1,234", "pledge_max": "5"}},
        neutral
        | {"filters": neutral["filters"] | {"pledge_min": "5", "pledge_max": "x"}},
        neutral
        | {
            "filters": neutral["filters"]
            | {"first_start": "2026-13-01", "first_end": "2026-01-01"}
        },
        # Well-formed but inverted intervals: SQL is the authority for a later
        # capture that never passes through the application's parser.
        neutral
        | {
            "filters": neutral["filters"]
            | {"first_start": "2026-02-01", "first_end": "2026-01-31"}
        },
        neutral
        | {
            "filters": neutral["filters"]
            | {"latest_start": "2026-02-01", "latest_end": "2026-01-31"}
        },
        neutral | {"filters": {"search": ""}},
        neutral | {"filters": neutral["filters"] | {"unknown": ""}},
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for parameters in invalid:
            with (
                pytest.raises(DatabaseError, match="Invalid financial report"),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(
                    "SELECT stewardship_financial_report_v2("
                    "%s,%s::jsonb,'live',NULL,1,50)",
                    [harness.campaign.pk, json.dumps(parameters)],
                )
        # Positive control: the neutral object is accepted, in paged and complete
        # modes, so each refusal above is about its one changed value.
        with connection.cursor() as cursor:
            # A complete result needs no page size; a page must state one.
            for page_number, page_size in ((1, 50), (1, 1), (1, 200), (None, None)):
                cursor.execute(
                    "SELECT stewardship_financial_report_v2("
                    "%s,%s::jsonb,'live',NULL,%s,%s)"
                    "->'total'",
                    [harness.campaign.pk, json.dumps(neutral), page_number, page_size],
                )
                assert cursor.fetchone()[0] in (1, "1")
            for page_number, page_size in (
                (0, 50),
                (10001, 50),
                (1, 0),
                (1, 201),
                (1, None),
            ):
                with (
                    pytest.raises(DatabaseError, match="Invalid financial report"),
                    transaction.atomic(),
                ):
                    cursor.execute(
                        "SELECT stewardship_financial_report_v2("
                        "%s,%s::jsonb,'live',NULL,%s,%s)",
                        [
                            harness.campaign.pk,
                            json.dumps(neutral),
                            page_number,
                            page_size,
                        ],
                    )
    for values in (
        {"pledge_min": "1,234"},
        {"pledge_min": "5", "pledge_max": "1"},
        {"latest_start": "2026-02-30"},
        {"first_start": "2026-02-01", "first_end": "2026-01-01"},
        {"share": "bad share!"},
        {"sort": "random"},
        {"unknown": "x"},
    ):
        with pytest.raises(ValueError):
            FinancialQuery.parse(values)


def test_retained_wording_survives_a_later_year_label_edit(response_service):
    """A row keeps the wording its Family saw; summary and filter use today's."""
    harness = response_service
    option = dict(id=CHECK, label="By check in {{ campaign_year }}", free_text=False)
    financial_source(harness, options=[option])
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
    seen = report(harness)["rows"][0]["shares"][0]["label"]
    assert seen.startswith("By check in ") and "Jubilee" not in seen
    receipt = change(
        harness.service.store,
        harness.service.store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": {"year_label": "Jubilee"},
            }
        ],
    )
    assert receipt.state == "applied"
    after = report(harness)
    # The real lookup finds the immutable configuration that Family answered,
    # not the campaign's newer active one.
    assert after["rows"][0]["shares"] == [
        {"id": CHECK, "label": seen, "short": seen, "text": ""}
    ]
    assert after["share_choices"] == [(CHECK, "By check in Jubilee")]
    assert after["summary"]["shares"] == [("By check in Jubilee", 1)]


def test_archived_campaign_proves_its_own_pinned_source(response_service):
    """An archived report follows its retained source, never a successor's."""
    retained, _ = financial_source(response_service)
    harness = activate_response_service(response_service)
    with web_login():
        submitted = pledge(harness, load_form(harness))
    # Archive may not abandon a live response's confirmation, so deliver it
    # through the real mail-dispatch owner first.
    message = OutboxMessage.objects.get(
        pk=SubmissionReceiptOccurrence.objects.get(submission=submitted).outbox_id
    )
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        assert begin(message, execution) is not None
        finish_submission(
            message.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
        )
    actor = uuid4()
    close_campaign(harness.campaign, actor)
    for row in TaskRun.objects.filter(state="running"):
        act(_status(row), "permanent_failure")
    with campaign_clock(harness.campaign.active_configuration.ends_at):
        command(harness.campaign, actor, Action.ARCHIVE)
        successor, lease = prepare(response_source())
        try:
            with work_transaction():
                promote_snapshot(successor.pk, lease, admit=permit, reconcile=permit)
        finally:
            release_source(lease)
        campaign = Campaign.objects.select_related("active_configuration").get(
            pk=harness.campaign.pk
        )
        assert campaign.state == "archived"
        # The pinned-source read must work under the restricted web role.
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
        ):
            proof = giving_proof(campaign)
        assert proof is not None
        assert proof["snapshot"] == str(retained.pk) != str(successor.pk)
        row = report(harness)["rows"][0]
        assert row["source_pledge"].display == "$1,200.00"
        assert row["source_contributions"].display == "$100.00"
        # A proof of the newer current snapshot is not a proof of this report.
        current = report(harness, proof=proof | {"snapshot": str(successor.pk)})
        assert not current["rows"][0]["source_pledge"].available
        assert current["metadata"]["giving_through"] is None


def test_campaign_without_the_module_is_denied_and_unlinked(response_service, google):
    """No financial module means no entry, no report and no empty financial page."""
    harness = response_service
    assert "financial" not in harness.campaign.active_configuration.values["modules"]
    route = reverse("admin:financial_report")
    with pytest.raises(PermissionError, match="not enabled"):
        report(harness)
    browser, login = signed_in()
    assert login.status_code == 302
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        # Its greyed menu entry's reason, not the report (#1128).
        response, body = get(browser, route)
        assert response.status_code == 409
        assert b"does not include Financial stewardship" in body
        response, body = get(browser, reverse("admin:response_dashboard"))
        assert response.status_code == 200 and route.encode() not in body


def head(member, family):
    """One active head makes a synthetic household eligible for the campaign."""
    return dict(
        memberDUID=member,
        familyDUID=family,
        firstName="Head",
        lastName=f"Of{family}",
        memberType="Head",
        memberStatus="Active",
        emailAddress=f"head{family}@example.org",
    )


def test_source_totals_respect_fund_window_and_giving_cutoff(response_service):
    """This Family's own rows outside the mapped fund, window or cutoff never count."""
    harness = response_service
    own = dict(family_key="1")
    snapshot, _ = financial_source(
        harness,
        # A fixed past cutoff keeps this case independent of today's date.
        giving_as_of="2026-03-01",
        extra_funds={4: dict(fundId=4, name="Unmapped", active=True)},
        extra_pledges={
            "203": record("7654.32", effective_date="2026-01-01", fund_key="4", **own),
            "204": record("4321.09", effective_date="2025-12-31", **own),
            "205": record("6543.21", effective_date="2027-01-01", **own),
            # The window's last day counts; a pledge is not cut off by giving.
            "206": record("11.00", effective_date="2026-12-31", **own),
        },
        extra_contributions={
            "304": record("333.33", effective_date="2025-12-31", **own),
            "305": record("444.44", effective_date="2026-03-02", **own),
            "306": record("777.77", effective_date="2026-01-01", fund_key="4", **own),
            # The cutoff day itself is part of the complete giving read.
            "307": record("5.00", effective_date="2026-03-01", **own),
        },
    )
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness))
    campaign = Campaign.objects.get(pk=harness.campaign.pk)
    # The application's own rule refuses a backdated cutoff, so this exercises
    # the SQL predicates directly with a proof of exactly what SQL selects.
    assert giving_proof(campaign) is None
    proof = {
        "snapshot": str(snapshot.pk),
        "configuration": str(campaign.active_configuration_id),
    }
    page = report(harness, proof=proof)
    row = page["rows"][0]
    assert row["source_pledge"].display == "$1,211.00"
    assert row["source_contributions"].display == "$105.00"
    assert page["metadata"]["giving_through"].isoformat() == "2026-03-01"
    # Those exact totals are the proof: a wrongly admitted row would be summed
    # into them, not displayed beside them, so no text scan could catch it.


def test_several_families_summary_order_and_pages(response_service, google):
    """The summary covers every match, never the page; money stays with its Family.

    The page's Timeline links (#1570) are one Family record read, however
    many rows the page shows.
    """
    harness = response_service
    financial_source(
        harness,
        options=map(asdict, OPTIONS),
        extra_families={
            6: dict(familyDUID=6, registeredOrganizationID=5, lastName="Zeta")
        },
        extra_members={21: head(21, 2), 22: head(22, 6)},
    )
    harness = activate_response_service(harness)
    # The harness freezes the campaign clock, so advance it between submissions
    # to give the two date sorts distinct times rather than a three-way tie.
    opened = harness.campaign.active_configuration.starts_at
    with campaign_clock(opened + timedelta(hours=1)), web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
    with campaign_clock(opened + timedelta(hours=2)), web_login():
        second = family_session(harness, 2)
        pledge(
            second,
            load_form(second),
            annual_pledge="500",
            frequency="weekly",
            shares={OTHER: "Stock gift"},
        )
    with campaign_clock(opened + timedelta(hours=3)), web_login():
        third = family_session(harness, 6)
        pledge(third, load_form(third), annual_pledge="0", frequency="")
    page = report(harness)
    rows = {row["family_duid"]: row for row in page["rows"]}
    assert page["total"] == 3 and set(rows) == {1, 2, 6}
    # Each Family receives only its own source rows; a proven complete read with
    # no matching row is a real zero, not an unavailable amount.
    assert rows[1]["source_pledge"].display == "$1,200.00"
    assert rows[1]["source_contributions"].display == "$100.00"
    assert rows[2]["source_pledge"].display == "$9,999.00"
    assert rows[2]["source_contributions"].display == "$8,888.00"
    assert rows[6]["source_pledge"].available
    assert rows[6]["source_pledge"].display == "$0.00"
    assert rows[6]["source_contributions"].display == "$0.00"
    assert rows[2]["installment"].display == "$9.62"  # 500 / 52, half up.
    summary = page["summary"]
    assert summary["families"] == 3
    assert summary["annual_total"].display == "$1,734.50"
    assert dict(summary["frequencies"]) == {
        "Weekly": 1,
        "Monthly": 1,
        "Quarterly": 0,
        "Annual": 0,
        "No frequency": 1,
    }
    # Positive pledges must name a share method, so only the zero pledge has none.
    assert summary["no_share"] == 1 and sum(dict(summary["shares"]).values()) == 2

    # The name sort orders by each Family's own surname, then the shown name.
    # These heads all have another surname, which leads the shown name
    # (#2320), so the shown names alone are not in alphabetical order.
    names = [row["family_name"] for row in page["rows"]]
    assert names == ["Of2, Head", "Example, Member", "Of6, Head"]
    by_name = [row["family_duid"] for row in page["rows"]]
    for sort, expected in (
        ("name", by_name),
        ("name_desc", by_name[::-1]),
        ("pledge", [6, 2, 1]),
        ("pledge_desc", [1, 2, 6]),
        ("oldest", [1, 2, 6]),
        ("newest", [6, 2, 1]),
        # The Family DUID column sorts both ways (#960).
        ("duid", [1, 2, 6]),
        ("duid_desc", [6, 2, 1]),
    ):
        found = [row["family_duid"] for row in report(harness, sort=sort)["rows"]]
        times = {key: row["submitted_at"].isoformat() for key, row in rows.items()}
        assert found == expected, (sort, times)
    for values, expected in (
        ({"amount": "zero"}, {6}),
        ({"amount": "nonzero"}, {1, 2}),
        ({"frequency": "weekly"}, {2}),
        ({"frequency": "none"}, {6}),
        ({"share": CHECK}, {1}),
        ({"share": "none"}, {6}),
        ({"pledge_min": "500", "pledge_max": "500.00"}, {2}),
        # Family 6 (Zeta) is shown under its head's surname, "Of6, Head";
        # search matches both that and the Family surname (#2320).
        ({"search": "oF6"}, {6}),
        ({"search": "zETa"}, {6}),
        ({"search": "6"}, {6}),
        # Dates are days in the browser's zone (#558), here the campaign's:
        # every response is on the opening day. Other zones and a DST day:
        # test_financial_local_days_postgresql.py.
        (
            {"first_start": "2054-10-01", "first_end": "2054-10-01", "zone": NY},
            {1, 2, 6},
        ),
        (
            {"latest_start": "2054-10-01", "latest_end": "2054-10-01", "zone": NY},
            {1, 2, 6},
        ),
        ({"first_start": "2054-10-02", "zone": NY}, set()),
        ({"latest_end": "2054-09-30", "zone": NY}, set()),
    ):
        filtered = report(harness, **values)
        assert {row["family_duid"] for row in filtered["rows"]} == expected, values
        # A filtered summary describes exactly the filtered Families.
        assert filtered["summary"]["families"] == filtered["total"] == len(expected)
    # Today's campaign Families (Families counted's current population,
    # #2324) and the two refinements of the historical one split them.
    statuses = [
        report(harness, scope="current")["total"],
        *(report(harness, active=value)["total"] for value in REFINEMENTS),
    ]
    assert sum(statuses) == 3

    # Real page boundaries: pages are disjoint, in order and together complete,
    # while every page carries the same summary of all three Families.
    pages = [report(harness, page=str(n), page_size=2) for n in (1, 2, 3)]
    assert [[row["family_duid"] for row in page["rows"]] for page in pages] == [
        by_name[:2],
        by_name[2:],
        [],
    ]
    for paged in pages:
        assert paged["total"] == 3 and paged["summary"] == summary
    # The second page's Family still receives its own source money.
    last = pages[1]["rows"][0]
    assert (
        last["source_pledge"].display
        == rows[last["family_duid"]]["source_pledge"].display
    )
    # Paging under a DUID sort is stable and complete too (#960).
    assert [
        row["family_duid"]
        for n in (1, 2)
        for row in report(harness, page=str(n), page_size=2, sort="duid_desc")["rows"]
    ] == [6, 2, 1]
    # A page past the end has no rows, but the same whole-result summary.
    beyond = report(harness, page="2")
    assert beyond["rows"] == [] and beyond["total"] == 3
    assert beyond["summary"] == summary
    # The complete, unpaged mode that a later capture depends on.
    neutral = {"filters": FinancialQuery().sql_filters(), "proof": None}
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "SELECT stewardship_financial_report_v2("
            "%s,%s::jsonb,'live',NULL,NULL,NULL)::text",
            [harness.campaign.pk, json.dumps(neutral)],
        )
        complete = json.loads(cursor.fetchone()[0])
    assert [row["family_duid"] for row in complete["rows"]] == by_name
    assert all(row["pledge_total"] is None for row in complete["rows"])

    # The Timeline links: one FamilyCampaign read per page, never one per
    # row, for a three-row page as for a one-row page. (The whole statement
    # count is not compared: an audit check that runs on some requests only
    # makes it vary.)
    from django.test.utils import CaptureQueriesContext

    route = reverse("admin:financial_report")
    browser, login = signed_in()
    assert login.status_code == 302

    def counted(values):
        """One page for the posted ``values``, its links and the SQL it ran."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            response, body = search(browser, route, values)
        assert response.status_code == 200
        links = body.count(b'<th scope="row" class="nowrap"><a href="')
        return links, [query["sql"] for query in queries.captured_queries]

    def link_reads(statements):
        """The statements that read the page's Family record ids."""
        return [
            sql
            for sql in statements
            if 'FROM "stewardship_family_campaign"' in sql and "family_duid" in sql
        ]

    every, all_rows = counted({"sort": "name"})
    one, one_row = counted({"search": "oF6"})
    assert (every, one) == (3, 1)
    assert len(link_reads(all_rows)) == len(link_reads(one_row)) == 1


def test_native_page_filters_privately_and_denies_leaders(
    response_service, google, monkeypatch, caplog
):
    """An Admin's real session filters by CSRF POST; a leader never reaches money."""
    harness = response_service
    financial_source(harness, modules=["financial"], options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
    reported = report(harness)
    name = reported["rows"][0]["family_name"].encode()
    # Named as in every Admin table: the surname, then the heads (#932).
    assert name.startswith(b"Example, ")
    years = reported["metadata"]["comparison_years"].encode()
    assert years
    # The surname alone ("Example") also appears in unrelated page text, so
    # match the Family's row header rather than the bare name. The name opens
    # the Family's Timeline by its opaque campaign record id (#1570).
    from parishkit.stewardship.campaigns.credential_models import FamilyCampaign

    family = FamilyCampaign.objects.get(
        campaign=harness.campaign, family_duid=reported["rows"][0]["family_duid"]
    )
    timeline = reverse("admin:timeline", args=[family.pk]).encode()
    name = (
        b'<th scope="row" class="nowrap"><a href="'
        + timeline
        + b'">'
        + name
        + b"</a></th>"
    )
    route = reverse("admin:financial_report")
    browser, login = signed_in()
    assert login.status_code == 302
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(browser, route)
        assert response.status_code == 200 and response["Cache-Control"] == "no-store"
        # Whole dollars on the page; a screen reader hears the cents (#1544).
        assert name in body and b'aria-hidden="true">$1,235</span>' in body
        assert b'<span class="visually-hidden">$1,234.50</span>' in body
        assert b'<span aria-hidden="true">$103</span>' in body
        assert b"</span>$1,200</span>" in body and b"</span>$100</span>" in body
        # The ParishSoft heading names the comparison period's years, and
        # its stacked Pledged and Contributed lines each have a toggletip
        # with the period's dates (#1544).
        assert b"ParishSoft (" + years + b')<span class="stack-line">' in body
        assert b'aria-controls="financial-source-pledged-tip"' in body
        assert b'aria-controls="financial-source-contributed-tip"' in body
        # Each tip's button is described by its line's word, never its note
        # or its whole heading: the shared toggletip says the note once, as
        # it opens (UI-R-005, #2728).
        assert b'aria-describedby="financial-source-pledged-tip"' not in body
        assert b'aria-describedby="financial-source-contributed-tip"' not in body
        for line, word in ((b"pledged", b"Pledged"), (b"contributed", b"Contributed")):
            label = b"financial-source-" + line + b"-label"
            assert b'<span id="' + label + b'">' + word + b"</span>" in body
            assert b'aria-describedby="' + label + b'"' in body
        # The page's shorter columns in order (#1544): Family leads, then
        # Family DUID; one ParishSoft heading names its stacked Pledged and
        # Contributed lines. First response and Entered by Staff are left to
        # the downloads.
        head = body[body.index(b"Current live pledges by Family</caption>") :]
        head = head[: head.index(b"</thead>")]
        shown = [
            "Family",
            "Family DUID",
            "Annual pledge",
            "Installment",
            "Share methods",
            "ParishSoft",
            "Pledged",
            "Contributed",
            "Submitted",
        ]
        assert head.count(b"<tr>") == 1 and head.count(b'scope="col"') == 7
        assert b"First response" not in head and b"Entered by Staff" not in head
        places = [head.index(b">" + heading.encode()) for heading in shown]
        assert places == sorted(places)
        assert b">Version<" not in body
        assert b'datetime=""' not in body and b"?search=" not in body
        # Identifying filters are private POST state, never a URL.
        assert get(browser, route + "?search=Private")[0].status_code == 400
        assert browser.post(route, {"amount": "zero"}).status_code == 403  # No CSRF.
        response, body = search(browser, route, {"amount": "zero"})
        assert response.status_code == 200 and name not in body
        assert b"No matching pledges." in body and b"$1,234.50" not in body
        _, body = search(browser, route, {"pledge_min": "1234.50", "share": CHECK})
        assert name in body and b'value="1234.50"' in body
        # The answer names its view's own address with only the closed
        # choices (#1586): the pledge range stays private.
        address = f"{route}?share={CHECK}".encode()
        assert b'<a href="' + address + b'" data-page-address hidden>' in body
        # A reload asks for that address by GET, which draws the same view.
        response, body = get(browser, f"{route}?share={CHECK}&sort=pledge&size=25")
        assert response.status_code == 200 and name in body
        assert f'<option value="{CHECK}" selected>'.encode() in body
        # The size goes on with the filters, though every row fits one page and
        # so no size menu is drawn (#3147).
        assert b'<input type="hidden" name="size" value="25">' in body
        assert b'aria-sort="ascending"' in body
        response, body = get(browser, f"{route}?amount=zero")
        assert response.status_code == 200 and name not in body
        assert b"No matching pledges." in body
        # Only those closed values: a private field, a page, a value outside
        # its set or a repeated one is refused.
        for query in (
            "amount=zero&pledge_min=1",
            "page=2",
            "amount=some",
            "size=250",
            "amount=zero&amount=any",
        ):
            assert get(browser, f"{route}?{query}")[0].status_code == 400
        # A POST's filters never mix with an address's: a query string on
        # a CSRF POST is refused.
        assert search(browser, f"{route}?amount=zero", {})[0].status_code == 400
        for invalid in ({"sort": "random"}, {"extra": "x"}):
            seen = len(refusals())
            response, body = search(browser, route, invalid)
            assert response.status_code == 400
            # The error page is not streamed: its one entry, at once.
            assert len(refusals()) == seen + 1
            # A refusal no field can show gets an explanation and a way
            # back, never an echo.
            assert b"without commas" in body and route.encode() in body
            assert b"random" not in body and response["Cache-Control"] == "no-store"
        # A rule the reader can fix at a field draws the page again (#1332):
        # 400, the values sent in the filters, the error at the field and in
        # the summary, and the results for no filters.
        seen = len(refusals())
        response, body = search(
            browser, route, {"pledge_min": "1,234", "sort": "pledge_desc"}
        )
        assert response.status_code == 400 and response["Cache-Control"] == "no-store"
        # The streamed page leaves its durable entry once it closes (#1484).
        (entry,) = refusals()[seen:]
        assert entry.context["route"] == "admin:financial_report"
        assert (entry.context["status"], entry.context["codes"]) == (400, ["invalid"])
        assert b'value="1,234" aria-invalid="true"' in body
        assert b'aria-describedby="pledge-range_error"' in body
        assert (
            b'<ul class="errorlist" id="pledge-range_error"><li>Enter At least' in body
        )
        assert b'<a href="#pledge-min">Enter At least' in body
        assert name in body and b'aria-sort="descending"' in body
        assert b"data-filter-panel open" in body
        # Neither the export nor the table's controls carry the refused value
        # (the Family's own $1,234.50 pledge is in the unfiltered results).
        assert body.count(b'value="1,234"') == 1 and b"$1,234.50" in body
        response, body = search(
            browser, route, {"latest_start": "2026-09-02", "latest_end": "2026-09-01"}
        )
        assert response.status_code == 400
        assert b'<ul class="errorlist" id="latest-response-dates_error">' in body
        # A hostile value sent back into its field stays text.
        response, body = search(browser, route, {"first_end": '"><script>x'})
        assert response.status_code == 400 and b"<script>x" not in body
        assert b'value="&quot;&gt;&lt;script&gt;x" aria-invalid="true"' in body
        # A stale Next click past the end shows the last page (#203).
        _, body = search(browser, route, {"page": "9"})
        assert name in body and b"No matching pledges." not in body
        assert b"Showing 1\xe2\x80\x931 of 1" in body
        # Headings sort through the selection's closed vocabulary, as POST
        # forms carrying the private filters; unknown tokens and sizes the
        # selection does not accept are refused.
        _, body = search(browser, route, {"search": "Private", "sort": "pledge_desc"})
        assert b'aria-sort="descending"' in body and b'value="pledge"' in body
        assert b'value="Private"' in body and b"search=" not in body
        response, body = search(browser, route, {"sort": "pledge", "size": "100"})
        # One row fits one page, so no size menu is drawn (#3147); the size
        # chosen is still carried by the filters.
        assert response.status_code == 200
        assert b'<input type="hidden" name="size" value="100">' in body
        # The Family DUID heading sorts too (#960).
        response, body = search(browser, route, {"sort": "duid_desc"})
        assert response.status_code == 200 and name in body
        assert b'aria-sort="descending"' in body and b'value="duid"' in body
        for invalid in ({"sort": "annual_pledge"}, {"size": "250"}, {"size": "all"}):
            assert search(browser, route, invalid)[0].status_code == 400
        # The campaign reports page offers the entry only with the module enabled.
        _, body = get(browser, reverse("admin:response_dashboard"))
        assert route.encode() in body

    # Two different routes to the same recovery page. The shared guard answers
    # unavailable inputs itself and the view substitutes its page; a ValueError
    # while shaping data reaches the view's own handler and must not be blamed on
    # the requester's filters. Patches are scoped so the Google fixture's own
    # patch survives for the leader below.
    for failure in (ReadUnavailable("Inputs are unavailable."), ValueError(name)):

        def fail(*args, error=failure, **kwargs):
            """Stand in for the read model failing after admission."""
            raise error

        with (
            monkeypatch.context() as patch,
            caplog.at_level(logging.ERROR, logger="parishkit.stewardship"),
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
        ):
            patch.setattr(financial_views, "financial_page", fail)
            response, body = get(browser, route)
            assert response.status_code == 503 and response["Retry-After"] == "5"
            assert b"temporarily unavailable" in body and route.encode() in body
            assert name not in body and response["Cache-Control"] == "no-store"
    # A value the read model could not shape is a persistent defect: recorded as
    # an operational failure once, naming nothing; the transient route is not.
    failures = [
        record
        for record in caplog.records
        if record.getMessage() == "report_shaping_failed"
    ]
    assert len(failures) == 1 and failures[0].levelno == logging.ERROR
    assert name.decode() not in str(vars(failures[0]))
    # The fixture's Choir Chairperson leads nothing: this campaign does not
    # ask about Ministries (#922), so the Chairperson cannot even sign in.
    google[0].update(email="valid@example.org", sub="chairperson-subject")
    assert signed_in()[1].status_code == 403
    contexts = list(
        AuditContext.objects.filter(
            event__event_type="financial_report_viewed"
        ).values_list("context", flat=True)
    )
    # A page drawn again for refused filters ends denied (#1332).
    assert {"succeeded", "started", "failed", "denied"} <= {
        context["outcome"] for context in contexts
    }
    assert name.decode() not in str(contexts) and "1234" not in str(contexts)


def test_name_search_and_sort_use_the_shown_family_name(response_service):
    """Search and the name sort see "Surname, heads", as the page names a Family.

    Two Families share the surname Zeta; the one whose heads read first sorts
    first in either direction of the name sort, whatever its DUID, and a
    head's first name finds its Family (#960).
    """
    harness = response_service
    financial_source(
        harness,
        options=map(asdict, OPTIONS),
        extra_families={
            6: dict(familyDUID=6, registeredOrganizationID=5, lastName="Zeta"),
            7: dict(familyDUID=7, registeredOrganizationID=5, lastName="Zeta"),
        },
        extra_members={
            22: head(22, 6) | dict(firstName="Yolanda", lastName="Zeta"),
            23: head(23, 7) | dict(firstName="Abe", lastName="Zeta"),
        },
    )
    harness = activate_response_service(harness)
    with web_login():
        for duid in (6, 7):
            family = family_session(harness, duid)
            pledge(family, load_form(family), shares={CHECK: ""})
    zetas = [
        row["family_duid"]
        for row in report(harness)["rows"]
        if row["family_name"].startswith("Zeta")
    ]
    assert zetas == [7, 6]
    descending = report(harness, sort="name_desc")["rows"]
    assert [
        row["family_duid"] for row in descending if row["family_duid"] in {6, 7}
    ] == [
        6,
        7,
    ]
    assert {row["family_duid"] for row in report(harness, search="yolan")["rows"]} == {
        6
    }
    assert {
        row["family_duid"] for row in report(harness, search="zeta, abe")["rows"]
    } == {7}


def _rewrite_payload(kind, snapshot, key, changes):
    """Merge ``changes`` into one snapshot payload, as only a superuser could.

    The source pipeline never stores some shapes the selection must still
    name as Python does (a head the snapshot lacks, a blank first name,
    untrimmed Unicode whitespace), so they are written in place.
    """
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE stewardship_source_{kind} p "
            "SET canonical=(p.canonical::jsonb || %s::jsonb)::text "
            f"FROM stewardship_snapshot_{kind} m "
            "WHERE m.payload_id=p.id AND m.snapshot_id=%s AND m.source_key=%s",
            [json.dumps(changes), snapshot, str(key)],
        )
        assert cursor.rowcount == 1, (kind, key)


def test_sql_shown_name_matches_snapshot_family_names(response_service):
    """The selection's shown name is snapshot_family_names' name, edge cases too.

    Search by the whole name Python builds finds exactly that Family, so the
    SQL string equals it, for: three heads; a head of another surname under
    a blank lastName whose stand-in (the mailing name) is that head's
    surname, so the heads' own surnames lead in head order (#2320); a blank
    first name; an inactive head; a head missing from the snapshot; and
    names padded with a no-break space, tab or ideographic space, which
    Python's str.strip() removes and plain btrim does not. The returned
    family_name keeps its own trim (#960).
    """
    harness = response_service
    family = dict(registeredOrganizationID=5)
    named = {
        30: (6, "Ann", "Alpha"),
        31: (6, "Bea", "Alpha"),
        32: (6, "Cy", "Alpha"),
        33: (7, "Dan", "Bravo"),
        34: (7, "Eve", "Smith"),
        35: (7, "Fay", "Bravo"),
        36: (7, "Gus", "Bravo"),
        37: (8, "Jo", "Charlie"),
    }
    financial_source(
        harness,
        options=map(asdict, OPTIONS),
        extra_families={
            duid: family | dict(familyDUID=duid, lastName=last)
            for duid, last in ((6, "Alpha"), (7, "Bravo"), (8, "Charlie"))
        },
        extra_members={
            member: head(member, duid) | dict(firstName=first, lastName=last)
            for member, (duid, first, last) in named.items()
        },
    )
    harness = activate_response_service(harness)
    with web_login():
        for duid in (6, 7, 8):
            session = family_session(harness, duid)
            pledge(session, load_form(session), shares={CHECK: ""})
    snapshot = SourceCurrent.objects.get().snapshot_id
    # Family 7: head 35 has a blank first name, 36 is inactive and 99999 is
    # not in the snapshot at all.
    _rewrite_payload("member", snapshot, 35, {"firstName": " "})
    _rewrite_payload("member", snapshot, 36, {"active": False})
    _rewrite_payload(
        "family",
        snapshot,
        7,
        {
            "active_head_duids": [33, 34, 35, 36, 99999],
            "lastName": "",
            "mailingName": "Smith",
        },
    )
    # Family 8: Unicode whitespace around the surname and the head's names.
    _rewrite_payload("family", snapshot, 8, {"lastName": "\u00a0Charlie\t"})
    _rewrite_payload(
        "member",
        snapshot,
        37,
        {"firstName": "\tJo\u00a0", "lastName": "Charlie\u3000"},
    )
    shown = snapshot_family_names(snapshot, {6, 7, 8})
    assert shown == {
        6: "Alpha, Ann, Bea and Cy",
        7: "Bravo / Smith, Dan / Eve",
        8: "Charlie, Jo",
    }
    for duid, name in shown.items():
        for text in (name, name.upper()):
            found = report(harness, search=text)["rows"]
            assert [row["family_duid"] for row in found] == [duid], text
    # The page names its rows with snapshot_names (name_rows), so the row
    # shows the same name the selection searched and sorted by.
    rows = {row["family_duid"]: row for row in report(harness)["rows"]}
    assert rows[8]["family_name"] == "Charlie, Jo"
    # The name sort follows the trimmed surname, not the padded text, and
    # Family 7's stand-in surname, "Smith".
    ordered = [
        row["family_duid"]
        for row in report(harness, sort="name")["rows"]
        if row["family_duid"] in shown
    ]
    assert ordered == [6, 8, 7]


def test_a_family_no_longer_in_parishsoft_has_no_name(response_service):
    """The shared words, not "Unavailable Family" (#1216).

    A Family the data no longer has gets no name (the page shows the badge
    alone) and sorts after the names; one with a blank name reads "Name not
    recorded in ParishSoft"; an inactive one keeps its name and its flag.
    """
    harness = response_service
    family = dict(registeredOrganizationID=5)
    financial_source(
        harness,
        options=map(asdict, OPTIONS),
        extra_families={
            duid: family | dict(familyDUID=duid, lastName=last)
            for duid, last in ((6, "Alpha"), (7, "Bravo"), (8, "Charlie"))
        },
        extra_members={
            30 + duid: head(30 + duid, duid) | dict(firstName="Ann", lastName=last)
            for duid, last in ((6, "Alpha"), (7, "Bravo"), (8, "Charlie"))
        },
    )
    harness = activate_response_service(harness)
    with web_login():
        for duid in (6, 7, 8):
            session = family_session(harness, duid)
            pledge(session, load_form(session), shares={CHECK: ""})
    snapshot = SourceCurrent.objects.get().snapshot_id
    blank = {"lastName": "", "mailingName": "", "firstName": ""}
    _rewrite_payload("family", snapshot, 6, blank)
    # Its head has no surname either: a head's own surname would lead the
    # shown name instead, since it is not the Family's (#2320).
    _rewrite_payload("member", snapshot, 36, {"lastName": ""})
    # Inactive, so no longer one of the campaign's Families: the flag reads
    # its eligibility, as the dashboard does (#2335).
    _rewrite_payload(
        "family",
        snapshot,
        8,
        {"active": False, "portal_eligible": False, "email_eligible": False},
    )
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM stewardship_snapshot_family "
            "WHERE snapshot_id=%s AND source_key='7'",
            [snapshot],
        )
    rows = {row["family_duid"]: row for row in report(harness)["rows"]}
    assert rows[6]["family_name"].startswith(NAME_NOT_RECORDED)
    assert rows[7]["family_name"] is None and rows[7]["active"] is None
    assert rows[8]["family_name"].startswith("Charlie") and rows[8]["active"] is False
    ordered = [
        row["family_duid"]
        for row in report(harness, sort="name")["rows"]
        if row["family_duid"] in rows
    ]
    assert ordered[-1] == 7
    # The DUID still finds the nameless Family.
    found = report(harness, search="7")["rows"]
    assert 7 in {row["family_duid"] for row in found}


def test_cannot_contribute_is_reported_and_filterable(response_service):
    """ "Cannot contribute financially" reads as such, never as a missing answer."""
    harness = response_service
    financial_source(harness, modules=["financial"], options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        pledge(
            harness,
            load_form(harness),
            annual_pledge="",
            frequency="",
            shares={},
            cannot_give=True,
        )
    page = report(harness)
    row = page["rows"][0]
    assert row["cannot_give"] is True and row["annual"].display == "$0.00"
    assert row["frequency_label"] == "Cannot contribute"
    assert page["summary"]["cannot_give"] == 1
    assert report(harness, amount="cannot_give")["total"] == 1
    assert report(harness, amount="nonzero")["total"] == 0
    # "Zero" and "No frequency" mean a Family that pledged nothing.
    assert report(harness, amount="zero")["total"] == 0
    assert report(harness, frequency="none")["total"] == 0
    assert dict(page["summary"]["frequencies"])["No frequency"] == 0
