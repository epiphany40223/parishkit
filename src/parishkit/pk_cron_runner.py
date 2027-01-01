"""Cron-friendly scheduled job runner support."""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import math
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Any

from parishkit.child_start import start_child
from parishkit.cli_arguments import add_common_arguments
from parishkit.cli_options import (
    default_config_dir,
    default_run_dir,
    resolve_common_options,
)
from parishkit.config import (
    ConfigData,
    ConfigError,
    load_yaml_config,
    reject_unknown_keys,
)
from parishkit.logging import log_extra, setup_logging

EXIT_SUCCESS = 0
EXIT_JOB_FAILED = 1
EXIT_CONFIG_ERROR = 2
EXIT_LOCKED = 3
EXIT_TIMEOUT = 4

# Every job has a time limit (PS-R-012). A job without a configured
# ``timeout`` gets the default; a configured one must be a whole number of
# seconds between 1 and the upper bound.
DEFAULT_JOB_TIMEOUT = 3600.0
MAX_JOB_TIMEOUT = 86400.0

DEFAULT_RUNNER_CONFIG = default_config_dir() / "runner.yaml"
_IMPORTED_DEFAULT_RUNNER_CONFIG = DEFAULT_RUNNER_CONFIG
DEFAULT_LOCK_FILE = default_run_dir() / "runner.lock"
SENSITIVE_WORDS = ("TOKEN", "SECRET", "PASSWORD", "PASS", "KEY", "CREDENTIAL", "AUTH")
MAX_CAPTURED_OUTPUT_BYTES = 200_000
EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b([A-Z0-9_.-]*(?:TOKEN|SECRET|PASSWORD|PASS|KEY|CREDENTIAL|AUTH)"
    r"[A-Z0-9_.-]*)\s*[:=]\s*([^\s,;]+)"
)
LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_./~+=-]{32,}\b")


@dataclass(frozen=True)
class LockConfig:
    """Settings controlling the single-instance runner lock.

    ``stale_after`` bounds how long a lock may persist before it is considered
    abandoned; ``stale_action`` chooses what to do when a stale lock is found.
    """

    path: Path = field(default_factory=lambda: default_run_dir() / "runner.lock")
    stale_after: timedelta | None = None
    stale_action: str = "exit-and-alert"


@dataclass(frozen=True)
class JobConfig:
    """A single command the runner can execute.

    ``command`` is an argv list (never a shell string). ``timeout`` is the
    job's time limit in seconds; it is required to be positive and at most
    ``MAX_JOB_TIMEOUT`` (PS-R-012), and defaults to ``DEFAULT_JOB_TIMEOUT``.
    Disabled jobs are skipped unless explicitly requested.
    """

    name: str
    command: list[str]
    enabled: bool = True
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    timeout: float = DEFAULT_JOB_TIMEOUT

    def __post_init__(self) -> None:
        """Refuse a missing, non-positive or over-long time limit (PS-R-012).

        Library callers may pass fractional seconds; configuration and CLI
        values are checked more strictly by ``parse_job_timeout``.
        """
        timeout = self.timeout
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, int | float)
            or not 0 < timeout <= MAX_JOB_TIMEOUT
        ):
            raise ConfigError(
                f"job {self.name} timeout must be a number of seconds above 0 "
                f"and at most {int(MAX_JOB_TIMEOUT)}"
            )


@dataclass(frozen=True)
class RunnerConfig:
    """Fully resolved runner configuration for a single invocation.

    Aggregates the lock settings and the ordered list of jobs along with
    failure and Slack-notification policy. ``context`` is an optional label
    prepended to summary messages so multiple deployments are distinguishable.
    """

    lock: LockConfig = field(default_factory=LockConfig)
    jobs: list[JobConfig] = field(default_factory=list)
    stop_on_first_failure: bool = True
    notify_success: bool = False
    context: str | None = None
    include_output_in_slack: bool = False


@dataclass(frozen=True)
class JobResult:
    """Captured outcome of running one job.

    ``timed_out`` distinguishes a job killed for exceeding its timeout from one
    that merely returned a non-zero exit code, since the two are reported and
    exit-coded differently. ``stopped`` says why the runner stopped a job, a
    timeout included. ``finished`` is False when the runner cannot
    vouch that a stopped job's group ended. ``started`` is False when the job
    never ran. ``problems`` carries the stop and start reports a caller must
    keep, since the module logger may not reach the caller's own log.
    """

    name: str
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    # False when a stopped job's group may still be running: some of it
    # survived KILL and its leader was left unreaped, or the leader was
    # reaped outside the runner, so its group could not be signalled again
    # (PS-R-009, PS-R-015).
    finished: bool = True
    # Seconds from just before the job started until its result was known.
    elapsed: float = 0.0
    # False when the job never ran: it could not be spawned, or run_job
    # refused to start it (``stderr`` and ``problems`` say why).
    started: bool = True
    # Reports from starting or stopping the job, in order, as also logged: a
    # refused or failed group signal, a leader reaped outside the runner, a
    # group that survived KILL, or why the job did not start (PS-R-015).
    problems: tuple[str, ...] = ()
    # Why the runner stopped the job: "timeout", "output" (it passed
    # ``output_limit``) or the reason ``watch`` gave. None when the job ended
    # by itself, also when members it left behind were then stopped.
    stopped: str | None = None
    # True when the job wrote more than ``output_limit``, also when it ended by
    # itself before it could be stopped for that.
    output_exceeded: bool = False

    @property
    def ok(self) -> bool:
        """Return True only if the job ended by itself, whole, with status 0.

        One that wrote more than ``output_limit`` is not ok.
        """
        return (
            self.returncode == 0
            and not self.timed_out
            and self.stopped is None
            and not self.output_exceeded
            and self.finished
        )

    @property
    def end_signal(self) -> int | None:
        """Return the signal that ended the job's leader, if one did.

        None for an exit status, and for a job the runner stopped, whose
        signals are the runner's own (``timed_out`` and ``stopped`` say so).
        """
        if self.timed_out or self.stopped is not None or self.returncode >= 0:
            return None
        return -self.returncode


def redacted_runner_config(config: RunnerConfig) -> dict[str, Any]:
    """Return a JSON-friendly runner config view with secrets redacted."""
    return {
        "lock": {
            "path": str(config.lock.path),
            "stale_after": (
                config.lock.stale_after.total_seconds()
                if config.lock.stale_after is not None
                else None
            ),
            "stale_action": config.lock.stale_action,
        },
        "jobs": [
            {
                "name": job.name,
                "command": _redacted_command(job.command),
                "enabled": job.enabled,
                "cwd": str(job.cwd) if job.cwd is not None else None,
                "env": _redacted_env(job.env),
                "timeout": job.timeout,
            }
            for job in config.jobs
        ],
        "stop_on_first_failure": config.stop_on_first_failure,
        "notify_success": config.notify_success,
        "context": config.context,
        "include_output_in_slack": config.include_output_in_slack,
    }


def _redacted_env(env: Mapping[str, str]) -> dict[str, str]:
    """Redact likely secret values from a job environment mapping."""
    return {
        key: "[redacted]" if _looks_sensitive(key) else value
        for key, value in env.items()
    }


def _redacted_command(command: Sequence[str]) -> list[str]:
    """Redact likely secret CLI argument values from a command list."""
    redacted: list[str] = []
    redact_next = False
    for token in command:
        if redact_next:
            redacted.append("[redacted]")
            redact_next = False
            continue
        if "=" in token:
            key, value = token.split("=", 1)
            redacted.append(f"{key}=[redacted]" if _looks_sensitive(key) else token)
            continue
        redacted.append(token)
        if token.startswith("-") and _looks_sensitive(token):
            redact_next = True
    return redacted


def _looks_sensitive(value: str) -> bool:
    """Return whether a key or flag name is likely to carry a secret."""
    upper = value.upper().replace("-", "_")
    return any(word in upper for word in SENSITIVE_WORDS)


class RunnerError(RuntimeError):
    """Base runner exception with a cron-friendly exit code."""

    exit_code = EXIT_JOB_FAILED


class LockUnavailable(RunnerError):
    """Raised when the runner lock is held or cannot be acquired safely."""

    exit_code = EXIT_LOCKED


class RunnerConfigError(RunnerError):
    """Raised for invalid runner configuration or job selection."""

    exit_code = EXIT_CONFIG_ERROR


