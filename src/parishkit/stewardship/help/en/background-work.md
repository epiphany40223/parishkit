---
title: Background work
audience: it
group: page
summary: See the tasks the system runs behind the scenes, and why one is waiting or failed.
pages: [background, background_task_page#task]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/export-cleanup-error.html
---

The work the system does behind the scenes, such as ParishSoft refreshes,
email preparation and report exports. Most tasks start and finish by
themselves. Select a task to see what it is doing, or why it failed.

**Task state** filters the list, which updates itself every 30 seconds and
keeps the view you chose. Watching the page doesn't extend your sign-in.

- A task waiting to try again hit a temporary problem, such as ParishSoft or
  the email provider not answering, and retries by itself.
- A task that stopped unexpectedly lost its process, for example when the
  server restarted; the system recovers it by itself.
- **Last activity** is when a running task last reported that it was still
  working.

## A task's page {#task}

A task's page updates itself while the task runs, and lists its history. A
failed export cleanup, Family mail preparation or report task may offer a
retry there.

So does a failed start or end of the campaign. The Family form opens and
closes on time without it, but until the campaign is marked as closed,
[Finish the campaign](page:finish_campaign) stays unavailable.

In the list, choose Failed under **Task state**: the task is called
Campaign start or end. Find what went wrong, then choose **Retry closing the campaign** or
**Retry starting the campaign**. If a retry would do nothing, for example
because the end date was changed since, the page says so instead.

While a change to an email waits to be applied, a mail retry is
unavailable, and the page names the change. If nothing holds the change and it
still isn't applied after 20 minutes, the page warns you instead.

If many Family mail preparations failed, don't retry each one: see [Stop a
send](help:mail-queue#stop). The failed tasks of a stopped send stay in the
list, and their retry is refused.

A [refresh](help:refresh-from-parishsoft) places every ParishSoft record into
a complete new copy, reusing unchanged records rather than storing them again.
So its progress counts records checked, not records changed; once it
finishes, its page says how many changed. A refresh changes nothing in
ParishSoft and sends no mail.

## Related {#related}

- [For Administrators: keep the system running](help:for-administrators#system)
- [During the campaign: when something looks wrong](help:during-the-campaign#wrong)
