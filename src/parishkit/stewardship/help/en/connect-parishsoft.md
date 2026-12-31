---
title: Connect ParishSoft
audience: it
group: page
summary: Make the first connection, replace the API key, check it and schedule refreshes.
pages: [integration_settings/parishsoft]
roles: [administrator]
phase: before
---

**Requires:** the Administrator role here, and the ParishSoft API key that
ParishSoft issued to the parish.

## First connection {#first}

The setup wizard makes the first connection, at its
[ParishSoft connection](help:set-up-stewardship#parishsoft) step. The step
needs only the API key.

1. Paste the key and save it. The wizard asks ParishSoft which organizations
   the key reaches, usually in a few seconds.
2. Confirm the organization found, or choose the parish's own from the list.
   An organization with no Families can't be chosen. The choice can't be
   changed after setup.
3. The next step checks that ParishSoft answers. It reads the organization's
   name and how many Families and Members it holds, and changes nothing in
   ParishSoft.

The parish data is loaded as setup finishes, which takes about ten minutes
for a few thousand Families. From then on, the ParishSoft page shows the
organization's name and ID.

## Replace the key {#key}

The new key must reach the same organization.

1. Open [ParishSoft](page:integration_settings/parishsoft) from
   [Integrations](page:integrations).
2. Paste the key into **New ParishSoft API key**, choose **Save**, then
   **Apply** in the confirmation.
3. Wait for the status line at the top of the page. The key is checked with
   ParishSoft in the background, usually within a minute, and switched to
   automatically: the line reads “Key updated.” If the check fails, the
   current key stays in use ([if it fails](help:connect-parishsoft#fails)).

A refresh schedule change can't be saved together with a new key. Save the
schedule first.

## Check the connection {#check}

The Connection line says whether ParishSoft answers:

- “working”, with the time of the last answer. It says so too when a refresh was
  [refused because too much changed](help:system-health#refresh): ParishSoft did
  answer.
- “failing since”, with the time of the first failure.
- “not checked since”, when no refresh has read ParishSoft for too long, with
  the time of the last one that did. It says “not checked yet” before the
  first one.

To read everything from ParishSoft now, choose **Run a full refresh now**
here, or **Refresh now** on
[Refresh from ParishSoft](page:source_refresh). Staff then see current
Families, Members and Ministries.

## Schedule refreshes {#schedule}

Under **Refresh schedule**, choose a **Basic schedule**, or **Advanced** for
rules, skipped times and a list of times as text. Times are in the current
campaign's time zone, or the parish's when there is no campaign. **Next seven
days** lists the refreshes the schedule gives. Choose **Save**, check the
changes, then choose **Apply**.

While **Skip refreshes around Family emails** is ticked, no scheduled refresh
starts as a reminder is prepared or a Family email is sent. The nightly full
refresh still runs, and so does a refresh you start yourself.

## If it fails {#fails}

- **The new key was not accepted:** it is wrong or no longer valid. The
  previous key is still in use. Paste the key again, whole and with no spaces.
- **The new key doesn't reach the organization:** that key can't be used. The
  previous key is still in use. Paste a key that reaches the organization
  named on the page, or ask ParishSoft for one.
- **The change did not finish within an hour:** if the page says it was undone,
  try again. If it is not undone yet, ask the server operator to check
  ParishSoft's key installer, at once if the page says that refreshes are
  stopped.
- **Switching to the new key did not finish:** the page says so in red, and
  refreshes are stopped. Choose **Finish switching to the new key** now.
- **Connection says failing:** read [System logs](page:logs), which say
  whether ParishSoft could not be reached, answered too slowly, returned an
  error or refused the key. Only if it could not be reached or did not answer,
  check the server's outbound HTTPS and DNS to
  `ps-fs-external-api-prod.azurewebsites.net`.

A refresh that fails keeps the previous data. Administrators are alerted when
a scheduled full refresh is late.

## Security {#security}

The key is sealed as you apply it, checked, then installed on the server. It
is never shown again, not even to you; the audit log records the change
without the key. To rotate it, paste a new one.

## Related {#related}

- [Before the campaign: set up the system](help:before-the-campaign#set-up)
- [Integrations](help:integrations)
- [Refresh from ParishSoft](help:refresh-from-parishsoft)
