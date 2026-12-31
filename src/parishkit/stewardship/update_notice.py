"""``pk-stewardship update-notice``: the server's own word that an update
failed, for when the site is down (#3590; HT-R-026 of the host-tooling spec).

The portal tells Administrators about a failed update itself
(``jobs.update_health``), but only once it runs. So the updater starts this
one-off in the ``mail-dispatch`` service's own container
(``docker compose run``), with one JSON object on standard input::

    {"run": "<the updater's run ID>", "outcome": "failed",
     "running": "stewardship-v1.2.3" or null, "target": the same,
     "cause": "<its message>" or null, "site_down": true}

It needs PostgreSQL and the provider alone: no web, worker, scheduler or
Valkey. It sends one operational email to each Administrator, as every other
operational alert does (``operational_routing``, in Testing too), and one
Slack message where Slack is set up and its credential is mounted.

It queues nothing. A message in the outbox would need rights this login must
not have (to plan, address and queue mail beside the Family links' key), and
one left there by a killed command is what mail-dispatch's recovery sends
again. So it reads and claims no other message, hands its own straight to the
private helpers that send every operational alert, and keeps one row a run
(``UpdateNotice``), which nothing sends from:

1. Under the work order, it finds or makes the run's row and reads all it
   needs. A run already told, or being told, ends here, and so does one while
   the last report of mail-dispatch says its sending is held (``_held``).
2. With no transaction open it sends. The row says "sent" as soon as one
   message was accepted, and that is final.
3. The row gets its end, also after a signal or the time limit. One whose
   command was killed outright stays "sending", and after ``LEASE`` nobody
   takes it for sent.

Where a message may have arrived and none was accepted, a later try sends
again, but only ``AGAIN_AFTER`` later and within ``AGAIN_WITHIN`` of the run's
first try: while the site is down, a second copy costs less than silence.

It prints one line and exits 0 (told), 3 (not told: the caller may start it
again with the same run ID), 4 (this run was told before, or is being told
now), 5 (a message may have arrived, but nobody is known to have been told) or
2 (refused: the input or the container is wrong, so the same call would be
refused again).

The release's whole admission is not repeated here, on purpose: a site is
often down because an update stopped between its migrations, when a service
would refuse to start. It admits its mounts, the shared startup lock and the
identity of its login; PostgreSQL then lets that login do what it was granted.
"""

import json
import logging
import re
import signal
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from uuid import UUID, uuid5

from parishkit.config import ConfigError

from .deployment import load_deployment
from .jobs.update_facts import (
    SENDING,
    SENT,
    UNDELIVERED,
    UNKNOWN,
    UpdateFacts,
    plain_cause,
)
from .observability import Event, configure_logging, emit, emit_failure
from .web.design_tokens import using_palette

EXIT_SENT, EXIT_REFUSED, EXIT_UNDELIVERED, EXIT_ALREADY = 0, 2, 3, 4
EXIT_UNCONFIRMED = 5
WORDS = {
    EXIT_SENT: "sent",
    EXIT_REFUSED: "refused",
    EXIT_UNDELIVERED: "undelivered",
    EXIT_ALREADY: "already told",
    EXIT_UNCONFIRMED: "unconfirmed",
}
MAYBE = "a message may have arrived, but nobody is known to have been told"
# The 4 of a run whose command may still be sending: the updater takes it for
# not told yet, since that one may end undelivered (``host.notice.BUSY``).
BUSY = "another command is telling them now"
# The whole command, inside the updater's five minutes for a hook (HT-R-035);
# then what it may take to record its end. Together less than the row's LEASE.
LIMIT_SECONDS = 240
SETTLE_SECONDS = 15
# One message, and the wait before the one more try that a message which was
# certainly not sent gets.
SEND_SECONDS = 30
RETRY_SECONDS = 10
# So many emails in a row without an answer mean a provider that cannot be
# reached: the rest would only use up the time that Slack needs.
MAIL_FAILURES = 3
MAX_INPUT = 16 * 1024
FIELDS = {"run", "outcome", "running", "target", "cause", "site_down"}
RELEASE = re.compile(r"stewardship-v([0-9.]{1,20})", re.ASCII)
# Names this command's messages and alert reference from the run ID.
NAMESPACE = UUID("5b0f5f1e-8f0c-4a53-9d0e-3590a1c7d201")
SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