def parse_duration(value: str | int | float | None) -> float | None:
    """Parse a duration into seconds.

    Accepts ``None``/empty (returns ``None``), a non-negative number (treated
    as seconds), or a string with a unit suffix: ``s``, ``m``, ``h``, or ``d``
    (e.g. ``"30m"``). Booleans and other types are rejected. String values must
    be a positive integer followed by a valid unit. Raises ``ConfigError`` on
    any malformed input.
    """
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ConfigError("duration must be a string or number")
    if isinstance(value, int | float):
        if value < 0:
            raise ConfigError("duration must be non-negative")
        return float(value)
    if not isinstance(value, str):
        raise ConfigError("duration must be a string or number")
    unit = value[-1]
    number = value[:-1]
    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if unit not in multipliers or not number.isdigit() or int(number) < 1:
        raise ConfigError(f"invalid duration: {value}")
    return float(int(number) * multipliers[unit])


def parse_job_timeout(value: str | int | float | None, key: str = "timeout") -> float:
    """Parse a job time limit, applying the default and the bounds (PS-R-012).

    ``None`` or empty means "not set" and yields ``DEFAULT_JOB_TIMEOUT``. Any
    other value goes through ``parse_duration`` and must then be a whole
    number of seconds from 1 to ``MAX_JOB_TIMEOUT``; ``0``, fractions and
    values above the bound raise ``ConfigError`` naming ``key``.
    """
    seconds = parse_duration(value)
    if seconds is None:
        return DEFAULT_JOB_TIMEOUT
    if not seconds.is_integer() or not 1 <= seconds <= MAX_JOB_TIMEOUT:
        raise ConfigError(
            f"{key} must be a whole number of seconds from 1 to "
            f"{int(MAX_JOB_TIMEOUT)} (for example 15m or 2h)"
        )
    return seconds


def _path(value: Any, key: str) -> Path | None:
    """Read a path config value."""
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string path")
    return Path(value).expanduser()


def _string_list(value: Any, key: str) -> list[str]:
    """Read a string list config value."""
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) for v in value)
    ):
        raise ConfigError(f"{key} must be a non-empty list of strings")
    return value


def _bool_value(value: Any, key: str, *, default: bool) -> bool:
    """Read a boolean config value."""
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be a boolean")
    return value


def _optional_string(value: Any, key: str) -> str | None:
    """Read an optional string config value."""
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value


def _choice(value: Any, key: str, choices: set[str], *, default: str) -> str:
    """Validate a scalar config value against allowed choices."""
    if value is None:
        return default
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    if value not in choices:
        raise ConfigError(f"{key} must be one of: {', '.join(sorted(choices))}")
    return value


def load_runner_config(path: Path) -> RunnerConfig:
    """Load runner YAML configuration from disk."""
    data = load_yaml_config(path, required=True)
    return parse_runner_config(data, base_dir=path.parent)


def parse_runner_config(
    data: ConfigData,
    *,
    base_dir: Path | None = None,
) -> RunnerConfig:
    """Parse runner config.

    Each scalar is normalized at the boundary so the rest of the runner can
    work with typed configuration values.
    """
    lock_data = data.get("lock", {})
    if not isinstance(lock_data, dict):
        raise ConfigError("lock must be a mapping")
    reject_unknown_keys(lock_data, {"path", "stale_after", "stale_action"}, "lock")
    runner_data = data.get("runner", {})
    if not isinstance(runner_data, dict):
        raise ConfigError("runner must be a mapping")
    reject_unknown_keys(
        runner_data,
        {"stop_on_first_failure", "notify_success", "context"},
        "runner",
    )
    slack_data = data.get("slack", {})
    if not isinstance(slack_data, dict):
        raise ConfigError("slack must be a mapping")
    reject_unknown_keys(
        slack_data,
        {
            "token_file",
            "channel",
            "level",
            "notify_success",
            "context",
            "include_output",
        },
        "slack",
    )

    lock_path = _path(lock_data.get("path"), "lock.path") or (
        default_run_dir() / "runner.lock"
    )
    # Relative paths are resolved against the config file's directory so a
    # config remains portable regardless of the process working directory.
    if base_dir and not lock_path.is_absolute():
        lock_path = base_dir / lock_path
    stale_after = parse_duration(lock_data.get("stale_after"))
    stale_action = _choice(
        lock_data.get("stale_action"),
        "lock.stale_action",
        {"exit-and-alert", "remove-and-continue", "fail-closed"},
        default="exit-and-alert",
    )
    runner_context = _optional_string(runner_data.get("context"), "runner.context")
    slack_context = _optional_string(slack_data.get("context"), "slack.context")

    jobs_raw = data.get("jobs", [])
    if not isinstance(jobs_raw, list):
        raise ConfigError("jobs must be a list")
    jobs = [_parse_job(job, base_dir=base_dir) for job in jobs_raw]
    _validate_unique_job_names(jobs)

    return RunnerConfig(
        lock=LockConfig(
            path=lock_path,
            stale_after=timedelta(seconds=stale_after) if stale_after else None,
            stale_action=stale_action,
        ),
        jobs=jobs,
        stop_on_first_failure=_bool_value(
            runner_data.get("stop_on_first_failure"),
            "runner.stop_on_first_failure",
            default=True,
        ),
        # Prefer the slack section but fall back to the runner section so older
        # configs that placed notify_success under runner: still work.
        notify_success=_bool_value(
            slack_data.get("notify_success", runner_data.get("notify_success")),
            "slack.notify_success",
            default=False,
        ),
        # runner.context wins over slack.context when both are present.
        context=runner_context or slack_context,
        include_output_in_slack=_bool_value(
            slack_data.get("include_output"),
            "slack.include_output",
            default=False,
        ),
    )


def _parse_job(raw: Any, *, base_dir: Path | None) -> JobConfig:
    """Parse one configured runner job."""
    if not isinstance(raw, dict):
        raise ConfigError("each job must be a mapping")
    reject_unknown_keys(
        raw, {"name", "command", "enabled", "cwd", "env", "timeout"}, "job"
    )
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise ConfigError("job.name must be a non-empty string")
    command = _string_list(raw.get("command"), f"job {name}.command")
    cwd = _path(raw.get("cwd"), f"job {name}.cwd")
    if base_dir and cwd is not None and not cwd.is_absolute():
        cwd = base_dir / cwd
    env = raw.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ConfigError(f"job {name}.env must be a mapping of strings")
    return JobConfig(
        name=name,
        command=command,
        enabled=_bool_value(raw.get("enabled"), f"job {name}.enabled", default=True),
        cwd=cwd,
        env=env,
        timeout=parse_job_timeout(raw.get("timeout"), f"job {name}.timeout"),
    )


def _validate_unique_job_names(jobs: list[JobConfig]) -> None:
    """Validate unique job names."""
    seen: set[str] = set()
    duplicates: set[str] = set()
    for job in jobs:
        if job.name in seen:
            duplicates.add(job.name)
        seen.add(job.name)
    if duplicates:
        raise ConfigError(f"duplicate job name(s): {', '.join(sorted(duplicates))}")


