"""``pk-stewardship update-notice``, without a database or provider (#3590).

What it takes, what it says, how it ends and what its row is left saying. The
row, the login's rights and the other messages it must leave alone are in
``database/test_update_notice_postgresql.py``.
"""

import io
import json
import logging
import signal
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import (
    cli,
    observability,
    operational_delivery_process,
    service_boundaries,
    update_notice,
)
from parishkit.stewardship.campaigns.domain import SystemMode
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.operational_content import (
    AlertPhase,
    IncidentKind,
    IncidentLevel,
    OperationalAlert,
    render_alert,
)
from parishkit.stewardship.jobs.operational_payload import alert_payload, decode_alert
from parishkit.stewardship.jobs.update_facts import (
    CAUSE_LIMIT,
    OUTCOMES,
    UpdateFacts,
    plain_cause,
)
from parishkit.stewardship.jobs.update_notice_models import LEASE
from parishkit.stewardship.operational_delivery import OperationalSlack
from parishkit.stewardship.provider_checks import ProviderCheckDrainFailure
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.runtime_paths import RuntimeLayout
from parishkit.stewardship.update_notice import (
    Answer,
    Stopped,
    Telling,
    execute_update_notice,
    limited,
    read_facts,
)

from .test_service_boundaries import Mount, configured

RUN = "0123456789abcdef"
GIVEN = {
    "run": RUN,
    "outcome": "failed",
    "running": "stewardship-v1.61.0",
    "target": "stewardship-v1.62.0",
    "cause": "The database did not answer in time.",
    "site_down": True,
}
FACTS = UpdateFacts(RUN, "failed", "1.61.0", "1.62.0", True, GIVEN["cause"])
ACCEPTED, UNKNOWN = DeliveryOutcome.ACCEPTED, DeliveryOutcome.UNKNOWN


def stream(value):
    """Standard input holding ``value``: bytes as they are, else as JSON."""
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    return io.BytesIO(raw)


def alert(facts=FACTS, **changes):
    """The alert the command makes of ``facts``."""
    instant = datetime(2054, 10, 2, 7, 5, tzinfo=UTC)
    return OperationalAlert(
        **{
            "incident_id": uuid4(),
            "kind": IncidentKind.UPDATE_FAILED,
            "level": IncidentLevel.CRITICAL,
            "phase": AlertPhase.OPENED,
            "mode": SystemMode.TESTING,
            "first_seen": instant,
            "observed_at": instant,
            "occurrences": 1,
            "timezone": "America/New_York",
            "date_format": "us_long",
            "update": facts,
        }
        | changes
    )


# What it takes.


def test_the_facts_are_read_as_the_updater_has_them():
    """Tags become versions; whatever is not known is null."""
    assert read_facts(stream(GIVEN)) == FACTS
    unknown = GIVEN | {"running": None, "target": None, "cause": None}
    assert read_facts(stream(unknown)) == UpdateFacts(RUN, "failed", None, None, True)


@pytest.mark.parametrize("cause", ["", " ", "/"])
def test_a_cause_that_says_nothing_is_left_out(cause):
    """It is no reason to tell nobody."""
    assert read_facts(stream(GIVEN | {"cause": cause})) == replace(FACTS, cause=None)


@pytest.mark.parametrize(
    "value",
    [
        b"",
        b"{",
        b"\xff",
        [GIVEN],
        {key: value for key, value in GIVEN.items() if key != "cause"},
        GIVEN | {"to": "admin@example.org"},
        json.dumps(GIVEN).replace("{", '{"run": "ffffffffffffffff", ').encode(),
        GIVEN | {"run": "0123456789ABCDEF"},
        GIVEN | {"run": RUN + "\n"},
        GIVEN | {"run": 123},
        GIVEN | {"outcome": "done"},
        GIVEN | {"outcome": ["failed"]},
        GIVEN | {"running": "1.61.0"},
        GIVEN | {"target": "stewardship-v1.62"},
        GIVEN | {"target": "sync-v1.62.0"},
        GIVEN | {"site_down": "yes"},
        GIVEN | {"site_down": 1},
        GIVEN | {"cause": {"text": "x"}},
        GIVEN | {"cause": "x" * update_notice.MAX_INPUT},
    ],
)
def test_any_other_input_is_refused_and_not_quoted(value):
    """Exactly these fields, once each, in these forms."""
    with pytest.raises(ValueError) as refused:
        read_facts(stream(value))
    if not isinstance(refused.value, (json.JSONDecodeError, UnicodeDecodeError)):
        assert "example.org" not in str(refused.value)


