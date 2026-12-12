"""Setup wizard status pages and the fresh status regions they poll (#1354).

The Test email page is served at its own address (SEND) with a Send another
test form, whose POST the fixture server answers with a real
Post/Redirect/Get redirect back to the same path (``POSTS``), where the page
shows the new test still being sent. The status fragments each test answers
its polls with are drawn by ``mail_status``, ``finishing_status`` and
``load_status`` from the same templates and view helpers the real views use.

Finishing setup with a failed final load is served at its real address
(LOAD_AGAIN), so its Load again form (#2506) posts where the real one does;
the fixture server answers with a Post/Redirect/Get redirect to the same
path (LOADING_AGAIN), where the final load runs again. The page's states no other
fixture draws are at addresses of their own (#3075): a credential's overdue
pickup (OPERATOR), Load again unavailable (LIMIT, CHANGED) and a recorded
cancellation (CANCELLED).
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import setup_mail_views as mail_views
from parishkit.stewardship.accounts import (
    setup_notification_views as notification_views,
)
from parishkit.stewardship.accounts.setup_mail_views import SetupMailForm
from parishkit.stewardship.accounts.setup_notification_views import (
    SetupNotificationForm,
)

from ..setup_samples import wizard as final_wizard

# Each test page as its panel is re-read once a test settles: accepted (Send
# another test and Continue) or of unknown delivery (the acknowledgement box).
SETTLED = {
    (channel, state): f"/setup-{channel}-settled-{state}"
    for channel in ("mail", "slack")
    for state in ("accepted", "delivery_unknown")
}
# A Test email page whose test of this revision was accepted, so Send another
# test is in its form, and its address once that form was sent.
SEND = "/setup-mail-send"
SENT = SEND + "?sent=1"
# Finishing setup offering Load again, and its address once Load again was
# sent (#2506).
LOAD_AGAIN = "/admin/setup/finishing"
LOADING_AGAIN = LOAD_AGAIN + "?again=1"
POSTS = {SEND: (303, SENT, ""), LOAD_AGAIN: (303, LOADING_AGAIN, "")}
OPERATOR = "/setup-finishing-operator"
LIMIT = "/setup-finishing-limit"
CHANGED = "/setup-finishing-changed"
CANCELLED = "/setup-finishing-cancelled"
# Finishing setup's status region, which its page polls.
FINISHING_STATUS = "/admin/setup/finishing?format=status"
ACCEPTED_ID = "00000000-0000-4000-8000-000000001354"
QUEUED_ID = "00000000-0000-4000-8000-000000001355"


def status_row(identity, state, created_at, *, current=True):
    """One Recent tests row, as ``setup_mail_views._items`` returns it."""
    return {
        "id": identity,
        "state": state,
        "label": str(mail_views.LABELS[state]),
        "created_at": created_at.isoformat(),
        "current": current,
    }


def mail_status(items, *, pending):
    """The Test email status fragment the page polls, for these rows."""
    return render_to_string(
        "stewardship/setup-test-status.html",
        {"items": items, "pending": pending, "empty": mail_views.EMPTY},
    )


def finishing_status(context):
    """The Finishing setup status fragment for a ``finishing_context``."""
    return render_to_string("stewardship/setup-finishing-status.html", context)


def final_load(state="failed", *, retries=0, offered="ready", phase="fetching"):
    """The final load's newest run as ``finalization_status`` reads it.

    A failed run's data was unusable, and ``offered`` is Load again's state
    for it (#2506); ``retries`` is how many times Load again ran it.
    """
    return {
        "id": uuid4(),
        "state": state,
        "phase": phase,
        "progress": None,
        "retry_sequence": retries,
        "failure": "invalid_payload" if state == "failed" else None,
        "load_again": offered if state == "failed" else None,
    }


def load_again_status(source, status_url, **changes):
    """The Finishing setup context, its credentials installed, for ``source``;
    ``changes`` replace facts of the status it is built from."""
    from parishkit.stewardship.accounts.setup_finishing import finishing

    now = datetime.now(UTC)
    installed = [
        {
            "target": target,
            "request_id": uuid4(),
            "request__state": "awaiting_ack",
            "request__cleanup_reason": "",
            "request__updated_at": now - timedelta(minutes=2),
            "consumers": 2,
            "acknowledged": 2,
        }
        for target in ("parishsoft", "google_workspace")
    ]
    status = {
        "attempt": SimpleNamespace(state="frozen", attempt_id=UUID(int=2506)),
        "checkpoint": "yaml_activated",
        "failure_code": "",
        "confirmed_at": now - timedelta(minutes=9),
        "authenticated_at": now - timedelta(minutes=10),
        "server_now": now,
        "targets": ["parishsoft", "google_workspace"],
        "credentials": installed,
        "prepared": True,
        "source": source,
    } | changes
    return status | finishing(status) | {"status_url": status_url}


def overdue_pickup():
    """The status facts of an installed ParishSoft key that one of its two
    services has not picked up in time, so the page asks for the operator."""
    return {
        "checkpoint": "validating",
        "prepared": False,
        "credentials": [
            {
                "target": "parishsoft",
                "request_id": uuid4(),
                "request__state": "awaiting_ack",
                "request__cleanup_reason": "",
                "request__updated_at": datetime.now(UTC) - timedelta(minutes=11),
                "consumers": 2,
                "acknowledged": 1,
            }
        ],
    }


def components(context, admin, now, status_url, setup_draft):
    """The Test email page before and after Send another test, each test
    page as its settled test shows it (SETTLED), and Finishing setup before
    and after Load again (LOAD_AGAIN, LOADING_AGAIN) and in the states only
    this module draws."""
    accepted = status_row(ACCEPTED_ID, "accepted", now)

    def mail_page(items, *, pending):
        """The Test email page with these rows, its test already accepted."""
        return render_to_string(
            "stewardship/setup-mail.html",
            context
            | {
                "admin_chrome": admin,
                "draft": setup_draft,
                "wizard": final_wizard("mail_test", tests=frozenset({"mail_test"})),
                "tested": True,
                "testing_recipient": "testing@example.org",
                "pending": pending,
                "unknown": False,
                "form": SetupMailForm(
                    initial={
                        "test_token": "synthetic-preview",
                        "request_key": UUID(int=1354),
                    }
                ),
                "items": items,
                "status_url": status_url,
                "empty": mail_views.EMPTY,
            },
        )

    def settled(channel, state):
        """A test page whose one test of this revision ended in ``state``."""
        row = status_row(ACCEPTED_ID, state, now)
        if channel == "slack":
            row["label"] = str(notification_views.SLACK_LABELS[state])
        data = {
            "items": [row],
            "pending": False,
            "unknown": state == "delivery_unknown",
        }
        initial = {"test_token": "synthetic-preview", "request_key": UUID(int=1)}
        if channel == "mail":
            name, extra = "setup-mail", {"testing_recipient": "testing@example.org"}
            steps = final_wizard("mail_test", tests=_tests(state, "mail_test"))
            values = mail_views.page_status(
                SetupMailForm(initial=initial), data, mail_views.EMPTY, status_url
            )
        else:
            name, extra = "setup-notification", {"channel_id": "CFIXTURE"}
            steps = final_wizard(
                "slack_test",
                slack=True,
                tests=frozenset({"mail_test"}) | _tests(state, "slack_test"),
            )
            values = mail_views.page_status(
                SetupNotificationForm(initial=initial),
                data,
                notification_views.EMPTY,
                status_url.replace("mail-test", "slack-test"),
            )
        return render_to_string(
            f"stewardship/{name}.html",
            context
            | values
            | extra
            | {"admin_chrome": admin, "draft": setup_draft, "wizard": steps},
        )

    def finishing_page(source, **changes):
        """Finishing setup's page for the final load ``source``."""
        return render_to_string(
            "stewardship/setup-cancel.html",
            context
            | {"admin_chrome": admin}
            | load_again_status(source, FINISHING_STATUS, **changes),
        )

    queued = status_row(QUEUED_ID, "queued", now + timedelta(minutes=1))
    return {
        SEND: ("text/html", mail_page([accepted], pending=False)),
        SENT: ("text/html", mail_page([queued, accepted], pending=True)),
        LOAD_AGAIN: ("text/html", finishing_page(final_load())),
        LOADING_AGAIN: (
            "text/html",
            finishing_page(final_load("queued", retries=1, phase="unspecified")),
        ),
        OPERATOR: ("text/html", finishing_page(None, **overdue_pickup())),
        LIMIT: ("text/html", finishing_page(final_load(offered="limit"))),
        CHANGED: ("text/html", finishing_page(final_load(offered="changed"))),
        CANCELLED: (
            "text/html",
            finishing_page(
                None,
                attempt=SimpleNamespace(state="expired", attempt_id=UUID(int=3075)),
            ),
        ),
    } | {
        path: ("text/html", settled(channel, state))
        for (channel, state), path in SETTLED.items()
    }


def _tests(state, step):
    """The accepted tests a stepper shows when this step's test ended in ``state``."""
    return frozenset({step}) if state == "accepted" else frozenset()
