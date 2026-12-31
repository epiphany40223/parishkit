"""Real-role source/campaign directory, exact-code lookup and postal complement."""

import json
import re
import socket
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from django.db import connection, transaction
from django.http import QueryDict
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.accounts import sessions
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.campaigns.runtime_models import CampaignWorkGate
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.directories import DirectoryQuery, directory_page
from parishkit.stewardship.reports.statistics import calculate_statistics
from parishkit.stewardship.reports.statistics_selection import capture_statistics
from parishkit.stewardship.web.dates import format_instant

from ..policy_factory import address
from .auth_builders import signed_in
from .campaign_builders import change
from .plan_work import analyze_all
from .response_builders import response_source
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_information_followup_postgresql import search
from .test_recipient_suppressions_postgresql import refused, remember
from .test_report_workspace_postgresql import read
from .test_weekly_observation_postgresql import respond

pytestmark = pytest.mark.django_db(transaction=True)


def page(harness, *, postal=False, **filters):
    """The actual WEB role reads the query inside the same transaction contract."""
    parameters = QueryDict(mutable=True)
    parameters.update(filters)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        return directory_page(
            harness.campaign.pk,
            DirectoryQuery.parse(parameters),
            postal=postal,
            general=harness.rings.general,
            mac=harness.rings.mac,
        )


def test_native_directory_code_filters_contacts_and_response(
    live_response_service, google
):
    """Full source names/contact details, exact code and response are not guesses."""
    harness = live_response_service
    result = page(harness)
    assert result["total"] == result["active_total"] == 1
    item = result["rows"][0]
    assert item["family_name"] == "Example"
    assert item["code"] == harness.code
    assert item["address"]["primaryAddress1"] == "1 Example Street"
    assert item["phones"][0]["value"] == "202-555-0123"
    assert (
        item["email_deliverable"] and item["email_eligible"] and not item["responded"]
    )
    # Mailing columns ('postal') list only the Families postal invitations
    # are for (#951): the one Family, reachable by email, is not listed,
    # whatever reach was asked for.
    mailing = page(harness, postal=True)
    assert mailing["total"] == 0 and mailing["postal_total"] == 0
    assert mailing["active_total"] == 1
    for reach in ("any", "email", "mail", "neither"):
        assert page(harness, postal=True, reach=reach)["total"] == 0
    for filters in (
        {"search": "EXAMP"},
        {"search": "1"},
        {"search": "example street"},
        {"phone": "yes"},
        {"exact_code": harness.code.lower()},
    ):
        assert page(harness, **filters)["total"] == 1
    for filters in (
        {"exact_code": "ZZZZZZZZ"},
        {"response": "submitted"},
        {"phone": "no"},
        {"search": "Empty"},
        {"page": "2"},
    ):
        assert page(harness, **filters)["rows"] == []
    respond(harness, "Do not show this private text in the directory")
    # The Responded column is any current live response. The Response filter
    # counts the funnel at the request's real instant, and this fixture's
    # campaign clock dates submissions in its 2054 campaign (#421), after
    # that instant, so the funnel does not count this one yet; the Response
    # filters are tested on real-clock data in
    # test_directory_responses_postgresql.
    assert page(harness)["rows"][0]["responded"]
    assert page(harness, response="submitted")["total"] == 0
    browser, _ = signed_in()
    route = reverse("admin:family_directory")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, route)
        assert response.status_code == 200 and harness.code.encode() in body
        assert (
            b">Example, Member</span></a>" in body
            and b"Do not show this private" not in body
        )
        # The name opens the Family's timeline by its campaign record id.
        assert re.search(
            (
                rf'<th scope="row"><a href="{route}[0-9a-f-]{{36}}/">'
                r'<span translate="no">Example, Member</span></a>'
            ).encode(),
            body,
        )
        # Simplified columns: DUID on its own, Yes/No values, no retired rows.
        for text in (
            b"Family DUID",
            b"Campaign email deliverable",
            b'<td class="numeric">1</td>',
            b"<td>Yes</td>",
        ):
            assert text in body
        for text in (
            b"Separate home and mailing addresses",
            b"Eligible email:",
            b"<td>Not yet responded</td>",
            b"Can&#x27;t be reached by email or mail",
        ):
            assert text not in body
        assert b'class="family-code"' in body
        assert response["Cache-Control"] == "no-store"
        assert f'href="{route}"'.encode() in body
        # One page covers both uses: mailing columns are a checkbox, off by
        # default, and the page no longer links a separate postal page.
        assert b'name="mailing" value="yes"' in body
        assert b'name="mailing" value="yes" checked' not in body
        assert b"/postal/" not in body and b"Mailing address" not in body
        assert browser.post(route, {"exact_code": harness.code}).status_code == 403
        response, body = search(browser, route, {"exact_code": harness.code.lower()})
        assert response.status_code == 200 and harness.code.encode() in body
        response, body = read(browser, route + "?exact_code=" + harness.code)
        assert response.status_code == 400 and harness.code.encode() not in body
        # Shared table (#203): sortable headings and the navigator are POST
        # forms carrying the private filters, and only the installed
        # selection's sort tokens and page size are accepted.
        response, body = search(
            browser, route, {"exact_code": harness.code, "sort": "duid", "size": "50"}
        )
        assert response.status_code == 200 and b"Showing 1\xe2\x80\x931 of 1" in body
        assert b'aria-sort="ascending"' in body and b'value="name"' in body
        assert f'value="{harness.code}"'.encode() in body
        assert b'href="?' not in body and b"exact_code=" not in body
        for invalid in ({"sort": "family_duid"}, {"size": "25"}, {"size": "all"}):
            assert search(browser, route, invalid)[0].status_code == 400
        # The mailing columns and reach choice (#363) ride along on every
        # heading and navigator form (two of each) plus the export form.
        response, body = search(browser, route, {"mailing": "yes", "reach": "mail"})
        assert response.status_code == 200
        for field in (b'name="mailing" value="yes"', b'name="reach" value="mail"'):
            assert body.count(b'<input type="hidden" ' + field) >= 5
        statistics = calculate_statistics(capture_statistics(harness.campaign.pk))
    assert result["active_total"] == statistics.active.families
    assert result["postal_total"] == statistics.active.no_deliverable_email
    contexts = list(
        AuditContext.objects.filter(
            event__event_type="family_directory_viewed"
        ).values_list("context", flat=True)
    )
    assert contexts and harness.code not in json.dumps(contexts)
    assert "Example" not in json.dumps(contexts)
    assert any(context["exact_code_used"] for context in contexts)
    assert {context["directory_sort"] for context in contexts} == {"name", "duid"}
    # The reach filter is audited too (#388 L1); with mailing columns the
    # page is the postal outreach view, audited under its own event.
    assert {context["directory_reach"] for context in contexts} == {"any"}
    postal = AuditContext.objects.filter(
        event__event_type="postal_outreach_viewed"
    ).values_list("context", flat=True)
    assert {context["directory_reach"] for context in postal} == {"mail"}
    assert any(
        context["matching_count"] == context["count"] == 1 for context in contexts
    )
    with connection.cursor() as cursor:
        for key in (
            "directory_reason",
            "directory_phone",
            "directory_response",
            "directory_sort",
            "directory_reach",
            "search_used",
            "exact_code_used",
        ):
            cursor.execute(
                "SELECT stewardship_safe_context_v1('action',%s::jsonb)",
                [json.dumps({key: "private@example.org"})],
            )
            assert cursor.fetchone()[0] is False


