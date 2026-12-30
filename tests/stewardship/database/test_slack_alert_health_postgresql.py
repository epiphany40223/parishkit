"""A Slack alert that failed, as the web login reads it (#3457).

One fact, read in the statement Home already runs: the newest finished Slack
alert's task, while it failed with the channel and bot token now in use.
Each state is opened on the real pages: Home's count, System health's
sentence and Integrations' badge, under the web's own grants.
"""

import json
import re
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from parishkit.stewardship.accounts import family_maintenance, integration_selection
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.configuration_requests import record_request
from parishkit.stewardship.accounts.request_patch import credential_request_schema
from parishkit.stewardship.jobs.models import TaskRun, TaskRunEvent
from parishkit.stewardship.jobs.operational_slack_storage import TASK_TYPE
from parishkit.stewardship.system_health import SLACK_FAILURE, _facts

from .auth_builders import signed_in, unguarded
from .task_logins import web_login
from .test_integration_states_postgresql import changed, store  # noqa: F401
from .test_system_health_postgresql import PAGE, home_count, listed

pytestmark = pytest.mark.django_db(transaction=True)
KIND = "slack_alert_failed"
TILE = "/admin/system/health/#health-version"
SAYS = "The newest alert to Slack failed at"


def alert(state, *, ended=None, tried=None):
    """One Slack alert's task in ``state``; only a superuser may seed one.

    It ended now, or at ``ended``; ``tried`` is when its last try began,
    for an alert with that event.
    """
    identifier = uuid4()
    now = timezone.now()
    claim = {"worker_id": uuid4(), "heartbeat_at": now, "lease_expires_at": now}
    with unguarded():
        TaskRun.objects.create(
            id=identifier,
            root_id=identifier,
            task_type=TASK_TYPE,
            domain_request_id=uuid4(),
            state=state,
            **(claim if state == "running" else {}),
        )
        if ended is not None:
            TaskRun.objects.filter(pk=identifier).update(updated_at=ended)
        if tried is not None:
            TaskRunEvent.objects.create(
                run_id=identifier,
                created_at=tried,
                version=2,
                state="running",
                action="claim",
                attempt=1,
                fence=1,
                not_before=tried,
                progress_current=0,
                progress_total=0,
            )
    return identifier


def slack(store):  # noqa: F811
    """The applied Slack record."""
    (found,) = [
        item
        for item in store.active().document()["sections"]["integrations"]
        if item["values"]["kind"] == "slack"
    ]
    return found


def apply(store, operation, **fields):  # noqa: F811
    """Apply one change of the integrations, as the installer does.

    A new token travels in the credential format; its installation receipt is
    the key handoff's business, so ``unchecked_tokens`` stubs that check.
    """
    keyed = fields.get("values", {}).get("credential_fingerprint")
    version = store.active()
    schema = credential_request_schema(version.document())
    receipt = record_request(
        base_digest=version.digest,
        patch=[{"operation": operation, "section": "integrations", **fields}],
        actor_id=uuid4(),
        request_key=uuid4(),
        correlation_id=uuid4(),
        **({"request_schema": schema} if keyed else {}),
    )
    result = install_request(
        store, request_id=receipt.request_id, correlation_id=uuid4()
    )
    assert result.state == "applied"


@pytest.fixture
def unchecked_tokens(monkeypatch):
    """Let a token be selected without its installer's receipt."""
    monkeypatch.setattr(
        integration_selection, "validate_installation", lambda *a, **k: None
    )


def update(store, **values):  # noqa: F811
    """Change the applied Slack record's ``values``."""
    apply(store, "update", id=slack(store)["id"], values=values)


def failing(browser):
    """Whether the pages say Slack alerts fail: all three, or none.

    Returns the task System health links, or None.
    """
    with web_login():
        home = browser.get("/admin/").content.decode()
        page = browser.get(PAGE).content.decode()
    said = KIND in listed(page)
    assert (SAYS in page) is said
    # Home counts it, as a warning, and leaves the sentence to the page.
    assert SAYS not in home
    assert home_count(home) == ((1, "Warning") if said else None)
    expected = {"slack": ("attention", TILE)} if said else {}
    assert changed(browser) == expected
    if not said:
        return None
    item = page[page.index(f'data-problem="{KIND}"') :]
    item = item[: item.index("</li>")]
    assert 'href="/admin/system/integrations/slack/"' in item
    return re.search(r"/admin/system/background/([0-9a-f-]{36})/", item)[1]


def test_each_state_of_the_newest_alert(store):  # noqa: F811
    """It starts when the newest finished alert failed, whether Slack refused
    it or never answered, and ends when a later one arrives."""
    browser, _ = signed_in()
    assert failing(browser) is None  # No alert yet.
    alert("succeeded")
    assert failing(browser) is None
    failed = alert("failed")
    assert failing(browser) == str(failed)
    # The task the sentence links says so too.
    with web_login():
        task = browser.get(f"/admin/system/background/{failed}/").content
    assert b"Posting system alerts to Slack" in task and b"This task failed" in task
    # One on its way, or cancelled, settles nothing.
    for state in ("queued", "running", "retry_wait", "cancelled"):
        alert(state)
        assert failing(browser) == str(failed), state
    alert("succeeded")
    assert failing(browser) is None
    # Failing again is a new failure.
    again = alert("failed")
    assert failing(browser) == str(again)