class LockFile:
    """Exclusive single-instance lock backed by an on-disk lock file.

    Used as a context manager around a runner invocation to guarantee that
    only one runner runs at a time. Each instance generates a unique token
    written into the lock metadata; release only removes the file when that
    token still matches, so a process never deletes a lock owned by a
    different, newer runner.
    """

    def __init__(
        self,
        config: LockConfig,
        *,
        command: list[str],
        timeout: float | None = None,
    ) -> None:
        """Prepare a lock for ``config.path`` with a fresh ownership token."""
        self.config = config
        self.command = command
        self.timeout = timeout
        self.path = config.path
        self._acquired = False
        self._token = uuid.uuid4().hex

    def __enter__(self) -> LockFile:
        """Acquire the lock on entry and return self."""
        self.acquire()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        """Release the lock on exit, whether or not the body raised."""
        self.release()

    def acquire(self) -> None:
        """Acquire the cron runner lock or raise ``LockUnavailable``.

        Creation uses ``O_CREAT | O_EXCL`` so the lock file is created
        atomically: if it already exists, ``_handle_existing_lock`` decides
        whether the lock is stale and may be removed. The whole sequence runs
        under ``_stale_recovery_guard`` so concurrent runners do not race while
        clearing a stale lock. A second ``FileExistsError`` after recovery means
        another process won the race, which is reported rather than overwritten.
        """
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        metadata = self._metadata()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._stale_recovery_guard():
                try:
                    fd = os.open(self.path, flags, 0o600)
                except FileExistsError:
                    # Lock present: drop it only if stale, then retry once.
                    self._handle_existing_lock()
                    try:
                        fd = os.open(self.path, flags, 0o600)
                    except FileExistsError as exc:
                        raise LockUnavailable(
                            "runner lock changed while recovering stale lock: "
                            f"{self.path}"
                        ) from exc
                self._write_metadata(fd, metadata)
        except OSError as exc:
            raise LockUnavailable(f"runner lock failed: {self.path}: {exc}") from exc

    def _write_metadata(self, fd: int, metadata: dict[str, Any]) -> None:
        """Write lock metadata to the open descriptor and register the lock.

        Takes ownership of ``fd``. The contents are flushed and fsynced so the
        token survives a crash. On write failure the partial lock file is
        removed before re-raising. On success the lock is appended to
        ``_ACTIVE_LOCKS`` so signal handlers can release it during shutdown.
        """
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as lock_file:
                json.dump(metadata, lock_file, indent=2)
                lock_file.flush()
                os.fsync(lock_file.fileno())
        except OSError:
            with suppress(FileNotFoundError):
                self.path.unlink()
            raise
        self._acquired = True
        _ACTIVE_LOCKS.append(self)

    @contextmanager
    def _stale_recovery_guard(self) -> Iterator[None]:
        """Serialize stale-lock recovery between runner processes.

        Holds an exclusive ``flock`` on a sibling ``.recovery`` file for the
        duration of the acquire attempt. The advisory flock (separate from the
        O_EXCL lock file itself) prevents two runners from simultaneously
        deciding the same stale lock can be removed and both proceeding.
        """
        guard_path = self.path.with_name(f"{self.path.name}.recovery")
        with guard_path.open("a+", encoding="utf-8") as guard_file:
            fcntl.flock(guard_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(guard_file.fileno(), fcntl.LOCK_UN)

    def release(self) -> None:
        """Release this runner's lock file if we still own it.

        Safe to call more than once. The on-disk token is re-read and compared
        to ours before unlinking so we never delete a lock that a different
        runner has since taken over (e.g. after stale recovery elsewhere).
        """
        if self._acquired:
            metadata = read_lock_metadata(self.path)
            if metadata.get("token") == self._token:
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logging.getLogger("parishkit.pk_cron_runner").warning(
                        "failed to remove runner lock %s: %s", self.path, exc
                    )
            self._acquired = False
            if self in _ACTIVE_LOCKS:
                _ACTIVE_LOCKS.remove(self)

    def _metadata(self) -> dict[str, Any]:
        """Build lock metadata for the current process."""
        return {
            "host": socket.gethostname(),
            "pid": os.getpid(),
            "command": _redacted_command(self.command),
            "start_time": datetime.now(UTC).isoformat(),
            "timeout": self.timeout,
            "token": self._token,
        }

    def _handle_existing_lock(self) -> None:
        """Decide what to do about a pre-existing lock file.

        Reads the existing metadata and raises ``LockUnavailable`` if the lock
        is unreadable or still active. If it is stale, the configured
        ``stale_action`` governs the outcome: ``remove-and-continue`` deletes it
        (after re-reading to confirm it has not changed) so acquisition can
        retry; ``fail-closed`` and the default both refuse to proceed.
        """
        metadata = read_lock_metadata(self.path)
        if not metadata:
            raise LockUnavailable(f"runner lock metadata is unavailable: {self.path}")
        stale = is_lock_stale(metadata, self.config.stale_after)
        if not stale:
            raise LockUnavailable(f"runner lock is active: {self.path}")
        if self.config.stale_action == "remove-and-continue":
            current_metadata = read_lock_metadata(self.path)
            if current_metadata != metadata:
                raise LockUnavailable(
                    f"runner lock changed while checking stale lock: {self.path}"
                )
            with suppress(FileNotFoundError):
                self.path.unlink()
            return
        if self.config.stale_action == "fail-closed":
            raise LockUnavailable(f"runner lock is stale; failing closed: {self.path}")
        raise LockUnavailable(f"runner lock is stale: {self.path}")


def read_lock_metadata(path: Path) -> dict[str, Any]:
    """Read lock metadata, returning an empty dict if missing or malformed.

    A missing file or corrupt JSON yields ``{}`` so callers can treat an
    unreadable lock uniformly rather than crashing.
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def is_lock_stale(metadata: dict[str, Any], stale_after: timedelta | None) -> bool:
    """Report whether a lock has aged past ``stale_after``.

    Returns ``False`` when staleness checking is disabled (``stale_after`` is
    ``None``). A missing or unparseable ``start_time`` is treated as stale.
    Naive timestamps are assumed to be UTC for the age comparison.
    """
    if stale_after is None:
        return False
    raw_start = metadata.get("start_time")
    if not isinstance(raw_start, str):
        return True
    try:
        start = datetime.fromisoformat(raw_start)
    except ValueError:
        return True
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    return datetime.now(UTC) - start > stale_after


@dataclass(frozen=True)
class TimeoutRecord:
    """What a job's time limit stopped, for the timeout record (PS-R-014).

    ``limit`` and ``elapsed`` are in seconds; ``elapsed`` is measured from
    just before the job started to the moment its limit was found passed.
    ``pgid`` is the job's process group, which is stopped next.
    """

    job: str
    limit: float
    elapsed: float
    pgid: int


TimeoutRecorder = Callable[[TimeoutRecord], None]


def log_timeout(record: TimeoutRecord, logger: logging.Logger | None = None) -> None:
    """Write the default timeout record: one ERROR line in the runner's log.

    The CLI's logger writes it to the persistent JSONL log file and, at
    ERROR, to standard error (PS-R-014).
    """
    (logger or logging.getLogger(_LOGGER_NAME)).error(
        "job %s timed out: limit %ss, elapsed %.1fs; stopping its process group %s",
        record.job,
        f"{record.limit:g}",
        record.elapsed,
        record.pgid,
    )


def _record_timeout(on_timeout: TimeoutRecorder | None, record: TimeoutRecord) -> None:
    """Hand a timeout record to the caller's recorder, never failing the job.

    A recorder that raises does not change the job's outcome; the timeout is
    then still reported on standard error (PS-R-014).
    """
    try:
        (on_timeout or log_timeout)(record)
    except Exception as exc:  # any failure: the record must not mask the timeout
        with suppress(OSError, ValueError):
            print(
                f"pk-cron-runner: job {record.job} timed out: limit "
                f"{record.limit:g}s, elapsed {record.elapsed:.1f}s "
                f"(timeout record failed: {exc})",
                file=sys.stderr,
            )


# The runner's own reasons for a stop; ``watch`` may not use them.
STOP_TIMEOUT = "timeout"
STOP_OUTPUT = "output"
# In a StopRecord only, never in ``JobResult.stopped``: members a job left
# behind, and an exception that ended the supervision.
STOP_LEFTOVERS = "leftovers"
STOP_ERROR = "error"
_RUNNER_REASONS = {STOP_TIMEOUT, STOP_OUTPUT, STOP_LEFTOVERS, STOP_ERROR}


def _check_seconds(name: str, value: Any) -> None:
    """Refuse a limit that is not a number of seconds in bounds (PS-R-012)."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or not 0 <= value <= MAX_JOB_TIMEOUT
    ):
        raise ValueError(f"{name} must be from 0 to {MAX_JOB_TIMEOUT:g} seconds")


@dataclass(frozen=True)
class Stop:
    """A caller's request, from ``watch``, to stop its job.

    ``reason`` becomes ``JobResult.stopped``. ``grace`` is the seconds
    between TERM and KILL.
    """

    reason: str
    grace: float

    def __post_init__(self) -> None:
        """Refuse an empty reason, one of the runner's own, or a bad grace."""
        if not isinstance(self.reason, str) or not self.reason:
            raise ValueError("a stop needs a reason")
        if self.reason in _RUNNER_REASONS:
            raise ValueError(f"the stop reason {self.reason!r} is the runner's own")
        _check_seconds("grace", self.grace)


@dataclass(frozen=True)
class StopRecord:
    """What a stop is about to end, and why, for ``on_stop`` (PS-R-014).

    ``reason`` is ``JobResult.stopped``'s, or ``"leftovers"`` or ``"error"``.
    ``limit`` is the limit that was passed: seconds for a timeout, bytes for
    ``"output"``, None for the rest (the caller knows its own). ``elapsed``
    and ``pgid`` are as in ``TimeoutRecord``.
    """

    job: str
    reason: str
    limit: float | None
    elapsed: float
    pgid: int


StopRecorder = Callable[[StopRecord], None]
Watch = Callable[[], Stop | None]


def _stop_line(record: StopRecord) -> str:
    """Return the one-line text of a stop record."""
    unit = " bytes" if record.reason == STOP_OUTPUT else "s"
    limit = "" if record.limit is None else f"limit {record.limit:.15g}{unit}, "
    return (
        f"job {record.job} is being stopped ({record.reason}): {limit}"
        f"elapsed {record.elapsed:.1f}s; stopping its process group {record.pgid}"
    )


