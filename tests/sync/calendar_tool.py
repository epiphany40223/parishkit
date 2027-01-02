"""The rules of ``pk-validate-gcalendar-reservations``, word for word, for
``test_calendar_decide.py`` to compare Sync's with (#2223).

A copy, as nothing in Sync's run may load a command-line tool
(``test_ci_scope.py``). ``tests/test_calendar_reservations.py`` fails when one
of these differs from the tool's. Never mend anything here: the copy goes when
the tool does.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class ReservationCalendar:
    """A single bookable resource calendar to validate.

    ``calendar_id`` is the resource's email-style identifier, which also
    appears as an attendee on each reservation. ``check_conflicts`` enables
    declining reservations that overlap already-accepted bookings.
    """

    name: str
    calendar_id: str
    check_conflicts: bool = True


@dataclass(frozen=True)
class ReservationConfig:
    """Resolved settings controlling how reservations are validated.

    ``acceptable_domains`` holds casefolded creator domains allowed to book.
    ``lookback_days`` and ``lookahead_days`` bound the event window scanned
    around the current time.
    """

    acceptable_domains: frozenset[str]
    calendars: tuple[ReservationCalendar, ...]
    timezone: ZoneInfo
    lookback_days: int = 31
    lookahead_days: int = 547


@dataclass(frozen=True)
class EventDecision:
    """A pending response computed for one event before any API write.

    ``response`` is the attendee response to apply (for example ``accepted``
    or ``declined``); ``reason`` records a human-readable explanation when a
    reservation is declined.
    """

    event: dict[str, Any]
    response: str
    reason: str | None = None
    attendee_email: str | None = None


def reservation_decisions(
    events: Sequence[dict[str, Any]],
    calendar: ReservationCalendar,
    config: ReservationConfig,
    *,
    log: logging.Logger | None = None,
) -> list[EventDecision]:
    """Decide a response for each pending event on one calendar.

    Pending (``needsAction``) events whose creator domain is not acceptable
    are declined immediately. The rest are accepted unless conflict checking
    is enabled and the event overlaps an already-accepted booking. Events the
    resource has not been asked about, or has already declined, are treated as
    fixed background and contribute to conflict detection but get no decision.

    Returning decisions separately from API writes lets dry-run mode and tests
    inspect exactly what would happen.
    """
    pending_events: list[tuple[dict[str, Any], str]] = []
    existing_events: list[dict[str, Any]] = []
    decisions: list[EventDecision] = []
    for event in events:
        resource_attendee = calendar_attendee(event, calendar.calendar_id)
        resource_status = (
            resource_attendee.get("responseStatus") if resource_attendee else None
        )
        if resource_status == "needsAction":
            attendee_email = str(resource_attendee.get("email", calendar.calendar_id))
            creator_email = str(event.get("creator", {}).get("email", ""))
            if creator_domain(creator_email) not in config.acceptable_domains:
                decisions.append(
                    EventDecision(
                        event=event,
                        response="declined",
                        reason=(
                            f"creator {creator_email} is not in an acceptable domain"
                        ),
                        attendee_email=attendee_email,
                    )
                )
            else:
                pending_events.append((event, attendee_email))
        elif resource_status != "declined" and not event_is_transparent(event):
            existing_events.append(event)

    if not calendar.check_conflicts:
        for event, email in pending_events:
            if event_interval_or_none(event, config.timezone, log=log) is None:
                decisions.append(malformed_time_decision(event, email))
            else:
                decisions.append(
                    EventDecision(
                        event=event,
                        response="accepted",
                        attendee_email=email,
                    )
                )
        return decisions

    # Seed the conflict baseline with events already on the calendar, then
    # grow it as pending events are accepted so later pending events also
    # avoid colliding with earlier accepted ones.
    accepted_intervals = []
    for event in existing_events:
        interval = event_interval_or_none(event, config.timezone, log=log)
        if interval is not None:
            accepted_intervals.append((event, interval))
    # Process pending events oldest-first by creation time so that, among
    # mutually conflicting requests, the earliest booking wins deterministically.
    for event, attendee_email in sorted(
        pending_events, key=lambda item: str(item[0].get("created", ""))
    ):
        interval = event_interval_or_none(event, config.timezone, log=log)
        if interval is None:
            decisions.append(malformed_time_decision(event, attendee_email))
            continue
        conflict = next(
            (
                existing
                for existing, existing_interval in accepted_intervals
                if intervals_overlap(interval, existing_interval)
            ),
            None,
        )
        if conflict is None:
            decisions.append(
                EventDecision(
                    event=event,
                    response="accepted",
                    attendee_email=attendee_email,
                )
            )
            if not event_is_transparent(event):
                accepted_intervals.append((event, interval))
        else:
            decisions.append(
                EventDecision(
                    event=event,
                    response="declined",
                    reason=(
                        "conflicts with existing event "
                        f"'{conflict.get('summary', '')}' (ID: {conflict.get('id')})"
                    ),
                    attendee_email=attendee_email,
                )
            )
    return decisions


def event_is_transparent(event: Mapping[str, Any]) -> bool:
    """Return whether Google marks an event as free/non-blocking time."""
    return event.get("transparency") == "transparent"


def malformed_time_decision(
    event: dict[str, Any],
    attendee_email: str,
) -> EventDecision:
    """Decline a pending reservation whose start/end cannot be interpreted."""
    return EventDecision(
        event=event,
        response="declined",
        reason="event start/end time is malformed",
        attendee_email=attendee_email,
    )


def calendar_attendee(
    event: Mapping[str, Any], calendar_id: str
) -> Mapping[str, Any] | None:
    """Return this calendar account's attendee entry, matched case-insensitively."""
    wanted = calendar_id.casefold()
    for attendee in event.get("attendees", []):
        if not isinstance(attendee, Mapping):
            continue
        email = attendee.get("email")
        if isinstance(email, str) and email.casefold() == wanted:
            return attendee
    return None


