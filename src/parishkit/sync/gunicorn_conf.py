"""gunicorn configuration for the Sync web process.

One worker only: each worker costs tens of MB on a 512 MB VM (see the Sync
spec's Footprint), and that worker also hosts the scheduler thread. A few
threads (``gthread``) keep a slow page from blocking the health check.
``preload_app`` stays off so Django and the scheduler start in the worker,
not in the gunicorn master. The listen address comes from the bootstrap
file, so ``parishkit.sync.cli.SyncApplication`` sets ``bind`` when it loads
this module.
"""

from parishkit import child_start
from parishkit.sync import scheduler

workers = 1
worker_class = "gthread"
threads = 4
preload_app = False
# Seconds for the worker to end once it is told to: more than the steps' stop
# takes, less than Podman's limit for the container (jobs spec, What happens
# when).
graceful_timeout = 20
# Errors to stdout; no access log (see the logging spec's Console output).
errorlog = "-"
accesslog = None
# gunicorn trusts forwarded headers from loopback by default (and from
# $FORWARDED_ALLOW_IPS), setting the scheme and SCRIPT_NAME before Django
# runs. parishkit.sync.proxy must be the only authority on forwarded
# headers, so gunicorn trusts no peer and interprets none of them.
forwarded_allow_ips = ""
secure_scheme_headers: dict[str, str] = {}
forwarder_headers = ""
# No runtime control socket: it would let a local process change the worker
# count (which must stay 1) and writes a socket under $HOME by default.
control_socket_disable = True


def post_worker_init(worker):
    """Start the scheduler, re-encrypt credentials still on an older master
    key (after a rotation) and start log retention, in the background, once
    the single worker has loaded the app. Re-encryption and retention each
    take a database lease, so a second worker could not run them twice.

    This runs on the worker's main thread, the only one that can put an
    ignored ``SIGCHLD`` back to its default, without which the scheduler's
    threads could start no job (PS-R-003)."""
    from parishkit.sync.logbook import retention
    from parishkit.sync.secrets import reencrypt

    child_start.default_sigchld()
    scheduler.start()
    reencrypt.start()
    retention.start()