@pytest.mark.parametrize(
    "text",
    [
        "The database did not answer in time.",
        "The update to v1.62.0 stopped at 03:15, after 240 seconds (its limit).",
        "PostgreSQL said: not yet - the pre-upgrade backup isn't done!",
    ],
)
def test_plain_words_of_a_cause_are_kept(text):
    """Words, numbers, times and versions, with their punctuation."""
    assert plain_cause(text) == text


@pytest.mark.parametrize(
    "secret",
    [
        "admin@example.org",
        "<admin@example.org>,",
        "https://example.org/a?token=b",
        "www.example.org",
        "192.0.2.10",
        "192.0.2.10:5432",
        "2001:db8::1",
        "/opt/parishkit/credentials/slack",
        "password=hunter",
        "POSTGRES_PASSWORD",
        "xoxb-12345-abcde",
        "aGVsbG8gd29ybGQ",
        "0123456789abcdef0123456789abcdef",
        "555-0100",
        "<b>bold</b>",
        "\u202eevil",
    ],
)
def test_nothing_else_of_a_cause_is_kept(secret):
    """Marked where it stood, so that the reader looks at the server's log."""
    kept = plain_cause(f"The step {secret} {secret} failed")
    assert kept == "The step [...] failed"
    assert plain_cause(secret) is None


def test_a_long_cause_is_cut_at_a_word_and_stays_as_it_is():
    """The private helper checks it by the same rule, so a second pass over
    any result must change nothing."""
    for text in ("word " * 500, "two words " * 40, "a/b word " * 200, "ab " * 99):
        kept = plain_cause(text)
        assert len(kept) <= CAUSE_LIMIT and plain_cause(kept) == kept
    assert plain_cause("word " * 500).endswith("word [...]")
    assert plain_cause("one\n\ttwo\x00 three") == "one [...] three"


# What it says.


def test_the_mail_says_what_happened_and_what_to_do():
    """Once for a site that is down, with the parish's own time."""
    body = render_alert(alert())
    title = "Stewardship is not working after an update"
    assert body.subject == f"[TESTING] CRITICAL: {title}"
    assert body.text.startswith(title + "\n\n")
    assert "Call your IT person at once." in body.text
    assert body.text.split("\n\n")[2].splitlines() == [
        "Status: CRITICAL",
        "Deployment mode: Testing",
        "Site: Not working",
        "What happened: The update failed",
        "Cause: The database did not answer in time.",
        "Version before: 1.61.0",
        "Version to install: 1.62.0",
        "Time: October 2, 2054 at 3:05 AM EDT",
        f"Update run: {RUN}",
    ]
    assert "<dt>Cause</dt><dd>The database did not answer in time.</dd>" in body.html


def test_a_site_that_works_is_not_called_down():
    """The portal's own words, and only the facts that are known."""
    facts = UpdateFacts(RUN, "refused", None, None, False)
    body = render_alert(alert(facts))
    assert body.subject.endswith("The server could not update Stewardship")
    assert "Site: Running\nWhat happened: The update did not start\nTime:" in body.text
    assert not any(word in body.text for word in ("None", "Cause", "Version"))


def test_a_run_refused_while_the_site_is_down_names_the_update_before_it():
    """That one was killed outright, so this run tells in its place."""
    body = render_alert(alert(replace(FACTS, outcome="refused")))
    said = "What happened: An earlier update did not finish, so this one did not start"
    assert said in body.text and "Site: Not working" in body.text


@pytest.mark.parametrize("outcome", OUTCOMES)
def test_the_facts_cross_the_private_pipe_and_are_checked_again(outcome):
    """As the helper that sends the mail reads them."""
    sent = alert(replace(FACTS, outcome=outcome))
    payload = json.loads(json.dumps(alert_payload(sent)))
    assert decode_alert(payload) == sent
    for change in (
        {"cause": "Write to admin@example.org"},
        {"run": "x"},
        {"outcome": "done"},
        {"running": "v1"},
        {"site_down": None},
        {"more": 1},
    ):
        with pytest.raises(ValueError, match="Invalid operational alert payload"):
            decode_alert(payload | {"update": payload["update"] | change})
    with pytest.raises(ValueError, match="Invalid operational alert payload"):
        decode_alert(payload | {"update": None})


