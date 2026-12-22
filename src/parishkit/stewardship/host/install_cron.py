"""The cron file that starts a Stewardship site's backups (host-tooling spec,
Stewardship, #3677).

``backups`` is for the installer's ``first_start`` hook to call last: before
the site runs, its lines would only fail, two of them every five minutes. Each
line is the backup runbook's, as the upgrade's host half and ``pk-restore``
look for them. All three name ``compose.json``: the other rendered files
differ from it only in the name of the worker's settings file, so no line
ever has to change.

A file that is there is never written over. Somebody may have switched the
backups off for a restore, and a repair must not switch them on again.
"""

from parishkit.hosttools import layout, records
from parishkit.hosttools.durable import Untrusted
from parishkit.hosttools.hooks import HookFailed

from . import before, install_host, paths

_, BACKUP, UPLOADER = install_host.OWN_SERVICES
# The scheduled backup's minute and hours, by the server's own clock: Ubuntu's
# cron takes no other (``CRON_TZ`` is another cron's). Twelve hours apart, not
# at a minute at which the two other lines start too, and outside the usual
# hours of updates and of the clock changes.
MINUTE, HOURS = 17, (11, 23)


def content(root, project):
    """The file's text. Neither value can hold a space or a ``%``, at which
    cron would end the command (``before.site`` checks their forms).

    The file has a search path of its own, since cron does not give it the one
    in ``/etc/crontab``. Without the redirections cron would mail the output,
    and a new server has no mail program; the log is the one in which the
    upgrade records its own backups. Compose is told to say only what goes
    wrong: it would else add two lines for each container it makes, some
    30 MB a year.
    """
    run = f"root docker compose -f {root}{paths.COMPOSE} -p {project} run --rm"
    log = f">>{paths.BACKUP_LOG} 2>&1"
    request = f"backup --request --config {root}{paths.BACKUP_SETTINGS}"
    hours, often = ",".join(map(str, HOURS)), paths.EVERY_FIVE_MINUTES
    return f"""\
# Stewardship's backups, written by its installer: the backup twice a day,
# one that was asked for on the site, and the copy to Google Drive.
# To switch one off, put a "#" before its line. Do not write a line in
# another way: updates and restores look for this form (backup runbook,
# "The uploader's cron line").
PATH={layout.PROGRAM_PATH}
COMPOSE_PROGRESS=quiet
{MINUTE} {hours} * * * {run} {BACKUP} {log}
{often} {run} {BACKUP} {request} {log}
{often} {run} -T {UPLOADER} {log}
"""


def backups(context):
    """Have cron start the site's backups: write the file if it is missing.
    One that is not exactly ours is left alone, and the run names it."""
    store, path = context.store, paths.BACKUP_CRON
    data = content(*before.site(context, "root", "project")).encode()
    try:
        there, why = records.whole(store, path), "its text is different"
    except FileNotFoundError:
        write(context, data)
        return
    except ValueError as error:
        there, why = None, error
    if there != data:
        context.note(
            f"Warning: {path}, which starts Stewardship's backups, is not as this "
            f"installer writes it ({why}). It was left alone, because somebody may "
            "have switched the backups off for a restore. If so, switch them on again "
            "after it. If nobody did, move that file to your home directory (sudo mv "
            f"{path} ~/) and run the installer again, which writes a new one."
        )


def write(context, data):
    """Write the file as cron wants it: root's, and nobody else may change
    it. Its temporary name has dots, so cron never reads half a file."""
    try:
        context.store.close(context.store.open_trusted(paths.CRON_DIR))
    except Untrusted as error:
        put_right = (
            "Install cron (sudo apt-get install cron) and run the installer again"
            if error.missing
            else "If you do not know how to put that right, ask for help"
        )
        raise HookFailed(
            f"{error}, so nothing starts Stewardship's backups. {put_right}"
        ) from None
    context.store.write(paths.BACKUP_CRON, data, mode=0o644)
    first, second = (f"{hour}:{MINUTE}" for hour in HOURS)
    context.note(
        f"Stewardship's backups now start at {first} and {second} every day, by this "
        f"server's own clock ({paths.BACKUP_CRON})."
    )
