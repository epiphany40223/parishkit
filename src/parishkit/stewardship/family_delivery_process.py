"""Bounded private Family delivery transport reusing the maintained pipe owner."""

import base64
import hashlib
import json
import logging
import math
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from threading import Event, Lock, Thread

from parishkit.child_start import start_child

from .accounts.integration_candidates import _object
from .accounts.key_files import MAX_FILE_BYTES
from .deployment import (
    DeploymentProfile,
    recorded_ehlo_name,
    recorded_mail_redirect,
    recorded_profile,
)
from .family_delivery import (
    FamilyDeliveryMail,
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
    ProviderHealth,
    delivery_settings,
    elapsed_ms,
)
from .family_delivery_worker import (
    HELPER_IDLE_SECONDS,
    SESSION_MESSAGES,
    SESSION_SECONDS,
)
from .mail_catcher import is_mail_catcher, redirect_field
from .mail_layout import palette_field
from .observability import Event as LogEvent
from .observability import FailureKind, current_task, emit
from .provider_checks import (
    ProviderCheckDrainFailure,
    ProviderCheckOwnershipLost,
    _check_owner,
    _stop,
    helper_timeout_recorder,
)
from .readiness_delivery import DeliveryOutcome
from .readiness_delivery_process import _submit_private
from .readiness_delivery_worker import MAX_INPUT
from .web.digest_content import MAX_CHART_BYTES
from .web.weekly_digest_content import MAX_REPORT_BODY_BYTES

# JSON may expand each body byte into a six-byte control-character escape;
# base64 chart overhead is below 2x, for the participation chart, the two
# Response funnel charts (#477) and the two comparison charts (#1018).
# Admission and the private pipe must agree.
MAX_WEEKLY_INPUT = MAX_INPUT + 12 * MAX_REPORT_BODY_BYTES
MAX_DIGEST_INPUT = MAX_WEEKLY_INPUT + 5 * 2 * MAX_CHART_BYTES


def submit_family(value, settings, mail, *, seconds, check, session=None):
    """A malformed acknowledgement is never proof of non-acceptance; neither is
    a missing one, unless the helper ended before ``DATA`` (``data_report``).

    With ``session`` (a FamilyMailSession) the message goes to that batch's
    long-lived helper (#284); without it, to a one-message helper.
    """
    if not isinstance(mail, FamilyDeliveryMail) or not (
        session is None
        or (
            isinstance(session, FamilyMailSession)
            and session.helper == "family_delivery_worker"
        )
    ):
        raise ValueError("Invalid private Family submission invocation.")
    return _submit_mail(
        value,
        settings,
        mail,
        seconds=seconds,
        check=check,
        helper="family_delivery_worker",
        limit=MAX_INPUT,
        session=session,
    )


def submit_digest(value, settings, mail, *, seconds, check):
    """Dispatch only an admitted one-Admin compiled digest, never Family payloads."""
    from .digest_delivery import DigestDeliveryMail

    if not isinstance(mail, DigestDeliveryMail):
        raise ValueError("Invalid private digest submission invocation.")
    return _submit_mail(
        value,
        settings,
        mail,
        seconds=seconds,
        check=check,
        helper="digest_delivery_worker",
        limit=MAX_DIGEST_INPUT,
    )


def submit_weekly(value, settings, mail, *, seconds, check, session=None):
    """Submit one validated report or Ministry leader email, without images.

    With ``session`` (a ``weekly_session()``) the message goes to that
    batch's long-lived weekly helper (Ministry leader email batches, #2417);
    without it, to a one-message helper.
    """
    from .weekly_delivery import WeeklyDeliveryMail

    if not isinstance(mail, WeeklyDeliveryMail) or not (
        session is None
        or (
            isinstance(session, FamilyMailSession)
            and session.helper == "weekly_delivery_worker"
        )
    ):
        raise ValueError("Invalid private weekly submission invocation.")
    return _submit_mail(
        value,
        settings,
        mail,
        seconds=seconds,
        check=check,
        helper="weekly_delivery_worker",
        limit=MAX_WEEKLY_INPUT,
        session=session,
    )