def test_every_other_alert_is_as_it_was():
    """No other kind, and no end of one, can carry an update's facts."""
    assert "update" not in alert_payload(alert(None))
    for change in (
        {"kind": IncidentKind.TASK_FAILED},
        {"phase": AlertPhase.RESOLVED},
        {"update": {"run": RUN}},
    ):
        with pytest.raises(ValueError):
            alert(**change)


def test_no_cause_goes_to_slack():
    """Full free text never does, checked or not."""
    with pytest.raises(ValueError, match="never goes to Slack"):
        OperationalSlack(uuid4(), "C123", alert())
    quiet = OperationalSlack(uuid4(), "C123", alert(replace(FACTS, cause=None)))
    assert "Cause" not in quiet.message()["text"]


# How it ends.


@pytest.fixture
def ready(monkeypatch):
    """An admitted command whose work is a stand-in: ``work`` is called with
    the facts, and returns the answer or raises."""
    state = SimpleNamespace(work=lambda facts: Answer(0, "x"), events=[])
    monkeypatch.setattr(update_notice, "configure_logging", lambda: None)
    monkeypatch.setattr(update_notice, "load_deployment", lambda path: "deployment")
    monkeypatch.setattr(service_boundaries, "admit_update_notice", lambda config: None)
    monkeypatch.setattr(
        "parishkit.stewardship.runtime_web.admit_lifecycle_mounts", lambda config: None
    )
    monkeypatch.setattr(
        update_notice, "_tell", lambda config, facts, slack: state.work(facts)
    )
    monkeypatch.setattr(
        update_notice, "emit", lambda event, **values: state.events.append(values)
    )
    monkeypatch.setattr(
        update_notice,
        "emit_failure",
        lambda error, **values: state.events.append(type(error).__name__),
    )
    return state


def command(value=GIVEN, config="deployment.yaml"):
    """Run the command on ``value``."""
    return execute_update_notice(SimpleNamespace(config=config), stdin=stream(value))


@pytest.mark.parametrize(
    ("status", "word"),
    [(0, "sent"), (3, "undelivered"), (4, "already told"), (5, "unconfirmed")],
)
def test_the_exit_status_and_its_one_line(ready, capsys, status, word):
    """What the hook is told."""
    seen = []
    ready.work = lambda facts: seen.append(facts) or Answer(status, "why")
    assert command() == status
    assert capsys.readouterr() == (f"{word}: why.\n", "")
    assert seen == [FACTS]


def test_input_that_is_refused_never_reaches_the_work(ready, capsys):
    """And neither its line nor the log holds any of it."""
    ready.work = lambda facts: pytest.fail("worked")
    assert command(GIVEN | {"cause": 1, "run": "admin@example.org"}) == 2
    assert command(config=None) == 2
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2 and all(line.startswith("refused: ") for line in out)
    assert ready.events == ["ValueError", "ConfigError"]


def test_a_wrong_container_is_refused(ready, capsys, monkeypatch):
    """The same call would be refused again."""

    def refuse(config):
        raise ConfigError("Service contains an unrecognized mount.")

    monkeypatch.setattr(service_boundaries, "admit_update_notice", refuse)
    assert command() == 2
    assert capsys.readouterr().out.startswith("refused: ")


def test_work_that_fails_is_undelivered(ready, capsys):
    """A database that does not answer may answer the next time."""

    def fail(facts):
        raise ConnectionError("password=hunter")

    ready.work = fail
    assert command() == 3
    out, err = capsys.readouterr()
    assert out == "undelivered: the command could not do its work; its log says why.\n"
    assert "hunter" not in err and ready.events == ["ConnectionError"]


@pytest.mark.parametrize("number", update_notice.SIGNALS)
def test_a_signal_is_undelivered(ready, capsys, number):
    """In the same form, whichever it is."""
    ready.work = lambda facts: signal.raise_signal(number)
    before = signal.getsignal(number)
    assert command() == 3
    assert capsys.readouterr().out.startswith("undelivered: ")
    assert signal.getsignal(number) is before
    assert ready.events == []


