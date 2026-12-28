"""Closed Celery/Valkey hint transport; PostgreSQL remains the task authority.

Configuration follows Celery 5.6's documented settings and the pinned Kombu
transport. This factory does not admit/start a service or read credential files;
the isolated runtime must first validate mounts, database grants and secrets.
"""

import functools
import logging
import os
import sys
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from threading import Event, Lock
from types import MappingProxyType
from uuid import UUID, uuid4

from celery import Celery
from celery.loaders.base import BaseLoader
from kombu import Exchange, Queue
from kombu.exceptions import OperationalError

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.authority import AuthorityChanging
from parishkit.stewardship.deployment import ServiceRole, ValkeyConfiguration, _host
from parishkit.stewardship.observability import emit_failure
from parishkit.stewardship.provider_checks import (
    ProviderCheckDrainFailure,
    ProviderCheckOwnershipLost,
)

from . import waiting_jobs, waiting_mail
from .dispatch import Handler, WorkQueue, execute_hint, recover_hint
from .lifetime import RenewalDrainFailure
from .models import TaskRun
from .queues import BROKER_PREFIX, HINT_TASK, ROLE_QUEUES, exchange
from .scanning import ExecutionHint
from .scheduler import HintPublicationUnavailable
from .storage import TaskNotAdmitted
from .waiting_mail import Turns

# Failures that leave this process unable to prove its last task's helpers or
# lease renewal stopped (#386, M5). Each is a BaseException so that no task
# code can absorb it. The consumer stops at its next loop step with this
# status and a structured CRITICAL line, rather than relying on how a
# Celery release's pool shuts down on one (5.6.3's solo loop stops with
# status 1, its reason only in a suppressed unstructured line). The stop is
# orderly, so the runtime still closes a sibling consumer (its own drain);
# only then, if the undrained renewal thread is still alive, does the
# process end at once (``exit_if_fatal``). Compose restarts the service; the
# task's lease expires and the scheduler's recovery sweep takes it over.
FATAL_FAILURES = (
    RenewalDrainFailure,
    ProviderCheckDrainFailure,
    ProviderCheckOwnershipLost,
)
# EX_SOFTWARE, the status the export read guard's hard stop also uses.
FATAL_EXIT_STATUS = 70
# Set once a fatal failure stopped this process's consumer.
_fatal = Event()


def stop_consumer(error, args, stop):
    """Log a fatal failure and stop this consumer after the current message.

    The stop comes first, so a failing log line cannot leave the consumer
    running: the fatal flag drops any further hint unrun, the runtime's stop
    event refuses work, and Celery's own stop flag ends its loop with
    FATAL_EXIT_STATUS at its next check, after at most one more drain cycle
    (any hint delivered in that cycle is dropped, its task still queued),
    which ``serve_consumer`` returns. Then one CRITICAL line names the
    failure's category and class (never its text) and the hinted task.
    """
    from celery.worker import state

    _fatal.set()
    if stop is not None:
        stop.set()
    state.should_stop = FATAL_EXIT_STATUS
    task_id = None
    if len(args) == 1 and type(args[0]) is str:
        with suppress(ValueError):
            task_id = UUID(args[0])
    emit_failure(error, level=logging.CRITICAL, name_class=True, task_id=task_id)


def report_failure(error, task_id=None):
    """Log one consumer failure; a refused claim or effect is INFO (#1659).

    A handler that refuses new work on purpose (Family mail while paused or
    stopped) leaves the task queued, or running until its lease expires;
    the pause or stop has its own entries, so the refusal itself is
    routine. Any other refused transition (TransitionNotAdmitted) is an
    invariant violation and stays ERROR, like every other exception.
    ``task_id`` names the failed Task where the line's reader can't tell.
    """
    refused = isinstance(error, TaskNotAdmitted)
    level = logging.INFO if refused else logging.ERROR
    emit_failure(error, level=level, task_id=task_id)