def test_mailing_columns_merge_postal_outreach_into_the_directory(
    live_response_service, google
):
    """One page serves both uses (#202); the old postal page is retired (#758)."""
    harness = live_response_service
    browser, _ = signed_in()
    route = reverse("admin:family_directory")
    legacy = f"/admin/reports/{harness.campaign.pk}/postal/"
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        # The old postal page is Admin-only and keeps no redirect (#864).
        assert browser.get(legacy).status_code == 404

        # Mailing columns list only the Families postal invitations are for
        # (#951): reach is always "By postal mail only", so the one Family,
        # reachable by email, is not listed, whatever reach was asked for.
        # The select shows that reach, locked, but the page keeps the reach
        # the reader chose (sent in its hidden field and the export's query),
        # so turning the mailing columns off brings it back. That hidden
        # field is marked data-filter, so Clear filters drops it with the
        # other filters (#1651).
        def mailing(**values):
            """The page with mailing columns on and these filters."""
            return search(browser, route, {"mailing": "yes"} | values)

        # The empty row says why (#1828): with mailing columns and no other
        # filter (the overridden reach is not one), no Family needs a postal
        # invitation; with another filter, Clear filters is the next step.
        postal = b"No campaign Family needs a postal invitation:"
        filtered = b"No Families match these filters. Select Clear filters"
        for own, empty, (response, body) in (
            ("any", postal, read(browser, route + "?mailing=yes")),
            ("email", postal, mailing(reach="email")),
            ("neither", postal, mailing(reach="neither")),
            ("any", filtered, mailing(reason="deliverable")),
            ("mail", postal, mailing(reach="mail")),
        ):
            assert response.status_code == 200 and empty in body
            assert (filtered if empty == postal else postal) not in body
            assert harness.code.encode() not in body
            assert b'<option value="mail" selected>' in body
            assert b'aria-describedby="directory-reach-tip" disabled>' in body
            assert (
                f'<input type="hidden" name="reach" value="{own}" '
                'data-locked-own="directory-reach" data-filter>'
            ).encode() in body
            assert f'<input type="hidden" name="reach" value="{own}">'.encode() in body
            assert b'<input type="hidden" name="mailing" value="yes">' in body
            # No help line under either field: the explanation is in the
            # toggletips and the help topic (pk-local batch 5; #3196).
            assert b"lock-reason" not in body and b"directory-mailing-help" not in body
            assert b"Set by Include mailing columns." not in body
        # Without mailing columns a filter that matches no Family names
        # Clear filters too, whether or not the response columns are on.
        for values in (
            {"search": "No such Family"},
            {"reason": "no_head", "responses": "yes"},
        ):
            response, body = search(browser, route, values)
            # A search that finds nothing also says what else to try (#4045).
            tries = b"No Families match these filters. Check the spelling, or" in body
            assert response.status_code == 200 and tries is ("search" in values)
            assert tries or filtered in body
            assert b"Select Clear filters to list every campaign Family." in body
            assert b"No campaign Families in the ParishSoft data yet." not in body
        # Without mailing columns the same filter finds the Family, without
        # the mailing columns.
        response, body = search(browser, route, {"reach": "email"})
        assert response.status_code == 200 and harness.code.encode() in body
        # The street under the name, beside the code (#4378).
        assert b'<span translate="no">1 Example Street</span></span></th>' in body
        assert b'<option value="email" selected>' in body
        assert b'data-locked-own="directory-reach" data-filter disabled>' in body
        assert b'aria-describedby="directory-reach-tip">' in body
        assert (
            b"Addressee" not in body
            and b'<td class="nowrap">1 Example Street<br>' not in body
        )
        # The page is named for who it lists (#870), and the population
        # summary and code-privacy lines above the filters are gone.
        assert b"<h1>Campaign Family directory</h1>" in body
        assert b"those without deliverable email:" not in body
        assert b"Family codes are private:" not in body
        moved = browser.post(
            legacy,
            {"reach": "any"},
            HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
        )
        assert moved.status_code == 404
        for values in ({"mailing": "maybe"}, {"mailing": ["yes", "no"]}):
            response, body = search(browser, route, values)
            assert response.status_code == 400
        assert read(browser, route + "?mailing=yes&search=x")[0].status_code == 400
    events = list(
        AuditContext.objects.filter(
            event__event_type="postal_outreach_viewed"
        ).values_list("context", flat=True)
    )
    # Mailing-column views keep the postal-outreach audit event.
    assert len(events) >= 3 and all("mailing" not in item for item in events)
    # The audit records the reach the page applied, not the one asked for.
    assert {item["directory_reach"] for item in events} == {"mail"}


def test_postal_reasons_and_exact_statistics_complement(live_response_service):
    """Changed source and actual refusal evidence share the card's population."""
    harness = live_response_service
    for reason in ("no_head", "no_address", "invalid_address", "deliverable"):
        data = response_source()
        if reason == "no_head":
            data.members[3]["memberType"] = "Other"
        elif reason == "no_address":
            data.members[3]["emailAddress"] = ""
        elif reason == "invalid_address":
            data.members[3]["emailAddress"] = "not-an-address"
        snapshot, claim = prepare(data)
        promote(snapshot, claim, harness.campaign, harness.rings)
        report = page(harness)
        assert report["rows"][0]["reason"] == reason
        assert report["rows"][0]["code"] == harness.code
        postal = page(harness, postal=True)
        stats = calculate_statistics(capture_statistics(harness.campaign.pk))
        assert postal["postal_total"] == stats.active.no_deliverable_email
        # Only a Family without deliverable head email gets postal mail (#951).
        assert postal["total"] == (0 if reason == "deliverable" else 1)
        assert report["active_total"] == stats.active.families == 1
        assert page(harness, reason=reason)["total"] == 1
    # No synthetic denial flags: write immutable provider refusal evidence using
    # the existing TaskRun/outbox test owner, then query without a source refresh.
    remember(refused(harness))
    postal = page(harness, postal=True)
    stats = calculate_statistics(capture_statistics(harness.campaign.pk))
    assert postal["postal_total"] == stats.active.no_deliverable_email == 1
    assert postal["total"] == 1
    assert postal["rows"][0]["reason"] == "provider_refused"
    assert postal["rows"][0]["email_eligible"]
    assert not postal["rows"][0]["email_deliverable"]


