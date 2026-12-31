---
title: During the campaign
audience: staff
group: phase
summary: Follow responses, do the review work and help Ministry leaders.
pages: []
roles: [administrator, staff]
phase: during
steps:
  opening-day: The last checks, and what to leave alone while the invitation goes out.
  mail: Queue, sent mail, refused addresses and pausing.
  day-before-reminder: What to finish, so that only the right Families get it.
  review: Daily or weekly, for census changes, Ministries, pledges and more.
---

Once the campaign is live, look in a few times a week. For a Family on the
phone, open [Phone calls and paper forms](help:phone-calls-and-paper-forms).

## On the opening day {#opening-day roles=administrator}

The day before:

- Read the invitation once more on [Pages and emails](page:content_catalog), under
  **Emails**.
  [Send yourself a test](help:pages-and-emails#test) of it before you go live:
  after that, a test can be sent only while mail is paused, and you must resume
  mail afterwards.
- Check the times of the invitation and the reminders on
  [Campaign calendar](page:schedule_calendar).
- Check that Staff are on [Users](page:users), and any Ministry leaders too.
- Check that [System health](page:system_health) shows no Warning or Error, and
  that mail isn't [paused](page:delivery_control): a pause holds the invitation
  too.

While the invitation goes out:

- Follow it on [Mail queue](page:mail_queue), which updates by itself and
  estimates when it finishes. A thousand emails can take half an hour or more.
  Reload [Sent mail](page:deliveries) to see its newest emails.
- Don't change settings, users, pages or emails. Each change can refuse
  Families for a moment.
- Don't refresh from ParishSoft unless a change can't wait. It slows the emails
  and the form.
- Ask your IT person not to restart or update anything until the emails are
  sent. An email being sent could end as
  [Not sure it arrived](help:glossary#not-sure).

Later that day, and on the next three days, read the "delivery failed" messages.
The site can't see them, and still shows those emails as Delivered.
[Emails come back](help:when-something-goes-wrong#bounces) says where they arrive
and what to do.

Families' own replies go to the Reply-to address, but look for a few among those
messages too. See
[When a Family writes an email](help:phone-calls-and-paper-forms#email).

If something looks wrong, read
[When something goes wrong](help:when-something-goes-wrong). Print it the day
before. In short:

- No emails go out: [Mail queue](page:mail_queue) says what holds them. A
  sending limit or a mail outage ends by itself, but somebody should look into
  an outage that lasts an hour. A halted mail sender needs a person.
- The form is slow to open: it is usually quicker once the emails are sent.
  Version and services on [System health](page:system_health) shows how long it
  takes, and warns when many Families wait.
- The invitation's text is wrong: [pause mail](page:delivery_control), settle
  any email marked Not sure it arrived, correct the text, wait until the change
  is applied (if it waits, it says why), then resume. If you chose **Stop this send** on
  [Mail queue](page:mail_queue) instead, end with **Send to the rest** there.
  Until then the other Families get nothing.
- Many emails of a send failed before they were sent: once the cause is fixed,
  [try them all again](help:sent-mail#bulk) on Sent mail. If they couldn't
  even be prepared, see [Stop a send](help:mail-queue#stop).
- A Family can't get in: see
  [A Family's code is refused](help:during-the-campaign#code-refused).

Before each reminder, see
[The day before a reminder](help:during-the-campaign#day-before-reminder).

## Watch the mail go out {#mail roles=administrator}

- [Mail queue](page:mail_queue) shows every email waiting to go out.
- [Sent mail](page:deliveries) keeps the record of each one. It also lists
  the addresses that refused mail.
- [Family email history](page:family_email_sends) sums up each send.
- [Pause and resume mail](page:delivery_control) holds campaign email.
  Families can still use the form while it is paused.
- [Family portal availability](page:family_portal) closes the form for a
  while. Closing it doesn't stop email. Check
  [Families on the form now](page:presence) first.

[How campaign mail works](help:how-campaign-mail-works) says what each
email's result means, and why a Family gets no email.

## Follow responses {#responses}

[Response dashboard](page:response_dashboard) shows how many Families have
answered, day by day. [Campaign Family directory](page:family_directory)
lists each Family. Administrators, and Staff designated to see pledges, also
see each Family's [Family code](help:glossary#family-code) there. When a
Family phones, they can choose **Open form** beside its code to fill the form
in for them.

A Family can answer again, also from a second phone or computer. The last
page it submits counts as a whole for its answers: the pledge, the Ministries
and the other choices. A household or Member detail it left alone on that page
keeps its newer value, such as your correction.

Tabs of one browser share one sign-in. Once one tab's Submit is accepted, the
browser is signed out, and what another tab had not sent is not saved; signing
in again shows the stored answers. Opening the form again from the invitation
link or with the Family code in that browser signs out a tab already open.

A Family's name opens its [Timeline](help:timeline): everything about
that Family. [Families and codes](help:families-and-codes) says which Families
the reports count.

To see which Families the next reminder is for, open
[Campaign Family directory](page:family_directory). Set **Response** to Not
submitted and **Campaign mail can reach** to By email, then choose
**Apply filters**. The list also counts some that get no reminder: Families in
the [No-reminders WorkGroup](help:no-reminders-workgroup), and those whose
invitation [hasn't reached them](help:how-campaign-mail-works#none) by then.

## The day before a reminder {#day-before-reminder}

A reminder goes to the Families that haven't answered. Open form and the
mail-merge file need an Administrator, or Staff designated to see pledges.

First an Administrator, a few days earlier if possible:

- On [Sent mail](page:deliveries), set **Delivery** to Needs attention, choose
  **Apply filters**, and settle each invitation or earlier reminder that is Failed
  or [Not sure it arrived](help:glossary#not-sure). Until then the Family may get no
  reminder.
- Leave a Failed one whose page says that the Family has responded. If it says that
  a newer invitation was made, leave it too, and look at the new one instead. If it
  says that the Family can't be emailed now, correct the address, as below, unless
  the Family left the campaign.
- Read the "delivery failed" messages
  ([where they arrive](help:when-something-goes-wrong#bounces)), and
  [report each address](help:sent-mail#bounced) that doesn't exist or is closed. Look
  for Families' own replies there too.
- Look at [Refused addresses](page:delivery_refusals). No reminder goes to an
  address listed there until it is corrected in ParishSoft or, once its mailbox
  works again, cleared. Before you correct one, see
  [whether the Family has its code](help:refused-addresses#correct).

Then, the day before:

1. Enter every [paper form](help:phone-calls-and-paper-forms#paper) you have.
2. In ParishSoft, enter the deaths, departures and new email addresses you know
   of. After a death or separation, check the
   [household's email address](help:phone-calls-and-paper-forms#household).
3. In ParishSoft, add each Family that wants no reminders to the WorkGroup that
   [stops them](help:no-reminders-workgroup). An Administrator can tell you its name.
4. Ask an Administrator to choose **Refresh now** on
   [Refresh from ParishSoft](page:source_refresh), and wait until it has finished.
   The lists below, and the reminder, then follow what you changed.
5. Post a letter to each Family that still
   [needs a first one](help:family-directory#letters), such as a new Family. If your
   parish also sends reminders by post, write to every Family that gets no email. To
   list them, open
   [Campaign Family directory](page:family_directory), set **Response** to Not
   submitted, tick **Include mailing columns** and choose **Apply filters**.
6. Phone those that mail can't reach either. On the same page, set **Response** to Not
   submitted, leave **Include mailing columns** unticked, set **Campaign mail can
   reach** to Neither email nor postal mail, and choose **Apply filters**.

Leave out the Families in the No-reminders WorkGroup, in the letters too: the lists
still show them, and only their Timeline says "Reminders skipped".

If anything changes in ParishSoft after that, an Administrator refreshes again,
early enough to finish before the reminder.

## Two records for one household {#two-records}

ParishSoft may hold a duplicate: two Family records for one household. Each
has its own Family code, link, answers and emails. Answers don't move when
you merge the records.

Merge them before the campaign opens if you can. Otherwise wait until it ends
and every answer of both is decided and entered. If your Ministry memberships
end each year, also renew both records' memberships before you merge. Meanwhile,
you can add one of them to the WorkGroup that stops the reminders, as under
[The day before a reminder](help:during-the-campaign#day-before-reminder).

If you must merge them during the campaign:

1. Write down both [DUIDs](help:glossary#duid). Afterwards, lists may show the
   old record without its name.
2. Look at each record's [Timeline](help:timeline) to see whether it submitted.
   Keep the one that did, or the one with the later answer if both did.
3. Decide the Census changes and Ministry requests of the record you will
   drop, and enter the accepted ones in ParishSoft. After the merge, nobody
   can decide its [Ministry requests](help:ministry-requests#gone).
4. Merge them in ParishSoft. The Members move to the record you keep.

After the next refresh, the old record's code and link no longer work. Then,
or if the records are already merged:

- If the record you kept hasn't answered, it can get a reminder, even if the
  old one had answered. Fill in the form for it with
  [Open form](help:family-directory#open-form). The household usually gets a
  receipt by email, so tell it first.
- If the record you kept had answered, it gets no reminder, but its answer
  leaves out the Members who came over. Ask the household about them, and fill
  in the form again.
- If both records have a pledge, only one belongs in ParishSoft. If the old one
  is already there, correct it to match the new one; don't add a second.
- If both have one, also take the old pledge out of the totals. On
  [Pledges](page:pledges_to_enter), look at every stage for the old record's
  DUID. [Undo](help:pledges#undo) any decision until it is at To review. Then
  **Edit** it to $0 and choose **Entered**; type nothing. Don't
  choose Ignore, which keeps its money in the totals.
- If your Ministry memberships end each year, the Members who came over may
  still have some to renew. Unless the record you kept has answered for them
  since, they aren't at To renew:
  [find them under the old record](help:memberships-to-renew#moved).

Open form and Pledges need an Administrator, or Staff designated to see
pledges.

## Do the review work {#review}

Decide what Families sent, daily or weekly. Start with
[Review work overview](help:review-work). You can
[review one at a time](page:review_wizard), or work through each list:

- [Census changes](page:census_changes): changes to a Family's details.
- [Ministry requests](page:ministry_report): asking to join or leave a
  Ministry. See [Ministry requests](help:ministry-requests).
- [Pledges](page:pledges_to_enter): accept each pledge, then type it into
  ParishSoft.
- [Additional information](page:information_queue): what Families
  asked to know more about.
- [Limitations](page:limitations_report): Members who cannot take part, and
  Families who cannot come to Mass.

If the form asks questions of your parish's own, look at
[Answers to your questions](page:question_answers) too: none of these lists has those
answers.

## Help Ministry leaders {#leaders}

If your parish names no Ministry leaders in ParishSoft, skip this: Staff or an
Administrator decides every request.

Ministry leaders decide the requests for their own Ministries. Staff can
decide any of them. Leaders can read
[For Ministry leaders](help:for-ministry-leaders).

The portal emails nobody when a request arrives. About a week after the
campaign opens, an Administrator can email the leaders again from
[Users](page:users), with how many requests wait for each.

Nobody is told when a leader does nothing. Each week, open **By Ministry** on
[Ministry requests](page:ministry_report):

- Its [Leaders column](help:ministry-requests#leaders) shows which Ministries
  have no leader signing in. Staff or an Administrator decides their requests.
- To review counts each Ministry's requests that still wait. Choose the count
  to list them: Submitted says when each came in. If some have waited more than
  a week, phone the leader, or decide them yourself.

## Send report emails to Staff {#reports}

[Report emails](page:report_emails) lists the emails about the campaign that
go to Staff and others, and a copy of each one sent. Administrators can change
them.

## When something looks wrong {#wrong}

[Data to fix in ParishSoft](page:parishsoft_fixes) lists problems that are
corrected in ParishSoft. Once corrected, wrong data leaves the list after the
next ParishSoft refresh. A census change leaves once it is decided, and a
roster change once it is marked Entered by hand. An Administrator can also
clear a refused email address, once someone has checked that it works again.

An Administrator finds what to do when mail stops, the form is slow or the
portal doesn't open in
[When something goes wrong](help:when-something-goes-wrong).

> **Ask IT:** For anything else, ask your IT person. They can look at
> [System health](page:system_health), [Updates](page:updates),
> [Background work](page:background) and [System logs](page:logs), and manage
> [Automation access](page:automation_access).

## Common problems {#problems}

### A Family says it got no email {#no-email}

On [Campaign Family directory](page:family_directory), find the Family:
[how mail reaches it](help:family-directory#reach) says whether it gets
email, a letter or neither.
[Why a Family gets no email](help:how-campaign-mail-works#none) lists the
other reasons, such as an address the mail service refused.

If the email was sent, ask the Family which address it uses, and compare it with
**Contact details** on [Campaign Family directory](page:family_directory). If the
address isn't the Family's,
[somebody else may have the email](help:phone-calls-and-paper-forms#getting-in).

If the address is right, ask the Family to look in its spam folder. If several
Families find it there, tell your IT person: a setting of the parish's domain may
be missing.

### A Family answered, and still got a reminder {#answered}

The reminder may have been on its way when the Family submitted: its
[Timeline](help:timeline) shows both times. If not, find the household on
[Campaign Family directory](page:family_directory), by name and by address. It
may have [a second record](help:during-the-campaign#two-records), which hasn't
answered. You can add that one to the WorkGroup that stops the reminders, as under
[The day before a reminder](help:during-the-campaign#day-before-reminder).

If there is only one record and it hasn't submitted, the Family didn't finish
the form: it needs to choose Submit.

### A Family opted out of parish email but got one {#opted-out}

The opt-out in ParishSoft is for regular parish emails, such as the bulletin.
The campaign's invitation and reminders still go to the Family. You can
add it to the WorkGroup that stops the reminders, as under
[The day before a reminder](help:during-the-campaign#day-before-reminder).

### A Family can't open the form {#cant-open}

A Member's ParishSoft data may hold a value the form can't accept, such as a
name that is too long. Correct it in ParishSoft; the Family can open the form
after the next refresh. If you are Staff, ask an Administrator which Member and
field to correct.

> **Ask IT:** [Families the form cannot open](help:families-the-form-cannot-open)
> names each Family and the field to correct.

### A Family's code is refused {#code-refused}

Ask the Family to check the code and type it again, or to open the personal
link in its campaign email, which needs no code.

If it has no email, or the link is refused too, find the Family in the
[Campaign Family directory](page:family_directory). It shows the Family's code,
and **Open form** fills the form in for them. If you don't see codes there, ask
an Administrator.

If the page says "Family codes are paused for now", see
[When Family codes are paused](help:families-and-codes#paused).

### A review list counts more than a report {#counts}

The list keeps the Families no longer in this campaign, whose answers still
need a decision. See
[Why does a review list count more than a report?](help:questions#counts)

### A download opens a page instead of a file {#export-page}

Every export button downloads its file on the page it is on. Only an old
export's address, opened directly, shows a page that downloads it instead.
For a current file, choose the export button on its page again. If you are
Staff and need the old file, ask an Administrator.

> **Ask IT:** The [Export status page](help:report-export#download) says how
> long the file can be downloaded.

### A Timeline shows a sign-in the Family didn't make {#scanner}

A mail scanner may have checked the Family's link. See
[the question about it](help:questions#scanner).
