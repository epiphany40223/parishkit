---
title: Users
audience: it
group: page
summary: Add, change and delete who may sign in, import and email Ministry leaders, and read a user's timeline.
pages: [users, user_new#change, user_edit#change, user_delete, user_leader_import, user_leader_emails, user_timeline#timeline]
roles: [administrator]
phase: any
---

A user is one email address with a Name and one role. Only users can sign in
to the Admin portal, each with a Google Account for that address, which need
not be a Gmail address. The Name is a label for this portal, not tied to a
ParishSoft Member.

Roles are levels, each including everything below it:

- Ministry leader: sees only the Ministries they lead in ParishSoft.
- Staff: also sees every Family's contact details and answers, every Ministry's
  requests and the campaign's totals. This is not the Ministry role called
  Staff in ParishSoft, which can make someone a
  [Ministry leader](help:campaign-settings#leader-roles).
- Administrator: can see and change everything, including users.

A Staff user may also be given Family pledges: they then see each Family's
pledge, its code and Open form, and the Pledges review work. Whoever answers the
phone or enters paper forms needs it. Other Staff see pledges only as campaign
totals. Administrators always have it; Ministry leaders can't.

The page has three tabs, each with its count: Users, Leaders to add and
Email leaders. On the Users tab, **Last successful sign-in** is the latest
sign-in that was allowed and opened a session; a refused attempt doesn't
count. Times are in your computer's time zone.

## Add or change a user {#change}

1. Choose **New user**, or a user's Edit icon.
2. For a new user, enter the **Email**: ParishSoft names that list the address
   are suggested for the Name. Choose the role, and for Staff whether they
   **Can see individual Family pledges**.
3. Choose **Add the user**, or **Save** on Edit user, check the change and
   choose **Apply**. Nothing takes effect until the status says Applied, and
   you then return to Users.

Adding a user with the role Ministry leader doesn't make them lead anything:
ParishSoft says who leads. If their address leads none of this campaign's
Ministries, the dialog says so. If they should see every Ministry's requests,
choose Staff instead. To add leaders, see
[Name many leaders](help:users#many-leaders).

Making someone an Administrator tells every other Administrator. Your own
user, and the only Administrator, must stay an Administrator. To change an
address, delete the user and add the new address. Then, in each
[report email](page:report_emails) that named the old user, choose the new one.

Until you start go-live, adding, changing or deleting a user means that an
earlier [test email](help:pages-and-emails#test) no longer counts for going live.
The dialog says so while one counts. Send a new one last of all, when the users
are complete.

Two Administrators can work here at the same time. If somebody else changed the
same user after you opened the page, a message says so and nothing is changed:
reload the page to see the user as it is now. If the address you are adding
became a user meanwhile, look at that user instead.

## Tell a new user {#tell}

Adding a user sends them no email. Tell them yourself:

- which address you added;
- where to sign in: this portal's address, up to and including `/admin/`. The
  dialog shows it before you choose **Apply**;
- that the address needs a Google Account, in the words under
  [Import Ministry leaders](help:users#import).

Add the main address of their Google Account, not an alias or a group address.
If the portal refuses them, ask which address that page shows. If it is the one
they mean to use, delete the user and add that address.

Before you tell many people, let one person whose address isn't the parish's
own try to sign in. If Google says that only people in your organization have
access, everybody with a private address is stopped there. Ask whoever set up
Google sign-in to make its user type External.

## Delete a user {#delete}

A user's Delete icon asks first. The person can no longer sign in, and their
open sessions end on their next request. You can't delete your own user. A report
email that names the person no longer goes to them, even if you add the address
again: choose the new user there.

If a Ministry leader stops leading, end their role in ParishSoft too.
Otherwise Leaders to add lists them again after you delete them, and
**Import all** makes them a user again.

## Name many leaders {#many-leaders}

The quickest way, without New user:

1. In [Campaign settings](page:campaign_settings), look at the **Ministry leader
   roles**. Each shows how many people have it. If ParishSoft already uses another
   role for your leaders, tick it, save and go to step 4. Don't tick a role that
   ordinary members have.
2. Otherwise, in ParishSoft, give each leader a ticked role on their Ministry, with
   a start date of today or earlier. Check that their Member record has the
   [email address they sign in with](help:users#address).
3. [Refresh from ParishSoft](page:source_refresh) once for each batch, not for each
   leader.
4. On [Ministries](page:ministries), look at Leaders by Ministry. It counts the
   Ministries still without a leader, and marks leaders with
   [no usable email](help:ministries#email).
5. On the Leaders to add tab here, choose **Import all**, then **Apply**. It
   adds up to 100 at once. If a leader has [two addresses](help:users#address),
   tick rows instead.

## Import Ministry leaders {#import}

The Leaders to add tab lists the people who lead one of this campaign's
Ministries in ParishSoft but can't sign in yet.

Tick some and choose **Import selected**, or choose **Import all**. The review
shows them as new Ministry leader users. Anyone who became a user meanwhile is
skipped, and no existing user changes. If somebody else adds one of them before
you apply, nothing is imported: import again. If a leader isn't listed, see
[A leader is missing](help:ministries#missing).

When a refresh brings new leaders, Home says how many can't sign in yet, for 7
days or until you import them. The tab can list more: it keeps everyone you
left out, and has a row for each address.

Importing tells the leaders nothing. Once it is applied, the dialog usually
offers to email them how to sign in, or says why it can't now. **Not now**
skips the email, and **Email them now**, beside the import's status line,
offers it again.

Many leaders' addresses have no Google Account yet. The email tells each
leader, in words you can pass on yourself: "Sign in with the email address
the parish gave access to. It doesn't have to be a Gmail address, but it
needs a Google Account."

If many leaders sign in together on one network, let about 20 start each
minute, and at most about 80 in ten minutes. When the page says sign-in is busy,
wait ten seconds and try again from that page. After too many attempts, that
network has to wait ten minutes, but a phone on mobile data can sign in.

If they still can't sign in, the email tells them to ask whoever manages
access to this portal, so tell them who that is.

## A leader's email address {#address}

The portal matches a leader by email address: the one they sign in with must
be on their own Member record in ParishSoft. A Ministry leader user whose
address isn't there can sign in but finds nothing to review.
[Ministries](page:ministries) shows them as “None in ParishSoft”.

The dots count too, also in a Gmail address, though Google ignores them there.
Use the address exactly as the page that refused the leader shows it.

If a leader signs in to Google with another address, add it to their Member
record after the first one, with a semicolon between them, not a comma. Then
refresh. If the new address isn't a user yet, import it.

If the leader is a head of household, husband or wife, their household's campaign
emails then go there too, with its personal link, so use an address that only
they read.

A leader with two addresses has a row for each. Tick only the one they sign in
with: **Import all** makes a user of both, and offers to email both. The other
row stays listed, which does no harm.

## Email Ministry leaders {#email}

The Email leaders tab sends each chosen Ministry leader user one email: that
they can sign in, with which address, and how many requests are open in each
Ministry they lead. It names no parishioner. Tick leaders, choose **Email
selected**, read the review and choose its Send button. Nothing is ever sent
automatically, on import or on a schedule.

**Select all** ticks only the rows shown. With more than 50 leaders, set
**Rows per page** to 100 first. One review emails up to 100 leaders.

Before the campaign opens, a leader with nothing to review gets the opening
date instead of counts.

In [Testing mode](help:glossary#testing-mode) the counts are of the requests
in the current Testing rehearsal, and every email goes only to the
[Testing recipient](help:glossary#testing-recipient).

**Last emailed** says when a leader was last emailed here and how that email
has ended so far; [Sent mail](page:deliveries) lists these emails too. It
counts only emails sent in the site's current mode: after you go live, a
leader emailed only in Testing reads Never, because that email went to the
Testing recipient.

An email that says Failed is never sent again. To send a new one, tick the
leader and choose **Email selected**.

The line under the table on the Users tab counts the Ministry leaders and
Staff who have never signed in; their **Last successful sign-in** reads Never.

## A user's timeline {#timeline}

Select a user's email address to open their Timeline: their sign-ins and
sign-outs, Admin actions, role changes and every email sent to the address,
newest first; select the When heading to reverse the order. Times are in
your computer's time zone.

Pages they opened are listed only when **Kind** is Pages viewed, so they don't
crowd out the rest. **Kind**, **From** and **Through** narrow the lines; the
summary covers everything.

Admin actions and pages viewed use the System logs' wording, shortened to
what the person did. When an Administrator signs out someone else's session,
it is the Administrator's action; the other person's timeline shows their
session ending. A role change shows when the change that made it was applied.

Sign-ins, actions and emails follow the address, so a user deleted and added
again shows the earlier ones too. An email is listed when it was meant for
this address; a Testing email went to the Testing recipient instead.
[Delivered](help:glossary#delivered) means the mail service accepted it, not
that it reached the inbox.

When the address is on a ParishSoft Family's or Member's contact record, that
Family's Timeline summary is shown below the user's, and its emails,
sign-ins, form steps and submissions are listed with the Family's name. A
Family email that also went to this address is listed once, as the Family's.

On the Users tab, **See sign-in activity in System logs** opens everyone's
sign-in activity in [System logs](page:logs); on a timeline, **See this
user's entries in System logs** opens just this user's. A user with more than
one recorded Google account has one such link per account instead, named
System logs of account 1, 2 and so on.

## Related {#related}

- [How Stewardship works: who uses this portal](help:getting-started#who)
- [Before the campaign: add the people who use the portal](help:before-the-campaign#people)
- [Signed-in sessions](help:signed-in-sessions)
