---
title: Campaign Family directory
audience: staff
group: page
summary: Look up Family codes, see how campaign mail reaches each Family, and prepare postal mail.
pages: [family_directory]
roles: [administrator, staff]
phase: during
covers:
  - src/parishkit/stewardship/accounts/family_link_email_views.py
  - src/parishkit/stewardship/accounts/templates/stewardship/family-link-email-review.html
  - src/parishkit/stewardship/accounts/templates/stewardship/open-form-handoff.html
  - src/parishkit/stewardship/accounts/templates/stewardship/open-form-refused.html
---

Each row is a Family, with its [Family code](help:glossary#family-code). The
list starts with the Families in this campaign now. Protect this page, and
share a code only with its own Family. Choose a Family's name to open its
[Timeline](help:timeline).

The street under the name tells two Families of one name apart. Family DUID has
a column of its own, to sort or copy.

[Phone calls and paper forms](help:phone-calls-and-paper-forms) says what to do when a
Family phones, or sends its answers on paper.

Codes, Open form and the downloads appear only for Administrators and for
Staff an Administrator has designated to see individual Family pledges. The
page never shows the private part of a Family's email link
([codes and links](help:families-and-codes#codes)).

## Find a Family {#find}

Type what the caller says in the search: a name, street, phone number, a Family
head's email address, DUID or envelope number. Or type the whole code in **Exact
Family code**. Then choose **Apply filters**. Find a Family in the menu
searches the same way.

- The order of the words doesn't matter, nor do accents, apostrophes and full
  stops. Each word must be found, so fewer words find more.
- Any active Member's name counts: first, middle, last and maiden name, nickname
  and suffix. The list doesn't say which name matched, so a Family can appear for
  a child's name or a maiden name.
- "Delacruz" finds de la Cruz. Words such as "family", "The" and "Mrs." may stay.
- Short and long street words are the same, such as St and Street.
- Type a whole phone number, or at least its last seven digits.
- The spelling must be right. If nothing is found, try only the surname or the
  street.

A Family that isn't found may not be in this campaign. To see it, look in
ParishSoft. If the Family has left but answered before, set **Response** to
Submitted and search again, by its DUID if ParishSoft no longer has it.

## Fill in the form for a Family {#open-form}

When a Family phones, choose **Open form** beside its code. The form opens in
a new tab, signed in as that Family, in place of any other Family's form open
in this browser. If a form you opened this way has answers you haven't
submitted, you are asked first.

Your own sign-in is unaffected, so never hand over the device:
see [When a parishioner uses it](help:phone-calls-and-paper-forms#shared-device).

What you submit is marked as entered by Staff. A notice at the top of the
form says so, names the Family, and says when it last submitted, if it has. In
Production it still works after the campaign closes, when
Families can no longer sign in, and the answer is also marked Late.

If you choose "Cancel and sign out" in the form, that tab comes back to
this page. After you submit, choose "Return to Campaign Family directory"
for the next Family, or "Return to the Admin portal" for the start page.

If the new tab says "Sign-in temporarily unavailable", too many wrong codes
may have come from your network: see
[When Family codes are paused](help:families-and-codes#paused).

After go-live, **Open form** is greyed until the campaign starts, and a line
above the table gives the start date.

In [Testing mode](help:glossary#testing-mode), codes and **Open form** already
work for the current draft campaign until its end date, before the campaign
starts too, and go-live doesn't change the codes. But
going live deletes the answers given in Testing. So don't give a code to a
Family before go-live.

A new Testing campaign needs a few minutes before its codes work. Until then
the page says its Testing rehearsal has not started yet, and **Open form** is
greyed with the reason. Reload the page a few minutes later.

While go-live runs, the codes don't work and **Open form** is greyed with "Not
available for this campaign now." Reloading doesn't change that: it lasts
until an Administrator confirms Production, or stops or cancels go-live.

## Send a Family's invitation as a test {#link-email}

While the campaign is a draft in [Testing mode](help:glossary#testing-mode),
an Administrator can open a Family's **Contact details** and choose **Send to
the Testing recipient**. The dialog names the address the email goes to:
always the [Testing recipient](help:glossary#testing-recipient), never the
Family. Choose **Send 1 test email**, then open the link in that inbox to
fill in the form as the Family.

The email's subject starts with [TEST]. If it doesn't arrive, look for it on
[Sent mail](help:sent-mail#find).

It is the Family's real invitation, as
[Try this email as real Families](help:pages-and-emails#chosen) sends it, and
up to ten such tests can be on their way at once. The Family code and link
keep working after go-live, so delete the email when you're done. While the
button is greyed, the line under it says why.

Once delivered, it counts as the [test that going live
needs](help:pages-and-emails#test), until the next change to people or settings.

## See how mail reaches a Family {#reach}

**Campaign mail can reach** says whether a Family gets campaign email, postal
mail, or neither. [How mail reaches a Family](help:families-and-codes#reach)
says which Families get each.

## Prepare postal mail {#postal}

A Family without a working email address gets its code in a letter that you write.
Print the letters at any time, in Testing too: going live doesn't change the codes.
But post them only after an Administrator has confirmed Production: what a Family
enters before that is deleted. Only while going live is under way are downloads
locked.

Tick **Include mailing columns** and choose **Apply filters**. The list keeps
only these Families, each with its addressee and mailing address, and the export is
a mail-merge file.

Choose XLSX for the mail merge: when Excel opens a CSV, it drops the zeros at the
start of a ZIP code. While the box is ticked, **Campaign mail can reach** is set to
By postal mail only.

ParishSoft gives this site only the Home address. Before you send letters, look
in ParishSoft for Families with a separate mailing address, and use that one. A
Family without a usable Home address isn't on the postal list.

Before you print, correct these in the file:

- **"Family" alone as the Addressee:** ParishSoft has no name for that Family. Add it
  there too.
- **A surname alone as the Addressee:** ParishSoft has no active head for that Family,
  or no first name. Write "The Sample Family", and correct ParishSoft.
- **An empty ZIP:** look it up, and correct ParishSoft too.
- **Two rows with the same Addressee and address:** they can be a father and son, each
  with a code of his own. The file leaves out ParishSoft's suffix, so add Sr. or Jr.
- **An address abroad:** add the country, which the file doesn't have.

## Write and post the letters {#letters}

1. Use your word processor's own mail merge. The file holds every Family's code: give
   it to no web service or add-on that your parish hasn't approved.
2. Put in the letter: the Family's code, this portal's address without `/admin/` and
   what follows it, the campaign's first and last day, and the office's phone number.
   Say there that a code has no numbers and never the letters I, L or O.
3. Before you print them all, open that address on a phone that isn't signed in here.
   You should see the box for the code or, before the first day, when the form opens.
4. Post them once Production is confirmed, to arrive by the first day. If you printed
   them earlier, download the file again first: take out the Families that are no
   longer in it, and correct changed addresses.
5. Keep the file in a safe place: this site doesn't record who got a letter.

After the campaign starts, new Families need a first letter, and those whose email was
refused, or came back and was reported. Download the file again, with **Response** set
to Not submitted, and compare its ParishSoft DUID column with the file you kept. Write
to each Family that is only in the new file, and add it to yours.

For a reminder by post, to Families that had a letter and haven't submitted, see
[The day before a reminder](help:during-the-campaign#day-before-reminder). See also
[A letter came back](help:phone-calls-and-paper-forms#getting-in).

## List the Families behind a count {#response}

**Response** lists the Families behind a count on [Response
dashboard](page:response_dashboard), such as those that submitted. It counts
from the same records as the dashboard, at the moment the line above the table
gives as Counted at.

Every list but Any, Not submitted and No invitation delivered includes the
[Families that left](help:families-and-codes#left) the campaign, marked as
such. So a list matches the dashboard's count when the dashboard's
**[Families counted](help:glossary#families-counted)** is Including Families
that left.

Not submitted lists every Family in this campaign that hasn't submitted,
including those with no Family code. For the Families with a code, it splits
with no overlap into Started, not submitted; Invited, never opened; and No
invitation delivered.

No invitation delivered is a response status, not the postal list: Families
with a code to whom no invitation email was delivered and who never opened
the form. For the postal list, tick **Include mailing columns**.

Tick **Include response columns** to add the dates that matter for the
choice, such as Invitation delivered and Link followed (a first sign-in, by
link or by Family code), or First submitted and Submissions, to the table
and the export. It doesn't change which Families are listed.

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode) and the
campaign has a Testing rehearsal, **Response** and the response columns use
only the rehearsal's answers, test emails and form visits, for everyone who
opens this page.

A page and its export use one mode, never both. So the Responded column,
which shows live responses, is left out then.

## Fix ParishSoft data {#check}

**ParishSoft data to check** finds Families with a blank mailing name or
envelope number 0. Correct them in ParishSoft.

## Download the list {#export}

Choose an export button below the table. The file holds every matching Family,
but never the private part of a Family's email link. The file downloads on
this page, and a line under the buttons explains a delay or a refusal.

In Production the file has the column Entered by Staff: Yes or No for a Family
that answered, blank for the others. The mail-merge file doesn't have it.

The file leaves out the columns Campaign email deliverable and Responded. To get
only the Families you need, set **Campaign mail can reach** or **Response** and
choose **Apply filters** before you download.

## Related {#related}

- [During the campaign: follow responses](help:during-the-campaign#responses)
- [Families and codes](help:families-and-codes)
- [Questions](help:questions)