def test_directory_pages_are_bounded_and_exclude_nonparishioners(response_service):
    """Real promoted population yields stable pages rather than browser filtering."""
    harness = response_service
    data = response_source()
    for duid in range(10, 61):
        data.families[duid] = data.families[1] | {
            "familyDUID": duid,
            "familyID": duid + 100,
            "firstName": "Repeated",
            "lastName": "Family",
        }
        data.members[1000 + duid] = data.members[3] | {
            "memberDUID": 1000 + duid,
            "familyDUID": duid,
            "memberType": "Other",
            "emailAddress": "",
        }
    data.families[90] = data.families[1] | {
        "familyDUID": 90,
        "familyID": 190,
        "registeredOrganizationID": 999,
    }
    data.members[1090] = data.members[3] | {"memberDUID": 1090, "familyDUID": 90}
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    first, second = page(harness, sort="duid"), page(harness, sort="duid", page="2")
    assert first["total"] == second["total"] == 52
    assert len(first["rows"]) == 50 and len(second["rows"]) == 2
    assert [row["family_duid"] for row in first["rows"] + second["rows"]] == [
        1,
        *range(10, 61),
    ]
    # Family 1 has deliverable email, and Family 90 is registered elsewhere,
    # so neither gets postal mail (#951).
    assert page(harness, postal=True)["total"] == 51
    postal = page(harness, postal=True, reach="email")
    assert postal["total"] == 51 and len(postal["rows"]) == 50
    assert all(row["reason"] == "no_head" and row["code"] for row in postal["rows"])
    assert page(harness, search="Repeated")["total"] == 51
    # This tests our bounded contact projection, not PostgreSQL's aggregate
    # correctness: inspect actual work for this same 52-Family source/50-row page.
    analyze_all()
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        connection.cursor() as cursor,
    ):
        # Explain the installed selection body itself: PL/pgSQL's outer call
        # hides its inner plan. Do not maintain a second copy of the query.
        cursor.execute(
            "SELECT prosrc FROM pg_proc WHERE "
            "oid='stewardship_directory_report_v2(uuid,jsonb,integer)'::regprocedure"
        )
        statement = (
            cursor.fetchone()[0]
            .split("-- BEGIN DIRECTORY SELECTION")[1]
            .split("-- END DIRECTORY SELECTION")[0]
        )
        # The PL/pgSQL variables become parameters, in this order: the
        # funnel's arguments and the metadata before their single names.
        for expression, parameter in (
            ("INTO answer", ""),
            ("report_mode,epoch_uuid,counted", "'production',NULL::uuid,now()"),
            ("'report_mode',report_mode", "'report_mode','production'"),
            ("THEN counted END", "THEN now() END"),
            ("funnel_needed", "%(funnel)s"),
            ("campaign_uuid", "%(campaign)s"),
            ("SELECT f AS f", "SELECT %(filters)s::jsonb AS f"),
            ("page_number", "%(page)s"),
            ("(parameters->>'exact')::boolean", "%(exact)s"),
            ("(parameters->>'family_id')::uuid", "%(family)s::uuid"),
        ):
            assert expression in statement, expression
            statement = statement.replace(expression, parameter)
        plans = {}
        # Without a response filter, column or order the funnel never runs;
        # with a response order it runs once, for the whole selection (#933).
        for funnel, sort in ((False, "name"), (True, "invited")):
            filters = DirectoryQuery(sort=sort).form_values()
            # The selection's filters: no code, no column choice.
            del filters["exact_code"], filters["responses"]
            cursor.execute(
                "EXPLAIN (ANALYZE, VERBOSE, FORMAT JSON) " + statement,
                {
                    "campaign": harness.campaign.pk,
                    "filters": json.dumps(filters),
                    "exact": False,
                    "family": None,
                    "page": 1,
                    "funnel": funnel,
                },
            )
            plans[funnel] = cursor.fetchone()[0][0]["Plan"]
    for funnel, plan in plans.items():
        nodes, phone_loops, head_groups, funnel_loops = [plan], [], [], []
        while nodes:
            node = nodes.pop()
            nodes.extend(node.get("Plans", []))
            outputs = node.get("Output", [])
            if node["Node Type"] == "Function Scan" and (
                node.get("Function Name") == "stewardship_family_response_v1"
            ):
                funnel_loops.append(node["Actual Loops"])
            if node["Node Type"] != "Aggregate":
                continue
            if any("jsonb_build_object('owner'" in output for output in outputs):
                phone_loops.append(node["Actual Loops"])
            elif any("jsonb_build_object('duid'" in output for output in outputs):
                head_groups.append(node)
        # Phones are gathered per shown row; heads in one grouped pass over
        # the page's Families only (page_heads), never the whole directory.
        assert phone_loops == [50]
        assert len(head_groups) == 1 and head_groups[0]["Actual Loops"] == 1
        assert head_groups[0]["Actual Rows"] <= 50
        # Unneeded, the funnel is planned away or never executed.
        assert funnel_loops == [1] if funnel else not any(funnel_loops)


def designated(monkeypatch):
    """Give every current Staff principal the Family pledges designation.

    These cases keep legacy sign-in rules, which cannot carry the
    designation (#3018); the directory's code checks read it from the
    principal each request reloads, so a role change still takes it away.
    """
    real = sessions.current_principal

    def principal(*args, **kwargs):
        """The real current principal, designated while it is Staff."""
        found = real(*args, **kwargs)
        if found is None or "staff" not in found.roles:
            return found
        return replace(found, pledges=True)

    monkeypatch.setattr(sessions, "current_principal", principal)


def test_staff_directories_survive_limiter_outage_but_not_revocation(
    live_response_service,
    google,
    monkeypatch,
    request,
):
    """The shared read gate and live role checks remain mandatory with Valkey down."""
    harness = live_response_service
    # The Exact Family code search below needs Family codes (#3018).
    designated(monkeypatch)
    store = harness.service.store
    rule = address("reader@example.org", roles=("staff", "ministry_leader"))
    change(
        store,
        store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **rule}],
    )
    google[0]["email"] = "reader@example.org"
    browser, signed = signed_in()
    assert signed.status_code == 302

    def unavailable(*args, **kwargs):
        """A directory must never ask the public guessing limiter for admission."""
        raise AssertionError("Directory unexpectedly used the public limiter")

    limiter = harness.service.limiter
    for name in ("window_script", "bucket_script", "aggregate_script"):
        monkeypatch.setattr(limiter, name, unavailable)
    monkeypatch.setattr(limiter.client, "execute_command", unavailable)
    # Restore the outage before the provider fixture scans its own disposable
    # namespace during teardown; report assertions still run fully offline.
    request.addfinalizer(monkeypatch.undo)
    # The directory without and with its mailing columns (once postal outreach).
    route = reverse("admin:family_directory")
    routes = [route, route + "?mailing=yes"]
    find = reverse("admin:find_family")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for route in routes:
            assert read(browser, route)[0].status_code == 200
        response, body = search(browser, routes[0], {"exact_code": harness.code})
        assert response.status_code == 200 and harness.code.encode() in body
        # Staff get the header's Find a Family box and its results (#561).
        assert f'action="{find}"'.encode() in read(browser, "/admin/")[1]
        response, body = search(browser, find, {"search": "examp"})
        assert response.status_code == 200 and b"1 Family found" in body
    # Future purge owner's sentinel only, in a disposable test DB. Preparation
    # must preserve these read-only views without granting campaign mutation.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE stewardship_campaign_work_gate DISABLE TRIGGER USER"
        )
        CampaignWorkGate.objects.create(
            campaign=harness.campaign,
            request_id=uuid4(),
            initiated_by_id=uuid4(),
            state="preparing",
        )
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE stewardship_campaign_work_gate ENABLE TRIGGER USER")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for route in routes:
            assert read(browser, route)[0].status_code == 200
    change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "login_rules",
                "id": rule["id"],
                "values": {
                    "roles": ["ministry_leader"],
                    "grants": {
                        "ministry_leader": rule["values"]["grants"]["ministry_leader"]
                    },
                },
            }
        ],
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        # A Ministry leader gets no box, and the route refuses them (#561).
        assert b"data-find-family" not in read(browser, "/admin/")[1]
        # Still signed in, they are told the role is the reason, never to
        # sign in again: the shared role refusal, which the box shows (#2189).
        response, body = search(browser, find, {"search": "examp"})
        assert response.status_code == 403
        answer = json.loads(body)
        assert [error["code"] for error in answer["errors"]] == ["denied"]
        assert answer["refusal"]["message"] == (
            "This page is for Administrators and Staff. Your access doesn't include it."
        )
        for route in routes:
            response, body = read(browser, route)
            assert response.status_code == 403 and harness.code.encode() not in body
            assert (
                search(browser, route, {"exact_code": harness.code})[0].status_code
                == 403
            )