def creator_domain(email: str) -> str:
    """Return the domain part of an event creator email."""
    if "@" not in email:
        return ""
    return email.rsplit("@", 1)[1].casefold()


def event_interval(
    event: Mapping[str, Any],
    timezone: dt.tzinfo,
) -> tuple[dt.datetime, dt.datetime]:
    """Return the (start, end) interval an event occupies, as datetimes.

    The endpoints are nudged inward by one second so that back-to-back events
    (one ending exactly when the next begins) are not treated as overlapping
    by :func:`intervals_overlap`.
    """
    one_second = dt.timedelta(seconds=1)
    return (
        event_time(event["start"], timezone) + one_second,
        event_time(event["end"], timezone) - one_second,
    )


def event_interval_or_none(
    event: Mapping[str, Any],
    timezone: dt.tzinfo,
    *,
    log: logging.Logger | None = None,
) -> tuple[dt.datetime, dt.datetime] | None:
    """Return an event interval, logging and skipping malformed event data."""
    try:
        return event_interval(event, timezone)
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        summary = str(event.get("summary") or "untitled")
        event_id = str(event.get("id") or "unknown")
        if log is not None:
            log.warning(
                "Skipping event '%s' (ID: %s) because its start/end time is "
                "malformed: %s",
                summary,
                event_id,
                exc,
            )
        return None


def event_time(value: Mapping[str, str], timezone: dt.tzinfo) -> dt.datetime:
    """Parse a Google Calendar event start/end field into a datetime.

    Timed events use a ``dateTime`` value; an absent offset falls back first to
    the event field's own ``timeZone`` value and then to the configured
    ``timezone``. All-day events use a ``date`` value and are anchored to
    midnight in ``timezone``.
    """
    if "dateTime" in value:
        parsed = dt.datetime.fromisoformat(value["dateTime"])
        if parsed.tzinfo is not None:
            return parsed
        event_timezone = value.get("timeZone")
        if event_timezone:
            return parsed.replace(tzinfo=ZoneInfo(event_timezone))
        return parsed.replace(tzinfo=timezone)
    parsed_date = dt.date.fromisoformat(value["date"])
    return dt.datetime.combine(parsed_date, dt.time(), tzinfo=timezone)


def intervals_overlap(
    left: tuple[dt.datetime, dt.datetime],
    right: tuple[dt.datetime, dt.datetime],
) -> bool:
    """Return whether two event intervals overlap."""
    return left[0] <= right[1] and right[0] <= left[1]
