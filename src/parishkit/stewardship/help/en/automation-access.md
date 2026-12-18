---
title: Automation access
audience: it
group: page
summary: Approve, follow and revoke the sessions that let the server's command line act as an Administrator.
pages: [automation_access, automation_approval#approve]
roles: [administrator]
phase: any
---

An automation session lets the server's command line, `pk-admin`, act as the
Administrator who approved it, until it expires or is revoked: the server
operator, a script or an assistant on the server can then run Admin commands
without a browser. Every action it
takes is recorded under that Administrator's name, and every Administrator is
told when one is approved.

## Approve a session {#approve}

The command line shows a user code and a link to the approval page, which
**Approve a session** also opens.

1. Enter the **User code** and choose **Continue**. A code expires ten minutes
   after it was shown.
2. Check the request: its **Label**, the Administrator it is for, its scope
   and lifetime, and the **Host**. Approve only a code you started yourself,
   or that someone you trust started for you just now.
3. Choose the **Scope** and the **Days until it expires**, then **Approve**.

A full-scope session can do everything you can in the portal, including
confirming Production, returning to Testing and deleting Testing data,
without asking again. A read-only session can only read status and progress.

## Follow and revoke sessions {#revoke}

**Live sessions** lists every live session of any Administrator, and any
Administrator may revoke one: choose its Revoke icon, then **Revoke**. It
stops working at its next command and can't be used again. Revoke a session as
soon as its task is done, and at once if nobody recognizes it.

Tick **Include ended sessions** to also list your own sessions that ended in
the last 30 days.

**Host** is the start of an identifier of the server a session was started on,
the same for every session started there. A session used from another server
is ended.

## Related {#related}

- [For Administrators: keep the system running](help:for-administrators#system)
- [During the campaign: when something looks wrong](help:during-the-campaign#wrong)