class Stopped(BaseException):
    """A signal or a time limit ends the work. Not an ``Exception``, so that
    no step takes it for a failure of its own and goes on."""


@dataclass(frozen=True)
class Answer:
    """How the command ends: its exit status and what its line says."""

    status: int
    detail: str


def read_facts(stream):
    """The checked ``UpdateFacts`` in ``stream``: exactly one JSON object of
    exactly ``FIELDS``. Anything else is a ``ValueError`` that quotes nothing.
    A cause is never refused for what it says: it loses all but its plain
    words, since a notice without its cause still has to go."""
    from .accounts.integration_candidates import _object

    raw = stream.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise ValueError("The update's facts are too long.")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    if type(value) is not dict or set(value) != FIELDS:
        raise ValueError("The update's facts are not the expected fields.")
    cause = value.pop("cause")
    if cause is not None and type(cause) is not str:
        raise ValueError("The update's cause is not text.")
    for name in ("running", "target"):
        value[name] = _version(value[name])
    return UpdateFacts(**value, cause=None if cause is None else plain_cause(cause))


def _version(tag):
    """The version in a release's tag; None for None."""
    if tag is None:
        return None
    found = RELEASE.fullmatch(tag) if type(tag) is str else None
    if found is None:
        raise ValueError("A release's tag has another form.")
    return found[1]


@contextmanager
def limited(seconds, *, signals):
    """Raise ``Stopped`` in this thread after ``seconds``, or at one of
    ``SIGNALS`` when ``signals``; without it they are ignored meanwhile. A
    limit reached is logged with what, the limit and the time it took."""
    started = time.monotonic()

    def stop(number, frame):
        """Say which limit ended the work, if one did, and end it."""
        if number == signal.SIGALRM:
            emit(
                Event.TASK_TIMED_OUT,
                level=logging.ERROR,
                timeout="update_notice",
                limit_seconds=seconds,
                elapsed_seconds=round(time.monotonic() - started),
            )
        raise Stopped

    handlers = {number: stop if signals else signal.SIG_IGN for number in SIGNALS}
    earlier = {
        number: signal.signal(number, handler)
        for number, handler in (handlers | {signal.SIGALRM: stop}).items()
    }
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        for number, handler in earlier.items():
            signal.signal(number, handler)


