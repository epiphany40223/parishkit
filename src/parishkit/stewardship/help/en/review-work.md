---
title: Review work overview
audience: staff
group: intro
summary: How each answer goes from the Family's form to ParishSoft.
pages: []
roles: [administrator, staff]
phase: any
---

Families' answers wait in five lists until someone decides them. Deciding
does not change ParishSoft. While the site is in
[Testing mode](help:glossary#testing-mode), the lists show Testing answers,
which you can decide to practise.

## The five lists {#lists}

- [Census changes](help:census-changes): changes to a Family's details.
- [Ministry requests](help:ministry-requests): asking to join or leave a
  Ministry.
- [Pledges](help:pledges): what each Family will give.
- [Additional information](help:additional-information): what Families wrote
  to ask for more information.
- [Limitations](help:limitations): Members and Families who cannot take part.

A list greyed out in the menu says why, such as a part of the form this
campaign leaves out.

If the form asks questions of your parish's own, read what Families answered on
[Answers to your questions](help:answers-to-your-questions). Those answers need no
decision, so none of the five lists has them.

## The steps {#steps}

```flow From the Family's form to ParishSoft
Submitted: the Family sends its form. What needs a decision waits at To review.
Decided: you accept the answer, and may edit some first. One you ignore stops here.
Put into ParishSoft: the stage it now shows says how.
- To enter by hand: type it into ParishSoft, then choose **Entered** on its row.
- Ready to update: an Administrator [sends it](help:census-changes#automatic). Don't type it in.
Confirmed: the next [ParishSoft refresh](help:glossary#parishsoft-refresh) finds it there.
```

**Entered by hand** is on [Pledges](page:pledges_to_enter), Census changes and
Ministry requests. On [Additional information](page:information_queue) and
Limitations, follow up what you accepted, then choose **Handled**.

A refresh can't check a mailing address or
[a census change the parish added](help:census-changes#check-added). These stay
at Entered by hand, so check them yourself. It can check a New Member and
[their Ministry requests](help:ministry-requests#enter) once you give the
person's ParishSoft Member DUID.

You can [review one at a time](help:review-one-at-a-time) or
[use the review lists](help:review-lists).

## What the Family sees {#family}

On a later visit to its form, a Family sees the values you accepted, edited
or added. For a change you ignored, it sees ParishSoft's value where the form
can show it, and otherwise its own answer.

Edit a Family's answer only to make a correction the Family asked for, to
make it consistent, or to take out a pledge that is a duplicate or that another
household sent by mistake. For example, write “St.” for “Street”.

## Families no longer in the campaign {#left}

Their answers stay in the lists, because they still need a decision. Where a
list names the Family, the name is marked
[No longer in this campaign](help:glossary#left-campaign). So a list can count
more than a report does, since a report page, at first, counts only the
Families in this campaign today.

## Stages, in short {#stages}

A [stage](help:glossary#stage) says where an item is. Each list has only the
stages it needs. [Census changes](page:census_changes) uses the most.

- **To review**: nobody has decided it yet.
- **Conflict**: ParishSoft changed after the Family answered.
- **To enter by hand**: accepted; type it into ParishSoft.
- **Entered by hand**: marked as typed into ParishSoft.
- **Entered incorrectly**: a refresh found something else in ParishSoft.
- **Not seen in ParishSoft**: marked entered, but several refreshes have not
  found it.
- **Ready to update**: accepted; an Administrator sends it to ParishSoft.
- **Updating**: on its way to ParishSoft now.
- **Updated in ParishSoft**: sent to ParishSoft, or already there when checked.
- **To handle**: accepted; someone will follow it up, as on
  [Additional information](page:information_queue).
- **Handled**: followed up.
- **Confirmed**: a refresh shows it in ParishSoft. For a pledge, it checks only
  the amount.
- **Ignored**: declined; nothing will be done.
- **History**: replaced or withdrawn; nothing to do.

## If something looks out of date {#out-of-date}

> **Ask IT:** If names or values look out of date, ask for a check of the
> ParishSoft connection. Your IT person can follow
> [Connect ParishSoft](help:connect-parishsoft#check).
