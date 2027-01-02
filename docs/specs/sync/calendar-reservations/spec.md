# ParishKit Sync module — Calendar reservations

People book a room by inviting its calendar to their event. This module answers
the invitations that wait: it accepts them, or declines them because the person
may not book or the room is taken. Overview: [Sync spec](../spec.md). Plan:
[tasks](tasks.md).

## Behavior

The checks are those of
[`pk-validate-gcalendar-reservations`](../../pk-validate-gcalendar-reservations/spec.md),
which remains the reference, but for the [differences](#differences) below. A
test compares the two over thousands of made-up calendars for as long as the
tool exists.

- Consumes no ParishSoft data.
- **The only thing it ever changes is the calendar's own answer to one event.**
  Google then tells the people concerned by mail. It never changes an event,
  another person's answer, or a calendar.
- **Only an invitation that waits is answered.** What was accepted or declined,
  by Sync or by a person, stands.
- **Each waiting invitation,** in this order:

| Case | Answer |
|---|---|
| It doesn't say who booked | none: left for a person |
| The booker's domain isn't listed under Who may book | declined |
| Its time can't be read | none: left for a person |
| Check for conflicts is off for this calendar | accepted |
| It overlaps an event that takes the room | declined |
| Otherwise | accepted, and it takes the room |

- **What takes the room:** every event on the calendar that it hasn't declined
  and that isn't marked as free. One that is left for a person doesn't.
- **The booking made first gets the room.**
- **Domains match exactly,** in any case: `staff.example.org` isn't
  `example.org`, and is entered by itself. Both sides are compared as mail servers
  write them, so `bücher.example` is `xn--bcher-kva.example`. The settings refuse
  an IP address, and letters that only look like plain ones, such as full-width
  ones.
- **Times:** one event may begin as another ends. A whole day, and a time
  without a zone, are in the parish's time zone.
- **Sync looks 547 days ahead,** as today's tool does. That is fixed, and no
  setting.
- **A cancelled event is passed over,** whether Google sends all of it or only its
  ID. An event that changes while its list is sent can come twice: its newest
  version counts alone.
- **Without a domain under Who may book,** a run answers nothing and fails, as
  everyone would be declined. The settings can be saved without one.
- **A decline that rests on an event accepted in the same run** is sent only
  after that acceptance has succeeded. Otherwise somebody would be declined for
  a room that stays open.

### Differences

From today's tool. 1, 2 and the limit are *Proposed*, each one line in
`calendar_reservations/decide.py` or the settings.

1. *Proposed:* **an event that is over is let go.** It is neither answered nor
   in the way of another. Today's tool answers up to 31 days back. One that is
   under way is still answered.
2. *Proposed:* **an invitation is left for a person when it doesn't say who
   booked, or when its time can't be read.** Today's tool declines both. A
   decline goes out by mail, and isn't looked at again.
3. **If the time of an event that takes the room can't be read, its whole
   calendar is left alone** and the run fails, as any booking might be on top of
   it. The others are answered
   ([Missing references](../modules/spec.md#missing-references) has the same
   rule). Today's tool skips such an event and could book over it.
   - That is so only while an invitation waits that needs the room. While none
     does, the run doesn't fail, and its summary names the event. An invitation
     with a clear answer, such as one from a stranger, then gets it.
   - A calendar that isn't checked for conflicts needs no such rule.
4. **An event without an ID makes its calendar's list unusable,** with the same
   result. Today's tool passes over it.
5. **On the night the clocks are put back,** an event that ends at 2:00 AM and is
   given without an offset lasts until then. Today's tool has it end an hour
   early, and could book over that hour.
6. **On the night the clocks are put forward,** an event that ends at 3:00 AM and
   is given without an offset ends as the clocks jump from 2:00. Today's tool has
   it last until 4:00, and would decline a booking in that hour.
7. **An event that comes twice counts once, and a cancelled one not at all.**
   Today's tool decides each entry, so an event could be declined for itself. It
   doesn't ask Google for cancelled ones, and neither does Sync.
8. **A domain with other letters can be used.** Today's tool compares it as it is
   written, and Google may write it in the other form.
9. **An event whose time zone is a folder's name,** such as "America", has a time
   that can't be read, as with any unknown zone. On a server that takes its time
   zones from Python's own package, today's tool stops at such an event.

*Proposed:* **a run that would decline more than a set number of reservations
answers nothing at all,** and says so. A wrong domain would otherwise decline
every waiting booking in every room. The setting starts at 25. All dates of a
series count as one, and a booking of two rooms as two. Today's tool has no
limit.

### What a run says

- **A calendar that was left alone** is named in the reason, with the day and
  time of the event that can't be read, so that a person can find and mend it:
  until then its calendar is left alone in every run in which somebody waits for
  the room. In the others the summary names the event, and nothing fails. Where
  the event has only a part of its time, or only the day on which it was added,
  that is what it says.
- **An invitation left for a person is there again in every run.** So it is
  never a failure and never an alert. The summary counts them, and the log names
  each once for each version of the event.
- No reason, summary or log line has an event's title or who booked. Only a
  Preview's list shows them. Nothing keeps the guests, the description or the
  place.

## Access

- Credential slot: a Google service account with a delegated subject that can
  read the calendars and update attendee responses on them (the full
  Calendar scope the CLI tool uses), because the module accepts and declines
  pending reservations, not just reads them.
- The [lookups](../modules/spec.md#lookups) of calendars' names use the same
  slot with the two narrowest scopes that read them:
  `https://www.googleapis.com/auth/calendar.calendarlist.readonly` (the
  account's list) and
  `https://www.googleapis.com/auth/calendar.calendars.readonly` (one calendar).
  The Administrator grants both to the service account in the Google Admin
  console (domain-wide delegation), beside the full scope: Google doesn't
  document whether a wider scope that is granted covers a narrower one.

## What changes from the CLI tool

- **Config:** calendar records (`CalendarRef`, chosen with a picker that shows
  the current calendar or resource name) with the conflict-check flag; module
  settings for who may book and for the most reservations to decline in one run.
  The timezone comes from core settings.
- **Schedule:** every 15 minutes at first, *Proposed*.
- **Dry run** becomes Preview.

Parity target: a real parish config with 18 calendars.