def exit_if_fatal(status):
    """At the runtime's top level, after its own cleanup: end at once if a
    fatal failure stopped the consumer and a lease-renewal thread is still
    alive (Python's own shutdown would run beside it); otherwise return.

    If that cleanup itself raises (a sibling that cannot be stopped, say),
    the runtime's ordinary refusal path runs instead and the process exits
    2, not 70; the CRITICAL line already logged still says why it stopped.

    Every logging handler and standard error are flushed first so the last
    lines reach the log. Tests replace ``_exit`` (and so do not shut logging
    down when they reach it).
    """
    import threading

    if not _fatal.is_set():
        return status
    if any(
        thread.name == "stewardship-lease-renewal" and thread.is_alive()
        for thread in threading.enumerate()
    ):
        # Every logger's handlers (ours are not all on the root logger):
        # flushed and closed, since the process ends next.
        with suppress(Exception):
            logging.shutdown()
        with suppress(Exception):
            sys.stderr.flush()
        _exit(FATAL_EXIT_STATUS)
    return FATAL_EXIT_STATUS


_exit = os._exit


class ClosedLoader(BaseLoader):
    """Never import ambient celeryconfig.py or an environment-selected module."""

    def read_configuration(self, *args, **kwargs):
        """Only the application factory's validated closed settings are loaded."""
        return {}


@dataclass(frozen=True)
class BrokerRuntime:
    """Keep app configuration/passwords and handler closures out of repr/logs."""

    app: Celery = field(repr=False)
    service: ServiceRole
    stop: Event | None = field(default=None, repr=False, compare=False)
    # The queues this process consumes: its role's queues, or the subset
    # startup selected for one of the worker container's two processes.
    queues: frozenset | None = None
    # Held while a message executes, so the idle callback never opens another
    # SQL connection beside a running task (the login's limit, #336).
    busy: Lock = field(default_factory=Lock, repr=False, compare=False)

    @property
    def consumed(self):
        """The admitted queues this process actually consumes."""
        return (
            ROLE_QUEUES.get(self.service, frozenset())
            if self.queues is None
            else self.queues
        )