class Telling:
    """One run's notice, from its row to its end (the module docstring)."""

    def __init__(self, configuration, facts, *, slack=None):
        """``slack`` is the mounted Slack credential's path, if any."""
        self.configuration, self.facts, self.slack = configuration, facts, slack
        # Whether the row is this command's to end; what it sent; and whether
        # something may have arrived that nobody confirmed.
        self.mine = self.in_flight = self.uncertain = False
        self.told, self.recipients = {"email": 0, "slack": 0}, 0
        # The parish's palette, which the emails are drawn in (#3012).
        self.palette = None
        self.mail_failures, self.mail_stopped = 0, False

    def run(self):
        """Tell, and leave the row with its end; return the ``Answer``."""
        try:
            answer, jobs = self._begin()
            if answer is not None:
                return answer
            with using_palette(self.palette):
                self._send(jobs)
        except BaseException as error:
            # Also a helper that could not be stopped, no Exception either.
            if not isinstance(error, Stopped):
                emit_failure(error, event=Event.TASK_FAILED)
        self._settle()
        return self._answer()

    def _begin(self):
        """Take the run's row and read all that sending needs, in one short
        transaction under the work order, which is also what makes a second
        command with the same run ID wait and then find the row. Return an
        ``Answer`` and None, or None and what to send."""
        from .campaigns.work_locks import work_transaction
        from .jobs.ownership import database_now
        from .jobs.update_notice_models import UpdateNotice

        with work_transaction():
            now = database_now()
            row = UpdateNotice.objects.filter(pk=self.facts.run).first()
            if row is not None and (answer := _earlier(row, now)):
                return answer, None
            # What an earlier command may have sent stays true of the run.
            self.uncertain = row is not None and row.state != UNDELIVERED
            held = _held(now)
            jobs = [] if held else self._jobs(now)
            if not jobs:
                why = held or "there is nobody to tell, or nothing to send with"
                self._keep(row, UNDELIVERED)
                return Answer(EXIT_UNDELIVERED, why), None
            self._keep(row, SENDING)
            self.mine = True
        return None, jobs

    def _keep(self, row, state):
        """Make the run's row, or take the one an earlier command left. That
        one stays as it is when nothing is sent now."""
        from .jobs.update_notice_models import UpdateNotice

        if row is None:
            UpdateNotice.objects.create(
                id=self.facts.run, outcome=self.facts.outcome, state=state
            )
        elif state == SENDING:
            UpdateNotice.objects.filter(pk=row.pk).update(state=state)

    def _jobs(self, now):
        """Each message to send, as a call that sends it. The recipients, the
        channel and the mode are every operational alert's own (``_route``)."""
        from .accounts.authority import AuthorityStore
        from .accounts.branding_context import active_palette
        from .accounts.configuration_schema import validate_sections
        from .jobs.operational_content import (
            AlertPhase,
            IncidentKind,
            IncidentLevel,
            OperationalAlert,
        )
        from .jobs.operational_routing import current_routing, parish_clock
        from .operational_delivery import OperationalMail, OperationalSlack

        paths = self.configuration.paths
        route = current_routing(AuthorityStore(paths["authority"], validate_sections))
        alert = OperationalAlert(
            uuid5(NAMESPACE, self.facts.run),
            IncidentKind.UPDATE_FAILED,
            IncidentLevel.CRITICAL,
            AlertPhase.OPENED,
            route.mode,
            now,
            now,
            1,
            *parish_clock(route.configuration_id),
            self.facts,
        )
        self.palette = active_palette()
        jobs, self.recipients = [], len(route.admins)
        workspace = self.configuration.secrets.get("google_workspace")
        installed = _installed("google_workspace", workspace, route)
        if installed and route.sender and route.reply_to:
            from .sender_name import configured_sender_name

            settings = installed[1] | {
                "sender": route.sender,
                "reply_to": route.reply_to,
                "sender_name": configured_sender_name(route.configuration_id),
            }
            for address in route.admins:
                key = uuid5(NAMESPACE, f"{self.facts.run} {address}")
                mail = OperationalMail(
                    key, route.sender, route.reply_to, (address,), alert
                )
                jobs.append(partial(self._mail, installed[0], settings, mail))
        installed = _installed("slack", self.slack, route)
        if installed and route.slack_channel:
            # No free text goes to Slack (OperationalSlack refuses it).
            quiet = replace(alert, update=replace(self.facts, cause=None))
            message = OperationalSlack(alert.incident_id, route.slack_channel, quiet)
            # Straight after the first email, so that a mail provider which
            # does not answer cannot use up the time before it.
            jobs.insert(1, partial(self._slack, installed[0], message))
        return jobs

    def _send(self, jobs):
        """Send each message, and each that certainly did not go once more."""
        from django.db import connections

        connections.close_all()
        for again in (False, True):
            if again and jobs:
                time.sleep(RETRY_SECONDS)
            jobs = [job for job in jobs if not job()]

    def _mail(self, candidate, settings, mail):
        """Send one email; whether it is done with, sent or not."""
        from .family_delivery import FamilyDeliveryStatus as Status
        from .operational_delivery_process import submit_operational_mail

        if self.mail_stopped:
            return True
        status = self._submit(
            "email", submit_operational_mail, candidate, settings, mail
        )
        failed = status in (Status.UNAVAILABLE, Status.UNKNOWN)
        self.mail_failures = self.mail_failures + 1 if failed else 0
        # A fault no waiting mends (a refused credential): every other email
        # would meet it too, as it would halt mail-dispatch.
        self.mail_stopped = (
            status == Status.SYSTEMIC or self.mail_failures == MAIL_FAILURES
        )
        return status not in (Status.TRANSIENT, Status.UNAVAILABLE)

    def _slack(self, candidate, message):
        """Send the Slack message; whether it is done with, sent or not."""
        from .operational_delivery_process import submit_operational_slack
        from .readiness_delivery import DeliveryOutcome

        outcome = self._submit("slack", submit_operational_slack, candidate, message)
        return outcome != DeliveryOutcome.NOT_SENT

    def _submit(self, channel, submit, *given):
        """Send one message and keep what became of it, which is returned as
        the helper's closed word. One that was not accepted is logged with
        that word and the time it took: no address, and nothing the provider
        said. The portal's own sends leave a stored outcome; this has none."""
        started, self.in_flight = time.monotonic(), True
        result = submit(*given, seconds=SEND_SECONDS, check=lambda: None)
        word = getattr(result, "status", result).value
        if word == "accepted":
            self.told[channel] += 1
            self._mark_sent()
        self.uncertain |= word == "delivery_unknown"
        # Only now: a signal before this leaves "may have arrived" at worst.
        self.in_flight = False
        if word != "accepted":
            elapsed = int(time.monotonic() - started)
            emit(
                Event.TASK_FAILED,
                level=logging.ERROR,
                notice_failure=f"{channel}_{word}",
                limit_seconds=SEND_SECONDS if elapsed >= SEND_SECONDS else None,
                elapsed_seconds=elapsed,
            )
        return word

    def _mark_sent(self):
        """Say "sent" at the first message accepted, so that a command killed
        later has told. The end (``_settle``) says it again if this fails."""
        if self.mine:
            try:
                self._end(SENT)
                self.mine = False
            except Exception as error:
                emit_failure(error, event=Event.TASK_FAILED)

    def _state(self):
        """What the row says at the end, from what is known to have gone."""
        if any(self.told.values()):
            return SENT
        return UNKNOWN if self.uncertain or self.in_flight else UNDELIVERED

    def _answer(self):
        """The command's answer, from the same."""
        state = self._state()
        if state == SENT:
            told = f"{self.told['email']} of {self.recipients} Administrators by email"
            return Answer(EXIT_SENT, told + ", and Slack" * self.told["slack"])
        if state == UNKNOWN:
            return Answer(EXIT_UNCONFIRMED, MAYBE)
        return Answer(EXIT_UNDELIVERED, "no message went; its log says why")

    def _settle(self):
        """Give the row its end, whatever ended the work: a short limit of its
        own, and no signal. A row that cannot be reached runs out (LEASE)."""
        if not self.mine:
            return
        try:
            with limited(SETTLE_SECONDS, signals=False):
                self._end(self._state())
        except Stopped:
            pass
        except Exception as error:
            emit_failure(error, event=Event.TASK_FAILED)

    def _end(self, state):
        """Move the row from "sending", on a connection of its own."""
        from django.db import connections

        from .jobs.update_notice_models import UpdateNotice

        connections.close_all()
        try:
            UpdateNotice.objects.filter(pk=self.facts.run, state=SENDING).update(
                state=state
            )
        finally:
            connections.close_all()


