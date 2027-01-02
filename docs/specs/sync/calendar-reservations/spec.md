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
| It overlaps an event of which Sync can't tell whether it does | none: left for a person |
| Otherwise | accepted, and it takes the room |

- **What takes the room:** every event on the calendar that it hasn't declined
  and that isn't marked as free. One that is left for a person doesn't, but a
  later booking for its time is left too, if its time can be read.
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

From today's tool. The Administrator approved 1, 2 and the limit on 2027-01-02.

1. **An event that is over is let go.** It is neither answered nor in the way of
   another. Today's tool answers up to 31 days back. One that is under way is
   still answered.
2. **An invitation is left for a person when it doesn't say who booked, or when
   its time can't be read.** Today's tool declines both. A decline goes out by
   mail, and isn't looked at again. Where nobody is named, a booking made later for
   the same time is left for a person too, as the first may still get the room.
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
10. **If Sync can't tell whether an event is in the way, the booking is left for a
    person.** That is an event of somebody else's that has guests, but not the
    calendar's own entry: the calendar may have declined it. Nobody is declined for
    it, and a later booking doesn't get the time of the one that is left. Today's
    tool declines such a booking.
11. **The calendar's own entry is the one that Google marks as such** (`self`:
    "whether this entry represents the calendar on which this copy of the event
    appears"). Only without a mark it is the one with the calendar's address, which
    is all that today's tool goes by. If the room was invited by another of its
    addresses, today's tool leaves it waiting, and declines others for it. If one
    entry has the mark and another the address, either may be somebody else's. Then
    the event counts as one without the calendar's own entry, and isn't answered.

**A run that would decline more than a set number of reservations answers
nothing at all,** and says so. A wrong domain would otherwise decline
every waiting booking in every room. The setting starts at 25. All dates of a
series count as one, and a booking of two rooms as two. Today's tool has no
limit.

### A run, step by step

1. **Before any request:** without a calendar there is nothing to do, and the run
   succeeds. Without a domain or a credential it fails.
2. **Every calendar is read,** within 5 minutes, and decided on. If Google can't
   be asked, the run ends here and nothing is answered.
3. **The limit** on declined reservations is checked over all calendars that could
   be read.
4. **The answers are sent,** a calendar at a time: first the declines that rest on
   nothing else, then what is accepted, then the declines that rest on that. The
   whole run may take 10 minutes. If Google can't be asked any more, the run ends
   there and says how many were answered. The next run does the rest.
5. **The run fails at its end** if a calendar was left alone or is gone, or if
   Google refused an answer. The others have been answered by then.

**A Preview** reads and decides in the same way and lists each answer, declines
first. It sends nothing. A Preview of one calendar looks at that one alone, and
says so. A Preview that fails shows no list, so it still succeeds in two cases in
which a run fails:

- Over the limit, it lists what the Administrator has to look at, and says that a
  run would answer nothing.
- With a calendar that is gone or can't be used, it names that one first, with the
  reason, and with its ID if it is gone. Then it lists the others.

**Known, and as in today's tool:** all calendars are read before anything is
answered. If somebody puts an event on a room's calendar by hand in those
minutes, Sync doesn't see it, and may still accept an invitation for that time.

### What a run says

- **A calendar that was left alone** is named in the reason, with the day and
  time of the event that can't be read, so that a person can find and mend it:
  until then its calendar is left alone in every run in which somebody waits for
  the room. In the others the summary names the event, and nothing fails. Where
  the event has only a part of its time, or only the day on which it was added,
  that is what it says.
- **An invitation left for a person is there again in every run.** So it is
  never a failure and never an alert. The summary counts them, and the log names
  each once, and again if its time, who booked it or the reason is another. A
  guest's reply changes none of these. For that Sync keeps a mark of each, from
  which nothing of the event can be read, for up to 500 of one calendar. More are
  only counted. A Preview's summary says where the first five are.
- **An answer of which Sync doesn't know whether Google took it** has a log line
  that says so, also when the job is stopped at that moment. It isn't sent again:
  the next run reads what the calendar's answer is. If the time was over before it
  was sent, or Google only said "too many requests", it surely wasn't taken, and
  there is no such line.
