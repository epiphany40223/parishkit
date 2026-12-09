"""Finite DNS/public-origin verification for an explicit go-live preview.

The configured origin is the only input; no browser-supplied hostname or URL is
accepted. DNS runs in a killable helper outside all database transactions. This
checks name resolution and the deployment's URL rules, not external TLS reach,
which remains an operational smoke-test concern.

Like the other short-lived helpers (provider checks, mail delivery, the chart
renderer, the archive check), the helper is one isolated Python process that
starts no children, and it is stopped the same way (``stop_helper``): at its
five-second deadline it is killed at once, with no TERM or grace, since its
verdict is already "not verified" and it has nothing to clean up; it is
reaped within five seconds through its own ``Popen`` handle; and the kill is
recorded as a durable ``helper_timed_out`` entry naming ``origin_check`` and
``origin_check_worker`` (#2671 H2; PS-R-013, PS-R-014).

The LOCAL profile has no public DNS name: its one origin is LOCAL_PUBLIC_ORIGIN
behind a Caddy ``tls internal`` certificate, so the local environment
specification admits exactly that origin without a resolver call. The rule
lives here and in the helper, not in deployment._origin, and every other
profile's verdict is unchanged.
"""

import json
import subprocess
import sys
import time
from contextlib import suppress

from parishkit.child_start import start_child

from .deployment import LOCAL_PUBLIC_ORIGIN, DeploymentProfile, _origin
from .provider_checks import (
    ProviderCheckDrainFailure,
    helper_timeout_recorder,
    stop_helper,
)

# The helper's entry point, which is also its reviewed helper name, and the
# reviewed name of its time limit (audit.schemas.TIMEOUT_HELPERS and
# TIMEOUT_KINDS, mirrored in stewardship_safe_context_v1 by migration 0219).
HELPER = "origin_check_worker"
TIMEOUT_NAME = "origin_check"
LIMIT_SECONDS = 5
COMMAND = (sys.executable, "-I", "-m", f"parishkit.stewardship.{HELPER}")


def _run_helper(payload):
    """The helper's ``(returncode, stdout)``, or None when it gave no answer.

    The helper gets only ``payload`` on stdin, an empty environment, no
    inherited descriptors, and an empty signal mask with every signal at its
    default (``start_child``, PS-R-003; its refusal on a thread when SIGCHLD
    is ignored is an OSError, so the check is then not verified); its stderr
    is discarded. However the exchange ends, the helper is killed and reaped
    (``stop_helper``) before its pipes close; past the deadline the kill is
    then recorded. A helper that cannot be reaped is a drain failure: it is
    not signalled again, and the check is simply not verified. Recording
    never raises. An exception other than the deadline or an OSError (a
    Gunicorn worker timeout's SystemExit, Ctrl-C) still propagates, as it
    did from ``subprocess.run``, but only after the helper is gone
    (PS-R-015, PS-R-016).
    """
    on_timeout = helper_timeout_recorder(
        HELPER, what=TIMEOUT_NAME, seconds=LIMIT_SECONDS
    )
    try:
        process = start_child(
            list(COMMAND),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            env={},
        )
    except OSError:
        return None
    stopped = None
    try:
        output, _ = process.communicate(payload, timeout=LIMIT_SECONDS)
    except subprocess.TimeoutExpired:
        # The moment the deadline stopped the helper, taken before the kill
        # so the recorded elapsed time excludes the reap (as in
        # provider_checks._exchange).
        stopped = time.monotonic()
        return None
    except OSError:
        return None
    finally:
        # On every exit, including a BaseException raised mid-communicate;
        # a no-op once the helper has exited on its own.
        with suppress(ProviderCheckDrainFailure):
            stop_helper(process)
        for stream in (process.stdin, process.stdout):
            with suppress(Exception):
                stream.close()
        # After the kill and the bounded reap, so recording never delays
        # either; the entry is still written when the reap failed.
        if stopped is not None:
            with suppress(Exception):
                on_timeout(stopped)
    return process.returncode, output


def check_public_origin(origin, profile):
    """Return a closed verdict within five seconds, without HTTP or credentials.

    The child emits only a fixed verdict; resolver exceptions and addresses
    never enter application logs or HTML. Caller authorization must precede
    invocation and be repeated afterward.
    """
    if not isinstance(profile, DeploymentProfile):
        raise ValueError("An explicit deployment profile is required.")
    canonical = _origin(origin, profile)
    if profile is DeploymentProfile.LOCAL:
        # LOCAL is served on localhost by Caddy's own local CA, so there is no
        # public name to resolve and the helper is not run. _origin has already
        # refused every other host, scheme and port for LOCAL; the comparison
        # states the admitted origin on its own terms rather than trusting
        # that. No other profile takes this branch, so a production
        # deployment configured with a localhost origin is still resolved and
        # judged exactly as before.
        return canonical == LOCAL_PUBLIC_ORIGIN
    payload = json.dumps({"origin": canonical, "profile": profile.value}).encode()
    result = _run_helper(payload)
    return result == (0, b"ready\n")
