---
title: Refresh from ParishSoft
audience: it
group: page
summary: Start a full ParishSoft refresh now, follow it, and load a new campaign's data.
pages: [source_refresh]
roles: [administrator]
phase: any
---

A full refresh re-reads every Family, Member and Ministry from ParishSoft,
including Ministry rosters and giving, and uses the result once it completes.
It changes nothing in ParishSoft and sends no mail. The refresh schedule on
[ParishSoft](page:integration_settings/parishsoft) keeps the data current.

## Refresh now {#now}

Choose **Refresh now**. The refresh runs in the background, and its progress
shows below the button. The progress counts every record checked; once the
refresh finishes, its Background task says how many changed.

While a refresh runs, the one you request follows it. A request while a full
refresh waits to run may join that run.

## Read the status {#status}

- “ParishSoft data as of” is when the newest data was read, normally at the
  last full refresh.
- “Connection” says only whether ParishSoft answers.
- A late scheduled full refresh is shown here, and Administrators are alerted
  once it is more than a set number of minutes late. During a Family email
  send it is held, and runs when the send ends.
- When a full refresh did not finish, **See what went wrong** opens its
  Background task. Changes made in ParishSoft since the last full refresh that
  finished appear after the next one.

## Load a new campaign's data {#load}

At the campaign setup wizard's load step, this page reads the campaign's
Families, Family codes and giving with one full refresh.

Choose **Load the campaign's ParishSoft data**. The boxes show each part of
the load, and the page updates by itself, even if you leave and come back.
Once it is done, continue: going live needs the data.

If the load fails, **See what went wrong** opens its Background task, and
**Try again** starts a new load.
