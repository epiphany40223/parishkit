"""Internal readiness and bounded, non-identifying operational metrics.

No check contacts an external provider. Detailed check names belong to the
operator CLI; HTTP readiness exposes only success/unavailability. Metrics have
fixed labels and no parish, family, credential, request path or query values.
The same rule holds for the speed of the Family form (``family_speed``, #3802).
"""

import hmac
import re
import shutil
from contextlib import suppress
from dataclasses import dataclass, field
from time import monotonic, time

from .disk_space import DiskReader, DiskSpace, elsewhere
from .health_probe import HealthProbe
from .observability import debug_swallowed
from .outside_status import OutsideStatus
from .runtime_paths import private_directory


@dataclass(frozen=True)
class RuntimeHealth:
    """Startup supplies admitted configuration, authority and authenticated Valkey."""

    configuration: object = field(repr=False)
    store: object = field(repr=False)
    client: object = field(repr=False)
    metrics_token: bytes = field(repr=False)
    telemetry_client: object = field(default=None, repr=False, compare=False)
    _readiness: HealthProbe = field(
        default_factory=HealthProbe, repr=False, compare=False
    )
    _metrics: HealthProbe = field(
        default_factory=HealthProbe, repr=False, compare=False
    )
    _status: OutsideStatus = field(
        default_factory=OutsideStatus, repr=False, compare=False
    )
    _disk: DiskReader = field(default_factory=DiskReader, repr=False, compare=False)

    def __post_init__(self):
        if (
            type(self.metrics_token) is not bytes
            or re.fullmatch(rb"[A-Za-z0-9_-]{43}", self.metrics_token) is None
        ):
            raise ValueError("Metrics requires its provisioned bearer credential.")

    @property
    def counters(self):
        """The connection for the counters: the one with the 50 ms limits."""
        return self.client if self.telemetry_client is None else self.telemetry_client

    def checks(self):
        """Read a short-lived bounded observation, never block all request threads."""
        unavailable = dict.fromkeys(
            ("database", "migrations", "configuration", "valkey", "private_storage"),
            False,
        )
        observed = self.dependency_observation()
        return dict(unavailable if observed is None else observed)

    def status_ok(self):
        """What /status answers an outside monitor (``outside_status``)."""
        return self._status.ok(self.client, self.disk_space)

    def disk_space(self):
        """The server's disk for System health and Home (``DiskSpace``, #3768).

        Bounded, and never an error: without a reading its sizes are None.
        Where the database and the backups are comes from the settings, so it
        is said even then.
        """
        paths = self.configuration.paths
        return DiskSpace(
            *self._disk.read(paths),
            elsewhere(paths, "postgresql"),
            elsewhere(paths, "backups"),
        )

    def dependency_observation(self):
        """Unknown/in-flight observation is not evidence that a dependency failed."""
        return self._readiness.read(self._check_dependencies, unavailable=None)

    def _check_dependencies(self):
        """Probe each independent internal dependency; keep exception values private."""
        from django.db import connection, connections

        from .accounts.configuration_installation import coherent_configuration
        from .runtime_database import require_capacity, require_current_schema

        checks = {
            "database": lambda: require_capacity(self.configuration),
            "migrations": require_current_schema,
            "configuration": lambda: coherent_configuration(self.store),
            "valkey": self._valkey,
            "private_storage": self._storage,
        }
        result = {}
        try:
            # This is the probe thread's own connection, never a response guard's.
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout='2s'")
                cursor.execute("SET lock_timeout='1s'")
            for name, probe in checks.items():
                try:
                    probe()
                except Exception:
                    result[name] = False
                else:
                    result[name] = True
        finally:
            connections.close_all()
        return result

    def _valkey(self):
        """The limiter's already authenticated connection must respond promptly."""
        if self.client.ping() is not True:
            raise ValueError("Valkey health is unavailable.")

    def _storage(self):
        """Overridden export/media roots retain owner-only permissions after startup."""
        for name in ("reports", "media"):
            private_directory(self.configuration.paths[name])

    def authorized_metrics(self, authorization):
        """Compare a bounded exact bearer value, never its hash or an input URL."""
        if type(authorization) is not str or not authorization.startswith("Bearer "):
            return False
        try:
            value = authorization[7:].encode("ascii")
        except UnicodeError:
            return False
        return len(value) == 43 and hmac.compare_digest(value, self.metrics_token)

    def metrics(self):
        """Bound the entire scrape, including disk, SQL and broker observations."""
        value = self._metrics.read(self._collect_metrics, unavailable=None)
        if value is None:
            raise ValueError("Metrics observation is unavailable.")
        return value

    def _collect_metrics(self):
        """Probe-owned SQL connections close even when a metric source fails."""
        from django.db import connection, connections

        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout='2s'")
                cursor.execute("SET lock_timeout='1s'")
            return self._metric_lines()
        finally:
            connections.close_all()

    def _metric_lines(self):
        """Expose finite foundational gauges; later owners add their own metrics."""
        from django.db import connection

        lines = [
            "# HELP stewardship_dependency_up Internal readiness dependency.",
            "# TYPE stewardship_dependency_up gauge",
        ]
        # A metrics scrape has its own deadline. Never spend it waiting on a
        # nested readiness refresh; missing/stale observations are omitted.
        for name, ready in (self._readiness.cached() or {}).items():
            lines.append(
                f'stewardship_dependency_up{{dependency="{name}"}} {int(ready)}'
            )
        lines += [
            "# HELP stewardship_storage_available_bytes Available private-store bytes.",
            "# TYPE stewardship_storage_available_bytes gauge",
        ]
        for name in ("reports", "media"):
            lines.append(
                f'stewardship_storage_available_bytes{{store="{name}"}} '
                f"{shutil.disk_usage(self.configuration.paths[name]).free}"
            )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()"
            )
            connections = cursor.fetchone()[0]
        lines += [
            "# HELP stewardship_database_connections Connections to this database.",
            "# TYPE stewardship_database_connections gauge",
            f"stewardship_database_connections {connections}",
        ]
        lines += http_metric_lines(self.client)
        return "\n".join(lines) + "\n"


