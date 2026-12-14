---
title: Campaign Family directory
audience: staff
summary: Look up Family codes, see how campaign mail reaches each Family, and prepare postal mail.
pages: [family_directory]
roles: [administrator, staff]
phase: during
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/open-form-handoff.html
  - src/parishkit/stewardship/accounts/templates/stewardship/open-form-refused.html
---

Each row is a Family, with its [Family code](help:glossary#family-code). The
list starts with the Families in this campaign now. Share a code only with its
own Family. Choose a Family's name to open its [Timeline](help:timeline).

Codes, Open form and the downloads appear only for Administrators and for
Staff an Administrator has designated to see individual Family pledges.

## Find a Family {#find}

Type a name, DUID, envelope number or address in the search, or the whole code
in **Exact Family code**. Then choose **Apply filters**.

## Fill in the form for a Family {#open-form}

When a Family phones, choose **Open form** beside its code. The form opens in
a new tab, signed in as that Family, in place of any other Family's form open
in this browser. Your own sign-in is unaffected.

What you submit is marked as entered by Staff, and a notice at the top of the
form says so. After the campaign closes it still works, and the answer is
marked Late.

If you choose "Cancel and sign out" in the form, that tab comes back to
this page. After you submit, the thank-you page has a "Return to the Admin
portal" button.

After go-live, **Open form** is greyed until the campaign starts, and a line
above the table gives the start date.

In [Testing mode](help:glossary#testing-mode), codes and **Open form** already
work, before the campaign starts too, and go-live doesn't change the codes. But
going live deletes the answers given in Testing. So don't give a code to a
Family before go-live.

A new Testing campaign needs a few minutes before its codes work. Until then
the page says its Testing rehearsal has not started yet, and **Open form** is
greyed with the reason. Reload the page a few minutes later.

While go-live runs, the codes don't work and **Open form** is greyed with "Not
available for this campaign now." Reloading doesn't change that: it lasts
until an Administrator confirms Production, or stops or cancels go-live.

## See how mail reaches a Family {#reach}

**Campaign mail can reach** says whether a Family gets campaign email, postal
mail, or neither. A Family gets email when an active Family head has a valid
address that has never been permanently refused.

## Prepare postal mail {#postal}

Tick **Include mailing columns** and choose **Apply filters**. The list keeps
only the Families that get their invitation by post, with each one's addressee
and mailing address. The export is then a mail-merge file.

## List the Families behind a count {#response}

**Response** lists the Families behind a count on [Response
dashboard](page:response_dashboard), such as those that submitted. Every list
but Not submitted and No invitation delivered includes Families that left the
campaign, marked as such. So a list matches the dashboard's count when the
dashboard counts Including Families that left.

No invitation delivered is about email, not the postal list.

Tick **Include response columns** to add the dates that matter for the choice.

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode) and the
campaign has a Testing rehearsal, **Response** and the response columns use
only the rehearsal's answers, for everyone who opens this page.

## Fix ParishSoft data {#check}

**ParishSoft data to check** finds Families with a blank mailing name or
envelope number 0. Correct them in ParishSoft.

## Download the list {#export}

Choose an export button below the table. The file holds every matching Family,
but never the private part of a Family's email link. The file downloads on
this page, and a line under the buttons explains a delay or a refusal.