def test_the_limit_is_logged_with_what_it_is_and_how_long_it_took(
    ready, capsys, monkeypatch
):
    """Whatever the command waits for; the alarm is raised by hand here."""
    alarms = []
    monkeypatch.setattr(signal, "alarm", alarms.append)
    ready.work = lambda facts: signal.raise_signal(signal.SIGALRM)
    assert command() == 3
    assert capsys.readouterr().out.startswith("undelivered: ")
    assert alarms == [update_notice.LIMIT_SECONDS, 0]
    assert ready.events == [
        {
            "level": logging.ERROR,
            "timeout": "update_notice",
            "limit_seconds": update_notice.LIMIT_SECONDS,
            "elapsed_seconds": 0,
        }
    ]


def test_the_process_log_takes_the_limits_name(caplog):
    """The real line, not the stand-in."""
    caplog.set_level(logging.ERROR)
    with pytest.raises(Stopped), limited(9, signals=True):
        signal.raise_signal(signal.SIGALRM)
    assert caplog.records


def test_the_limits_fit_in_the_hooks_and_in_the_rows():
    """HT-R-035's five minutes, and a lease that outlasts the command."""
    whole = update_notice.LIMIT_SECONDS + update_notice.SETTLE_SECONDS
    assert whole < 300 and whole < LEASE.total_seconds()


def test_it_starts_as_mail_dispatch_beside_the_running_services(monkeypatch):
    """The shared lease first, then the database, then who it is there; a login
    that is not mail dispatch's own never gets to tell."""
    config, _ = configured(ServiceRole.MAIL_DISPATCH)
    steps = []

    class Lease:
        def __init__(self, path, *, offline):
            steps.append((path.name, offline))

        def __enter__(self):
            steps.append("held")

        def __exit__(self, *error):
            steps.append("released")

    def step(name):
        return lambda given: steps.append((name, given is config))

    package = "parishkit.stewardship."
    monkeypatch.setattr(package + "startup_interlock.StartupLease", Lease)
    monkeypatch.setattr(package + "runtime_database.await_database", step("wait"))
    monkeypatch.setattr(
        package + "operator_commands.configure_operator_database", step("connect")
    )
    identity = package + "accounts.credential_database._identity"
    monkeypatch.setattr(identity, steps.append)
    monkeypatch.setattr(
        update_notice,
        "Telling",
        lambda *given, slack: SimpleNamespace(
            run=lambda: steps.append("told") or (*given, slack)
        ),
    )
    assert update_notice._tell(config, FACTS, "slack") == (config, FACTS, "slack")
    before = [
        (RuntimeLayout(config).interlock.name, False),
        "held",
        ("wait", True),
        ("connect", True),
        "pk_stewardship_mail_dispatch",
    ]
    assert steps == [*before, "told", "released"]

    def refuse(expected):
        raise ConfigError("Another login.")

    steps.clear()
    monkeypatch.setattr(identity, refuse)
    with pytest.raises(ConfigError, match="Another login"):
        update_notice._tell(config, FACTS, None)
    assert steps == [*before[:-1], "released"]


def test_the_command_takes_its_configuration_alone(monkeypatch):
    """Everything else comes on standard input."""
    monkeypatch.setattr(update_notice, "execute_update_notice", lambda args: args)
    assert cli.main(["update-notice", "--config", "x.yaml"]).config == Path("x.yaml")
    with pytest.raises(SystemExit) as refused:
        cli.main(["update-notice", "--config", "x.yaml", "--reason", "x"])
    assert refused.value.code == 2


# What it sends, and what its row is left saying.


@pytest.fixture
def telling(monkeypatch):
    """A command whose row was just made, with fake providers: ``mails`` and
    ``slacks`` are the results to come, a function among them called."""
    told = Telling(None, FACTS)
    told.sent, told.states, told.mails, told.slacks = [], [], [], []
    told.slept, told.admins = [], 2

    def submit(kind, results, wrap):
        def send(candidate, *given, seconds, check):
            assert seconds == update_notice.SEND_SECONDS and check() is None
            told.sent.append(kind if kind == "slack" else given[1])
            result = results.pop(0)
            return wrap(result() if callable(result) else result)

        return send

    monkeypatch.setattr(
        operational_delivery_process,
        "submit_operational_mail",
        submit("mail", told.mails, lambda status: SimpleNamespace(status=status)),
    )
    monkeypatch.setattr(
        operational_delivery_process,
        "submit_operational_slack",
        submit("slack", told.slacks, lambda outcome: outcome),
    )
    monkeypatch.setattr(update_notice.time, "sleep", told.slept.append)
    monkeypatch.setattr(update_notice, "emit_failure", lambda error, **kwargs: None)

    def begin():
        told.mine, told.recipients = True, told.admins
        jobs = [
            partial(told._mail, b"key", {}, f"admin {number}")
            for number in range(told.admins)
        ]
        jobs.insert(1, partial(told._slack, b"key", "message"))
        return None, jobs

    told._begin, told._end = begin, told.states.append
    return told