def run_job(
    job: JobConfig,
    *,
    base_env: Mapping[str, str],
    on_timeout: TimeoutRecorder | None = None,
    on_start: Callable[[int], None] | None = None,
    watch: Watch | None = None,
    stop_grace: float | None = None,
    reap_limit: float | None = None,
    pass_fds: Sequence[int] = (),
    output_limit: int | None = None,
    stop_leftovers: bool = False,
    on_stop: StopRecorder | None = None,
) -> JobResult:
    """Run one job to completion and capture its result.

    This is the library entry point. The child's environment is exactly
    ``base_env`` with the job's ``env`` layered on top: the caller chooses
    the base (the CLI passes its own environment; PS-R-002), and nothing is
    inherited here. Standard input is ``/dev/null`` (PS-R-005); output is
    spooled to temporary files and read back with a size limit; and the
    child runs in its own session/process group (``start_new_session=True``)
    so a timeout can signal the whole group rather than orphaning
    grandchildren. The steps are kept explicit so operational behavior stays
    easy to audit and test.

    The job is refused (``started=False``) unless ``SIGCHLD`` is at its
    default: with it ignored the kernel reaps the job itself and ``Popen``
    reports exit 0 for a job that failed. Nothing else in the process may
    reap the job either (``waitpid(-1)``, ``os.wait``, a reaping handler).

    This call blocks until the job's result is known. A job's ``Popen`` must
    be stopped only by the thread running ``run_job``; another thread's stop
    would race this one's reap. To cancel, another thread leaves a request
    that ``watch`` finds.

    The other arguments are for a caller that supervises its job (#2723).
    Left out, each keeps the behavior above. All are called on this thread,
    and must bound their own work, since they delay a stop:

    - ``on_start(pid)`` is called once the job runs.
    - ``watch()`` is called at once, then about every ``WATCH_SECONDS``, also
      during a stop's grace. It returns None, or a ``Stop``. One returned
      during a grace can only shorten what is left of it; the first reason
      stands.
    - ``stop_grace`` and ``reap_limit`` replace ``STOP_GRACE_SECONDS`` and
      ``REAP_LIMIT_SECONDS`` in every stop, except that a ``Stop`` brings its
      own grace.
    - ``pass_fds`` are open in the job under the same numbers.
    - ``output_limit`` stops the job once it has written more bytes than that
      to standard output and error together. One that ends by itself first is
      not ``ok`` either (``output_exceeded``). Output then comes through
      pipes read while the job runs; the result holds as much of it as without
      the limit.
    - ``stop_leftovers`` stops members of the group still running after the
      leader has ended. The job's own result stands. When none is seen, the
      group still gets KILL before the leader is reaped, for a member that
      hid by forking while it was looked for; ``on_stop`` is not called then.
    - ``on_stop(record)`` is given a ``StopRecord`` before the first signal
      of every stop, a timeout's too (then instead of ``on_timeout``). One
      that raises never changes the outcome.

    With ``watch``, ``output_limit`` or ``stop_leftovers`` the job is refused
    where its leader's end cannot be seen without reaping it (PS-R-009), and
    with ``stop_leftovers`` also where ``/proc`` is missing.

    Returns a ``JobResult`` for every outcome of the job, with ``elapsed``
    set: a refused or failed spawn yields ``EXIT_JOB_FAILED`` with
    ``started=False``; a job ended by a signal has a negative ``returncode``
    and ``end_signal`` set; a timeout yields ``EXIT_TIMEOUT`` with
    ``timed_out=True``, after ``on_timeout`` (default ``log_timeout``) is
    given a ``TimeoutRecord`` and the group is stopped. Stop reports are in
    ``problems``. An exception raised into the runner itself while the job
    runs (``KeyboardInterrupt``, a caller's handler raising ``SystemExit``,
    ``MemoryError``, one from ``on_start`` or ``watch``) first stops and reaps
    the job's group, then propagates, so the job never outlives its
    supervisor (PS-R-013). It carries ``job_finished``, which is False when
    the group may still be running, as ``JobResult.finished`` would be.
    """
    for name, seconds in (("stop_grace", stop_grace), ("reap_limit", reap_limit)):
        if seconds is not None:
            _check_seconds(name, seconds)
    if output_limit is not None and (type(output_limit) is not int or output_limit < 1):
        raise ValueError("output_limit must be a whole number of bytes above 0")
    if signal.getsignal(signal.SIGCHLD) is not signal.SIG_DFL:
        return _not_started(
            job,
            "SIGCHLD is not at its default, so the job's exit status could be "
            "lost; refusing to start it",
            0.0,
        )
    polled = watch is not None or output_limit is not None or stop_leftovers
    if polled and not hasattr(os, "waitid"):
        return _not_started(
            job,
            "this Python has no os.waitid, so the job's end could not be seen "
            "without reaping it; refusing to start it",
            0.0,
        )
    if stop_leftovers and not _members_visible():
        return _not_started(
            job,
            "there is no /proc, so processes the job leaves behind could not "
            "be seen; refusing to start it",
            0.0,
        )
    env = {**base_env, **job.env}
    with ExitStack() as stack:
        started = _now()
        try:
            if output_limit is None:
                stdout_file = stack.enter_context(tempfile.TemporaryFile())
                stderr_file = stack.enter_context(tempfile.TemporaryFile())
            else:
                stdout_file = stderr_file = subprocess.PIPE
            # start_child: the job starts with an empty signal mask and every
            # signal at its default, whatever this process inherited (PS-R-003,
            # #2671 H10). Only when something would leak does it start through
            # a small exec wrapper; a command that cannot run then ends with
            # status 127 (a failed job) instead of raising OSError here.
            process = start_child(
                job.command,
                cwd=job.cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                start_new_session=True,
                **({"pass_fds": tuple(pass_fds)} if pass_fds else {}),
            )
        except OSError as exc:
            # No output file, or the command could not be launched at all
            # (e.g. missing executable or cwd).
            return _not_started(job, str(exc), _now() - started)
        run = None
        try:
            # Track the live process so signal handlers can tear it down on
            # shutdown.
            _ACTIVE_PROCESSES.append(process)
            run = _Run(
                job,
                process,
                started,
                on_timeout=on_timeout,
                on_stop=on_stop,
                watch=watch,
                stop_grace=stop_grace,
                reap_limit=reap_limit,
            )
            if output_limit is not None:
                run.output = stack.enter_context(_PipedOutput(process, output_limit))
            if on_start is not None:
                on_start(process.pid)
            if polled:
                run.wait_without_reaping(stop_leftovers)
            else:
                run.wait()
            if run.output is not None:
                stdout, stderr = run.output.finish()
        except BaseException as exc:
            # Anything else leaving the wait or the stop: stop and reap the
            # group before it propagates, so the job does not outlive its
            # supervisor (PS-R-013). A no-op once the leader is reaped, as it
            # is when the CLI's signal handler has already stopped the job.
            if run is None:
                finished = _terminate_process(process, grace=stop_grace)
            else:
                finished = run.stop_after_error()
            # The caller gets no result, so the exception says it (PS-R-015).
            exc.job_finished = finished
            raise
        finally:
            if process in _ACTIVE_PROCESSES:
                _ACTIVE_PROCESSES.remove(process)
        if run.output is None:
            stdout = _read_captured_output(stdout_file)
            stderr = _read_captured_output(stderr_file)
        return JobResult(
            name=job.name,
            returncode=run.returncode(),
            stdout=stdout,
            stderr=stderr,
            timed_out=run.stopped == STOP_TIMEOUT,
            finished=run.finished,
            elapsed=_now() - started,
            problems=tuple(run.problems),
            stopped=run.stopped,
            output_exceeded=run.output is not None and run.output.exceeded,
        )