def _submit_mail(value, settings, mail, *, seconds, check, helper, limit, session=None):
    """Share bounded IPC and outcomes after the caller's typed mail validation.

    The request names this process's recorded deployment profile (#476), so
    the environment-free helper can admit the LOCAL mail-catcher transport
    only for a LOCAL parent. A process with no recorded profile cannot send:
    that is a SYSTEMIC configuration fault, like any other local rejection.
    A LOCAL deployment's mail redirect (#1399) rides beside the profile, and
    only when it is set, so every other request is exactly as before. Every
    request also names the EHLO name this process recorded for the SMTP
    relay (#2541); a process without one cannot send either. The palette the
    helper draws the email in goes along unless it is teal (#3012).
    """
    count = len(mail.recipients)
    unknown = FamilyDeliveryResult(FamilyDeliveryStatus.UNKNOWN, count)
    try:
        settings = delivery_settings(settings)
        if (
            type(value) is not bytes
            or not 0 < len(value) <= MAX_FILE_BYTES
            or type(seconds) not in (int, float)
            or not math.isfinite(seconds)
            or not 0 < seconds <= 30
            or not callable(check)
            or any(
                getattr(mail, key) != settings[key] for key in ("sender", "reply_to")
            )
        ):
            raise ValueError("Invalid private Family submission invocation.")
        profile = recorded_profile()
        redirect = recorded_mail_redirect()
        ehlo_name = recorded_ehlo_name()
        payload = json.dumps(
            {
                "candidate": base64.b64encode(value).decode("ascii"),
                "settings": settings,
                "mail": mail.payload(),
                "profile": profile.value,
                "ehlo_name": ehlo_name,
            }
            | redirect_field(redirect)
            | palette_field(),
            ensure_ascii=False,
        ).encode("utf-8")
    except (ValueError, TypeError):
        # This try block performs no IO. Do not relabel a deterministic local
        # rejection (including a missing profile, a ConfigError) as possible
        # SMTP acceptance, or suppress an untested address.
        return FamilyDeliveryResult(FamilyDeliveryStatus.SYSTEMIC, count)
    if len(payload) > limit:
        return FamilyDeliveryResult(
            FamilyDeliveryStatus.PERMANENT, count, health=ProviderHealth.UNOBSERVED
        )

    def decode(output):
        """Reject extra fields, duplicate keys and another envelope's result."""
        try:
            return FamilyDeliveryResult.from_payload(
                json.loads(output.decode("utf-8"), object_pairs_hook=_object),
                recipient_count=count,
                wire=True,
            )
        except (ValueError, TypeError, RecursionError):
            return unknown

    # LOCAL rehearsals on the mail catcher only: wait as long as Gmail would
    # take (BG-12). It is before the helper call, so the wait counts in the
    # caller's submit_ms, and outside every transaction, as a real
    # provider's latency is.
    latency = local_smtp_latency(profile, value)
    if latency:
        time.sleep(latency)
    if session is not None:
        # The same size admission as a one-message helper: the combined
        # envelope above bounds both of the session's lines.
        result = session.submit(
            value,
            settings,
            mail.payload(),
            count=count,
            seconds=seconds,
            check=check,
            profile=profile,
            redirect=redirect,
            ehlo_name=ehlo_name,
        )
    else:
        result = _submit_private(
            payload,
            helper=helper,
            seconds=seconds,
            check=check,
            decode=decode,
        )
    if isinstance(result, FamilyDeliveryResult):
        for statistic, cause in LOGGED_CAUSES.items():
            if (result.stats or {}).get(statistic):
                _log_cause(cause)
        return result
    if result is DeliveryOutcome.NOT_SENT:
        return FamilyDeliveryResult(FamilyDeliveryStatus.UNAVAILABLE, count)
    return unknown


# The causes of an outage that the helper's statistics name: this server's clock
# (#4066) and a TLS fault, such as a router's certificate (#4267).
LOGGED_CAUSES = {
    "clock_refused": FailureKind.GOOGLE_CLOCK,
    "tls_failed": FailureKind.GOOGLE_TLS,
}


def _log_cause(cause):
    """Say in the process log, once for each email, why this outage stops it.

    The stored outcome and its alert read as any mail outage, so this line is
    what names the cause. Logging never changes an outcome.
    """
    with suppress(Exception):
        emit(
            LogEvent.MAIL_PROVIDER_FAILED,
            level=logging.WARNING,
            task_id=current_task(),
            failure_kind=cause,
        )


