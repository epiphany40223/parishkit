---
title: Census changes
audience: staff
group: page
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

The list includes Families
[no longer in this campaign](help:glossary#left-campaign): their changes
still need a decision. So it can
[count more than a report](help:questions#counts). Opening this page and each
download are [recorded](help:questions#recorded).

A PDF holds up to 1,000 changes. If the list has more, choose XLSX or CSV, or
narrow the filters. Above 1,000 changes, Rows per page doesn't offer All, and a
list that showed All goes back to its first 250 rows.

## Decide a change {#decide}

1. Leave **Stage** on **To review and Conflict**.
2. Compare the [Baseline](help:glossary#baseline) with the Family's answer.
   The Baseline is blank where ParishSoft's value can't be read, as for every
   mailing address. A home address's Baseline is ParishSoft's Home address,
   with no country. It's a mailing address only where one was typed as the
   Home address in ParishSoft.
3. Choose a button in the row: **Accept** it, **Edit** it to accept another
   value, or **Ignore** it.

Edit keeps the Family's answer as they gave it, and shows yours beside it as
the Reviewer's value. If you would type a value another way, such as Mary for
mary or Jr. for Jr, **Edit** it here first.

Undoing an Edit keeps the Reviewer's value on the row, and **Accept** accepts that
value again. To accept the Family's answer, choose **Edit** and enter it.

Edit can't take a blank or Unknown answer. So where the Family's answer is one,
undoing the Edit removes the Reviewer's value, and **Accept** accepts the Family's
answer. The [Timeline](help:timeline#lines) still has the removed value.

A blank Family's answer means the Family removed the value. Accept it, then
remove the value in ParishSoft. To keep the value, choose **Ignore**. If the row
still has a Reviewer's value, Accept accepts that: undo it, and choose **Accept**
again.

The email opt-out is about regular parish emails, such as the bulletin.
Campaign emails still go to a Family that has opted out. Its Baseline is the
Family's no-mail setting in ParishSoft.

Moved, Deceased, the email opt-out and a New Member can't be edited. Accept
or ignore them. [Using the review lists](help:review-lists) has notes,
undoing and deciding several, and [what a row shows](help:review-lists#row).

Ignoring a New Member sets the person's Ministry requests aside too. Nobody can
accept them, and they leave the lists and counts. Undo the Ignore, and they come
back as they were. A request already marked Entered by hand stays.

## When ParishSoft changed too {#conflict}

A **Conflict** means ParishSoft changed after the Family answered. Compare
**ParishSoft now** with the Family's answer, then decide. To keep what
ParishSoft has, choose **Ignore**.

While updating is on, if you accept or edit a
[change sent automatically](help:census-changes#automatic), the update writes
it only while ParishSoft still holds the value you saw.

While ParishSoft's value isn't known, **Accept** and **Edit** wait for a
[ParishSoft refresh](help:glossary#parishsoft-refresh).

## Enter changes by hand {#enter}

1. Set **Stage** to **To enter by hand**, and choose **Apply filters**.
2. Type the Reviewer's value into ParishSoft, or the Family's answer where there
   is none, exactly as the row shows it, capitals and periods too. If it should
   be written another way, such as Mary for mary, don't type it yet: choose the
   row's filled **Accept**, which sends it back to review, and **Edit** it there.

   If the Family removed the value, or answered Unknown for a birth date, remove
   it there: a downloaded list says “remove it in ParishSoft”.

   Put a semicolon between several email addresses. In a home address, an
   apartment after a comma, such as Apt 4, goes in the second address line.

   Only a home address may be written another way, such as “St.” for “Street” or
   “#4” for “Apt 4”, unless that spelling is all the Family changed.

   If the old and the new email address look the same, one may hold a character
   that nobody sees. Clear the box in ParishSoft and type the address; don't
   paste it.
3. Choose **Entered** on its row.

If a row says “ParishSoft already holds this value”, there is nothing to type.
Just mark it.

A row marked “Not in ParishSoft” doesn't say what ParishSoft holds. If two records
were merged, or the Member moved to another Family, check the record that is there
now before you mark the row.

For a Member who died, mark both Deceased and Death date. They are entered
together.

For a Member who moved out (“No longer in this household”), make the Member
inactive, or move them to
[their own Family](help:phone-calls-and-paper-forms#household) if they still
belong to this parish. With any other status, or with only a new address,
ParishSoft still counts them in this Family.

The form doesn't ask how a New Member is related to the household. If it isn't
clear, ask the Family. Enter a spouse as Head, Husband or Wife in ParishSoft:
campaign email goes only to those Members.

Choose **Entered** for a New Member as soon as you have typed the person
into ParishSoft. Until you do, the Family's form can show the person twice after
a ParishSoft refresh. If the Family then removes the one it added, that person's
Ministry requests at To review and To enter by hand are withdrawn.

For a New Member, type the ParishSoft Member DUID as you mark it, or add it
later on the same row. A refresh can check the person only if you do, so mark New
Members one by one: several marked together get no DUID. A refresh finds
[their Ministry requests](help:ministry-requests#enter) by the same DUID.

Check a New Member's name, birth date and contact details as you type them.
Confirmed says only that the Member with this DUID is in the Family: a refresh
doesn't compare the details.

If you correct a DUID, look at the person's Confirmed Ministry requests too: a
refresh doesn't check those again. Undo a wrong one.

## When ParishSoft doesn't match {#mismatch}

If ParishSoft now shows a comma between two email addresses, put a semicolon
there in ParishSoft. With the comma, neither address gets campaign email. A row
at Confirmed or Updated in ParishSoft can have this fault too, but shows
ParishSoft now only in a downloaded list.

A refresh looks for what you entered, but it doesn't check a
[change the parish added](help:census-changes#check-added). ParishSoft's codes
for a gender are M for Male, F for Female and U for Unspecified.

- **Entered incorrectly**: if ParishSoft is wrong, correct it, then choose
  **Entered** again. If it is right and only the spelling differs,
  [keep ParishSoft's spelling](help:census-changes#spelling).
- **Not seen in ParishSoft**: check that it was typed for the right Family or
  Member. A Member who moved out must be inactive or in another Family.

  If ParishSoft already shows the same email address, clear the box and type the
  address; don't paste it.

  A home address also stays here where a mailing address was typed as the Home
  address in ParishSoft. If the right name or home address is there, written
  another way, [keep ParishSoft's spelling](help:census-changes#spelling).

At both stages, two names or addresses can look the same. One may then have a
curly apostrophe (’) or an extra space:

1. Type the whole value again in ParishSoft, with a straight apostrophe (') and
   single spaces.
2. If that doesn't help, the change itself may hold it. **Edit** it
   [in the same way](help:census-changes#spelling), but clear the box and type
   the value again, even if it looks right.

## When only the spelling differs {#spelling}

If ParishSoft is right as it is, such as Jr. where the Family wrote Jr, don't
change it there. Change the value here.

First write down the value exactly as ParishSoft has it: the row soon stops
showing it. Then search for the name, set **Stage** to **Every stage**, and
choose **Apply filters**, so that the row stays in the list.

The row's stage says where you begin:

- Entered by hand, Not seen in ParishSoft or Entered incorrectly: step 1.
- To enter by hand or Ready to update: step 2.
- To review or Conflict: step 3. If the row moves to Conflict while you work, go
  on with step 3 too.

Go through the steps from there, in order:

1. Undo the mark, and say why: choose the row's filled **Entered**, or its filled
   **Accept** at Entered incorrectly.
2. Undo the decision: choose the filled **Accept**. The row goes back to To review
   or Conflict.
3. Choose **Edit**, and enter the value you wrote down.
4. Choose **Entered**. The next
   [ParishSoft refresh](help:glossary#parishsoft-refresh) confirms it. A row at
   Ready to update has nothing to mark: it waits until an Administrator checks
   ParishSoft.

## When a Family takes back an entered change {#taken-back}

A Family may change its mind after you type its answer into ParishSoft. Its
new answer then comes back to **To review**, with the line “Withdrawn by the
Family after it was entered”, the value you entered, and “Check ParishSoft and
correct it if needed”.

The old and new values can look the same, because ParishSoft has not been read
again yet.

1. Choose **Accept** on that row.
2. In ParishSoft, put the Family's answer back in place of the value you
   entered. If the row says “ParishSoft already holds this value”, there is
   nothing to type.
3. Choose **Entered** on the row.

To keep the value you entered, choose **Ignore** instead. It then stays in
ParishSoft, against the Family's last answer.

The row you marked before stays at Entered by hand with the same line. Leave it
as it is. For a change the parish added, both lines say “Turned down by the
Family after it was entered”.

## When a Family takes back a move, a death or a New Member {#taken-back-report}

A report can be a mistake, such as the wrong person marked as having died. If
the Family corrects its form after you entered the report, a new row comes back
to **To review** with the same line. **What changed** on that row ends with
“(taken back by the Family)”, or “(removed by the Family)” for a New Member.

Please look at these rows soon, so that nobody is treated as having died, or
moved away, by mistake.

Choose **Accept**, put ParishSoft right as below, and then choose **Entered**.

- “No longer in this household”: make the Member active in this Family again.
- “Deceased”: mark the Member as living again. Check the date of death too.
- “Death date”: remove the date. The Member may still have died. The Member's
  tab on the [Family's page](help:timeline) is marked as deceased if the
  Family's last answers say so.
- “New Member”: remove the person you added. Their Ministry requests are
  withdrawn, but for any marked Entered by hand: take the person out of that
  Ministry too. The row asks for no Member DUID. No refresh confirms it, so it
  stays at Entered by hand.

If you aren't sure, call the Family before you change anything. If the report
was right after all, choose **Ignore**: ParishSoft then stays as it is.

A Family that reports a move and then a death has not taken the move back. A row
that asked you to undo the move goes to History by itself. Enter the death. If
you ignore the death instead, or the Family takes it back, check that ParishSoft
doesn't still show the Member as moved out.

A Family can't always take a report back on its form. Once a
[ParishSoft refresh](help:glossary#parishsoft-refresh) has read a move or a
death, the form leaves that Member out. It leaves out a New Member from the
moment you enter them until a refresh lists them.

Meanwhile the form tells the Family that the parish has added the person, so
that nobody adds them again. It stops saying so after two full refreshes that
don't list the person.

The Family may then write to you in its message, or call. Put ParishSoft right
in the same way. There is no new row to mark. After the next refresh the form
shows a Member you put back, and no longer shows a New Member you removed.

## Changes sent automatically {#automatic}

The portal can send some accepted changes to ParishSoft: Members' names, birth
dates, language, email and phones. Prefixes, suffixes, death dates, Family
addresses and answers that remove a value are always entered by hand.

Your IT person switches this updating on or off for the whole site. The stage
of an accepted change tells you what to do:

- **Ready to update**: updating is on. Don't type the change into ParishSoft.
  An Administrator sends it.
- **To enter by hand**: updating is off, or this change is always entered by
  hand. [Type it in and mark it](help:census-changes#enter).

> **Ask IT:** If a change stays at Ready to update or Updating while updating
> is off, an earlier update did not finish it. Ask your IT person.

While updating is on, you can list only the changes it sends. Set **How it
reaches ParishSoft** to Automatic only, and choose **Apply filters**. While it
is off, that choice lists nothing.

If updating is switched on later, a change you marked stays marked and isn't
sent. The others move to Ready to update.

## Send them to ParishSoft {#update roles=administrator}

1. Choose **Update ParishSoft** above the list on
   [Census changes](page:census_changes).
2. On [Update ParishSoft](page:update_parishsoft), which opens, choose
   **Check ParishSoft**. Checking changes nothing.
3. Review [what the check found](help:update-parishsoft#check). Within an
   hour, choose the update button and confirm. Only then is anything sent.

If **Update ParishSoft** is greyed out, updating is switched off. Staff then
enter these changes [by hand](help:census-changes#enter).

> **Ask IT:** To send them from here instead, ask your IT person to switch
> updating on.

## Undo a mark {#undo}

No mark is final. The row has left the Stage you were on, so set **Stage** to
[where it went](help:review-lists#undo) first. Then choose the row's filled
button again (Entered, if two are filled) and say why. This works at Entered by
hand, Entered incorrectly, Confirmed and Updated in ParishSoft.

The change goes back to the stage before, with its decision kept: To enter by
hand or Ready to update.

Undoing Updated in ParishSoft changes only this portal's record. Nothing is
written to ParishSoft.

## Add a change {#add}

Use **Add** for a change no Family sent, such as one made by phone. Add
doesn't offer a mailing address: type it straight into ParishSoft.

1. Choose **Add**, above the table.
2. Choose what changed, and enter the Family's [DUID](help:glossary#duid).
   For a Member's detail, enter the Member's too.
3. Enter the new value, and choose **Add**.

It starts accepted, shown as Added by the parish, and the Family must have
responded. Its value is checked as an edited value is. Once you have typed it
into ParishSoft, choose **Entered** on its row. To take it back,
choose **Withdraw**: the Family then no longer sees it.

Once it is marked, choose the filled **Entered** to undo the mark (its
window says Not entered yet), or **Withdraw** to undo the mark and take the
change back. Both need a note that says why.

- Accepting the Family's own change of the same detail withdraws an added
  change still to enter by hand. The window says so first.
- An added change may replace one of the Family's ignored changes. That
  change then says so.
- While the parish has an open added change of a detail, or one Entered by
  hand after the Family's change, the Family's change of that detail can't go
  back to review. Withdraw the added change first.
- If a detail already has an open change, decide that change on its own row
  instead of adding one.

[Stages, in short](help:review-work#stages) explains the stages.

## Check the changes the parish added {#check-added}

A refresh doesn't check a change the parish added. Once marked, it stays at
Entered by hand, even if it was mistyped. To check these yourself:

1. Set **Stage** to **Entered by hand**, and choose **Apply filters**.
2. Look for “Added by the parish” in the rows.
3. Compare the Reviewer's value with ParishSoft now. If they differ, or the row
   has no ParishSoft now, look in ParishSoft itself. Skip a row that says
   “Turned down by the Family after it was entered”.

ParishSoft now is the value at the latest
[ParishSoft refresh](help:glossary#parishsoft-refresh), so it can still be the
old one just after you type the new one.

## What the Family sees {#family}

A Family that signs in again sees the values you accepted, edited or added,
and, for a change you ignored, ParishSoft's value where the form can show it,
otherwise the Family's own answer. Edit a Family's answer only to make it
consistent (for example “St.” for “Street”) or to make a correction the Family
asked for.

The form doesn't ask for a mailing address. A change of one made before it was
removed stays in this list for you to decide. The Family can't see it or take
it back, and it stays as it is when they submit again.

It may be the home address they had then. If they have moved since, check
with them before you type it into ParishSoft.

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode) and the
campaign has a Testing rehearsal, the list shows that rehearsal's changes,
and a notice above the table says so. Decide them as you would live ones, to
practise.

While updating is on, **Update ParishSoft** checks ParishSoft and shows what
it would update. Nothing is written there in Testing. Going live deletes the
Testing changes and every decision made on them.

You can export them: the file's name and the file say Testing.

## Related {#related}

- [During the campaign: do the review work](help:during-the-campaign#review)
- [Review work overview](help:review-work)
- [Using the review lists](help:review-lists)
- [Questions](help:questions)