def test_everyone_is_told_once(telling):
    """The row says so from the first message on."""
    telling.mails[:] = [Status.ACCEPTED] * 2
    telling.slacks[:] = [ACCEPTED]
    answer = telling.run()
    assert answer == Answer(0, "2 of 2 Administrators by email, and Slack")
    assert telling.sent == ["admin 0", "slack", "admin 1"]
    assert telling.states == ["sent"] and telling.slept == []


def test_what_certainly_did_not_go_is_tried_once_more(telling):
    """And nothing else: not what was refused for good."""
    telling.mails[:] = [Status.TRANSIENT, Status.PERMANENT, Status.ACCEPTED]
    telling.slacks[:] = [DeliveryOutcome.NOT_SENT] * 2
    assert telling.run() == Answer(0, "1 of 2 Administrators by email")
    assert telling.sent == ["admin 0", "slack", "admin 1", "admin 0", "slack"]
    assert telling.slept == [update_notice.RETRY_SECONDS]


def test_nothing_that_went_is_undelivered(telling):
    """The same run may then be told again."""
    telling.mails[:] = [Status.TRANSIENT] * 4
    telling.slacks[:] = [DeliveryOutcome.NOT_SENT] * 2
    assert telling.run().status == 3
    assert telling.states == ["undelivered"]


def test_what_may_have_arrived_is_not_sent_again_now(telling):
    """And the hook learns that nobody is known to have been told."""
    telling.mails[:] = [Status.UNKNOWN] * 2
    telling.slacks[:] = [UNKNOWN]
    answer = telling.run()
    assert answer.status == 5 and "nobody is known to have been told" in answer.detail
    assert len(telling.sent) == 3 and telling.states == ["unknown"]


def test_a_fault_that_waiting_does_not_mend_stops_the_mail_alone(telling):
    """A refused key would be refused for everyone; Slack has its own."""
    telling.mails[:] = [Status.SYSTEMIC]
    telling.slacks[:] = [ACCEPTED]
    assert telling.run() == Answer(0, "0 of 2 Administrators by email, and Slack")
    assert telling.sent == ["admin 0", "slack"]


def test_a_mail_provider_that_does_not_answer_stops_the_mail(telling):
    """After three in a row, so that eight Administrators of thirty seconds
    each do not use up the time; and Slack did not wait for them."""
    telling.admins = 8
    telling.mails[:] = [Status.UNAVAILABLE, Status.UNKNOWN, Status.UNAVAILABLE]
    telling.slacks[:] = [ACCEPTED]
    assert telling.run() == Answer(0, "0 of 8 Administrators by email, and Slack")
    assert telling.sent == ["admin 0", "slack", "admin 1", "admin 2"]


def test_an_answer_starts_the_count_again(telling):
    """One address refused shows that the provider is there."""
    telling.admins = 5
    telling.mails[:] = [Status.UNKNOWN] * 2 + [Status.PERMANENT] + [Status.UNKNOWN] * 2
    telling.slacks[:] = [ACCEPTED]
    assert telling.run().status == 0 and len(telling.sent) == 6