@pytest.mark.parametrize(
    "values",
    [
        {"settings": {"channel_id": "C456"}},
        {"credential_fingerprint": "e" * 64},
    ],
    ids=["channel", "token"],
)
def test_a_new_channel_or_token_ends_it(store, unchecked_tokens, values):  # noqa: F811
    """The failure says nothing of the new setting, but still does of the old
    one if it is put back. An alert that fails with the new setting is a new
    problem."""
    before = {name: slack(store)["values"][name] for name in values}
    browser, _ = signed_in()
    failed = alert("failed")
    assert failing(browser) == str(failed)
    update(store, **values)
    assert failing(browser) is None
    update(store, **before)
    assert failing(browser) == str(failed)
    update(store, **values)
    later = alert("failed")
    assert failing(browser) == str(later)


def test_the_last_alert_to_finish_decides(store):  # noqa: F811
    """Not the last one raised; and the time shown is its task's end."""
    early = timezone.now()
    late = early + timedelta(seconds=1)
    older = alert("failed", ended=late)
    alert("succeeded", ended=early)
    with web_login():
        found = _facts().slack_failure
    assert (found.task_id, found.at) == (str(older), late)
    alert("failed", ended=early)
    alert("succeeded", ended=late + timedelta(seconds=1))
    with web_login():
        assert _facts().slack_failure is None


def test_a_change_during_the_last_try_is_not_blamed(store):  # noqa: F811
    """An alert sent to the old channel can fail after the new one is set."""
    browser, _ = signed_in()
    tried = timezone.now()
    update(store, settings={"channel_id": "C456"})
    alert("failed", tried=tried)
    assert failing(browser) is None
    again = alert("failed", tried=timezone.now())
    assert failing(browser) == str(again)


def test_another_settings_change_keeps_it(store):  # noqa: F811
    """Only the channel and the token answer for the failure."""
    browser, _ = signed_in()
    failed = alert("failed")
    (mail,) = [
        item
        for item in store.active().document()["sections"]["integrations"]
        if item["values"]["kind"] == "google_workspace"
    ]
    apply(
        store,
        "update",
        id=mail["id"],
        values={"settings": {"delegated_email": "other@example.org"}},
    )
    assert failing(browser) == str(failed)


def test_slack_removed_ends_it(store, unchecked_tokens):  # noqa: F811
    """Slack not set up has no problem, not even an alert's that gave up once
    it was removed, which says nothing of Slack set up again."""
    browser, _ = signed_in()
    alert("failed")
    saved = slack(store)
    apply(store, "remove", id=saved["id"])
    with web_login():
        home = browser.get("/admin/").content.decode()
        page = browser.get(PAGE).content.decode()
    assert home_count(home) is None and KIND not in listed(page)
    assert changed(browser) == {"slack": ("unset", None)}
    alert("failed")
    assert changed(browser) == {"slack": ("unset", None)}
    apply(store, "add", id=saved["id"], values=saved["values"])
    assert failing(browser) is None


def test_home_costs_the_same_while_it_holds(store, monkeypatch):  # noqa: F811
    """The fact rides on the statement Home already runs (query budget)."""
    # Held, so that its three-second expiry never falls between two counts.
    monkeypatch.setattr(family_maintenance, "CACHE_SECONDS", 3600)
    browser, _ = signed_in()

    def count():
        """How many statements one Home view runs under the web login."""
        with web_login(), CaptureQueriesContext(connection) as queries:
            assert browser.get("/admin/").status_code == 200
        return len(queries)

    # A task that failed earlier, because Home asks one thing more then
    # (#4415); the newest alert arrived.
    alert("failed", ended=timezone.now() - timedelta(hours=1))
    alert("succeeded")
    assert not failing(browser)
    count()  # Fill per-process caches first.
    healthy = count()
    alert("failed")
    assert failing(browser)
    assert count() == healthy


def nodes(plan):
    """Every node of an ``EXPLAIN`` plan."""
    yield plan
    for child in plan.get("Plans", ()):
        yield from nodes(child)


def test_the_read_never_walks_the_task_history(store):  # noqa: F811
    """Home runs it on every view, beside tens of thousands of newer tasks:
    an index ordered by end, read back to the last alert, is a walk too."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO stewardship_task_run (id,root_id,correlation_id,"
            "version,retry_sequence,task_type,domain_request_id,state,action,"
            "updated_at) SELECT u,u,u,1,0,kind,u,'succeeded','complete',ended "
            "FROM (SELECT md5('pk3457-'||n)::uuid u,"
            "CASE WHEN n<=400 THEN 'operational_slack' "
            "ELSE 'outbox_delivery' END kind,"
            "now()-interval '90 days'+n*interval '4 minutes' ended "
            "FROM generate_series(1,30000) n) made"
        )
        cursor.execute("ANALYZE stewardship_task_run")
    with web_login(), connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) SELECT {SLACK_FAILURE}")
        found = cursor.fetchone()[0]
    found = json.loads(found) if isinstance(found, str) else found
    reads = [
        node
        for node in nodes(found[0]["Plan"])
        if node.get("Relation Name") == "stewardship_task_run"
    ]
    assert reads
    for node in reads:
        seen = node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
        # The alerts alone, a few hundred in years.
        assert seen * node["Actual Loops"] <= 400, node