def test_archived_directory_keeps_its_retained_source(response_service, google):
    """A successor's global import cannot rewrite an archived campaign's directory."""
    from parishkit.stewardship.campaigns.lifecycle import Action
    from parishkit.stewardship.campaigns.work_locks import work_transaction
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.storage import _status
    from parishkit.stewardship.source.leases import release_source
    from parishkit.stewardship.source.snapshots import promote_snapshot

    from .campaign_builders import campaign_clock, close_campaign, command
    from .response_builders import activate_response_service
    from .source_builders import permit
    from .taskrun_builders import act

    harness = activate_response_service(response_service)
    retained = page(harness)
    actor = uuid4()
    close_campaign(harness.campaign, actor)
    for row in TaskRun.objects.filter(state="running"):
        act(_status(row), "permanent_failure")
    with campaign_clock(harness.campaign.active_configuration.ends_at):
        command(harness.campaign, actor, Action.ARCHIVE)
        data = response_source()
        data.families[1]["lastName"] = "Successor"
        snapshot, claim = prepare(data)
        try:
            with work_transaction():
                promote_snapshot(snapshot.pk, claim, admit=permit, reconcile=permit)
        finally:
            release_source(claim)
        assert page(harness) == retained
        browser, _ = signed_in()
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, body = read(browser, reverse("admin:family_directory"))
        assert response.status_code == 200
        assert b">Example, Member</span></a>" in body and b"Successor" not in body


def test_directory_unavailability_and_invalid_filters_are_private(
    live_response_service, google, monkeypatch
):
    """The new route uses shared read admission and never reflects private errors.

    A malformed Exact Family code is refused at its field (#1332): the page
    is drawn again (400, ``invalid``) with the filters sent in the form only,
    the code field marked, the message in the gate's hint row and the
    summary, and the Families for no filters; the code sent is never in a
    link, the export or the page address. A structural refusal keeps the
    error page, which echoes nothing.
    """
    from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
    from parishkit.stewardship.reports import directory_views
    from parishkit.stewardship.reports.directories import CODE_MESSAGE

    harness = live_response_service
    browser, _ = signed_in()
    route = reverse("admin:family_directory")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        sent = {"exact_code": "private!<b>", "search": "Nobody", "sort": "duid_desc"}
        response, body = search(browser, route, sent)
        assert response.status_code == 400
        assert response.stewardship_codes == ("invalid",)
        assert response["Cache-Control"] == "no-store"
        body = body.decode()
        form = body[body.index('<form id="table-filters"') :]
        form = form[: form.index("</form>")]
        code = re.search(r'<input id="exact-code" [^>]*>', form).group(0)
        assert 'value="private!&lt;b&gt;" aria-invalid="true"' in code
        assert 'aria-describedby="directory-filters_error"' in code
        assert 'value="Nobody"' in form
        message = str(CODE_MESSAGE)
        assert (
            f'<ul class="errorlist" id="directory-filters_error"><li>{message}</li>'
        ) in form
        assert f'<a href="#exact-code">{message}</a>' in body
        # Outside the form: the Families for no filters, in the sort sent,
        # with nothing sent carried by the export, the pages or the address.
        rest = body.replace(form, "")
        assert "private!" not in rest and "Nobody" not in rest
        assert "Example, Member" in rest
        assert 'name="sort" value="duid_desc"' in rest
        assert directory_outcomes()[-2:] == ["started", "denied"]
        # A structural refusal beside it keeps the error page.
        response, body = search(browser, route, sent | {"phone": "maybe"})
        assert response.status_code == 400 and b"private!" not in body
        assert b'id="table-filters"' not in body
        assert response["Cache-Control"] == "no-store"

        def unavailable(*args, **kwargs):
            """Inject a source/read-gate failure at the actual view boundary."""
            raise ReadUnavailable("private source failure details")

        monkeypatch.setattr(directory_views, "directory_page", unavailable)
        response, body = read(browser, route)
        assert response.status_code == 503
        assert b"private source" not in body and harness.code.encode() not in body
        assert response["Cache-Control"] == "no-store"
        assert response["Retry-After"] == "5"
        # The error page explains and offers a retry; there is no separate
        # codes page to fall back to (#873).
        assert f'href="{route}"'.encode() in body
        assert b"family-codes" not in body


def directory_outcomes():
    """The directory page's audit outcomes, oldest first."""
    return [
        context["outcome"]
        for context in AuditContext.objects.filter(
            event__event_type="family_directory_viewed"
        )
        .order_by("event__created_at")
        .values_list("context", flat=True)
    ]


@pytest.mark.parametrize("complete", [False, True])
def test_directory_terminal_event_keeps_request_correlation(
    live_response_service, google, complete
):
    """Stream close runs after request middleware restores its context.

    The terminal audit row is written from the response's close hook, after
    the request has left the middleware; it must still carry the request's
    correlation id, whether the stream was read or abandoned.
    """
    browser, _ = signed_in()
    route = reverse("admin:family_directory")
    server, peer = socket.socketpair()
    try:
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response = browser.get(route, **{"gunicorn.socket": server})
            assert response.status_code == 200 and response.streaming
            if complete:
                assert b"".join(response.streaming_content)
            response.close()
    finally:
        server.close()
        peer.close()
    rows = list(AuditEvent.objects.filter(event_type="family_directory_viewed"))
    assert len(rows) == 2
    assert {row.correlation_id for row in rows} == {UUID(response["X-Correlation-ID"])}
    assert directory_outcomes() == [
        "started",
        "succeeded" if complete else "failed",
    ]


def test_an_opened_report_has_readable_first_times(live_response_service, google):
    """A report the browser opens shows its times in the parish's zone before
    any script runs, though it is a guarded stream (#3994). Sending it runs
    the same SQL as sending the exact text to a script or pk-admin does, ends
    the guard's transaction as before, and is audited the same."""
    browser, _ = signed_in()
    parish = SystemConfiguration.objects.get().active_configuration.parish
    times = re.compile(r'<time datetime="([^"]+)" data-local-instant>([^<]*)<')
    route = reverse("admin:family_directory")

    def sent(**headers):
        """The page's times, and the SQL run while its bytes were sent, without
        its values (each audit entry has its own identifiers)."""
        server, peer = socket.socketpair()
        try:
            response = browser.get(route, **{"gunicorn.socket": server}, **headers)
            assert response.status_code == 200 and response.streaming
            assert connection.in_atomic_block
            with CaptureQueriesContext(connection) as queries:
                pieces = list(response.streaming_content)
            response.close()
            assert not connection.in_atomic_block
        finally:
            server.close()
            peer.close()
        assert len(pieces) == 1
        sql = [re.sub(r"'[^']*'", "''", query["sql"]) for query in queries]
        return times.findall(pieces[0].decode()), sql

    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        shown, opened_sql = sent(HTTP_SEC_FETCH_DEST="document")
        exact, fetched_sql = sent(HTTP_SEC_FETCH_DEST="empty")
        plain, plain_sql = sent()
    assert shown and len(shown) == len(exact) == len(plain)
    for stamp, text in shown:
        moment = datetime.fromisoformat(stamp)
        assert text == format_instant(moment, parish.timezone, parish.date_format)
    assert all(stamp == text for stamp, text in exact + plain)
    assert opened_sql and opened_sql == fetched_sql == plain_sql
    assert directory_outcomes() == ["started", "succeeded"] * 3


