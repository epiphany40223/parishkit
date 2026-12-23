---
title: Update ParishSoft
audience: staff
group: page
summary: Check, then send to ParishSoft, the accepted changes waiting at Ready to update.
pages: [update_parishsoft]
roles: [administrator]
phase: during
---

This page sends [Ready to update](help:review-work#stages) changes to
ParishSoft: Members' names, birth dates, language, email and phones. Every
other census change, such as gender or a Family's address, is typed in by
hand from [Census changes](page:census_changes), and so are Ministry roster
changes. An update never removes a value, never changes a Family's code or
link, and never sends mail.

While updating is switched off for your site, this page sends nothing. The
names, birth dates, language, email and phones are then
[entered by hand](help:census-changes#enter) too.

The page shows the newest check, whoever made it, with times in your
computer's time zone. Values are shown in full, as on Census changes, and
opening this page is recorded.

## Check first {#check}

Choose **Check ParishSoft**. It reads each Member with a change from
ParishSoft again, and changes nothing in ParishSoft. Its progress shows below the button,
then what it found. If the button is greyed out, the line under it says why.

The **Outcome** column says what an update would do:

- **Will be written**: ParishSoft still has the value the change was
  compared with.
- **ParishSoft already holds it**: nothing is sent. The change is marked
  Updated in ParishSoft, and the next
  [refresh](help:glossary#parishsoft-refresh) confirms it.
- **Conflict**: ParishSoft changed after the Family answered. Decide it again
  on Census changes.
- **Cannot check**: ParishSoft couldn't be read. Check again later.
- **Held back**: this Member has a Conflict or Cannot check. A Member's
  changes are sent together or not at all.

## Send the changes {#send}

1. Within an hour of the check, choose the update button, such as “Update 12
   changes”.
2. Choose **Apply**. Only then is anything sent.

The update keeps going if you leave the page. Then **Outcome** says what
happened:

- **Updated in ParishSoft**: sent. It says **Confirmed** once a refresh
  shows it.
- **Not written: changed since the check**: nothing was sent. The next check
  tries it again.
- **Failed**: the update didn't complete, with the reason. Check ParishSoft
  again to retry it.

After an update that sent something, ParishSoft is refreshed, so Census
changes shows the new values.

In [Testing mode](help:glossary#testing-mode), nothing is written or marked,
and there is no update button.

## If an update stops {#run-again}

Its unfinished rows say **Not finished**. Choose **Run again**, in the update
button's place, then **Apply**. It never sends a change twice.

> **Ask IT:** If this page says updating is switched off and you want to use it,
> ask your IT person to switch it on.

## Related {#related}

- [During the campaign: do the review work](help:during-the-campaign#review)
- [Review work overview: the steps](help:review-work#steps)
