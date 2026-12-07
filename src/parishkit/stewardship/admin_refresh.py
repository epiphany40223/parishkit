"""The full ParishSoft refresh facts the remaining read commands print.

``refresh_fields`` projects ``source.refresh_status.full_refresh_status``'s
result for ``status`` (``admin_reads``) and ``integration show``
(``admin_integrations``). The ``refresh start`` and ``refresh status``
commands that this module held were retired by #2780: the Source refresh
page (``pk-admin get source_refresh``, ``pk-admin post source_refresh``)
is their path. The module goes with its last importer.
"""


def refresh_fields(refresh):
    """The full refresh facts ``status`` and ``integration show`` share.

    ``refresh`` is ``source.refresh_status.full_refresh_status``'s result.
    """
    return {
        "full_succeeded_at": refresh.succeeded_at,
        "full_failed_at": refresh.failed_at,
        "full_failed_task_id": refresh.failed_task_id,
        "full_running": refresh.running,
        "frequency": refresh.frequency,
        "next_full_at": refresh.next_full_at,
        # Data age and connection (#510): the newest promoted full refresh's
        # start, "data as of", the connection line, and the overdue full slot
        # with whether it is past the margin.
        "full_started_at": refresh.full_started_at,
        "data_as_of": refresh.data_as_of,
        "connection": None if refresh.connection is None else refresh.connection.state,
        "connection_at": None if refresh.connection is None else refresh.connection.at,
        "overdue_full_at": refresh.overdue_at,
        "out_of_date": refresh.out_of_date,
        "late_minutes": refresh.late_minutes,
        "held_for_send": refresh.held_for_send,
        # Held for a bulk send: when it runs at the latest, or that the
        # catch-up is running or about to (#510).
        "resume_at": refresh.resume_at,
        "catching_up": refresh.catching_up,
    }