class _Run:
    """One started job, as the thread running ``run_job`` supervises it.

    Only that thread uses it, and only it signals the job, so a stop cannot
    race the reap (PS-R-009).
    """

    def __init__(
        self,
        job: JobConfig,
        process: subprocess.Popen[bytes],
        started: float,
        *,
        on_timeout: TimeoutRecorder | None,
        on_stop: StopRecorder | None,
        watch: Watch | None,
        stop_grace: float | None,
        reap_limit: float | None,
    ) -> None:
        """Keep ``run_job``'s arguments; ``started`` is its clock reading."""
        self.job = job
        self.process = process
        self.started = started
        self.on_timeout = on_timeout
        self.on_stop = on_stop
        self.watch = watch
        self.stop_grace = stop_grace
        self.reap_limit = reap_limit
        self.output: _PipedOutput | None = None
        self.problems: list[str] = []
        self.stopped: str | None = None
        self.finished = True
        self._next_watch = -math.inf
        self._recorded = False
        self._grace_error: Exception | None = None

    def wait(self) -> None:
        """Wait for the leader and reap it, or stop the job at its limit."""
        try:
            self.process.wait(timeout=self.job.timeout)
        except subprocess.TimeoutExpired:
            self._stop(STOP_TIMEOUT, limit=self.job.timeout)

    def wait_without_reaping(self, stop_leftovers: bool) -> None:
        """Wait for the leader's end while reading output and asking ``watch``.

        The leader stays unreaped until nothing more will be signalled, so a
        stop decided as it ends still reaches only this job's group
        (PS-R-009). A job found ended is never stopped for its limits.
        """
        deadline = _now() + self.job.timeout
        while True:
            self._read_output()
            try:
                ended = _leader_exited(self.process.pid)
            except ChildProcessError:
                self.finished = _reaped_elsewhere(self.process, self.problems)
                return
            if ended:
                break
            if _now() >= deadline:
                return self._stop(STOP_TIMEOUT, limit=self.job.timeout)
            if self.output is not None and self.output.exceeded:
                return self._stop(STOP_OUTPUT, limit=self.output.limit)
            stop = self._ask_watch()
            if stop is not None:
                return self._stop(stop.reason, grace=stop.grace)
            if (remaining := deadline - _now()) > 0:
                _sleep(min(_POLL_SECONDS, remaining))
        if stop_leftovers:
            self._stop_leftovers()
        else:
            self.process.wait(timeout=REAP_LIMIT_SECONDS)

    def _stop_leftovers(self) -> None:
        """Stop what an ended job left running in its group, and reap it.

        A member that forks and exits while ``/proc`` is read can hide its
        child, so a group that looks empty gets KILL too. That costs nothing:
        the leader is unreaped, so the group is still this job's (PS-R-009).
        """
        members = _group_members(self.process.pid)
        if members == []:
            self.finished = _terminate_process(
                self.process,
                self.problems,
                grace=0,
                reap_limit=self.reap_limit,
                tick=self._report_hidden,
            )
            return
        self._report_leftovers(members)
        self._stop(STOP_LEFTOVERS)

    def _report_hidden(self) -> None:
        """Name a hidden member that the stop's own look at the group shows,
        unless it has ended since."""
        members = _group_members(self.process.pid)
        if members != []:
            self._report_leftovers(members)

    def _report_leftovers(self, members: list[int] | None) -> None:
        """Say that the job left ``members`` running, and that they are stopped."""
        who = ", ".join(map(str, members)) if members else "which cannot be listed"
        _report(
            self.problems,
            logging.WARNING,
            f"job {self.job.name} ended but left processes running in its "
            f"process group {self.process.pid}: {who}; stopping them",
        )

    def stop_after_error(self) -> bool:
        """Stop the group because an exception is leaving the supervision.

        ``watch`` may be what failed, so it is not asked again. Nothing is
        recorded or sent once the job has been reaped or given up. Returns
        whether the job finished.
        """
        self.watch = None
        if self.process.returncode is None:
            given_up = self.process in _UNFINISHED
            # Without on_stop such a stop has no record, only the exception.
            if self.on_stop is not None and not self._recorded and not given_up:
                self._record(STOP_ERROR, None)
            self.finished = self._terminate(self.stop_grace)
        return self.finished

    def returncode(self) -> int:
        """Return the job's status for its result.

        The leader's own, read without reaping when its group did not finish;
        ``EXIT_TIMEOUT`` for a timeout, and ``EXIT_JOB_FAILED`` when the
        status cannot be known.
        """
        if self.stopped == STOP_TIMEOUT:
            return EXIT_TIMEOUT
        if self.finished:
            return self.process.returncode
        if self.process.returncode is not None:
            # Reaped elsewhere: Popen's 0 means only that the status is lost.
            return EXIT_JOB_FAILED
        status = _unreaped_status(self.process.pid)
        return EXIT_JOB_FAILED if status is None else status

    def _stop(
        self, reason: str, *, limit: float | None = None, grace: float | None = None
    ) -> None:
        """Record a stop, then do it: TERM, grace, KILL, a bounded reap.

        The record comes first, so it exists even if the runner is stopped
        meanwhile (PS-R-013, PS-R-014, PS-R-015).
        """
        if reason != STOP_LEFTOVERS:
            self.stopped = reason
        self._record(reason, limit)
        self._end_group(self.stop_grace if grace is None else grace)

    def _end_group(self, grace: float | None) -> None:
        """Run the stop sequence; raise an error met in its grace only once
        it is complete."""
        self.finished = self._terminate(grace)
        if self._grace_error is not None:
            raise self._grace_error

    def _terminate(self, grace: float | None) -> bool:
        """Run the stop sequence with this job's limits."""
        return _terminate_process(
            self.process,
            self.problems,
            grace=grace,
            reap_limit=self.reap_limit,
            tick=self._grace_tick,
        )

    def _grace_tick(self) -> float | None:
        """Do one pass of a grace; return a shorter grace ``watch`` asks for.

        No error here may keep the group from its KILL: the first one is kept
        for ``_end_group``. ``watch`` is not asked again after it fails, while
        output is still read, since the job may be blocked on a full pipe.
        """
        try:
            self._read_output()
        except Exception as exc:  # any failure, a lack of memory included
            self._grace_error = self._grace_error or exc
        try:
            stop = self._ask_watch()
            return None if stop is None else stop.grace
        except Exception as exc:  # any failure: the stop goes on without watch
            self._grace_error = self._grace_error or exc
            self.watch = None
            return None

    def _read_output(self) -> None:
        """Take what the job has written, when it writes to pipes."""
        if self.output is not None:
            self.output.read()

    def _ask_watch(self) -> Stop | None:
        """Call ``watch`` when it is due."""
        if self.watch is None or _now() < self._next_watch:
            return None
        self._next_watch = _now() + WATCH_SECONDS
        return self.watch()

    def _record(self, reason: str, limit: float | None) -> None:
        """Hand the stop's record to the caller's recorder, or log it.

        A recorder that raises does not change the job's outcome; the stop is
        then still reported on standard error (PS-R-014).
        """
        self._recorded = True
        elapsed = _now() - self.started
        pgid = self.process.pid
        if self.on_stop is None and reason == STOP_TIMEOUT:
            _record_timeout(
                self.on_timeout,
                TimeoutRecord(self.job.name, self.job.timeout, elapsed, pgid),
            )
            return
        record = StopRecord(self.job.name, reason, limit, elapsed, pgid)
        if self.on_stop is None:
            logging.getLogger(_LOGGER_NAME).warning("%s", _stop_line(record))
            return
        try:
            self.on_stop(record)
        except Exception as exc:  # any failure: the record must not mask the stop
            with suppress(OSError, ValueError):
                print(
                    f"pk-cron-runner: {_stop_line(record)} (stop record failed: {exc})",
                    file=sys.stderr,
                )


class _PipedOutput:
    """A job's standard output and error, read from pipes as it runs.

    Reads never wait, and each pass is bounded, so neither a silent job nor
    one that writes in a tight loop can hold up its supervisor. Each stream
    keeps only its last ``MAX_CAPTURED_OUTPUT_BYTES``, whatever the limit, so
    memory stays bounded too.
    """

    def __init__(self, process: subprocess.Popen[bytes], limit: int) -> None:
        """Take over the pipes ``process`` was started with."""
        self.limit = limit
        self.total = 0
        self._pipes = [process.stdout, process.stderr]
        self._open = [0, 1]
        self._kept = [bytearray(), bytearray()]
        self._cut = [False, False]
        for pipe in self._pipes:
            os.set_blocking(pipe.fileno(), False)

    def __enter__(self) -> _PipedOutput:
        """Return itself; leaving the context closes the pipes."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close both pipes, whoever still holds their other ends."""
        for pipe in self._pipes:
            pipe.close()

    @property
    def exceeded(self) -> bool:
        """Whether the job has written more than its limit."""
        return self.total > self.limit

    def read(self) -> None:
        """Read what each pipe holds now, up to ``_PASS_BYTES`` of each."""
        for index in list(self._open):
            kept = self._kept[index]
            taken = 0
            while taken < _PASS_BYTES:
                try:
                    data = os.read(self._pipes[index].fileno(), _READ_BYTES)
                except BlockingIOError:
                    break
                if not data:
                    self._open.remove(index)
                    break
                taken += len(data)
                kept += data
                if len(kept) > MAX_CAPTURED_OUTPUT_BYTES:
                    del kept[:-MAX_CAPTURED_OUTPUT_BYTES]
                    self._cut[index] = True
            self.total += taken

    def finish(self) -> tuple[str, str]:
        """Read once more without waiting; return the text of both streams.

        One pass takes all a pipe can hold, so a process outside the group
        that goes on writing cannot prolong it.
        """
        self.read()
        stdout, stderr = (
            _output_text(bytes(kept), cut)
            for kept, cut in zip(self._kept, self._cut, strict=True)
        )
        return stdout, stderr


def _not_started(job: JobConfig, reason: str, elapsed: float) -> JobResult:
    """Return the result of a job that never ran, saying why."""
    return JobResult(
        name=job.name,
        returncode=EXIT_JOB_FAILED,
        stdout="",
        stderr=reason,
        elapsed=elapsed,
        started=False,
        problems=(f"job {job.name} did not start: {reason}",),
    )