def test_changed_authority_can_immediately_open_the_directory(
    live_response_service, google, monkeypatch
):
    """A persisted rotation emits its new cookie without writing inside the guard."""
    harness = live_response_service
    browser, _ = signed_in()
    original = PortalSession.objects.get()
    cookie = browser.cookies["pk_admin"].value
    # Designated (#3018), so the page shows the Family code below.
    principal = Principal(original.principal_id, frozenset({"staff"}), pledges=True)
    monkeypatch.setattr(sessions, "current_principal", lambda *args: principal)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, reverse("admin:family_directory"))
    assert response.status_code == 200 and harness.code.encode() in body
    assert browser.cookies["pk_admin"].value != cookie
    current = PortalSession.objects.get(revoked_at__isnull=True)
    assert current.authenticated_at == original.authenticated_at
    assert current.expires_at == original.expires_at
    assert directory_outcomes()[-1] == "succeeded"


def test_reach_filter_finds_families_no_campaign_mail_can_reach(
    live_response_service,
):
    """Email, postal-only and neither follow deliverability and the address."""
    harness = live_response_service
    report = page(harness)
    assert report["unreachable_total"] == 0 and report["rows"][0]["mailable"]
    assert page(harness, reach="email")["total"] == 1
    assert (
        page(harness, reach="mail")["total"]
        == page(harness, reach="neither")["total"]
        == 0
    )
    # No deliverable email: reachable only by postal mail.
    data = response_source()
    data.members[3]["emailAddress"] = ""
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    assert page(harness, reach="mail")["total"] == 1
    assert page(harness)["unreachable_total"] == 0
    # And no usable mailing address either: a street line alone is not enough.
    data.families[1].update(primaryCity="", primaryPostalCode="", primaryState="")
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    report = page(harness, reach="neither")
    assert report["total"] == report["unreachable_total"] == 1
    assert not report["rows"][0]["mailable"]
    assert page(harness, reach="mail")["total"] == 0
    with pytest.raises(ValueError):
        page(harness, reach="sometimes")


def test_reach_preset_link_and_dashboard_readiness(live_response_service, google):
    """?reach=neither is the only accepted GET filter; Home no longer counts it."""
    harness = live_response_service
    data = response_source()
    data.members[3]["emailAddress"] = ""
    data.families[1].update(primaryAddress1="")
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    browser, _ = signed_in()
    route = reverse("admin:family_directory")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, route + "?reach=neither")
        assert response.status_code == 200 and b">Example, Member</span></a>" in body
        assert b'value="neither" selected' in body
        assert b"no campaign mail can reach" not in body
        # Only Testing mode explains that codes work before go-live.
        mode = SystemConfiguration.objects.values_list("mode", flat=True).get()
        assert (b"keep working after go-live" in body) is (mode == "testing")
        # Open form works in both modes (#205).
        assert b"data-open-form " in body
        assert read(browser, route + "?reach=sometimes")[0].status_code == 400
        assert read(browser, route + "?reach=neither&search=x")[0].status_code == 400
        home = browser.get("/admin/").content
    # Home no longer shows the count (#1673); Data to fix in ParishSoft and
    # this preset carry it.
    assert b"Reaching every Family" not in home


def test_testing_notice_links_the_test_page_only_for_administrators(
    response_service, google, monkeypatch
):
    """Staff in Testing mode get the notice but no Administrator-only link (#591).

    The chosen-Family test page admits only Administrators (CONFIGURE), so
    the directory links it only for them; Staff are told whom to ask.
    """
    from parishkit.stewardship.accounts.campaign_family_test import (
        chosen_family_test_url,
    )

    harness = response_service
    # The Testing codes notice is for those who see codes (#3018).
    designated(monkeypatch)
    system = SystemConfiguration.objects.get()
    assert system.mode == "testing"
    test_url = chosen_family_test_url(system, harness.campaign)
    assert test_url
    route = reverse("admin:family_directory")
    link = f'<a href="{test_url}">Try the Family form as a chosen Family</a>'
    admin, _ = signed_in()
    store = harness.service.store
    staff = address("staff@example.org", roles=("staff",))
    change(
        store,
        store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **staff}],
    )
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    browser, login = signed_in()
    assert login.status_code == 302
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(admin, route)
        assert response.status_code == 200
        # The notice says where a row's own send is (#3235).
        assert link.encode() in body
        assert b"choose Send to the Testing recipient." in body
        response, body = read(browser, route)
        assert response.status_code == 200 and b"keep working after go-live" in body
        assert b"Try the Family form" not in body
        assert test_url.encode() not in body
        assert b"ask an Administrator for a test invitation" in body


def test_a_sent_mode_with_a_bad_code_is_refused_without_echo(
    response_service, google, monkeypatch
):
    """A mode sent to the page is refused (400) before the code is checked.

    The site's mode decides (#2324), so a form's ``mode`` is an unknown
    field: the bare refusal answers, never the refused-code page (#1332),
    and nothing that was sent is echoed, for Staff as for Administrators.
    The Staff user is designated (#3018), so the code field is theirs.
    """
    harness = response_service
    designated(monkeypatch)
    store = harness.service.store
    staff = address("staff@example.org", roles=("staff",))
    change(
        store,
        store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **staff}],
    )
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    browser, login = signed_in()
    assert login.status_code == 302
    route = reverse("admin:family_directory")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(
            browser, route, {"exact_code": "private!<b>", "mode": "testing"}
        )
        assert response.status_code == 400
        assert b"private!" not in body and b"exact-code" not in body


def test_refused_code_page_sends_no_mode(response_service, google):
    """The refused Exact Family code page (#1332) draws no mode anywhere in
    its filter form: the site's mode decides (#2324)."""
    browser, _ = signed_in()
    route = reverse("admin:family_directory")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(browser, route, {"exact_code": "private!<b>"})
    assert response.status_code == 400
    body = body.decode()
    assert 'id="directory-mode"' not in body
    form = body[body.index('<form id="table-filters"') :]
    form = form[: form.index("</form>")]
    assert 'name="mode"' not in form


def test_family_name_is_the_surname_not_a_first_name_mailing_name(
    live_response_service,
):
    """A mailing name holding one person's given name never names the Family."""
    harness = live_response_service
    data = response_source()
    data.families[1]["mailingName"] = "Anna"
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    report = page(harness)
    assert [row["family_name"] for row in report["rows"]] == ["Example"]
    assert page(harness, search="Anna")["total"] == 0


def test_directory_names_lead_with_the_surname_then_the_heads(live_response_service):
    """ "Surname, First and Second" names, ordered and searched by the whole string.

    The SQL selection builds the same string as family_heads_name so search and
    the same-surname order agree with what the page and the exports show.
    """
    harness = live_response_service
    data = response_source()
    # Family 1 ("Example") gains a head of another surname; three more Example
    # Families have one head, two heads and none (a child only).
    data.members[4] = data.members[3] | {
        "memberDUID": 4,
        "firstName": "Second",
        "lastName": "Other",
        "emailAddress": "",
    }
    for duid, heads in ((7, ("Zed",)), (8, ("Amy", "Bob")), (9, ())):
        data.families[duid] = data.families[1] | {
            "familyDUID": duid,
            "familyID": duid + 100,
        }
        for index, first in enumerate(heads or ("Child",)):
            data.members[100 * duid + index] = data.members[3] | {
                "memberDUID": 100 * duid + index,
                "familyDUID": duid,
                "firstName": first,
                "memberType": "Head" if heads else "Other",
                "emailAddress": "",
            }
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    report = page(harness)
    assert [row["display_name"] for row in report["rows"]] == [
        "Example",
        "Example, Amy and Bob",
        "Example / Other, Member / Second",
        "Example, Zed",
    ]
    assert [row["family_duid"] for row in report["rows"]] == [9, 8, 1, 7]
    assert [row["family_duid"] for row in page(harness, sort="name_desc")["rows"]] == [
        7,
        1,
        8,
        9,
    ]
    # Family DUID sorts both ways too (#932).
    assert [row["family_duid"] for row in page(harness, sort="duid")["rows"]] == [
        1,
        7,
        8,
        9,
    ]
    assert [row["family_duid"] for row in page(harness, sort="duid_desc")["rows"]] == [
        9,
        8,
        7,
        1,
    ]
    # Search matches the whole shown name, so a head's first name finds the Family.
    for text, expected in (
        ("zed", [7]),
        ("Example / Other, Member / Second", [1]),
        ("amy and bob", [8]),
        ("Other", [1]),
    ):
        assert [
            row["family_duid"] for row in page(harness, search=text)["rows"]
        ] == expected


