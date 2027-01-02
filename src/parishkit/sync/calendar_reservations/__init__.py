"""The calendar reservations module (#2223): it answers the invitations that
wait on the parish's room calendars.

* ``manifest``: what the module declares, and its settings.
* ``events``: what Sync keeps of one event that Google sent.
* ``decide``: who gets the room.

None of them asks Google anything. Spec:
docs/specs/sync/calendar-reservations/spec.md.
"""
