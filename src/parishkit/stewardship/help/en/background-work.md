---
title: Background work
audience: it
group: page
summary: See the tasks the system runs behind the scenes, and why one is waiting or failed.
pages: [background, background_task_page]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/export-cleanup-error.html
---

The work the system does behind the scenes, such as ParishSoft refreshes,
email preparation and report exports. **Task state** filters the list, which
updates itself every 30 seconds. Select a task to see what it is doing, or why
it failed.

- A task waiting to try again hit a temporary problem, such as ParishSoft or
  the email provider not answering, and retries by itself.
- A task that stopped unexpectedly lost its process, for example when the
  server restarted; the system recovers it by itself.
- **Last activity** is when a running task last reported that it was still
  working.

A task's page updates itself while the task runs, and lists its history. A
failed export cleanup, Family mail preparation or report task may offer a
retry there. A refresh's progress counts records checked, not records changed;
once it finishes, its page says how many changed.