def test_slack_comes_straight_after_the_first_email(monkeypatch, tmp_path, settings):
    """And first of all where no email can be sent."""
    settings.STEWARDSHIP_PUBLIC_ORIGIN = "https://stewardship.parish.example"
    route = SimpleNamespace(
        admins=("a@example.org", "b@example.org", "c@example.org"),
        mode=SystemMode.TESTING,
        configuration_id=uuid4(),
        sender="parish@example.org",
        reply_to="office@example.org",
        slack_channel="C123",
    )
    routing = "parishkit.stewardship.jobs.operational_routing."
    monkeypatch.setattr(routing + "current_routing", lambda store: route)
    clock = ("America/New_York", "us_long")
    monkeypatch.setattr(routing + "parish_clock", lambda configuration: clock)
    monkeypatch.setattr(
        "parishkit.stewardship.accounts.branding_context.active_palette",
        lambda: "purple",
    )
    monkeypatch.setattr(
        "parishkit.stewardship.sender_name.configured_sender_name", lambda given: "P"
    )
    installed = {"google_workspace": (b"key", {}), "slack": (b"key", {})}
    monkeypatch.setattr(
        update_notice, "_installed", lambda kind, path, route: installed.get(kind)
    )
    config = SimpleNamespace(paths={"authority": tmp_path}, secrets={})

    def order():
        telling = Telling(config, FACTS)
        jobs = telling._jobs(datetime(2054, 10, 2, 7, 5, tzinfo=UTC))
        # Read with the rest, for the emails drawn once nothing is read (#3012).
        assert telling.palette == "purple"
        # No link, although the address is known: the site may be down (#3766).
        assert all(job.args[-1].origin is None for job in jobs)
        return [job.func.__name__ for job in jobs]

    assert order() == ["_mail", "_slack", "_mail", "_mail"]
    del installed["google_workspace"]
    assert order() == ["_slack"]


def test_each_send_that_fails_is_logged(telling, monkeypatch, caplog):
    """By channel and closed word, with the time it took and a limit that was
    reached. The log is the only place that says why nobody was told."""
    now = [0.0]
    monkeypatch.setattr(
        update_notice,
        "time",
        SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: None),
    )

    def slow():
        now[0] += 30.2
        return Status.UNKNOWN

    telling.admins = 4
    telling.mails[:] = [slow, Status.TRANSIENT, Status.PERMANENT, Status.ACCEPTED]
    telling.mails += [Status.SYSTEMIC]
    telling.slacks[:] = [DeliveryOutcome.NOT_SENT, UNKNOWN]
    caplog.set_level(logging.INFO)
    assert telling.run().status == 0
    lines = [
        json.loads(observability.SafeJsonFormatter().format(record))
        for record in caplog.records
    ]
    logged = [
        (
            line["message"],
            line["level"],
            line["extra"]["notice_failure"],
            line["extra"].get("limit_seconds"),
            line["extra"]["elapsed_seconds"],
        )
        for line in lines
    ]
    assert logged == [
        ("task_failed", "ERROR", *rest)
        for rest in (
            ("email_delivery_unknown", 30, 30),
            ("slack_not_sent", None, 0),
            ("email_transient", None, 0),
            ("email_permanent", None, 0),
            ("slack_delivery_unknown", None, 0),
            ("email_systemic", None, 0),
        )
    ]


def test_the_words_for_a_send_that_failed_are_closed():
    """Every answer of both helpers but "accepted", and nothing else."""
    words = {f"email_{status.value}" for status in Status}
    words |= {f"slack_{outcome.value}" for outcome in DeliveryOutcome}
    assert words - {"email_accepted", "slack_accepted"} == observability.NOTICE_FAILURES
    with pytest.raises(ValueError, match="reviewed words"):
        observability.emit(observability.Event.TASK_FAILED, notice_failure="a@b.org")


def stop():
    """A signal, while the private helper sends."""
    raise Stopped


def stuck():
    """A private helper that the system could not stop."""
    raise ProviderCheckDrainFailure


@pytest.mark.parametrize("end", [stop, stuck])
def test_a_command_stopped_in_the_middle_leaves_the_truth(telling, end):
    """Told once somebody was; otherwise the message it was sending may have
    arrived."""
    telling.mails[:], telling.slacks[:] = [Status.ACCEPTED], [end]
    assert telling.run().status == 0
    assert telling.states == ["sent"] and len(telling.sent) == 2
    telling.mails[:], telling.told["email"], telling.states[:] = [end], 0, []
    assert telling.run().status == 5
    assert telling.states == ["unknown"]


def test_a_signal_as_the_answer_is_noted_does_not_say_undelivered(telling):
    """Between the provider's "accepted" and the count of it: the message went,
    so the same run must not be told again at once."""

    class Interrupted(dict):
        def __setitem__(self, channel, count):
            stop()

    telling.told = Interrupted(telling.told)
    telling.mails[:] = [Status.ACCEPTED]
    assert telling.run().status == 5
    assert telling.states == ["unknown"]


def test_a_command_stopped_between_messages_is_undelivered(telling, monkeypatch):
    """Nothing was on its way."""
    telling.mails[:] = [Status.UNAVAILABLE] * 2
    telling.slacks[:] = [DeliveryOutcome.NOT_SENT]
    monkeypatch.setattr(update_notice.time, "sleep", lambda seconds: stop())
    assert telling.run().status == 3
    assert telling.states == ["undelivered"]