def build_broker(
    *, endpoint, password, service, handlers, stop=None, queues=None, heartbeat=None
):
    """Construct a lazy authenticated broker client without a password-bearing URL.

    ``queues`` narrows a consumer to a non-empty subset of its role's queues;
    it can never add one. ``heartbeat`` runs after each message, on its
    thread and before its connection is given up: a consumer that is busy with
    one short task after another has no idle moment, and none of them lives
    until its first lease renewal, so nothing else would refresh the process's
    status record (#3764).
    """
    if not isinstance(service, ServiceRole) or service not in ROLE_QUEUES:
        raise ConfigError("This service cannot access background queues.")
    if queues is not None and (
        type(queues) is not frozenset
        or not queues
        or not queues <= ROLE_QUEUES[service]
    ):
        raise ConfigError("A consumer may only narrow its own queues.")
    if stop is not None and not isinstance(stop, Event):
        raise ConfigError("A process-owned worker stop event is required.")
    if not isinstance(endpoint, ValkeyConfiguration):
        raise ConfigError("Validated Valkey connection metadata is required.")
    host = _host(endpoint.host, "Valkey host")
    if (
        type(endpoint.port) is not int
        or not 1 <= endpoint.port <= 65535
        or type(endpoint.database) is not int
        or not 0 <= endpoint.database <= 15
    ):
        raise ConfigError("Valkey connection numbers are invalid.")
    if (
        type(password) is not str
        or not 1 <= len(password) <= 256
        or any(ord(char) <= 32 or ord(char) >= 127 for char in password)
    ):
        raise ConfigError("The individual Valkey password is invalid.")
    if any(name.startswith("CELERY_") for name in os.environ):
        raise ConfigError("Ambient Celery configuration overrides are not admitted.")
    registry = MappingProxyType(dict(handlers))
    if any(not isinstance(handler, Handler) for handler in registry.values()):
        raise ConfigError("A closed internal task registry is required.")
    app = Celery(
        "parishkit.stewardship", loader=ClosedLoader, fixups=[], set_as_current=False
    )
    declared = (
        frozenset(WorkQueue)
        if service is ServiceRole.SCHEDULER
        else ROLE_QUEUES[service]
    )
    default_queue = {
        ServiceRole.SCHEDULER: WorkQueue.GENERAL,
        ServiceRole.WORKER: WorkQueue.GENERAL,
        ServiceRole.MAIL_DISPATCH: WorkQueue.MAIL,
        ServiceRole.BACKUP_WORKER: WorkQueue.BACKUP,
    }[service]
    # Keep credentials as separate in-memory options, never URI components.
    app.conf.update(
        broker_host=host,
        broker_port=endpoint.port,
        broker_vhost=str(endpoint.database),
        broker_transport="redis",
        broker_user=service.value,
        broker_password=password,
        broker_connection_timeout=3,
        broker_pool_limit=1,
        broker_connection_retry_on_startup=False,
        broker_connection_retry=False,
        broker_transport_options={
            "global_keyprefix": BROKER_PREFIX,
            "socket_connect_timeout": 3,
            "socket_timeout": 3,
            "retry_on_timeout": False,
            "max_retries": 0,
            "visibility_timeout": 300,
            "unacked_key": f"qos:{service.value}:unacked",
            "unacked_index_key": f"qos:{service.value}:unacked_index",
            "unacked_mutex_key": f"qos:{service.value}:unacked_mutex",
        },
        accept_content=["json"],
        result_accept_content=["json"],
        task_serializer="json",
        task_protocol=2,
        result_backend=None,
        task_ignore_result=True,
        task_store_errors_even_if_ignored=False,
        task_remote_tracebacks=False,
        task_track_started=False,
        task_publish_retry=False,
        task_acks_late=True,
        task_reject_on_worker_lost=False,
        task_create_missing_queues=False,
        task_default_queue=default_queue.value,
        task_queues=tuple(
            Queue(
                queue.value,
                Exchange(exchange(queue).value, type="direct"),
                routing_key=queue.value,
            )
            for queue in sorted(declared)
        ),
        worker_enable_remote_control=False,
        worker_send_task_events=False,
        task_send_sent_event=False,
        worker_prefetch_multiplier=1,
        worker_hijack_root_logger=False,
        enable_utc=True,
        timezone="UTC",
    )

    busy = Lock()
    consumed = ROLE_QUEUES[service] if queues is None else queues
    # Kept for the process's lifetime: what the others beside a drain may still
    # take, and which were just refused, outlast one hint (#4104, #4114).
    turns = turns_beside(consumed, registry, stop)

    @app.task(
        name=HINT_TASK, ignore_result=True, typing=False, shared=False, lazy=False
    )
    def consume(*args, **kwargs):
        """Only a canonical UUID reaches dispatch; private errors stay local."""
        from parishkit.stewardship.web import design_tokens

        from . import connection_reuse

        if _fatal.is_set():
            # A fatal failure stopped this consumer; a hint delivered before
            # its loop stops is dropped, never run. The task stays queued
            # in PostgreSQL and the scheduler hints it again (#386, M5).
            return None
        with busy, parish_style():
            # A failed hint closes every connection; a finished one may keep
            # a mail consumer's clean connection for the next message (#365).
            failed = True
            try:
                connection_reuse.refresh()
                if service is ServiceRole.MAIL_DISPATCH:
                    # A mail helper's request names the palette, and is built
                    # after the send is recorded, where nothing may be read
                    # any more: so read it here (the cache keeps it).
                    design_tokens.current_palette()
                consume_hint(
                    args,
                    kwargs,
                    service=service,
                    handlers=registry,
                    stop=stop,
                    queues=consumed,
                    waiting=turns,
                )
                if heartbeat is not None:
                    heartbeat()
                failed = False
            except FATAL_FAILURES as error:
                # Not a task failure: this process can no longer prove that
                # nothing of its last task still runs (#386, M5).
                stop_consumer(error, args, stop)
            except AuthorityChanging as error:
                # A configuration change still activating after the dispatcher
                # waited for it (#429; its timeout line is already logged):
                # the task holds. An unclaimed task is hinted again; a claimed
                # one recovers through its lease like any interrupted run.
                emit_failure(error, level=logging.WARNING)
            except Exception as error:
                report_failure(error)
                record_sql_timeout(error, args)
            finally:
                if failed:
                    from django.db import connections

                    connections.close_all()
                else:
                    connection_reuse.release()
        # No ORM objects, operational errors or business values enter a backend.
        return None

    app.finalize()
    # No canvas/control/helper task is part of this system's broker vocabulary.
    for name in tuple(app.tasks):
        if name != HINT_TASK:
            del app.tasks[name]
    return BrokerRuntime(app, service, stop, queues, busy)


