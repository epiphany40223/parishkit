"""Send the other emails that are due between the batches of a send (#4104).

A mail process sends invitations and reminders (jobs/family_mail_bulk.py) and
Ministry leader emails (jobs/leader_email_bulk.py) in batches, for 30 seconds
or more per hint. All mail shares one queue, and a hint in it expires after a
minute. So while a long send lasts, the hint of a receipt nearly always
expired unread, and the receipt went out only when the send was over.

Therefore the process doesn't rely on those hints during a drain: before each
batch it reads, without a lock, which other emails are due, and sends them one
at a time by the path their own hint would take (``dispatch.execute_hint``),
with their own claim, fence, lease and admission. No email of a batch is
claimed at that moment: each batch settles all of its emails before the next.

**Neither side starves the other.** The other emails may take as long as the
batches took, at most ``TURN_SECONDS`` at a time (``credit``), and the email
that uses the credit up is finished. So the batches keep about half of the
process's time, however many receipts are waiting. When a batch finds nothing
to send, the others get a full turn.

**No kind of email starves another.** A turn takes the oldest email of each
kind first, then the second of each kind, and so on. A turn may have room for
only one email, so the kind that went longest ago comes first, also from turn
to turn: forty older leader emails don't hold up a receipt. One that is refused
(its sender is paused, say) is left alone for ``REFUSED_SECONDS``, so it can't
keep the others from their turn.
"""

from time import monotonic

from django.db import connection

# Most seconds the other emails take before a batch, plus the last one's own
# time (a helper gets at most 30 s).
TURN_SECONDS = 30
# Most emails one turn looks at: enough for one of every kind there is.
TURN_EMAILS = 10
# How long a refused email, or a lookup that failed, is left alone.
REFUSED_SECONDS = 60

# The mail queue has two more Task types. A follow-up to an address refused for
# now (``family_address_retry``) belongs to the invitation or reminder itself
# and waits with it. The setup wizard's test (``setup_mail_test``) may wait two
# minutes for its key, and no campaign can be sending before the setup is done.
WAITING_SQL = """
SELECT t.id, coalesce(m.purpose, t.task_type) AS kind,
  row_number() OVER (
    PARTITION BY coalesce(m.purpose, t.task_type) ORDER BY t.not_before, t.id
  ) AS place
FROM stewardship_task_run t
LEFT JOIN stewardship_outbox_message m
  ON t.task_type = 'outbox_delivery' AND m.id = t.domain_request_id
WHERE t.state IN ('queued', 'retry_wait') AND t.not_before <= clock_timestamp()
  AND (t.task_type = 'campaign_mail_test'
    OR (t.task_type = 'outbox_delivery' AND m.state IN ('pending', 'retry_wait')
      AND m.purpose <> ALL(%s)))
  AND t.id <> ALL(%s::uuid[])
ORDER BY place, t.not_before, t.id
LIMIT %s
"""


def waiting(drained, left=()):
    """Due emails other than the ``drained`` purposes and the ids ``left``.

    Returns ``(run_id, kind, place)`` for each, ``place`` counting within its
    kind, the oldest first. Read without a lock, like a drain's own
    candidates: it only chooses what to try, and the claim decides.
    """
    with connection.cursor() as cursor:
        cursor.execute(WAITING_SQL, [list(drained), list(left), TURN_EMAILS])
        return cursor.fetchall()


class WaitingMail:
    """One mail process's turns for the other emails, kept from hint to hint.

    ``send(run_id)`` runs one Task by the ordinary path and says whether it
    ran; it reports its own errors. ``failed(error)`` reports a lookup that
    failed (both from ``broker.build_broker``).
    """

    def __init__(self, send, failed, *, clock=monotonic):
        """Start with a full turn; ``clock`` is replaced only by tests."""
        self.send, self.failed, self.clock = send, failed, clock
        self.credit = TURN_SECONDS
        # Task id -> when it was refused, or found taken by the other process.
        self.left = {}
        # Kind -> when one of its emails was last tried.
        self.tried = {}
        # No lookup before this time, after one that failed.
        self.quiet_until = 0.0

    def beside(self, step, drained, *, stop=None, pulse=None):
        """A drain's ``step`` (one batch), with a turn for the others before it.

        ``drained`` are the purposes the drain itself sends.
        """

        def both(tried):
            """Send the others, then the batch, and count the batch's time."""
            self.turn(drained, stop=stop, pulse=pulse)
            if stop is not None and stop.is_set():
                return 0, ()
            begun = self.clock()
            finished, attempted = step(tried)
            took = self.clock() - begun if finished else TURN_SECONDS
            self.credit = min(TURN_SECONDS, self.credit + took)
            return finished, attempted

        return both

    def turn(self, drained, *, stop=None, pulse=None):
        """Send the due emails that are not ``drained``, while credit is left.

        A lookup that fails costs only the others their turn: the batch runs.
        """
        begun = self.clock()
        if self.credit <= 0 or begun < self.quiet_until:
            return
        self.left = {
            run_id: since
            for run_id, since in self.left.items()
            if begun - since < REFUSED_SECONDS
        }
        try:
            rows = waiting(drained, self.left)
        except Exception as error:
            self.quiet_until = begun + REFUSED_SECONDS
            self.failed(error)
            return
        # Of the kinds with an email in the same place, the one longest ago.
        rows.sort(key=lambda row: (row[2], self.tried.get(row[1], float("-inf"))))
        for run_id, kind, _ in rows:
            if self.credit <= 0 or (stop is not None and stop.is_set()):
                break
            begun = self.tried[kind] = self.clock()
            if not self.send(run_id):
                self.left[run_id] = begun
            self.credit -= self.clock() - begun
            if pulse is not None:
                pulse()