def _read_captured_output(output_file: Any) -> str:
    """Read a bounded tail of child output from a temporary file.

    A read error yields a short note instead of the output, so the job's
    result is still returned.
    """
    try:
        output_file.flush()
        output_file.seek(0, os.SEEK_END)
        size = output_file.tell()
        start = max(0, size - MAX_CAPTURED_OUTPUT_BYTES)
        output_file.seek(start)
        data = output_file.read()
    except OSError as exc:
        return f"... output could not be read: {exc} ..."
    return _output_text(data, start > 0)


def _output_text(data: bytes, truncated: bool) -> str:
    """Decode captured output, saying so when its start is missing."""
    text = data.decode("utf-8", errors="replace")
    return "... output truncated ...\n" + text if truncated else text


def run_jobs(
    config: RunnerConfig,
    *,
    selected_jobs: list[str] | None = None,
    include_disabled: bool = False,
    base_env: Mapping[str, str],
    logger: logging.Logger | None = None,
    on_timeout: TimeoutRecorder | None = None,
) -> tuple[int, list[JobResult]]:
    """Run selected cron jobs and collect their results.

    Each job's environment is ``base_env`` plus its own ``env`` (see
    ``run_job``).

    A job that reaches its limit is recorded through ``on_timeout``; by
    default that is ``log_timeout`` on ``logger`` (PS-R-014).
    """
    logger = logger or logging.getLogger(_LOGGER_NAME)
    if on_timeout is None:

        def on_timeout(record: TimeoutRecord) -> None:
            """Write the timeout record to this run's logger."""
            log_timeout(record, logger)

    jobs = select_jobs(config.jobs, selected_jobs, include_disabled=include_disabled)
    if not jobs:
        raise RunnerConfigError("no jobs selected")
    results: list[JobResult] = []
    for job in jobs:
        logger.info(
            "running job %s: %s",
            job.name,
            shlex.join(_redacted_command(job.command)),
        )
        result = run_job(job, base_env=base_env, on_timeout=on_timeout)
        results.append(result)
        if not result.ok:
            _log_job_failure(logger, job, result)
            if config.stop_on_first_failure:
                break
    return _results_exit_code(results), results


def _log_job_failure(logger: logging.Logger, job: JobConfig, result: JobResult) -> None:
    """Log why a job failed: not started, a timeout, a signal or an exit status.

    The stop reports themselves were logged when they happened; the failure
    line only says whether the job finished.
    """
    if not result.started:
        logger.error("job %s did not start: %s", job.name, result.stderr)
    elif result.timed_out:
        logger.error(
            "job %s timed out: limit %ss, elapsed %.1fs%s",
            job.name,
            f"{job.timeout:g}",
            result.elapsed,
            "" if result.finished else "; the job did not finish",
        )
    elif result.end_signal is not None:
        logger.error("job %s was ended by signal %s", job.name, result.end_signal)
    else:
        logger.error("job %s failed with exit code %s", job.name, result.returncode)


def _results_exit_code(results: list[JobResult]) -> int:
    """Return the process exit code for runner results."""
    if any(result.timed_out for result in results):
        return EXIT_TIMEOUT
    if any(not result.ok for result in results):
        return EXIT_JOB_FAILED
    return EXIT_SUCCESS


def select_jobs(
    jobs: list[JobConfig],
    selected_jobs: list[str] | None,
    *,
    include_disabled: bool = False,
) -> list[JobConfig]:
    """Select which jobs to run.

    With no ``selected_jobs`` every job is returned in config order; disabled
    jobs are dropped unless ``include_disabled`` is set. When names are given,
    unknown names raise ``RunnerConfigError`` and the result follows the
    requested order (not config order). Requested-but-disabled jobs are still
    filtered out unless ``include_disabled`` is set.
    """
    if selected_jobs:
        by_name = {job.name: job for job in jobs}
        missing = sorted(set(selected_jobs) - set(by_name))
        if missing:
            raise RunnerConfigError(f"unknown job(s): {', '.join(missing)}")
        # The inner `for job in [by_name[name]]` binds each requested name to
        # its JobConfig so the trailing filter can drop disabled ones while
        # preserving the user-requested ordering.
        return [
            job
            for name in selected_jobs
            for job in [by_name[name]]
            if include_disabled or job.enabled
        ]
    return [job for job in jobs if include_disabled or job.enabled]


