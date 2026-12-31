# Stewardship review pipeline

Status: **built**, as revised after the Administrator's review of 2026-10-18
([epic #1680](https://github.com/epiphany40223/parishkit/issues/1680)); the
[decisions](#decisions) are settled. Every slice of the
[delivery plan](#delivery-plan) has shipped, the Family's reviewed form
([#1705](https://github.com/epiphany40223/parishkit/issues/1705)) included.
One part is built but not in use: the
[automatic update](#automatic-update) is switched off in Production, and
could write nothing if it were switched on, so staff enter every accepted
ParishSoft change by hand, also those it would carry
([updating switched off](../reports/spec.md#updating-switched-off)).
The shared code is
`parishkit.stewardship.pipeline` (vocabulary, stage mapping, role-action table
and refresh comparison),
`web/review_worklist.py` with `components/review-worklist.html` (the
worklist and its decision interface) and `accounts/review_work.py` (My
review work).

This specification defines one review pipeline for everything a Family tells
the parish through the [Family portal](../parishioner-portal/spec.md): census
changes, Ministry requests, the cannot-participate answers, financial
answers, and Additional information. Each stream keeps its own data, rules
and pages; this document defines what they share: the stages a change passes
through, the words for them, what each role may decide, what the Family sees
afterwards, the update phase, the confirmation by ParishSoft, and the audit.
It links to the stream specs rather than restating them:

- census: [Proposed changes](../data/spec.md#proposed-changes),
  [Review and publication](../data/spec.md#review-and-publication),
  [Pending census changes](../reports/spec.md#pending-census-changes) and
  [Update ParishSoft](../reports/spec.md#update-parishsoft);
- Ministry: [Follow-up records](../data/spec.md#follow-up-records),
  [Ministry change summary](../reports/spec.md#ministry-change-summary),
  [Follow-up workflows](../admin-portal/spec.md#follow-up-workflows) and
  [roster entry on Ministry requests](../admin-portal/spec.md#roster-entry-on-ministry-requests);
- financial: [Financial stewardship detail](../reports/spec.md#financial-stewardship-detail);
- cannot participate: [Limitations](../reports/spec.md#limitations);
- free text: [Additional information](../reports/spec.md#additional-information).

What ParishSoft's API can and cannot write is defined by the
[API analysis](../../../parishsoft-api-analysis.md) and the handling
registry in [Proposed changes](../data/spec.md#proposed-changes). General UX
rules (tables, row actions, selection, exports) are in the
[UX conventions](../ui-conventions/spec.md), which take precedence for those
rules, within the
[precedence rule](../../ui-conventions/spec.md#scope-and-precedence);
[proposed convention changes](#proposed-convention-changes) lists the
rules this pipeline added there.

## Administrator's direction

The Administrator asked, on 2026-10-18, for one data flow for Staff and
Ministry leaders applied to everything that comes from the Family portal: a
baseline, the Family's submitted changes, a review step in which Staff and
leaders edit, replace or ignore each change and mark it reviewed (one by one
or in bulk), and an update step split into an automated upload of eligible
changes to ParishSoft, verified by the next download, and manual reports of
everything else. Staff and leaders should have one consistent UX,
terminology and viewpoint across the streams, enforced by common code where
reasonable, and their portal should be streamlined and task-focused: they
sign in to review the submissions of the streams they are responsible for.

The Administrator's review of the first draft (2026-10-18) added: the
decisions a reviewer may make depend on the role (a Ministry leader only
accepts, edits or ignores changes for the Ministries they lead; Staff can
also add a change of their own); a Family that signs in again sees the
reviewed result, so there is one set of changes per Family that is updated
many times; a refresh conflict is measured against both the value the Family
answered against and the reviewed value; pledges can be edited; and every
hand-entered value that a ParishSoft read returns is confirmed by the
refresh, including pledges, so that a value entered incorrectly in
ParishSoft is caught. The epic quotes both messages in full.

## Pipeline stages

Every item in every stream is in exactly one stage. A stage is derived from
the stream's own stored state (the [stream mapping](#stream-mapping) says
how); the pipeline adds no second copy of that state.

```text
Baseline ──> Submitted ──> Reviewed ──┬──> Updated in ParishSoft ──┐
                                      │                            ├──> Confirmed
                                      └──> Reported (by hand) ─────┤
                                                                   └──> Entered incorrectly
```

### Baseline stage

The baseline is what the parish already knows. For census fields, Ministry
rosters and the ParishSoft pledge and contribution figures it is the
promoted ParishSoft snapshot
([Source snapshot](../data/spec.md#source-snapshot)). For data ParishSoft
does not hold (share methods, cannot participate, cannot attend, the free
text) the baseline is empty. The upcoming pledge's baseline is the Family's
ParishSoft pledge for the upcoming stewardship year, usually none (see
[Financial stream](#financial-stream)). The Family form shows the Family its
baseline overlaid with the [working change set](#one-working-change-set),
and review never edits the baseline.

### Submitted stage

An item is **Submitted** when a Family's live response differs from what the
Family form showed it: one item per atomic change (one census field, one
Ministry join or leave, one Family's pledge answer, one Member's
cannot-participate answer, one Additional information text). In Testing
mode the current rehearsal's responses make items the same way, which
staff review to rehearse their work
([#3151](https://github.com/epiphany40223/parishkit/issues/3151),
[Testing answers on a worklist](#testing-answers-on-a-worklist)). A later
response from the same Family
follows [the reviewed rule](#family-resubmission). Staff entering a
Family's answers through Open form create Submitted items like the Family's
own, also after the campaign closes
([Open form after the campaign closes](../reports/spec.md#open-form-after-the-campaign-closes),
[#2294](https://github.com/epiphany40223/parishkit/issues/2294)). An item from a response submitted at or after the campaign's end
is marked **Late** beside its Submitted time in every review worklist, and
[in the files with a Submitted column](../reports/spec.md#open-form-after-the-campaign-closes); it is
otherwise reviewed exactly like any other item.

### Reviewed stage

An item is **Reviewed** once someone allowed to review it records one
decision, within the limits of [role-specific actions](#role-specific-actions):

| Decision | Meaning | Value carried forward |
| --- | --- | --- |
| **Accept** | the Family's change is right as submitted | the Family's value |
| **Edit** | the change is right but its value needs correcting ("123 Main Street" → "123 Main St.", 100 weekly → 150 annual, a join into Altar Servers that was meant for Adult Choir) | the reviewer's value; the Family's stays visible beside it |
| **Ignore** | no change should be made | nothing (the baseline stands) |
| **Add** | a reviewer-created change not tied to any Family answer (add a Member to a different Ministry altogether) | the reviewer's value |

Edit is Accept with a value; it is shown as **Accepted (edited)**, which
pages draw as Accepted with the shared
[Edited chip](../ui-conventions/spec.md#status-indicators). Add
creates a new item that starts Reviewed (Accepted) under its creator's name,
shown as **Added by the parish**, and goes through the rest of the pipeline
like any other item; it may name the item it was added in place of, so the
history reads "Ignored; Added in its place: …". **Back to review** undoes a
decision while the item has not started its update, and undoes a terminal
step after it ([undoing a terminal stage](#undoing-a-terminal-stage)). A
census change keeps the reviewer's value through it, with
[one exception](../reports/spec.md#automatic-census-review). An
Added item behaves exactly like a submitted one: undoing its decision
returns it to To review, where it stays listed, and staff drop it with
**Ignore**, which keeps it, marked Added by the parish, as Ignored; choosing
Ignore again undoes that, as for any item (Administrator decision,
2026-10-25, [#2173](https://github.com/epiphany40223/parishkit/issues/2173);
until then Back to review withdrew an Added item, which then left every
list; the requests it withdrew stay withdrawn). There is no separate
Remove action and no withdrawn stage for reviewers. A census addition
starts To enter by hand, has no decision to undo, and is taken back with
its own **Withdraw** ([below](#role-specific-actions)). Every decision
takes an optional note; only undoing a terminal step requires one.
Reopening an ignored item takes an optional note like any other decision
(Administrator decision, 2026-10-21,
[#1889](https://github.com/epiphany40223/parishkit/issues/1889)).

The first draft's **Replace** is dropped. What it covered is now one of two
plain decisions: when the Family meant a different value of the same kind
(another Ministry for the same Member, a corrected address), it is an
**Edit** whose value is the intended one, so the Family's answer stays beside
it in one row; when the parish wants a change the Family did not ask for,
it is an **Add**, optionally linked to an Ignored item. Replace would have
been a third mechanism with its own stage, icon and linked-pair history for
what these two already express, and Add is needed on its own anyway.

Only Reviewed items move on: nothing in the update phase ever reads a
Submitted item. Review is the only stage a reviewer works in day to day.

### Role-specific actions

Who may see an item does not change (see [Role views](#role-views)); this is
what each role may decide on the items it sees. "Leads" means the Ministry
roles configured as leaders in ParishSoft, as today. Entered by hand and
Handled are steps after a decision: offered only on an accepted item (To
enter by hand, To handle, and Entered incorrectly for Entered by hand
again), never on a To review or Conflict one
([#1890](https://github.com/epiphany40223/parishkit/issues/1890)).

| Stream | Ministry leader | Staff | Administrator |
| --- | --- | --- | --- |
| Census | nothing (never sees it) | Accept, Edit, Ignore, Back to review, Add; Entered by hand; Withdraw (an addition) | everything Staff can, plus start an update run (while updating is on) |
| Ministry | on requests for Ministries they lead only: Accept, Edit (into another Ministry they lead), Ignore, Back to review | Accept, Edit (into any campaign Ministry), Ignore, Back to review, Add (within the limits below); Entered by hand | as Staff (rosters are never written automatically) |
| Financial | nothing | Accept, Edit (amount, frequency), Ignore, Back to review; Entered by hand | as Staff |
| Cannot participate | nothing | Accept, Ignore, Back to review; Handled | as Staff |
| Additional information | nothing | Accept, Ignore, Back to review; Handled | as Staff |

Details the table cannot hold:

- A leader's Edit of a Ministry request offers only Ministries that leader
  leads, so an item never leaves a leader's view by that leader's own
  decision. When Staff edit a request into another Ministry, leaders of the
  carried-forward Ministry see it as theirs from then on, and it is
  counted, filtered and listed under that Ministry only, its Ministry in
  force, so leaders of only the Family's original Ministry no longer see it
  (Administrator decision, 2026-11-01,
  [#2331](https://github.com/epiphany40223/parishkit/issues/2331#issuecomment-6559704860); the
  [Ministry report](../reports/spec.md#ministry-change-summary)). Its row
  reads Accepted (edited) into that Ministry (for example "Accepted
  (edited) into Adult Choir", drawn with the
  [Edited chip](../ui-conventions/spec.md#status-indicators)).
- A request moved to another Ministry and back keeps its notes and history, with
  the names, so each Ministry's leaders read what the other's wrote: it is the
  same person's same request, and both sides worked on it (Administrator,
  2026-12-27, [#4000](https://github.com/epiphany40223/parishkit/issues/4000)).
- Edit and Add take only a Ministry the campaign asks about, and never one
  the Member already has a current request for, an Ignored one included (a
  withdrawn or replaced one is not current, but Add is still refused while a
  withdrawn one is on the Family's latest response). Add also needs the
  Member to be listed in the latest response of exactly one Family, and
  ParishSoft's current data to list them as an active, living Member of that
  Family ([follow-up workflows](../admin-portal/spec.md#follow-up-workflows)).
- Leaders never Add: adding a Member to a Ministry the Family did not ask
  for is a parish decision. A leader who sees a mistaken request Ignores it
  with a note; Staff Add the right one.
- A census change the parish added
  ([census Add](../reports/spec.md#census-add)) takes plainly named actions
  instead of Back to review, which would read as if it had been in review
  ([#2041](https://github.com/epiphany40223/parishkit/issues/2041)): while
  To enter by hand, **Withdraw** and Entered by hand; once Entered by hand,
  **Not entered yet** (the terminal step's undo, back to To enter by hand,
  with its required note; on its row, choosing the pressed Entered by hand
  again, per [decision toggles](../ui-conventions/spec.md#decision-toggles)) and **Withdraw** (the undo and the withdrawal in
  one action, with the same note). Withdraw moves it to History, and the
  Family no longer sees it. Accepting the Family's own change of the same
  field withdraws its open addition in the same action, so one field never
  has two values waiting to be entered.
- Leaders never see or record Entered by hand, Handled or the update phase,
  as today. A leader's Accept moves the item to To enter by hand for Staff.
- Add is not offered for the financial stream (a pledge the Family did not
  give is recorded through Open form, marked Entered by Staff, as today) or
  for cannot participate and Additional information, which record what the
  Family said.
- An Add on the census stream is checked by the same rules as a Family's
  answer for that field (validation, handling registry), but is always To
  enter by hand: the update run never writes one, whatever the registry
  says of its field ([Census Add](../reports/spec.md#census-add)).
- Every action is enforced on the server and in the database where the
  stream's rules are enforced today, never only by hiding a button.

### Updated in ParishSoft stage

An accepted item whose stream and field ParishSoft's API can write is
**Ready to update**, or To enter by hand while
[updating is switched off](../reports/spec.md#updating-switched-off). An
Administrator (never automatically, never Staff or a leader) starts an update run of the Ready items, once the update is in use
([automatic update](#automatic-update)). The run is
the existing [publication pipeline](../data/spec.md#review-and-publication)
(preflight, plan, confirmation, fenced writes, read-after-write, final
refresh), which this pipeline reuses unchanged. A written and verified item
is **Updated in ParishSoft**, as is one the run's check found ParishSoft
already holding, with nothing written
([automatic update](#automatic-update), #1890).

### Reported stage

An accepted item no update carries is **To enter by hand** (or,
for data that never goes to ParishSoft, **To handle**). It appears in its
stream's manual report until someone marks it **Entered by hand** (or
**Handled**). Manual reports use the shared export component
([#1679](https://github.com/epiphany40223/parishkit/issues/1679)) and the
[downloaded-files rules](../ui-conventions/spec.md#downloaded-files).

### Confirmed stage

An item is **Confirmed** when the promoted baseline itself shows the change
after its processing step: the next ParishSoft download holds the item's
carried-forward value once it is Updated in ParishSoft or Entered by hand.
Every item whose ParishSoft value some ParishSoft read returns is confirmed
this way, whether it was written by the update run or entered by hand,
including pledges ([what is confirmable](#what-is-confirmable)), and never
before its review and step (rule 1 of the
[refresh re-evaluation](#baseline-refresh-re-evaluation), #1890). For an
item no read returns (data ParishSoft does not hold, and the few ParishSoft
values no read exposes), there is nothing to wait for, so **Handled** or
**Entered by hand** is where it rests. Confirmed is the pipeline's only fully
closed stage for confirmable data. None of them is final: Back to review
undoes each ([undoing a terminal stage](#undoing-a-terminal-stage)).

### Entered incorrectly stage

An item is **Entered incorrectly** when it was marked Entered by hand and a
later refresh shows ParishSoft holding, for that field, a value that differs
both from the item's carried-forward value and from the baseline value
recorded when it was marked Entered: someone changed the field in
ParishSoft, but not to the reviewed value (a typo in a pledge amount, a
transposed phone digit). The [refresh rules](#baseline-refresh-re-evaluation)
define it exactly. It is shown:

- with a danger-colour **Entered incorrectly** status chip on the stream's
  To enter by hand report and worklist, with a count on
  [My review work](#role-views) and an Entered incorrectly choice in the
  Stage filter;
- with ParishSoft now and the carried-forward value side by side, so the
  difference is visible without opening anything. But a repeated space can't
  be seen there. It can still be the difference where ParishSoft has it in a
  name that the Family or an Edit gave with one space, or in a change or an
  Edit stored before
  [typed spaces became single](../parishioner-portal/spec.md#common-validation).

It is fixed by Staff or an Administrator in one of two ways: correct the
value in ParishSoft and mark **Entered by hand** again (the next refresh
re-checks it; a pledge does not offer the mark, and the next refresh
confirms it once corrected), or, if ParishSoft's value is right after all,
**Back to review** twice (to To enter by hand, then To review;
[undoing a terminal stage](#undoing-a-terminal-stage)) and Edit to that
value; the row then says ParishSoft already holds it, and Entered by hand
(nothing to type) is confirmed by the next refresh (rule 1). A name that
ParishSoft holds with a repeated space is the exception: the Edit has one
space, so the name must be typed again in ParishSoft. Ministry
leaders never see this stage. An item that ParishSoft's API wrote cannot
reach it: a written item is read back in the run, and a later difference is
a [Conflict](#baseline-refresh-re-evaluation).

Ministry requests have no value that can be wrong: a join or leave either
shows in the roster or does not. For them only Not seen in ParishSoft
applies.

### Undoing a terminal stage

No stage is final (Administrator, 2026-10-20,
[#1840](https://github.com/epiphany40223/parishkit/issues/1840)): every
stream handles its terminal stages the same way. A **terminal stage** is one
an item reaches by a step after its decision: **Entered by hand**,
**Handled**, **Updated in ParishSoft**, and the refresh outcomes
**Confirmed** and **Entered incorrectly** (with the Not seen in ParishSoft
flag, which is Entered by hand still waiting). Updating (an update run in
flight) is not terminal, and History (superseded, cancelled, withdrawn) is
not a stage anyone acts on.

The rule, for every stream and every terminal stage:

- **Back to review undoes the terminal step, and only that step.** The
  decision behind it stays in force, so the item returns to the stage it
  held just before the step: To enter by hand, To handle or Ready to update,
  with its Accept or Edit value kept. To decide the item again, choose Back
  to review once more from its accepted stage. Since
  [#1890](https://github.com/epiphany40223/parishkit/issues/1890) every
  Confirmed item has a decision and a step behind it, so this is the whole
  rule for new items. Two kinds of earlier items remain as history, and
  their undo is unchanged: an item whose terminal step had no decision
  behind it returns to To review (a census change a refresh confirmed
  before anyone decided it, "Already in ParishSoft", and a Ministry request
  the refresh resolved), and a census By hand change that Entered by hand
  accepted and marked in one step (decision 2, reversed on 2026-10-21) is
  shown Accepted, so it returns to To enter by hand, Accepted.
- **Its words name that stage** (`review_worklist.back_words`,
  [#4447](https://github.com/epiphany40223/parishkit/issues/4447)): the
  dialog asks "Send Pat back to To enter by hand?" and the notice says "Pat
  sent back to To enter by hand.", or To handle or Ready to update; only an
  undone decision reads "back to review". Where the page's undos lead to
  different stages the bulk dialog says "back one step", and so does the
  notice of a bulk undo that did.
- **Accept and Edit name the stage their items went to** in the notice
  (`review_worklist.accepted_words`,
  [#4460](https://github.com/epiphany40223/parishkit/issues/4460)), since the
  rows leave the list and their next step waits elsewhere: "36 pledges
  accepted. Now at To enter by hand.", or To handle or Ready to update; a bulk
  Accept whose changes went to two of them names both. A Ministry leader, for
  whom the request's stage is Accepted, reads "accepted." alone, and Ignore,
  after which nothing is left to do, "ignored." alone.
- **A note is required**: the dialog's note is "Note (required)" for such
  a row, and a bulk Back to review needs one while any ticked row is at a
  terminal stage. This is the only Back to review that needs a note:
  reopening an Ignored item takes an optional one
  ([#1889](https://github.com/epiphany40223/parishkit/issues/1889)).
- **Staff and Administrators only.** Ministry leaders never see these
  stages ([role-specific actions](#role-specific-actions)).
- **History keeps everything.** The terminal step, every refresh check of
  it and the undo are immutable rows; the undo advances the item's
  version, so a refresh outcome recorded for the undone step (Confirmed,
  Entered incorrectly, unchanged towards Not seen) no longer places the
  item and stays in its history. A later mark starts afresh: Not seen
  counts from it.
- **Updated in ParishSoft** is undone in the portal only: the change is
  Ready to update again (To enter by hand while
  [updating is switched off](../reports/spec.md#updating-switched-off)),
  nothing is written to or read from ParishSoft, and the dialog says so.
  A later update run plans it from a fresh read, like any Ready change, so it
  is written again only if ParishSoft no longer holds it.
- **The next refresh re-evaluates the item as an open one**
  ([baseline refresh re-evaluation](#baseline-refresh-re-evaluation)): a
  Ministry request whose roster already shows the change, or a value
  ParishSoft already holds, keeps the stage the undo gave it and says
  "ParishSoft already holds this value." (rule 1); it is Confirmed again
  only after its step is taken again.
- **Entered incorrectly** follows the same rule: Back to review returns it
  to To enter by hand (this replaces the first fix of
  [#1737](https://github.com/epiphany40223/parishkit/issues/1737), which
  sent it to To review); to Edit it to ParishSoft's value, choose Back to
  review again and Edit. Entered by hand again stays its other fix.
- The undo is a stream audit event (versions and counts only), and the
  Family's [Timeline](../reports/spec.md#timeline-review-lines) lists it as
  a Back to review line with its note, shown only to a reader who may open
  that stream's work page, where the same note is on the item's row.
- The command line reaches the same undo through the stream's page
  ([admin automation](../admin-automation/spec.md#generic-interface)), with
  the required note; it does not ask "cannot be undone" for these marks,
  so it needs no `--yes`.
- A Ministry request's own page offers the same undo as **Back to review**,
  with the worklist's icon and dialog
  ([Ministry requests](../admin-portal/spec.md#roster-entry-on-ministry-requests)).

The Administrator confirmed these defaults on 2026-10-21
([#1893](https://github.com/epiphany40223/parishkit/issues/1893)), with
three changes: the request page's "Clear Entered in ParishSoft" became that
page's Back to review; the `pk-admin` decision commands lost `--yes`
entirely, with no backwards compatibility; and the Timeline shows the
undo's note ("If staff can see the changes in Census/Ministry work pages,
it's ok for them to see the changes (including back to review) in the
timeline, too"). The Timeline rule is an exception for Back to review
lines, not a relaxation for every review line: Back to review always
carries a reason, the other lines keep showing no note.

How each stream stores the undo:

| Stream | Terminal step undone | Stored as |
| --- | --- | --- |
| Census | Entered by hand, Entered incorrectly, Confirmed, Updated in ParishSoft | a `reopened` resolution (forward migration 0146): the change's execution returns to `pending` with its decision kept |
| Census (Added by the parish) | Entered by hand | a `reopened` addition resolution (0147) after the `entered` one |
| Ministry | Entered by hand, Confirmed | a Back to review revision with its note (0148), which clears the roster tick or the refresh resolution and advances the request's version |
| Financial | Entered by hand, Entered incorrectly, Confirmed | a `back_to_review` pledge review row that keeps the decision in force (0149) |
| Additional information | Handled | a revision clearing the follow-up with its note, follow-up still needed (0150) |
| Cannot participate | Handled | an `accepted` review row with its note (0151) |

Forward migration 0158 (provisional number,
[#1889](https://github.com/epiphany40223/parishkit/issues/1889)) drops the
SQL guards' required note for reopening an Ignored item, on every stream
(the census review and resolution guards, and the Ministry, pledge,
Additional information and Limitations guards), and keeps every terminal
step's.

Rejected: undoing only until a refresh has checked the mark (a mistake found
after a refresh would stay wrong), keeping the marks final (a mis-click had
no way back), and sending every undo to To review (it would discard the
Accept or Edit value, so one wrong mark would mean deciding the item
again).

## One working change set

Each Family has, per stream item, exactly **one** working change: the
Family's latest answer together with its review decision. There is no
second set of reviewer changes to reconcile against the Family's next
submission. The Family form shows the baseline overlaid with the reviewed
result, with no setting to switch
([Families see reviewed changes](#families-see-reviewed-changes)):

| Item's state | What the Family form shows for it (its **shown value**) |
| --- | --- |
| To review, Conflict | the Family's own latest answer |
| Accepted | the Family's answer |
| Accepted (edited) | the reviewer's value |
| Ignored | the current baseline value, where the form can show it as an answer; otherwise the Family's own latest answer ([per stream](#what-the-reviewed-form-shows)) |
| Added by the parish | the reviewer's value (a Ministry the parish added appears selected) |
| Ready to update, Updating, Updated in ParishSoft, To enter by hand, Entered by hand, Entered incorrectly, To handle, Handled | the carried-forward value |
| Confirmed | the current baseline, which now holds the value (a [country](#what-the-reviewed-form-shows) and a [New Member's Ministry request](#refresh-checks) aside) |

A shown value is marked changed, with the form's existing marker, exactly
when the field carries change markers today (census fields and Ministry
choices) and the value differs from the current baseline by the stream's
canonical comparison; an Ignored item is never marked. A gender is compared
as a word: once ParishSoft holds "F" for an answer or a reviewer's value of
"Female", the form shows it unmarked, neither changed nor awaiting parish
review ([#3717](https://github.com/epiphany40223/parishkit/issues/3717)). The
same holds for a gender the parish added. The form never names
the reviewer, says why a value differs from what the Family typed, or
mentions ParishSoft, as the
[Effective-value merge](../data/spec.md#effective-value-merge) already
requires. This changes that merge's first rule ("never an Admin review
edit") for the reviewed form: the census slice of #1705 updates the data
spec's merge to start from the working change set. The financial stream
shows the same way (an edited pledge shows the edited amount and
frequency). The [reviewed Family form](#reviewed-family-form) is the design
that #1705 builds.

### Resubmission before the reviewed form

This was the rule until the release with #1705's last slice, and afterwards for
a form drawn before that release and submitted after it. Since
[#3307](https://github.com/epiphany40223/parishkit/issues/3307) such a form gets a
fresh one instead ([reviewed form concurrency](#reviewed-form-concurrency)), so
this rule now only explains the responses stored under it. The form shows
the Family its own last answers over the baseline, exactly as the
[Effective-value merge](../data/spec.md#effective-value-merge) does today, so
nothing a Family sees changes. When the Family submits again, each item is
compared with **the Family's previous answer for that item** (the answer
of the item's current version), never with a review result the Family has
not been shown:

1. **Unchanged** (the new answer equals the previous answer in the stream's
   canonical comparison): the item keeps its stage, decision, reviewer's
   value, notes and A (the baseline it was answered against), whatever its
   stage: To review, Conflict, Accepted, Accepted (edited), Ignored, Ready
   to update, Updating, To enter by hand, Entered by hand, Updated in
   ParishSoft, Entered incorrectly. History records "Submitted again,
   unchanged", with no review event.
2. **Changed** (the new answer differs from the previous answer and from
   the current baseline): the item reopens as **To review** with the new
   answer, and A becomes the baseline at this submit. The earlier version,
   with its decision and notes, stays in history, not in force. An earlier
   version on the Ready to update or To enter by hand list leaves it; one in
   a running update is met by that run's own checks, as today; one already
   Entered by hand or Updated in ParishSoft stays in history, and the
   [refresh rules](#baseline-refresh-re-evaluation) judge the new version
   only.
3. **Set back to the ParishSoft value** (the new answer equals the current
   baseline, and the previous answer does not): the item is **withdrawn** by
   the Family and leaves every list. When ParishSoft already holds the
   previous answer, the new answer equals both, so rule 1 applies, not this
   one: the item keeps its stage and decision, and its row says "ParishSoft
   already holds this value." ([strict phase order](#baseline-refresh-re-evaluation),
   [#1895](https://github.com/epiphany40223/parishkit/issues/1895); before it, the item was Confirmed at once, as
   `resolved_upstream`, with no review or step). An earlier version already Entered by
   hand or Updated in ParishSoft is not undone: a census answer that sets it
   back is a change To review of its own
   ([Taken back after it was entered](#taken-back-after-it-was-entered)), so
   Staff can decide whether to undo the entry.
4. **New** (no earlier version): Submitted, To review.

   The financial stream places rules 3 and 4 differently for a pledge
   ParishSoft already holds
   ([Financial stream](#financial-stream), #1753).
5. **Not presented** (a section not enabled, a Member out of scope, a
   Ministry no longer offered): the item is left as it is. Leaving something
   out of the form is never a withdrawal, as today.

Rule 1 is what each stream already does for its open items: a census
proposal resubmitted with the same value is replaced by a successor that
carries its decision, edited value and baseline, or, when ParishSoft
already holds that value, stays as it is on its earlier response with no
successor, as an entered change does ([#1895](https://github.com/epiphany40223/parishkit/issues/1895); a successor is
rejected: a new change whose answer ParishSoft already holds would be no
change at all, which the database refuses for every new change); a
Ministry request
resubmitted with the same action keeps its workflow state; repeated
Additional information text creates no new item. Rules 2 to 5 are today's
supersede, cancel and withdraw outcomes
([Proposed changes](../data/spec.md#proposed-changes),
[Follow-up records](../data/spec.md#follow-up-records)). Reading the code
(2026-10-18) found three cases where today's behaviour departs from rule 1,
each reopening or duplicating something already reviewed. The stream's
slice closes each, with a test of today's behaviour first:

- **Census, already entered.** A census proposal that is Entered by hand or
  Updated in ParishSoft, but not yet in the promoted baseline, is not
  "same intent" today (only open rows are), so an unchanged resubmission
  creates a fresh unreviewed row: a duplicate To review item for work
  already done. Under rule 1 the entered item stays as it is and no row is
  created ([#1683](https://github.com/epiphany40223/parishkit/issues/1683)).
- **Census, accepted over a ParishSoft change.** An Administrator's approval
  given over a ParishSoft value they accepted as the new base is not
  carried to the successor today, because that base belongs to the earlier
  row; the successor silently becomes unreviewed. Reopening is right (the
  Family answered again against the original baseline), but it must not be
  silent: the item returns as **Conflict**, keeping the earlier decision
  visible but not in force, and history records "Reopened: the Family
  answered again, so the earlier Accept over ParishSoft's changed value no
  longer counts"
  ([#1683](https://github.com/epiphany40223/parishkit/issues/1683)).
- **Ministry, already decided.** Today's form offers only undecided
  requests as choices and otherwise shows the roster, so an Accepted join
  not yet in the roster, or an Ignored one, appears unticked. Leaving it
  unticked is correctly not a withdrawal, but ticking it again creates a
  second request, To review, beside the decided one. Under rule 1 the same
  action is unchanged: the decided request keeps its decision, and its row
  shows "Family asked again" with the date, so a reviewer sees a renewed
  request without its decision being silently reopened. The reviewer can
  use Back to review
  ([#1684](https://github.com/epiphany40223/parishkit/issues/1684)).

The two streams with no stored items today, financial and cannot
participate, follow the same rule from their first slice
([#1686](https://github.com/epiphany40223/parishkit/issues/1686),
[#1685](https://github.com/epiphany40223/parishkit/issues/1685)): one pledge
item per Family, one cannot-participate item per Member and one
cannot-attend item per Family, each compared with the previous answer.

### Family resubmission

This is the rule for a live form drawn as the
[reviewed Family form](#reviewed-family-form), that is, from the release
with [#1705](https://github.com/epiphany40223/parishkit/issues/1705)'s last
slice on ([Families see reviewed changes](#families-see-reviewed-changes)).
When the
Family submits again, each item is compared with **what the form showed for
it** (its shown value, the table above), not with the Family's earlier
answer. The shown value is the one the form was drawn with, read back from
the form's [shown items](#shown-items), never recomputed from the item's
state at submit. The rules apply in order:

1. **Unchanged** (the Family left the shown value as it was): the item keeps
   its current stage and decision, even one recorded after the form was
   drawn; no new version is made, and nothing is recorded for it beyond
   the response itself. An Ignored item whose shown value is the baseline
   stays Ignored by this rule, not withdrawn by rule 3. The response
   records exactly what the form sent (a reviewer's value, when that was
   shown), and that is the Family's answer for every reader of the
   response (reports, participation facts); the item's own Family's answer
   stays the one its version began with, so a reviewer still sees what the
   Family typed beside the reviewer's value.
2. **Changed again** (the Family's new answer differs from the shown value,
   including re-entering a value that was Ignored, or changing an edited
   value): the item reopens as **To review** with the new answer, against
   the baseline current at this submit. Its earlier answer and decision stay
   in the history, not in force. If the earlier version had already reached
   To enter by hand or Ready to update, it is withdrawn from those lists; if
   it had been Entered by hand or Updated in ParishSoft, that version stays
   in the history and the refresh rules judge the new version only.
3. **Withdrawn** (the Family's new answer equals the baseline): the item is
   closed as withdrawn by the Family, whatever its stage, and leaves every
   list (also when ParishSoft already holds its earlier answer: withdrawn,
   never Confirmed, [#1895](https://github.com/epiphany40223/parishkit/issues/1895)); a census item already Entered by hand or Updated stays in
   history, and the answer that sets it back is a change To review of its own
   ([Taken back after it was entered](#taken-back-after-it-was-entered)). So is
   the absence of an entered
   [report about a Member](#reports-taken-back-after-they-were-entered). An
   item added by the parish is never withdrawn by the Family
   ([Ministry changes added by the parish](#what-the-reviewed-form-shows)).
4. **New** (an item with no version in force: none before, or only
   Confirmed, withdrawn or replaced ones): Submitted, To review. The pledge
   is the exception: it is one item per Family that stays the Family's
   current answer after Confirmed, so a Confirmed pledge is still in force
   and is judged by rules 1 to 3.
5. **Not presented** (a section not enabled, a Member out of scope, a
   Ministry no longer offered): the item is left as it is, as before the
   reviewed form.

For the Ministry stream,
[Ministry requests at a submit](#ministry-requests-at-a-submit) says exactly what
happens to each request, and it wins over these rules. One difference: where the
Family asks again for the Ministry that Staff edited, the edited request stays
accepted beside the new one (rule 2 would reopen it).

The financial stream keeps its own placement of rules 3 and 4 for a pledge
ParishSoft already holds at the submit
([#1753](https://github.com/epiphany40223/parishkit/issues/1753)): rule 1
comes first, so an unchanged pledge keeps its decision, and only a changed
or new pledge is judged by that placement.

A review decision recorded while the Family had the form open does not
reject the Family's submit: the form's
[baseline reference](../data/spec.md#submission-concurrency) records each
item's version as shown ([shown items](#shown-items)), so an item the
Family did not touch keeps the newer decision, and an item the Family did
change follows rule 2. Review decisions are not part of the form's
dependency projection, so they never make a form out of date (but for
[one case without the census](#reviewed-form-concurrency)); a refresh,
another session's submission or a form-definition change does.

**One open change for each field.** An open census change of the Family, or of a
Member ParishSoft lists, is the item for its field whichever response it is on,
so a field never has two
([#3295](https://github.com/epiphany40223/parishkit/issues/3295)). The rule
matters when Staff send a change back to review after a later response. It is
then open again on an earlier response, and Census changes and the Family hub
list it at once. What the Family's form shows depends on its last response:

- **It gave no answer for the field**: it said that the Member moved or died, or
  ParishSoft did not list them. The form shows the change's value again, also
  after "still lives here". Leaving it keeps the change and its decision.
  Setting it back to ParishSoft's value is
  [taken back](#taken-back-after-it-was-entered), since the value may have been
  typed before the undo.
- **It gave another answer**, also ParishSoft's own value that the form showed
  and the Family left: the Family's last answer wins. The form does not show the
  older change, so leaving the form never sends the old value again. The change
  stays with Staff, who decide it. This matters most for the email opt-out: a
  Family whose last answer was No is not shown, or recorded, as opted out because
  Staff reopened its older Yes. The same holds once Staff mark the reopened
  change Entered by hand, or an update run writes it. A response that then
  leaves the field [takes the value back](#taken-back-after-it-was-entered), so
  Staff learn that they entered a value the Family no longer wants. A reviewer's
  value that the Family left as shown is not another answer.

Either way, any other answer replaces the change, and a response that again says
the Member moved or died, or does not have the Member, withdraws it, as it
withdraws any open change of the Member's fields.

A form drawn before the undo does not show the change. Leaving the field as drawn
says nothing about the change, which stays. There is one exception: when the
Family's last response gave the change's own answer (the change was Confirmed, so
the form showed ParishSoft's value), leaving the form withdraws it, and it moves
to History with no note.

The same holds for a New Member
([#3315](https://github.com/epiphany40223/parishkit/issues/3315)). Staff
enter them, the Family submits again, and Staff undo the mark: the next form
shows the person again. A form that did not show a New Member says nothing of
them, so its submit leaves them as they are. Only a Family that removes a New
Member its form showed withdraws them.

`effective.proposal_index` and the census guard (frozen files 0249 and 0250) find
the change by the same rule: the field's newest, while it is open. The database does
not refuse a response that leaves two open changes, because a fault here must
not cost a Family its answers. What was left open before this rule, under a newer
change of the same field, stays until Staff ignore it: the Family's next answer
replaces only the newest change.

History keeps every version of every item, with who (the Family, or the
Staff member using Open form) and when. The same holds under
[the rule before the reviewed form](#resubmission-before-the-reviewed-form):
a decision recorded while the Family had the form open is kept for an
unchanged item by its rule 1.

### Ministry requests at a submit

A submit changes only what the Family changed on the form it saw
([#3307](https://github.com/epiphany40223/parishkit/issues/3307)). For each
person:

1. **Left as shown:** nothing happens, whatever Staff did meanwhile. A submit
   with no change changes nothing. While "cannot participate" is checked, the page
   sends a leave for each current Ministry. Left checked, it asks nothing again: a
   leave that the Family's last answer for the person gave too, and Staff ignored or
   edited since, stays as they left it, also when a later response had
   [no answer for them](#what-the-reviewed-form-shows). A Ministry ParishSoft
   lists since gets its request to leave. It still joins none, so a request to join
   that the form shows again (Staff undid an Ignore) is withdrawn. Unchecking it
   unticks the leaves the form shows.
2. **Unticked:** every request the form showed as that choice is withdrawn. Two
   stay until Staff or a refresh settle them: one the parish added, and one
   Entered in ParishSoft. Their rows say "Family unticked" or "Family chose to
   continue".
3. **Newly ticked:** a new request To review, unless one for that Ministry
   already stands. It takes the place of a request Staff had ignored, but not of
   an Ignored one the parish added, which stays in History. Asking to leave a
   Ministry also ends an older request to join it, and the other way round.
4. **One request never answers for two ticked Ministries.** Staff edit a request
   for Food pantry into Ushers while the Family, on its open form, also ticks
   Ushers. The edited request is then the one for Ushers, and Food pantry, still
   ticked, gets a request of its own.
5. **Not on the form, not touched:** a request that the form did not show stays as
   it is. That is one whose Ministry the campaign no longer offers, one
   ParishSoft already holds, and any request of a person the form left out, such
   as a New Member Staff had ignored or entered.
6. **Person taken off:** removing a New Member the form showed withdraws all their
   open and accepted requests, also when Staff have entered the person since
   ([#3310](https://github.com/epiphany40223/parishkit/issues/3310)). One
   Entered in ParishSoft stays, and its row says "Family removed this New Member",
   with the date. A
   Member said to have moved or died loses only open ones.

An open or accepted request counts until somebody closes it: the Family by these
rules, Staff by Ignore, or a refresh by Confirmed. A newer request for the same
Ministry does not hide it from the form. Every request **stands** in Ministry
requests, By Ministry, the Family hub and the leaders' lists, also once it is
Ignored or Confirmed, until the Family withdraws or replaces it
([#3325](https://github.com/epiphany40223/parishkit/issues/3325)). The
exceptions are an Ignored request the parish added, which gives way to the Family's
own, and the [requests of an ignored New Member](#requests-of-an-ignored-new-member).

The form shows each choice once, however many requests it is for
([#3312](https://github.com/epiphany40223/parishkit/issues/3312)). Each of
those requests is recorded ([shown items](#shown-items)), so leaving the choice
leaves them all, and unticking it withdraws them all.

**Examples.** Staff edit Food pantry into Ushers and accept it.

- The Family leaves Ushers ticked: nothing changes.
- It also ticks Food pantry: Ushers stays accepted, and Food pantry is a new
  request To review. If Staff later undo the Edit, two requests for Food pantry
  show, and they ignore one.
- It unticks Ushers: the request is withdrawn, also when the campaign no longer
  offers Food pantry.
- ParishSoft now lists the Member in Food pantry, and the Family asks to leave it:
  that is a new request, and Ushers stays.

**One owner.** `responses/ministry_rule.py` holds the rule, a pure function for one
person, and `responses/ministry_requests.py` applies it. The database protects the
rows and judges nothing the rule decided (frozen file 0250): requests are never
deleted; only the Family's own response, while it is being stored, ends its
requests, in the same campaign, mode and rehearsal; who asked for what never
changes; a new request is in the answers and starts To review; a successor is for
the same person and Ministry; and a decided request the parish added, an Entered
one and a Confirmed one are never ended. Until then a check in the database judged
the answers a second time, and a Family lost its whole response wherever the two
differed. The application now makes that check after it applies the rule, and logs a
fault instead of refusing. If the database ever refuses a row all the same, the Family
[keeps the rest of its response](../background-processing/spec.md#a-response-kept-without-its-ministry-changes).
A "cannot participate" left checked after such a response asks now for the leaves that
never got a request.

**Proof.** `tests/stewardship/ministry_submit_model.py` searches every sequence of
steps a person's requests can take, to a depth, and every combination of a few
requests, with that same function. It judges each submit by the promises above,
from what the form showed and the Family sent. CI runs its quick search and replays
the issues' cases and random sequences over the real form in PostgreSQL, where the
rows must be the model's after every step, submits of an out-of-date form
([last Submit wins](../data/spec.md#last-submit-wins)) included. Run the full search by hand after any
change to the rule; the file says how.

### Requests of an ignored New Member

While Staff have Ignored a New Member the Family added, that person's Ministry
requests are **set aside** with them: it makes no sense to accept a request of
somebody the parish said no to (Administrator, 2026-12-16,
[#3307](https://github.com/epiphany40223/parishkit/issues/3307)).

- **Which.** Every request that stands, whether To review, accepted, edited or
  Ignored. Not one Entered in ParishSoft: that work is done, so it keeps its stage
  and its undo. Undoing that mark sets the request aside with the others.
- **Nobody decides one.** Not Staff nor a Ministry leader: no Accept, Edit, Ignore,
  Back to review, follow-up note or Entered by hand, on its row, in bulk, on its own
  page or with `pk-admin`. A decision from a page drawn earlier, or one that meets
  the Ignore, is refused whole, and the notice says "not recorded, this New Member is
  Ignored." or, for several, that none was recorded, with that reason.
  A repeat of a post that was recorded before the Ignore is no new decision: it gets
  the first one's notice again and writes nothing, as after a Member left
  ParishSoft (#3836). So does one on the request's own page: it answers as the first
  post did (#3841).
- **Where it shows.** It leaves To review and every other stage, the leaders' lists,
  By Ministry, the counts, every download but History's and the contact details a
  request shares.
  It is at History, at its own page and on the person's tab of the Family hub, each
  with "Set aside: this New Member is Ignored".
- **It comes back.** No request changes, so when the person is no longer Ignored each
  request is where it was, with the decision it had. That is when Staff undo the
  Ignore, or when the Family, on a form opened before it, sends other details for the
  person, which is a new change To review.
- **The Family.** A form drawn meanwhile leaves the person out, so its submit changes
  none of these requests (rule 5). On a form that still shows the person, removing
  them withdraws the requests (rule 6).

The Ignore dialog in Census changes says what happens to the requests. The rule is one
reading, `stewardship_ministry_request_set_aside_v1` (frozen file 0251), of the newest
change for the person in the request's campaign, mode and rehearsal. The lists, the
services and the two guards of a decision share it.

Rejected: closing the requests with the Ignore, which would need a record of what to
reopen; and leaving them To review, as first built.

### Taken back after it was entered

ParishSoft's stored value is only as new as the last refresh. When Staff have
entered a census answer since then, an answer equal to the stored value is not
"no change": ParishSoft probably holds the entered value, and the Family has
taken it back
([#3281](https://github.com/epiphany40223/parishkit/issues/3281)). Before
that issue such an answer made no row, and the next refresh confirmed the
value the Family no longer wanted.

**The rule.** An answer equal to ParishSoft's known value is a new change To
review when it takes back an *unread entry*: the newest change of that field
that Staff marked Entered by hand or an update run wrote, whose entered value
differs from the answer and which no refresh has read. A withdrawal stored
before this rule left no row, and is recorded at the Family's next submit if
its entry is still unread. The rule covers every field whose ParishSoft value the form reads: the
Member's fields, the home address and the email opt-out, for live and Testing
answers, and for a form Staff filled in through Open form.

An entry counts as unread until a refresh check of it confirms it or observes
its value, or a refresh stores its value on a later change of the field. A
removed value is stored as an empty text and read back as none: here they are
one value. A refresh that finds another value in place of one an update run
wrote settles it too (that change is then a Conflict), but not after Back to
review, since a change open again gets no refresh check.

A gender is compared as a word, as [everywhere](#refresh-checks): an entered
"Female" and an answer stored as ParishSoft's "F" are one value, so a Family
that leaves a right entry as drawn takes nothing back.

A mark Staff have since undone still counts, as for a
[pledge](#financial-stream), because the value may have been typed first. So
does an update run's value after Back to review, which writes nothing to
ParishSoft, one the run's preflight found there already, and one the run has
queued when a Family's response closes it, since the write may still land. A
change in a confirmed run that stopped before queueing it does not count, nor
does an update that failed.

The Family must have chosen to give the value up. A response that says a Member
moved or died gives no answer for the Member's other fields, and closes an open
change of them. After "still lives here" the form then shows ParishSoft's
values, which the Family did not choose. So after such a response, the Family's
latest change of the field decides:

- It was the entered one, or gave the entered value again: the value stands,
  whatever ParishSoft's values the form shows and the Family leaves.
- It was to another value: the Family gave the entered value up, so its next
  answer equal to ParishSoft's value takes it back, also when the form showed
  that answer. A withdrawal that the move or death closed comes back this way.

When Staff undid the mark after such a response, the form shows the entered value
again ([Family resubmission](#family-resubmission)). An answer equal to
ParishSoft's value is then the Family's choice, and takes it back.

**The two rows.**

- The entered change is replaced, so it is history: it stays Entered by hand,
  gets no refresh check, is never Confirmed and takes no undo. Its row says
  "Withdrawn by the Family after it was entered."
- The new change has the Family's last answer, no decision, and the same note
  with the entered value and what to do, until its own step: "Withdrawn by the
  Family after it was entered: Yes. Check ParishSoft and correct it if
  needed." The last sentence is left out once "ParishSoft already holds this
  value." shows, once the change is Ignored, and when a reviewer gave the
  entered value again. The page, the downloads, the Family hub and the review
  wizard show the same note. The Ignore dialog says "If ParishSoft still shows
  Yes, it stays there." The change is By hand whatever the field, because an
  update run writes only over the value the Family saw. Its Baseline is
  ParishSoft's stored value, so it equals the answer. It is replaced, kept and
  withdrawn by later answers as any change is.

| What happens next | What Staff see on the new change |
| --- | --- |
| No refresh yet | To review, with the note. It does not say that ParishSoft already holds the value, and the downloads leave ParishSoft now blank: nobody knows |
| A refresh that started before the answer reads the old value | The same: it may have read ParishSoft before the entry |
| A refresh reads the entered value | To review, with the note and ParishSoft now. Not a Conflict, since that value was expected, unless Staff edited the change |
| A refresh reads the old value | To review, with the note and "ParishSoft already holds this value." |
| A refresh reads a third value | To review, with the note and ParishSoft now |
| Staff Accept it | To enter by hand: they put the Family's value back in ParishSoft, mark it, and a refresh confirms it |
| Staff Ignore it | Ignored: the entered value stands, and the form shows ParishSoft's value |
| The Family submits the same answer again | No change (rule 1) |
| The Family answers with the entered value again | An ordinary change To review, which replaces it. Taking that back makes another |
| A refresh reads the entered value before the Family submits | The Submit is put onto the current form, where the old value is an ordinary change |

A change the parish added and entered is turned down in the same way
([What the reviewed form shows](#what-the-reviewed-form-shows)). Both rows then
say "Turned down by the Family after it was entered", since the change was
never the Family's.

A move, a death, a death date and a New Member have a rule of their own
([Reports taken back after they were entered](#reports-taken-back-after-they-were-entered)):
a form that takes one of these back sends no answer for it. Not covered: the
mailing address has no ParishSoft value to equal. A value a
refresh read is forgotten once a later refresh stores another one on the same
change, or when the Member was gone at that refresh and the change was closed:
an answer equal to a later value can then make a needless row. So, once, can a
gender that a refresh read before frozen file 0268, which left no check, and that
the parish then corrected before the next refresh. A withdrawal stored before
this rule, with the Member then said to be gone before the next answer, stays
unrecorded.

`stewardship_census_entry_taken_back_v1` (frozen files 0244, 0249 and 0268) is the one
reading of an unread entry: `responses/taken_back.py` makes the change from it, the
derived guard admits the change by it, and Census changes and the Timeline read
the note from it. The database admits the change and does not require it, so a
fault here can never refuse a Family's submit.

Rejected: putting the entered change itself back To review, which would give a
final change two meanings (entered for the old answer, undecided for the new
one) in every count, guard and undo; and a note on the entered change alone,
which nobody looking at To review would see.

### Reports taken back after they were entered

A Member moved out of the household, a Member deceased, a death date and a New
Member are *reports*: the form gives one or says nothing
([#3292](https://github.com/epiphany40223/parishkit/issues/3292)). Taking one
back therefore leaves no answer, and before that issue an entered one was
confirmed by the next refresh. A Member wrongly recorded as deceased, and put
right by the Family the same day, is the worst case.

| | Moved | Deceased | Death date | New Member |
| --- | --- | --- | --- | --- |
| The form sends | `moved_household: true` alone | `deceased_status: true` with the date or none | `death_date`, inside the death | the person's details, under a key the form made |
| Taken back, it sends | the Member's other fields ("still lives here") | those fields, or a move | those, or the death with a blank date | no such key |
| The change then says | No | No | nothing | nothing |
| Staff entered it by | making the Member inactive, or moving them to another Family | marking the Member deceased | typing the date | adding the Member |
| A refresh then reads | the Member is gone | the Member is deceased | the date | the Member, by the DUID Staff gave |
| The form then shows | the Member no more | the Member no more | the Member no more, if also deceased | the person as a current Member |

**The rule.** A response that leaves out a report takes it back when all of these
hold. It is then a new change To review, By hand, beside the entered one.

1. **The form showed the report.** A form that did not show it says nothing by
   leaving it out: the Member is not on the form; Staff ignored the report, so
   the form has the Member as ParishSoft does; or the New Member was entered
   before the form was drawn. A death date is shown only with the death. With a
   date Staff ignored, the form shows ParishSoft's own, if it has one, and
   blanking that one counts.
2. **The Family says the opposite.** A move is taken back by "still lives here",
   not by a death, which also says that the Member has left the household. A
   death is taken back by "still lives here" or by a move.
3. **Staff entered it and no refresh has read it.** A mark since undone counts,
   because the report may have been entered first. The exception is a death
   date: a Member with a date who is not marked deceased is still on the form,
   so a date Staff entered for the Family counts also after a refresh read it,
   while ParishSoft holds one.
4. **It is not taken back already.** The Family's newest change of the report, or
   a reviewer's date on it, is a report. Giving back the date ParishSoft holds
   withdraws the change that removed it.

A report that was never entered is withdrawn, as before. Giving another death
date is an ordinary change. An open death date goes with the death it came with.

**What Staff see.** Both changes, with the
[same notes](#taken-back-after-it-was-entered) in the same places. The change
that takes the report back is named for that wherever it is named, so that no
row, button, dialog or Timeline line reads as the report given again: "Deceased
(taken back by the Family)", the same after the other reports' names, and "New
Member (removed by the Family)". The entered
value is Yes, the date, or the New Member's name. The Family's answer reads No, a
blank date or "Removed by the Family". The Ignore dialog says what stays: "If
ParishSoft still shows this Member as deceased, that stays."

| What happens | What follows |
| --- | --- |
| No refresh since, or one that started before the answer | The note. Nothing is said of ParishSoft's value |
| A refresh reads the report | To review, with the note and ParishSoft now. The entered change is not confirmed. The Member is not on the Family's form, so the Family can say no more there, and its later responses leave the change as it is |
| A refresh reads the Member as before | "ParishSoft already holds this value." |
| Staff Accept it, put ParishSoft right and mark it | A refresh confirms a move, a death and a date. A New Member taken back asks for no DUID and is never confirmed: it stays at Entered by hand |
| Staff Ignore it | The entered report stands, and the form has the Member as ParishSoft does |
| The Family leaves its next form as drawn | No change. The form shows the Member as living here, or the death with a blank date |
| Staff give a removed death date another date (Edit) | The Edit stands, also while the death is taken back too, whether the form was drawn before or after it. Only a form that showed the Family that date, beside the death, can take it back |
| The Family gives the report again | An ordinary change To review, which replaces it. Taking that back makes another, while the entry is still unread |
| Moved and entered, then deceased | No note. The death is To review, and the form shows the death. "Still lives here" then takes both back |
| Moved, entered and taken back, then deceased | The change that took the move back is withdrawn, also when Staff had accepted it: nobody is asked to bring back a Member who has died. One that Staff ignored or entered stays. "Still lives here" then takes the move back again |
| Deceased and entered, then moved | The death has the note; the move is an ordinary change |

**When the Family cannot take it back.** Once a refresh has read a move or a
death, the Member is not on the form. From the moment a New Member is entered,
the form does not show their page, only that they are
[on the way](../parishioner-portal/spec.md#proposed-members); after the next
refresh it lists them as a current Member, whom the Family can report as
moved. In each case the Family can only write in Additional information or call
the parish, and Staff put ParishSoft right themselves.

A change the parish added is never one of these: census Add takes a death date,
which the form does not show.

`stewardship_census_report_taken_back_v1` (frozen file 0245) is the one reading
of the rule, used as the reading above is. The database admits the change and
does not require it. It lets the change stay open on later responses that still
do not give the report.

Known limits. A later response whose form was drawn before the reviewed form
shipped records nothing. A report taken back before this rule is recorded at the
Family's next submit, if its form still shows the report. A refresh makes no
check of an entered change once another replaced it, so a Member whom Staff put
back, without marking the change that asked for it, can get a needless note if
the Family reports and takes back the same thing again. When a death withdraws
the change that took a move back, and Staff then ignore the death, no change asks
them to undo the move; only the line on the entered move says that the Family
withdrew it. The same is so when Staff marked that change entered and undid the
mark before the death, and the Family then takes the death back: only the death
comes back. Help tells Staff to check the Member in both cases.

Rejected: one change for the whole Member, because Staff enter and mark the death
and its date separately; and a note when a death follows an entered move, because
it would ask Staff to bring back a Member who has died.

### Families see reviewed changes

Families see the reviewed result
([#1705](https://github.com/epiphany40223/parishkit/issues/1705),
[decision 9](#decisions)). There is no
setting, switch or `pk-admin` command for it: the Administrator dropped
the planned on/off setting on 2026-10-19, because Staff edit only to fix
errors or to make updates the Family asked for, so a changed value will not
confuse a Family. A Testing form shows the reviewed result of its own
rehearsal's answers the same way
([#3151](https://github.com/epiphany40223/parishkit/issues/3151)), so staff
can rehearse what a Family sees after a review. Before #3151 a Testing form
always showed the Family its own Testing answers.

No Family-facing explanation of reviewed values is needed, because the
Administrator's stated intent (2026-10-18) limits what Staff change in a
Family's submission to two kinds:

1. consistency fixes that a Family will not notice ("123 Main Street" →
   "123 Main St."); and
2. corrections the Family asked for (a typo in the pledge amount, the wrong
   Ministry selected).

So a Family that signs in again sees either what it typed, a value it
would not notice, or the correction it asked for. Ignored answers show the
baseline, as the [table](#one-working-change-set) says. Staff guidance on
Edit and Ignore states this intent
([Staff-facing text](#privacy-and-wording)); the form still
never names the reviewer or gives a reason.

- Codes and links are unaffected
  ([credentials and the submit path](#credentials-and-the-submit-path)).
- Rollback is fail-forward, as for every release
  ([Production upgrades](../operations/spec.md#production-upgrades)): a
  problem with the reviewed form is fixed in a new release, never by
  returning live forms to the earlier rule.

### Reviewed Family form

This is the design of
[#1705](https://github.com/epiphany40223/parishkit/issues/1705): what a
Family sees when it signs in again
([Families see reviewed changes](#families-see-reviewed-changes)), how the form
remembers what it showed, and how it ships. It builds on each stream's
stored decisions as their slices define them (census
[#1683](https://github.com/epiphany40223/parishkit/issues/1683), Ministry
[#1684](https://github.com/epiphany40223/parishkit/issues/1684),
Additional information and Limitations
[#1685](https://github.com/epiphany40223/parishkit/issues/1685), financial
[#1686](https://github.com/epiphany40223/parishkit/issues/1686) with
[#1704](https://github.com/epiphany40223/parishkit/issues/1704),
[#1747](https://github.com/epiphany40223/parishkit/issues/1747) and
[#1753](https://github.com/epiphany40223/parishkit/issues/1753), and the
refresh checks of
[#1689](https://github.com/epiphany40223/parishkit/issues/1689)) and
changes none of them before its last slice.

**One working change per item.** Every stream already keeps at most one
version of an item in force; the reviewed form makes that the only thing
a Family sees and answers. An item's identity is its stream's: one census
field of the Family or of one Member (a Member's moved, deceased and death
date answers included); one proposed Member, by the key the form gives it
when the Family adds it (a Member removed and added again gets a new key,
so it is a new item); one Ministry request, by the Member, the **Family's
own** Ministry and join or leave, as
[#1684](https://github.com/epiphany40223/parishkit/issues/1684) matches
requests (a request edited into another Ministry keeps the Family's
Ministry as its identity); one Family's pledge answer; one
Member's cannot-participate answer, the Family's cannot-attend answer, and
the Family's Additional information. A Family's resubmission either leaves
that one version as it is (rule 1) or replaces it (rules 2 and 3); it never
adds a second version beside it, and a reviewer's decision always applies
to the version in force. The Family form, the worklist and the stage
counts all read the same item, so they cannot disagree.

#### What the reviewed form shows

The [shown-value table](#one-working-change-set) applied to each stream.
"Decided" means Accepted, Accepted (edited) or Added by the parish, at any
later stage short of Confirmed; "carried-forward" is the reviewer's value
when there is one, else the Family's.

| Stream | Decided | Ignored | Confirmed |
| --- | --- | --- | --- |
| Census field | the carried-forward value in the field, marked changed | the current ParishSoft value, unmarked; for a Family field ParishSoft has no value for, the Family's own latest answer, unmarked | the current ParishSoft value, unmarked |
| Member moved, deceased, death date | the Member in that state, as the form shows it today, Entered by hand and Updated included | the Member as ParishSoft has them | the Member as ParishSoft has them |
| Proposed Member | the Member's page with the carried-forward names and details, until Entered by hand; then a line that the person is on the way ([Proposed Members](../parishioner-portal/spec.md#proposed-members)) until a refresh lists the Member | not shown; its absence from the submit is rule 1 (it stays Ignored), and a Member added again has a new key, so it is a new item | a current Member, as ParishSoft has them |
| Ministry join | the carried-forward Ministry selected and listed under "[Joining for …:](../parishioner-portal/spec.md#whose-ministries-they-are)" (a join added by the parish too, [below](#what-the-reviewed-form-shows)) | not selected | a current Ministry, "Continue"; a New Member's stays selected ([Refresh checks](#refresh-checks)) |
| Ministry leave | "Stop" selected, in the attention colour (a leave added by the parish too, below) | "Continue" | not listed (no longer a current Ministry) |
| Pledge | the carried-forward annual pledge, frequency and share methods (the reviewer's when the Edit changed them, [#2177](https://github.com/epiphany40223/parishkit/issues/2177)), with the Family's own Cannot contribute answer | the Family's own latest answer | the carried-forward answer (ParishSoft holds its amount) |
| Cannot participate, cannot attend | the Family's own answer | the Family's own answer | (not confirmable) |
| Additional information | the Family's own text | the Family's own text | (not confirmable) |

To review and Conflict items show the Family's own latest answer in every
stream, as the table above says. Notes on the table:

- **Ignored where no baseline can be shown.** A pledge must be answered and
  its baseline (usually no ParishSoft pledge) is not an answer the form can
  prefill; cannot participate, cannot attend and Additional information
  record what the Family said, have no baseline and no Edit, and Ignore on
  them means "no action needed", not "wrong". So each shows the
  Family's own latest answer, unmarked. Rule 1 keeps such an item Ignored
  when the Family leaves it, so showing it does not reopen it. A census
  field gains a shown baseline once the form can show one, as the home
  address
  ([#3257](https://github.com/epiphany40223/parishkit/issues/3257)) and the
  email opt-out
  ([#3273](https://github.com/epiphany40223/parishkit/issues/3273)) have.
- **A home address's country**
  ([#3270](https://github.com/epiphany40223/parishkit/issues/3270)).
  ParishSoft has no country, so its address alone would ask a Family
  abroad again at every visit, and each answer would be a change with
  nothing for Staff to enter. So a Confirmed or Ignored home address change
  still shows its carried-forward address (for an Ignored one, the
  Family's), unmarked, while ParishSoft's address differs from it only in
  the country by the census comparison, or, where it doesn't read as a US
  address, also in
  [another spelling](#refresh-checks)
  ([#4361](https://github.com/epiphany40223/parishkit/issues/4361)), so the
  form keeps the Family's own. It is then a shown item like any
  other: left as shown it makes no change (rule 1), and another country is
  a change To review. Once ParishSoft holds any other address, one that
  gained a ZIP+4 included, the form shows that one, and asks for its country
  unless it reads as a US address. An Entered by hand one is unmarked on the
  same terms. Only the Family's newest change of the address counts, and not
  once its last response gave another answer. An address in ParishSoft that
  reads as a US one needs no country from the Family: it shows United States
  when the change is Ignored, or once the Family has set it back to United
  States, also over a country that Staff edited. Rejected: calling a
  change of the country alone Confirmed once Staff had seen it, because the
  form would still ask at every visit.
- **An edited pledge set to $0.00** shows a zero pledge, so the frequency
  and share methods are hidden and cleared as the Family form already does
  for a zero pledge; the shown value is compared in that cleared form.
- **A Ministry request edited into another Ministry** draws the request's
  action on the carried-forward Ministry, and that choice maps back to the
  request. Leaving it as shown is rule 1. Selecting the Family's original
  Ministry as well makes a new request for it, and the edited one stays
  ([Ministry requests at a submit](#ministry-requests-at-a-submit)). If the
  roster makes the edited request impossible to draw (a leave of a Ministry the
  Member is not in, a join of one the Member is already in), the form shows the
  roster state, records no shown item for it, and it is not presented (rule 5).
- **A Ministry join or leave added by the parish** is shown as any join
  (selected and listed under "Joining for …:") or leave ("Stop"
  selected), with the same marker. Undoing it on the form
  is not a withdrawal (rule 3 does not apply to an Added item): the request
  keeps its decision and its row says "Family unticked" (a join) or "Family
  chose to continue" (a leave) with the date, as "Family asked again" does,
  so Staff see it and can use Back to review and Ignore to drop it
  ([Reviewed stage](#reviewed-stage)). A change the parish added stays
  parish work until Staff decide: one sent back to To review is shown the
  same way and is not withdrawn by an untick either, and one Staff ignored
  is shown as the roster has it, so the Family choosing it again makes a
  new request of its own, To review, which the lists show in its place;
  the Ignored one is not replaced and is listed under History. If Staff undid
  that Ignore while the form was open, the parish's request stands for the
  choice, and no second one is made
  ([#2173](https://github.com/epiphany40223/parishkit/issues/2173)).
- **A moved, deceased or death-date request already entered** (Entered by
  hand or Updated in ParishSoft, not yet Confirmed) is presented in its
  state on the reviewed form, and an unchanged resubmission is rule 1. This
  differs from the rule before the reviewed form, where an entered terminal request is no
  longer presented and asking again makes a new request
  ([#1683](https://github.com/epiphany40223/parishkit/issues/1683)), because
  the reviewed form shows the Family the carried-forward state. A Member
  reported as moved, then as deceased, while the move is entered has both: the
  form shows the one the Family gave last
  ([#3292](https://github.com/epiphany40223/parishkit/issues/3292)). Once the
  Family
  [takes the report back](#reports-taken-back-after-they-were-entered), the form
  shows the Member as living here.
- **Cannot participate and Cannot contribute.** Unchecking either restores
  the shown values of the answers it hides, not the Family's older ones.
- **Cannot participate, when the latest response has no answer for the person**
  ([#3491](https://github.com/epiphany40223/parishkit/issues/3491)): ParishSoft
  did not list them then, or the Family had reported them as moved or deceased.
  The box shows the newest answer that an earlier response of the same mode and
  rehearsal gives for them, as the Ministry leaders'
  [contact rule](../reports/spec.md#ministry-change-summary) does. So an answer
  that [Limitations](../reports/spec.md#limitations) dropped after a report is
  listed again only once the Family submits the box still checked. A No that
  [nobody was asked for](../data/spec.md#last-submit-wins) is passed over. A
  Member the Family added and the ParishSoft Member a refresh linked them to are
  one person, and the newer of their answers shows; the contact rule is stricter
  there and withholds while the last answer for either of the two is Yes. Shown
  checked, each current Ministry stops, on the page and in Review. Left checked, it
  asks for no leave again that Staff decided
  ([rule 1](#ministry-requests-at-a-submit)); one withdrawn since, as by a report
  that the Member moved, is asked again.
- **A census change added by the parish**
  ([census Add](../reports/spec.md#census-add),
  [#1710](https://github.com/epiphany40223/parishkit/issues/1710)) is
  drawn in its field as the field's value, editable like any other value,
  marked changed where it differs from ParishSoft's, with an "Added by the
  parish" badge directly under the field (under the address fields for a
  Family address) for as long as the field is drawn with it
  ([#2008](https://github.com/epiphany40223/parishkit/issues/2008); the
  design the Administrator chose on 2026-10-22, which replaced a read-only
  line under the field). The form records it as a shown item of its own
  ([Shown items](#shown-items)). Only a Member's ordinary fields and the
  home address take one, the fields census Add offers but a
  death date. A mailing address Staff added before census Add stopped
  offering one ([#3274](https://github.com/epiphany40223/parishkit/issues/3274))
  is not on the form: it has no shown item, and no response changes it. A
  field shows its addition while it stands: its open one (To enter by hand; a field has at most one), or, when it has none, its newest
  Entered by hand one while ParishSoft still has the value it had when the
  change was added; once ParishSoft's value changes the field shows
  ParishSoft's. A withdrawn addition is never shown, so Withdraw (or
  Accept of the Family's own change of the field, which withdraws an open
  addition, #2041) returns the field to what it would otherwise show. A Family change of the
  field that is not Ignored and is newer than the addition, whatever its
  stage (Confirmed included, which records no shown item of its own but for a
  home address's country), or
  still open (a change reopened before Back to review was refused for it,
  [census Add](../reports/spec.md#census-add)), is shown instead, as the
  table says (the Family's later answer); an Ignored change the addition
  was added in place of keeps its own shown item.
  - **Submitted unchanged.** An answer equal to the added value by the
    field's canonical comparison leaves it as shown (rule 1): no new Family
    change; the addition stays as Staff left it, and an earlier change of
    the field stays as it is (an Ignored one stays Ignored).
  - **Edited.** Any other answer is an ordinary Family change of the field
    and goes to review (the Administrator's decision 2 on
    [#2008](https://github.com/epiphany40223/parishkit/issues/2008)): always
    a new change To review, even when it is ParishSoft's value or the value
    of the Ignored change the addition was added in place of, so Staff see
    that the Family turned the added value down. It replaces an open
    earlier change of the field (the Ignored one included), as rule 2 does.
    The addition is left as it is, and Staff decide between them in the
    census list, whose open addition says the Family has an open change of
    this field too ([census Add](../reports/spec.md#census-add)).
  - **While the form is open.** An addition withdrawn after the form was
    drawn makes the form out of date, and its submit is put onto the current
    form ([Reviewed form concurrency](#reviewed-form-concurrency)); one
    Entered by hand meanwhile is still left as shown.
  - A Testing form shows the additions made in its own rehearsal.

#### Shown items

When a form is drawn as the reviewed form, the form's
[baseline reference](../data/spec.md#submission-concurrency)
(`FamilyFormBaseline`) records, beside today's version references:

- `reviewed_view`: true, drawn as the reviewed form (false for every form
  drawn before the release with #1705's last slice, for every Testing form
  drawn before #3151's third slice, and for every baseline made before the
  column), so the submit knows which
  rule judges the form; and
- `shown_items`: one entry per census, Ministry or pledge item in force for
  the Family, the pledge always included, Confirmed or not; a census or
  Ministry item that is Confirmed, withdrawn or replaced has none, since
  the form shows the plain baseline for it (but for a home address's
  [country](#what-the-reviewed-form-shows)). A Ministry request has one only if
  the form draws it, so an Ignored one has none, nor has any request of a person
  the form lacks. Each entry holds the stream,
  the item's identity, the stream's item version (the one the
  [worklist's concurrency check](#concurrency) already uses), the immutable
  decision row in force (or none), and which value was shown (the Family's
  answer, the reviewer's value, or the baseline). A census field with a
  standing change the parish added has one more entry, naming the
  addition, whose shown value is the added value
  ([What the reviewed form shows](#what-the-reviewed-form-shows)). Cannot participate,
  cannot attend and Additional information record no entries: their shown
  value is always the Family's own answer, which its responses hold.

No value is copied: the shown value is read back from the immutable rows
the entry names (the Family's submitted answer, the decision row's
reviewer's value, the baseline in the snapshot the form already pins), by
the same function that drew the form. On a successful submit both fields
are copied, unchanged, to the immutable `Submission`, in the transaction
that already moves the baseline's pins to it, so every stream can read
what the response's form showed. The migration that adds the four columns
is additive (`reviewed_view` not null, false by default; `shown_items`
nullable) and changes no existing row, so every existing baseline and
Submission reads as not drawn as the reviewed form.

The submit then applies [the reviewed rule](#family-resubmission). A form with
`reviewed_view` false did not record what it showed, so its submit gets a fresh
form to review ([Reviewed form concurrency](#reviewed-form-concurrency)). For
each item:

- census and Ministry make no new row for an unchanged item; the census
  completeness check in the database admits that absence only when the
  response's answer equals the shown value by the stream's canonical
  comparison;
- the pledge stage's selection treats a later response as unchanged, in
  every stage (Confirmed included), when its `shown_items` entry says the
  pledge was shown and its answer equals the shown value (an edited pledge
  sent back as shown). When the form showed no reviewer's value, a response
  that equals the decided response's answer is unchanged too. After a form that
  showed one, that answer is the Family putting its own pledge back, and it
  reopens the pledge as any other change does, whichever Edit the form showed;
  only an accepted pledge stands, since it is that answer
  ([#4371](https://github.com/epiphany40223/parishkit/issues/4371)). A decision
  made on such a response is in force. #1753's submit-time placement applies only
  to a pledge that is changed by this test;
- cannot participate, cannot attend and Additional information show the
  Family's own answer in every stage, so their earlier comparison is
  already the reviewed one and they change nothing.

#### Reviewed form concurrency

- **A decision while the form is open** is kept for an item the Family did
  not change (rule 1) and replaced for one it did (rule 2). The submit
  never refuses for it, nor for a decision undone while the form is open.

A form that is out of date when it is submitted is put onto the current form
and accepted: the last page submitted wins
([last Submit wins](../data/spec.md#last-submit-wins), #3371, which says what
comes from the page and what keeps its newer value). The server draws the old
form again as it was drawn and issues a fresh baseline, and the response is
judged against the fresh baseline's shown items by rules 1 and 2. For a Ministry
request those record what the submitted page itself showed, whatever Staff
decided since (`reviewed.page_entry`); one the Family made on another device
since the page was drawn counts as shown with the Family's own choice. If the
Family's giving changed too, or another device submitted, the fresh form shows an
Edit made since the page was drawn, so the Family's own pledge, left alone on that
page, goes To review once: a needless look rather than a Family that is not heard
([#4371](https://github.com/epiphany40223/parishkit/issues/4371)).
Nobody sees that baseline, so it has the creation time of the form it replaces
and the Timeline shows one opening.

- **A mark that changes whom a form without the census has**
  ([#3336](https://github.com/epiphany40223/parishkit/issues/3336)) makes the
  form out of date. A Member reported moved or deceased is left out of such a
  form while the report is open, and is on it again once Staff mark the report
  Entered by hand. So when Staff mark it, or undo the mark, while the form is
  open, the submit is put onto the current form, and the Family is told when it
  had changed the answers of a person that form leaves out. A live
  campaign cannot turn the census off, so only Testing can meet this. A form
  with the census says itself who moved or died, and is accepted.
- **A refresh while the form is open** that changes a relevant ParishSoft
  value (including one that Confirms an item or finds a Conflict) makes the
  form out of date. The fresh baseline carries over the old shown item of
  every census item and pledge whose relevant ParishSoft inputs did not change,
  so an untouched field keeps the value the Family saw, even if a decision was
  recorded meanwhile (rule 1 then keeps the newer decision). Only the affected
  fields take fresh shown values. A field the Family left as shown takes ParishSoft's
  new value, so it never becomes a change that would undo it.
- **A change the parish added, withdrawn while the form is open**
  (Withdraw, or Accept of the Family's own change of the field, #2041), makes
  the form out of date too, so the Family never sends a value Staff took back
  as if it were still the parish's: the fresh form draws the field without it,
  and a field the Family left as shown takes that value. An edit the Family
  made to the field counts. One Entered by hand meanwhile changes nothing.
- **Another session's submission** advances the Family's effective version
  and makes the form out of date: the later Submit is accepted and becomes the
  Family's current response. Its answers are its own, whole; the records it
  left alone keep the earlier response's changes, with their rows and
  decisions.
- **A form drawn before the reviewed form** (`reviewed_view` false) is out of
  date too ([#3307](https://github.com/epiphany40223/parishkit/issues/3307)).
  Until then it was judged by
  [the rule before the reviewed form](#resubmission-before-the-reviewed-form),
  which its stored responses still follow.
- **A form open across the deploy of one rule for Ministry requests** (#3307) has
  entries of the same shape and is judged by that rule. Its entries of Ignored
  requests, and of people it lacked, show nothing.

#### Privacy and wording

- The form payload for an item carries only what it carries today: the
  value and the changed and conflict markers, and, on a census field,
  whether the value is a change the parish added (`added`, true or false;
  [What the reviewed form shows](#what-the-reviewed-form-shows)). It never
  carries the stage, the decision, a note, a reviewer's or Ministry
  leader's name or role, a decision time, a refresh outcome or any mention
  of ParishSoft, and the Family pages render none of them; "Added by the
  parish" appears only as that badge's words. A test lists the payload's
  keys per field and fails on any other, and scans the rendered pages for
  the pipeline's words.
- No new Family-facing text but the parish-added census badge above: the
  existing marker ("Your updated value"),
  Ministry lists, Review page, welcome notice, Thank You page and receipt
  are unchanged, because the Administrator's stated intent limits Staff
  changes to consistency fixes and corrections the Family asked for
  ([Families see reviewed changes](#families-see-reviewed-changes)). The
  receipt still carries no answer values.
- Staff-facing text, always present from the release with #1705's last
  slice (it ships in the same slice that turns the reviewed form on, so it
  is never shown while untrue): each census, Ministry and financial
  worklist's page help adds, in these words: "A Family that signs in again
  sees the values you accepted, edited or added, and, for a change you
  ignored, ParishSoft's value where the form can show it, otherwise the
  Family's own answer. Edit a Family's answer only to make it consistent
  (for example "St." for "Street") or to make a correction the Family asked
  for." The Ministry page help also says that a Family undoing a request
  the parish added, or one already Entered by hand, leaves it decided with
  "Family unticked" or "Family chose to continue" on its row, and how to find
  and settle such a row once it is entered, since Home and the menu don't count it
  ([#4083](https://github.com/epiphany40223/parishkit/issues/4083)). Each of these
  worklists' page help is its help topic (`census-changes`,
  `ministry-requests` and `pledges`), since its About this page went
  ([#3196](https://github.com/epiphany40223/parishkit/issues/3196)). The
  Pledges help also allows an Edit that takes out a duplicate pledge
  ([#4030](https://github.com/epiphany40223/parishkit/issues/4030)). The Edit,
  Add and Ignore dialogs add one sentence: Edit (every stream) "The Family
  will see this value the next time it signs in."; Ministry Add "The Family
  will see it chosen the next time it signs in: a join as selected, a leave
  as Stop. If the Family undoes it, this row will say so."
  (one dialog takes both a join and a leave, so one sentence covers both);
  and Ignore, on Ministry requests and on a Member's census fields and
  requests, whose ParishSoft value the form shows, "The Family will see
  ParishSoft's value the next time it signs in." Census Add: "The Family
  will see this value on its form, marked Added by the parish, the next
  time it signs in." ([What the reviewed form shows](#what-the-reviewed-form-shows)).
  The home address and the email opt-out say it too, where ParishSoft's
  value was read. Ignore on a mailing address or a New Member says nothing
  either, as the form leaves both out. Edit on a mailing address says
  instead "The Family form no longer asks for this, so the Family will not
  see the value.", and Withdraw of an added one does not mention the Family
  ([#3274](https://github.com/epiphany40223/parishkit/issues/3274)).
- Open form shows Staff the same reviewed form, with the same rules, and
  records the Staff member as the actor, as today.

#### Reviewed form accessibility

The reviewed form adds no control or page, and one message only: the
parish-added census badge, text that names its meaning (never colour
alone), drawn with the field when the form is drawn and named by the
field's description (each address control's and the address fieldset's for an address), so it never
appears, disappears or moves while the Family works, typing included. A shown value uses
the same field, the same programmatic state (a selected Ministry is a
checked control, "Stop" the selected choice) and the same
non-colour change marker (icon and text label) as a Family's own answer,
so assistive technology reads a reviewed value exactly as it reads one the
Family typed. Nothing appears, disappears or moves while the Family works
([no layout shift](../ui-conventions/spec.md#no-layout-shift)), and the
form's existing keyboard, focus and accessible-name checks run on a reviewed form too.

#### Credentials and the submit path

- No Family code or link is created, revoked, rotated, reissued or
  re-sent; no slice and no migration touches a credential or session.
- The submit stays one transaction under today's locks and lock order,
  with today's validation, refusals, receipt outbox and fact hint. The
  reviewed rule only changes which comparison value each stream's existing
  derivation uses, and reads only Family-scoped rows already locked by the
  work order; there is no provider call.
- Before the last slice, the Family form, its payload and the submit's
  outcomes are unchanged: each of slices 1 to 5 proves it with a render and
  payload comparison against the base. Every slice, the last included,
  keeps the baseline reference's dependency projection and token, so a form
  open across any of their deploys submits without a stale-form refusal.

#### Reviewed form delivery

Small pull requests after every Staff and leader slice. Slice 1 shipped
alone (#1779); slices 2 to 6 ship together in one pull request, since
slices 2 to 5 draw nothing on their own, with each slice's tests as listed.
Slices 1 to 5
build the reviewed form without drawing it for a Family: each stream's
reader and reviewed derivation is called only by tests until slice 6
connects the live form and the submit to them; slice 2's recording of
`shown_items` likewise runs at a live baseline issue only from slice 6, and
slice 3's and 4's relaxed completeness checks admit an absence only where
a shown item exists, so they are inert while every live form records none.
There is no setting
([Families see reviewed changes](#families-see-reviewed-changes)), so
nothing a Family sees changes, and no form records `reviewed_view` true,
until the release with slice 6 deploys. Rollback is fail-forward: a
problem found after that deploy is fixed in a new release.

1. **Shown-items storage.** The additive migration for `reviewed_view` and
   `shown_items` on `FamilyFormBaseline` and `Submission`, with a
   self-verifying SQL block, and the submit copying them. Nothing sets them
   yet. Needs only #1709's base. Tests: the migration's DO block, the copy
   on submit, and a render and payload comparison showing the Family form
   unchanged.
2. **Shown-value function.** One shared `pipeline.shown_value` (stage and
   stream to which value is shown and whether it is marked), unit tested as
   a table mirroring the [shown-value table](#one-working-change-set) and
   the [per-stream table](#what-the-reviewed-form-shows), and the shared
   recording of `shown_items` at baseline issue, driven by per-stream
   readers that slices 3 to 5 add. It needs the stages it names, so it
   follows #1683, #1684, #1685, #1686 (with #1704, #1747 and #1753), #1688
   and #1689. Tests: the unit tables; a PostgreSQL test that a Testing form
   records nothing; a render and payload comparison showing the live Family
   form unchanged.
3. **Census.** The census reader; the census reviewed draw from the working
   change set (the
   [Effective-value merge](../data/spec.md#effective-value-merge) gains its
   reviewed form); the census reviewed derivation compares with the shown
   value; a forward migration lets the completeness check admit an
   unchanged item's absence. Needs slice 2. Tests (PostgreSQL), calling the
   reviewed draw and derivation directly, since slice 6 connects them:
   every census stage times unchanged, changed, set back to ParishSoft's
   value and new; Ignored left as shown stays Ignored; an entered terminal
   request left as shown; a decision recorded while the form is open kept
   for an untouched field; a form with `reviewed_view` false judged by the
   earlier rule and one with it true by the reviewed rule; a refresh while
   open keeping an untouched field's shown value; the live Family payload
   byte-identical to the base; the form-load and submit query counts.
4. **Ministry.** The Ministry reader; reviewed choices drawn from the
   working change set (edited and added requests included); the reviewed
   derivation compares with the shown selection; completeness check as for
   census. Needs slice 2. Tests as for census, plus an edited request left
   as shown, unselected, and with its original Ministry selected (rule 2 on
   the same request); an added join unticked ("Family unticked", decision
   kept); an added leave switched to continue ("Family chose to continue",
   decision kept).
5. **Financial.** The pledge reader; the reviewed pledge drawn from the
   working change set; the pledge stage selection reads `shown_items` in
   every stage; #1753's submit-time placement only for a changed pledge.
   Needs slice 2. Tests: every pledge stage, Confirmed included, times
   unchanged, changed and edited to zero; a Confirmed edited pledge
   resubmitted unchanged stays Confirmed; the share methods kept; a refresh
   check after an unchanged resubmission still counting; the live Family
   payload byte-identical to the base.
6. **Turn on the reviewed form, Staff wording and browser coverage.** The
   live Family form (and Open form) draws the reviewed form and records
   `shown_items` with `reviewed_view` true, and the submit judges each form
   by its `reviewed_view`; a Testing form is unchanged. The page help and
   dialog sentences above, always present from this release. Browser tests
   in Chromium, Firefox and WebKit of a reviewed form (shown values,
   markers, Ministry lists, Review page, unchanged resubmission); the
   privacy test of the payload keys and rendered words; a pk-local
   checklist for the Administrator, who approves this release's deploy as
   for any other. Needs slices 3 to 5. Tests also cover a form drawn before
   the release (`reviewed_view` false) submitted after it, judged by the
   earlier rule without a refusal, and one put onto the current form after
   the release (it was out of date) still showing the Family's own answers and
   judged by the earlier rule; a Testing form showing its
   own Testing answers; and that no credential is touched.

#### Reviewed form implementation

How the design above is built (`responses/reviewed.py` and each stream's
derivation), where the design leaves a choice:

- **Entries.** A census entry is `{stream: "census", entity, key, field,
  item, version, decision, shown}`: the change (`item`, a
  `ProposedChange`) at its version, the `ProposalReview` whose Edit set a
  reviewer's value (`decision`, found on the change or, for a value carried
  to a same-answer successor before the reviewed form, on the change it
  replaced), and `shown` (`family`, `reviewer` or `baseline`). A change
  the parish added has an entry of the same shape with `shown` `parish`,
  whose `item` is the `CensusAddition` and whose `version` and `decision`
  are null; a field may then have two entries (the addition and the
  Ignored change it replaced), and the form draws the addition's. A Ministry
  entry names the request, the Family's own Ministry and action, and, for an
  Edit, the `MinistryWorkflowRevision` that carried another Ministry
  forward. The pledge entry names the Family's current live response and,
  for an edited pledge, the `PledgeReview` in force. Entries are sorted by
  stream and identity. A form drawn as the reviewed form records an empty
  array when nothing is in force.
- **Stages.** Each entry's stage is read as the stream's worklist reads it:
  a census change by `census_placement` with its latest refresh check, a
  Ministry request by its workflow, roster tick and refresh check, the
  pledge by the pledge stage selection. `pipeline.shown_value` maps the
  stage to the shown value; a reviewer's value with no review row to read
  it back from shows the Family's answer.
- **Read back.** The submit compares each answer with the entry's value by
  the stream's canonical comparison (`reviewed.left_as_shown`); an Ignored
  census entry shown as the baseline reads the baseline from the form's own
  snapshot. Census and Ministry rule 1 make no row; the next form finds the
  change kept on its earlier response through the response's shown items
  (`effective.proposal_index`), and every Ministry request nobody has closed
  (`reviewed.standing_requests`).
- **Refresh while open.** The fresh form keeps the earlier entry of each
  item whose relevant inputs did not change (a census field's ParishSoft
  value, a Member's roster and the offered Ministries, the pledge's
  financial inputs), and only while the Family's response it answers is
  still the latest; otherwise it takes fresh entries. The census entries are
  settled first: they say which people the form has, and so whose Ministry
  requests it draws.
- **Ministry withdrawal and replacement** follow
  [Ministry requests at a submit](#ministry-requests-at-a-submit). A request the
  Family closed is replaced when the same response makes one for the person and
  its own Ministry, else withdrawn. It keeps no outcome or Edit on its row, as the
  table requires (its revisions keep the decision's history).
- **Pledge.** The pledge stage selection treats a response that sent back
  an edited pledge as shown as unchanged. Its row's Family's answer then
  shows what the response sent (the reviewer's amount), since the stream's
  item is the Family's current response; the Reviewer's value stays beside
  it. If the Edit is then undone, the row has the reviewer's amount alone, as the
  Family's answer: the pledge that the Edit replaced is on its
  [Timeline line](../reports/spec.md#timeline-review-lines), and nothing brings it
  back by itself, since the Family has sent the newer amount since
  ([#4374](https://github.com/epiphany40223/parishkit/issues/4374)).
- **Database.** Frozen files 0153 (census: the derived guard and the
  submission completeness check), 0154 (Ministry: the request guard, replaced
  by 0250's, and a completeness check that 0250 dropped) and 0155 (the pledge item selection), each
  with a self-verifying block. A response not drawn as the reviewed form
  takes exactly the earlier paths, except that it may follow one that was:
  a change that response showed and left as shown (the Family's answer, a
  reviewer's Edit, or the baseline of an Ignored change) stays on its
  earlier response, and the census guard finds it as `proposal_index` does,
  as the predecessor whose decision a same answer carries and as the change
  a new answer supersedes or a set-back withdraws (frozen file 0163,
  [#1909](https://github.com/epiphany40223/parishkit/issues/1909)). Frozen
  file 0170 ([#2008](https://github.com/epiphany40223/parishkit/issues/2008))
  lets the submission completeness check admit an answer left as a shown
  change the parish added: no row for it, and an earlier open change of
  that field left as it is, only while the entry names this Family's
  addition for that field, not withdrawn, with that value. Under the same
  entry any other answer must have its row, and the derived guard admits
  that row even where its value is ParishSoft's (an edited added value is
  always a change To review, [What the reviewed form shows](#what-the-reviewed-form-shows)).

#### Reviewed form decisions

The Administrator settled these on
[#1705](https://github.com/epiphany40223/parishkit/issues/1705) on
2026-10-19. The numbers are those of the questions posted there.

1. **Ignored with no showable baseline** (a pledge, cannot participate,
   cannot attend, Additional information; until #3257 the home address,
   until #3273 the email opt-out, and until #3274, which took it off the
   form, the mailing address too):
   **confirmed:** show the Family's own latest answer, unmarked.
   *Rejected:* show the field empty, which would force a Family to retype a
   required pledge and would read a cleared answer as a withdrawal.
2. *Removed:* where an on/off switch would live. The Administrator dropped
   the switch ([Families see reviewed changes](#families-see-reviewed-changes)).
3. **Testing mode:** a Testing form shows the reviewed result of its own
   rehearsal's answers, as a live form does (the Administrator, 2026-12-12,
   [#3151](https://github.com/epiphany40223/parishkit/issues/3151)). This
   replaced "only live forms show the reviewed result", confirmed while
   Testing responses never entered the pipeline.
4. **The change marker's label for a reviewer's value:** **confirmed:** keep
   "Your updated value". *Rejected:* a neutral "Updated value" on every
   marker, which changes the form for every Family.
5. **An ignored leave** (a leader recorded "Stayed in the Ministry"):
   **confirmed:** show "Continue", the parish's decision,
   in line with the Administrator's intent that Staff change only what the
   Family asked for.
6. *Removed:* switching the setting off after on. With no switch, rollback
   is fail-forward.
7. **Staff wording:** the page help with the Administrator's intent and one
   dialog sentence, as above, always present from the release with the last
   slice (the default stands; no answer was given). *Rejected:* page help
   only.
8. **A Ministry join or leave added by the parish:** **confirmed:** show it
   as any join or leave with the usual marker, and treat the Family undoing
   it as "Family unticked" or "Family chose to continue" on the request,
   keeping its decision, never a withdrawal. *Rejected:* do not present
   Added requests (the Family then never sees parish work it may have asked
   for by phone), or let an untick withdraw it (parish work could disappear
   without a Staff decision).

## Baseline refresh re-evaluation

Every promoted refresh re-evaluates every open item of a ParishSoft-backed
stream against the new baseline, in the promotion transaction, as
[refresh reconciliation](../data/spec.md#parishsoft-refresh-reconciliation)
already does for census proposals and Ministry requests. For each item it
compares the refreshed baseline value **R** with two stored values:

- **A**, the baseline value the item was answered against (the ParishSoft
  value when the Family submitted this version, or when Staff added it), and
- **C**, the item's carried-forward value: the reviewer's value if Edited or
  Added, else the Family's answer (for a To review item, the Family's
  answer).

The rules, in order:

1. **R = C after the processing step: Confirmed.** An item that is
   Updated in ParishSoft, Entered by hand or Entered incorrectly becomes
   Confirmed when the refresh finds ParishSoft holding the change. This is
   how a by-hand entry and an update are confirmed. Items go through the
   phases in order (Administrator, 2026-10-21,
   [#1890](https://github.com/epiphany40223/parishkit/issues/1890)):
   review, then update, enter by hand or handle, then confirm. So a refresh
   never confirms an item straight from To review, Conflict, Ready to update
   or To enter by hand, even when ParishSoft already holds the new value
   because someone changed it there separately. Such an item keeps its
   stage (a Conflict returns to the stage its decision gives, as when R
   is back at A). Its row says "ParishSoft already holds this value." under
   its stage, so the reviewer can Accept quickly and Staff know there is
   nothing to type. A pledge's words differ, since only its amount is compared
   ([Financial stream](#financial-stream)). A Ready to update item ParishSoft
   already holds is carried by the update run without a write
   ([automatic update](#automatic-update)); a To enter by hand one is marked
   Entered by hand as usual, with nothing to type, and the next refresh
   confirms it. A census change accepted over a Conflict (Use the Family's
   value anyway) that ParishSoft then catches up with keeps its approval
   and stage too: a new ParishSoft value otherwise sends such an approval
   back to To review, because the accepted ParishSoft value it rests on is
   stale, but with ParishSoft holding the change nothing is left to write
   ([automatic census review](../reports/spec.md#automatic-census-review)). Rejected: auto-accepting such an item (recording an Accept
   for the reviewer, a decision nobody made) and keeping the shortcut for
   To review alone (it still skips review). An Ignored item is not
   re-evaluated by this rule: R = C on an Ignored item is recorded as
   "ParishSoft now matches the Family's answer" (a pledge has
   [its own words](#financial-stream)) for the reviewer, and the
   item stays Ignored. Items a refresh confirmed straight from review
   before #1890 ("Already in ParishSoft", with no reviewer, and Ministry
   requests the refresh resolved) stay as they are: no migration rewrites
   them, and Production held none. A pledge's stage is derived from its
   checks, not stored, so such a pledge reads To review again, saying
   ParishSoft already holds it.
2. **R = A: unchanged.** Nothing happened in ParishSoft; the item stays where
   it is. For an item marked Entered by hand (or Entered incorrectly), rules
   2 and 3 compare R with the value recorded at the mark instead of A
   (normally the two are equal), so an item re-marked over an incorrect
   value is not reported again until ParishSoft changes. An item marked
   Entered by hand that a configurable number of full refreshes (default
   two) still finds at that value is flagged **Not seen in ParishSoft** on
   its stream's report, without changing its stage, so a missed entry is
   noticed. An **Updated in ParishSoft** item found back at A is the
   exception: the write was undone in ParishSoft, so it becomes a
   **Conflict** as in rule 3.
3. **R differs from both A and C**:
   - an item marked **Entered by hand** becomes
     [Entered incorrectly](#entered-incorrectly-stage); the entry reached
     ParishSoft wrongly;
   - an **Ignored** item stays Ignored: no change is wanted, so a new
     ParishSoft value does not reopen it;
   - any other open item becomes **Conflict** and returns to Review,
     keeping its decision visible but not in force, as an approved census
     change does today
     ([Automatic census review](../reports/spec.md#automatic-census-review)),
     except an unedited census answer that
     [took back an entered value](#taken-back-after-it-was-entered) or
     [report](#reports-taken-back-after-they-were-entered).
     The reviewer then decides against R, and R becomes the item's new A.
     (An Updated in ParishSoft item instead goes back to To review:
     [refresh checks](#refresh-checks).)
     A census change that an update run queued, and left queued when it
     crashed, is re-evaluated too: it becomes a Conflict, its approval
     visible but not in force. Its plan then no longer matches it, so the
     resumed run writes nothing more for that Member and closes the Member
     as not updated.
4. **Entity gone.** The Member or Family left the baseline (inactive,
   deceased, moved): the item keeps its stage and gains the shared
   [Not in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
   badge, as Ministry requests' roster rows do today. A refresh reads no R for
   it, so a census row with the Not in ParishSoft badge (merged, deleted, or a
   Member now in another Family) never says what ParishSoft holds: neither line
   of rule 1, and no ParishSoft now, on every page and in every download
   ([#4428](https://github.com/epiphany40223/parishkit/issues/4428)). The last
   value read may not be in the record that was kept. Only a reported move keeps
   its ParishSoft now, since that the Member is gone is its value. A pledge row
   whose Family is gone says nothing of ParishSoft's amount either, its last
   check being from before
   ([#4429](https://github.com/epiphany40223/parishkit/issues/4429)).

For a Ministry request, R, A and C are the Member's roster state for that
Ministry (in or not in) as of the
[Ministry roster date](#ministry-roster-date), so rule 3 cannot apply: a ticked join is
Confirmed when the Member appears in the roster, and otherwise unchanged;
a join still To review or To enter by hand whose Member the roster already
lists says "ParishSoft already holds this value." (rule 1).

Every equality uses the stream's canonical comparison (the census compare
rules, money in its typed form, the roster state), never a raw string
compare, so a formatting difference ParishSoft introduces is neither a
conflict nor an incorrect entry.

### Refresh checks

How [#1689](https://github.com/epiphany40223/parishkit/issues/1689) builds
these rules. An item still open (a census change To review, Conflict, Ready,
To enter by hand or Ignored; a Ministry request To review) keeps today's
[refresh reconciliation](../data/spec.md#parishsoft-refresh-reconciliation),
which already stores a census change's ParishSoft value, with four
corrections: since [#1890](https://github.com/epiphany40223/parishkit/issues/1890)
it no longer resolves a census change ParishSoft already holds, nor a
Ministry request whose roster already shows it (rule 1: the item keeps its
stage, and its row says so from the stored value or the current roster);
a census change's C is the reviewer's value when it was
Edited; an Ignored census change ParishSoft now matches stays Ignored
(its row says "ParishSoft now matches the Family's answer"); and, from
[#1738](https://github.com/epiphany40223/parishkit/issues/1738), a census
change whose Member is no longer an active, living Member of its Family
keeps its stage (rule 4) instead of being cancelled (or, for a death date,
put in Conflict). That is safe because the update run refuses such a
Member: its preflight leaves the change unplanned and does not read the
Member for it, and the publish worker checks again before it reads or
writes
([review and publication](../data/spec.md#review-and-publication)). The
worklist's Who cell shows the shared
[ParishSoft status badge](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
for such a Member, whatever the row's stage. The Family's own resubmission
still withdraws the ordinary changes of a Member no longer on its form, as
any omitted answer is withdrawn. An item whose
row is terminal (a census change Entered by hand or Updated in ParishSoft) or
decided (a Ministry request a person accepted or ignored) gets a **refresh
check** instead (an accepted request gets a Confirmed check only once it
is ticked Entered by hand, #1890) (a census change a later Family response replaced does not:
it is history, below): an immutable record, written in the promotion transaction,
of the outcome (Confirmed, unchanged, Entered incorrectly, or ParishSoft now
matching an Ignored request), what ParishSoft held, and whether the refresh
was full. A new check is written only when the outcome changes (or when an
Entered incorrectly item's ParishSoft value changes again), and an unchanged
one on a marked item only on a full refresh, until Not seen is reached. The
stage is derived from the item's latest check, never stored on the item, and
a Confirmed item is not checked again, so its ParishSoft value is the one
that confirmed it. A Ministry request Confirmed this way offers only Back to
review ([undoing a terminal stage](#undoing-a-terminal-stage)), which
advances its version past the check and clears the tick; it is then To
enter by hand, saying ParishSoft already holds the value while its roster is
current, and the refresh confirms it again once it is ticked. Roster
changes to enter no longer counts a Confirmed request as not yet
entered.
Pledges get pledge refresh checks of their own
([Financial stream](#financial-stream),
[#1704](https://github.com/epiphany40223/parishkit/issues/1704),
[#1747](https://github.com/epiphany40223/parishkit/issues/1747)).

Nothing already stored is rewritten: a census change today's reconciliation
resolved upstream before #1689 (an Ignored one ParishSoft matched, or an
Edited one that matched the Family's answer) stays Confirmed, and an Edited
change already in Conflict at the reviewer's value stays there until
ParishSoft's value changes again. An Ignored change sent back to review is
To review again even when ParishSoft already holds the answer: it is
re-evaluated when ParishSoft's value next changes.

A check reads a removed value as one value, however it is stored
([#3293](https://github.com/epiphany40223/parishkit/issues/3293)): a Family that
clears a field leaves an empty text, and ParishSoft then gives null or a blank.
So a value Staff removed is Confirmed, while the old value is still unchanged
and another value is Entered incorrectly. `responses/refresh_checks.py` and the
check's guard (frozen file 0249, `stewardship_refresh_value_key_v1`) read it the
same way. Before that, such a removal was called Entered incorrectly. Those
checks are not rewritten: the next refresh finds the change Confirmed and
records it, also when nothing changed in ParishSoft, and Staff need do nothing.

**A removed value is one value everywhere.** Every other comparison of a census
change reads it the same way
([#3327](https://github.com/epiphany40223/parishkit/issues/3327)), by that one
rule (`value_key` in `responses/comparison.py` and the SQL function it names, used
since frozen file 0252 by both checks of a submit):

- **The refresh.** Staff may clear the value in ParishSoft before they mark the
  change. That is rule 1, not a Conflict: the change keeps its stage, and its row
  says "ParishSoft already holds this value." Undoing a Confirmed removal does not
  make it a Conflict either. Another value still does.
- **The Family's form.** The blank field is not marked as changed or as awaiting
  review, and leaving it blank is rule 1 of
  [Family resubmission](#family-resubmission): the change and its decision stay.
- **Before this.** Such a change became a Conflict. It leaves that state at the next
  refresh, also when nothing changed in ParishSoft, with the decision it had in
  force again. A Conflict because ParishSoft no longer holds an update is not one
  of these, also when ParishSoft had no value before it: it waits for a review or
  for another value.

**A gender is one value, as a code and as its word.** ParishSoft gives `M`, `F` or
`U`, a change holds Male, Female or Unspecified, and an answer left as drawn is
stored as the code. The same rule reads the code as its word, in either case, since
frozen file 0268
([#3717](https://github.com/epiphany40223/parishkit/issues/3717)), so a gender
follows every rule above and below as any other field does. An unknown code or a
blank equals only itself. No stored row is rewritten: the next refresh checks a
gender that was marked Entered by hand and never checked, confirms a right one that
an earlier release called Entered incorrectly, and ends a Conflict that was one only
for this reason.

The value recorded at a census Entered by hand mark is the change's stored
ParishSoft value, which the mark freezes (for a mark made before #1689 too;
normally it equals A), except for a mark made again over Entered incorrectly
(below). Not seen in ParishSoft counts the unchanged full
refresh checks written after the mark and after the start that migration
0132 (provisional number) records once on a row of its own (with an
audit event when the database already holds Family responses); the
threshold (default two) is kept on that row, and deleting the row turns the
flag off. While some item has the flag, the Stage filter
has a Not seen in ParishSoft choice (Staff and Administrators), counted
beside the stages it is a flag of.

Issue #1738 also checks three census fields the Member contact read does not
carry, each against its own reading of the promoted data, with the
snapshot's own evidence (migration 0137, provisional number, widens the
check's guard for them):

- **Moved** (a Member leaving the household): ParishSoft holds it when the
  data no longer lists the Member as an active Member of the change's
  Family (not in the data, in another Family, or inactive). A Member the
  data marks deceased is no evidence of a move and gets no check.
- **Deceased**: ParishSoft holds it when the data lists the Member, still
  in the change's Family, as deceased. A Member no longer in that Family
  gives no evidence and gets no check.
- **Email opt-out**: ParishSoft holds it when the active Family's
  `sendNoMail` flag equals the answer ([below](#what-is-confirmable)). A
  different flag is the old value, so it is unchanged (and Not seen after
  the threshold), never Entered incorrectly.

For all three, A and C are the only two values, so, as for a Ministry
request, rule 3 cannot apply.

Entered incorrectly's two fixes
([#1737](https://github.com/epiphany40223/parishkit/issues/1737)) are the
row's Entered by hand icon and Back to review (its pressed Accept chosen
again, per [decision toggles](../ui-conventions/spec.md#decision-toggles); one by one or in bulk, each
change recorded as its own icon would record it), for Staff and
Administrators. Correcting ParishSoft to the reviewer's value without either
also works: the next refresh confirms it.

- **Entered by hand again** records a new Entered by hand mark (a resolution
  row, as the first mark is) and advances the change's version, so the
  checks made before it no longer place the change: it is Entered by hand,
  and Not seen in ParishSoft counts from the new mark. The value recorded at
  this mark is ParishSoft's value in the check that found the change Entered
  incorrectly (the latest check at the version the mark was made at). Rules 2
  and 3 compare the next refreshes with it: the change stays Entered by hand
  until ParishSoft changes, is Confirmed once ParishSoft holds the
  carried-forward value, and is Entered incorrectly again at yet another
  value.
- **Back to review** undoes the mark (a resolution row too), as on every
  terminal stage ([undoing a terminal stage](#undoing-a-terminal-stage);
  until #1840 it went to To review with no decision in force): it is To
  enter by hand (or Ready) again with its decision and edited value kept,
  open to today's reconciliation. A refresh before it is marked again finds
  ParishSoft differing from both the stored value and the reviewer's, so the
  change is a Conflict, decided again against ParishSoft's value; to Edit it
  to ParishSoft's value at once, choose its pressed Accept again (Back to
review) and Edit. The
  dialog promises no confirmation.

Entered by hand again is refused unless the change's latest refresh check,
at its current version, says Entered incorrectly. A final change the
Family's later response replaced (the same field answered again, which makes
a change of its own) is history: it gets no refresh check, is placed by its
execution alone, and takes neither fix. The census guard admits a change
leaving Entered by hand only with its paired resolution row. Migration 0133
(provisional number) adds these rules. It also checks every census refresh
check of a change Entered by hand against the value recorded at its mark:
unchanged exactly when ParishSoft holds that value, and Entered incorrectly
only when a value was recorded and ParishSoft holds another one.

[#1749](https://github.com/epiphany40223/parishkit/issues/1749) (migration
0138, provisional number) adds the rest:

- **An Updated in ParishSoft change found back at A, or at a third value,**
  is a Conflict (rule 2's exception and rule 3): the write was undone, or
  ParishSoft changed after it. A full refresh records a check saying so
  (with ParishSoft's value) and, in the same promotion, moves the change to
  Conflict at that value, as reconciliation moves an open change, and back
  to To review: its approval is decided again, as an approval resting on a
  stale accepted ParishSoft value is, so that neither a later refresh nor
  the Family's same answer can carry it back into force over the undo in
  ParishSoft (its row's Last decision still shows it). The census guard
  admits a change leaving Updated in ParishSoft only this way, from the
  source worker at fenced, pinned data, with that check; only a full
  refresh makes it (quick updates, which recorded nothing for such a
  change, were removed in #1147). The row says "ParishSoft no longer holds the
  update." under its
  stage until a review decides it again. A change a refresh already
  confirmed is not checked again, so a write undone after that is not
  caught.
- **An entered New Member** is confirmed through a staff association.
  Marking a New Member row Entered by hand one at a time asks for the new
  Member's ParishSoft Member DUID (optional: the DUID ParishSoft gave the
  Member Staff added). The refresh confirms the change once the data lists
  that ID as an active, living Member of the change's Family; until then it
  is unchanged, and Not seen in ParishSoft counts as for any mark, so a
  wrong ID is noticed. It is never Entered incorrectly. The ID may not be
  one of the Members the Family's response listed, nor the ID another New
  Member of the Family is entered as. Without an ID (marked in bulk, or
  left blank) nothing confirms the mark.
  [#1773](https://github.com/epiphany40223/parishkit/issues/1773) (migration
  0139, provisional number) lets Staff and Administrators correct a
  mistyped ID, or give one the mark lacked: while the change is Entered by
  hand and not Confirmed (Not seen or not), its row offers the correction
  ([its icon and dialog](../reports/spec.md#manual-census-resolution)), one
  row at a time. It records a new Entered by
  hand mark (a resolution row at the change's version, as Entered by hand
  again does over Entered incorrectly) naming the new ID, which must differ
  from the one the current mark names and pass the same rules. The
  change's version advances, so the checks made before it no longer place
  it and Not seen counts from the new mark; the refresh then reads the new
  mark's ID. A blank ID is refused (the mark in force stays), and the
  correction is not offered in bulk, on a Confirmed change, or on a change
  a later response replaced. Making a wrong ID Entered incorrectly was
  rejected: a Member not yet listed reads the same as a wrong ID until
  ParishSoft is refreshed after the entry, so it would flag correct
  entries. Nothing
  guesses the association: matching by name and birth date inside the
  Family (a twin, a namesake or a typo would confirm the wrong person or
  none) and confirming on any new Member in the Family (no evidence it is
  this one) were rejected.
- **A New Member's Ministry requests** are checked as a Member's are
  ([#3714](https://github.com/epiphany40223/parishkit/issues/3714), migration
  0282), once the person is known in ParishSoft. The person is found from what
  Staff did, never by a name: the New Member's newest change must be Entered by
  hand, and the person is the ParishSoft Member DUID typed at its mark in force
  (a corrected DUID replaces the earlier one), else the Member that a refresh
  [linked](../data/spec.md#proposed-changes) to them. The typed DUID wins where
  the two differ. A link to a Member whose DUID was typed for another New Member
  of the Family counts for nothing. A refresh writes its links after its checks,
  so a linked person's requests are checked from the next refresh on.
  - Without a DUID or a link, while the mark is undone, after the Family took the
    person back, or when the Member is not an active, living Member of the
    Family (rule 4), a request gets no check and stays where it is.
  - A mistyped DUID that is no active Member of the Family shows on the New
    Member's own row, as Not seen in ParishSoft. The DUID of another person added
    to the Family confirms the New Member, and the requests that this other person's
    Ministries match. Nothing can tell that it is wrong. A request already Confirmed
    is not checked again after the DUID is corrected, so Staff look at those and undo
    a wrong one.
  - The row of a request To review or To enter by hand does not say "ParishSoft
    already holds this value."
  - The Family form has no Ministries from ParishSoft for a New Member. So for the
    form a Confirmed request is still one Entered by hand: when Staff undo the New
    Member's mark and the form shows the person again, the choice is shown
    selected, leaving it asks for nothing, and unticking it does not end the request
    ([Ministry requests at a submit](#ministry-requests-at-a-submit)).
  - A request to leave does not exist for a New Member.
  - A check that the database guard refuses fails the whole refresh. So the
    refresh has no reading of its own for these requests: it and the guard ask
    one SQL function, `stewardship_new_member_ministry_held_v1`, about the same
    snapshot, and where it gives no answer both leave the request out.
  - Nothing stored is rewritten. At the first full refresh after the upgrade, an
    entry already marked is Confirmed when ParishSoft has it, and one that was
    missed is Not seen in ParishSoft after the threshold. An Ignored request may
    say that ParishSoft now matches the Family's answer. Nothing is written to
    ParishSoft.
- **A change that the parish added** has no check
  ([Census changes](../reports/spec.md#manual-census-resolution) says how Staff
  compare it by eye).
- **An entered home address** is confirmed against ParishSoft's primary
  address ([the smoke test's mapping](#family-addresses)): the street lines
  (ParishSoft's second and third lines joined), city, state and postal
  code, ignoring the country and a ZIP+4 suffix, each read as the
  [Family form](../parishioner-portal/spec.md#family-census) reads it
  ([#3257](https://github.com/epiphany40223/parishkit/issues/3257))
  and compared as the census address compare does, but by place and not by
  spelling (the next item). A home address the Family removed is confirmed once
  ParishSoft's is blank in every part. No read says which block is primary, so
  the refresh takes the primary fields as the home block, except when they
  hold the Family's own mailing answer and not its home answer, which shows
  the primary is the mailing block: then there is no check. A Family whose
  primary is the mailing block may hold any address there, so a different
  value is unchanged (Not seen after the threshold), never Entered
  incorrectly. The mailing address stays Entered by hand (nothing confirms it). The
  Family must be active in the data, as for the email opt-out.
- **Another spelling is the same address**
  ([#4361](https://github.com/epiphany40223/parishkit/issues/4361)): Staff
  often type a right address as they always write them.
  - The two street lines are compared as one text, without periods and commas,
    and numbers never join: "12 Oak St" with "4" on the second line is never
    house 124.
  - The long and short form of a word are one: street types, directions, and
    Saint, Mount and Fort, also in the city, by one short fixed list
    (`home_address.SAME_WORDS`, which says why each word is in it). It is the
    street words of the
    [Family search](../reports/spec.md#campaign-family-directory) without Suite.
  - Apartment, Apt, Unit and "#" are one, and so is a second line that is only a
    number ("4" or "4B"). On the first line a bare number is not, since "Highway
    4" is a street.
  - Any other difference is another address: a house number, an apartment or one
    left out, a street's name or type, a city, a state (a province's short form
    too) or a ZIP code. Accepted: "12 N St" and "12 North St" are one, though a
    city with lettered streets can have both, and so are a lone "N" on the second
    line and "N" after the street.
  - **A change that only respells the old address** is compared exactly.
    ParishSoft's old address would otherwise be the answer before anybody typed
    it. So a Family's "Street" for "St" reaches review and is confirmed as
    before. A change of only the country or the ZIP+4 is not such a change.
  - Only the check, a Conflict, the words "ParishSoft already holds this
    value" and a remembered [country](#reviewed-family-form) follow this rule. What is stored and shown is what was typed, and the
    submit compares exactly.
  - Nothing stored is rewritten. At the first refresh after the upgrade, quick or
    full, an entry that was Not seen in ParishSoft only for its spelling is
    Confirmed, and an open change that was a Conflict only for it leaves
    Conflict.
  - Python and SQL each have the rule (`place_key` and
    `stewardship_refresh_address_place_v1`, forward migration 0301), and a test
    compares them over many addresses: the database refuses a Confirmed that it
    does not find right, and a refused check fails the whole refresh.
- **An open home address change** is compared the same way
  ([#3257](https://github.com/epiphany40223/parishkit/issues/3257)), so an
  address Staff typed correctly before marking it never becomes a Conflict.
  ParishSoft holds the answer when they differ only in the country or a
  ZIP+4 suffix; when that suffix is all the change asks for, ParishSoft must
  hold the same one. An old address that only gained a suffix, or that is
  only written another way, has not changed. When the primary address is evidently the mailing block, the
  change keeps its stage and decision and its row shows what ParishSoft
  holds. Any other address is a Conflict. The Family form says a home
  address change awaits the parish only when its row is such a Conflict.
- **An open email opt-out change** never becomes a Conflict
  ([#3273](https://github.com/epiphany40223/parishkit/issues/3273)): ParishSoft's
  flag is the answer or the old value. An answer from before the form read
  the flag has no known old value, so a different flag leaves it as it is.
- **The update run's queue step refuses a Member who left the Family** in
  the database too: the census guard lets the publish worker queue a change
  only while the current data lists its Member as an active, living Member
  of the change's Family, the check preflight and the worker already make
  in code (#1738).

### What is confirmable

A hand-entered item is confirmable when some ParishSoft read returns its
field:

- **Confirmable**: Member names, prefix, suffix, birth date, gender, marital
  status, email, phones, language, deceased status and date, a Member
  leaving the household, a new Member appearing (by the ParishSoft Member
  ID recorded at its mark, [above](#refresh-checks)), Ministry joins and
  leaves (the roster lists; a New Member's once the person is known,
  [above](#refresh-checks)), the upcoming pledge amount, the Family's email
  opt-out (below), and the Family's home address, against ParishSoft's
  primary address ([address finding](#family-addresses)).
- **Not confirmable** (Entered by hand stays there unless noted): share
  methods, the Family's
  mailing address, a New Member marked without its ParishSoft Member DUID
  (until one is given, [above](#refresh-checks)), a census change that the
  parish added,
  the pledge frequency until its mapping is verified (below), and the
  non-ParishSoft streams.

The census email opt-out answer corresponds to the Family's ParishSoft
`sendNoMail` flag (Administrator, 2026-10-18, recorded on
[#1680](https://github.com/epiphany40223/parishkit/issues/1680): "good
enough"). ParishSoft's API cannot write it, so it stays To enter by hand,
but the Family search reads return it, so the refresh confirms an entered
opt-out against it. The Family form starts from the same flag
([#3273](https://github.com/epiphany40223/parishkit/issues/3273)).

### Ministry roster date

Staff enter a campaign's Ministry joins and leaves in ParishSoft by hand,
dated for the campaign's
[commitment period](../data/spec.md#commitment-period): for Stewardship
2027, a leave ends on December 31, 2026 and a join starts on January 1,
2027. So every check of a hand entry reads ParishSoft's Ministry
memberships as of the **Ministry roster date**: the later of the refresh's
own date and the commitment period start (the Administrator,
[#2293](https://github.com/epiphany40223/parishkit/issues/2293),
2026-10-27). A membership is held on that day when it has a start or an
end date, its start date (if any) is on or before that day, and its end
date (if any) is after it, and its role
[counts as active](../data/spec.md#active-ministry-roles).

- **Before the period begins** the commitment period start is the later
  day. A join dated the commitment period start is held, and a leave ending
  the day before it is not, so a refresh made today confirms both, months
  before the period begins.
- **Once the period is under way** the refresh's own date is the later
  day, so a join or leave staff enter late, dated after the start, is still
  confirmed by the next refresh instead of reading Not seen in ParishSoft.
  For a period that starts before or during its campaign
  ([#3256](https://github.com/epiphany40223/parishkit/issues/3256)) this is
  already so while Families answer; entries dated as the guidance below
  says are confirmed the same way.

The refresh date is the day the refresh started, in the campaign's
time zone (the load's `as_of_date`, the day each roster row's current flag
is judged on). The promotion and the database guard compute the same day,
the guard in SQL (`stewardship_ministry_roster_date_v1`), so they agree on
every check.

The Ministry roster date applies to:

- the [refresh checks](#refresh-checks) of a decided Ministry request
  (Confirmed, Not seen in ParishSoft, and "ParishSoft now matches the
  Family's answer" for an Ignored one), both in the promotion and in the
  database guard that admits each check;
- "ParishSoft already holds this value." on a request still To review or
  To enter by hand (rule 1), a Member's only.

It does not apply to what the Family sees: the Family form's current
Ministries, and the database guard that checks a response's joins and
leaves against them, stay today's roster, as of the refresh date. The
Ministry reports and the leaders read from roles also keep today's roster.
A campaign without a commitment period (Financial stewardship off) reads
every roster as of the refresh date, as before. Nothing stored is
rewritten: the change only decides how later refreshes classify each
request. "ParishSoft already holds this value." on the worklist is read
when the page is drawn, so it reflects the Ministry roster date as soon as
the code is deployed; the stored refresh checks (Confirmed, Not seen in
ParishSoft) change only at the next refresh.

**Staff guidance.** Enter leaves ending the day before the commitment
period starts and joins starting on its first day. A membership dated
later in the period (a join that starts after the start, or a leave that
ends after it) is not what ParishSoft holds until that day: its request is
not confirmed by refreshes made before then, and becomes Not seen in
ParishSoft after the usual full refreshes, until a refresh made on or after
that day confirms it. Once the period is under way, date a join or leave
on or before the day you enter it.

## Pipeline vocabulary

These words are used, exactly, on every pipeline page, in exports, help
text, notices, audit display and the command line. A stream may not
introduce its own word for a shared stage.

| Term | Use | Replaces today |
| --- | --- | --- |
| Baseline | what ParishSoft (or, for new data, nothing) held when the Family answered | "ParishSoft now" stays as the column for the *current* baseline value |
| Family's answer | the submitted value | unchanged |
| Reviewer's value | the edited or added value carried forward | "Edited value" |
| To review | Submitted, no decision | "To review" (census), "New" / "In progress" (Ministry), "Needed, not completed" (Additional information) |
| Accepted / Accepted (edited) | Reviewed, carried forward | "Approved" (census), "Resolved: joined / leave confirmed" (Ministry) |
| Added by the parish | a reviewer-created item | new |
| Ignored | Reviewed, nothing carried forward | "Ignored" (census), "Declined" / "Duplicate" (Ministry) |
| Conflict | ParishSoft changed under the item to a third value | unchanged |
| Ready to update | accepted, the update can write it | "To do" for an approved Automatic row |
| Updating | in a running update | "Being published" |
| Updated in ParishSoft | written and read back | "Published" |
| To enter by hand | accepted, the API cannot write it or updating is switched off | "To do" for a By hand row; "Not yet" on the retired Roster changes to enter |
| Entered by hand | a person recorded entering it | "Entered by hand", "Entered in ParishSoft: Yes" |
| Entered incorrectly | ParishSoft shows a different value after Entered by hand | new |
| Not seen in ParishSoft | Entered by hand, but ParishSoft still shows the old value after two refreshes (a flag, not a stage) | new |
| To handle / Handled | accepted data that never goes to ParishSoft | "Follow-up completed" |
| Confirmed | the baseline now shows it | "Already in ParishSoft" |

"Approve" and "publish" are retired as user-facing words: Accept is the
review decision and Update in ParishSoft is the write. This answers the
confusion the Administrator raised on Census changes, where *To do* today
means both "approved, waiting to be published" and "waiting to be typed in
by hand". The `pk-admin` commands are renamed outright with no aliases
(decision 7); the renaming slice updates every test and document that names
the old commands. Those commands are themselves deprecated since the
generic interface (#2777).

## Stream mapping

How each stream's stored state maps onto the stages, and the gap to close.
The child issues of the epic carry the detailed gap analysis.

### Census stream

Stored state: `ProposedChange` decision (`unreviewed`, `approved`,
`ignored`) × execution (`pending`, `conflict`, `queued`, `published`,
`resolved_upstream`, `resolved_external`, `failed`, `superseded`,
`cancelled`). The mapping onto stages is the
[existing state to stage](#existing-state-to-stage) table.

Since [#1683](https://github.com/epiphany40223/parishkit/issues/1683)
(forward migration 0128, provisional number) Census changes is the shared
worklist, and Staff and Administrators Accept, Edit (By hand fields and
Family addresses included), Ignore and send back to review every change
([Automatic census review](../reports/spec.md#automatic-census-review)).
At first, Entered by hand on a To review By hand row accepted and marked it
in one step.
[#1890](https://github.com/epiphany40223/parishkit/issues/1890) removed the one-step mark (decision 2, reversed): Entered by
hand is offered and admitted only on an accepted By hand change (To enter by
hand, and Entered incorrectly for Entered by hand again), never on a To
review or Conflict one, and forward migration 0159 (provisional number)
narrows the census resolution guard to match. Since forward migration 0262
([#3713](https://github.com/epiphany40223/parishkit/issues/3713)) that guard
also admits the mark on an accepted, pending Automatic change, so for such a
change only the service decides whether to admit it: only while
[updating is switched off](../reports/spec.md#updating-switched-off).
Staff working through a list
Accept (in bulk if they like), then mark Entered by hand (in bulk too).
Changes already marked in one step keep their history and are shown
Accepted.
Census **Add** was cut from that slice (7th on the
[cut list](#risks-and-what-to-cut-first)) and built in
[#1710](https://github.com/epiphany40223/parishkit/issues/1710): a change
with no Family answer behind it is a row of its own tables (forward
migration 0129, provisional number), not a proposal, so the Family submit
path and its guards are unchanged, and it is always To enter by hand
([Census Add](../reports/spec.md#census-add)).

### Ministry stream

Stored state: `MinistryRequest` workflow (`new`, `in_progress`,
`resolved`, `closed_no_response`, …) and outcome (`joined`,
`leave_confirmed`, `declined`, `no_response`, `duplicate`, `other`), then
the Entered in ParishSoft tick on
Ministry requests' Stage To enter by hand
([roster entry](../admin-portal/spec.md#roster-entry-on-ministry-requests)),
then a refresh check confirming a ticked request whose roster state is
current (until [#1890](https://github.com/epiphany40223/parishkit/issues/1890)
reconciliation also resolved an open request whose roster state was
current; it no longer does, rule 1).
The mapping onto stages is the
[existing state to stage](#existing-state-to-stage) table; a superseded or
cancelled request, or one [set aside](#requests-of-an-ignored-new-member), is
History, which Ministry requests lists under its Stage filter like the other streams' tables
([#2180](https://github.com/epiphany40223/parishkit/issues/2180),
[Ministry requests](../admin-portal/spec.md#follow-up-workflows)). The review
wizard does not offer History. What a later Submit does to a decided
request is in [Ministry requests at a submit](#ministry-requests-at-a-submit).

A request's own Ministry, Member and action are immutable: an Edit's
carried-forward Ministry is stored beside the Family's
(`reviewed_ministry_duid`), and an Add is a request marked `parish_added` on
the Family's latest response. Ministry leaders never see the
Entered-in-ParishSoft step. Ministry rosters
are read-only in both ParishSoft APIs, so this stream never has Ready to
update; contact attempts are a Ministry-only extra the pipeline keeps as
stream detail.

### Financial stream

Stored state (since
[#1686](https://github.com/epiphany40223/parishkit/issues/1686)): the
Family's live response, and `stewardship_pledge_review`, one immutable row
per decision on a Family's pledge (frozen migration 0127, provisional
number): who, when, the note, the response it was made on, that response's
pledge answer (annual pledge, frequency, cannot contribute and share
methods), the decision (Accepted, Accepted (edited) with the reviewer's
annual pledge, frequency and share methods, Ignored, or none after Back to
review of a decision; a Back to review of a terminal step keeps the
decision in force, [undoing a terminal stage](#undoing-a-terminal-stage))
and the Entered by hand mark. The
[Financial stewardship detail](../reports/spec.md#financial-stewardship-detail)
report still lists every current pledge, and
[Pledges](../reports/spec.md#pledges) is the stream's
worklist and manual report. Staff can still change a pledge through Open
form (a whole new response marked Entered by Staff), and Edit (amount,
frequency and share methods, decision 4) is the review's own correction.

**Share methods on an Edit**
([#2177](https://github.com/epiphany40223/parishkit/issues/2177), the
Administrator's option B, 2026-10-25). The pledge editor carries the
reviewer's share methods beside the amount and frequency, stored on the
same `stewardship_pledge_review` row (`reviewed_shares`, frozen migration
0181) next to the Family's answer the row records. They are kept only
when they differ from the Family's own share methods, and only for an
edited pledge above zero: an edited zero pledge has none, as the Family
form clears them for a zero pledge. A row with no reviewer's share
methods (every row before 0181, an Accept, Ignore, or an Edit that left
them alone) carries the Family's own. So the share methods in force are
the reviewer's while that Edit is in force, else the Family's, as for the
amount and frequency; every page and file that shows an Edit's Reviewer's
value shows them beside the Family's answer
([Pledges](../reports/spec.md#pledges), the
[Family hub's Financial stewardship tab](../admin-portal/spec.md#family-and-member-tabs),
the [Timeline](../reports/spec.md#timeline-review-lines) and the
[reviewed Family form](#what-the-reviewed-form-shows)). An Edit is still
one decision: no new response, no Staff resubmission and no email; the
same version check refuses a save over someone else's change or a newer
answer from the Family, and the same `pledge_review_updated` event
records it. The pledge goes where any Edit puts it (To enter by hand). An
Edit whose amount, frequency and share methods all equal the Family's
answer is recorded as the Accept it is. Entered by hand and Back to review
of a terminal step carry the share methods with the rest of the decision.
The share methods have no ParishSoft read, so they change no refresh
outcome: C is still the annual amount carried forward. Cannot contribute is
not edited here; Staff change it through Open form.
[Financial stewardship detail](../reports/spec.md#financial-stewardship-detail)
and its exports show the values in force, an Edit's amount, frequency and
share methods while it is in force and the Family's own answer otherwise,
marking each edited pledge
([values in force](../reports/spec.md#values-in-force-on-financial-stewardship),
[#2196](https://github.com/epiphany40223/parishkit/issues/2196)).

The item is one per Family: its current pledge answer. Its stage is derived
from its latest row and its latest refresh check (below), by one SQL
selection the page, the counts and the row guard share:

- no row, a latest row with no decision (Back to review), or a pledge answer
  changed since the latest row's response: **To review**, or **Conflict**
  when a refresh found so. A To review pledge ParishSoft already holds
  (found so by a refresh, or at the Family's submit: rules 3 and 4, below)
  stays To review and says so under its stage (the
  [page's](../reports/spec.md#pledges) words at $0.00 differ); before
  [#1890](https://github.com/epiphany40223/parishkit/issues/1890) it was
  Confirmed with no reviewer ("Already in ParishSoft");
- Ignored: **Ignored**;
- Accepted or Accepted (edited), not marked: **To enter by hand**, or
  **Conflict** (keeping the decision visible but not in force) when a
  refresh found so; one ParishSoft already holds stays To enter by hand and
  says so (#1890);
- marked Entered by hand: **Entered by hand**, or **Confirmed** or
  **Entered incorrectly** when a refresh found so.

"Changed" follows [rule 2 of the setting-off
rule](#resubmission-before-the-reviewed-form): a live response that answers
the financial questions after the decided one with a different pledge answer
reopens the item, even if a later response returns to the decided answer.
So does the decided answer itself, sent from a form that showed a reviewer's value
([shown items](#shown-items)).
Pledge answers are compared as typed values: money exactly, and the share
methods as a set with their Other text, as the Family form stores them (a
form change that stored share methods differently would need the comparison
changed with it). An unchanged resubmission keeps the decision at any stage
(rule 1). A response without the financial questions changes no decision
(rule 5), but the item is listed only while the Family's current response
answers them, as on Financial stewardship detail: a Family that answers
again while the financial section is switched off leaves the list until it
answers the financial questions again, keeping its history. Each live
response records ParishSoft's upcoming-year pledge at its submit (below),
which places rules 3 and 4 differently from the general rule
([#1753](https://github.com/epiphany40223/parishkit/issues/1753)): a new or
changed pledge whose annual amount equals the amount ParishSoft held at
that submit has nothing to enter. Since [#1890](https://github.com/epiphany40223/parishkit/issues/1890) it stays **To review**
(rule 1: no refresh or submit confirms an item before its review and
entry), saying ParishSoft already holds it (the
[page's](../reports/spec.md#pledges) words, or its $0.00 words); after
Accept it is To enter by hand, Entered by hand (nothing to type), and then
Confirmed by the next refresh. From #1753 until #1890 it was **Confirmed**
at once with no reviewer. Either way that replaces rule 3's withdrawal,
because the pledge item is the Family's current answer and stays listed.
If any earlier version of the Family's
pledge was ever marked Entered by hand (even one later reopened, or a mark
undone with Back to review, since the amount may have been typed before the
undo), the new answer does not say ParishSoft holds it at the submit. Its
row says that the Family changed its pledge after it was marked Entered and to
correct the old pledge rather than add a second
([words](../reports/spec.md#pledges),
[#4358](https://github.com/epiphany40223/parishkit/issues/4358)), and the
refresh judges it; rule 3's
"Withdrawn by the Family after it was entered" note
([census](#taken-back-after-it-was-entered)) is not shown. Without a
recorded amount the pledge is To review, as before. Pledges and funds are
read-only in ParishSoft's API, so the stream never has Ready to update.

**Pledge confirmation** (decision 5). ParishSoft's v2 `GET
offering/pledge/list` returns each pledge with `familyID`, `fundID`,
`pledgeDate`, `pledgeStartDate`, `currentPledgeAmount`, `initialPledgeAmount`,
`installmentAmount`, `numberOfMonths` and `fulfillmentMethod`, filterable by
Family, fund and date. The refresh already reads every pledge of the
campaign's configured funds and keeps those whose `pledgeStartDate` falls in
the **upcoming stewardship year** (the campaign's
[commitment period](../data/spec.md#commitment-period) and its pledge
funds, `fund_duids`) or in the comparison period (`source/giving.py` keeps the
Family, fund, `currentPledgeAmount` and date), so confirmation needs no new
read ([#1704](https://github.com/epiphany40223/parishkit/issues/1704)). It
maps a Family's ParishSoft pledge for the upcoming year to the pipeline item:

- R for the amount is the sum of the Family's `currentPledgeAmount` on the
  upcoming year's funds dated in that year, from the promoted snapshot, and
  only when that snapshot's giving read is proven complete for the
  campaign's configured window (the Family form's rule); without the proof
  no pledge is checked. No pledge reads as $0.00, the same as a zero
  pledge, so a Family pledging nothing is Confirmed by a ParishSoft holding
  no pledge for it. A for the Family's answer is ParishSoft's upcoming-year
  pledge when the Family answered: the Family submit (and Open form)
  records it on the response (`stewardship_submission.upcoming_pledge`,
  frozen migration 0136, provisional number), read the same way from the
  current snapshot the submit validates against, and only when that
  snapshot's giving read is proven complete; otherwise it records none and
  the submit goes on. A guard on the response pins a recorded amount to
  that snapshot's own sum; the proof itself is checked by the application,
  as for the mark. An unchanged resubmission keeps A (rule 1), so A
  is the amount recorded at the response where the Family's current pledge
  answer began, or began again when the Family put it back over an Edit
  ([#4371](https://github.com/epiphany40223/parishkit/issues/4371)); a response that recorded none reads as $0.00, as every
  response did before
  ([#1753](https://github.com/epiphany40223/parishkit/issues/1753)). A
  decision taken on a Conflict records that Conflict's R as the item's new
  A (`stewardship_pledge_review.baseline_pledge`, frozen migration 0135,
  provisional number, set by the guard), which Back to review and Entered
  by hand carry while the Family's pledge is unchanged; any other decision
  records the item's A. C is the annual
  amount carried forward (the Edit's, else the Family's). Money compares as
  exact two-decimal amounts. The
  [refresh rules](#baseline-refresh-re-evaluation) then confirm the
  pledge, flag Not seen in ParishSoft, flag Entered incorrectly (a typo at
  entry) or find a Conflict.
- The items are every pledge not yet Confirmed: a decided pledge whose
  decision is in force (To enter by hand, Entered by hand, Ignored) and a
  To review one. A decided pledge gets a **pledge refresh check**, written
  as a census change's [refresh check](#refresh-checks) is: an immutable
  row per refresh and item in `stewardship_pledge_refresh_check` (frozen
  migration 0134, provisional number), naming the decision row in force,
  with the outcome, R and whether the refresh was full. A check counts only
  while its decision row is the item's latest and in force, so any later
  decision, or the Family changing its pledge, leaves it behind. A To review
  pledge has no decision row to name, so its check, in
  `stewardship_pledge_open_check` (0135), names the Family's current
  response and the item's version instead, and counts while no later live
  response changes the pledge answer (an unchanged resubmission keeps it,
  as rule 1 keeps a decision) and no decision is recorded. Both guards
  admit an insert only from the promoting source worker, for a pledge in
  that stage, with R equal to the snapshot's own sum
  (`stewardship_pledge_upcoming_v1`) and an outcome that agrees with R, A
  and C. A Family no longer in the snapshot gets no check (rule 4). A new
  check is written only when the outcome changes, or when ParishSoft's
  amount moves under a Conflict or an Entered incorrectly pledge, and (for a
  marked pledge) once per full refresh until Not seen is reached.
- R = C makes a marked pledge **Confirmed**, keeping its Accepted or
  Accepted (edited), offering only Back to review; on an Ignored pledge it only
  notes "ParishSoft now holds the Family's amount." On a To review or To
  enter by hand pledge it changes no stage ([#1890](https://github.com/epiphany40223/parishkit/issues/1890)): the row says
  "ParishSoft already holds this amount. Check the frequency.", the second
  sentence only when the pledge to enter has one
  ([#4030](https://github.com/epiphany40223/parishkit/issues/4030); at $0.00,
  "Nothing to enter: ParishSoft has nothing on the campaign's funds and
  dates."). It names no share method,
  which ParishSoft [does not hold](#baseline-stage). The check is still
  recorded, so it ends a Conflict and the next refresh that finds another
  amount takes the words away. A pledge is Confirmed on the amount alone (frequency below; share
  methods have no read). A marked pledge whose R differs from C and from the
  amount
  recorded at the mark is **Entered incorrectly**, shown with ParishSoft
  now beside the Reviewer's value, offering Back to review (not Entered by
  hand again, which
  [#1737](https://github.com/epiphany40223/parishkit/issues/1737) built for
  census only; correcting ParishSoft is enough, rule 1); one
  still at the mark after the configured number of full refreshes is
  flagged **Not seen in ParishSoft**.
- A Confirmed pledge is not checked again, so one that is typed a second
  time, corrected or deleted in ParishSoft afterwards stays Confirmed. Its
  sum in the current snapshot is worked out as R is, when Pledges or Finish
  the campaign is read. While that is another amount than the one it was
  Confirmed at, the row shows it as ParishSoft now and says that it changed
  ([Pledges](../reports/spec.md#pledges),
  [#4459](https://github.com/epiphany40223/parishkit/issues/4459)). That is
  display only and reads as information: the office may have agreed on
  another amount. No stage, count of a stage or check changes with it.
- R differing from A and from C on a To review or To enter by hand pledge
  is a **Conflict**: it returns to review with ParishSoft now beside the
  Family's answer and any decision behind it shown as "Earlier: Accepted,
  not in force.", offering Accept, Edit and Ignore. A later refresh that
  finds R back at A, or at C, returns it to its stage (To review, or To
  enter by hand with its decision in force), at C saying ParishSoft already
  holds it (#1890; before, R = C Confirmed it).
- **Entered by hand** records ParishSoft's upcoming-year amount from the
  current snapshot when its giving read is proven complete (0134 lets the
  pledge review guard admit it, and checks it against the snapshot);
  otherwise the mark records none, and the refresh reads it as A.
- Frequency is compared only after a human-run, read-only smoke check on the
  Test Family records how ParishSoft stores a weekly, monthly, quarterly and
  annual pledge (`installmentAmount`, `numberOfMonths`,
  `fulfillmentMethod`); until then frequency is not confirmable and the
  item is Confirmed on the amount alone.
- Share methods have no ParishSoft read; Entered by hand stays there for them.

Ministry leaders never see this stream.

### Cannot participate stream

Stored state: the live response, and one immutable review row per
decision (`stewardship_limitation_review`,
[#1685](https://github.com/epiphany40223/parishkit/issues/1685)); the
[Limitations](../reports/spec.md#limitations) worklist lists Members who
cannot participate and Families who cannot attend. Baseline is empty,
nothing goes to ParishSoft. An item is one current answer (one Member's
cannot-participate answer, one Family's cannot-attend answer), read from
the Family's live responses, so the Family submit path stores nothing new. A
Member's is the one in the latest response that answers for them, until the Family
reports them moved or deceased
([which answer counts](../reports/spec.md#limitations)). Its decision is the
latest review row for that answer while every later live response still gives the answer:
none, or Back to review → To review; Accepted → To handle; Ignored →
Ignored; Handled → Handled. Back to review of Handled records Accepted
again, with its required note, so the answer is To handle
([undoing a terminal stage](#undoing-a-terminal-stage)). A response that
answers the other way withdraws the item, and giving it again later is a new item, To review; one
that leaves a Member's answer out, without such a report, changes nothing
([rule 1 to 5](#resubmission-before-the-reviewed-form)), and neither does a No
[that nobody gave](../reports/spec.md#limitations): the item stays listed.

### Additional information stream

Stored state: `AdditionalInformationItem` disposition and the
`follow_up_needed` / `followed_up_at` workflow with Staff notes
([Follow-up records](../data/spec.md#follow-up-records)), and each Staff
revision's review decision (`accepted`, `ignored` or `none`, from schema
migration 0126,
[#1685](https://github.com/epiphany40223/parishkit/issues/1685)). Mapping:
followed up → Handled; follow-up needed → To handle; current actionable and
not needed → Ignored when the latest revision says so, else To review (the
[existing state](#existing-state-to-stage) rule for revisions saved before
0126); superseded / withdrawn → history. Back to review of Handled is a
revision that clears the follow-up (its time and who) and keeps it needed,
with its required note, so the request is To handle
([undoing a terminal stage](#undoing-a-terminal-stage)). The
[Additional information](../reports/spec.md#additional-information)
worklist expresses the two booleans as one stage, with bulk Accept,
Ignore, Back to review and Handled.

## Role views

Who sees which items does not change: it stays as each stream's spec
defines it, enforced in the database where it is today (Ministry leaders
see only the Ministries they lead in ParishSoft and never census, financial,
limitations or free-text data; Staff see every stream). What each role may
decide is in [role-specific actions](#role-specific-actions). The pipeline
changes what each role lands on:

- **Staff and Ministry leaders** sign in to **My review work**, which
  replaces Home for them (decision 8): one panel per stream they may review,
  each with its To review and Conflict counts and, for Staff, To enter by
  hand (or To handle), Entered incorrectly and Not seen in ParishSoft
  counts, each linking to that stream's review worklist filtered to the
  stage. Nothing else is above it, except, before a live campaign's first
  day, the
  [line that says when it opens](../admin-portal/spec.md#a-ministry-leaders-my-review-work).
  It is the Staff and leader form of Home
  ([#1673](https://github.com/epiphany40223/parishkit/issues/1673),
  [#1590](https://github.com/epiphany40223/parishkit/issues/1590)), and it
  replaces My Ministries for a leader. As built
  ([#1690](https://github.com/epiphany40223/parishkit/issues/1690)):
  - The panels are named and ordered exactly as the Review work menu
    names and orders their pages, from the menu's own definitions, so the
    two cannot drift (Administrator,
    [#2108](https://github.com/epiphany40223/parishkit/pull/2108)): today
    Census changes, Ministry requests, Pledges, Additional information
    and Limitations. Each is a grid of
    link cards (the UX conventions' Overview pages rule, from
    [#1673](https://github.com/epiphany40223/parishkit/issues/1673): the
    stage, its count, what is counted). A stream is shown only when the viewer's menu
    has its page, greyed with the menu's reason while the menu greys it.
  - A panel shows only the stages its stream can reach, each card with its
    count: Census changes To review, Conflict, To enter by hand, Entered
    incorrectly and Not seen in ParishSoft; Ministry requests To review,
    To enter by hand and Not seen in ParishSoft (rosters are never
    written, so a request has no Conflict and is never Entered
    incorrectly); Limitations To review and To handle; Pledges
    To review, Conflict, To enter by hand, Entered incorrectly and Not
    seen in ParishSoft; Additional information To review and To handle.
    Not seen in ParishSoft is the
    [refresh flag](#baseline-refresh-re-evaluation) on Entered by hand
    items, counted beside their stage as each worklist's Stage choice
    counts it, and its card is shown only while some item carries the
    flag, as that Stage choice is
    ([#2101](https://github.com/epiphany40223/parishkit/issues/2101)).
  - A Ministry leader (neither Staff nor an Administrator) knows
    Ministry requests as **Review in bulk**
    ([#2393](https://github.com/epiphany40223/parishkit/issues/2393)):
    their Review work group reads My review work, Review one at a time,
    Review in bulk, and their My review work's Step 2 names its two
    choices the same way, as the menu names its pages
    ([admin portal, menu groups](../admin-portal/spec.md#menu-groups)).
    The review wizard keeps calling the stream Ministry requests.
  - A Ministry leader's My review work has no stream panels: it is two
    large steps, Download the requests and Review the requests (one at a
    time or in bulk), described in
    [a Ministry leader's My review work](../admin-portal/spec.md#a-ministry-leaders-my-review-work)
    ([#2405](https://github.com/epiphany40223/parishkit/issues/2405)).
    Ministry To enter by hand and Not seen in ParishSoft
    are Staff's and open Ministry requests at that Stage, where Roster
    changes to enter was folded
    ([roster entry](../admin-portal/spec.md#roster-entry-on-ministry-requests)).
  - Each card's count is the count its stream's worklist shows for that
    Stage choice, on the same data
    ([#2101](https://github.com/epiphany40223/parishkit/issues/2101)): a
    card with a count opens a list with that many items, and one at 0 an
    empty list. A stage the menu's statement also reads (Census changes To
    review, Conflict, Ready to update and To enter by hand, Ministry
    requests To review and To enter by hand, Cannot participate To review
    and To handle, Additional information To review and To handle,
    Financial To review) takes
    the menu's own read: that statement places each of those streams'
    stored state by stage with the shared stage mapping, and the cards show
    each stage of the same read. The menu shows one number per list, its
    open stages' total (To review; Census changes To review and Conflict
    together), so that number always equals those cards'. The other counts
    (a Census change the parish added, Financial's other stages, and the
    refresh checks
    behind Entered incorrectly and Not seen in ParishSoft) are one more
    statement, run only for the streams the viewer's role may open, plus
    each stream's refresh-check read when it has an item Entered by hand;
    a leader's one count is one read of the follow-up selection, which
    derives the leader's scope in SQL. A greyed stream's cards show no
    number, as its menu entry does. The page's help topic (`start-page`)
    says each count is its list's, and what the menu's one number per list
    counts.
  - A count that cannot be read (a database error, a stored state the
    mapping does not place, the Limitations inputs unavailable) is logged
    and its cards show no number; the page never fails for it. The page's
    name is My review work in its heading, the menu, the trail's root and
    every "Return to" it, for those who land on it. Its menu entry is the
    first of the Review work group, not a Home entry above the groups
    ([admin portal, menu groups](../admin-portal/spec.md#menu-groups)).
  - Each Staff card links its stream's worklist at its Stage,
    `?stage=<value>` (Not seen in ParishSoft's value is `not_seen`), so
    the page opens on the rows counted (Administrator decision,
    2026-10-19,
    [#1818](https://github.com/epiphany40223/parishkit/issues/1818);
    Cannot participate since
    [#2101](https://github.com/epiphany40223/parishkit/issues/2101)). A stage
    link the page cannot use is refused in plain words, as every
    worklist link is.
  - The counts update themselves while the page is open, card by card
    ([concurrency](#concurrency), live while open, #2174).
- **Administrators** keep the full Home and menu, and also get the same
  panels, plus a Ready to update count per stream with its update link;
  while [updating is off](../reports/spec.md#updating-switched-off), only if
  it is not 0.
  As built (#1690), they are one **Review work** panel on Home (placed as
  the [Home page](../admin-portal/spec.md#home-page) list orders it), with
  each stream a group in it; Ready to update is on Census
  changes only (the one stream ParishSoft's API writes) and opens
  [Update ParishSoft](../reports/spec.md#update-parishsoft).

## Review worklist

Every stream's review page is one shared component, the **review
worklist**: the shared [Admin table](../ui-conventions/spec.md#admin-tables)
with the stream's columns, under the stream's filters, with the shared
export below it. Its parts:

1. The page heading and help, then the filters, always open (no
   disclosure), on one compact row at laptop width
   ([worklist filters](../ui-conventions/spec.md#admin-tables), #1653),
   with **Stage** first (To review is the default) and the stream's own
   filters after it. Census changes opens instead on its first choice,
   **To review and Conflict**, which lists both stages together: the menu's
   badge and Home count both, as each needs a person, so the page opens on
   the number they show (the Administrator, 2026-10-31,
   [#2331](https://github.com/epiphany40223/parishkit/issues/2331)). Each
   stage keeps its own choice after it. Spaces at the ends of a search don't
   count, on the page, in its exports and in the
   [review wizard](#review-wizard) (`web/contracts.filters`).
2. The selection bar and table. Columns: the stream's identity columns in
   the shared [column order](../ui-conventions/spec.md#table-column-order),
   each name with its DUID under it; the values (Baseline where a stream
   has one, then the Family's answer, the Reviewer's value where a stream
   has Edit, and ParishSoft now on Conflict, Entered incorrectly and Not
   seen rows); Stage; Submitted and Last decision (who, when, note);
   Actions. Values that belong together share a cell, and a narrow box
   shows each row as a card, as
   [review work tables](../ui-conventions/spec.md#review-work-tables) says.
   Rows are in the shared
   [default row order](../ui-conventions/spec.md#default-row-order) (by
   name) until the reader sorts a column, and keep it for ties after.
3. The shared export pane below the table, as on every report
   ([#1679](https://github.com/epiphany40223/parishkit/issues/1679)).

Census changes, Ministry requests and Pledges say above all this when
[ParishSoft's new data is refused](../ui-conventions/spec.md#pages-that-update-themselves),
since no entry becomes Confirmed until it is taken in.

**An empty worklist** says so once
([#3427](https://github.com/epiphany40223/parishkit/issues/3427)):

- The table's own row says why it is empty
  ([UI-R-031](../../ui-conventions/spec.md#tables)), so the count line above
  the table stays blank rather than also saying "No rows". It keeps its
  height, and the selection bar stays drawn, so nothing moves when
  rows arrive ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
  An in-place answer that empties the list announces the row's words.
- While a search or another filter besides the Stage is set, the row blames the
  filters, never the Stage alone
  ([#4378](https://github.com/epiphany40223/parishkit/issues/4378)): "Nothing
  matches these filters at this stage. Choose another Stage above, search for
  one name only, such as the surname, or choose Clear filters.", or without a
  search "Choose another Stage above, or choose Clear filters to see the usual
  list." At To review and Conflict it says "at these stages". At Every stage it
  names no stage: "Nothing matches these filters. Search for one name only, such
  as the surname, or choose Clear filters.", or "Choose Clear filters to see the
  usual list." Otherwise it says "Nothing is at this stage. Choose
  another Stage above to see more.", or at Every stage "Nothing to review yet."
  Each stream counts its own filters.
- While the file would hold nothing, Export XLSX, CSV and PDF are
  unavailable, focusable and described by the line "Nothing to export yet."
  right under them
  ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)). The
  exports follow the applied filters, so they follow the rows the filters
  select: every in-place Apply, sort, page or decision redraws them, and
  they come back without a reload once rows arrive. Additional
  information's To review and Ignored export together, so its buttons stay
  available while either stage has a request, and its History exports
  every request, current or not. Its **Include complete Staff workflow
  history** box is unavailable with the buttons, described by the same
  line ([UI-R-014](../../ui-conventions/spec.md#controls-and-saving)).
- An export posted for an empty list anyway (a page drawn before the list
  emptied, `pk-admin post` or a hand-made form) still answers with a file
  that holds only its headings, as it always has, rather than a refusal.

No summary tiles or charts sit above the table on a review worklist: the
counts are in the Stage filter's choices and on My review work. A stream's
statistics stay on its report page. An **Add** button sits in the selection
bar for readers allowed to add on that stream, and opens the stream's own
value editor (for a Ministry, a Member and a Ministry picker scoped to the
reader). The bar has no way into the [review wizard](#review-wizard): it
starts from the menu or My review work
([wizard entry points](#wizard-entry-points)).

Each Stage choice's count is the number of rows that choice lists under
the other filters, so it changes as they do. A worklist lists every
Family's items, Families no longer in this campaign included, since their
answers still need a decision. The report pages count only the Families in
this campaign today by default
([population of report figures](../ui-conventions/spec.md#population-of-report-figures)),
so a worklist can count more (Pledges more pledges than Financial
stewardship). Each worklist's help topic says so (its About panel did until
[#3196](https://github.com/epiphany40223/parishkit/issues/3196)), and on the Family-named
worklists (Pledges, Limitations, Additional information, Census changes)
such a Family's name carries the shared
[No longer in this campaign](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
badge, and the worklist's downloads say the same words in their
ParishSoft status column. Ministry requests names Members, which that badge
never names, so only its help topic says so (to a Ministry leader too,
without the comparison with the report pages, which a leader cannot open)
([#2331](https://github.com/epiphany40223/parishkit/issues/2331)).

### Testing answers on a worklist

A worklist lists the [answers that count now](../reports/spec.md#answers-that-count-now)
([#3151](https://github.com/epiphany40223/parishkit/issues/3151)): while
the site is in Testing mode with an active rehearsal, that rehearsal's
items, to everyone who may open the page (a Ministry leader, their own
Ministries' requests, as with live ones); otherwise the live ones, as
before. All five worklists do, with each Ministry request's follow-up page
and each Information request's page. Beside the live rules:

- **Pledges** lists each Family's latest Testing pledge, to the same
  readers (Administrators, and Staff with the [Family pledges
  designation](../spec.md#family-pledges-designation)), and
  **Limitations** each Family's latest Testing answers, its Cannot
  contribute rows included.
- **Additional information.** A Testing response makes, replaces and
  withdraws a stored request as a live one does (`responses/followup.py`),
  among its own rehearsal's. One submitted before frozen migration 0238
  made none: until the Family's next Testing response makes its request,
  the list and the request's page read that text from the answers
  themselves (`reports/information_testing.py`), at To review, or History
  once replaced or cleared. Such a row offers no decision, because there is
  no stored request to decide, and says so on the line under its stage,
  outside the Family's shortened text: "This can't be decided: it was sent
  before Testing requests could be. The Family's next Testing response
  makes one that can." The Family hub's Additional tab says the same after
  that row's stage. The export and report emails read a rehearsal's
  requests the same way, so a decision on a stored one shows there as a
  live one's does
  ([Testing answers in an export](../reports/spec.md#testing-answers-in-an-export),
  [Testing figures](../report-emails/spec.md#testing-figures)). A
  request's page shows the Family's contact details as for a live request
  (Staff and Administrators only, whom the publish flags do not limit).
- **Review one at a time** starts a run of the answers that count now, and
  its start page and each run page have the notice. A run's pages read its
  items among the answers that count when the page is drawn, so a run left
  open when those change (a new rehearsal, go-live) lists nothing and offers
  no action. An Additional information text with no stored request is no
  page of a run.

**Reviewing them.** Staff rehearse their whole job on Testing answers, up
to the write to ParishSoft (the Administrator's decision, 2026-12-12):

- **Every stream's Testing items** take every decision a live item takes:
  each [individual action](#individual-actions), the bulk decisions, Add
  with its later steps, and a Ministry request page's follow-up and Entered
  in ParishSoft tick, on the pages, in the Family hub and on Review one at a
  time, by the same roles, with the same versions, notes, refusals and audit
  events. A decision is saved as a live one's is, on the Testing item, and
  go-live deletes it with the item
  ([Production-transition cleanup](../background-processing/spec.md#production-transition-cleanup)).
- **Which items.** A decision is admitted only when its item is live, or
  belongs to the current active rehearsal of a draft campaign in Testing
  mode with the go-live gate open. So an earlier rehearsal's item (a
  stopped go-live whose cleanup did not finish) takes none, and no Testing
  item takes one while go-live deletes them: a record made then would be
  missing from the cleanup's sealed inventory, and go-live could not
  finish. One SQL function holds the rule (`stewardship_answers_open_v1`,
  frozen migration 0235); every stream's review guard (the pledge,
  limitation and Additional information ones since 0238), the plan guard
  and the refresh check guards ask it, and the services ask the same function
  (`responses/open_answers.py`). What a decision compares its item with (a
  later response, another request of the Member, another open change of the
  field, the item's other decisions) is of the item's own mode and
  rehearsal, so a Testing decision never touches a live record, nor a live
  one a Testing record. A Family's
  `effective_submission_id` and `first_live_submission_id` name live
  responses only, as before.
- **A Limitations answer** is named on the page by its Family's and
  Member's DUIDs, which a live answer and a Testing one share. A Testing
  answer's name therefore also says its rehearsal (`answer_id`), and its
  decision is refused unless that rehearsal's answers may be reviewed, so it
  never lands on a live answer, nor a live one's on it.
- **Versions.** A Family's pledge decisions, and one limitation answer's,
  are numbered in one sequence whatever answers they were made on, as their
  unique keys require; only the decisions on the item's own answers place it.
- **Financial stewardship** counts an edited Testing pledge at the
  Reviewer's value, as it does a live one, and so do the Response
  dashboard and a Testing report email's figures
  ([values in force](../reports/spec.md#values-in-force-on-financial-stewardship),
  [#3173](https://github.com/epiphany40223/parishkit/issues/3173)).
- **Add** needs a Family that responded in the same answers: in Testing, in
  the current rehearsal. A parish-added census change names no response, so
  it belongs to the rehearsal under way when it was added
  (`stewardship_addition_rehearsal_v1`).
- **Update ParishSoft** opens from Census changes as in Production. Its
  check reads ParishSoft and plans the accepted Testing changes; the plan
  is marked Testing, its page says that nothing is written or marked, and
  nothing is.
- **A ParishSoft refresh** stores ParishSoft's new value on an open Testing
  change, and records [refresh checks](#refresh-checks) for decided ones and
  for the rehearsal's pledges, as for live items (both only read
  ParishSoft), while the rehearsal is open. Start go-live begins a refresh
  beside its cleanup: that one skips every Testing item. A Member the Family added is not linked to a ParishSoft
  Member in Testing (`AddedMemberLink` is live only).
- **Counts.** The menu's badges, Home's Review work, My review work and
  Data to fix in ParishSoft count every stream's items as its page lists
  them: the rehearsal's in Testing mode. (An Additional information text
  with no stored request offers no work, so it is not counted.)
- **Starting a review one at a time** is refused (409, "Going live is under
  way, so a review can't be started until it finishes or is stopped.")
  while the go-live gate is closed, and the run's SQL guard
  refuses it, so no run is stored after the cleanup listed them. The guard
  locks the campaign's row and then its credentials row, the order a
  ParishSoft refresh, campaign mail and Start go-live take them in, so a
  review started in Production never deadlocks with one of those.

On every list:

- The shared [Testing answers notice](../reports/spec.md#answers-that-count-now)
  opens the table region (on a follow-up page, it sits above the request),
  saying the items are Testing answers that going live deletes, with every
  decision made on them, and that nothing is written to ParishSoft.
- The export holds the Testing answers the list shows, and its file says so
  ([Testing answers in an export](../reports/spec.md#testing-answers-in-an-export)),
  a Ministry leader's Step 1 on
  [My review work](../admin-portal/spec.md#a-ministry-leaders-my-review-work)
  included.
- A Ministry leader sees only the contact details the Member publishes: a
  Testing request is no one's consent
  ([the rule](../reports/spec.md#ministry-change-summary)).

### Individual actions

Each row draws its actions as
[row action](../ui-conventions/spec.md#row-actions-and-confirmation) icons
that are [decision toggles](../ui-conventions/spec.md#decision-toggles): the same icons at every stage (hidden,
not disabled, by [role](#role-specific-actions)), each offered only while
its stage allows it and otherwise unavailable with its reason:
Accept (check), Edit (pencil; opens the stream's own value editor: for a
pledge the amount and frequency, for a Ministry request the Ministry list
scoped to the reader), Ignore (eye struck through), and, in the update
phase, Entered by hand / Handled (check in a box), on accepted rows only
(never To review or Conflict, #1890). Back to review has no icon of its
own: it is the pressed icon of the latest state in force, chosen again
(an item confirmed with no decision behind it, such as a change
ParishSoft already held, draws Accept pressed as "Already in
ParishSoft"). A census addition's Back to review is
worded **Not entered yet**, and it offers **Withdraw** (a circled minus)
in both states (#2041,
[role-specific actions](#role-specific-actions)). A row
whose value ParishSoft already holds before its step says "ParishSoft
already holds this value." on the line under its stage
([rule 1](#baseline-refresh-re-evaluation); a pledge has
[its own words](#financial-stream)). The line appears only on a row
that has something to say, not reserved (an Administrator exemption from
[no layout shift](../ui-conventions/spec.md#no-layout-shift)). A census New
Member Entered by hand also offers Correct (or Add) the ParishSoft Member DUID
(pencil, after its selected mark;
[refresh checks](#refresh-checks)). Each takes the optional note in the
shared confirmation dialog; Back to review requires it only on a
[terminal stage](#undoing-a-terminal-stage), whose dialog, title included,
says where the row goes (on an Ignored row the note stays optional, #1889). On Ministry requests
a line under the note says
[who reads it](../admin-portal/spec.md#follow-up-workflows) (#4060). The Family hub
draws the same buttons and dialogs on its changed rows, posting to the
stream's page (#2064,
[hub row actions](../admin-portal/spec.md#hub-row-actions)).

**Names.** A row's box, buttons, their undo and its dialogs name the row alike
([UI-A-003](../../ui-conventions/spec.md#accessibility)), with the Family's name
and DUID, since names repeat: "Home address for Baker, John and Mary (Family DUID
1002)", "Mobile phone for Pat Smith (Family DUID 1002)", "the answer of", "the
request from" or, on Pledges, the Family alone; "Family DUID 1002" where there is
no name (`review_worklist.with_family`,
[#4347](https://github.com/epiphany40223/parishkit/issues/4347)). The dialog is
the last check before a decision, so it must say whose value it is. Family hubs
and Review one at a time, whose heading names the Family, use the same names, so
that a decision reads alike wherever it is made. Ministry requests, whose rows
don't give the Family, have [their own](../admin-portal/spec.md#follow-up-workflows).
A notice stays short, since its one line (three on a phone) cuts what does not
fit (#4299).
Rejected: naming the Family only in the dialog's text, which leaves the buttons
alike for a screen reader.

A worklist's server-rendered page holds every decision as a complete form
([AUTO-R-016](../../automation/spec.md#page-documents)), so
[`pk-admin post`](../admin-automation/spec.md#generic-interface) submits it
as drawn (#2780): each row's own hidden decision form, `PREFIX-decide-ID`,
holds the row's item, version and request key and the optional note, with
one submitter (`decide`) per decision the shared dialog would record for
it; the row's Edit and Entered by hand forms, Add's form and the bulk
bar's form hold their decision fields too (the bulk bar's as an empty
`bulk` choice), which the dialogs' script also sends from the icon or
button. A decision that stands, a repeat of a recorded one included, marks the
worklist's notice line `data-pk-outcome="saved"`, since it answers in place
with 200. One that
was not recorded, because the item changed first, marks it `refused`, so
`pk-admin post` exits 1 with the reason `stale_version`
([markers](../admin-automation/spec.md#in-process-dispatch), #3836). On Ministry
requests a repeated Accept, Edit, Ignore or Back to review is compared with what was
first posted, never with the request as it is now, also for a reader who has since
lost its Ministry; the key of one with another of them is refused (#3841). The
Family hub and Review one at a time post to the same pages.

### Selected-state icons

A row's decision is shown on its action icons, not only in the Stage
column: Accept, Ignore and Entered by hand / Handled follow the
[selected state](../ui-conventions/spec.md#row-actions-and-confirmation) rule, and choosing the selected icon again is the row's undo, Back to review
([decision toggles](../ui-conventions/spec.md#decision-toggles), #2131).
Ministry requests uses it too.

### Bulk actions

Selection boxes and the bulk bar follow the
[row action](../ui-conventions/spec.md#row-actions-and-confirmation) rules (several rows, by role): a row has a box when it
offers any action the bar has. The bulk bar offers Accept,
Ignore, Back to review and Entered by hand / Handled, and on Census changes
Withdraw while the page lists a change the parish added (#2041)
([prerequisite gates](../ui-conventions/spec.md#prerequisite-gates)), with
the exact count in the dialog, whose words for Entered by hand speak of one
item or of several
([#3759](https://github.com/epiphany40223/parishkit/issues/3759)). For several,
every action's dialog says "If someone else changed one of them first, nothing is
recorded." ([#4299](https://github.com/epiphany40223/parishkit/issues/4299)). Edit, Add and a New Member's Member DUID
correction are one item at a time. The
typical flow the Administrator described is a handful of Edits, then select
all on the page and Accept; pledges work the same way.

### Concurrency

Every decision is checked against the item version the row showed, as
census review and the Ministry follow-up forms already are; a row someone
else (another reviewer, or the Family resubmitting) changed first is left as
it is and the notice says so. Bulk decisions are all or none, and the notice of a
refused one says first that none was recorded, with the number of rows sent, since
naming only the changed row would read as if the others were
([#4299](https://github.com/epiphany40223/parishkit/issues/4299)): "None of the 50
was recorded. Smith was changed by someone else. Choose the button again for the
others." It does not say where the changed row is, which may have left the Stage
shown. Rows that did not change stay ticked. A row refused for a reason of its own
may be one of those, and no longer offer the action, so that notice says to untick
it if it is still listed.

Two refusals may leave a wrong entry in ParishSoft, so their notice says what to
do there ([#4358](https://github.com/epiphany40223/parishkit/issues/4358)):

- Entered by hand on a row that holds that mark already, confirmed by a refresh
  since or not: "Not recorded: already marked Entered. Look in ParishSoft: if it is
  there twice, remove one (Smith)." ParishSoft decides, not the reader's memory:
  a colleague may have marked what the reader typed. It is said only when the
  locked row holds the mark, never of a New Member's Member DUID corrected twice.
- Entered by hand on a pledge that the Family changed meanwhile: "Not recorded:
  the Family has answered again. If you typed the earlier amount, correct it in
  ParishSoft (Smith)." Another decision on it, or one on a pledge that the Family
  sent again unchanged, says only that the Family has answered again. Unchanged is
  when the pledge to enter now, decided again or not, is the one the page showed.

For several rows it counts those with the mark: "None of the 50 was recorded: one
is already marked Entered. Look in ParishSoft: if it is there twice, remove one
(Smith). Choose the button again for the others.", or "10 are already marked
Entered. Look in ParishSoft: if any is there twice, remove one (Smith and 9
more)." It tells of a row with the mark before one that a Family answered again,
and of that before one that only changed. It leaves out the last sentence when
every row sent has changed. The row's name comes after what to do, since the line
cuts its end and a name can be long; a screen reader reads it whole. The refusal
page of a request's own Entered by hand says the same.

When a decision was recorded
but its page can't be drawn, the answer is a 503 page, never a typed refusal: the
dialog then says to reload the page and check whether it was done. A pledge's
version also advances with every refresh check of it
([Financial stream](#financial-stream)), so a decision is never applied over
a Confirmed or Conflict the reader was not shown.

A review worklist shows that notice on its notice line, above the table. A
Family hub tab and a review wizard page show it above the rows it is about
([#3756](https://github.com/epiphany40223/parishkit/issues/3756)):

- Each section whose rows offer actions keeps the line's room while it is
  empty, so nothing moves when it shows
  ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
- It has the stream page's own words, in the tone of a caution and after its
  icon ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status)). While it
  shows, it stays at the top of the window as the
  rest of the tab scrolls, and a control that takes focus stops clear of it.
- It stays until the reader's next decision redraws the section. If the
  redrawn section has no such line, because its rows no longer offer an
  action, the notice comes first in it. The page's live check keeps it in
  the same way.
- Focus goes back to the row's button, as after a decision that stands. The
  page's status line says the words to a screen reader, so the shown line is
  no live region and takes no focus.
- A decision that stands shows no line there: the row shows it, and the
  status line says it.

A Ministry request's version does not advance when Staff mark it Entered by
hand or a refresh Confirms it: each is a row of its own. So each of its
decisions, single or bulk, on Ministry requests, a Family hub or through
`pk-admin post`, also carries the stage its reader saw
([#3752](https://github.com/epiphany40223/parishkit/issues/3752)). The check
runs beside the version's, in the same transaction and under the same lock,
and a request at another stage now is changed by someone else, as above.
Otherwise a Back to review meant to undo an Accept would remove a
colleague's mark made since. A Ministry leader's form carries Accepted for
both stages of the update phase, never which one
([Role-specific actions](#role-specific-actions)). A post without a stage,
from a page drawn before the forms held one, is checked by its version
alone, so every action of a page left open over an update keeps working; the
page sends the stage once it is loaded or redrawn.

The decisions of Census changes and Pledges carry that stage too
([#4406](https://github.com/epiphany40223/parishkit/issues/4406)): a refresh
check moves a census change, and an update of the site can move any item, while
the version stays. A change or pledge at another stage now is changed by someone
else, as above, instead of a refusal that says only to check the choices, or a
Back to review that would undo a Confirmed the reader was not shown. So is a
final census change that a later answer of the Family replaced, whose row offers
nothing any more. Pledges check the stage beside the version; Census changes
check it just before the transaction that records the decision. A decision
that the stage doesn't offer is never recorded, whatever the page sent; without a
stage it is refused as before. Limitations and Additional information need none:
they already answer an action that the item's stage doesn't offer with that
notice.

The Entered by hand toggle on a request's own page is checked by the mark's
sequence, and also by what else can move without it: marking carries the
request's version, since a request sent back and accepted again, perhaps for
another Ministry, keeps its sequence; undoing carries the stage shown, since
a refresh may have Confirmed the request. If either changed, nothing is
recorded and the page answers as for a stale follow-up save. A page drawn
before the forms held them is checked by the sequence alone.

**Live while open** (Administrator, 2026-10-25,
[#2174](https://github.com/epiphany40223/parishkit/issues/2174)). Two
reviewers, such as two Ministry leaders of one Ministry, or a leader and
Staff, can have the same item open at once. The version check keeps the data
safe, but each open page also shows a decision made elsewhere without a
reload, under the general rule
([pages that update themselves](../ui-conventions/spec.md#pages-that-update-themselves),
its items others change). Each of these is a **review region**: every review
worklist's table (Census changes, Ministry requests, Pledges, Additional
information, Limitations), each Family hub tab's changed rows
([hub row actions](../admin-portal/spec.md#hub-row-actions)), a New Member's
addition line included, each review wizard page's section
([wizard concurrency](#wizard-concurrency)) and the Review
work counts on Home and My review work ([role views](#role-views)).

- **One read.** About every 60 seconds, and at once when the tab is shown
  again or the window regains focus, a region sends the items it drew in
  one passive GET of its page's own address (`live=`): each item as a short
  key of its id and a token of what its row shows (its identity cells,
  such as the Family's or Member's name, its version, stage and the
  stream's line under it, values, Submitted time, last decision and offered
  actions; a card's count and link). An identity cell's link is not
  compared: an item page's link carries the page's remembered view
  (Ministry requests' `queue`), which a check may hold differently while
  the cell shows the same name. A
  worklist's read takes those items at every stage (History too, where the
  stream lists one), within the reader's scope, through the stream page's own reader and row
  decoration, not through the page's filters: an item that moved to another
  stage is still found, so its row updates instead of going. A hub tab's
  read is its tab's own address (the Family's items, every stage but
  History); the counts' read is My review work's own counts, which Home's
  panel shows too. Each is one read of its stream, as the page's own, so a
  region costs no more per check than a view, and never one query per item.
  Ministry requests reads its remembered view's filters and Members choice,
  so its rows are decorated as the page decorated them. A region of more
  than 300 items (All on a long list) sends 300 per check, in turn, so every
  item is checked.
- **The answer.** The server answers with the items whose token changed,
  drawn exactly as the page draws them, or with nothing when none did. The
  page redraws each changed item in place: its row (stage chip, values, Last
  decision and icons, enabled or not as its new stage allows) and its own
  Edit and Entered by hand dialogs, whose forms keep the view the page
  shows. A worklist's check sends its table's optional columns (ParishSoft
  now, the selection boxes), and its answer draws them as the page's table
  does whatever the reader may now decide (a campaign held since the page
  was drawn offers no bulk action, so a redrawn row's selection cell is
  empty), so a redrawn row has the cells its table has. A row whose answer
  still has other cells is a misfit. Only an answer that is the whole
  region, a hub tab's or a review wizard page's own page, redraws a
  misfit's region whole (when a hub
  tab's columns themselves changed: a Reviewer's value column an Edit
  brings), its open disclosures kept open. So does a New Member's addition
  line whose new buttons open a dialog the page was drawn without (the
  campaign was held then). A worklist's answer holds only
  its changed rows, so it never replaces the table (that would drop the
  other rows, their sort and the pager): a misfit row keeps its cells, takes
  the new token and shows its tag, and is redrawn at the reader's own next
  redraw. The row carries a short **Changed by someone else** tag under its
  stage until the reader's own next action redraws the table, but only when
  what it shows changed (its identity, values, stage or last decision): a
  row whose offered actions alone changed, such as when the campaign was
  held, is redrawn without one. On a row marked Entered by hand since the page drew
  it, the tag says instead "Already marked Entered. Look in ParishSoft: if it is
  there twice, remove one."
  ([#4358](https://github.com/epiphany40223/parishkit/issues/4358)); a Ministry
  leader, who isn't told of the mark, never sees that. A card's count changes in place, with no
  tag.
- **Nothing moves.** Rows never move, re-sort, appear or disappear: an item
  no longer at the filtered stage stays where it is with its new stage, and
  an item new since the page was drawn (a Family's later answer, someone
  else's Add) is listed at the reader's own next redraw, as is an item that
  could no longer be found. The Stage filter's counts do follow a row that is
  redrawn at another stage
  ([#4460](https://github.com/epiphany40223/parishkit/issues/4460)): the row
  says which choices count it (`data-live-stage`), so the page takes one from
  the count it left and adds one to the count it joined, and the server reads
  no count again. The chosen Stage stays, nothing is announced, a flag's choice
  that the page was drawn without is not added, and the counts wait while focus
  is in the menu, which may be open. No card appears or goes. The region waits while
  the reader is busy as the general rule says and, besides, while focus is
  in it or the pointer is over it, so nothing changes under the reader's
  hand; it checks again 5 seconds later.
- **Audit and sign-in.** A check never extends the sign-in: every stream
  view, the hub and the counts read a request carrying `live=` passively,
  whatever its headers say. One that finds nothing changed records nothing.
  One that brings changed items in records the page's own audited view (its
  count the items brought in) marked automatic, as a report's re-read for
  newer figures does. A check that fails records the view's FAILED
  completion, marked automatic too (the counts, whose dashboard view has
  no completion, record nothing for one). Ministry requests and Additional
  information, whose views record a start and a completion, record only the
  completion then, and the counts record the dashboard view.
- **Failures.** As every periodic re-read: a failed check is tried again at
  the region's pace, after three in a row the region says it could not
  check, and a refusal stops the checks and says so.

## Review wizard

Status: **approved; slices 1 to 4 built**
([#2123](https://github.com/epiphany40223/parishkit/issues/2123)); the
flow, behaviour and shared-code requirement below, and the page scope,
waiting set, start page, Limitations pages, navigation rows, keyboard,
menu and dashboard entries, are the Administrator's decisions of
2026-10-24, and the spec was approved on 2026-10-24 with three changes:
Finish opens My review work, runs have no time limit, and a reader may
have several runs (one per tab). The Administrator's pk-local findings of
2026-10-25 (R52 Part W) then removed unfinished runs from the interface:
a run is never listed, offered or resumed, and starting one replaces the
reader's earlier open runs
([wizard run lifetime](#wizard-run-lifetime)). Its first three slices are built: the
run storage, the start page, the page frame with its navigation, the menu
entry and the dashboard card (#2123, slice 1 of the
[delivery plan](#wizard-delivery-plan)), the shared section component and
the Family pages (slice 2), then the Member pages (slice 3), and the
tables' entry buttons (slice 4), since removed from every table
([#2413](https://github.com/epiphany40223/parishkit/issues/2413)).

The review wizard is a third view of the same review data, beside each
stream's [review worklist](#review-worklist) (bulk decisions over a table)
and the Family hub's [row actions](../admin-portal/spec.md#hub-row-actions)
(one Family, every stream). It shows one subject (a Family or a Member) per
page, for one stream, with Previous and Next, so a reviewer reads each
changed value at full width and acts on it, or not, before moving on. It
replaces neither view, and it adds no review logic of its own: the
filters, the rows, the section each page draws and every action are the
code the other two views already run
([wizard shared component](#wizard-shared-component)).

### Wizard flow

1. **Choose the stream.** Census changes, Ministry requests, Pledges,
   Limitations or Additional information, in that order (the wizard's own,
   `review_streams.STREAMS`; R52 Part W2 moved Additional information
   last; the Review work menu and tables keep the menu's order), offering
   only the streams the reader may open
   ([wizard streams and access](#wizard-streams-and-access)). With exactly
   one the choice is not shown: a Staff member or Administrator offered one
   stream sees it named in one line, "Stream: *name*", and a Ministry
   leader, who can review only Ministry requests, sees no stream line at
   all (the Administrator, 2026-11-08,
   [#2397](https://github.com/epiphany40223/parishkit/issues/2397)).
2. **Filter and sort.** Default: everything waiting, sorted by name
   ([wizard filters and sort](#wizard-filters-and-sort)).
3. **Pages.** **Start** fixes the run's sequence and opens page 1. Each page
   shows the items of one subject that matched the filters, with the
   actions the Family hub offers on them, and no tabs
   ([wizard pages](#wizard-pages)). Previous and Next never need an action,
   and the run can be finished without acting on anything
   ([wizard navigation](#wizard-navigation)).

Steps 1 and 2 are two parts of one start page, **Review one at a time**:
the stream is a radio group, and choosing a stream redraws the filter part
below it in place with that stream's filters
([in-place controls](../ui-conventions/spec.md#in-place-controls),
[conditional fields](../ui-conventions/spec.md#conditional-fields)). The
page opens with the reader's last stream chosen, else the first offered.
The page heading is **Review one at a time**; its help is the
`review-one-at-a-time` topic, which its Help control opens (an About this
page until [#3196](https://github.com/epiphany40223/parishkit/issues/3196)):
the pages show one Family or Member at a time, acting is optional, you can
finish at any time, and the lists remain for bulk decisions. A Ministry
leader's sections are shorter and name only their work (#2397).

In Testing mode a review runs over the current rehearsal's answers, and
none can be started while going live is under way
([Testing answers on a worklist](#testing-answers-on-a-worklist)).

A started run is one stream, its filters and sort, the fixed sequence of
subjects and the reader's position in it
([wizard run storage](#wizard-run-storage)). Starting a run deletes the
reader's earlier open runs in the campaign, and an
unfinished run is never offered again
([wizard run lifetime](#wizard-run-lifetime)).

### Wizard streams and access

The wizard reuses each stream page's own access, so a reader can review a
stream one at a time exactly when its Review work page is in their menu:

| Stream | Its page (menu entry) | Who | Subject per page |
| --- | --- | --- | --- |
| Census changes | `census_changes` (`VIEW_CENSUS`, census on) | Administrators, Staff | the Family, then each changed Member |
| Ministry requests | `ministry_report` (`MINISTRY_REPORT`, scoped) | Administrators, Staff, Ministry leaders (their Ministries only) | one Member |
| Pledges | `pledges_to_enter` (`FINANCIAL_DETAIL`) | Administrators, Staff with the [Family pledges designation](../spec.md#family-pledges-designation) | one Family |
| Limitations | `limitations_report` (`CAMPAIGN_REPORT`) | Administrators, Staff | the Family (only with a Family answer: the financial one, its Pledges page, or Cannot attend Mass), then each Member with a Limitations answer |
| Additional information | `information_queue` (`ADDITIONAL_FOLLOWUP`) | Administrators, Staff | one Family |

- A stream is offered while its menu entry is available
  (`admin_navigation`'s `Entry` for that page, campaign condition
  included); a greyed entry greys its choice with the menu's reason
  ([unavailable menu pages](../ui-conventions/spec.md#unavailable-menu-pages)).
- Every page load and every action re-checks the stream page's own
  principal check (`_principal` of the stream's view), so a role change
  mid-run takes effect on the next page; a reader who lost a stream's
  access gets that page's ordinary
  [denial](../ui-conventions/spec.md#pages-the-role-may-not-open).
- A Ministry leader's pages read through the leader-scoped follow-up
  selection (`ministry_worklist.read_rows`), so a page never names a
  request for a Ministry they do not lead. A Member's name on a leader's
  page is plain text, as Ministry requests draws it; for Staff and
  Administrators every Family name opens its Timeline (`family_link`).
- Each Limitations answer is on the page it belongs to. **Cannot
  contribute financially** is a Family answer, so it is on the Family
  page, which is that Family's Pledges page (the Pledges section, which
  lists the answer as the Pledges table does); a Limitations run's Family
  page also re-checks the Pledges access (`FINANCIAL_DETAIL`), and a
  reader without it never sees the financial answer there. **Cannot attend Mass or
  prayer services** is a Family answer too (the Limitations table's
  Families table), so it is on the Family page as well, for every reader
  of Limitations (#2123 slice 1; it has no Member to go to). Every other
  Limitations answer is per Member and is on that Member's page.
  A Pledges run leaves a Cannot contribute financially Family out
  ([wizard filters and sort](#wizard-filters-and-sort)), so that answer
  is reviewed in Limitations only.
- While other campaign work holds the campaign, pages draw no action icons,
  with the stream pages' reason, as the hub does (`hub_actions.mutable`).

### Wizard filters and sort

The filter part has a **Basic** and an **Advanced** mode, the
[additive editor](../ui-conventions/spec.md#basic-and-advanced-modes) form
of that rule (the mode is not stored; the page opens in Basic, or in
Advanced when it is drawn with an Advanced filter set):

- **Basic:** only work still waiting, plus one **Search** box (the name
  search the stream's table has). "Waiting" is every stage at which a
  person still has something to do on the item, among the stages the
  stream reaches: To review, Conflict, To enter by hand, To handle and
  Entered incorrectly (a Ministry leader: To review; Administrator
  decision, 2026-10-24). Ready to update and
  Updating are not waiting on a reviewer: Update ParishSoft owns them.
  Under **Search name** a short help line, per stream, says what the
  stream's table search matches and that a blank search means every
  waiting item (R52 Part W):
  - Census changes: "Family name, a Member's name, or the Family DUID.
    Leave blank for every waiting change."
  - Ministry requests: "Member's name or the Ministry. Leave blank for
    every waiting request."
  - Pledges: "Family name or the Family DUID. Leave blank for every
    waiting pledge." A second line under it says "Families who answered
    Cannot contribute are in Limitations." (R52 Part W2; see Pledges
    below). Only Basic shows that line, as the Administrator asked;
    Advanced leaves the same Families out.
  - Limitations: "Family name, a Member's name, or the Family DUID. Leave
    blank for every waiting answer."
  - Additional information: "Family name, the Family DUID, or words in
    the information or notes. Leave blank for every waiting item."
- **Advanced:** every filter the stream's Review work table has, drawn by
  that table's own filter template and parsed by its own query class: for
  Ministry requests the Stage, Search Member or Ministry name, Ministry,
  Request and Members (Staff); for Census changes the Stage, Search, How
  it reaches ParishSoft and Kind; for Pledges the Stage and Search; for
  Limitations the Stage, Search and Show; for Additional information the
  Stage and Search. The Stage filter adds one choice ahead of the table's,
  **Waiting** (Basic's set), which is its default here, and leaves out the
  table's **History**: the wizard never offers History, its last choice
  reads **Every stage except History**, a start posted at History is
  refused as malformed, and a History item is never a wizard page (R52
  Part W; the Administrator, 2026-10-25; the tables' own Stage filters
  keep History). On the tables the
  Stage is drawn by the shared worklist, not by the filter template, so
  the start page draws its own Stage select from the same stage lists the
  tables use (`review_streams`), and the tables do not offer Waiting.
  Waiting is
  applied after the table's own read, which is run at Every stage, by the
  same placements the Stage filter uses.
- **Sort:** **Last name (A–Z)** (the default; R52 Part W renamed it from
  Name A–Z, since the shown names are "*Last*, *First*"), **Oldest
  submitted first**, **Newest submitted first**. Last name (A–Z) is the
  deterministic name order of
  [#2124](https://github.com/epiphany40223/parishkit/issues/2124) applied
  to subjects: the shown name casefolded (the Family's for a Family
  subject and for grouped streams, the Member's for Ministry requests),
  then the secondary name, then the DUID, then the subject's campaign
  record id. A subject's submitted time is the newest submitted time among
  its matched items; equal times fall back to Last name (A–Z). For Staff
  and Administrators the Sort is below the filters in either mode. For a
  Ministry leader it is part of **Advanced**, drawn under the Advanced
  filters and shown only while Advanced is chosen; Basic starts with Last
  name (A–Z) (the Administrator, 2026-11-08, #2397).

- **Pledges leave out Cannot contribute:** in Basic and Advanced alike, a
  Pledges run implicitly leaves out the pledge rows whose Family answered
  **Cannot contribute financially** (the rows `pledge_rows` marks
  `cannot_give`), with no filter to bring them back: that answer is
  reviewed in the Limitations run, which keeps including it on the
  Family's page ([wizard streams and access](#wizard-streams-and-access)).
  Only the Pledges wizard sequence leaves them out; the Pledges table
  keeps listing them (when a start would list only those, the start page
  says "Nothing matches these filters." and starts nothing). Whoever may
  review Pledges is offered [Limitations](../reports/spec.md#limitations),
  in every campaign (R52 Part W2; the Administrator, 2026-10-25).

Nothing a reader types reaches an address: the search travels only in the
POST that starts the run, as on the tables
([Admin tables](../ui-conventions/spec.md#admin-tables)).

### Wizard sequence

**Start** reads the stream's rows exactly as its Review work table does,
with the run's filters, and turns them into the run's sequence of
subjects:

1. The stream's worklist read and Stage selection give the matching items,
   each with its placement (the functions are listed under
   [wizard shared component](#wizard-shared-component)).
2. Each item maps to its subject key, `(family_id, entity_kind,
   entity_key)`: the Family's campaign record id (the hub's address key)
   and, for a Member subject, the Member's entity as its change rows name
   it (`("member", DUID)` or `("proposed_member", local id)`,
   `hub_census.Subject.entity`); a Family subject's entity is
   `("family", "")`.
3. Subjects are ordered by the run's sort. In the grouped streams (Census
   changes, Limitations) the sort orders Families, and each Family's pages
   are adjacent: its Family page first, when the Family itself has a
   matching item (a household field in Census changes; in Limitations,
   the Cannot contribute financially or Cannot attend Mass answer), then
   a page for each Member with a matching item, in
   [household order](../ui-conventions/spec.md#order-of-a-familys-members)
   with the New Members the Family added last, as the Family hub's Member
   tabs list them (`household.entity_order`, #3259). A Member ParishSoft no
   longer lists keeps their place in the Family hub, ordered by the type and
   birth date of their last ParishSoft record. Census changes, the wizard
   and the Timeline read the current record, which they no longer have, so
   they order that Member with the other adults. A Family with only Member
   items has no Family page. A New Member the Family added is a Member page in that
   order. In Limitations the Family's financial answer is read from the
   Pledges stream's read with the run's Stage and Search, and every other
   answer from Limitations' own read, so each answer is in the sequence
   once, on its own page.
4. The sequence, and for each subject the ids of the items that matched,
   are stored with the run and never change afterwards
   ([wizard run storage](#wizard-run-storage)). An item acted on stays in
   place with its new stage, so Previous always returns to what was just
   seen. A subject whose items later move out of the filters (another
   reviewer accepted them, the Family withdrew them) keeps its page.

A run holds at most 5,000 pages. A larger selection is refused on the
start page in plain words, "This selection has more than 5,000 pages. Narrow
the filters, then start again.", with a stable error code, and nothing is
stored. A selection with no items says "Nothing matches these filters."
and starts nothing.

### Wizard pages

Each page has, top to bottom:

- **Header:** one consistent header on every page (R52 Part W): the page
  heading names the subject the page decides, and a smaller line under
  it names the Member's Family (the Administrator, 2026-11-08,
  [#2397](https://github.com/epiphany40223/parishkit/issues/2397), for
  every role). The Family line is "Family: *Family name* (DUID *n*,
  envelope *e*)", the Family's name opening the Family hub (for Staff and
  Administrators, `family_link`; plain text for a Ministry leader), and
  ", envelope *e*" only when the Family's ParishSoft envelope number is
  set and not 0, and never for a Ministry leader, who has no use for it
  (Staff and Administrators who also lead a Ministry see it;
  [#4060](https://github.com/epiphany40223/parishkit/issues/4060)).
  On a Family page that line is the heading. On a Member
  page the heading is "Member: *Member name* (DUID *n*)", the Member
  named as the hub's tab names them, the name opening the hub's tab for
  that Member (for Staff and Administrators; plain text for a Ministry
  leader); a New Member the Family added has no DUID yet, so the
  parenthetical is left out and the hub's New Member badge follows the
  name. The Family line follows it as the second line. The second line's
  place is kept, empty, on a Family page, so the navigation row below
  sits at the same spot on every page.
  **Layout** ([#3422](https://github.com/epiphany40223/parishkit/issues/3422)).
  The heading's "Member:" or "Family:" is a small muted label on a line
  above the name, so the name has its line to itself; the Family line
  keeps its label inline. Both lines have fixed heights whatever the
  names, so nothing below them moves
  ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)); their
  rows are sized in lines, so a reader's larger line height grows them
  rather than overlapping them. On a laptop the heading's name and its
  parenthetical share one line, as does the Family line: the
  parenthetical shows whole and the name takes the rest of the line, but
  never less than about ten characters' width. Where the menu is a
  drawer (below 60rem: a phone or tablet) the heading's name has two
  lines at the full width, its parenthetical a smaller muted line under
  it, and the Help control stands beside the label; the Family line's
  name has one line beside its label and its parenthetical a line under
  it. At the usual text size the DUID (and envelope) is never cut, so a
  Family's DUID shows whole from 320 px up. A name is cut short when even
  its lines are too few; with larger text the parenthetical is cut too
  once its line is too narrow, on a laptop only once the name is down to
  its minimum width, so the page never scrolls sideways. A cut name or
  parenthetical shows whole in the shared clipped-name tip on hover,
  keyboard focus and tap
  ([cut-short values](../ui-conventions/spec.md#table-fit-and-row-height),
  [UI-R-030](../../ui-conventions/spec.md#tables)), since a phone has no
  hover; a linked name's tap opens its page, which shows it whole. The
  heading's text still reads "Member: *Member name* (DUID *n*)" for
  screen readers. The browser title is
  "Review one at a time: *stream*, *progress*", without the name, as the
  Timeline's title leaves it out.
  The last breadcrumb says the same, "*stream*, *progress*", so the trail
  does not repeat its parent crumb, Review one at a time; a run that is
  no longer open reads "Closed review".
- **The navigation row, first copy**, with the progress line
  ([wizard navigation](#wizard-navigation)), under the heading and above
  the section. The progress is one line in the
  [stepper](../ui-conventions/spec.md#step-bars)'s place: "Family 12 of
  87" for a Family stream (Pledges, Additional information), "Member 12 of
  87" for Ministry requests, and for a grouped stream the Family's place
  only, "Family 12 of 87", on the Family page and on each of its Member
  pages (R52 Part W dropped a ", Member 2 of 3" suffix, which could read
  as the Family's number of Members). A
  slim bar under it shows the run's progress by page, with no labels, so it
  never wraps.
- **Contact details** (Ministry requests' Member pages only): a short block
  above the section with the Member's email addresses and phone numbers, a
  line each, mail and call links, phones labelled by kind, for every
  reader, as Ministry requests'
  [Member cell](../admin-portal/spec.md#follow-up-workflows) shows them and
  under the request page's contact rule, through the same shared component
  ([#2398](https://github.com/epiphany40223/parishkit/issues/2398)). The
  page lists only requests in force (Every stage leaves out History), so
  the Member's requests on it share one rule; if they ever differ, the
  block shows the request that shares the most. Details read with no
  email and no phone draw the Member cell's "No email or phone given"
  line ([#2414](https://github.com/epiphany40223/parishkit/issues/2414)).
  With no details read it says "No email or phone number is available for
  this Member.", or, in a run of Members no longer in ParishSoft (whose
  values ParishSoft no longer gives), "This Member is no longer in
  ParishSoft, so no email or phone number is shown." The Family hub's
  Member tabs show no such block.
- **The section:** the subject's matched items of the run's stream, drawn by the
  shared section component the hub's tab draws
  ([wizard shared component](#wizard-shared-component)): the Changed
  table (Field, Baseline, Family's answer, Reviewer's value while any row
  has one, Stage, Actions while any row offers one), the census Show
  unchanged disclosure, and each row's icons and dialogs, with no tab
  frame. The section shows only the items that matched the filters when
  the run started (the ids stored with the subject, so the search needs no
  storing), each at its live stage, with the stage chips showing what
  still waits. An item a resubmission replaced is shown by its
  replacement. Under the section one quiet line names what the filters
  leave out: "*n* more in this stream for this Family are filtered out." (or
  "…for this Member…"), the subject's other items in the stream at every
  stage but History, and no line when there are none. The line is plain
  text, with no link and no control, so it never moves anything; the full
  subject is on the Family's Timeline.
- **The navigation row, second copy**, at the bottom. The page has no
  footer links (R52 Part W; the Administrator, 2026-10-25): the stream
  page is in the menu, and the header's Family name opens the Family hub.

A page whose subject has nothing left in the stream for this reader (the
Family withdrew every change, a Member left the Family, a Family left the
campaign, or the reader lost access to the subject's items, such as a
Ministry leader who no longer leads the request's Ministry) names nothing:
its heading reads "No longer listed", the second line is left empty,
and the section says "This Family is no longer listed
for this stream." or "This Member is no longer listed for this stream.".
It keeps Previous and Next. The stored ids are never shown, so a run
started earlier never shows a name the reader may no longer see (#2123
slice 2). No run reaches such a page by its filters alone: the wizard
offers no History stage ([wizard filters and sort](#wizard-filters-and-sort)),
which closes the earlier open point about runs started at History.

### Wizard navigation

- **The rows.** **Previous**, a centered **Finish**, and **Next**, in the
  three fixed slots of the
  [stepper button row](../ui-conventions/spec.md#stepper-button-row), at
  **both the top and the bottom** of the page: the same controls twice,
  each row carrying the progress ("Family 12 of 87", with the slim bar).
  As in the Family form's row, Previous is always on the left, Finish
  always in the middle and Next always on the right: page 1 keeps
  Previous's slot empty, and the last page keeps Next's slot empty while
  Finish stays in the middle (R52 Part W; the Administrator, 2026-10-25),
  where it is then the primary button (unlike the Family form's Review,
  whose Submit takes Next's slot,
  [#3087](https://github.com/epiphany40223/parishkit/issues/3087)). The top row sits directly
  under the fixed-height header, above the section, so nothing above it
  changes height; the bottom row is pinned to the bottom of the screen as
  the Family form's is (#2063). Neither row moves as the content changes:
  Previous and Next sit at the same screen spots on every page, whatever
  the section's height and whatever an in-place redraw adds, so a reader
  clicking Next repeatedly never has the button move under the pointer
  ([no layout shift](../ui-conventions/spec.md#no-layout-shift)). The
  progress text is fixed-width in its slot and the same in both rows.
  With larger text on a phone the rows wrap onto two or three lines
  rather than run past the screen's edge, the same on every page, and
  the pinned row then leaves out its copy of the progress (the
  [stepper button row](../ui-conventions/spec.md#stepper-button-row)'s
  review wizard entry;
  [#3433](https://github.com/epiphany40223/parishkit/issues/3433)).
  The page's bottom scroll padding is the pinned row's height, measured
  as it wraps, so a control that Tab or a script scrolls to stops above
  that row, as on the Family form, and keyboard focus is never hidden
  under it (WCAG 2.2 2.4.11,
  [UI-A-001](../../ui-conventions/spec.md#accessibility)).
- **Decision buttons.** The section's decision buttons follow the
  portal-wide toggle pattern of
  [#2131](https://github.com/epiphany40223/parishkit/issues/2131): a
  chosen decision is pressed, and clicking it again undoes it, so the
  wizard's pages have no separate Back to review buttons.
- **Acting is optional.** Previous and Next never ask, save or discard: a
  decision is recorded only by its own dialog, at once, as on the hub. A
  dialog that is open blocks the row as every modal does.
- **How they move.** Previous and Next are small POST forms (CSRF, the
  run's id and the target position): the server records the new position
  in its own short work transaction and answers 303 to the page's address,
  `reports/review/<position>/?run=<run id>`, so the browser's Back and a
  reload show a page, the position survives a sign-out, and a GET never
  writes. A page reached by Previous or Next puts focus on the control that
  was used (in the top row or the bottom row), without scrolling the
  page, so pressing Enter again moves on and both rows stay at their
  screen spots.
- **Finish** marks the run finished and opens **My review work**, whose
  counts reflect what was done in the run. Leaving by the menu or a link
  leaves the run as it was, but nothing offers it again
  ([wizard run lifetime](#wizard-run-lifetime)).
- **Keyboard.** The buttons are ordinary buttons in reading order. There
  are no keyboard shortcuts (Administrator decision, 2026-10-24).

### Wizard run lifetime

Unfinished runs are not resumed (R52 Part W; the Administrator,
2026-10-25: staff and leaders start the wizard again). Nothing lists or
offers a reader's unfinished runs: the start page has no list of them,
and the dashboard pane always opens the start page. The run row stays, because Previous and Next
move through its stored sequence and position
([wizard run storage](#wizard-run-storage)), so a page's address, the
browser's Back and a reload keep working while the run is open.

**Start** (on the start page, the only way in;
[no table entry](#wizard-entry-points)) deletes the reader's
earlier unfinished runs in the campaign in the same transaction as the
new run's insert (two starts at the same moment may each leave a run, which
nothing lists and the next start deletes); a
refused start (nothing matches, or too many pages) leaves them as they
are. A finished run keeps its row and is never offered again.

When no stream is offered to the reader, the start page answers 403. A
Ministry leader who leads no Ministry gets the plain sentence the
Ministry pages give them ([Ministry leaders from
ParishSoft](../admin-portal/spec.md#ministry-leaders-from-parishsoft),
`reports.ministries.unscoped`, #2165), not the generic sign-in denial;
the page reuses that code, so the wording stays in one place. Any other
reader keeps the generic denial, and a signed-out reader goes to
sign-in.

A page address carries its run's id. A run that was finished, or
replaced by a newer start (in this or another tab), says "This review is
no longer open." with a link to the start page, **Start a review**; it
is never an error page.

### Wizard run storage

One row per run, `stewardship_review_run`; a start deletes the reader's
earlier unfinished runs in the campaign, and finished ones stay:

- `id` (uuid), `user_id` (the portal user, deleted with it),
  `campaign_id` (deleted with it), `stream`, `filters` (jsonb: the
  stream's closed filter values and the Basic or Advanced mode; the
  search text is never stored, only whether one was used), `sort`, `subjects` (jsonb array of
  subject keys, each with the ids of its matched items, at most 5,000
  subjects), `position`, `finished_at`, `created_at`,
  `updated_at`; indexed on `(user_id, campaign_id)`, not unique.
- The keys and item ids are record ids and DUIDs only, never names or
  values, so the row holds nothing the stream tables do not already hold.
- **Retention:** an unfinished run stays, with no time limit, until it is
  finished or its reader starts another run, which deletes its row
  ([wizard run lifetime](#wizard-run-lifetime)). A finished run keeps its row
  (it is not offered again) until the user or campaign is removed, which
  deletes it by the model's cascade (`on_delete`; the foreign keys are
  Django's own, which the model contract compares with the installed
  schema, so the database itself does not cascade, and nothing deletes a
  portal user or campaign row in SQL). The rows are bounded by the runs
  readers start, each at most 5,000 subjects of ids.
- **Migration: yes**, frozen file **0178** (`0178_review_run.sql`,
  assigned centrally), whose guard keeps a started
  run's user, campaign, stream, filters, sort and sequence fixed, its
  position inside the sequence, and a finished run unchanged. A run's
  position must outlive the sign-in, so the Django session (`report_paging.remember_queue`'s store) cannot hold it. The
  table is one new forward migration with its frozen SQL file under the
  [post-launch schema policy](../operations/spec.md#post-launch-schema-policy),
  with the web role's grants, the schema inventory and baseline entries,
  and the restore and purge coverage the schema audit requires.
  It writes nothing to any existing table.
- **Audit:** no new audit action. A page's read is audited as its stream
  page's view (the count of items shown), and a run's start as that
  stream's view of the matching items; each decision is audited by its
  stream page, as from the hub.

### Wizard concurrency

- **Live on load.** The sequence is fixed, but each page reads its
  subject's items when it is drawn, so it shows the stage another reviewer,
  a refresh or the Family's resubmission left. A Family that answered again
  shows its new items in place of the replaced ones.
- **Stale actions refused as today.** Every action posts the item's
  version (and a Ministry request's stage) as the page drew it to the
  stream's own decision path
  (`review_worklist.record`), so a decision over a change someone else made
  first is refused with the stream's notice
  ([concurrency](#concurrency)), and the section is redrawn in place from
  the page's own address showing the live stage.
- **Two tabs.** A run started in another tab replaces this tab's run,
  whose next page or move says the review is no longer open; two tabs on
  the same run are last-write-wins for the position.
- **Live while open** ([#3803](https://github.com/epiphany40223/parishkit/issues/3803)).
  A page's section is a review region ([concurrency](#concurrency)), as a
  Family hub tab's rows are: the same check, answer, tag, waits, audit (as
  its stream page's view) and failure words. So an item a colleague
  decided shows its new stage and the actions that stage offers, with the
  Changed by someone else tag, while the page's subject, sequence and
  position never change under the reader. The reader's own decision
  redraws the section, so it shows no tag. Its own rules:
  - Each check is a request for the page, so it passes the run's, the
    stream's and the reader's scope checks again. One for a run that is
    finished or replaced is refused (410): the checks stop, and the page
    asks for a reload, which says that the review is no longer open.
  - A Member's Contact details are redrawn with their first request's
    row, and stay one block in their place when another request has become
    the first.
  - The bottom row is pinned to the screen's bottom, so a section that
    grows or shrinks moves it only once the page is scrolled past its top.
    Then the section also waits while the pointer is over either
    navigation row or anything else below the section (a page that gets
    shorter also pulls the scroll back, which moves what is above it).
    Until then it does not, since the pointer usually rests on Next.
  - Reloading the page by itself was rejected: it would drop a note that
    somebody is typing.

### Wizard entry points

- **Menu.** **Review one at a time** is an entry of the Review work menu
  group, ahead of the five streams: the first for Administrators, and the
  second for Staff and Ministry leaders, after their My review work
  ([#2391](https://github.com/epiphany40223/parishkit/issues/2391)). It is shown
  while at least one stream is offered (a new `Entry` whose availability is any of the five pages'),
  and named in the trail and every "Return to".
- **No table entry.** No review table has a way into the wizard, for any
  role: the **Review these one at a time** button that slice 4 put first
  in each table's selection bar, posting the table's view to the start,
  is gone, with its template, its tag and the start's `table` field, which
  the start now refuses (400) like any unknown field (the Administrator,
  2026-11-09, [#2413](https://github.com/epiphany40223/parishkit/issues/2413),
  widening [#2407](https://github.com/epiphany40223/parishkit/issues/2407),
  which had removed it from a leader's Review in bulk). A reader starts a
  run from the menu's Review one at a time, My review work or the
  dashboard pane below, and chooses the stream and filters on the start
  page; the tables are for working in bulk.
- **Dashboard pane.** My review work (for Staff; a Ministry leader's
  [has two steps instead](../admin-portal/spec.md#a-ministry-leaders-my-review-work)) and
  Administrators' Home Review work panel put the wizard **beside** the
  stream groups, so the choice reads plainly: review everything one at a
  time, or open any table to work in bulk (R52 Part W, option B; the
  Administrator, 2026-10-25). Under the page's or panel's heading is one
  row, drawn by `review-work-split.html` for both pages:
  - On the left, a **One at a time** pane about 13rem wide: an ordinary
    panel, the surface colour with the line colour as a 1px border and no
    fill, only as tall as what it holds (the #3078 review found the
    filled, full-height pane a tall, mostly empty block,
    [#3418](https://github.com/epiphany40223/parishkit/issues/3418)). In
    it, as normal flow: the small sentence-case label "One at a time" (no
    capitals or extra letter-spacing, like the family's other labels; the
    Administrator, 2026-12-09) and the muted line
    "Every stream's waiting items, one Family or Member per page." (the
    wording the Administrator approved, 2026-10-25; it names no position, which would be wrong once
    the parts stack and means nothing to a screen reader), 8 px apart and
    with the same line heights on both pages (the Administrator,
    2026-12-21, [#2804](https://github.com/epiphany40223/parishkit/issues/2804)).
    Below them, the
    portal's primary button **Review one at a time**, the region's one
    primary button ([UI-R-020](../../ui-conventions/spec.md#buttons-and-status)),
    a link to the
    wizard's start page, whatever runs the reader has (R52 Part W: no
    Continue label). Beside the tables its label stays on one line, the
    pane widening rather than wrap it; stacked, the label may wrap
    between words, never inside one
    ([UI-R-021](../../ui-conventions/spec.md#buttons-and-status)), so
    enlarged text never scrolls a phone's page sideways. While the menu
    greys the wizard out, the pane shows the menu's reason as muted text
    in the button's place, never a link.
  - In the middle, a thin vertical rule with a small muted "or" at its
    centre. It is decoration, hidden from screen readers, which read the
    pane and then the tables.
  - On the right, a small sentence-case **In bulk** label above the stream
    groups, unchanged except that they fit the narrower column: narrower
    stream names and cards, so My review work still fits a laptop window
    under the [overview pages](../ui-conventions/spec.md#overview-pages)
    rule and its two-line exception. Beside the pane the stream names are
    smaller, at the heading-3 token, so words such as "information" fit
    the narrow name column; stacked, they take the full heading size.

  The layout follows the room the panel has, not the window: from 48rem
  (a 1280px laptop window with the menu open) the parts sit side by side,
  the pane's button under its text at the button's own width;
  in less (a phone or a narrow window) they stack, the pane at full width
  with its button after its text (beside it while there is room), then a
  horizontal rule with "or", then the tables at full width, with no
  sideways scroll at 320px. The pane shows no count of its own: the
  waiting set differs per stream, so a total would add unlike things and
  repeat the stream cards' numbers. It is shown to readers for whom the
  wizard is offered; without it, the pane, the rule and the In bulk
  label are left out and the stream groups take the full width. The
  layout is static: nothing moves on hover, focus or a click
  ([no layout shift](../ui-conventions/spec.md#no-layout-shift)), and its
  colours are theme tokens, so dark mode follows.
- My review work's stream cards keep opening the tables.

### Wizard shared component

The wizard adds pages, not review logic. What each view shares, by
requirement:

| Part | Tables | Hub | Wizard |
| --- | --- | --- | --- |
| Filter definitions and parsing | the stream's query class | (none) | same class |
| Worklist read and ordering | the stream's read | narrowed to one Family | same read, then subjects |
| Section (changed values and actions) | (table rows) | hub tab | same section, no tab |
| Actions | stream endpoint | stream endpoint | stream endpoint |

**Filters (shared as is, one extraction).** The query classes are the
tables': `census_changes.CensusQuery`, `ministry_worklist.WorklistQuery`,
`information_worklist.WorklistQuery` and
`limitation_worklist.WorklistQuery`, with their filter templates
(`census-worklist-filters.html`, `ministry-worklist-filters.html`,
`information-worklist-filters.html`, `limitations-worklist-filters.html`).
Pledges parses its Stage and Search inline in
`pledge_review_views._choices`; that part moves into a
`pledge_review_views.PledgeQuery` (`parse`, `form_values`) that the page
and the wizard both call, with `pledges-filters.html`.

**Reads (shared as is).** The matching rows come from each table's own
read and Stage selection: `census_changes.census_changes` (whose `select`
applies the filters), `ministry_worklist.read_rows` with `chosen`,
`pledge_review_views.pledge_rows` with `at_stage`,
`information_worklist.requests`, and `limitations.limitations_report`
with `limitation_worklist.answer_rows` and `at_stage`. A new
`reports/review_streams.py` holds one `ReviewStream` per stream: its
label, page name and access check, query class and filter template, its
read (one of the above), `subject_of(row)` and the section builder. The
start page, the sequence and the pages read streams only through it. The
subject order uses the shared name key of
[#2124](https://github.com/epiphany40223/parishkit/issues/2124) (a
`review_worklist.name_order` key the tables' default sort uses too), so a
table's Name order and a run's cannot drift; whichever of the two lands
first adds it.

**Section (split out of the hub).** Today the hub's per-stream parts are
tied to its tabs: `timeline_views.hub_reads` picks the read by the chosen
tab, the panel templates carry the tab's heading, its link sentence
(since removed, #3180) and `hub_tab_url`, and `hub-census-panel.html` also draws the Member's
Ministry part. The split:

- As built (#2123 slice 2), the hub's per-stream reads and row actions
  stay where they are, in `hub_census`, `hub_streams` and `hub_actions`
  (`census_worklist` with `census_subject`, `financial_tab`, `other_tab`,
  `ministry_worklist`, `limitations_worklist`), and are the one
  implementation. A new `reports/review_sections.py`,
  `read_section(stream, campaign, family, subject, principal, *,
  parish_name)`, composes those same functions for one wizard page and
  then narrows their result to the run's matched items. `hub_reads` and
  the hub's tab functions are unchanged. This replaces the planned
  `census_tab(subject)`, `other_tab(keep=…)` and `ministry_tab(scoped=True)`
  parameters, which the narrowing makes unnecessary. A Ministry
  requests page reads through `hub_actions.ministry_worklist`, whose
  `read_rows` is the leader-scoped read; it takes the run's Members
  choice (`members`, the table's default on the hub and always for a
  Ministry leader), so a run started at Members no longer in ParishSoft
  reads the list it was started from.
- **Member pages** (#2123 slice 3) draw the hub Member tab's parts for
  the run's stream, matching the Member on its entity, never the hub's
  tab key. Census changes' Member and New Member pages draw the Member's
  census subject (`census_subject`); a New Member's page shows its
  "Adding this Member" line and the Family's answers for the Member.
  Ministry requests' page draws the Member's requests
  (`hub_streams.read_member_ministry`) decorated by `ministry_worklist`.
  Limitations' Member page draws the Member's Cannot participate in
  ministries answer from the hub's Additional answers, named as the hub's
  tab names the Member. A request
  or answer the stream's scoped read does not list for the reader is
  neither drawn nor counted in the filtered-out line, so a Ministry
  leader never learns of another Ministry's request for the same Member.
- **Live replacements.** The stored item ids are first followed to their
  live replacements: a census change or Ministry request through
  `superseded_by`, an Additional information item through `replacement`.
  A pledge is the Family's current one. Limitations answer ids do not
  change. The section then keeps the replacements the stream's scoped read
  still lists for the reader, and counts the subject's other listed items
  for the filtered-out line.
- **Scoped, on every page.** Each page, Member pages included, reads its
  subject through the stream's own worklist read under the reader's
  principal. For a Ministry leader that read is `ministry_worklist.read_rows`,
  limited to their Ministries. The subject is named only while one of its
  items is listed ([wizard pages](#wizard-pages)).
- Templates under `components/`: `review-census-section.html` (the
  addition line, the Changed table and Show unchanged, from
  `hub-census-panel.html`; takes `subject`), `review-ministry-section.html`
  (from `hub-ministry.html`; takes `rows` and `w`),
  `review-pledge-section.html` (from `hub-financial-panel.html`, the
  contributions line included; takes `financial` and `pledge`) and
  `review-answers-section.html` (the Answers to handle table, from
  `hub-other-panel.html`; takes `rows` and `actions_column`). The
  wizard's Ministry requests pages pass `review-ministry-section.html`
  Ministry requests' worklist of the drawn rows as `w`, as the hub's
  Member tab does. Each also
  takes a `prefix`, which its ids carry. None of them draws the dialogs.
  They keep
  `hub-changed-table.html`, `hub-stage.html` and `hub-dialogs.html` as they
  are. The hub panels keep their regions, headings, link sentences (since
  removed, [#3180](https://github.com/epiphany40223/parishkit/issues/3180)) and
  dialogs (`hub-dialogs.html`) and include the sections, so the hub draws
  exactly what it drew before (every hub render the hub unit tests make is
  identical apart from the random request keys). The wizard page draws
  its parts through `components/review-wizard-section.html`, which
  includes the same section components, the filtered-out line and the
  stream's dialogs.
- The region each section sits in (`data-in-place-region`,
  `data-refresh-url`) redraws from the hub tab's address on the hub and
  from the wizard page's address in the wizard, so an action redraws in
  place on both ([hub row actions](../admin-portal/spec.md#hub-row-actions)).

**Actions (shared as is).** The section's dialogs post to the stream page
(`Worklist.action`, `answer_page` off) through `read_decision` and the
stream's `DecisionService`, with the same version checks, refusals,
audit and notices; the wizard has no decision endpoint.

**New, wizard-only.** `reports/review_wizard.py` (pure: the sequence from
rows, progress words, sort mapping, run limits),
`reports/review_wizard_views.py` (start, page, move), the
`ReviewRun` model, the URLs `reports/review/` (`review_wizard`) and
`reports/review/<position>/` (`review_wizard_page`) in
`admin_urls/reports.py`, the templates `review-wizard-start.html` and
`review-wizard-page.html`, and the navigation entry in
`admin_navigation.py`.

### Wizard delivery plan

Four pull requests, after this spec's review (the slices of #2123; the
start page and the dashboard card come first, the hub's section split
with the first slice that draws a section). Slices 1 to 3 board one
train together, after the Administrator's pk-local check of the whole
flow, since the menu entry and the card open pages whose sections arrive
in slices 2 and 3:

1. **Run storage, start page, page frame, menu entry and card**:
   `ReviewRun` and frozen file 0178, its grants, schema inventory and
   users-swap entries; `review_streams.py` (each stream's label, access,
   query class, filter template, read and audit) and
   `pledge_review_views.PledgeQuery`; `review_wizard.py` (the sequence,
   the sorts, the progress words, the 5,000-page refusal); the views,
   templates and URLs of the start page and the run pages with their two
   navigation rows, Previous, Next and Finish, the resume list with
   Continue and Discard (removed again in R52 Part W), the menu entry and
   the Review one at a time card. The run pages' section region is empty. Tests: unit tests of the
   sequence (name-order ties broken deterministically, grouped Family then
   Member order, a Family with Member items only, the 5,000-page refusal)
   and the progress words; view tests under the web login (exact
   statuses: a run started, moved, finished and no longer open; several
   runs listed, continued and discarded; another reader's run never
   shown; the start refusals; a leader offered only Ministry requests
   with the choice skipped; the run guard); the menu inventory; browser
   tests of the start page, the rows and the card.
2. **Shared section component and Family pages** (built):
   `review_sections.read_section` over the hub's own functions, the four
   `components/review-*-section.html` templates and the hub panels
   including them (the hub draws exactly what it drew: a render
   comparison of every hub render the hub unit tests make, before and
   after); then the Family pages of Pledges, Additional information,
   Census changes and Limitations, each with only the matched items, the
   filtered-out line, and actions posting to the stream pages and
   redrawing in place from the wizard page's address; and every page,
   Member pages included, naming its subject only while it is listed.
   Tests: the hub's tab, row-action and query-count tests unchanged; the
   narrowing to matched items with the filtered-out line; the Limitations
   Family page's answers and pledge parts; a replaced item shown by its
   replacement; a page drawn after a decision shows the live stage and a
   stale action gets the stream's refusal; a leader who lost the Ministry
   sees no name; query-count tests per page.
3. **Member pages** (built): Ministry requests (through
   `hub_actions.ministry_worklist`, so a leader never gets a row for a
   Ministry they do not lead), Census
   Member and New Member pages and Limitations Member pages; browser
   tests (Chromium and WebKit locally, all three in CI) that Previous and
   Next, in both rows, keep their screen position across pages of
   different heights and after an in-place action, and that focus
   returns to the control used.
4. **Table entry buttons** (built, then removed from every table by
   [#2413](https://github.com/epiphany40223/parishkit/issues/2413), with
   their tests): Review these one at a time on the
   five tables. Tests: each table's button posts its view and opens page 1
   with that view's sequence; the sort mapping; the existing-runs dialog (removed again in R52 Part W); the unavailable state on
   an empty table (no label is renamed, so no table test needed a sweep).
   With it, the dashboard card becomes the side-by-side
   [dashboard pane](#wizard-entry-points) (R52 Part W): browser tests of
   the side-by-side row at 1280px (the gap below Home's heading, the text
   at the pane's top and its button centred below it, the greyed
   state), the stacked parts with no sideways scroll at 320px,
   and the full-width tables without the wizard. R52 Part W's findings
   follow in the same pull request: no History in the wizard, Finish
   always in the middle slot,
   each stream's Basic search help, the
   Last name (A–Z) sort label, the Family and Member header lines, the
   Family-only progress words in the grouped streams, no footer links on
   the pages, the pane's shorter help line, and no unfinished
   runs anywhere (a start replaces them); tests of each, with the resume
   tests removed. R52 Part W2's follow in it too: the pane's **In bulk**
   label (was By table), the wizard's own stream order with Additional
   information last, and Pledges runs without the Cannot contribute
   Families; tests of each.

## Update phase

The update phase has two parts that run independently, each started by a
person, each reading only Reviewed items.

### Automatic update

Only census changes the [handling registry](../data/spec.md#proposed-changes)
marks API-writable can be updated automatically: Member contact fields
(names, birth date, language, email, phones; gender is by hand,
[below](#what-cannot-be-automated)).
Family addresses stay by hand ([Family addresses](#family-addresses)). The
run is the [Update ParishSoft](../reports/spec.md#update-parishsoft) page,
renamed from Publish to ParishSoft, Administrator-only, still behind the
`parishsoft_publication` switch (off in Production until the Administrator
turns it on; [while it is off](../reports/spec.md#updating-switched-off),
staff enter these changes by hand too). The switch alone is not enough: which ParishSoft read returns a
Member's whole contact record is not confirmed yet, so against the real
ParishSoft the run's check stops with `read_unconfirmed` at the first Member
it reads, and nothing is planned or written.
[Updating switched off](../reports/spec.md#updating-switched-off) says
what must happen first, and
[review and publication](../data/spec.md#review-and-publication) what a run
does when ParishSoft or a decision changed since the check, when a write
fails and when it is run again.

Its result stage is Updated in ParishSoft; the final refresh the run
requests then moves each item to Confirmed by its
[refresh check](#refresh-checks). A Ready item ParishSoft already holds
(rule 1) is listed by the run's check as ParishSoft already holds it, nothing to
write, and marked Updated in ParishSoft there without a write
([#1890](https://github.com/epiphany40223/parishkit/issues/1890); before, it was marked Confirmed at once); the run's own
refresh, or the next one, confirms it. It is marked at the check, as
before, because a check with nothing to write has no Update to confirm
(rejected: leaving such an item Ready for ever).

As built by [#1688](https://github.com/epiphany40223/parishkit/issues/1688):
the page counts and checks exactly the Ready to update items (an accepted
change in Conflict is not counted, but the check still holds its Member
back), counts apart a Ready item whose Member left the Family (rule 4),
and adds the confirmation and run that
[#528](https://github.com/epiphany40223/parishkit/issues/528) had specified
but not built: Update in the review dialog, the run's live status and
per-Member outcomes, Run again and the final refresh. The machinery
underneath is unchanged. The `pk-admin census update-*` commands and the
`--decision accepted` rename (decision 7) were
[#1755](https://github.com/epiphany40223/parishkit/issues/1755); #2780
retired the commands for `pk-admin post` on the page.

### Manual handling reports

Every stream has a **To enter by hand** (or To handle) report: the
worklist filtered to that stage, with Entered by hand / Handled as its row
and bulk action, exported through the shared export component in CSV, XLSX
and PDF. The same report has Stage choices for Entered incorrectly and Not
seen in ParishSoft. The report is the
stream's own review worklist at that Stage, never a page of its own (the
Administrator, R39 finding 2, 2026-10-19), and its dialog takes no note
for a mark that records none (`web/review_worklist.build`'s `silent`).
Each stream's report:

- **Ministry:** Ministry requests at its To enter by hand Stage, with its
  export carrying the roster-entry columns
  ([roster entry](../admin-portal/spec.md#roster-entry-on-ministry-requests);
  Roster changes to enter, the first such report,
  [#1687](https://github.com/epiphany40223/parishkit/issues/1687), was folded
  into it).
- **Census:** Census changes' worklist at its To enter by hand Stage, with
  its export ([#1683](https://github.com/epiphany40223/parishkit/issues/1683)).
- **Financial:** [Pledges](../reports/spec.md#pledges) at its To enter by
  hand Stage ([#1686](https://github.com/epiphany40223/parishkit/issues/1686)).
- **Cannot participate and Additional information:** their To handle
  view, with Handled ([#1685](https://github.com/epiphany40223/parishkit/issues/1685)).

## What cannot be automated

- **Ministry rosters**: neither ParishSoft API can add, remove or change a
  minister ([API analysis §3.3](../../../parishsoft-api-analysis.md)). The
  roster lists are readable, so entries are confirmed.
- **Pledges and share methods**: giving data is read-only. Pledges are
  readable (`offering/pledge/list`), so an entered pledge amount is
  confirmed; share methods are not.
- **Clearing a value**: the API ignores `null` and refuses `""`, so any
  answer that removes a recorded value is by hand.
- **Deceased status, moved household, new Members, prefix, suffix, marital
  status, email opt-out**: no write endpoint, or (death date) a write that
  does not complete the request. All are readable (the email opt-out as
  the Family's `sendNoMail` flag), so their entries are confirmed.
- **Gender**: the PUT returns success but the value is not applied
  ([#1616](https://github.com/epiphany40223/parishkit/issues/1616)). It is
  readable, but only as a code, so a refresh
  [doesn't check a by-hand entry yet](#what-is-confirmable).
- **Family addresses**: a different case from gender, set out below.
- **Cannot participate, cannot attend, Additional information**: not
  ParishSoft data; they end at Handled.

### Family addresses

Checked against the code, the specs and ParishSoft's published v1 and v2
schemas (read 2026-10-18; no ParishSoft data was read):

- **The write exists but has never been tried.** `PUT
  families/{familyId}/contact` accepts separate home, mailing and other
  address blocks (`homeAddressLine1` … `homeAddressPostalCodePlus4`, the
  same for mailing and other) and a `primaryAddress` value. The live write
  test of 2026-10-17 ([#528](https://github.com/epiphany40223/parishkit/issues/528))
  sent only `primaryPhone`; no address has been written. So addresses are
  **not** known to behave like gender (success returned, value not
  applied); whether a write applies is simply unknown.
- **No read in either API returns the home and mailing blocks; this is a
  ParishSoft limitation, not ParishKit's.** Every read that carries a
  Family address, in both published schemas, carries only **one** address,
  ParishSoft's primary one, and no country:
  - v2 `POST families/search`, `POST families/quick-search` and `GET
    families/{familyId}` (all `FamilySearchResponseDto`), and v1 `GET
    Families` and `GET Families/{ID}` (`FamilyResultModel`, the same
    fields): `primaryAddress1`–`3`, `primaryAddressFull`, `primaryCity`,
    `primaryState`, `primaryPostalCode`, `primaryZipPlus`, plus the
    `publish_Address` / `primaryPublishAddress` flags;
  - v2 `POST members/search`, `GET members/{memberId}` and v1 `GET
    Members`, `GET Members/{ID}`: the same address as
    `familyAddres_Primary…` fields;
  - v1 `QuickSearch/Families` and `QuickSearch/Members`: `address_1`–`3`,
    `city`, `postalCode`, `zipPlus`;
  - v2 `GET families/change/list` and v1 `GET Families/FamilyChanges`: a
    log of changes to that address (current and previous lines, city,
    postal code);
  - the giver lists (`primaryAddress` as one string) and the contribution
    summaries (`address_1`, `address_2`, `city`, `postalCode`).

  The home, mailing and other blocks appear only in the write models (v2
  `FamilyContactUpdateRequestModel`, v1 `FamilyContactInfoModel`, used only
  by `POST Families/UpdateFamilyContactInfo`). ParishKit already reads the
  primary address (`families/search` in `source/corpus.py`; `GET
  families/{familyId}` in `parishsoft_households.py` until #1147 removed
  it), so there is no further read to add.
- **The schemas do not say which block is primary.** They describe the read
  fields only as "the family primary street address", and the write's
  `primaryAddress` only as "Specify the family primary address" (a free
  string, no allowed values). Live reads settled it (the second bullet below).
- **The Family form shows the primary address as the home address's
  baseline** ([#3257](https://github.com/epiphany40223/parishkit/issues/3257);
  [how it is read](../parishioner-portal/spec.md#family-census)), after the
  smoke test below. The mailing address stays unavailable, so the form does
  not ask for one
  ([#3274](https://github.com/epiphany40223/parishkit/issues/3274)), and each
  mailing answer given before is a change against an unavailable baseline.
- **The primary address is always the home one.** Live reads of one Family
  on 2026-12-15
  ([#3257](https://github.com/epiphany40223/parishkit/issues/3257)) returned
  the home address while a separate mailing address was on file, and no
  address at all once home was blank. ParishSoft's screens have no way to
  choose which address is primary. So the primary address is a mailing
  address only where one was typed as the Home address in ParishSoft. The
  [refresh checks](#refresh-checks) that allow for a primary mailing block
  stay for that case alone (a mailing address typed as the Home address in
  ParishSoft); they cost nothing.

The human-run smoke test on the Test Family (2026-10-18, Administrator
approved, recorded on
[#1688](https://github.com/epiphany40223/parishkit/issues/1688); the
Family was restored and the Administrator checked it in ParishSoft's own
screens) wrote a marker into the home block's second line with `PUT
families/{familyDUID}/contact` and read the Family back:

- **The v2 primary fields follow the home block, for a Family whose primary
  address is home.** The marker appeared at once in `primaryAddress2` and
  `primaryAddressFull` (`GET families/{id}`, `families/search`) and in the
  Members' `familyAddres_PrimaryAddressFull`; nothing else changed. The
  read-after-write mapping is `homeAddressLine1` → `primaryAddress1`,
  `homeAddressLine2` → `primaryAddress2`, `homeCity` → `primaryCity`,
  `homeState` → `primaryState`, `homePostalCode` → `primaryPostalCode` and
  `homePostalCodePlus4` → `primaryZipPlus` (line 2 shown by the marker, the
  others inferred from unchanged values). The home country and address
  phone, and every mailing and other field, are not readable.
- **The mailing block was not written**, since no read returns it, so a
  mailing write still cannot be verified. A Family whose primary address
  is mailing (or other) was not tested; a home write probably shows in no
  read for it.
- `families/change/list` showed no row for the write, so it is no
  read-after-write for addresses.

What follows: addresses stay **To enter by hand**, and writing them
through the API stays out, since the mailing block cannot be verified and
no read returns the `primaryAddress` selector. The primary address is
always the Home address (see the bullet "The primary address is always the
home one" above). A hand-entered home address is **confirmable**, comparing
street lines, city, state and postal code; the mailing block stays
unconfirmable.
[#1749](https://github.com/epiphany40223/parishkit/issues/1749) takes the
primary fields as the home block unless they hold the Family's mailing
answer (still needed only for a mailing address typed as the Home address
in ParishSoft), and never reads a difference as Entered incorrectly
([refresh checks](#refresh-checks)). By the same mapping the Family form
shows the primary address as the home address's baseline
([#3257](https://github.com/epiphany40223/parishkit/issues/3257)). A
Family whose Home address in ParishSoft is really its mailing address sees
that as its home address; it corrects it on the form, and Staff see the
change before it reaches ParishSoft.
[#528](https://github.com/epiphany40223/parishkit/issues/528) records the
schema reading above.

## Audit

Every decision, edit, addition, mark and update outcome is one immutable
row (who, when, the note, the resulting state), paired with a stream audit
event that names only versions and counts, never values, as
[Manual census resolution](../reports/spec.md#manual-census-resolution) and
[Automatic census review](../reports/spec.md#automatic-census-review) do
today. A Family resubmission that reopens or withdraws an item is a row with
the Family (or the Staff member using Open form) as actor. A stage change
by a refresh (Confirmed, Conflict, Entered incorrectly, Not seen) is
recorded as such, with no actor. Each stream's history view lists the rows
in order, and the Family hub's Timeline lists one Family's rows across every
stream as its [review lines](../reports/spec.md#timeline-review-lines), so a
stream that stores a new kind of row adds it there too. New schema follows
the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy).

## Shared code

- one pipeline module mapping each stream's state to a stage and its
  allowed actions per role (one function per stream, unit tested as a
  table that mirrors [role-specific actions](#role-specific-actions));
- one refresh comparison (R, A, C) shared by every ParishSoft-backed
  stream, unit tested as a table of the
  [re-evaluation rules](#baseline-refresh-re-evaluation);
- one review-worklist template and view helper built on
  `table-selection.html`, `table_actions` and the confirmation dialog
  (`components/review-worklist.html`, `web/review_worklist.build`);
- one decision service per stream behind a shared interface (accept, edit,
  ignore, add, back to review, mark entered) so the web page and bulk bar
  share it, and the command line through them (`web/review_worklist.DecisionService`, with
  `read_decision` reading the one POST every control sends) ([#463](https://github.com/epiphany40223/parishkit/issues/463));
- the shared export component of
  [#1679](https://github.com/epiphany40223/parishkit/issues/1679);
- since [#2123](https://github.com/epiphany40223/parishkit/issues/2123),
  one section component per stream (`reports/review_sections.py` and
  `components/review-*-section.html`), drawn by the Family hub's tabs and
  the [review wizard](#review-wizard)'s pages
  ([wizard shared component](#wizard-shared-component)).

## Proposed convention changes

Done: the general UX rules this pipeline needs were made in the
[UX conventions](../ui-conventions/spec.md) (not here) by the vocabulary
slice ([#1691](https://github.com/epiphany40223/parishkit/issues/1691)),
which are the rules in force:

1. [Row actions and confirmation](../ui-conventions/spec.md#row-actions-and-confirmation):
   the selected state, row actions by role, and selection boxes on every
   actionable row.
2. [Admin tables](../ui-conventions/spec.md#admin-tables): worklist filters
   and export pane, and the create action in the selection bar.
3. [Status indicators](../ui-conventions/spec.md#status-indicators): the
   needs-correction looks.
4. [Review pipeline terms](../ui-conventions/spec.md#review-pipeline-terms),
   pointing at the [vocabulary](#pipeline-vocabulary).

## Decisions

The Administrator accepted every recommended default on 2026-10-18, with
additions to 4–7, and answered 9 the same day:

1. Who may review census changes that ParishSoft's API can write?
   **Staff may Accept, Edit and Ignore; only an Administrator starts an
   update run.**
2. Do *By hand* census changes need a review before entering?
   **Yes, but Entered by hand on a To review row accepts and marks it in
   one step**, so Staff working through a list are not slowed down.
   **Reversed on 2026-10-21** ([#1890](https://github.com/epiphany40223/parishkit/issues/1890)): every item is reviewed
   first, so Entered by hand is offered only on an accepted item, in every
   stream, and Staff Accept (in bulk) and then mark Entered by hand (in
   bulk). Items already marked in one step keep their history, shown
   Accepted.
3. May Ministry leaders move a request to another Ministry? **Only into a
   Ministry they also lead; Staff into any.** With Replace dropped, this is
   the Ministry request's Edit ([role-specific actions](#role-specific-actions)).
4. Does a pledge need review? **Reviewed, with bulk Accept**, and pledges
   can also be **edited** (amount and frequency), so Staff fix a mistyped
   amount before entering it in ParishSoft. **Widened on 2026-10-25**
   ([#2177](https://github.com/epiphany40223/parishkit/issues/2177), option
   B): Edit also carries the reviewer's share methods, stored on the pledge
   review row beside the Family's answer as the amount is, so a reviewer
   need not leave the page for Open form; Cannot contribute stays with
   Open form ([Financial stream](#financial-stream)). A staff resubmission
   through the Family form's submit (option A) was rejected: it would
   rebuild the whole reviewed-form payload on the server, reopen every
   reviewed item it drew, add a response and email a receipt.
5. Confirmation of hand-entered data: **every hand-entered value that a
   ParishSoft read returns is confirmed by the refresh, pledges included**
   ([what is confirmable](#what-is-confirmable)), as a check that it was
   entered correctly.
6. Refresh confirmation of an item marked Entered by hand: **yes; flag Not
   seen in ParishSoft after two full refreshes, and show Entered
   incorrectly** when ParishSoft holds a different value
   ([Entered incorrectly](#entered-incorrectly-stage)).
7. Retire "Approve"/"Publish" for "Accept"/"Update ParishSoft" everywhere,
   including audit display and `pk-admin`: **yes, with no command
   aliases**; backwards compatibility is not needed.
8. Does My review work replace Home for Staff and leaders? **Replace it.**

9. When do Families see reviewed changes, and does the revamp wait for the
   next campaign? **The Staff and Ministry leader pipeline ships during this
   campaign, ahead of everything else. The Family view
   ([#1705](https://github.com/epiphany40223/parishkit/issues/1705)) has
   lower priority and comes after it; if it is ready before this campaign
   closes it is deployed then, and if not, that is fine.** The
   Administrator expects Staff to make only consistency fixes and the
   corrections a Family asked for, so Families will not be surprised by
   what they see. On 2026-10-19 the Administrator dropped the planned
   on/off setting for it: Families see the reviewed result from the
   release with its last slice
   ([Families see reviewed changes](#families-see-reviewed-changes)).

The review also settled the structure: [role-specific
actions](#role-specific-actions) with Add, [one working change
set](#one-working-change-set) per Family, and the exact
[conflict rule](#baseline-refresh-re-evaluation). No decision is open.

## Delivery plan

This section and [Rolling out during this
campaign](#rolling-out-during-this-campaign) are the plan of October 2026,
kept as history: every slice has shipped, and "today" in them means before
its slice. What still governs are [Data integrity](#data-integrity) and
[Existing state to stage](#existing-state-to-stage). In the table there,
"Stored today" means the stored state now, except in the Financial and Cannot
participate rows, which give the state before their slice.

The epic's child issues, each a small pull request, in delivery order (the
[timeline](#timeline-to-campaign-close) gives target dates and what must
land before the campaign closes):

1. [#1691](https://github.com/epiphany40223/parishkit/issues/1691) Spec and
   vocabulary (this document, then the convention edits) and the shared
   stage mapping, role-action table and refresh comparison, no UI change.
2. [#1681](https://github.com/epiphany40223/parishkit/issues/1681) Review
   worklist component, selected-state icons, role-filtered actions, Add and
   full selection.
3. [#1690](https://github.com/epiphany40223/parishkit/issues/1690) My
   review work for Staff and leaders, linking to today's pages until each
   stream moves.
4. [#1682](https://github.com/epiphany40223/parishkit/issues/1682) Census
   changes page layout: the Administrator's concrete feedback.
5. [#1683](https://github.com/epiphany40223/parishkit/issues/1683) Census
   changes moves to the worklist; review and update separated; Staff review
   of Automatic changes; Add; the census cases of the
   [resubmission rule](#resubmission-before-the-reviewed-form).
6. [#1684](https://github.com/epiphany40223/parishkit/issues/1684) Ministry
   requests moves to it, with Edit (Ministry), Staff Add and the "Family
   asked again" case.
7. [#1687](https://github.com/epiphany40223/parishkit/issues/1687) Manual
   handling reports on the shared export component (Entered incorrectly and
   Not seen in ParishSoft appear once #1689 lands).
8. [#1685](https://github.com/epiphany40223/parishkit/issues/1685)
   Additional information and Limitations move to it, with the one-time
   follow-up migration.
9. [#1686](https://github.com/epiphany40223/parishkit/issues/1686)
   Financial review: per-pledge items, Edit amount and frequency, bulk
   Accept.
10. [#1689](https://github.com/epiphany40223/parishkit/issues/1689) Baseline
    refresh re-evaluation with the R/A/C rule, Entered incorrectly and Not
    seen in ParishSoft.
11. [#1704](https://github.com/epiphany40223/parishkit/issues/1704) Pledge
    confirmation: read the upcoming year's pledges and
    confirm entered pledges; frequency after its smoke check.
12. [#1688](https://github.com/epiphany40223/parishkit/issues/1688)
    Automatic update: Publish to ParishSoft becomes Update ParishSoft over
    Ready items, with the confirmation and run it lacked, and the Family
    address smoke test; the renamed commands with no aliases moved to
    [#1755](https://github.com/epiphany40223/parishkit/issues/1755).

13. [#1705](https://github.com/epiphany40223/parishkit/issues/1705)
    Families see reviewed changes: the working change set in
    the Family form and the resubmission rule, with no on/off setting, in
    six pull requests ([reviewed form delivery](#reviewed-form-delivery)).
    Lowest priority.

## Rolling out during this campaign

The Administrator's goal (2026-10-18) is the Staff and Ministry leader
pipeline in use before the current campaign closes, without harming the
existing database or the running campaign. Every slice except
[#1705](https://github.com/epiphany40223/parishkit/issues/1705) ships to the
current campaign; #1705 comes last and ships when ready
([Families see reviewed changes](#families-see-reviewed-changes)). This section is how
that is done safely.

### Data integrity

- **Forward-only schema.** Every schema change is a new forward migration
  with a frozen SQL file, following the
  [post-launch schema policy](../operations/spec.md#post-launch-schema-policy),
  never an edit to an applied migration. During the campaign the changes
  are additive only: new tables (decision rows for Ministry Edit, Add,
  financial and cannot-participate items, confirmation and mark records)
  and new columns that are nullable or not null with a constant default
  (metadata-only in PostgreSQL, so no row is rewritten; #1705's
  `reviewed_view` is one). No column is dropped, renamed or narrowed, and
  no CHECK is tightened over existing rows (a new column's own check, which
  every existing row meets, is not), before the campaign closes.
- **Stages are derived, not copied.** A stage is computed from each stream's
  stored state by the shared mapping
  ([#1691](https://github.com/epiphany40223/parishkit/issues/1691)), unit
  tested against every stored combination below. No migration updates an
  existing decision, execution, workflow state, outcome, disposition, note,
  contact attempt or audit row; history is never rewritten.
- **Words change, stored values do not.** The vocabulary is display only:
  `approved` stays `approved` in the database, and audit event types keep
  their names. Only what pages, exports, help and `pk-admin` show changes.
- **Today's write guards stay in force.** Each slice's new decisions pass
  through the stream's existing SQL guards and resolution rows (for example
  migration 0060's census resolution rows), extended, not bypassed.

#### Existing state to stage

| Stream | Stored today | Stage |
| --- | --- | --- |
| Census | `unreviewed` + `pending` | To review (By hand rows too: today's *To do*; since #1890 they are accepted before Entered by hand, [decision 2](#decisions)) |
| Census | `unreviewed` or `approved` + `conflict` | Conflict (an approval stays visible, not in force) |
| Census | `approved` + `pending`, `api` / `manual` | Ready to update (To enter by hand while [updating is switched off](../reports/spec.md#updating-switched-off)) / To enter by hand; Accepted (edited) when an edited value is set |
| Census | `approved` + `failed` | Ready to update, with the failure shown |
| Census | `queued` / `published` | Updating / Updated in ParishSoft (Confirmed by its latest [refresh check](#refresh-checks)) |
| Census | `resolved_external` / `resolved_upstream` | Entered by hand (Confirmed or Entered incorrectly by its latest [refresh check](#refresh-checks)) / Confirmed (since #1890 only for a queued change a refresh finds ParishSoft already holding; no other refresh or update run stores it, and since #1895 no Family resubmission) |
| Census | `ignored` (any open execution) | Ignored |
| Census | `superseded`, `cancelled` | history |
| Ministry | `new`, `assigned`, `in_progress` | To review |
| Ministry | `resolved` + `joined` or `leave_confirmed`, not ticked / ticked | To enter by hand / Entered by hand |
| Ministry | resolved by refresh reconciliation (roster current; history since #1890), or accepted, ticked and Confirmed by its latest [refresh check](#refresh-checks) | Confirmed |
| Ministry | `resolved` + `declined` (join declined, or "Stayed in the Ministry"), `duplicate`, `other`; `closed_no_response` | Ignored, with the original outcome kept as the decision's label (so "Other" and "No response" still read as such) |
| Ministry | `cancelled`, `superseded` | history |
| Additional information | `current_actionable`, follow-up needed, not followed up | To handle |
| Additional information | `current_actionable`, followed up | Handled |
| Additional information | `current_actionable`, follow-up not needed, not followed up | To review, unless a Staff edit set it (below) |
| Additional information | `superseded`, `withdrawn` | history |
| Financial | the live answer, no `stewardship_pledge_review` row yet | To review |
| Cannot participate | the live answer only | To review |

One state needed a decision. `follow_up_needed` defaults to false, so
"Not needed" cannot be told from "never looked at" by the item alone, and
mapping every such item to Ignored would mark unread text as reviewed.
[#1685](https://github.com/epiphany40223/parishkit/issues/1685) adds a new,
nullable decision column to each Staff revision, which every revision from
then on states; a current item whose latest revision is older (the column
empty) and left follow-up not needed reads as Ignored, since a Staff member
chose that, and an item with no revision is To review. The rule is read,
not written, as the derived values below are: storing it on the item would
have to advance every such item's version (the response guard requires it)
and storing it on the old revisions would rewrite immutable history, so the
migration changes no existing row, needs no audit count and has nothing to
reverse.

No other state needs a migration. Two derived values for items closed
before their slice ships are read, not stored:

- the value "recorded at the Entered mark" for a census item marked before
  [#1689](https://github.com/epiphany40223/parishkit/issues/1689) is its A;
- Not seen in ParishSoft counts only full refreshes promoted after the
  release of #1689, so older marks are not all flagged on its first
  refresh. #1689's migration records that start time once, audited; deleting
  the row turns the flag off.

Existing pledges and cannot-participate answers start as To review: there is
no stored decision to carry, and bulk Accept handles them in a few clicks.

### Continuity

- **Family codes and links** are untouched by every slice: no credential is
  migrated, revoked, rotated, reissued or re-sent.
- **The Family form does not change** until #1705's last slice deploys. Each slice
  that touches the submit path proves it with a render comparison of the
  Family form against the base, and keeps the form's baseline reference
  dependency projection, so a Family whose form was open across a deploy submits without a
  stale-form refusal and is judged by [rule 1 to
  5](#resubmission-before-the-reviewed-form).
- **Existing pages keep working until their stream switches.** Each stream
  moves to the worklist in one release, replacing its page at the same
  address where it can; nothing redirects (no legacy URLs). Until then the
  stream's current page, report, digest and `pk-admin` commands work as
  today, and My review work links to them.
- **No data loss if a later slice is delayed.** Each slice only adds. An item
  a later slice will handle keeps its stored state and today's page;
  confirmation by a refresh slice that lands late confirms earlier entries
  on its first refresh, since it reads stored state. Publication stays
  Administrator-only, behind its switch, unchanged until
  [#1688](https://github.com/epiphany40223/parishkit/issues/1688).
- **Review continues after close.** Staff and leader review, entering by
  hand and the update run do not need the campaign to be open
  ([Review and publication](../data/spec.md#review-and-publication)), so a
  slice that misses the close is still useful the day it ships.

### Timeline to campaign close

The current campaign closes on or about **Monday, November 2, 2026**
([v1 launch](../../../plans/stewardship/v1-launch.md#go-live-date)); the
Campaign page holds the exact date. Releases are nightly, each deployed
only with the Administrator's approval. Target release nights, ordered so
Staff and leaders get value earliest:

| Release night (target) | Slice | When |
| --- | --- | --- |
| Mon Oct 19 | [#1691](https://github.com/epiphany40223/parishkit/issues/1691) vocabulary, stage mapping, role table, R/A/C comparison; convention edits | before close |
| Tue Oct 20 | [#1681](https://github.com/epiphany40223/parishkit/issues/1681) review worklist component | before close |
| Wed Oct 21 | [#1690](https://github.com/epiphany40223/parishkit/issues/1690) My review work (links to today's pages until each stream switches) | before close |
| Thu Oct 22 – Fri Oct 23 | [#1682](https://github.com/epiphany40223/parishkit/issues/1682) Census layout, then [#1683](https://github.com/epiphany40223/parishkit/issues/1683) Census on the worklist | before close |
| Sat Oct 24 – Mon Oct 26 | [#1684](https://github.com/epiphany40223/parishkit/issues/1684) Ministry requests, Edit and Staff Add | before close |
| Tue Oct 27 | [#1687](https://github.com/epiphany40223/parishkit/issues/1687) To enter by hand reports | before close |
| Wed Oct 28 – Thu Oct 29 | [#1685](https://github.com/epiphany40223/parishkit/issues/1685) Additional information and Limitations; [#1686](https://github.com/epiphany40223/parishkit/issues/1686) financial review | before close if possible |
| Fri Oct 30 – Sat Oct 31 | [#1689](https://github.com/epiphany40223/parishkit/issues/1689) refresh re-evaluation; [#1704](https://github.com/epiphany40223/parishkit/issues/1704) pledge confirmation | may follow close |
| Sun Nov 1 | buffer; no schema change the night before close | |
| week of Nov 2 | [#1688](https://github.com/epiphany40223/parishkit/issues/1688) Update ParishSoft, renamed commands, address smoke test | after close |
| when ready | [#1705](https://github.com/epiphany40223/parishkit/issues/1705) Families see reviewed changes | lowest priority; before close only if time allows |

**Must land before close:** #1691, #1681, #1690, #1682, #1683, #1684
and #1687. With them, Staff and leaders sign in to My review work, review
census and Ministry changes on one worklist, and work the To enter by hand
lists. **Should land before close:** #1685 and #1686. **May follow
close:** #1689, #1704 and #1688, because confirmation and the update run act on
entries that mostly happen after close, and today's reconciliation and
Publish page keep working meanwhile; and #1705, last of all.

### Risks and what to cut first

Risks:

- **The Family submit path.** The [rule before the reviewed
  form](#resubmission-before-the-reviewed-form) changes census, Ministry and
  Additional information derivation inside the submit transaction mid-campaign.
  Each slice first adds tests pinning today's outcome for every stage, then
  changes only the three cases listed there, under the existing row-lock
  order.
- **Schema during a live campaign.** Additive migrations only, numbered
  centrally, with self-verifying SQL; a failed migration fails the deploy,
  not the campaign (fail forward).
- **Staff habit.** Census By hand rows move from *To do* to To review, and
  the words change mid-campaign. The release notes and page help say so.
- **Release slippage.** Each night needs a deploy approval and one review
  round; a missed night moves everything after it by a day. Because #1689
  and #1704 may follow close, their nights (Oct 30, 31) and the Nov 1
  buffer absorb up to three missed nights for the must-land slices.
- **Query cost.** Derived stages and the My review work counts add queries to
  busy pages; each slice runs the page's query-count test.

Cut first if time runs short, in this order:

1. [#1705](https://github.com/epiphany40223/parishkit/issues/1705), already last; nothing depends on it;
2. the Update ParishSoft rebuild and renaming in #1688 (the Publish page
   keeps working, with the old words, Administrator-only);
3. pledge confirmation in #1704;
4. Entered incorrectly and Not seen in #1689 (today's reconciliation still
   confirms census and Ministry);
5. the Limitations half of #1685 (its report stays as it is);
6. the pledge Edit in #1686 (keep Accept and the Pledges
   report; Staff correct a pledge through Open form, as today);
7. census Add in #1683 (Staff use Open form); cut from #1683 and moved to
   [#1710](https://github.com/epiphany40223/parishkit/issues/1710), which
   built it.

Never cut: #1691, #1681, #1690, #1683, #1684 and #1687, which are what
Staff and Ministry leaders use.