HTTP_KEY = "stewardship:ops:v1:http"
BUCKETS_MS = (50, 100, 250, 500, 1000, 5000)
HTTP_SCRIPT = """
redis.call('HINCRBY', KEYS[1], ARGV[1], 1)
redis.call('HINCRBY', KEYS[1], 'count', 1)
redis.call('HINCRBY', KEYS[1], 'milliseconds', ARGV[2])
local last = #ARGV
if KEYS[2] then last = last - 3 end
for i=3,last do redis.call('HINCRBY', KEYS[1], ARGV[i], 1) end
if KEYS[2] then
  local step = ARGV[last + 1]
  redis.call('HINCRBY', KEYS[2], step .. '_count', 1)
  redis.call('HINCRBY', KEYS[2], step .. '_milliseconds', ARGV[2])
  redis.call('HINCRBY', KEYS[2], step .. '_slow', ARGV[last + 2])
  redis.call('EXPIRE', KEYS[2], ARGV[last + 3])
end
return 1
"""

# The speed of the Family form (#3802; admin-portal spec, "Speed of the Family
# form"). These three say when System health warns, and the page's words follow
# them; the help topic's words are held to them by a test.
# A request is slow when it took longer than this,
FAMILY_SLOW_SECONDS = 5
# and a step is slow when it had at least this many requests in the window
FAMILY_SLOW_REQUESTS = 10
# and more than this share of them were slow. The words say "Most Families".
FAMILY_SLOW_PERCENT = 50

# The counts are kept in slots of this length. The window is the current slot
# and this many before it, so it is a little longer than the page's "about the
# last 15 minutes".
FAMILY_SLOT_SECONDS = 5 * 60
FAMILY_EARLIER_SLOTS = 3
FAMILY_WINDOW_MINUTES = FAMILY_SLOT_SECONDS * FAMILY_EARLIER_SLOTS // 60
# The warning judges the finished slots alone, so it can change only when a
# slot ends. It is over at most this long after the last slow request.
FAMILY_LAG_MINUTES = FAMILY_WINDOW_MINUTES + FAMILY_SLOT_SECONDS // 60
# Longer than the window, so that no slot ends while it is still read.
FAMILY_EXPIRE_SECONDS = 3600
# The two counted routes, by name: a path can hold a Family's link.
FAMILY_STEPS = {"family:form": "form", "family:submit": "submit"}


def family_key(slot):
    """One slot's key. It names the limit: during an update that changes it,
    the old and the new processes count apart, so neither misreads the other."""
    return f"stewardship:ops:v1:family:{FAMILY_SLOW_SECONDS}:{slot}"


def family_step(request, status):
    """Which counted step of the Family form this answer is, else None.

    A refusal (4xx) is quick and would hide slow successes; a slow failure
    (5xx) is still slow. An answer given before the address was looked up,
    such as another middleware's, is of no step.
    """
    if request.method != "POST" or not (200 <= status < 300 or status >= 500):
        return None
    match = getattr(request, "resolver_match", None)
    return None if match is None else FAMILY_STEPS.get(match.view_name)


