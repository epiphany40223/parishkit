# Setting up Sync's Calendar reservations

How to move from `pk-validate-gcalendar-reservations` to Sync's Calendar
reservations module. What the module does is in its
[spec](../specs/sync/calendar-reservations/spec.md)
([#2223](https://github.com/epiphany40223/parishkit/issues/2223)).

Do the steps in this order. But for step 4, your old tool goes on as today until
step 7.

## 1. Let the service account do this

In the Workspace Admin console: Security, Access and data control, API controls,
Manage Domain Wide Delegation. Find your old tool's service account by its Client
ID: that is the account's Unique ID in the Google Cloud console, and `client_id` in
its JSON key. Choose Edit, and **add** these three scopes. Leave those that are
there. In one field, separate them by commas.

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
as: the one in your old tool's configuration. It should have no administrator role
in Google Workspace, as it needs none: the calendars are shared with it.

Sync asks Google at once whether the key and the account are good. It can't say
there whether the scopes of step 1 are granted. The next steps show that.

Then choose this credential for Calendar reservations, on the same page.

## 4. One made-up event

**Nobody else's invitation may be answered before this has worked.** It shows
that an answer leaves the other guests on the event. Until then Sync holds itself
back: as long as the module's page says so, it answers one invitation in one
calendar, and then no more. If more is waiting, it answers none at all.

1. **Turn off the schedule of your old tool.** It would answer the room first, and
   you would see its answer and not Sync's.
2. Choose a room for which nobody else's invitation is waiting. Invite that room
   and **two other people who know of this** to an event of yours that doesn't
   repeat. One of them accepts it before you go on.
3. On **Modules**, Calendar reservations: enter your domain under Who may book,
   and save. Add that one room under Calendars, and no other.
4. Choose Preview this change on the module's page. It sends nothing, and works
   while the module is off. It must list your event alone, as Accept. If it lists
   anything else, stop here: leave the module off, and turn the schedule of your old
   tool on again.
5. Right after that, turn the module on, and choose Run now on the **Runs** page.
   Google sends mail for the answer.
6. **Wait until the run has ended and says "Accepted 1".** If you turn the module
   off while the run still waits for its turn, it is skipped. Then turn the module
   off, and the schedule of your old tool on. Do that too if the run ends and says
   anything else.

   The module also runs by itself, and that run can come first. If your run says
   that Sync has sent the one answer, open the run before it on the Runs page: that
   is the one that must say "Accepted 1".
7. Under Logs of this run there must be a line "Accepted" with your event's title.
   If it isn't there, or the run didn't say "Accepted 1", the event shows nothing:
   say so to whoever looks after Sync.
8. Look at the event in your own calendar. The room has accepted, and **both
   people are still there**, one with the answer already given.

If one of them is missing, leave the module off. In any case tell whoever looks
after Sync what you saw.

**If it has to be done again:** Sync has used up its one answer, also when it isn't
known whether Google took it. Its runs then say that they answer nothing. So first
change a number in the module's settings, such as the most reservations to decline
in one run, and save. Then begin again at 1, with another event.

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

1. Wait for the version of Sync whose module page no longer says that it answers one
   invitation and then no more. Before it, each run with several rooms fails and
   answers nothing, so leave the module off.
2. Turn off the schedule of your old tool.
3. Turn the module on. It runs every 15 minutes.
4. Once the old tool is off for good, take its wide scope away, at the place of
   step 1: `https://www.googleapis.com/auth/calendar`. Keep it only if another tool
   uses this service account with it.

To go back, turn the module off and the old tool's schedule on. Neither keeps
anything that the other needs: Google itself has every answer. Without its wide
scope the old tool can't run, so give it back first.

## If something goes wrong

- **You added the wrong room:** turn the module off if it is on. Then delete that
  calendar from the module's page. Nothing was answered for it unless the log says
  so.
- **The Preview lists more than your event** (step 4): somebody else's invitation
  waits in that room. Don't turn the module on, and turn the schedule of your old
  tool on again. Delete the room in Sync, and begin again with another.
- **Google refuses the key:** look whether the key was deleted in the Google Cloud
  console, and whether the account that it acts as is still there. Sync keeps
  nothing that it refused.
- **Google doesn't let the key do something:** look at step 1 again, at the Client
  ID and each scope. It can take up to a day.
- **Somebody was declined by mistake:** open the event on the room's calendar in
  Google Calendar, as somebody who may change it, and answer Yes for the room.
  Sync leaves every answer that is there. Then tell the person, as they had a mail.
  The log says why it was declined.

## Afterwards

- **What became of a booking** is in **Logs**: each answer has one line with the
  room, the time, the reason, who booked and the title.
- **"Left for a person"** means that Sync can't decide, for example because the
  event doesn't say who booked. Answer it in Google Calendar.
- **A run that fails** says why on the Runs page. The commonest: a calendar that
  was deleted or is no longer shared, and more than 25 reservations to decline at
  once. In the second case nothing was answered. Look at the Preview, and if it is
  right, raise the number in the module's settings.