def _earlier(row, now):
    """The ``Answer`` an earlier command for this run leaves, or None when
    this one may send. A row whose command is long gone counts as "unknown": it
    may have sent something just before it died. The guard holds both limits
    too. A time still to come is one of a clock that ran ahead and was put
    right, so it is measured the other way as well."""
    from .jobs.update_notice_models import AGAIN_AFTER, AGAIN_WITHIN, LEASE

    since = abs(now - row.state_at)
    if row.state == SENT:
        return Answer(EXIT_ALREADY, "an earlier command told them")
    if row.state == SENDING and since < LEASE:
        return Answer(EXIT_ALREADY, BUSY)
    if _portal_told(row.created_at):
        return Answer(EXIT_ALREADY, "the site itself has told Administrators since")
    if row.state != UNDELIVERED:
        if now - row.created_at >= AGAIN_WITHIN:
            return Answer(EXIT_UNCONFIRMED, MAYBE + "; it is too late to send again")
        if since <= AGAIN_AFTER:
            return Answer(EXIT_UNCONFIRMED, MAYBE + "; a later try sends again")
    return None


def _portal_told(since):
    """Whether the portal's own alert reached an Administrator by email since
    ``since``: the site ran again for a while before this later try. One that a
    later alert replaced (#4434) doesn't count: that one does by itself, unless
    it only says that all is well again."""
    from .jobs.operational_content import AlertPhase, IncidentKind
    from .jobs.operational_models import OperationalRecipient

    return (
        OperationalRecipient.objects.filter(
            cohort__notice__incident__kind=IncidentKind.UPDATE_FAILED,
            cohort__notice__created_at__gte=since,
            outbox__state="delivered",
        )
        .exclude(cohort__notice__phase=AlertPhase.RESOLVED)
        .exists()
    )