def test_a_blank_last_name_names_the_family_by_its_heads(live_response_service):
    """Without a lastName the heads' own surnames lead, in head order (#2320).

    The mailing name stands in for the surname but matches no head, even
    when it is one head's surname, so SQL (search) and the page agree on
    "Example / Other, Member / Second", not "Other / Example, ...".
    """
    harness = live_response_service
    data = response_source()
    data.members[4] = data.members[3] | {
        "memberDUID": 4,
        "firstName": "Second",
        "lastName": "Other",
        "emailAddress": "",
    }
    data.families[1] |= {"lastName": "", "mailingName": "Other"}
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    (row,) = page(harness)["rows"]
    assert (row["family_name"], row["surname_recorded"]) == ("Other", False)
    assert row["display_name"] == "Example / Other, Member / Second"
    found = page(harness, search="Example / Other, Member / Second")["rows"]
    assert [row["family_duid"] for row in found] == [1]


def test_contact_details_show_head_emails_in_one_batched_read(
    live_response_service, google
):
    """Heads' emails come from the page's source in one read, heads only (#604).

    Heads sharing an address are listed together once; a head without an
    email reads "No email on file"; a non-head Member's email is never shown,
    and the Family record's only without a usable head's (#4473). The page's
    query count does not grow with its rows: one contact read covers them all.
    """
    from django.test.utils import CaptureQueriesContext

    harness = live_response_service
    data = response_source()
    # Family 1 ("Example"): heads 3 and 6 share valid@example.org (6 in
    # upper case; the source lowercases valid addresses); head 4 has none;
    # Member 5 is not a head and has an email that must never appear.
    data.members[4] = data.members[3] | {
        "memberDUID": 4,
        "firstName": "Second",
        "emailAddress": "",
    }
    data.members[6] = data.members[3] | {
        "memberDUID": 6,
        "firstName": "Third",
        "emailAddress": "VALID@Example.org",
    }
    data.members[5] = data.members[3] | {
        "memberDUID": 5,
        "firstName": "Child",
        "memberType": "Other",
        "emailAddress": "child@example.org",
    }
    # Two more Families: one head with a valid and an invalid entry, and
    # none at all (a child only), so a page has several rows with heads.
    for duid, member, kind, email in (
        (7, "Zed", "Head", "zed@example.org; not-an-address"),
        (9, "Kid", "Other", "kid@example.org"),
    ):
        data.families[duid] = data.families[1] | {
            "familyDUID": duid,
            "familyID": duid + 100,
            "eMailAddress": f"record{duid}@example.org",
        }
        data.members[100 * duid] = data.members[3] | {
            "memberDUID": 100 * duid,
            "familyDUID": duid,
            "firstName": member,
            "memberType": kind,
            "emailAddress": email,
        }
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)

    def counted(**filters):
        """One directory page and the SQL statements it ran."""
        with CaptureQueriesContext(connection) as queries:
            report = page(harness, **filters)
        return report, [query["sql"] for query in queries.captured_queries]

    def contact_reads(statements):
        """The Django contact reads (the role setup's GRANT names every table)."""
        return [sql for sql in statements if "JOIN stewardship_snapshot_contact" in sql]

    report, statements = counted()
    heads = {
        row["family_duid"]: [(head["name"], head["emails"]) for head in row["heads"]]
        for row in report["rows"]
    }
    assert heads == {
        1: [
            ("Member Example", [{"value": "valid@example.org", "valid": True}]),
            ("Second Example", []),
            ("Third Example", [{"value": "valid@example.org", "valid": True}]),
        ],
        7: [
            (
                "Zed Example",
                [
                    {"value": "not-an-address", "valid": False},
                    {"value": "zed@example.org", "valid": True},
                ],
            )
        ],
        9: [],
    }
    (example,) = (row for row in report["rows"] if row["family_duid"] == 1)
    assert [(group["names"], group["value"]) for group in example["head_emails"]] == [
        ("Member Example and Third Example", "valid@example.org"),
        ("Second Example", None),
    ]
    assert len(contact_reads(statements)) == 1
    # A one-row page runs exactly as many statements as the three-row page.
    single, fewer = counted(search="zed")
    assert [row["family_duid"] for row in single["rows"]] == [7]
    assert len(fewer) == len(statements)
    # So does a page whose one Family has no head: its record is read (#4473).
    childless, headless = counted(search="9")
    assert [row["family_duid"] for row in childless["rows"]] == [9]
    assert len(contact_reads(headless)) == 1
    assert len(headless) == len(statements)
    assert {
        row["family_duid"]: [email["value"] for email in row["family_record_emails"]]
        for row in report["rows"]
    } == {1: [], 7: [], 9: ["record9@example.org"]}

    browser, _ = signed_in()
    route = reverse("admin:family_directory")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, route)
    assert response.status_code == 200
    for text in (
        b"Member Example and Third Example \xe2\x80\x94 "
        b'<a href="mailto:valid@example.org">valid@example.org</a>',
        b"Second Example \xe2\x80\x94 No email on file",
        b"not-an-address <small>(not a valid address; fix in ParishSoft)</small>",
        b'No active head<div class="family-record">Family record \xe2\x80\x94 '
        b'<span translate="no">record9@example.org</span>',
    ):
        assert text in body
    for private in (
        b"child@example.org",
        b"kid@example.org",
        b"family@example.org",
        b"record7@example.org",
    ):
        assert private not in body
    # The Family name's timeline link (#590) and the head emails share one row
    # without mixing: the link is the Family's record id, the emails stay in
    # the Contact details pane, and every href other than mailto: is email-free.
    (row,) = (
        item for item in body.split(b"<tr>") if b"mailto:valid@example.org" in item
    )
    name_cell, pane = row.split(b'<td class="contact-details">')
    assert re.search(
        rf'<th scope="row"><a href="{route}[0-9a-f-]{{36}}/"><span translate="no">'
        rf"Example, Member, Second and Third</span></a>".encode(),
        name_cell,
    )
    assert b"@" not in name_cell and b"mailto:valid@example.org" in pane
    for href in re.findall(rb'href="([^"]*)"', body):
        assert href.startswith(b"mailto:") or b"@" not in href
    contexts = list(
        AuditContext.objects.filter(
            event__event_type="family_directory_viewed"
        ).values_list("context", flat=True)
    )
    assert contexts and "example.org" not in json.dumps(contexts)