# PostgreSQL errors that mean a time limit stopped the statement (#293).
_SQL_TIMEOUTS = {
    "55P03": "lock_timeout",
    "25P04": "transaction_timeout",
}


def sql_timeout_kind(error):
    """Name the SQL time limit that stopped ``error``, or None.

    A statement timeout and a deliberate cancel share SQLSTATE 57014; only the
    statement timeout counts (a read guard records its own deadline).
    """
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        state = getattr(error, "sqlstate", None)
        if state in _SQL_TIMEOUTS:
            return _SQL_TIMEOUTS[state]
        if state == "57014":
            diag = getattr(error, "diag", None)
            message = getattr(diag, "message_primary", None) or ""
            if "statement timeout" in message:
                return "statement_timeout"
        error = error.__cause__ or error.__context__
    return None


def record_sql_timeout(error, args):
    """Log a task stopped by a SQL time limit, naming the task when known."""
    kind = sql_timeout_kind(error)
    if kind is None:
        return
    from parishkit.stewardship.audit.timeouts import record_timeout
    from parishkit.stewardship.observability import Event

    task_id = None
    if len(args) == 1 and type(args[0]) is str:
        with suppress(ValueError):
            task_id = UUID(args[0])
    record_timeout(Event.TASK_TIMED_OUT, what=kind, task_id=task_id)


@contextmanager
def parish_style():
    """Lend one message or job the active configuration's dates and colours.

    Work that renders dates without an explicit parish style (option wording,
    export text) uses the active configuration's choice. The lookup is cached
    for this one piece of work: a digest formats a date per row, and each
    uncached call would query the configuration again. The palette its emails
    and files are drawn in is lent alike (#3012). Nothing is read here yet.
    """
    from parishkit.stewardship.accounts.branding_context import (
        active_date_format,
        active_palette,
    )
    from parishkit.stewardship.web import dates, design_tokens

    token = dates.use(functools.cache(active_date_format))
    palette = design_tokens.use_palette(functools.cache(active_palette))
    try:
        yield
    finally:
        design_tokens.reset_palette(palette)
        dates.reset(token)


def turns_beside(consumed, handlers, stop):
    """The turns this process gives the others in its queue during a drain.

    Mail processes drain emails and the general worker prepares them; None for
    a process that takes neither queue. The general worker's others are the
    registered types of that one queue, so ParishSoft's jobs never run here.
    """
    if WorkQueue.MAIL in consumed:
        queue, lookup = WorkQueue.MAIL, waiting_mail.waiting
    elif WorkQueue.GENERAL in consumed:
        queue = WorkQueue.GENERAL
        kinds = [name for name, owner in handlers.items() if owner.queue is queue]
        lookup = functools.partial(waiting_jobs.waiting, kinds)
    else:
        return None
    run = functools.partial(run_waiting, queue, handlers, stop)
    return Turns(lookup, run, failed_beside)


def run_waiting(queue, handlers, stop, run_id):
    """Run or recover one Task beside a drain, as its own hint would.

    Returns whether it did either; if not, the Task is left alone for a while.
    A failure is this Task's own and never ends the drain it runs in. A fatal
    one stops the process as ever; ``stop_consumer`` then names the hinted
    Task, so this one is named here.
    """
    from . import connection_reuse

    general = queue is WorkQueue.GENERAL
    try:
        # A mail process keeps the style it read before the drain, since
        # nothing may be read once a send is recorded. A job gets its own, as
        # after a hint: the drain may have begun before a settings change.
        options = dict(queue=queue, worker_id=uuid4(), handlers=handlers)
        with parish_style() if general else nullcontext():
            done = execute_hint(run_id, **options, stop=stop)
            if not done and not (stop is not None and stop.is_set()):
                # Its worker died after the claim (#4121), or another process
                # has it by now: only the locked row decides.
                done = recover_hint(run_id, **options)
        if general:
            # What a job set for its database session ends with it.
            connection_reuse.release()
        return done
    except FATAL_FAILURES as error:
        emit_failure(error, level=logging.CRITICAL, name_class=True, task_id=run_id)
        raise
    except Exception as error:
        failed_beside(error, run_id)
        return False