- **An event that changed meanwhile** is counted in the summary, not logged. The
  next run decides on it. Sync keeps a mark of it and its version. If the next run
  reads the same version, and Google says again that it has changed, that counts as
  a refused answer: it is logged, and the run fails. Otherwise nobody would hear of
  it.
- **A long reason is cut at its end.** So it begins with "Nothing was answered",
  the limit, or how many were answered, where a run stops early.
- **An event of somebody else's that has guests, but not the calendar's own
  entry,** can't be answered, as it can't be told whether it waits. The summary
  counts these and names them by day and time. A booking that only such an event
  is in the way of is left for a person.
- **The log has one line for each answer:** the room, the event's day and time,
  its title, who booked, the answer and the reason (the Administrator,
  2027-01-02). So an administrator can tell a person what became of a booking.
  The title and the address come from outside. They stand at the end of the line,
  the title last, so that they can't pass for the rest. Each is put on one line,
  without characters that can't be seen, cut at 200 characters, and escaped on the
  page and in exports like any text of the log. An invitation that is left for a
  person, and an answer that Google refused, have the same line.
- **No person stands in a run's summary or reason, or in an alert.** A Preview's
  list shows the title and who booked, as the log does.
- **Nothing keeps** the guests, the description, the place, a link, the key or
  Google's own words.

## Access

- Credential slot: a Google service account with a delegated subject. Two rights
  are needed, and both must be there: the scopes say what the key may ask for,
  and the sharing of each calendar says what the account may do there. That is
  "Make changes to events", or more.
- **The job asks for one scope,**
  `https://www.googleapis.com/auth/calendar.events`: it reads events and answers
  them. It can neither delete a calendar nor change who sees it, as the scope for
  all of Google Calendar that the CLI tool uses could.
