"""Make the server's clock jump, on a real database, without touching a clock.

A clock set back by an hour is, for everything stored, the same as every stored
time moving an hour later. So ``set_back`` moves the stored times, triggers off,
from a connection of its own, and the test goes on by the real clock. Date
columns and times inside JSON don't move. A test that also moves the campaign's
clock back (``campaign_clock``) makes its step twice as long for rows dated by it.
"""

from datetime import timedelta
from threading import Thread

from django.db import connection, connections, transaction

from parishkit.stewardship.jobs.ownership import database_now
from parishkit.stewardship.source.models import SourceMutationLease

from .auth_builders import unguarded

HOUR = 3600


def _shift(seconds, skip):
    """Move every stored instant ``seconds`` later, but no column in ``skip``."""
    with connection.cursor() as cursor:
        # A test's restricted login also holds for new connections (task_login).
        cursor.execute("RESET SESSION AUTHORIZATION")
        cursor.execute("SET lock_timeout='20s'")
        cursor.execute("SET session_replication_role=replica")
        cursor.execute(
            "SELECT c.table_name, array_agg(c.column_name::text) "
            "FROM information_schema.columns c JOIN information_schema.tables t "
            "USING (table_schema, table_name) WHERE c.table_schema='public' "
            "AND t.table_type='BASE TABLE' AND c.is_generated='NEVER' "
            "AND c.data_type='timestamp with time zone' "
            "AND c.table_name<>'django_migrations' GROUP BY 1"
        )
        for table, columns in cursor.fetchall():
            moved = [name for name in columns if name not in skip]
            if moved:
                sets = ",".join(
                    f'"{name}"="{name}"+make_interval(secs=>%s)' for name in moved
                )
                cursor.execute(f'UPDATE "{table}" SET {sets}', [seconds] * len(moved))


def set_back(seconds=HOUR, *, skip=()):
    """The server's clock now reads ``seconds`` earlier than it did."""
    failed = []

    def run():
        """A thread has its own connection, whatever login the test holds."""
        try:
            _shift(seconds, skip)
        except Exception as error:
            failed.append(error)
        finally:
            connections.close_all()

    thread = Thread(target=run)
    thread.start()
    thread.join(60)
    assert not failed and not thread.is_alive(), failed


def pause_ahead(campaign, seconds=HOUR):
    """Leave the campaign's pauses and resumes so far as a clock set back does.

    Only they move, so the Administrator is still signed in, as after signing in
    again, and the test sees the rules of the pause alone.
    """
    later = timedelta(seconds=seconds)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_campaign SET paused_at=paused_at+%s,"
            "resumed_at=resumed_at+%s WHERE id=%s",
            [later, later, campaign.pk],
        )
        cursor.execute(
            "UPDATE stewardship_campaign_control SET created_at=created_at+%s,"
            "occurred_at=occurred_at+%s WHERE campaign_id=%s",
            [later, later, campaign.pk],
        )
    campaign.refresh_from_db()


def lease_ahead(left):
    """Leave the source lease as a clock set back an hour does.

    ``left`` seconds of the last request's safety time remained at its last
    write. Only the lease moves, so the test sees the lease's rule alone.
    """
    with unguarded():
        written = database_now() + timedelta(seconds=HOUR)
        assert SourceMutationLease.objects.filter(owner_id=None).update(
            updated_at=written, external_deadline=written + timedelta(seconds=left)
        )


def lease_follows():
    """Whether the lease's times have moved back with the clock, for good."""
    with transaction.atomic():
        return SourceMutationLease.objects.get().updated_at <= database_now()
