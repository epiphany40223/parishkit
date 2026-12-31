---
title: Questions for IT staff
audience: it
group: faq
summary: Short answers to questions about keeping the system running.
pages: []
roles: [administrator]
phase: any
---

Each answer is short, and links the topic that says more.

## Why does System health say Not current? {#not-current}

Three checks in a row failed, so the page shows what it last knew and keeps
trying. It turns current again by itself once a check works. See
[System health](help:system-health).

## How do I hear that the site itself has stopped? {#outside-monitor}

Alerts come from the site's own services, so they stop when those do. Let an
outside monitoring service ask, which also notices when the whole site is
away. Any will do, such as UptimeRobot. Enter:

- the address: your site's own, with /status at the end, such as
  `https://stewardship.example.org/status`;
- how often: once a minute, or every five minutes at most;
- when to alert: after three failures in a row if it asks every minute, or two
  if every five minutes. A failure is any answer but 200, or none within 10
  seconds. If the service counts minutes instead, let it wait two minutes if
  it asks every minute, or five if every five.

Also have it watch the site's certificate. The address says only “ok” or “not
ok”, never why, since anyone can open it.

When it reports a failure, open [System health](page:system_health). If the page
doesn't open, call the server operator. Otherwise:

- Version and services, and Mail, name what isn't running.
- Version and services says when [the disk is nearly
  full](help:system-health#disk). Ask the server operator to free some space at
  once.
- If Mail says Halted, don't restart anything: fix the cause, then [clear the
  halt](help:system-health#mail).
- If nothing else is wrong and Mail says that sending is paused after an outage,
  that is the cause. Look for what keeps the server from reaching Google. Sending
  goes on by itself after that.

A failure during an update of the server ends by itself within minutes.

A halted mail sender, or a mail outage that has lasted an hour, counts only in
Production, while a campaign is scheduled or open.

The address says nothing of a shorter outage, a paused campaign, mail that
Google limits, a refused email that halts nothing, a task that hangs or a disk
that is filling up but not yet nearly full.

On the day of a send, also watch the send's progress: “ok” means that the
services run, not that emails arrive.

## What if the site is slow but everything is running? {#one-visitor}

While emails go out that is usual. Otherwise one visitor may be keeping the site
busy. The server operator can see this on the server and block the address: the
launch runbooks, among ParishKit's guides, have the steps under “One visitor
overloads the site”.

## What if no Administrator can sign in? {#locked-out}

If another Administrator still can, they correct the user on
[Users](page:users). Otherwise the server operator can put it right on the
server. The index of the launch runbooks, among ParishKit's guides, leads to the
steps: “An Administrator can't sign in to the Admin portal”, or “Replace the
Google sign-in client” if Google itself shows an error.

## Why is Family email waiting when nothing is wrong? {#mail-waiting}

Some waits are deliberate: a pause, the daily limit, Gmail's limit, a
campaign change being applied, or a retry. They keep the Mail tile Working,
and its summary names the first that holds. [Mail](help:system-health#mail)
lists each one.

## Why was a ParishSoft refresh refused? {#refused}

It would have removed too many Families, Members, Ministry memberships or email
addresses at once, so the data was kept, and later refreshes are refused too. Fix
the drop in ParishSoft, or check it there and accept it once. See
[ParishSoft refresh](help:system-health#refresh), or
[Many memberships end on one day](help:system-health#memberships-end).

If System health says instead that ParishSoft sent data this site can't use,
accepting doesn't help: usually a record has to be corrected in ParishSoft.

## Why is there no next backup time? {#next-backup}

The backup schedule is set on the server, which the portal can't read, and a
failed scheduled backup leaves no record. So the page can only say when a
backup last finished. See [Backups](help:system-health#backups).

## Why did a task stop unexpectedly? {#stopped}

It lost its process, for example when the server restarted. The system
recovers it by itself. See [Background work](help:background-work).

## Why can't a Family open its form? {#form}

A Member's ParishSoft data has a value the form can't accept, such as a name
that is too long. Correct the field named in ParishSoft; the Family can open
the form after the next refresh. See
[Families the form cannot open](help:families-the-form-cannot-open).

## Why don't System logs show Families' names or amounts? {#no-names}

Entries hold identifiers and counts only, never names, amounts or
credentials. The Actor column looks up the person's name or address only to
show it, and an export holds the identifiers. See
[System logs](help:system-logs).

## How long can an automation session act for me? {#automation}

Until it expires or someone revokes it, and only from the server it was
started on. A full-scope session can do everything you can, without asking
again. Revoke it as soon as its task is done. See
[Follow and revoke sessions](help:automation-access#revoke).
