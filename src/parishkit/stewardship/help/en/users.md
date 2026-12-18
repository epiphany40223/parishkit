---
title: Users
audience: it
group: page
summary: Add, change and delete who may sign in, import and email Ministry leaders, and read a user's timeline.
pages: [users, user_new, user_edit, user_delete, user_leader_import, user_leader_emails, user_timeline]
roles: [administrator]
phase: any
---

A user is one email address with a Name and one role. Only users can sign in
to the Admin portal, each with a Google Account for that address, which need
not be a Gmail address. The Name is a label for this portal, not tied to a
ParishSoft Member.

Roles are levels, each including everything below it:

- Ministry leader: sees only the Ministries they lead in ParishSoft.
- Staff: also sees every Ministry.
- Administrator: can see and change everything, including users.

A Staff user may also be given Family pledges: they then see each Family's
pledge, its code and Open form, and the Pledges review work. Other Staff see
campaign totals only. Administrators always have it; Ministry leaders can't.

The page has three tabs, each with its count: Users, Leaders to add and
Email leaders.

## Add or change a user {#change}

1. Choose **New user**, or a user's Edit icon.
2. For a new user, enter the **Email**: ParishSoft names that list the address
   are suggested for the Name. Choose the role, and for Staff whether they
   **Can see individual Family pledges**.
3. Choose **Add the user**, or **Save** on Edit user, check the change and
   choose **Apply**. Nothing takes effect until the status says Applied.

Making someone an Administrator tells every other Administrator. Your own
user, and the only Administrator, must stay an Administrator. To change an
address, delete the user and add the new address.

## Delete a user {#delete}

A user's Delete icon asks first. The person can no longer sign in, and their
open sessions end on their next request. You can't delete your own user.

## Import Ministry leaders {#import}

The Leaders to add tab lists the people who lead one of this campaign's
Ministries in ParishSoft but can't sign in yet.

Tick some and choose **Import selected**, or choose **Import all**. The review
shows them as new Ministry leader users. Anyone who became a user meanwhile is
skipped, and no existing user changes. A leader with no email address in
ParishSoft isn't listed; [Ministries](page:ministries) names them.

Importing tells the leaders nothing. Once it is applied, the dialog usually
offers to email them how to sign in, or says why it can't now. **Not now**
skips the email, and **Email them now**, beside the import's status line,
offers it again.

## Email Ministry leaders {#email}

The Email leaders tab sends each chosen Ministry leader user one email: that they can sign in, with which address, and how many requests are open in
each Ministry they lead. It names no parishioner. Tick leaders, choose **Email
selected** and apply the review. Nothing is ever sent automatically.

In [Testing mode](help:glossary#testing-mode) the counts are of the requests
in the current Testing rehearsal, and every email goes only to the
[Testing recipient](help:glossary#testing-recipient).

**Last emailed** says when a leader was last emailed here and how that email
has ended so far; [Sent mail](page:deliveries) lists these emails too. It
counts only emails sent in the site's current mode: after you go live, a
leader emailed only in Testing reads Never, because that email went to the
Testing recipient.

The line under the table on the Users tab counts the Ministry leaders who
have never signed in; their **Last successful sign-in** reads Never.

## A user's timeline {#timeline}

Select a user's email address to open their Timeline: their sign-ins and
sign-outs, Admin actions, role changes and every email sent to the address,
newest first. Pages they opened are listed only when **Kind** is Pages viewed.
**Kind**, **From** and **Through** narrow the lines; the summary covers
everything.

Sign-ins, actions and emails follow the address, so a user deleted and added
again shows the earlier ones too. Delivered means the mail service accepted
the email, not that it reached the inbox. When the address is on a ParishSoft
Family's or Member's contact record, that Family's summary and form activity
are shown too.

**See sign-in activity in System logs** opens the sign-in activity in [System
logs](page:logs).