def local_smtp_latency(profile, value):
    """Seconds a LOCAL mail parent waits before each submission, else 0.

    The local rehearsal (BG-12) sends to Mailpit, which answers at once, so
    the deployment setting ``local_smtp_latency_ms`` (admitted only in the
    local profile, and carried in this process's settings) models Gmail's
    per-message latency. It is tied to the mail catcher (#1399): ``value``
    is the installed Workspace document, and a LOCAL deployment that sends
    through real Gmail (beside its mail redirect) already has Gmail's own
    latency, so it never waits on top of it. Every other profile never
    waits, whatever the settings say.
    """
    if profile is not DeploymentProfile.LOCAL or not is_mail_catcher(value):
        return 0.0
    from django.conf import settings

    return getattr(settings, "STEWARDSHIP_LOCAL_SMTP_LATENCY_MS", 0) / 1000


# The parent replaces an idle batch helper after this long, well before the
# helper's own HELPER_IDLE_SECONDS, so it never writes to one about to leave.
PARENT_IDLE_SECONDS = 60
# A helper's result line is a small closed JSON object.
MAX_RESULT = 4096
# A retired helper gets this long to QUIT and exit after its EOF; then it is
# killed, and the kill is logged like any other helper timeout.
RETIRE_SECONDS = 2
# How often a session's reaper retires an idle helper and reaps retired ones.
REAP_SECONDS = 5
# The helper ended before starting the request: hand it to a fresh helper.
_RESTART = object()


# The helpers that have a session mode, each admitting its own closed mail
# type: Family mail, and the weekly report type Ministry leader emails use.
SESSION_HELPERS = ("family_delivery_worker", "weekly_delivery_worker")