def failed_beside(error, run_id=None):
    """Report what failed beside a drain, as after a hint, and go on.

    The connections are closed, as after any failed hint; the drain opens a new
    one. ``run_id`` is None if the lookup of the waiting Tasks failed.
    """
    from django.db import connections

    if isinstance(error, AuthorityChanging):
        emit_failure(error, level=logging.WARNING, task_id=run_id)
    else:
        report_failure(error, task_id=run_id)
        record_sql_timeout(error, () if run_id is None else (str(run_id),))
    connections.close_all()


def consume_hint(
    args, kwargs, *, service, handlers, stop=None, queues=None, waiting=None
):
    """Resolve service/queue from trusted startup and durable type, never headers.

    ``queues`` is this process's admitted subset; a hint for a task type bound
    to another of the role's queues is refused rather than run here. ``waiting``
    (this process's Turns) runs the other due Tasks of its queue between the
    batches a hint starts.
    """
    if service not in ROLE_QUEUES or not ROLE_QUEUES[service]:
        raise PermissionError("This service is not an execution consumer.")
    consumed = ROLE_QUEUES[service] if queues is None else queues
    if not consumed <= ROLE_QUEUES[service]:
        raise PermissionError("A consumer may only narrow its own queues.")
    if stop is not None:
        if not isinstance(stop, Event):
            raise ValueError("A process-owned worker stop event is required.")
        if stop.is_set():
            return False
    if kwargs or len(args) != 1 or type(args[0]) is not str or len(args[0]) != 36:
        raise ValueError("Execution hints contain only one canonical task UUID.")
    try:
        run_id = UUID(args[0])
    except ValueError:
        raise ValueError("Execution hints require a canonical task UUID.") from None
    if str(run_id) != args[0]:
        raise ValueError("Execution hints require a canonical task UUID.")
    task_type = (
        TaskRun.objects.filter(pk=run_id).values_list("task_type", flat=True).first()
    )
    if task_type is None:
        return False
    handler = handlers.get(task_type)
    if not isinstance(handler, Handler) or handler.queue not in consumed:
        raise PermissionError("Task type is unavailable to this isolated consumer.")
    if handler.bulk is not None:
        # The bulk Family send (#430): batches of due tasks first. Whatever
        # it leaves, the hinted task included, takes the ordinary path below.
        try:
            # This registered handler's admission (with the runtime's
            # authority checks) and heartbeat serve every batch.
            options = {} if waiting is None else {"waiting": waiting}
            handler.bulk(
                run_id, stop=stop, owner=handler, pulse=handler.pulse, **options
            )
        except Exception as error:
            # A failed batch rolled back what it had not committed; the
            # hinted task still gets the ordinary path.
            report_failure(error)
        if stop is not None and stop.is_set():
            return False
    options = dict(queue=handler.queue, worker_id=uuid4(), handlers=handlers)
    run = functools.partial(execute_hint, run_id, **options, stop=stop)
    # Beside a preparation this job counts against the others' share (#4114).
    # One left for later stays due: a turn, or its next hint, runs it.
    if (
        waiting is not None
        and handler.queue is WorkQueue.GENERAL
        and handler.bulk is None
        and waiting_jobs.preparing()
    ):
        run = functools.partial(waiting.hinted, run)
    if run():
        return True
    if stop is not None and stop.is_set():
        return False
    return recover_hint(run_id, **options)


def publish_hint(runtime, hint):
    """Publish one finite, UUID-only hint; any uncertain delivery is safe to repeat."""
    if (
        not isinstance(runtime, BrokerRuntime)
        or runtime.service is not ServiceRole.SCHEDULER
    ):
        raise PermissionError("Only the isolated scheduler publishes execution hints.")
    if (
        not isinstance(hint, ExecutionHint)
        or not isinstance(hint.run_id, UUID)
        or not isinstance(hint.queue, WorkQueue)
    ):
        raise ValueError("Only a canonical execution hint may be published.")
    try:
        runtime.app.send_task(
            HINT_TASK,
            args=(str(hint.run_id),),
            queue=hint.queue.value,
            routing_key=hint.queue.value,
            retry=False,
            ignore_result=True,
            expires=60,
        )
    except (OperationalError, OSError):
        raise HintPublicationUnavailable(
            "Execution hint publication is unavailable."
        ) from None