- The [lookups](../modules/spec.md#lookups) of calendars' names use the same
  slot with the two narrowest scopes that read them:
  `https://www.googleapis.com/auth/calendar.calendarlist.readonly` (the
  account's list) and
  `https://www.googleapis.com/auth/calendar.calendars.readonly` (one calendar).
  The Administrator grants all three to the service account in the Google Admin
  console (domain-wide delegation). The CLI tool's full scope stays beside them
  until that tool is off: Google doesn't document whether a wider scope that is
  granted covers a narrower one.
- **When such a credential is saved,** Sync asks Google for one token, and refuses
  the save if Google doesn't accept the key or the account. A scope that isn't
  granted is no reason to refuse: the modules that use this kind of credential need
  different ones, and the Administrator may grant them later. A Preview and a run
  say when this module's is missing, with its name and where it is granted. No
  calendar is asked for, and the check ends after 20 seconds. If Google can't be
  reached, the credential isn't saved, and the words are to try again later.
- The Administrator's steps are in the
  [guide](../../../guides/sync-calendar-reservations.md).

### Asking Google

- **Reading:** a calendar's events from now until 547 days ahead, a series as
  single dates, in pages of 250. Of each event Sync asks for its ID, version and
  series, who booked and when, its last change, whether it is cancelled, start and
  end, free or busy, its title, whether it is the calendar's own, whether guests
  were left out, and the calendar's own entry with its answer. Google is asked to
  leave the guests out. Descriptions and places aren't asked for.
- **Answering:** one request for one event, which sets the calendar's own answer
  and leaves every other guest as they are. It counts only if the event still has
  the version that was read: one that was moved or removed meanwhile is left to
  the next run. A version in another form than Google's is never sent, as it could
  stand for any.
- **An event may get another version by Sync's own answers:** to another date of its
  series, or to the same event in another room. Only Google can show that. So if the
  version is another, and this run has answered such a one, Sync reads that one event
  again. It sends the
  answer once more only if the times, the calendar's own answer, who booked, free or
  busy, whether it is cancelled, and the series are as they were. The series is never
  answered as a whole.
- **An answer that may have arrived is never sent again in that run,** as people
  would get the same mail twice. Only Google's "too many requests" is tried again,
  after 2, 4, 8 and 16 seconds, as Google then did nothing. After any other failure
  of Google or of the connection the run ends.
- **A read is tried again** after 2, 6 and 18 seconds when Google is busy or out of
  reach. If Google says how long to wait, that counts, up to a minute; beyond that
  the next run tries.
- **Limits:** 30 seconds for one request; 2 MB for one page; 20,000 events and 400
  pages for one calendar.
- **Memory:** on Linux, a run over 18 calendars of 2,000 events each took 8 MB: 3 MB
  for the module's code and 5 MB for its work (a made-up Google, 2027-01-02).
- **One calendar alone is left,** with a reason, and the others go on: when Google
  doesn't have it, when the account may only read it, when it holds too much, or
  when any part of its list can't be read. A part of a list is never used, as the
  room would seem open where it isn't. An answer that doesn't say what the account
  may do there isn't Google's list, and is never taken for an empty one.
- Every failure has a sentence of Sync's own. Google's words, and what the client
  libraries log, are kept out.

### The first real request

Much of this is from Google's documentation, and no test asks Google. So the
Administrator first runs `python tools/calendar_first_look.py` with the CLI
tool's configuration file (approved on 2027-01-02, and his to start). It says
what it will do and that it changes nothing, and waits for a yes (`--yes` skips
that). It asks for the permission that could also answer events, to prove that it
was granted. It only reads, keeps nothing, and prints numbers: no name, address,
title or ID. A fault in the configuration is told by the setting's place alone.
It shows:

- whether the three narrow scopes are enough;
- whether a calendar's own answer comes along when the guests are left out;
- how often Google marks the calendar's own entry, and whether that is the one with
  its address. If another entry has the address, this isn't as planned. If none
  has, a person should look before the first real answer;
- whether Sync would do as the CLI tool does, but for the
  [differences](#differences);
- the time, requests and memory it takes.

The Administrator ran it on 2027-01-02, and all was as planned. The three scopes are
enough, and every calendar's own entry had both the mark and the address. But no
invitation waited at that moment, so accepting and declining weren't compared on
real ones.

It can't show what an answer does, as it sends none. The first real answer shows
that: to one made-up event, in a room that the Administrator names, and only on
his word at that time, as Google sends mail for it.

**Nothing else is answered before it has shown that no guest is lost.** Sync sends
a list with the calendar alone, and says with it that others were left out. If
Google took it for the whole list, every other guest would be removed from the
event. So the made-up event has at least two other guests, and afterwards each must
still be there, with the answer that they gave. Until then the module's settings
have that one room, where nobody else has an invitation waiting. If a guest is
missing, the module stays off, and the way of answering changes.

**Sync holds itself to that** (`calendar_reservations/trial.py`). Until the constant
there is changed, Sync answers one invitation in one calendar, and then no more:

- With more calendars in the settings a run fails before it asks Google, and with
  more to answer before the first answer, each with the reason.
- As the module runs every 15 minutes, the answer is marked as used before it is
  sent. The mark is taken away only if Google surely didn't take the answer: one
  in doubt was the one.
- The mark belongs to the number of the module's saved settings. Another answer
  needs somebody who changes the settings and saves them. Until then each run ends
  well, asks Google nothing, and says why: one that fails every 15 minutes would
  only make alerts.
- A Preview lists everything, and says that a run would answer nothing. The
  module's page tells of the hold for as long as it lasts.

The CLI tool's schedule is off during this test, as it could answer first: the run
must say "Accepted 1" and its log have the event's line.

Another question is whether answering one date of a
series changes the version of its other dates, and one room's answer that of the
same event in another room ([Asking Google](#asking-google)). What Google says to
an answer comes together in two places: `Google.answer`, and `send` in
`calendar_reservations/job.py`.

## What changes from the CLI tool

- **Config:** calendar records (`CalendarRef`, chosen with a picker that shows
  the current calendar or resource name) with the conflict-check flag; module
  settings for who may book and for the most reservations to decline in one run.
  The timezone comes from core settings.
- **Schedule:** every 15 minutes at first, as today's tool runs (the
  Administrator, 2027-01-02).
- **Dry run** becomes Preview.

Parity target: a real parish config with 18 calendars.