def test_a_command_without_the_row_writes_no_end(telling):
    """It may be another command's, which is telling the same run."""
    telling._begin = stop
    assert telling.run().status == 3
    assert telling.states == [] and telling.sent == []


def test_a_row_that_could_not_be_written_is_written_at_the_end(telling):
    """The message went; that is what counts."""
    failures = [OSError()]

    def end(state):
        if failures:
            raise failures.pop()
        telling.states.append(state)

    telling._end = end
    telling.mails[:] = [Status.ACCEPTED, Status.PERMANENT]
    telling.slacks[:] = [UNKNOWN]
    assert telling.run().status == 0
    assert telling.states == ["sent"]


def test_a_signal_does_not_keep_the_row_from_its_end(telling):
    """The container is being stopped, with ten seconds left."""

    def end(state):
        signal.raise_signal(signal.SIGTERM)
        telling.states.append(state)

    telling._end = end
    telling.mails[:] = [Status.PERMANENT] * 2
    telling.slacks[:] = [UNKNOWN]
    assert telling.run().status == 5
    assert telling.states == ["unknown"]


# What an earlier command for the same run leaves to a later one.


@pytest.mark.parametrize(
    ("state", "ended", "began", "status"),
    [
        ("sent", 47, 48, 4),
        ("sending", 0.05, 0.05, 4),
        ("undelivered", 0.05, 0.05, None),
        ("undelivered", 47, 48, None),
        # Killed outright, or the provider's answer was lost: an hour, a day.
        ("sending", 0.1, 0.1, 5),
        ("sending", 1.1, 1.1, None),
        ("unknown", 0.9, 1, 5),
        ("unknown", 1.1, 1.2, None),
        ("unknown", 1.1, 23.9, None),
        ("unknown", 1.1, 24.1, 5),
        # The clock ran ahead then, and has been put right since.
        ("sending", -0.05, -0.05, 4),
        ("sending", -0.1, -0.1, 5),
        ("sending", -3, -3, None),
        ("unknown", -0.9, -1, 5),
        ("unknown", -3, -3, None),
    ],
)
def test_when_a_later_try_may_tell_the_same_run(
    monkeypatch, state, ended, began, status
):
    """Hours ago; None lets it send."""
    now = datetime(2054, 10, 2, 7, 5, tzinfo=UTC)
    row = SimpleNamespace(
        state=state,
        state_at=now - timedelta(hours=ended),
        created_at=now - timedelta(hours=began),
    )
    monkeypatch.setattr(update_notice, "_portal_told", lambda since: False)
    answer = update_notice._earlier(row, now)
    assert (answer and answer.status) == status
    if status == 5:
        assert "nobody is known to have been told" in answer.detail
    if status is None:
        monkeypatch.setattr(
            update_notice, "_portal_told", lambda since: since == row.created_at
        )
        assert update_notice._earlier(row, now).status == 4


# Where it runs.


def test_it_runs_in_mail_dispatch_with_one_more_mount_at_most(monkeypatch):
    """Only Slack's own directory, and only to read."""
    config, mounts = configured(ServiceRole.MAIL_DISPATCH)
    folder = config.paths["credentials"] / "slack"
    monkeypatch.setattr(service_boundaries.os, "geteuid", lambda: 1000)

    def admit(*extra, given=(config, mounts)):
        monkeypatch.setattr(
            service_boundaries, "kernel_mounts", lambda: (*given[1], *extra)
        )
        return service_boundaries.admit_update_notice(given[0])

    assert admit() is None
    assert admit(Mount(folder, True)) == folder / "credential"
    for extra in (
        Mount(folder, False),
        Mount(folder.parent, True),
        Mount(folder.parent / "parishsoft", True),
    ):
        with pytest.raises(ConfigError):
            admit(extra)
    with pytest.raises(ConfigError, match="mail-dispatch service alone"):
        admit(given=configured(ServiceRole.SCHEDULER))
    assert admit(Mount(folder, True))
    with pytest.raises(ConfigError):
        # The service itself still never has it.
        service_boundaries.admit_online_service(config)
    monkeypatch.setattr(service_boundaries.os, "geteuid", lambda: 0)
    with pytest.raises(ConfigError, match="root"):
        admit()