def _single_command_config(args: argparse.Namespace) -> RunnerConfig:
    """Build runner config for direct command mode."""
    if not args.command:
        raise ConfigError("--command requires at least one command argument")
    lock_path = args.lock_file or default_run_dir() / "runner.lock"
    stale_after = (
        timedelta(seconds=parse_duration(args.stale_after))
        if args.stale_after
        else None
    )
    return RunnerConfig(
        lock=LockConfig(
            path=lock_path,
            stale_after=stale_after,
            stale_action=args.stale_action or "exit-and-alert",
        ),
        jobs=[
            JobConfig(
                name="command",
                command=args.command,
                timeout=parse_job_timeout(args.timeout, "--timeout"),
            )
        ],
        stop_on_first_failure=True,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(prog="pk-cron-runner")
    parser.add_argument(
        "--version",
        action="store_true",
        help="show that the console entry point is installed",
    )
    add_common_arguments(parser)
    parser.add_argument("jobs", nargs="*", help="configured job names to run")
    parser.add_argument("--include-disabled", action="store_true")
    parser.add_argument("--continue-on-failure", action="store_true")
    parser.add_argument("--lock-file", type=Path)
    parser.add_argument("--stale-after")
    parser.add_argument(
        "--stale-action",
        choices=["exit-and-alert", "remove-and-continue", "fail-closed"],
    )
    parser.add_argument(
        "--timeout",
        help="time limit for every job this run, from 1s to 1d (default 1h)",
    )
    parser.add_argument(
        "--command",
        nargs=argparse.REMAINDER,
        help="run a single command when no runner config is available",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the cron runner CLI and return a process exit code.

    Parses arguments, sets up logging, resolves the effective configuration
    (YAML or single ``--command`` mode) with CLI overrides applied, then
    executes the selected jobs while holding the single-instance lock and
    custom signal handlers. All user-facing error handling lives here: known
    runner and config failures are logged and mapped to their dedicated exit
    codes rather than raising, so cron sees a meaningful status.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"pk-cron-runner {version('parishkit')}")
        return EXIT_SUCCESS
    try:
        if args.command is not None and args.config:
            raise ConfigError("--command cannot be combined with --config")
        effective_config = _effective_config_path(args)
        args.config = effective_config
        options = resolve_common_options(args)
        try:
            logger = setup_logging(
                verbose=options.verbose,
                debug=options.debug,
                log_file=options.log_file,
                log_dir=options.log_dir,
                logger_name="parishkit.pk_cron_runner",
                slack_token_file=options.slack_token_file,
                slack_channel=options.slack_channel,
                slack_level=options.slack_log_level,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"logging setup failed: {exc}") from exc
        runner_config = _load_or_build_config(args, effective_config)
        runner_config = _apply_cli_overrides(runner_config, args)
        # Rebuild the frozen config with stop_on_first_failure cleared; all
        # other fields are carried over unchanged.
        if args.continue_on_failure:
            runner_config = RunnerConfig(
                lock=runner_config.lock,
                jobs=runner_config.jobs,
                stop_on_first_failure=False,
                notify_success=runner_config.notify_success,
                context=runner_config.context,
                include_output_in_slack=runner_config.include_output_in_slack,
            )
        logger.info(
            "Configured %s runner job(s); selected=%s include_disabled=%s",
            len(runner_config.jobs),
            args.jobs or "all",
            args.include_disabled,
        )
        logger.debug(
            "Runner config: %s job(s), stop_on_first_failure=%s, notify_success=%s",
            len(runner_config.jobs),
            runner_config.stop_on_first_failure,
            runner_config.notify_success,
            extra=log_extra(redacted_runner_config(runner_config)),
        )
        with (
            _signal_handlers(),
            LockFile(
                runner_config.lock,
                command=sys.argv if argv is None else argv,
            ),
        ):
            # The CLI deliberately passes its own environment (from cron)
            # on to every job; see the spec's child environment (PS-R-002).
            exit_code, results = run_jobs(
                runner_config,
                base_env=os.environ,
                selected_jobs=args.jobs or None,
                include_disabled=args.include_disabled,
                logger=logger,
            )
        _log_summary(logger, runner_config, exit_code, results)
        return exit_code
    except RunnerError as exc:
        logging.getLogger("parishkit.pk_cron_runner").critical("%s", exc)
        return exc.exit_code
    except ConfigError as exc:
        logging.getLogger("parishkit.pk_cron_runner").critical(
            "configuration error: %s", exc
        )
        return EXIT_CONFIG_ERROR


def _load_or_build_config(
    args: argparse.Namespace,
    config_path: Path | None,
) -> RunnerConfig:
    """Load YAML config or build command-mode config."""
    if config_path:
        return load_runner_config(config_path)
    if args.command is not None:
        return _single_command_config(args)
    default_config = _default_runner_config_path()
    raise RunnerConfigError(
        f"no runner config found at {default_config}; provide --config or --command"
    )


def _apply_cli_overrides(
    config: RunnerConfig,
    args: argparse.Namespace,
) -> RunnerConfig:
    """Override lock settings and per-job timeout from CLI flags.

    Each lock-related flag falls back to the existing config value when not
    given. A ``--timeout`` flag, if present, replaces the timeout on *every*
    job; otherwise the configured per-job timeouts are left untouched.
    """
    lock_path = args.lock_file or config.lock.path
    stale_after = (
        timedelta(seconds=parse_duration(args.stale_after))
        if args.stale_after
        else config.lock.stale_after
    )
    stale_action = args.stale_action or config.lock.stale_action
    timeout = parse_job_timeout(args.timeout, "--timeout") if args.timeout else None
    # A CLI timeout is a blanket override applied uniformly to all jobs.
    jobs = (
        [replace(job, timeout=timeout) for job in config.jobs]
        if timeout is not None
        else config.jobs
    )
    return RunnerConfig(
        lock=LockConfig(
            path=lock_path,
            stale_after=stale_after,
            stale_action=stale_action,
        ),
        jobs=jobs,
        stop_on_first_failure=config.stop_on_first_failure,
        notify_success=config.notify_success,
        context=config.context,
        include_output_in_slack=config.include_output_in_slack,
    )


def _effective_config_path(args: argparse.Namespace) -> Path | None:
    """Return the config path that should be reported."""
    if args.config:
        return Path(args.config).expanduser().resolve()
    if args.command is not None:
        return None
    default_config = _default_runner_config_path()
    if default_config.exists():
        return default_config
    return None


def _default_runner_config_path() -> Path:
    """Return the current default runner config, preserving test monkeypatches."""
    if DEFAULT_RUNNER_CONFIG != _IMPORTED_DEFAULT_RUNNER_CONFIG:
        return DEFAULT_RUNNER_CONFIG
    return default_config_dir() / "runner.yaml"


def _log_summary(
    logger: logging.Logger,
    config: RunnerConfig,
    exit_code: int,
    results: list[JobResult],
) -> None:
    """Log and optionally notify a runner summary."""
    context = f"{config.context}: " if config.context else ""
    if exit_code == EXIT_SUCCESS:
        message = f"{context}runner completed successfully ({len(results)} job(s))"
        if config.notify_success:
            logger.critical(message)
        else:
            logger.info(message)
        return
    logger.critical("%s%s", context, _failure_summary(exit_code, results, config))


def _failure_summary(
    exit_code: int,
    results: list[JobResult],
    config: RunnerConfig,
) -> str:
    """Build the cron runner failure summary message."""
    failed = [result for result in results if not result.ok]
    lines = [f"runner failed ({len(results)} job(s), exit {exit_code})"]
    for result in failed:
        if not result.started:
            status = "did not start"
        elif result.timed_out:
            status = "timeout"
        else:
            status = f"exit {result.returncode}"
        if not result.finished:
            status += "; did not finish"
        lines.append(f"- {result.name}: {status}")
        # Stop and start reports name processes and groups, never output.
        lines.extend(f"  {problem}" for problem in result.problems)
        if config.include_output_in_slack:
            output = _bounded_output(result)
            if output:
                lines.append(output)
    return "\n".join(lines)


def _bounded_output(result: JobResult, limit: int = 1500) -> str:
    """Return output trimmed to the configured display limit."""
    parts = []
    if result.stderr:
        parts.append(f"stderr:\n{result.stderr.strip()}")
    if result.stdout:
        parts.append(f"stdout:\n{result.stdout.strip()}")
    output = "\n".join(parts)
    output = _redacted_output(output)
    if len(output) > limit:
        return output[:limit] + "\n... output truncated ..."
    return output


def _redacted_output(output: str) -> str:
    """Redact likely PII and secrets from job output before Slack delivery."""
    redacted = SECRET_ASSIGNMENT_RE.sub(r"\1=[redacted]", output)
    redacted = EMAIL_RE.sub("[redacted-email]", redacted)
    return LONG_TOKEN_RE.sub("[redacted-token]", redacted)


_ACTIVE_LOCKS: list[LockFile] = []
_ACTIVE_PROCESSES: list[subprocess.Popen[bytes]] = []

# A stopped job's group gets STOP_GRACE_SECONDS between TERM and KILL; the
# runner then waits at most REAP_LIMIT_SECONDS for the group to end and to
# reap its leader (PS-R-013, PS-R-015). Read at call time, so tests may
# shorten them.
STOP_GRACE_SECONDS = 5.0
REAP_LIMIT_SECONDS = 5.0
# How often ``run_job`` calls its caller's ``watch``.
WATCH_SECONDS = 0.25
_POLL_SECONDS = 0.05
# One read from an output pipe, and the most one pass takes from it: as much
# as a pipe can hold (Linux's default maximum, 1 MiB).
_READ_BYTES = 65_536
_PASS_BYTES = 1_048_576
_PROC = Path("/proc")
# Jobs whose group KILL did not empty (PS-R-015). Each leader stays unreaped,
# so its number cannot be reused, and its Popen is kept here for the life of
# the process: a dropped Popen would be reaped by the next one started.
# Nothing signals them again.
_UNFINISHED: list[subprocess.Popen[bytes]] = []
_LOGGER_NAME = "parishkit.pk_cron_runner"


def _now() -> float:
    """Return a monotonic clock reading (a seam the tests replace)."""
    return time.monotonic()


def _sleep(seconds: float) -> None:
    """Sleep between polls (a seam the tests replace)."""
    time.sleep(seconds)


def _may_signal_group(process: subprocess.Popen[bytes]) -> bool:
    """Return whether the job's process group may be signalled (PS-R-008).

    ``run_job`` starts every job with ``start_new_session``, so the job leads
    a group whose number is the PID its spawn returned: that is the group
    recorded at start. It is signalled only while the leader is unreaped
    (PS-R-009), and never when it is 1 or less or is the runner's own PID or
    group.
    """
    pgid = process.pid
    return (
        process.returncode is None
        and type(pgid) is int
        and pgid > 1
        and pgid != os.getpid()
        and pgid != os.getpgrp()
    )


def _report(problems: list[str] | None, level: int, message: str) -> None:
    """Log a stop report and keep it in ``problems`` for the job's result.

    The module logger may not reach a library caller's log, so ``run_job``
    also returns each report in ``JobResult.problems`` (PS-R-015).
    """
    logging.getLogger(_LOGGER_NAME).log(level, "%s", message)
    if problems is not None:
        problems.append(message)


def _signal_group(
    process: subprocess.Popen[bytes],
    signum: int,
    problems: list[str] | None = None,
) -> bool:
    """Send ``signum`` to the job's process group; return whether it was sent.

    There is no fallback to the leader's bare PID (PS-R-015): a group that
    refuses the signal is reported, and the bounded reap that follows
    decides whether the job finished.
    """
    name = signal.Signals(signum).name
    if not _may_signal_group(process):
        if process.returncode is None:
            _report(
                problems,
                logging.ERROR,
                f"refusing to send {name} to process group {process.pid!r}: not "
                "a group this runner may signal; a process may have been left "
                "running",
            )
        return False
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        return False
    except OSError as exc:
        _report(
            problems,
            logging.WARNING,
            f"sending {name} to process group {process.pid} failed: {exc}",
        )
        return False
    return True


def _leader_exited(pid: int) -> bool:
    """Return whether a job's leader has exited, without reaping it.

    Uses ``os.waitid`` with ``WNOWAIT`` where Python has it (Linux, and
    macOS from Python 3.13), so the leader stays a zombie and its group
    number cannot be reused while the group may still have members (PS-R-009,
    PS-R-013). Without ``waitid`` it returns False, and the caller waits out
    the whole grace instead. Raises ``ChildProcessError`` when the leader was
    already reaped elsewhere (for example with ``SIGCHLD`` ignored).
    """
    waitid = getattr(os, "waitid", None)
    if waitid is None:
        return False
    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
    return waitid(os.P_PID, pid, flags) is not None


def _unreaped_status(pid: int) -> int | None:
    """Return an ended leader's status, as Popen gives it, without reaping it.

    None while it runs, or when it was reaped elsewhere.
    """
    try:
        ended = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return None
    if ended is None:
        return None
    return ended.si_status if ended.si_code == os.CLD_EXITED else -ended.si_status


def _members_visible() -> bool:
    """Return whether there is a ``/proc`` to show a group's members (Linux)."""
    try:
        (_PROC / "self" / "stat").stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        pass  # there, though it cannot be read now
    return True


def _is_live_member(entry: Path, pgid: int) -> bool:
    """Return whether the process at ``/proc/<pid>`` is a live one in ``pgid``.

    A zombie has ended, unless other threads of it still run: a process whose
    first thread has ended shows as a zombie while another is stuck in the
    kernel. Only a missing process has ended. One that cannot be read (no
    file descriptor left; another user's, where ``/proc`` forbids it) counts
    as live when it is in the group, which ``getpgid`` tells without a file.
    ``getpgid`` also answers for a zombie, so the leader, our own child, is
    asked about with ``_leader_exited``, which does not reap it. Should it have
    been reaped elsewhere, that raises, and the caller cannot tell.
    """
    try:
        stat = (entry / "stat").read_text(encoding="ascii", errors="replace")
        # Fields after "(comm) " are: state, ppid, pgrp, ... and, 18th, the
        # number of threads. The command name may itself hold spaces or ")",
        # so split at the last ")".
        fields = stat[stat.rfind(")") + 2 :].split()
        return int(fields[2]) == pgid and (fields[0] not in "ZX" or int(fields[17]) > 1)
    except (FileNotFoundError, ProcessLookupError):
        return False  # the process ended while we looked
    except (OSError, ValueError, IndexError):
        if int(entry.name) == pgid:
            return not _leader_exited(pgid)
        try:
            return os.getpgid(int(entry.name)) == pgid
        except ProcessLookupError:
            return False


def _group_members(pgid: int) -> list[int] | None:
    """Return the live processes in ``pgid``, from ``/proc``; only reads.

    None means it cannot tell, for whatever reason: the caller then takes the
    group to be running, and no failure here keeps a stop from its KILL. One
    scan can miss a member that forks and exits while it runs, so an empty
    list is proof only after KILL, when nothing in the group can fork.
    """
    try:
        return sorted(
            int(entry.name)
            for entry in _PROC.iterdir()
            if entry.name.isdigit() and _is_live_member(entry, pgid)
        )
    except Exception:  # any failure, a lack of memory included
        return None


def _group_has_members(pgid: int) -> bool:
    """Return whether any live process other than a zombie is in ``pgid``.

    Reads ``/proc/<pid>/stat`` (Linux) and only reads: nothing is signalled.
    ``killpg(pgid, 0)`` cannot answer this, because the unreaped leader is a
    zombie that still belongs to the group. Where ``/proc`` is missing (macOS)
    or cannot be read it returns True, so the caller waits out its limit.
    """
    return not _members_visible() or _group_members(pgid) != []


def _reaped_elsewhere(
    process: subprocess.Popen[bytes], problems: list[str] | None
) -> bool:
    """Report a leader reaped outside the runner (PS-R-009); return False.

    Its PID and group may already belong to another process, so nothing more
    is sent, and a member may still be running.
    """
    _report(
        problems,
        logging.ERROR,
        f"job process {process.pid} was reaped outside the runner; its "
        "group is not signalled again and may still be running",
    )
    process.poll()
    return False


def _reap_ended_group(process: subprocess.Popen[bytes], limit: float) -> bool:
    """Wait at most ``limit`` for a killed group to end, then reap its leader.

    Returns False, with the leader unreaped, when something in the group is
    still running or cannot be seen to have ended. Without ``/proc`` only the
    leader can be checked.
    """
    deadline = _now() + limit
    while _members_visible() and _group_has_members(process.pid):
        remaining = deadline - _now()
        if remaining <= 0:
            return False
        _sleep(min(_POLL_SECONDS, remaining))
    try:
        process.wait(timeout=max(0.0, deadline - _now()))
    except subprocess.TimeoutExpired:
        return False
    return True


def _terminate_process(
    process: subprocess.Popen[bytes],
    problems: list[str] | None = None,
    *,
    grace: float | None = None,
    reap_limit: float | None = None,
    tick: Callable[[], float | None] | None = None,
) -> bool:
    """Stop a job's whole process group and reap its leader (PS-R-013).

    Sends TERM to the group, then gives the group up to ``grace`` (default
    ``STOP_GRACE_SECONDS``) to end, watching the leader *without reaping it*,
    so the group stays this job's and a member that ignores TERM can still be
    reached. The grace ends early only when the leader has exited and no
    other live process is left in the group (where that can be told); a
    member still cleaning up after TERM gets the whole grace even when the
    leader is already gone. ``tick`` is called on each pass of the grace and
    may return a number of seconds, which can only shorten what is left. Then
    it sends KILL to the group, which reaches nothing when the group has
    emptied. Finally it waits at most ``reap_limit`` (default
    ``REAP_LIMIT_SECONDS``) for the group to be empty, and only then reaps
    the leader (PS-R-015).

    Returns True once the runner has reaped the leader (or it was already).
    Returns False when the group may still be running: something in it is
    still running after KILL and the reap limit (stuck in the kernel, for
    example), so the leader is left unreaped and its PID and group cannot be
    reused, its handle is kept in ``_UNFINISHED``, and a later call sends
    nothing; or the leader was reaped outside the runner, so its group is not
    signalled again. Its bare PID is never signalled. Every report is logged
    and, when ``problems`` is given, appended to it.
    """
    if process.returncode is not None:
        return True
    if process in _UNFINISHED:
        return False
    if grace is None:
        grace = STOP_GRACE_SECONDS
    if reap_limit is None:
        reap_limit = REAP_LIMIT_SECONDS
    _signal_group(process, signal.SIGTERM, problems)
    deadline = _now() + grace
    leader_exited = False
    while True:
        try:
            leader_exited = leader_exited or _leader_exited(process.pid)
        except ChildProcessError:
            return _reaped_elsewhere(process, problems)
        if leader_exited and not _group_has_members(process.pid):
            break
        shorter = tick() if tick is not None else None
        if shorter is not None:
            deadline = min(deadline, _now() + shorter)
        remaining = deadline - _now()
        if remaining <= 0:
            break
        _sleep(min(_POLL_SECONDS, remaining))
    _signal_group(process, signal.SIGKILL, problems)
    if _reap_ended_group(process, reap_limit):
        return True
    _UNFINISHED.append(process)
    _report(
        problems,
        logging.ERROR,
        f"process group {process.pid} is still running "
        f"{reap_limit:g}s after SIGKILL; its leader is left "
        "unreaped and the job did not finish",
    )
    return False


# The signals that stop a run (PS-R-016).
STOP_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


@contextmanager
def _signal_handlers() -> Iterator[None]:
    """Install SIGHUP/SIGINT/SIGTERM handlers that clean up before exiting.

    While active, the first of these signals stops every tracked job's
    process group (PS-R-013) and releases every held lock, trying each step
    even if an earlier one fails, then raises ``SystemExit(128 + signum)``
    (the shell convention for signal-caused exits, PS-R-016). A later signal
    during that cleanup is caught and ignored by the handler, never set to
    "ignore", so it cannot cut the cleanup short.

    ``SIGCHLD`` is set to its default for the same span, whatever the runner
    inherited: an ignored ``SIGCHLD`` would let the kernel reap jobs by
    itself, so a recorded group number could be reused (PS-R-003, PS-R-009).

    Nothing is installed at import: the handlers and ``SIGCHLD`` change only
    while the context is active, and the previous handlers are restored on
    exit, so the override is scoped to the runner invocation.
    """
    logger = logging.getLogger(_LOGGER_NAME)
    managed = (*STOP_SIGNALS, signal.SIGCHLD)
    previous_handlers = {signum: signal.getsignal(signum) for signum in managed}
    stopping = False

    def handle_signal(signum: int, _frame: object) -> None:
        """Stop running jobs and release locks, then exit 128 + signum."""
        nonlocal stopping
        if stopping:
            return
        stopping = True
        logger.warning(
            "received %s; stopping running jobs", signal.Signals(signum).name
        )
        for process in list(_ACTIVE_PROCESSES):
            try:
                _terminate_process(process)
            except Exception:  # any failure: still stop the rest
                logger.exception("stopping process group %s failed", process.pid)
        for lock in list(_ACTIVE_LOCKS):
            try:
                lock.release()
            except Exception:  # any failure: still release the rest
                logger.exception("releasing runner lock %s failed", lock.path)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    for signum in STOP_SIGNALS:
        signal.signal(signum, handle_signal)
    try:
        yield
    finally:
        for signum, handler in previous_handlers.items():
            # getsignal() returns None for a handler not set from Python,
            # which signal() cannot reinstall; leave that signal as it is.
            if handler is not None:
                signal.signal(signum, handler)
