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
changed what, newest first. Entries hold identifiers and counts only, never
names, amounts or credentials; an actor's address is looked up for display.
Opening this page is itself recorded.

Times show to the second in your computer's time zone, with the zone's short
name, so they can be compared with times recorded elsewhere. **From** and
**Through** are whole days in that zone.

## Filter the entries {#filter}

- **Show** picks the kinds listed: the five operational levels and Audit
  record. Tick Audit record alone to see only the audit trail. **Level** shows
  each entry's icon; point at one to see its name.
- **Activity** lists one fixed group together: Sign-in activity, Configuration
  changes, Family mail, ParishSoft refreshes, Reports and downloads, Security
  events, Family portal activity or Refused input.
- **Search** finds the words in an entry's type, its explanation or a recorded
  detail value, in either case, but not in actor addresses. A search with
  fewer than three letters or digits in a row reads every entry in the date
  range, so narrow the range first.
- **Ministry** lists the entries that name that Ministry, including a Ministry
  report download that included it.

Then choose **Apply filters**. Refused input is operational entries only, so
Audit record is greyed out while it is chosen. Family mail and ParishSoft
refreshes have both kinds. Every other group is audit records only, so the
levels are greyed out.

## Follow an entry {#related}

Each type is followed by a short explanation. Background worker is one of the
system's own processes, not a person. A warning, error or critical entry also
says what went wrong this time and what happens next, and a Recovered entry
says when the problem ended.

The **Related** column's icons list the entries from the same task or request,
by the same actor, about the same subject or for the same campaign, or open
the task's own page. Point at an icon to see its name.

## Sign-ins {#sign-ins}

A refused sign-in is recorded at most once every five minutes and names no
one, because anyone can try. A Google account that Google confirmed but this
system refuses is named, at most once every ten minutes per account and for 20
accounts every ten minutes in all.

## Share or export {#share}

**Link to these filters** is this page's address with the type, Ministry, Show
and date filters applied, to bookmark or send to another Administrator. Search
text and identifier filters are never put in a link, because web addresses are
kept in the server's records and in browser histories.

The page shows no identifiers; an export holds them, for at most the newest
10,000 entries.