def _held(now):
    """Why nothing may be sent now, or None: mail-dispatch's newest start
    halted its sending, with no clear for the newest halt, or last reported its
    circuit open (an outage, or Gmail's limit) until a time still to come. It
    reports once a minute, so a halt may have its own record and no report yet.

    Both may be old, since an update that failed has mostly stopped
    mail-dispatch. They still count: what halted it was a fault that waiting
    does not mend, and only a person, or a mail-dispatch that runs again, can
    say that it is over."""
    from .jobs.mail_halt_models import MailHalt, MailHaltClear
    from .jobs.service_status_models import TIMED_SENDER_STATES, ServiceStatus

    reports = list(
        ServiceStatus.objects.filter(service="mail-dispatch").values_list(
            "started_at", "reported_at", "sender_state", "sender_until"
        )
    )
    newest = max((started for started, *_ in reports), default=now)
    reports = [(state, until) for _, at, state, until in reports if at >= newest]
    halt = MailHalt.objects.order_by("-began_at").first()
    halted = any(state == "halted" for state, _ in reports)
    if (halted or halt and halt.began_at >= newest) and not (
        halt and MailHaltClear.objects.filter(halt=halt).exists()
    ):
        return "mail sending is halted, so nothing was sent"
    for state, until in reports:
        if state in TIMED_SENDER_STATES and (until is None or until > now):
            return "mail sending is paused, so nothing was sent"
    return None


def _installed(kind, path, route):
    """The credential of ``kind`` in ``path`` and its applied settings, or
    None where the active configuration has none or names another: that
    channel is then left out, and the log says so if it should be there."""
    from .accounts.configuration_models import AppliedIntegration
    from .accounts.key_files import file_fingerprint, read_private

    applied = AppliedIntegration.objects.filter(
        configuration_id=route.configuration_id, kind=kind
    ).first()
    if applied is None or applied.credential_fingerprint is None:
        return None
    try:
        if path is None:
            raise ConfigError("A configured credential is not mounted.")
        candidate = read_private(path)
        if file_fingerprint(candidate) != applied.credential_fingerprint:
            raise ConfigError("An installed credential is not the configured one.")
    except (ConfigError, ValueError) as error:
        emit_failure(error, event=Event.TASK_FAILED)
        return None
    return candidate, applied.settings


def _tell(configuration, facts, slack):
    """Reach the database as mail-dispatch, under the shared startup lock, as
    every service holds it, and tell."""
    from .operator_commands import configure_operator_database
    from .runtime_database import await_database
    from .runtime_paths import RuntimeLayout
    from .startup_interlock import StartupLease

    with StartupLease(RuntimeLayout(configuration).interlock, offline=False):
        await_database(configuration)
        configure_operator_database(configuration)
        from .accounts.credential_database import _identity
        from .runtime_grants import login_name

        _identity(login_name(configuration.service_role))
        return Telling(configuration, facts, slack=slack).run()


def _admitted(args, stdin):
    """What the command may work with: the deployment, the facts and the Slack
    credential's path. Anything wrong here is the caller's to mend."""
    from .runtime_web import admit_lifecycle_mounts
    from .service_boundaries import admit_update_notice

    facts = read_facts(stdin)
    if args.config is None:
        raise ConfigError("An explicit operator configuration file is required.")
    configuration = load_deployment(args.config)
    slack = admit_update_notice(configuration)
    admit_lifecycle_mounts(configuration)
    return configuration, facts, slack


def execute_update_notice(args, stdin=None):
    """Console entry: one line on standard output, and its exit status."""
    configure_logging()
    admitted = False
    try:
        with limited(LIMIT_SECONDS, signals=True):
            ready = _admitted(args, sys.stdin.buffer if stdin is None else stdin)
            admitted = True
            answer = _tell(*ready)
    except (Exception, Stopped) as error:
        if not isinstance(error, Stopped):
            emit_failure(error, event=Event.STARTUP_REJECTED)
        answer = (
            Answer(
                EXIT_UNDELIVERED, "the command could not do its work; its log says why"
            )
            if admitted or isinstance(error, Stopped)
            else Answer(
                EXIT_REFUSED, "the facts or this container are not as they must be"
            )
        )
    print(f"{WORDS[answer.status]}: {answer.detail}.", flush=True)
    return answer.status
