"""The system logs screen reuses the shared browser server and real row shaping."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.audit.log_reads import actor_words
from parishkit.stewardship.audit.log_rows import (
    AUDIT_ONLY_MESSAGE,
    FIELD_MESSAGES,
    LEVEL_LABELS,
    LogQuery,
    NothingShown,
    audit_row,
    log_table,
    merge,
    operational_row,
    page_context,
)
from parishkit.stewardship.audit.log_views import (
    FIELD_LINES,
    ZONE_MESSAGE,
    field_ids,
    refusal_sizes,
)
from parishkit.stewardship.help import rendering
from parishkit.stewardship.web.contracts import MESSAGES, ErrorCode
from parishkit.stewardship.web.filter_errors import (
    FilterError,
    error_context,
)

# Where the in-place cross-link tests serve System logs (#519 PR 3).
LIVE = "/logs-live"
# The page drawn with its Help control (#3196).
HELP_PAGE = "/page-help/logs"
# Actors as System logs names users (#2266, #2280): a typical and a long
# "Last, First" Name, and a user with no Name, shown by a long address.
NAMED_ACTORS = (
    Actor("Squyres, Jeffrey", "jeff@example.org"),
    Actor("Fitzgerald-Ramirez, Mary Catherine", "mary@example.org"),
    Actor("parish.office.administrator@example.org"),
)
# The Ministry filter's choices as the view reads them: (DUID, name) pairs.
MINISTRIES = ((42, "Choir"), (5, "Ushers"))

# Entries whose context System logs explains in words (#633): a recovery,
# late scheduled work and a ParishSoft call that will be retried.
DETAILED = (
    (
        "INFO",
        "incident_recovered",
        "recovery",
        {
            "incident_id": str(UUID(int=600)),
            "incident_kind": "scheduler_lag",
            "log_id": str(UUID(int=402)),
            "elapsed_seconds": 1800,
            "count": 2,
        },
    ),
    (
        "WARNING",
        "source_provider_failed",
        "failure",
        {
            "failure": "provider_status",
            "status": 503,
            "task_id": str(UUID(int=601)),
            "attempt": 2,
            "attempt_limit": 5,
            "retry_seconds": 60,
            "outcome": "retry",
        },
    ),
    (
        "CRITICAL",
        "due_work_lag",
        "due_work",
        {
            "task_type": "outbox_delivery",
            "count": 977,
            "lag_seconds": 1020,
            "limit_seconds": 90,
        },
    ),
)


def components(context, admin):
    """Production shaping over sample entries, so the page and its rows agree."""
    moment = datetime(2026, 9, 19, 15, 4, 5, 123456, tzinfo=UTC)
    operational = [
        operational_row(
            dict(
                id=UUID(int=100 + index),
                created_at=moment - timedelta(minutes=index),
                level=level,
                event="task_failed",
                actor_id=None,
                correlation_id=UUID(int=200 + index),
                # A reviewed field whose text must still be shown as text.
                context={"outcome": "failed", "count": index, "reason": "<b>safe</b>"},
            )
        )
        for index, level in enumerate(LEVEL_LABELS)
    ]
    audit = [
        audit_row(
            {
                "id": UUID(int=300),
                "created_at": moment - timedelta(seconds=30),
                "event_type": "dashboard_viewed",
                "actor_id": UUID(int=301),
                "correlation_id": UUID(int=302),
                "campaign_reference": UUID(int=303),
                "subject_id": UUID(int=304),
                "auditcontext__context": {"outcome": "succeeded", "count": 7},
            }
        ),
        # A bare login event has no context row, and its actor has since left.
        audit_row(
            {
                "id": UUID(int=310),
                "created_at": moment - timedelta(seconds=90),
                "event_type": "admin_login",
                "actor_id": UUID(int=311),
                "correlation_id": UUID(int=312),
                "campaign_reference": None,
                "subject_id": None,
                "auditcontext__context": None,
            }
        ),
    ]
    audit[0]["actor"] = "admin@example.org"
    audit[1]["actor"] = None
    for row in operational:
        row["actor"] = None
    # The first operational entry was recorded by a background worker whose
    # task is its subject, as task entries are; the view marks both.
    operational[0]["actor_id"] = UUID(int=900)
    for row in [*operational, *audit]:
        row["actor_words"] = actor_words(row, {UUID(int=900)})
    # Each entry's related icon shows only when another entry shares its
    # correlation (#1065); the bare login has none, so it shows its actor
    # icon alone. The dashboard view is drawn as a task entry, so it shows
    # all five icons, the task's page link included.
    for row in [*operational, *audit]:
        row["has_related"] = True
        row["task_subject"] = False
    audit[0]["task_subject"] = True
    audit[1]["has_related"] = False

    def page(
        query,
        rows,
        *,
        number=1,
        total=None,
        action="/logs",
        linked=False,
        refusal=None,
        depth_limited=False,
        chrome=admin,
    ):
        """Render the production context builder's output, as the view does.

        Navigator and heading forms post back to this fixture's own path, or
        to ``action`` (the fixture server's redirecting path, for #478).
        ``linked`` draws the page as a followed link's answer (#536).
        ``refusal`` draws it refused at a field (a ``FilterError``, #1332):
        the form shows what was sent, the rest ``query``, the unfiltered one.
        ``depth_limited`` draws the last page paging reaches.
        """
        table = log_table(
            query, rows, through=moment, action=action, number=number, total=total
        )
        refused = {}
        if refusal is not None:
            refused = error_context(refusal, field_ids(refusal.query), FIELD_LINES)
            # The hint row reserves the message's size, as the view does.
            refused["filter_sizes"] = refusal_sizes(refusal)
        return render_to_string(
            "stewardship/logs.html",
            context
            | {"admin_chrome": chrome}
            # The Ministry filter's choices, by name (#1123).
            | page_context(
                query,
                table,
                linked=linked,
                depth_limited=depth_limited,
                ministries=MINISTRIES,
                sent=refusal and refusal.query,
            )
            | refused,
        )

    everything = LogQuery.parse(
        {
            "applied": "yes",
            "debug": "yes",
            "info": "yes",
            "warning": "yes",
            "error": "yes",
            "critical": "yes",
            "audit": "yes",
            "correlation": str(UUID(int=200)),
            "size": "25",
        }
    )
    # Six of the seven entries, newest first: four levels and both audit
    # records, shown as the first page of a longer snapshot.
    rows = merge(operational, audit)[:6]
    older = LogQuery.parse(
        {"applied": "yes", "error": "yes", "audit": "yes", "size": "25", "page": "2"}
    )
    # The same snapshot oldest first: what the Time heading's POST form
    # returns, served to the in-place re-sort tests from a GET path (#478).
    oldest = replace(everything, sort="oldest")
    # Local-day filters as applied from a Los Angeles browser (#558): the
    # zone is carried with the days by every table control and the export.
    dated = LogQuery.parse(
        {
            "applied": "yes",
            "info": "yes",
            "error": "yes",
            "audit": "yes",
            "start": "2026-09-19",
            "end": "2026-09-19",
            "zone": "America/Los_Angeles",
            "size": "25",
        }
    )
    result = {
        "/logs": ("text/html", page(everything, rows, total=30)),
        HELP_PAGE: (
            "text/html",
            page(
                everything,
                rows,
                total=30,
                chrome=admin | {"page_help": rendering.topic_url("system-logs")},
            ),
        ),
        "/logs-oldest": ("text/html", page(oldest, rows[::-1], total=30)),
        # The same page whose controls post to the server's redirecting path.
        "/logs-expired": (
            "text/html",
            page(everything, rows, total=30, action="/redirect-to-login"),
        ),
        "/logs-default": ("text/html", page(LogQuery(), operational[1:3])),
        "/logs-older": (
            "text/html",
            page(older, [*operational[4:], audit[1]], number=2, total=27),
        ),
        "/logs-empty": (
            "text/html",
            page(LogQuery.parse({"applied": "yes", "critical": "yes"}), []),
        ),
        "/logs-dated": ("text/html", page(dated, rows, total=30)),
        # One kind of entry at a time, as the Show choices select (#601).
        "/logs-audit": (
            "text/html",
            page(LogQuery.parse({"applied": "yes", "audit": "yes"}), audit),
        ),
        "/logs-operational": (
            "text/html",
            page(
                LogQuery.parse({"applied": "yes", "warning": "yes", "error": "yes"}),
                operational[2:4],
            ),
        ),
    }

    # The first page's entries as users made them (#2280), so the Actor
    # column holds Names and an address of realistic length.
    named = [
        row | {"actor": NAMED_ACTORS[index % len(NAMED_ACTORS)]}
        for index, row in enumerate(rows)
    ]
    # A long unbroken value (an import file's 64-hex checksum) breaks within
    # Recorded detail rather than widening the table.
    named[0] = named[0] | {"detail_rows": [("File fingerprint", "0123abcd" * 8)]}
    # One of the longest event names in use, which wraps at its underscores
    # rather than setting Type's minimum width.
    named[2] = named[2] | {"event": "credential_cipher_batch_migrated"}
    result["/logs-names"] = ("text/html", page(everything, named, total=30))

    # The last page paging reaches, its Critical entry made by a user: the
    # depth notice, and a linked Name on the highlighted row.
    result["/logs-depth"] = (
        "text/html",
        page(
            older,
            [row | {"actor": NAMED_ACTORS[0]} for row in [*operational[4:], audit[1]]],
            number=2,
            total=27,
            depth_limited=True,
        ),
    )

    # The page as the in-place cross-links (#519 PR 3) need it: each answer
    # must be this same page, so it is served at the address its forms post
    # to. The menu tests already serve their own page at the real System
    # logs address, so this one lives at LIVE and its cross-links post there
    # (their action, the real address, is rewritten). Every kind of entry,
    # no identifier filter yet. The cross-links' answers follow: the audit
    # record's related entries and its campaign's audit records (each still
    # listing that record), a Same actor answer that no longer lists the
    # entry it was chosen from, one that lists only the bare login, from
    # which three entries above it have gone, and one that lists only the
    # first entry (#4291).
    def live(query, rows, **options):
        """``page`` with every form posting to LIVE."""
        html = page(query, rows, action=LIVE, **options)
        # Reverse the real address so this follows any move of System logs.
        # The filter form posts there too, without a fragment (#536).
        real = reverse("admin:logs")
        return html.replace(f'action="{real}#', f'action="{LIVE}#').replace(
            f'action="{real}"', f'action="{LIVE}"'
        )

    ticks = {key: "yes" for key in ("applied", "info", "warning", "error", "audit")}
    shown = LogQuery.parse(ticks)
    result[LIVE] = ("text/html", live(shown, rows, total=30))
    for path, parameters, found in (
        ("/logs-related", {"correlation": str(UUID(int=302))}, [audit[0]]),
        (
            "/logs-campaign",
            {"applied": "yes", "audit": "yes", "campaign": str(UUID(int=303))},
            [audit[0]],
        ),
        ("/logs-actor", {"actor": str(UUID(int=900))}, [operational[1]]),
        ("/logs-login-actor", {"actor": str(UUID(int=311))}, [audit[1]]),
        ("/logs-first", {"correlation": str(UUID(int=200))}, [operational[0]]),
        ("/logs-live-oldest", ticks | {"sort": "oldest"}, rows[::-1]),
        # An applied search with a Ministry and an identifier (#536): the
        # address may carry the first two only.
        (
            "/logs-searched",
            ticks
            | {"text": "lag", "ministry": "42", "correlation": str(UUID(int=302))},
            [audit[0]],
        ),
        # Sign-in activity (#953): the bare login entry alone. The page sends
        # no level then (the boxes are disabled), so Audit record alone.
        (
            "/logs-sign-in",
            {"applied": "yes", "audit": "yes", "activity": "sign_in"},
            [audit[1]],
        ),
        # ParishSoft refreshes (#953) holds operational entries, so the page
        # sends the ticked levels with it, and here Audit record unticked.
        (
            "/logs-parishsoft",
            {
                "applied": "yes",
                "info": "yes",
                "warning": "yes",
                "error": "yes",
                "activity": "parishsoft",
            },
            [operational[2]],
        ),
    ):
        result[path] = ("text/html", live(LogQuery.parse(parameters), found))
    # A first page with a Next, and the last page paging reaches as Next's
    # in-place answer: the paging limit's notice comes with it (#3134).
    result["/logs-live-long"] = ("text/html", live(shown, rows, total=120))
    result["/logs-live-depth"] = (
        "text/html",
        live(shown, rows, number=2, total=120, depth_limited=True),
    )

    # Filters the server refused at a field (#1332), as the view draws them:
    # the values sent in the form, the error at the field, and the entries
    # for no filters (the default kinds of entry). Served at LIVE's
    # addresses, so an in-place answer's forms post where the page's do.
    def refused(field, sent, *, pair=None, kind=FilterError, message=None):
        """``live`` for ``sent`` refused at ``field``, with the default rows.

        ``message`` is the refusal's words when not the field's own (nothing
        ticked under an audit-only Activity).
        """
        error = kind(field, message or FIELD_MESSAGES[field], sent, pair=pair)
        return live(LogQuery(sort=sent.sort, size=sent.size), rows, refusal=error)

    result["/logs-refused-dates"] = (
        "text/html",
        refused(
            "end",
            replace(shown, start="2026-09-20", end="2026-09-19", zone="UTC"),
            pair="start",
        ),
    )
    result["/logs-refused-none"] = (
        "text/html",
        refused("show", LogQuery(applied="yes", text="lag"), kind=NothingShown),
    )
    # Nothing ticked under an audit-only Activity: the level boxes are
    # greyed, so the summary links to Audit record.
    result["/logs-refused-none-sign-in"] = (
        "text/html",
        refused(
            "show",
            LogQuery(applied="yes", activity="sign_in"),
            kind=NothingShown,
            message=AUDIT_ONLY_MESSAGE,
        ),
    )
    result["/logs-refused-subject"] = (
        "text/html",
        refused("subject", replace(shown, subject=str(UUID(int=304))[:-1])),
    )
    # A hostile value sent back into a refused identifier stays text.
    result["/logs-refused-hostile"] = (
        "text/html",
        refused("actor", replace(shown, actor='"><script>window.__pwned = 1</script>')),
    )
    # A followed link whose days were applied in Tokyo (#536), the first
    # page of several, so its navigator has controls to press (#3134).
    result["/logs-linked-tokyo"] = (
        "text/html",
        live(
            LogQuery.parse({"start": "2026-09-01", "zone": "Asia/Tokyo"}),
            rows,
            total=30,
            linked=True,
        ),
    )
    # The three error states: a refused filter value, a refused query string
    # and an outage, which is also what a denied reader sees.
    # Each with the status its view answers, which gives its notice's level
    # (#3100): the outage's is a warning.
    errors = {
        "400": (ErrorCode.INVALID, False, 400),
        "query": (ErrorCode.INVALID, True, 400),
        "503": (ErrorCode.UNAVAILABLE, False, 503),
    }
    for name, (code, query_string, status) in errors.items():
        result[f"/logs-error-{name}"] = (
            "text/html",
            render_to_string(
                "stewardship/logs-error.html",
                context
                | {"admin_chrome": admin}
                | {
                    "message": MESSAGES[code],
                    "invalid": code is ErrorCode.INVALID and not query_string,
                    "query_string": query_string,
                    "status": status,
                },
            ),
        )
    # The error page as the view answers it: no Admin chrome, since an
    # unavailable database must not be read again to draw it.
    result["/logs-error-bare"] = (
        "text/html",
        render_to_string(
            "stewardship/logs-error.html",
            {"message": MESSAGES[ErrorCode.UNAVAILABLE], "status": 503},
        ),
    )
    # Any Admin page with the critical-events banner, whose System logs form
    # sends a From day with the browser's zone (#558).
    banner = admin | {
        "critical_count": 2,
        "critical_events": [{"label": "Source data failed checks", "count": 2}],
        "critical_since_day": "2026-09-17",
        "critical_shown": "signed",
        "critical_limit": 100,
    }
    result["/logs-critical-banner"] = (
        "text/html",
        render_to_string(
            "stewardship/logs.html",
            context
            | {"admin_chrome": banner}
            | page_context(
                LogQuery(), log_table(LogQuery(), [], through=moment, action="/logs")
            ),
        ),
    )
    # Serious entries and a recovery, each with its sentence (#633), under a
    # banner whose one problem has ended.
    detailed = [
        operational_row(
            dict(
                id=UUID(int=400 + index),
                created_at=moment - timedelta(minutes=index),
                level=level,
                event=event,
                actor_id=None,
                correlation_id=UUID(int=500),
                schema=schema,
                context=detail,
            )
        )
        for index, (level, event, schema, detail) in enumerate(DETAILED)
    ]
    for row in detailed:
        # One shared correlation, so each lists the others (#1065).
        row.update(actor=None, has_related=True, task_subject=False)
    ended = banner | {
        "critical_count": 1,
        "critical_all_ended": True,
        "critical_events": [
            {
                "label": "Scheduled work is running late",
                "count": 1,
                "ended_at": moment - timedelta(minutes=1),
            }
        ],
    }
    result["/logs-detail"] = (
        "text/html",
        render_to_string(
            "stewardship/logs.html",
            context
            | {"admin_chrome": ended}
            | page_context(
                everything,
                log_table(everything, detailed, through=moment, action="/logs"),
            ),
        ),
    )
    # Dates that arrived without a zone the server knows (#558).
    result["/logs-error-zone"] = (
        "text/html",
        render_to_string(
            "stewardship/logs-error.html",
            context
            | {"admin_chrome": admin}
            | {
                "message": ZONE_MESSAGE,
                "invalid": False,
                "query_string": False,
                "status": 400,
            },
        ),
    )
    return result
