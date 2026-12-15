---
title: Census changes
audience: staff
summary: Decide the changes Families made to their details, and bring ParishSoft up to date.
pages: [census_changes]
roles: [administrator, staff]
phase: during
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/census-worklist-add.html
  - src/parishkit/stewardship/accounts/templates/stewardship/census-worklist-export.html
  - src/parishkit/stewardship/accounts/templates/stewardship/census-worklist-filters.html
  - src/parishkit/stewardship/accounts/templates/stewardship/census-worklist-member.html
  - src/parishkit/stewardship/accounts/templates/stewardship/census-worklist-member-correct.html
  - src/parishkit/stewardship/accounts/templates/stewardship/census-worklist-value.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/census-address-editor.html
---

Each row is one detail a Family changed, with its
[stage](help:glossary#stage). Deciding a change doesn't send it to ParishSoft.

## Decide a change {#decide}

1. Leave **Stage** on **To review and Conflict**.
2. Compare the [Baseline](help:glossary#baseline) with the Family's answer.
   A home address's Baseline is ParishSoft's primary address, with no country.
   For a few Families the primary address is really their mailing address, so
   check which one you are changing. A mailing address's Baseline is always
   blank.
3. Choose an icon in the row: **Accept** it, **Edit** it to accept another
   value, or **Ignore** it.

A blank Family's answer means the Family removed the value. Accept it, then
remove the value in ParishSoft. To keep the value, choose **Ignore**.

Moved, Deceased, the email opt-out and a New Member can't be edited. Accept
or ignore them. [Using the review lists](help:review-lists) has notes,
undoing and deciding several.

## When ParishSoft changed too {#conflict}

A **Conflict** means ParishSoft changed after the Family answered. Compare
**ParishSoft now** with the Family's answer, then decide. To keep what
ParishSoft has, choose **Ignore**.

While ParishSoft's value isn't known, **Accept** and **Edit** wait for a
[ParishSoft refresh](help:glossary#parishsoft-refresh).

## Enter changes by hand {#enter}

1. Set **Stage** to **To enter by hand**, and choose **Apply filters**.
2. Type the value into ParishSoft. If the Family removed it, remove it there.
3. Choose **Entered by hand** on its row.

If a row says “ParishSoft already holds this value”, there is nothing to type.
Just mark it.

For a Member who died, mark both Deceased and Death date. They are entered
together. For a New Member, you can add the ParishSoft Member DUID as you
mark it.

## When ParishSoft doesn't match {#mismatch}

A refresh looks for what you entered.

- **Entered incorrectly**: correct ParishSoft, then choose **Entered by hand**
  again.
- **Not seen in ParishSoft**: check that it was typed for the right Family or
  Member. A home address also stays here when ParishSoft's primary address is
  the mailing one.

## Changes sent automatically {#automatic}

Some accepted changes wait at **Ready to update** instead. These are Members'
names, birth dates, language, email and phones. Prefixes, suffixes and answers
that remove a value are still entered by hand.

To list only these, set **How it reaches ParishSoft** to Automatic only, and
choose **Apply filters**.

Don't type them into ParishSoft. Administrators send them.

## Send them to ParishSoft {#update roles=administrator}

1. Choose **Update ParishSoft** above the list on
   [Census changes](page:census_changes).
2. On [Update ParishSoft](page:update_parishsoft), which opens, choose
   **Check ParishSoft**. Checking changes nothing.
3. Review [what the check found](help:update-parishsoft#check). Within an
   hour, choose the update button and confirm. Only then is anything sent.

> **Ask IT:** If **Update ParishSoft** is greyed out, ask your IT person to
> switch updating on.

## Add a change {#add}

Use **Add** for a change no Family sent, such as one made by phone.

1. Choose **Add**, above the table.
2. Choose what changed, and enter the Family's [DUID](help:glossary#duid).
   For a Member's detail, enter the Member's too.
3. Enter the new value, and choose **Add**.

It starts accepted, and the Family must have responded. To take it back,
choose **Withdraw** on its row.

[Stages, in short](help:review-work#stages) explains the stages.

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode) and the
campaign has a Testing rehearsal, the list shows that rehearsal's changes,
and a notice above the table says so. Decide them as you would live ones, to
practise.

**Update ParishSoft** checks ParishSoft and shows what it would update, but
nothing is written there. Going live deletes the Testing changes and every
decision made on them.

You can export them: the file's name and the file say Testing.
