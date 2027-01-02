"""The calendar reservations module (#2223): it answers the invitations that
wait on the parish's room calendars.

* ``manifest``: what the module declares, and its settings.
* ``events``: what Sync keeps of one event that Google sent.
* ``decide``: who gets the room.
* ``google``: reads the events and sends one answer. Only it asks Google.
* ``job``: puts them together, and says what it did.
* ``trial``: holds a run to one answer, until one has shown that no guest is lost.
* ``apps``: has a Google credential checked as it is saved.

Spec: docs/specs/sync/calendar-reservations/spec.md.
"""