def record_http(client, status, seconds, *, step=None, now=0):
    """One atomic best-effort observation shared by web processes and replicas.

    With ``step`` (``family_step``) the same call counts it in the slot of
    ``now``, after the counters that ``/metrics`` shows, so a fault in the
    slot cannot cost them anything.
    """
    if type(status) is not int or not 100 <= status <= 599:
        raise ValueError("HTTP metric status is invalid.")
    milliseconds = max(0, min(3600000, round(seconds * 1000)))
    script = client.register_script(HTTP_SCRIPT)
    keys = [HTTP_KEY]
    args = [
        f"status_{status // 100}",
        milliseconds,
        *(f"le_{bound}" for bound in BUCKETS_MS if milliseconds <= bound),
    ]
    if step is not None:
        keys.append(family_key(int(now) // FAMILY_SLOT_SECONDS))
        slow = int(milliseconds > FAMILY_SLOW_SECONDS * 1000)
        args += [step, slow, FAMILY_EXPIRE_SECONDS]
    script(keys=keys, args=args)


def _counter(raw, name):
    """Accept only bounded nonnegative integer counters from a metric hash."""
    value = raw.get(name.encode(), raw.get(name, b"0"))
    if isinstance(value, str):
        value = value.encode("ascii")
    if type(value) is not bytes or re.fullmatch(rb"[0-9]{1,19}", value) is None:
        raise ValueError("HTTP metrics are unavailable.")
    return int(value)


@dataclass(frozen=True)
class StepSpeed:
    """One step's requests in the window: how many, their total time and how
    many of them took longer than ``FAMILY_SLOW_SECONDS``. ``mostly_slow`` is
    whether System health warns of the step."""

    step: str
    count: int
    milliseconds: int
    slow: int
    mostly_slow: bool = False

    @property
    def average_seconds(self):
        """The average time, or None with no request to average."""
        return self.milliseconds / self.count / 1000 if self.count else None


def mostly_slow(count, slow):
    """Whether ``slow`` of ``count`` requests are enough to warn."""
    return count >= FAMILY_SLOW_REQUESTS and slow * 100 > count * FAMILY_SLOW_PERCENT


def _step_totals(slots, step):
    """One step's count, milliseconds and slow requests over ``slots``."""
    count, milliseconds, slow = (
        sum(_counter(slot, f"{step}_{name}") for slot in slots)
        for name in ("count", "milliseconds", "slow")
    )
    if slow > count:
        raise ValueError("The speed of the Family form is unavailable.")
    return count, milliseconds, slow


def family_speed(client, now):
    """Each step's ``StepSpeed`` in the window that ends at ``now``, or None.

    None means not known: no answer, or a value that no web process writes. It
    is never an error of the page that asks, and never shown as 0. ``now`` is
    this host's clock, as for ``record_http``: after a jump of the clock the
    window is empty or short until new requests fill it.

    The figures include the running slot; ``mostly_slow`` leaves it out, so
    that near the limit the warning does not come and go with each request.
    """
    try:
        newest = int(now) // FAMILY_SLOT_SECONDS
        # One round trip. The web login may not use MULTI, hence no transaction.
        reads = client.pipeline(transaction=False)
        for back in range(FAMILY_EARLIER_SLOTS + 1):
            reads.hgetall(family_key(newest - back))
        slots = reads.execute()
        found = []
        for step in FAMILY_STEPS.values():
            finished, _, finished_slow = _step_totals(slots[1:], step)
            found.append(
                StepSpeed(
                    step,
                    *_step_totals(slots, step),
                    mostly_slow=mostly_slow(finished, finished_slow),
                )
            )
        return tuple(found)
    except Exception:
        # Independent health/admission owners report Valkey outages.
        debug_swallowed("the speed of the Family form is unavailable")
        return None


def http_metric_lines(client):
    """Untrusted/corrupt cache values cannot inject Prometheus labels or text."""
    raw = client.hgetall(HTTP_KEY)

    def count(name):
        """This hash's counter."""
        return _counter(raw, name)

    lines = [
        "# HELP stewardship_http_responses_total HTTP responses by status class.",
        "# TYPE stewardship_http_responses_total counter",
    ]
    for status in range(1, 6):
        lines.append(
            f'stewardship_http_responses_total{{class="{status}xx"}} '
            f"{count(f'status_{status}')}"
        )
    lines += [
        "# HELP stewardship_http_duration_seconds Request duration before streaming.",
        "# TYPE stewardship_http_duration_seconds histogram",
    ]
    for bound in BUCKETS_MS:
        lines.append(
            f'stewardship_http_duration_seconds_bucket{{le="{bound / 1000:g}"}} '
            f"{count(f'le_{bound}')}"
        )
    lines += [
        f'stewardship_http_duration_seconds_bucket{{le="+Inf"}} {count("count")}',
        f"stewardship_http_duration_seconds_count {count('count')}",
        f"stewardship_http_duration_seconds_sum {count('milliseconds') / 1000:g}",
    ]
    return lines


class HttpMetricsMiddleware:
    """Best-effort telemetry must not change request authentication or availability."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        """Health scrapes and monitors do not inflate user-request counters."""
        from django.conf import settings

        start = monotonic()
        response = self.get_response(request)
        runtime = getattr(settings, "STEWARDSHIP_HEALTH_RUNTIME", None)
        if isinstance(runtime, RuntimeHealth) and request.path_info not in {
            "/health/live",
            "/health/ready",
            "/metrics",
            "/status",
        }:
            # Independent health/admission owners report Valkey outages.
            with suppress(Exception):
                record_http(
                    runtime.counters,
                    response.status_code,
                    monotonic() - start,
                    step=family_step(request, response.status_code),
                    now=time(),
                )
        return response
