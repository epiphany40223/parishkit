---
title: System logs
audience: it
group: page
summary: Search what the system did and who changed what, follow related entries, and share or export a view.
pages: [logs]
roles: [administrator]
phase: any
---

The log holds operational entries, what the system did, and audit records, who
changed what, newest first unless you sort by Time the other way. Entries hold
identifiers and counts only, never names, amounts or credentials; an actor's
name or address is looked up for display. Opening this page is itself
recorded.

Times show to the second in your computer's time zone, with the zone's short
name, so they can be compared with times recorded elsewhere. **From** and
**Through** are whole days in that zone: From starts at midnight, and Through
includes its whole day.

## Filter the entries {#filter}

- **Show** picks the kinds listed: the five operational levels and Audit
  record, which has no level but its own clipboard icon. Tick Audit record
  alone to see only the audit trail, or leave it unticked for operational
  entries only; tick at least one. **Level** shows each entry's icon, the
  same as its choice's; point at one to see its name.
- **Activity** lists [one fixed group](help:system-logs#activity) together:
  Sign-in activity, Configuration changes, Family mail, ParishSoft refreshes
  and updates, Reports and downloads, Security events, Family portal activity,
  Refused input or Server updates.
- **Search** finds the words in an entry's type, its explanation or a recorded
  detail value, in either case, but not in actor addresses or the sentence
  that says what went wrong. A search with fewer than three letters or digits
  in a row reads every entry in the date range, so narrow the range first.
- **Ministry** lists the entries that name that Ministry, including a Ministry
  report download that included it.

Then choose **Apply filters**. Refused input is operational entries only, so
Audit record is greyed out while it is chosen, and Apply waits for a level.
Family mail and ParishSoft refreshes and updates have both kinds. Every other
group is audit records only, so the levels are greyed out, and Apply waits for
Audit record.

## What each activity lists {#activity}

An activity lists a fixed group of entry types, so nobody types internal type
names one at a time.

- Sign-in activity: portal sign-ins, sign-ins confirmed again for a protected
  action, sign-outs and refused sign-ins, and sessions that timed out, were
  ended because access was removed, or were replaced by a new sign-in or by
  one carrying changed roles.
- Configuration changes: settings changes from request through review to
  applied, refused or cancelled, mail schedule and live campaign changes,
  portal user role changes, hosted file changes, stored key replacements and
  initial setup: starting it, entering and clearing its credentials, its test
  email and Slack message, and locking it or letting it expire.
- Family mail: each outgoing email's steps (sent, retried, refused or delivery
  unknown), Administrators' decisions about them, cleared refused addresses,
  delivery pauses, test emails and mail provider failures. An email's steps
  don't record whom it was for, so Staff report and alert emails are listed
  too.
- ParishSoft refreshes and updates: refreshes accepted, rejected, replaced
  or turned into a full reload, and their failures and holds; updates sent to
  ParishSoft from Update ParishSoft; a refused change accepted once; and the
  Ministry leader changes a refresh makes. A time limit that stopped a
  refresh is listed under its own type, such as `task_timed_out`.
- Reports and downloads: reports and exports requested, made, cancelled or
  downloaded, from the portal or the command line. Opening a report page is
  not listed.
- Security events: settings changes that widened access or replaced the
  backup encryption key, and their acknowledgements; automation sessions
  approved, refused or ended, and the privileged actions they ran;
  Administrator access or sign-in limiting restored; and the installation's
  encryption keys changed.
- Family portal activity: Families signing in and out, sessions ending,
  responses, invalid links, Family links prepared or added, and the Family
  portal closed for maintenance.
- Refused input: each Admin page request or `pk-admin` command the system
  refused, with the page or command, the fields and why. Nothing typed is
  kept: only a value checked from a fixed set, such as a chosen time zone or
  an uploaded file's size, is shown.
- Server updates: each update the server installed, one that failed, and one it
  could not install, with the versions. A check that found nothing new, or an
  update put off, isn't listed. [Updates](help:updates#past) says what to do
  about a failed one.

## Follow an entry {#follow}

Each type is followed by a short explanation. Background worker is one of the
system's own processes, not a person. A warning, error or critical entry also
says what went wrong this time and what happens next. A Recovered entry says
when the problem ended, or what still to check; its chain link lists the entry
that opened the problem.

The **Related** column's icons list the entries from the same task or request,
by the same actor, about the same subject or for the same campaign, or open
the task's own page, or a live campaign's end-date change's Change status. An
entry shows only the icons that apply to it. Point at an icon to see its name.

The **Actor** column names the person. Its same-actor icon keeps the chosen
activity, listing only that person's entries in it.

## Sign-ins {#sign-ins}

A refused sign-in is recorded at most once every five minutes and names no
one, because anyone can try.

A Google account that Google confirmed but this system refuses (its address is
not a user, the person is disabled, or access was removed during the sign-in)
is named, at most once every ten minutes per account and for 20 accounts
every ten minutes in all. Past that, it is recorded like any other refused
sign-in.

[Users](help:users) links to Sign-in activity, and a user's Edit page to that
person's entries.

## Share or export {#share}

**Link to these filters** is this page's address with the type, Ministry, Show
and date filters applied, to bookmark or send to another Administrator; the
address bar follows it too. Search text and identifier filters are never put
in a link, because web addresses are kept in the server's records and in
browser histories.

A link's From and Through are days in the time zone of the computer it was
made on, and the page says so when that differs from yours.

The page shows no identifiers; an export holds them, for at most the newest
10,000 entries. The name of a file that stops there has “newest-10000” in it.

## Related {#related}

- [For Administrators: keep the system running](help:for-administrators#system)
- [During the campaign: when something looks wrong](help:during-the-campaign#wrong)
- [Questions for IT staff](help:questions-for-it-staff)