def _spawn_helper(helper="family_delivery_worker"):
    """Start one batched helper: isolated, no environment, no stderr."""
    if helper not in SESSION_HELPERS:
        raise ValueError("Unknown batched mail helper.")
    return start_child(
        [
            sys.executable,
            "-I",
            "-m",
            f"parishkit.stewardship.{helper}",
            "--session",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        env={},
    )


class FamilyMailSession:
    """One long-lived private Family helper shared by a mail worker's messages.

    Each Family message is still its own Task with its own lease, fence and
    committed "submitting" state; this object holds no database state and no
    lease. It only keeps one helper process (and so one OAuth token and one
    SMTP connection) alive between those Tasks, so a batch of invitations
    pays for process start, token exchange and TLS/AUTH once, not per message.

    Per message, exactly as with a one-message helper: the owning Task has
    already committed "submitting" and its provider deadline; ``submit``
    writes one request, waits for its "started" line and one result line
    while checking the lease every quarter second, and returns that result
    for the Task to settle. The per-message deadline is enforced here: when
    it passes the helper is killed and reaped and the kill is logged through
    ``helper_timeout_recorder`` (#293/#314). The message is then definitely
    unsent if the helper never wrote its "data" line (read to EOF after
    the kill), delivery unknown if it did, and settled normally if its whole
    result arrived before the kill. Lost ownership kills the helper too. A
    finished result is kept even if a lease check failed after it finished
    (#319).

    Certainty across helper faults: a helper that is gone before its
    "started" line never began the message, so the message is retried once
    on a fresh helper, still under the same deadline (never twice: a helper
    that cannot even start leaves the message definitely unsent). After
    "started", a helper writes "data" just before the message can leave
    (``data_report``, #4267). One that ended, and whose output was read to
    the end without that line, left the message definitely unsent, as in any
    outage. After "data" a missing result, and at any time a broken,
    malformed or mismatched line, is delivery unknown; the helper is killed
    and nothing is ever resent automatically.

    A helper is replaced after SESSION_MESSAGES messages, SESSION_SECONDS,
    PARENT_IDLE_SECONDS idle, a different key or settings, or any result that
    reports provider trouble (a limit, an outage or a systemic fault), so a
    fresh token and connection follow any fault. Replacing never blocks a
    message: the old helper is retired (its stdin closed, so it QUITs and
    exits) and reaped later, and one still running RETIRE_SECONDS after that
    is killed and logged. A reaper thread, alive only while the session has
    helpers, retires an idle helper on time and reaps one that exited on its
    own, so neither a key-holding idle helper nor a zombie lingers.
    """

    def __init__(
        self, *, spawn=None, clock=time.monotonic, helper="family_delivery_worker"
    ):
        """Start no helper until the first message needs one.

        ``helper`` names the helper module (``SESSION_HELPERS``): it decides
        which closed mail type the session's helper admits, and names the
        helper in its timeout log entries.
        """
        if helper not in SESSION_HELPERS:
            raise ValueError("Unknown batched mail helper.")
        self.helper = helper
        self.spawn = spawn or (lambda: _spawn_helper(helper))
        self.clock = clock
        self.lock = Lock()
        self.process = None
        self.key = None
        self.opened = 0.0
        self.used = 0.0
        self.count = 0
        self.seq = 0
        # Retired helpers not yet reaped: (process, retired at, timeout hook).
        self.retiring = []
        self.reaper = None
        # Send statistics (#284): helpers started so far (numbering them), the
        # current helper's random id, the reason the last helper ended that no
        # message has reported yet, and the last message's statistics.
        self.helpers = 0
        self.helper_id = ""
        self.ended = None
        self.last = {}

    def take_stats(self):
        """Return and forget the statistics of the last ``submit``.

        Parent-side statistics: ``transport``, the helper's id, number and
        this message's index in it, ``spawn_ms`` and ``helper_ms`` (request
        to result), ``helper_end`` (why this message's outcome ended its
        helper: limit, outage, systemic, unknown, kill), ``prev_helper_end``
        (why the previous helper ended before this message: cap_messages,
        cap_age, idle, key_change, exited, close, or an earlier message's
        reason), ``helper_restart`` and the helper caps in effect.
        """
        with self.lock:
            stats, self.last = self.last, {}
        return stats

    def submit(
        self,
        value,
        settings,
        mail,
        *,
        count,
        seconds,
        check,
        profile,
        redirect=None,
        ehlo_name=None,
    ):
        """Submit one admitted mail payload; return a result or DeliveryOutcome.

        The deadline starts on entry: ``seconds`` is what remains of the
        message's provider deadline, so time spent waiting for the session
        lock (held briefly by the reaper) must come out of it, never extend
        it. Rotation itself never waits for a helper. ``profile`` is the
        parent's deployment profile and ``redirect`` its mail redirect
        (#1399, None when unset), both sent in the helper's header line with
        ``ehlo_name``, the SMTP relay greeting it recorded (#2541).
        """
        deadline = time.monotonic() + seconds
        with self.lock:
            stats = self.last = {
                "transport": "batched",
                "cap_helper_msgs": SESSION_MESSAGES,
                "cap_helper_s": SESSION_SECONDS,
                "cap_idle_s": PARENT_IDLE_SECONDS,
                "cap_helper_idle_s": HELPER_IDLE_SECONDS,
            }
            try:
                return self._submit(
                    value,
                    settings,
                    mail,
                    count,
                    deadline,
                    seconds,
                    check,
                    stats,
                    profile,
                    redirect,
                    ehlo_name,
                )
            finally:
                # A retirement caused by this message's own outcome is its
                # helper_end, not the next message's prev_helper_end.
                if self.ended is not None:
                    stats["helper_end"], self.ended = self.ended, None

    def _submit(
        self,
        value,
        settings,
        mail,
        count,
        deadline,
        seconds,
        check,
        stats,
        profile,
        redirect,
        ehlo_name,
    ):
        """The body of ``submit``, under the session lock."""
        _check_owner(check)
        candidate = base64.b64encode(value).decode("ascii")
        # A helper serves one key, one Workspace identity, one profile and one
        # redirect; a change in any of them rotates to a fresh helper.
        key = hashlib.sha256(
            json.dumps(
                [candidate, settings, profile.value]
                + ([] if redirect is None else [redirect]),
                sort_keys=True,
            ).encode("utf-8")
        ).digest()
        self._rotate(key)
        if self.ended is not None:
            stats["prev_helper_end"], self.ended = self.ended, None
        on_timeout = helper_timeout_recorder(
            self.helper, what="mail_helper", seconds=seconds
        )
        for _ in range(2):
            # After a restart the dead helper was retired: spawn anew.
            header = None
            if self.process is None:
                started = time.monotonic()
                try:
                    self.process = self.spawn()
                except OSError:
                    return DeliveryOutcome.NOT_SENT
                finally:
                    # Present only when this message started a helper.
                    stats["spawn_ms"] = stats.get("spawn_ms", 0) + elapsed_ms(started)
                self.key, self.count = key, 0
                self.opened = self.used = self.clock()
                self.helpers += 1
                self.helper_id = "h" + uuid.uuid4().hex[:12]
                header = _line(
                    {
                        "candidate": candidate,
                        "settings": settings,
                        "profile": profile.value,
                        "ehlo_name": ehlo_name,
                    }
                    | redirect_field(redirect)
                )
                self._start_reaper()
            self.seq += 1
            self.count += 1
            stats.update(
                helper_id=self.helper_id,
                helper_seq=self.helpers,
                helper_index=self.count,
            )
            request = _line({"seq": self.seq, "mail": mail} | palette_field())
            started = time.monotonic()
            outcome = self._exchange(
                header, request, count, deadline, check, on_timeout
            )
            stats["helper_ms"] = elapsed_ms(started)
            if outcome is not _RESTART:
                self.used = self.clock()
                if not isinstance(outcome, FamilyDeliveryResult):
                    self._retire("unknown")
                elif outcome.limit is not None:
                    self._retire("limit")
                elif outcome.health is ProviderHealth.UNAVAILABLE:
                    self._retire("outage")
                elif outcome.health is ProviderHealth.SYSTEMIC:
                    self._retire("systemic")
                return outcome
            # The helper ended before starting this message; a fresh one
            # takes it. The restart is this message's, not a helper_end.
            self._retire("restart")
            self.ended = None
            stats["helper_restart"] = True
        return DeliveryOutcome.NOT_SENT

    def reap(self):
        """Reap retired helpers now, killing (and logging) any past their grace.

        The worker calls this before a message commits "submitting": the kill
        can fail fatally (the OS cannot reap a helper), and that must not
        happen while an unsent message looks possibly sent. ``submit`` itself
        only retires helpers, never kills a retired one.
        """
        with self.lock:
            self._reap()

    def _rotate(self, key):
        """Retire a helper that has ended, aged out, idled or has other context."""
        self._retire_stale()
        if self.process is None:
            return
        if key != self.key:
            self._retire("key_change")
        elif self.count >= SESSION_MESSAGES:
            self._retire("cap_messages")
        elif self.clock() - self.opened >= SESSION_SECONDS:
            self._retire("cap_age")

    def _retire(self, reason):
        """Send the current helper EOF (it QUITs and exits); reap it later.

        ``reason`` is kept for the statistics of the message that reports it.
        """
        process, self.process = self.process, None
        if process is None:
            return
        self.ended = reason
        with suppress(Exception):
            process.stdin.close()
        self.retiring.append(
            (
                process,
                time.monotonic(),
                helper_timeout_recorder(
                    self.helper,
                    what="mail_helper",
                    seconds=RETIRE_SECONDS,
                ),
            )
        )

    def _retire_stale(self):
        """Retire the current helper if it has exited or sat idle too long."""
        if self.process is None:
            return
        if self.process.poll() is not None:
            self._retire("exited")
        elif self.clock() - self.used >= PARENT_IDLE_SECONDS:
            self._retire("idle")

    def _reap(self, *, wait=False):
        """Retire a stale helper; reap, or kill and log, retired ones.

        With ``wait`` (closing the session) each retired helper is waited for
        until its RETIRE_SECONDS are up, instead of only polled.
        """
        self._retire_stale()
        pending = []
        for process, retired, record in self.retiring:
            if wait:
                with suppress(subprocess.TimeoutExpired, OSError):
                    process.wait(
                        timeout=max(0, retired + RETIRE_SECONDS - time.monotonic())
                    )
            if process.poll() is None:
                if time.monotonic() - retired < RETIRE_SECONDS:
                    pending.append((process, retired, record))
                    continue
                _stop(process)
                with suppress(Exception):
                    record(time.monotonic())
            _close_streams(process)
        self.retiring = pending

    def _start_reaper(self):
        """Run the reaper while this session has any helper; it ends by itself."""
        if self.reaper is None or not self.reaper.is_alive():
            self.reaper = Thread(
                target=self._reap_loop, name="family-mail-reaper", daemon=True
            )
            self.reaper.start()

    def _reap_loop(self):
        """Every REAP_SECONDS reap under the session lock, until nothing is left."""
        while True:
            time.sleep(REAP_SECONDS)
            with self.lock:
                self._reap()
                if self.process is None and not self.retiring:
                    self.reaper = None
                    return

    def _exchange(self, header, request, count, deadline, check, on_timeout):
        """One request/result round trip under the lease and the deadline.

        One pump thread owns the pipes (a blocked write or read cannot stall
        lease checks); this thread checks ownership and the deadline, and
        kills the helper when either ends the wait.
        """
        process = self.process
        # "written" is False before any request byte, None while writing and
        # True once the whole request (with its final newline) is written.
        # "line" is the last line read: empty at the end of the helper's
        # output, None when nothing could be read.
        state = {"written": False, "started": False, "data": False, "line": None}
        done = Event()
        expected = b"started %d\n" % self.seq
        leaving = b"data %d\n" % self.seq

        def pump():
            """Write the request; read its started, data and result lines."""
            try:
                if header is not None:
                    process.stdin.write(header)
                state["written"] = None  # writing: the request may arrive
                process.stdin.write(request)
                process.stdin.flush()
                state["written"] = True
                line = process.stdout.readline(len(expected))
                if line == expected:
                    state["started"] = True
                    line = process.stdout.readline(MAX_RESULT)
                    if line == leaving:
                        state["data"] = True
                        line = process.stdout.readline(MAX_RESULT)
                    state["line"] = line
                else:
                    state["line"] = line
            except Exception:
                # Keep pipe errors private; the state says how far it got.
                pass
            finally:
                done.set()

        thread = Thread(target=pump, name="family-mail-session", daemon=True)
        stopped = None
        thread.start()
        try:
            while not done.is_set():
                try:
                    _check_owner(check)
                except ProviderCheckOwnershipLost:
                    if not done.is_set():
                        raise
                if done.is_set():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    stopped = time.monotonic()
                    break
                done.wait(min(remaining, 0.25))
        except BaseException:
            self._kill(thread)
            raise
        if stopped is not None:
            # Killing ends the pump: it reads the helper's output to EOF (or
            # its blocked write fails), so ``state`` is final once it is joined.
            self._kill(thread)
            with suppress(Exception):
                on_timeout(stopped)
        else:
            thread.join(timeout=5)
        if not state["started"]:
            if stopped is not None:
                # A helper writes "started" before it submits, and the pump
                # read everything the killed helper wrote: without that line
                # it never began this message. Anything else is a protocol
                # fault, so possibly sent.
                return (
                    DeliveryOutcome.NOT_SENT
                    if state["line"] == b"" or state["written"] is not True
                    else DeliveryOutcome.UNKNOWN
                )
            if state["written"] is not True or state["line"] == b"":
                # The request could not be written (the helper was gone), or
                # the helper ended before its "started" line: it never began
                # this message, so no part of it was submitted.
                return _RESTART
            self._kill(thread)
            return DeliveryOutcome.UNKNOWN
        line = state["line"]
        if not line or not line.endswith(b"\n"):
            # No complete result. Only once the helper is reaped and its
            # output read to the end is the missing "data" line proof that
            # DATA was never sent (data_report); else it may have sent it.
            self._kill(thread)
            return (
                DeliveryOutcome.NOT_SENT
                if line == b"" and not state["data"]
                else DeliveryOutcome.UNKNOWN
            )
        # A complete result is real even if the deadline killed the helper a
        # moment after it was written; it is never discarded.
        try:
            value = json.loads(line.decode("utf-8"), object_pairs_hook=_object)
            if type(value) is not dict or set(value) != {"seq", "result"}:
                raise ValueError("Invalid Family session result.")
            if type(value["seq"]) is not int or value["seq"] != self.seq:
                raise ValueError("Family session result is for another message.")
            return FamilyDeliveryResult.from_payload(
                value["result"], recipient_count=count, wire=True
            )
        except (ValueError, TypeError, RecursionError, AttributeError):
            self._kill(thread)
            return DeliveryOutcome.UNKNOWN

    def _kill(self, thread):
        """Kill and reap the helper, then join its pump; failing that is fatal."""
        process, self.process = self.process, None
        if process is None:
            return
        self.ended = "kill"
        _stop(process)
        thread.join(timeout=5)
        if thread.is_alive():
            # A pump still inside a pipe call may hold its stream lock.
            raise ProviderCheckDrainFailure("Family mail session could not drain.")
        _close_streams(process)

    def close(self):
        """End every helper: EOF lets each QUIT; a laggard is killed and logged."""
        with self.lock:
            self._retire("close")
            self._reap(wait=True)


def weekly_session():
    """A batched session of the weekly helper, for Ministry leader emails (#2417)."""
    return FamilyMailSession(helper="weekly_delivery_worker")


def _line(value):
    """One compact JSON request line for the helper's pipe."""
    return (
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        + b"\n"
    )


def _close_streams(process):
    """Close a reaped helper's pipes without raising."""
    for stream in (process.stdin, process.stdout):
        if stream is not None:
            with suppress(Exception):
                stream.close()
