# Setting up Sync's Calendar reservations

How to move from `pk-validate-gcalendar-reservations` to Sync's Calendar
reservations module. What the module does is in its
[spec](../specs/sync/calendar-reservations/spec.md)
([#2223](https://github.com/epiphany40223/parishkit/issues/2223)).

Do the steps in this order. Until step 7 your old tool goes on as today.

## 1. Let the service account do this

In the Google Admin console: Security, Access and data control, API controls,
Manage domain-wide delegation. Find the service account that your old tool uses,
choose Edit, and **add** these three scopes. Leave those that are there.

```text
https://www.googleapis.com/auth/calendar.events
https://www.googleapis.com/auth/calendar.calendarlist.readonly
https://www.googleapis.com/auth/calendar.calendars.readonly
```

Google can take some minutes to apply this, and at worst a day.

The account that it acts as also needs the right "Make changes to events" on every
room's calendar. It has it if your old tool answers for that calendar.

## 2. The first look

This only reads. It changes nothing, and sends no mail. In a checkout of this
repository, with your old tool's configuration file:

```bash
python tools/calendar_first_look.py /path/to/your/config.yaml
```

It says what it will do and waits for your yes. It prints numbers and no names, so
you can send all of it to whoever looks after Sync. **Wait for their answer.**

## 3. Give Sync the key

On Sync's **Credentials** page, choose Add credential, then Google service account.
Paste the JSON key file's text, and enter the address of the account that it acts
as: the one in your old tool's configuration.

Sync asks Google at once whether the key and the account are good. It can't say
there whether the scopes of step 1 are granted. The next steps show that.

Then choose this credential for Calendar reservations, on the same page.

## 4. One made-up event

**Nobody else's invitation may be answered before this has worked.** It shows
that an answer leaves the other guests on the event.

1. Choose a room for which nobody else's invitation is waiting.
2. Invite that room and **two other people who know of this** to an event of
   yours. One of them accepts it before you go on.
3. On **Modules**, Calendar reservations: enter your domain under Who may book,
   and save. Add that one room under Calendars, and no other.
4. Choose Preview this change on the room's page. It sends nothing, and works
   while the module is off. It must list your event alone, as Accept. If it lists
   anything else, stop here.
5. Right after that, turn the module on, and choose Run now on the **Runs** page.
   Google sends mail for the answer.
6. Turn the module off again.
7. Look at the event in your own calendar. The room has accepted, and **both
   people are still there**, one with the answer already given.

If one of them is missing, leave the module off and tell whoever looks after Sync.

## 5. All rooms

Add the other calendars, and turn Check for conflicts off where your old tool's
configuration does.

## 6. Compare

Choose Preview this change on the module's page. It lists what Sync would answer
now, in all rooms. Your old tool, run with `--dry-run` at the same time, should say
the same but for the
[differences](../specs/sync/calendar-reservations/spec.md#differences). Most often
nothing is waiting, so look again when somebody has booked.

## 7. Change over

1. Turn off the schedule of your old tool.
2. Turn the module on. It runs every 15 minutes.

To go back, turn the module off and the old tool's schedule on. Neither keeps
anything that the other needs: Google itself has every answer.

## Afterwards

- **What became of a booking** is in **Logs**: each answer has one line with the
  room, the time, the reason, who booked and the title.
- **"Left for a person"** means that Sync can't decide, for example because the
  event doesn't say who booked. Answer it in Google Calendar.
- **A run that fails** says why on the Runs page. The commonest: a calendar that
  was deleted or is no longer shared, and more than 25 reservations to decline at
  once. In the second case nothing was answered. Look at the Preview, and if it is
  right, raise the number in the module's settings.