def test_a_family_records_email_shows_without_a_usable_head_one(
    live_response_service,
):
    """The ParishSoft Family record's address, from the page's own read (#4473).

    Shown when the head has no address, or only a refused one; not beside a
    usable one; an address that isn't valid is kept, marked so.
    """
    harness = live_response_service

    def shown():
        """The one Family's reason and its record's addresses on the page."""
        (row,) = page(harness)["rows"]
        return row["reason"], [
            (email["value"], email["valid"]) for email in row["family_record_emails"]
        ]

    for head, family, expected in (
        ("", "home@example.org", ("no_address", [("home@example.org", True)])),
        ("", "not-an-address", ("no_address", [("not-an-address", False)])),
        ("", "", ("no_address", [])),
        ("valid@example.org", "home@example.org", ("deliverable", [])),
    ):
        data = response_source()
        data.members[3]["emailAddress"] = head
        data.families[1]["eMailAddress"] = family
        snapshot, claim = prepare(data)
        promote(snapshot, claim, harness.campaign, harness.rings)
        assert shown() == expected
    remember(refused(harness))
    assert shown() == ("provider_refused", [("home@example.org", True)])


def test_head_emails_never_read_a_compacted_snapshot(monkeypatch):
    """A compacted source is never read as "No email on file" (#604).

    An unchanged refresh compacts the previous snapshot at once. The page
    refuses it; an export falls back to the current promoted source and is
    told so; with no promoted source at all both fail with their own kind.
    """
    from parishkit.stewardship.reports.directories import (
        HeadEmailsUnavailable,
        _head_contacts,
    )
    from parishkit.stewardship.source.leases import _now
    from parishkit.stewardship.source.snapshot_models import SourceCurrent

    from .test_source_compaction_postgresql import cleanup, promote_history

    keys = {"member:1", "member:2", "family:1"}
    # Before any source is promoted even an export has nothing to read.
    SourceCurrent.objects.get_or_create(singleton=True)
    with (
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
        transaction.atomic(),
        pytest.raises(HeadEmailsUnavailable, match="no current ParishSoft"),
    ):
        _head_contacts(uuid4(), keys, current=True)
    with transaction.atomic():
        now = _now()
    records = promote_history(
        monkeypatch, [(now - timedelta(minutes=15), "same"), (now, "same")]
    )
    while cleanup().snapshot_count:
        pass
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        contacts, chosen = _head_contacts(records[1].pk, keys)
        assert isinstance(contacts, dict) and chosen[0] == records[1].pk
        for missing in (records[0].pk, uuid4()):
            with pytest.raises(HeadEmailsUnavailable, match="just replaced"):
                _head_contacts(missing, keys)
        # No heads, no read: nothing can be shown wrongly.
        assert _head_contacts(records[0].pk, set()) == ({}, None)
    with (
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
        transaction.atomic(),
    ):
        # An export of the compacted source reads the current one instead,
        # and learns which (its refresh's start dates the file's emails).
        _, chosen = _head_contacts(records[0].pk, keys, current=True)
        assert chosen[:2] == (records[1].pk, records[1].started_at)
        # Its own source, while still there, is preferred.
        _, chosen = _head_contacts(records[1].pk, keys, current=True)
        assert chosen[0] == records[1].pk


def test_find_a_family_runs_the_directory_search_privately(
    live_response_service, google
):
    """The header box's route (#561): directory matches, POST only, no codes.

    Results come from the directory's own selection, open the Family
    timeline, carry no Family code, and are never cached. The route accepts
    only a CSRF POST of the search text, at least 2 characters, and the
    audit records that a search was used, never its text.
    """
    harness = live_response_service
    browser, _ = signed_in()
    find = reverse("admin:find_family")
    timeline = reverse("admin:family_directory")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        home = read(browser, "/admin/")[1]
        form = f'<form method="post" action="{find}" autocomplete="off" role="search"'
        assert form.encode() in home
        for text in ("examp", " MEMBER ", "example street"):
            response, body = search(browser, find, {"search": text})
            assert response.status_code == 200, text
            assert response["Cache-Control"] == "no-store"
            assert b"1 Family found" in body, text
            assert re.search(
                rf'<a href="{timeline}[0-9a-f-]{{36}}/" data-find-family-result>'
                rf'<span class="find-family-name">Example, Member</span>'.encode(),
                body,
            )
            assert harness.code.encode() not in body and b"See all" not in body
        response, body = search(browser, find, {"search": "nobody here"})
        assert response.status_code == 200 and b"No Family matches." in body
        # Try this email as real Families' Add a Family box (#531) asks with pick=1:
        # the same match, with an Add button carrying its DUID, no Timeline
        # link and no code.
        response, body = search(browser, find, {"search": "examp", "pick": "1"})
        assert response.status_code == 200
        assert response["Cache-Control"] == "no-store"
        assert b"1 Family found" in body and b"<a " not in body
        assert re.search(rb'data-find-family-result data-family-pick="\d+"', body)
        assert harness.code.encode() not in body and b"See all" not in body
        # Too short, another filter, a query string, or no CSRF token; and
        # pick only as 1, once.
        for values in (
            {"search": "e"},
            {"search": " e "},
            {"search": "ex", "sort": "duid"},
            {"search": "ex", "pick": "0"},
            {"search": "ex", "pick": ""},
            {"search": "ex", "pick": ["1", "1"]},
        ):
            response, body = search(browser, find, values)
            assert response.status_code == 400 and body == b"", values
        assert (
            search(browser, find + "?search=ex", {"search": "ex"})[0].status_code == 400
        )
        assert read(browser, find)[0].status_code == 405
        assert browser.post(find, {"search": "examp"}).status_code == 403
        # A signed-out browser gets the bare refusal the box's script words.
        anonymous = Client()
        response = anonymous.post(find, {"search": "examp"})
        assert response.status_code == 403 and response.content == b""
    contexts = [
        context
        for context in AuditContext.objects.filter(
            event__event_type="family_directory_viewed"
        ).values_list("context", flat=True)
        if context["search_used"]
    ]
    assert contexts and "xamp" not in json.dumps(contexts).lower()
    assert "Example" not in json.dumps(contexts)
    assert any(context["matching_count"] == 1 for context in contexts)


def test_search_finds_active_members_and_envelope_numbers(live_response_service):
    """Any active Member's name and the envelope number find the Family (#664).

    The match never changes the row: a Family found by a Member's name is
    the same row it is when found by its head, and the stripped matching
    column never reaches the page or an export capture.
    """
    harness = live_response_service
    data = response_source()
    data.families[7] = data.families[1] | {
        "familyDUID": 7,
        "familyID": 107,
        "envelopeNumber": 4321,
    }
    for duid, first, extra in (
        (700, "Zed", {"memberType": "Head"}),
        (701, "Penelope", {"memberType": "Other", "nickName": "Nell"}),
        (702, "Ghostly", {"memberType": "Other", "memberStatus": "Inactive"}),
    ):
        data.members[duid] = (
            data.members[3]
            | {
                "memberDUID": duid,
                "familyDUID": 7,
                "firstName": first,
                "emailAddress": "",
            }
            | extra
        )
    # A Family that is not portal-eligible (registered elsewhere), with an
    # active Member, stays out of the directory however it is searched.
    data.families[8] = data.families[1] | {
        "familyDUID": 8,
        "familyID": 108,
        "registeredOrganizationID": 999,
    }
    data.members[800] = data.members[3] | {
        "memberDUID": 800,
        "familyDUID": 8,
        "firstName": "Quillon",
        "emailAddress": "",
    }
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    for text, expected in (
        # A child's first name, first and last name, and nickname.
        ("penel", [7]),
        ("Penelope Example", [7]),
        ("nell example", [7]),
        ("NELL", [7]),
        # The envelope number, whole or in part, like the DUID.
        ("4321", [7]),
        ("432", [7]),
        # An inactive Member does not find the Family.
        ("Ghostly", []),
        # A not-portal-eligible Family's active Member finds nothing.
        ("Quillon", []),
        # LIKE wildcards are plain characters: they match nothing.
        ("%", []),
        ("_", []),
        # Unchanged: the head's name, the surname, nothing.
        ("zed", [7]),
        ("Nobody", []),
    ):
        report = page(harness, search=text)
        assert [row["family_duid"] for row in report["rows"]] == expected, text
    # A Member match returns exactly the row any other match returns.
    row = page(harness, search="penelope")["rows"][0]
    assert row == page(harness, search="zed")["rows"][0]
    assert row["envelope"] == "4321" and "envelope_number" not in row
    assert [head["name"] for head in row["heads"]] == ["Zed Example"]
    # The empty search still lists every Family, matching nothing extra.
    assert page(harness)["total"] == 2


