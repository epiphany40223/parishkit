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
[ParishSoft](page:integration_settings/parishsoft) keeps the data current;
this page runs one now, instead of waiting for the next.

## Refresh now {#now}

Choose **Refresh now**. The refresh runs in the background, and its progress
shows below the button. It re-reads everything, so it usually takes a few
minutes. The progress counts every record checked; once the refresh finishes,
its Background task says how many changed.

While a refresh runs, the one you request follows it. A request while a full
refresh waits to run may join that run.

While a campaign is set up, this page is the wizard's load step. Once the
campaign's data is loaded, **Refresh now** is there too, under the number of
Families and the time of the data.

The step stays done, and you can continue while the refresh runs. If it
fails, the data loaded before stays in use, and **See what went wrong** opens
its Background task.

When the campaign needs other data, such as after you switch Financial
stewardship off or on, a refresh usually starts by itself. If Check still asks
for one, choose **Refresh now**.

## Read the status {#status}

- “ParishSoft data as of” is when the newest data was read, normally at the
  last full refresh.
- “Connection” says only whether ParishSoft answers.
- A late scheduled full refresh is shown here, and Administrators are alerted
  once it is later than the configuration's
  `operational_alerts.source_stale_seconds` (30 minutes by default). During a
  Family email send it is held, and runs when the send ends.
- “held while the site goes live” replaces the next refresh's time while a
  [go-live](help:go-live) holds it. Scheduled refreshes start again by
  themselves, at most three hours after the go-live or its last Refresh and
  check again started.
- When a full refresh did not finish, **See what went wrong** opens its
  Background task. Changes made in ParishSoft since the last full refresh that
  finished appear after the next one.
- “refused because some counts fell too far” means that the refresh would have
  removed too much at once, so its data was not used. Later refreshes are
  refused too until the drop is fixed in ParishSoft or accepted: see
  [System health](help:system-health#refresh).

  Expect it the day after all the parish's memberships end. It may also come when
  only [many of them end](help:system-health#memberships-end). Then choose
  **Refresh now** first, and accept the change straight after that refresh is
  refused: an acceptance is lost if any count falls further meanwhile.
- “fewer Families” means that the campaign has noticeably fewer Families than in
  the week before. The message gives both counts and says what to do. [More about this
  warning](help:system-health#families-lost).

A membership that ParishSoft holds twice doesn't stop a refresh. [System
health lists them](help:system-health#doubled-memberships), so that you can
delete the extra ones in ParishSoft.

## Load a new campaign's data {#load}

At the campaign setup wizard's load step, this page reads the campaign's
Families, Family codes and giving with one full refresh. It usually takes a
few minutes.

The load starts by itself once the campaign is created. If it did not, choose
**Load the campaign's ParishSoft data**; if it failed, choose **Try again**.
The boxes show each part of the load in order: not started, in progress, done
or failed. The page updates by itself, and the load goes on if you leave and
come back.

Once it is done, continue: going live needs the data, and the scheduled
refreshes then keep it current. After a correction in ParishSoft, choose
**Refresh now** here instead of waiting for the next one.

If the load fails, **See what went wrong** opens its Background task, and
**Try again** starts a new load.

“no Families matched” means that the load finished, but ParishSoft has no
Family that the campaign's choice of Families includes. Correct the Families
in ParishSoft, then choose **Try again**.

## Related {#related}

- [Before the campaign: create the campaign](help:before-the-campaign#create)
- [For Administrators: keep the system running](help:for-administrators#system)