def test_find_a_family_lists_exact_envelope_or_duid_matches_first(response_service):
    """A number's exact Family leads the box, even past page 1 (#712).

    Sixty-one "Aaron" Families with DUIDs 1200 to 1260 match "12" and sort
    before the "Zimmer" Family whose DUID is exactly 12, which the directory
    lists after its first page of 50. "125" matches the "Zed" Family through
    its address and its envelope number, which is exactly 125. The box
    lists each exact Family first, reading only page 1 plus a direct lookup
    of the exact Family; the directory keeps its own order. Families the
    directory does not list (nonparishioners) never move up.
    """
    from parishkit.stewardship.reports.directories import FIND_LIMIT, find_families

    harness = response_service
    data = response_source()
    template = data.families[1]
    for duid in range(1200, 1261):
        data.families[duid] = template | {
            "familyDUID": duid,
            "familyID": duid + 10000,
            "lastName": "Aaron",
        }
    data.families[12] = template | {
        "familyDUID": 12,
        "familyID": 10012,
        "lastName": "Zimmer",
    }
    data.families[71] = template | {
        "familyDUID": 71,
        "familyID": 10071,
        "lastName": "Zed",
        "envelopeNumber": 125,
        "primaryAddress1": "125 Elm Street",
    }
    # "130" matches 61 more Families by their address and the "Zane" Family,
    # whose envelope number is exactly 130, past page 1. Two nonparishioner
    # Families (not listed by the directory) share that envelope number and
    # have lower DUIDs, and a third has DUID 13 exactly.
    for duid in range(1300, 1361):
        data.families[duid] = template | {
            "familyDUID": duid,
            "familyID": duid + 10000,
            "lastName": "Aaron",
            "primaryAddress1": "130 Oak Street",
        }
    data.families[95] = template | {
        "familyDUID": 95,
        "familyID": 10095,
        "lastName": "Zane",
        "envelopeNumber": 130,
        "primaryAddress1": "130 Elm Street",
    }
    for duid, envelope in ((81, 130), (82, 130), (13, None)):
        data.families[duid] = template | {
            "familyDUID": duid,
            "familyID": duid + 10000,
            "lastName": "Outside",
            "registeredOrganizationID": 999,
        }
        if envelope is not None:
            data.families[duid]["envelopeNumber"] = envelope
    # A Family is listed only with an active Member, as in the paging test.
    for duid in (*range(1200, 1261), *range(1300, 1361), 12, 71, 95, 81, 82, 13):
        data.members[100000 + duid] = data.members[3] | {
            "memberDUID": 100000 + duid,
            "familyDUID": duid,
            "memberType": "Other",
            "emailAddress": "",
        }
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)

    def find(text):
        """The box's own read under the real web role, and its statement count."""
        from django.test.utils import CaptureQueriesContext

        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
            CaptureQueriesContext(connection) as queries,
        ):
            found = find_families(harness.campaign.pk, DirectoryQuery(search=text))
        return found, len(queries)

    found, statements = find("12")
    assert found["total"] > 50 and len(found["rows"]) == FIND_LIMIT
    # Page 1, the exact-number lookup and the one exact Family: the search
    # never reads every match, however broad it is.
    assert statements <= 3, statements
    assert found["rows"][0]["family_duid"] == 12
    assert [row["family_duid"] for row in found["rows"][1:]] == list(
        range(1200, 1200 + FIND_LIMIT - 1)
    )
    directory = page(harness, search="12")
    assert directory["total"] == found["total"]
    assert 12 not in [row["family_duid"] for row in directory["rows"]]
    found, _ = find("125")
    assert found["rows"][0]["family_duid"] == 71
    assert found["rows"][0]["envelope"] == "125"
    assert page(harness, search="125")["rows"][-1]["family_duid"] == 71
    # An envelope match past page 1 moves up; the nonparishioners sharing
    # its envelope number neither show nor use up the lookup's limit.
    found, statements = find("130")
    assert found["total"] > 50 and statements <= 3, statements
    assert found["rows"][0]["family_duid"] == 95
    assert found["rows"][0]["envelope"] == "130"
    assert not {81, 82} & {row["family_duid"] for row in found["rows"]}
    assert 95 not in [row["family_duid"] for row in page(harness, search="130")["rows"]]
    # A nonparishioner whose DUID is exactly the text stays hidden.
    found, statements = find("13")
    assert found["total"] > 50 and statements <= 3, statements
    assert 13 not in [row["family_duid"] for row in found["rows"]]
    assert found["total"] == page(harness, search="13")["total"]


def test_old_mode_links_are_refused_and_a_stale_testing_export_too(
    live_response_service, google
):
    """The site's mode decides (#2324): an old link's or form's mode is
    refused (400), and with no active rehearsal a Testing export is a 409,
    never Production (#933).

    The live campaign's rehearsal ended at go-live. There is no switch; a
    Testing export (whatever rehearsal its form names) gets the "no longer
    active" page, and nothing is queued.
    """
    from parishkit.stewardship.reports.export_models import ExportRequest

    from .test_export_views_postgresql import post

    browser, login = signed_in()
    assert login.status_code == 302
    route = reverse("admin:family_directory")
    export = reverse("admin:family_directory_export")
    fields = DirectoryQuery(mode="testing").form_values() | dict(
        format="csv", browser_timezone="UTC", request_key=str(uuid4())
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, route)
        assert response.status_code == 200 and b'id="directory-mode"' not in body
        for response, _body in (
            read(browser, route + "?response=submitted&mode=testing"),
            search(browser, route, {"mode": "testing"}),
            search(browser, route, {"mode": "production"}),
        ):
            assert response.status_code == 400
        response = post(browser, export, fields | {"rehearsal": str(uuid4())})
        assert response.status_code == 409
        assert b"That Testing rehearsal is no longer active" in response.content
    assert not ExportRequest.objects.exists()


def test_unfiltered_empty_directory_says_no_data_has_loaded(
    response_service, google, monkeypatch
):
    """With no active Family and no filter, the empty row names the refresh (#1828).

    The real selection runs; only its rows are dropped, as if a ParishSoft
    refresh had loaded no active Family.
    """
    from parishkit.stewardship.reports import directory_views

    real = directory_views.directory_page

    def empty(*args, **kwargs):
        """The real page with its Families removed."""
        report = real(*args, **kwargs)
        return report | {"rows": [], "total": 0}

    monkeypatch.setattr(directory_views, "directory_page", empty)
    browser, _ = signed_in()
    route = reverse("admin:family_directory")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, route)
    assert response.status_code == 200
    assert b"No campaign Families in the ParishSoft data yet." in body
    assert b"Refresh from ParishSoft" in body
    # The filtered and mailing messages are for other cases.
    assert b"No Families match these filters" not in body
    assert b"No campaign Family needs a postal invitation" not in body
