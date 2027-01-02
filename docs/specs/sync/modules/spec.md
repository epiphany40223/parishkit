# ParishKit Sync — Modules and Configuration

How a module declares itself, how its configuration is defined, rendered,
stored and upgraded, and how config refers to upstream entities. Overview:
[Sync spec](../spec.md). Execution: [jobs](../jobs/spec.md).

## Manifest

Each module declares:

- `name`, `version` and a short description.
- `config_model` — a Pydantic model (see [Config schema](#config-schema)).
- `config_version` plus upgrade functions from each older version.
- `credentials` — named slots (see
  [credentials](../credential-store/spec.md#slots-and-binding)). A slot's
  name is lowercase words, with dots between them if it has several
  (`google.directory`).
- `core_credentials` — the names of [Sync's own
  slots](../credential-store/spec.md#slots-and-binding) that its jobs use
  as well: the ParishSoft download uses `parishsoft`. Registration refuses a
  name Sync has no slot for, and one the module's own slots use too, because
  a job asks for either by its name alone.
- `lookups` — for each kind of [reference](#references) that its config can
  hold, which of its credential slots the pages
  [look names up](#lookups) with, for example `{"calendar": "google"}`.
  ParishSoft's kinds are left out, as they use Sync's own slot. Registration
  refuses a kind without a slot, one that the config can't hold, and a slot
  whose kinds of credential don't fit.
- `consumes` and `produces` — dataset names, in the same form (see
  [jobs](../jobs/spec.md#datasets)).
- `jobs` — one or more entry points, each with a default schedule (in one of
  the [forms Sync reads](../jobs/spec.md#scheduling)), total timeout
  and stall timeout (for example, the Constant Contact module has a frequent
  sync job and a weekly report job). The first is the one Preview runs, so a
  module lists its main job first.
  - The job of a module that produces a dataset declares no schedule, and
    registration refuses one: it runs
    [when its data is needed](../jobs/spec.md#scheduling). Every other job
    needs one.
  - `run` is the dotted path of the job's function. Registration checks its
    form only: the job's own process alone imports it, so the portal never
    loads a module's client libraries, but for [lookups](#lookups).
  - **Each module has a test that imports every `run` path it declares** and
    finds a function there. Nothing else would show a misspelled path
    before the job's first run.
  - Timeouts are whole seconds from 1 to 86,400, and the stall timeout is
    not above the total.

Registration also checks the installed modules together: each dataset has
exactly one producing module, which has exactly one job; every dataset a
module consumes has an installed producer; and no modules wait for each
other's datasets in a loop.

Modules can be enabled, disabled and scheduled per job. A disabled module
keeps its config.

- The `SYNC_MODULES` setting lists the installed modules' manifests. Each
  module's own issue adds its line.
- A manifest the core cannot run or render stops the portal at startup,
  naming the module and the problem: `parishkit-sync serve` refuses to
  start, and the system check `sync_modules.E001` reports it.
  Examples are a missing upgrade function or a field the renderer cannot
  show. A gap in the renderer is fixed there, never worked around. A
  module whose own code crashes while it is imported or checked is
  reported the same way, naming only the exception's type.
- A module starts off. An administrator turns it on once its settings and
  credentials are ready.
- Per-job schedules and per-job enabling belong to the scheduler
  ([jobs](../jobs/spec.md#scheduling)).

### Modules that need one another

A module needs those that produce the datasets it consumes, and what those need in
turn. The manifests say all of it, so a module writes nothing for this.

- **Turning one on** that needs others which are off turns those on too, after a
  question ([the words](../ui/spec.md#turning-a-module-on-or-off)). There is no
  choice to turn on that one alone, as it can't run alone.
- **All or none:** they are turned on in one transaction, with a line on the Audit
  page for each. If one can't be turned on, such as for damaged settings, On is
  unavailable and says which and why.
- **One that is needed may lack its credential.** The question says so, and they can
  be turned on all the same, as a module can that lacks its own.
- **Turning one off** that others need asks too. The others stay on and can't run
  until it is on again, so turning it on brings all of them back.
- **The server decides.** The answer to the question names the modules that the
  person was told of. If others are concerned by then, nothing changes and the
  question comes again. If somebody else was first, only what is still to do is done,
  said and audited: the needed one alone, where the module itself is on already.
- **A job that is off** on its Schedule tab stays off. Next run says so.

## Config schema

- Config is a Pydantic model. Field titles, help text and widget hints live
  on the fields.
- Supported shapes include scalars, lists, nested models, **discriminated
  unions** (a `type` field selects the variant, as with Google Groups
  selectors) and [reference types](#references).
- Validation errors are shown next to the fields, in plain language: Sync's
  own words, keyed by field path, never the validator's wording or what was
  typed. A module's own validator supplies its own plain message.
- Every model refuses unknown keys, so a misspelled field in an upgrade or
  a form is an error, not lost data.
- Config numbers are finite. NaN and the infinities have no JSON form, so
  `ConfigModel` refuses them (`allow_inf_nan=False`) whenever a document is
  validated, and registration refuses a model or field that turns that
  off.
- Every field's default must pass its own checks, including the model's
  field validators, in every model the schema reaches, records and union
  variants included. Registration refuses a module otherwise, and defaults
  are validated whenever they are filled in (a model can't turn that off).
- A **collection** is a top-level list of records (for example rules),
  never `None`. Its default must be empty, and so must the defaults a
  model's validators build: records are added, never defaulted. A union's
  variants can't be records.
  - Each record has an `id` that the framework assigns and that never
    changes. Saves, reverts and config upgrades carry it through, and a
    duplicate gets a new one.
  - An `id` is unique across the whole document, not only within its
    collection: History and Undo name a record by its `id` alone. Every
    stored document is checked after validation, the defaults included
    (registration refuses defaults that repeat one). A default or a
    validator that adds, replaces or removes a record is refused.
  - Only collections hold records. Another top-level list, such as a list
    of union variants with their own `id` field, never counts as one.
  - A record may have an `enabled` field, which the collection table's Turn
    on and Turn off act on, and a `label` naming it in History and diffs.
    A label never names a person: the log has it when something that a rule
    uses can't be found, also in a Preview of edits that were never saved.
  - A record field marked `json_schema_extra={"unique": True}` identifies
    the record to people (such as a group address). Duplicate gives it
    its default (empty when it has none) instead of copying it, including
    a field the form can't edit yet.
  - **No two records of a collection use the same value of a `unique`
    field.** Text compares without case, leading or trailing spaces, or
    runs of spaces inside ("Choir  Loft " and "choir loft" are the same);
    a reference's ID compares as [its type](#references) says; any other
    value compares exactly, its kind included (`1` is not `"1"`); an empty
    value is no use. The check is part of validating a whole document,
    so every write (Save, Add, Duplicate, Undo, a record Revert, Reset)
    and every upgrade passes it. A duplicate is a value problem on each
    record's field, named with the other record's value ("Another rule
    already uses the group address 'choir'."), on the form's field or the
    table's line. Config that holds duplicates
    already stays editable and repairable, like other config failing
    today's checks: a write may not add a problem, so renaming one of
    them saves, while a third use of the value, or a rename onto another
    used value, is refused.

## Generated UI

The core renders all config UI from the schema; modules write no UI code.
Its components and their states are in the
[Sync UI spec](../ui/spec.md#pages-and-components).

- Forms for scalar and nested fields: text, numbers, On/Off, choices,
  lists of scalars (one item per line), nested groups, and discriminated
  unions and lists of them ([Unions](#unions)). A field the renderer can't
  edit yet (a list of groups, such as a roster's role sheets) is shown as a
  read-only summary, and a save keeps its stored value. So is a reference
  that has no [picker](#pickers) yet.
- A module's page holds its module-level settings and History; each record
  has its own page, with its own History (the revisions that changed it),
  and Add and Duplicate pages. Revert from a record's History restores only
  that record.
- **Collection tables** for lists of records, which dominate real configs
  (for example 102 Google Group rules or 76 roster spreadsheets): search,
  sort, add, edit, duplicate, delete, and bulk enable and disable. Their
  parts and states are in the UI spec's
  [Collection table](../ui/spec.md#collection-table).
  - **Columns come from the schema:** the record's label as the row
    header, then each top-level text, number, choice, On/Off or single
    reference field (sorted by the name shown), except `id`, `enabled` and
    `unique` fields (the label already names the record), then who changed
    the record last and when, then On or Off for a record with `enabled`.
  - **The view lives in the address:** search (`q`, over the label and the
    values shown, ignoring case), the Show filter (`status`), the sort
    (`sort`, `-` for descending), rows per page (`per_page`) and the page
    (`p`). With more than one collection on a page each name takes the
    collection's key as a prefix (`rules.q`). Nonsense in any of them reads
    as the default. Every request from the module's page carries the
    page's whole address, so Save, Revert, Reset and History keep the
    tables' views, and a table's reads keep History's.
  - **Sorting:** values of the column's kind sort by value (numbers as
    finite numbers, text without case); values stored in another kind, by
    config failing today's checks, follow as text; empty values come last
    either way. A record's name is always text.
  - **On or Off as stored:** a stored `enabled` that is neither true nor
    false shows as the form shows it ("Maybe (not a valid choice)"), never
    as Off, and both Turn on and Turn off repair it.
  - **Changes go first; reads never hold a change.** The module page's
    request model: changes preempt reads and never queue; reads coalesce
    with the latest winning for each form; a read whose form or controls
    the answer of a read out would replace calls that one off (it is read
    again after); and reads pause while any modal dialog is open (a
    confirm dialog, or the one asking before leaving with unsaved edits),
    so nothing changes under it and Stay or Cancel gives focus back to
    the control that opened it.
    - A change (Save, Revert, Reset, the switch, a table's Turn on, Turn
      off, Delete and Undo) goes at once. While one is out, every other
      change (the switch's choices included) is unavailable with "Wait for
      the current change to finish." on the line it already has, whatever
      reasons of its own it has: those words show over its own (Save's "No
      changes to save."), an edit lifting its own reason leaves it
      waiting, and its own show again once the change ends. One tried
      anyway is refused, never queued, so Cancel in a dialog leaves
      nothing to send later. Add and Duplicate are links to another page,
      not changes: they never wait.
    - A change calls off the reads out (their answers are never shown) and
      those waiting; once it is answered each is read again with the
      controls as the person left them, saying its words on the line the
      answer drew, unless a newer outcome is there.
    - A read (a table's search, Show filter, sort and paging, History's
      paging, Rows per page and Compare) may replace its own region and
      the regions its form declares (a table's answer also brings History
      and the switch). A newer read of the same form goes instead of the
      one out, from the controls as they are. Otherwise reads go one at a
      time.
    - A page back from the back/forward cache has nothing out, waiting
      or locked: each request out when it was left ends as unanswered
      (the core's in-place helper says so on its line), and no read
      called off or waiting goes again; its controls go back to the view
      the page shows.
    - A read called off is no refusal: nothing puts its controls back.
      Typing in the search box never makes a change unavailable, and Enter
      in it keeps the sort shown and starts on the first page, with script
      or without.
    - **A read's state is all in its form's controls.** A sort heading, a
      pager button or Compare puts its value in the form's control of its
      name and reads with no submitter, so a newer read of the same form
      keeps it; a new sort, search, Show or Rows per page starts on the
      first page. The search's pause after typing belongs to the table,
      not to one drawing of it: any newer read of the table calls it off,
      and words typed during it stay in a search box an answer draws
      meanwhile.
    - **One coordinator owns each request's life,** from when it is
      actually sent (a read that waited or is read again included): what
      it holds and locks, its words, where focus goes back and the cleanup
      of a read that got no answer or was refused (its controls go back to
      what the region shows; words typed in the search box stay, as the
      person typed them). A change's end restores every other control
      exactly as it was, its description too; a read read again never
      writes over a newer outcome on a shared line (Revert's on
      History's).
    - **Focus has one owner, the coordinator.** When a request ends, focus
      the person put somewhere stays, on the page's body too after a
      press outside any control. Focus a hold or the answer took away
      goes, in order, to what the answer asks for (an error summary; the
      table after a Delete or Undo), to where the action's form says it
      goes next (History's table after a Revert, the Settings tab after a
      Reset), or back to the control focused last while the request was
      out, or the one that took its place, found by its id or, for a
      row's name, Edit and Duplicate links, by a stable key
      ([UI-R-010](../../ui-conventions/spec.md#controls-and-saving)). A
      read's answer never moves focus elsewhere: not to the switch, even
      when it redraws it. A request lost when the page comes back from the
      back/forward cache is the one exception: its focus follows "Focus
      taken away" in [the in-place helper](../ui/spec.md#the-in-place-helper).
  - **A table's answer keeps the page in step:** a change also answers with
    History and the Revert and Reset tokens for its revision. A read that
    finds the config damaged, upgraded or repaired since the page was drawn
    makes every action unavailable until a reload, as the upgrade answer
    of the switch does.
  - **Refusals by the module's checks** name the records (or the undone
    revision) and each problem, by its field's title, on the table's own
    line.
  - **A record has one name everywhere:** its row header, a bulk change's
    outcome, History's changes, its own page and a refusal all name it by
    its label. A record without one (it fails its checks, or its config
    holds only IDs) goes by its first unique field: a text ("Rule 'choir
    loft'"), or a reference as it is shown everywhere; else by its first
    reference, unique or not; else "a rule with no name". Never its
    position, which the sorted, filtered and paged table never shows. A
    reason that leaves the page (a failed upgrade's alert, audit record and
    log, or a run refused on reading the config) is the exception: a label
    is config content, so there a record is named by the schema's titles and
    its position ("Rules › Rule 2 › Group address"), as
    [Config upgrades](#config-upgrades) requires.
  - Damaged config shows the table with no actions, only its repair. Config
    not yet upgraded lists no records and shows every action unavailable
    with storage's reason.
- Live pickers for references.

A module that needs custom UI indicates a gap in the renderer; fix the
renderer instead.

### Unions

- **A union is a Type select and the chosen variant's fields**
  ([UI-R-014](../../ui-conventions/spec.md#controls-and-saving)). Another
  variant's fields are hidden, never sent and never checked.
  - A union that may be empty offers Not set. One that must be set and
    isn't asks "Choose a type".
  - Two variants whose types read alike as text (`1` and `"1"`) are refused
    at registration: the select sends text.
- **A new type starts from its own defaults.** Nothing is carried over from
  the old variant, not even a field of the same name.
  - What was typed for another variant stays on the page until a save
    succeeds: choosing its type again brings it back, after a refused save
    too.
  - The line under Type names the fields the save drops: each field of
    another variant that holds more than its default ("Saving drops
    Ministry › Ministries.").
  - The revision's summary names them too ("… › Type; dropped Ministries"),
    and its comparison shows their old values.
  - A stored type that is no longer a choice shows its fields read-only. A
    save keeps them until another type is chosen, and then names them as
    dropped like any other's.
- **A list of unions** (such as a rule's sources) shows numbered items
  ("Source 1"), each with its own Type. Items are added at the end and
  removed on the page, and saved with the form.
  - After one is removed, the others stay matched to the values they were
    stored with, also through a refused save. The error summary follows:
    nothing in a removed item or a hidden type stays listed, and the other
    entries name their items by their new numbers.
  - A form that says nothing of the list (a page drawn by an earlier Sync,
    left open over an update) keeps the stored items.

## Saving, Preview and revisions

- **Save applies immediately.** There is no separate Review or Apply step.
  Save validates the schema and the next run uses the new config, as
  [UI-R-016](../../ui-conventions/spec.md#controls-and-saving) lets a
  product decide (Administrator decision, 2026-10-25).
- **Preview this change** runs the module's first job as a dry run against the
  unsaved edits and shows the planned changes (for example "adds 14 members
  to the group"). What it is asked with, how the edits reach the child, and
  how Preview queues, is in [Preview runs](../jobs/spec.md#preview-runs).
  When each job runs is set on the module's Schedule tab
  ([UI spec](../ui/spec.md#configuration-form)).
- Each save creates a **revision**: who, when, the `config_version` it was
  written in, and the full document. The UI shows diffs between revisions
  and can **revert** to any one. A revert runs the upgrade functions from the
  revision's `config_version` to the current one, validates the result
  against the current schema, and saves it as a new revision; a revision
  that cannot be upgraded or validated is refused with the reason.
- Config changes are written to the audit trail (see
  [logging](../logging/spec.md#audit)), with revision numbers and record
  ids but never the document's contents.

### Revisions

- **Revision numbers are shared by the whole module.** A module's History
  lists every revision. A record's History lists only the revisions that
  changed that record, so its numbers have gaps.
- **Each change is applied to the current config.** A save changes only
  its own part: the module-level fields, one record, or the records a bulk
  action names. That part is applied to the newest stored document, so two
  administrators saving different records both keep their changes.
- **Stale checks are per part.** A save, revert or delete is refused as out
  of date only when the part it changes was saved after the page showed
  it. The refusal names who saved that part last, and when
  ([UI-R-004](../../ui-conventions/spec.md#controls-and-saving)).
  - The page carries a token for each part: the number of the last
    revision that changed it. A change that was later changed back still
    counts, so a page that showed the old state is out of date.
- **Bulk actions** (Turn on, Turn off, Delete) save as one revision, all or
  none. **Undo** puts back the records a bulk action changed, as a new
  revision. It is refused when a later revision changed any of them, even
  back to the same value.
- **A revision's summary is text, written once.** It names records and
  references as they were named when it was saved, and a later rename
  doesn't change it. The comparison of two revisions shows current names.
- A change that leaves the config as it was saves no revision, so it
  offers no Undo. A change of a value's kind alone (a stored `0` where an
  On/Off belongs, now Off) is a change: it saves a revision, and History
  shows it.
- **Changes name the variant**: "Sources › Source 1 (Ministry) ›
  Ministries", and "Delivery (Email) › Address" for a union that isn't in a
  list.
  - A change of type is listed first, then each field dropped with the old
    variant, then each the new one holds. Fields that are empty or at their
    default are left out.
  - A stored type that is no longer a choice has no variant, but its fields
    are still named, by their names in words, when they change or are
    dropped ("Source 1 (Retired) › Name"). So is a key the schema doesn't
    know, anywhere in the config: a form doesn't show it, so a save drops
    it.
  - Items have no identity of their own, so a comparison pairs equal items
    first, then items of the same type, in order. Removing one item is one
    change, not a change of every item after it. An item is numbered by its
    place in the newer revision, or in the older one when it was removed.
  - A revert across a change of type puts back the whole variant and is
    checked as a whole, like any revert.
- **Reverting a record** from its own page restores only that record, as a
  new revision. Every other record stays as it is. Only that record's
  collection is checked in the old revision, so nothing else in it can
  block the revert, though an upgrade function that fails still does.
  Reverting from the module's History restores the whole document.
- A model change that keeps the `config_version` (a new field with a
  default) is not a change to the config. A save compares against the
  newest document as the current model reads it, so it touches only its
  own part.

### Damaged config

Stored config can fail the current checks in two ways, which Sync treats
differently.

- **A wrong value in the right shape** (text in a number field, a choice
  that is no longer offered) is fixed on the settings pages, one part at a
  time. A write to such config is accepted when it adds no new problem
  (see [Config upgrades](#config-upgrades)).
- **A broken shape** is damage: a whole document that isn't an object
  (any other JSON value, `null` included), a group that isn't an object,
  a list that isn't a list, a collection that isn't a list of records each
  with an `id` unique in the document, or a union whose type isn't a
  single value. The check takes any JSON value and never fails. No form
  can repair damage, since the form can't show such a value.
  - The module's pages show the config as text, with no inputs at all,
    under a notice naming where the damage is (by field titles and record
    positions, never a stored value). Add, Duplicate, delete and bulk
    actions are unavailable with that reason
    ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)).
  - The repair is a whole-document **Revert** to a revision that passes
    the current checks; the notice names the newest one. Failing that,
    **Reset to defaults** replaces every setting and record with the
    module's defaults, as one audited revision of kind `reset`, behind a
    confirmation that says what is lost: the records stored now, counted
    without the items that aren't records, or that they can't be counted.
    Reset is offered, and accepted, only for damaged config whose defaults
    pass the current checks; the notice reserves a status line for its
    button's reason, so another change out (a Revert) makes it wait
    without moving anything
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). When neither repair is possible, the notice
    says to restore Sync's database from a backup on the server.
  - Turning the module **on** is refused while it is damaged ("This
    module's stored settings are damaged. Revert or reset them before
    turning it on."), and the switch shows On unavailable with that reason
    beforehand. Turning it **off** is always allowed. Once a Revert or
    Reset repairs the config, it can be turned on.
  - Each action a page offers (Revert, Reset, turning on) has one check
    in storage, which both shows it available or unavailable with the
    reason and refuses it, so the page and the server never disagree.
  - Every write is refused through one guard in storage, which a test
    checks every writing function goes through. A Revert or Reset is let
    through only when its result passes the current checks in full, and no
    write may leave a broken shape behind.
  - Reading the config for a run refuses damaged config with the same
    plain reason, so a run records a failure rather than running on it.
  - History and Compare still show damaged revisions. A part not in its
    field's shape reads "can't be shown (stored as …)".

## Storage

- Each module's config is one JSON document in SQLite, with its revisions.
  A module without a stored revision starts from its model's defaults,
  saved as revision 1 by the system.
- Revisions are append-only: a stored revision is never changed or
  deleted. Every revision (a save, revision 1, an upgrade) is saved through
  one path, which checks the final document's shape right before saving
  it; the revision table refuses any other write.
- A small **key-value state store** per module holds operational state that
  is not config (for example the date the last unsubscribed report was
  sent).

## Config upgrades

When a new version changes a module's `config_version`, the upgrade functions
run at startup, and the upgraded document is saved as a new revision
attributed to the system. A module never runs with partially upgraded
config.

- The upgrades run in `parishkit-sync serve`, before the portal answers
  requests. A document is upgraded in memory and validated, then saved as
  one revision. If any step fails, nothing is saved.
- An upgrade must keep every record exactly once, with its `id`. One that
  drops, repeats, changes or adds a record fails, and so does one that
  leaves a collection malformed or any other part
  [damaged](#damaged-config). This is checked on the final, validated
  document, so a default, validator or serializer that changes the
  records or breaks the shape fails it too. An upgrade therefore cannot
  rename a collection.
- Each revision records which of its keys were collections, so an upgrade
  or revert never guesses from a list's shape. A recorded collection that a
  later version removes, or turns into another kind of field, still counts
  unless the manifest's `dropped_collections` names it with the
  `config_version` that removed it. A list never recorded as a collection
  never counts. What a revision changed is read the same way, each
  document with its own collections, so a dropped collection's records
  appear in their History.
- Config saved by a newer `config_version` (a downgrade) fails too.
- Config that is not yet upgraded is neither used nor editable: Save,
  Add, Duplicate and History's Revert are unavailable with that reason
  where they are offered. Stored
  config that no longer passes the current checks, record identity
  included, is refused plainly when read, naming the fields. Its settings
  page can still save the fixes one part at a time: on such config a write
  is accepted when it adds no new problem. A problem is its field (a
  record named by its id) and its kind of error, never its wording, so
  the same field failing in a new way counts as new.
  - A list item's problem belongs to the stored item, not to its place.
    Removing one item moves no problem to another, and the same problem
    typed into another item, or a new one, is new. A form of unions says
    which stored item each of its items is. In any other list (one item
    per line) an item is known only by its value, so a line changed but
    still wrong counts as new.
  - A problem in a union, or of the whole union, belongs to its type:
    another type's is new, even in a field of the same name.
- A database the upgrades cannot use stops `serve` with a plain message,
  even when no module is installed. A file that cannot be opened points at
  the data volume and the configured path, never at `migrate`, which would
  create an empty database in place of a lost one. A database without the
  module tables says to run `migrate`. A database error during the upgrades
  (locked, full, read-only, or a missing column), even inside an upgrade
  function, also stops `serve`, and is never treated as a module's failure.
- `/health` reports `config_upgrades` (`ok` or `failed`), counting only
  installed modules.

- **During an update** (the normal case), an enabled module's upgrade
  failure fails the new version's health check (HTTP 503), so the updater
  restores the pre-update snapshot and restarts the previous version (see
  [Updater](../deployment/spec.md#updater)). An alert names the module and
  the error. An update never succeeds by silently disabling a production
  sync. A module that is already off records the failure and stays off,
  but does not fail the health check, since nothing is disabled.
- **Outside an update** (for example a manual restart of the same version
  that finds an un-upgraded document), the failing module is disabled and an
  alert is raised.
- **Turning a module on** when it has a recorded upgrade failure re-runs its
  upgrade first. If the upgrade now works, it is saved as a system revision,
  the failure is cleared and the module turns on. The switch then says
  so, with a Reload link to the page as it is (its tab and History view
  kept), since the page around it shows the settings from before the
  upgrade. Until it is reloaded, that page's Save, Revert, Reset, Add and
  Duplicate are unavailable with that reason, and edits typed there stay;
  a save from it of a part the upgrade changed is refused as out of date
  anyway. If it still fails,
  turning on is refused with that failure's reason, and the module stays
  off.
- Either way the failure is audited and sent through the core's
  notification seam, which logs it until
  [#2468](https://github.com/epiphany40223/parishkit/issues/2468) adds the
  notification settings. The alert names the module and a plain reason,
  never the config's contents: a field is named only by its schema title,
  and a key the schema does not define is "an unexpected field".

## References

Config refers to upstream entities by **durable ID**, never by name.
Administrators pick entities by name from live search pickers.

| Type | Stored ID | Shown as |
|---|---|---|
| `PSMinistryRef` | ParishSoft ministry type ID | current ministry name |
| `PSMemberWorkgroupRef` | ParishSoft member workgroup ID | current workgroup name |
| `PSFamilyWorkgroupRef` | ParishSoft family workgroup DUID | current workgroup name |
| `CCListRef` | Constant Contact `list_id` | current list name |
| `GoogleGroupRef` | Google Directory group ID | current address and name |
| `CalendarRef` | calendar ID | current calendar or resource name |
| `DriveFileRef` | Drive file ID | current file title |

ID stability: ParishSoft ministry type IDs and member workgroup IDs were
verified unchanged across a rename in the ParishSoft UI
([#2210](https://github.com/epiphany40223/parishkit/issues/2210)). Family
workgroup DUIDs are expected to behave the same; verify when a module first
binds one. Constant Contact list IDs, Google group IDs, calendar IDs and Drive
file IDs are documented as stable.

Picker lookups are fetched live; results are held in memory for 5 minutes at
most.

- **Declaring one:** a field's type is one of the types above, `X | None`
  for one that may be empty, or a list of them for several. They may stand
  anywhere: in a record, a nested group, a union's variant, or a list of
  unions.
- **Only the ID is stored,** in its own type: a whole number for
  ParishSoft, text for the others. An ID of another type is refused, never
  converted, and so is one that is blank or has spaces around it.
- **Whether two IDs are the same is the type's own rule,** used by a
  [`unique`](#config-schema) field. A Drive file's ID compares exactly, as
  two files' may differ only by case. A calendar's ID, and any ID that is an
  email address, compares without case, as the CLI tools do.
- **Names are asked for together:** once for all that a page, a table's read
  or a saved change shows, never once for each.
- **A missing reference never stops a save:** no service is asked when config
  is saved. [The run fails instead](#missing-references).
- **Until it has a [picker](#pickers)**
  ([#2217](https://github.com/epiphany40223/parishkit/issues/2217)) a
  reference is shown by its name, or its kind and ID ("Ministry 4417") while
  the name isn't known, and its Change button is unavailable with the reason.
  Fields for calendars and for ParishSoft's three kinds, for one and for several,
  have a picker. The other kinds don't yet.

### Pickers

Reference fields that hold a list (for example a selector's ministries) use
a **searchable multi-select picker**, because a parish can have hundreds of
ministries:

- A filter box narrows the list as the administrator types (case-insensitive
  substring match on the current name).
- Each entry has a checkbox; several entries can be selected without
  reopening the picker, and selections persist while the filter changes.
- Selected entries are shown as a removable list, by current name, next to
  the field, with a count.
- "Select all shown" and "Clear shown" act on the filtered list, so "every
  ministry starting with 1" is a filter plus one click; the result is still
  stored as explicit IDs.
- What was chosen and isn't on the service's list stays, and is counted, until
  the administrator removes it.
- What was stored keeps its order, and what is added comes after it, so
  History shows only what changed. An ID that is sent or stored twice is
  stored once by a save that changes the list.

Single-reference fields use the same picker with single selection.

- **What a picker offers** is what the service lists for the account that the
  credential acts as. One that isn't on the list is found by its
  ID, as a calendar can be shared with the account without being on it. What
  can't be a calendar's ID (`primary`, a name) isn't asked for. The page says
  what an ID looks like and where Google Calendar shows it.
- **ParishSoft's kinds have no search by ID** (the Administrator, 2027-01-02): its
  list is all there is, and its pages don't show the numbers. The number beside a
  name in Sync only tells apart two of the same name.
- **Only what Sync showed can be saved.** Each entry carries its kind, ID and
  name, the module it was shown for and the time at which the service was
  asked, signed with the server's secret. A save that brings in an ID takes it
  only with such a proof of that very entity, or if this installation's config
  or its history holds it already. Otherwise the field says "Choose it again",
  and one for several names those that it means ("Choose Ministry 4417 again").
  So no service is asked at the save, and a page that stayed open for an hour,
  or over a restart, still saves.
- **What another organization showed can't be saved.** The proof of a ministry or
  a workgroup also names the organization it was asked for. If that isn't the
  parish's any more, the save is refused with "Choose it again", however often
  it is sent. That holds for an ID of the history too, as the same number may be
  another ministry's now, and for one that the record had before, if Done took it
  from that list. The words and the chip have the name by which the person chose
  it, and say that removing it helps too, as the new list may not have it: "Choose
  Lectors and Ushers again, or remove them: they came from another organization's
  list." A calendar's ID is the same for every account, so its
  proof holds on after the account was changed.
- **The name is stored with the save,** in the
  [current-names table](#current-names-table), as of the time at which the
  service was asked. So an old proof never hides a newer name. The time counts
  as now if it lies ahead, as the server's clock may have been put back. The
  save stands even if the name can't be stored, which the log says.
- **All that is wrong with a form is told at once:** an ID that needs
  choosing again, and every other field's problem.

### Lookups

A lookup asks a service what some entities are called, for a person who waits
for the answer on a page. **Check now** on a
[collection table](../ui/spec.md#collection-table) asks about everything that
the module's config references, of the kinds that the table can hold. A
[picker](#pickers) asks for all that the service lists, or for the one entity
whose ID was typed. Calendars can be looked up, and ParishSoft's ministries and
workgroups; each other kind comes with the first module that uses it, and until
then its table has no Check now and its fields no picker.

ParishSoft's need the parish's organization, which the Administrator confirms in
[Settings](../core/spec.md#the-parishsoft-connection). Until then Change and Check
now are unavailable, with the reason and a link there.

- **A lookup belongs to what it asked with:** the credential in the slot, its
  present value, and for ParishSoft the organization. The thread asks about the
  organization that the request had. After a change of any of them nobody joins
  that lookup, and its answer is neither shown nor stored. Sync looks at them
  once more in the transaction that stores the names, so they can't change in
  between. Otherwise a ministry or a calendar that another account can't see
  would be called missing. The page says that the connection was changed. If the
  same organization is back by then, the answer counts.
- **A lookup runs in a thread of the portal, not in a process of its own:**
  the smallest server has no memory for one more. This is the one exception
  to two rules: that module work never runs in the web process, and that the
  portal never loads a module's client libraries. So the thread may do little:
  one bounded read of names and IDs, and never a write to the service. A
  client library is loaded by the first lookup that needs it, not at the start.
- **A thread can't be killed.** So a lookup is over for the person after 30
  seconds, whatever its thread does then. A late answer is dropped, a hung
  thread doesn't hold up the next lookup, and past five of them no lookup
  starts, with the reason: a module can hold four kinds of references, each
  with a lookup of its own. Five of ParishSoft's lists at once took 4 MB of
  memory more at a usual length, and 21 MB at the most that is read. The
  thread ends then too, however slowly the service sends: a client library's
  timeout starts anew with every byte, so a timer ends the lookup's
  connections when its time is over, and connecting, to however many
  addresses, gets no more than the time left. Only finding the service's
  addresses (DNS) is outside both, which the system itself bounds.
- **Who may:** any signed-in administrator, as Sync has no lesser role.
- **How often:** one lookup of a module's kind runs at a time, and whoever
  asks meanwhile joins it. The next may begin 30 seconds after the last one
  began, however that ended, so nobody can flood a service. A picker's list
  and each typed ID are lookups of their own, which don't wait for Check now.
  There the next may begin after 3 seconds, as the person waits to try again,
  and at once after an empty list.
- **During an update** none starts, as with any change, and an answer that
  comes after the update began is dropped.
- **The credential** is the one chosen for the module's slot. It may be used
  while the module is off, as a module is set up before it is turned on
  ([credential store](../credential-store/spec.md#slots-and-binding)). It is
  opened, which counts as a use, only when a lookup really starts. Where it is
  missing or can't be used, the page says so beside a link to where it is
  chosen.
- **What an answer means:** the names of what the config references go to the
  [current-names table](#current-names-table). A list of calendars never counts
  as complete, since one need not be on the account's list to be shared with
  it. So each referenced calendar that isn't on the list is asked for by
  itself, and only the service's own "not found" for that one makes it
  [missing](#missing-references). It is found only by an answer that bears its
  ID. Any other answer about it leaves it as it was, and the page says how
  many there were.
- **ParishSoft's lists are all there is:** a ministry or a workgroup that isn't
  on its list is missing. So nothing may pass for a list that isn't one. Sync
  first asks which organizations the key opens, and goes on only if the one it
  is set up for is among them. It asks for that one's list, where ParishSoft
  takes its number. The list counts only if as many rows came as ParishSoft
  says there are, each of another entity, with an ID, a name and its
  organization. Another organization's rows are left out if the key opens
  several, and refused if it opens one. Anything else is a failure, which
  changes nothing. A parish may have none of a kind, and then ParishSoft's empty
  list is an answer. But it makes nothing missing: the page says that there was
  no clear answer about what the config references.
- **One change can go unseen** (accepted): if one entity is deleted and another
  added between two pages of a list, the number stays the same, and a third
  that moved to a page already read doesn't come. Sync then says that it is
  missing until the next check finds it again. Nothing is removed and no job is
  skipped or fails because of that mark: no job reads it. The mark only warns:
  on the module's pages, on the Dashboard, and in one message to the
  administrators.
- **Why a lookup failed** is told from the service's own error codes alone.
  The page says that the credential was refused only if Google says so of it
  (`invalid_grant`, `invalid_client`), and asks for the scopes only if Google
  says that they are missing. What a proxy or a broken server answers never
  makes somebody replace a good key.
- **A picker's answer is held in memory for 5 minutes** from when it was asked
  for, then dropped, together with the ID that was typed, as both can name
  people who are in no config. One thread drops them all in their time. If it
  died, the next lookup starts another; if none can be started, no lookup
  starts. Until then the panel opens at once, for another administrator too.
  One that found nothing is never used again: what was missing may have been
  shared since. An answer is held for
  the module and what it asked with, so another credential, a new key or
  another organization asks anew.
- **Nothing else is kept.** For Check now the rest of a list is dropped as it
  is read. No list, credential or word of a service's answer
  reaches the disk, a log or an error: a failure is told in Sync's own words,
  and the log has one line with counts. The client libraries' own log records
  are dropped in the lookup's thread, as an address holds an ID and a warning
  can quote an answer. Other threads' records are kept.
- **Only the service's own addresses are asked,** over HTTPS and without
  following a redirect. The token address that a Google key file names is not
  used. A proxy that the server's environment sets (`HTTPS_PROXY`) is used,
  as some parishes reach the internet only through one. It carries an
  encrypted connection whose other end must show the service's own
  certificate, so it sees which service is asked, but neither the credential
  nor an ID nor an answer. Who can set the environment could read the
  credential anyway.
- **After a restart** of the portal, a page that waits for Check now is told
  that it was interrupted, and a picker that its list couldn't be loaded.

### Current-names table

The names of what the config refers to, so that the pages can show them. This
is the one deliberate exception to
[No cached upstream data](../spec.md#no-cached-upstream-data).

- **What it holds:** one row for each entity that the config, or a revision
  kept in its history, references: its name, a second line where one helps (a
  Google Group goes by its address, with its name as the second line), the
  name before and when it changed, when the service last answered about it
  and last showed it, when it last gave no clear answer, since when it is
  [missing](#missing-references), and when the administrators were told.
- **Names of things:** ministries, workgroups, groups, lists, calendars and
  files. Sync never reads members' names for this table. But a thing's own
  name, second line or ID may name a person: a personal calendar's ID is an
  email address, and a group can bear a person's name.
- *Proposed:* **a name is kept after the last rule stopped using it,** as
  History still shows the revisions that did ("Lectors", not "Ministry
  4417"). It is kept, with the previous name and the dates, for as long as
  the history references the entity. When the history of a config goes, the
  names that nothing else references go with it. Today no revision is ever
  deleted.
- **Who writes it:**
  - Every saved revision gives each entity it references its row, so nothing
    else is ever stored. A field that becomes a reference in a module's new
    version needs a new `config_version`: its upgrade saves a revision, which
    gives the entities of the newest config their rows. Older revisions, read
    before the field was one, go on showing IDs.
  - What a service answered is stored by one function, `names.saw`, which
    picker lookups call, and jobs through `ctx` alone. A Preview
    [stores nothing](../jobs/spec.md#what-a-preview-may-not-do).
- **An older answer never overrides a newer one.** An answer counts from when
  the service was asked, not from when it is stored, which can be much later
  for a download. So it changes nothing about an entity for which the service
  was asked again since, and makes none missing that the config references
  only since then. All it may do is fill a name that is still empty. Of two
  answers asked for at the same time, the one that shows the entity counts.
  A time later than now, which a clock that was ahead has left behind, is
  ignored when stored and refused when new.
- **The pages show the current name,** in comparisons of older revisions too.
  Only a revision's summary keeps the name of the day it was saved.
- **A rename is logged once,** for example "Ministry 123 renamed 'A' to 'B'".
  A name that swings back and forth is logged each time.
  *Proposed:* a rename sends no message, and a note beside the reference
  shows it for 30 days.
- A name is kept as one line without control characters, at most 500 long. An
  empty one replaces none.

### Missing references

If Sync can no longer find a referenced ID upstream, the rule that uses it
**fails loudly** and the administrators are told. It is never treated as an
empty source, which could, for example, remove everyone from a Google Group.
The UI flags broken references and offers a picker to fix them.

- **An entity becomes missing in two ways only:** a complete list from the
  service doesn't have it, or the service itself says that it has no such ID.
  A list that was cut short, filtered or refused makes nothing missing.
  Neither does a complete one with nothing in it, which is likelier a fault.
- **Missing doesn't mean deleted.** An account that loses access gets a
  complete but shorter list, and Sync can't tell the two apart. So the words
  are "no longer found in ParishSoft, or no longer shared with Sync's
  account", or "Sync can no longer find" where there is less room, never
  "deleted".
- **Nothing is ever removed upstream because of it.**
- It keeps its last name and the time it was last seen, and is no longer
  missing as soon as the service shows it again. Both changes are logged once.
- **Until a service has answered for a kind of entity** that a table's
  records can hold, the table has no Broken filter and no notice, rather than
  say that nothing is broken. Where the page can ask ([lookups](#lookups)), it
  has both from the start, and the notice says that the records weren't
  checked yet. After that, the notice says that nothing is broken only when
  every reference in the table was checked and none is missing, with the time
  of the oldest answer that this rests on. If any is missing, it says how
  many records use one. Only if none is, but some weren't checked, does it
  say how many records use something that Sync hasn't checked yet. If all
  were asked about, but the service never gave a clear answer about some, it
  says that Sync couldn't tell, with the time it asked. A later unclear
  answer doesn't undo a clear one.
- **The run fails, whatever the job does.** Looking up an ID that isn't there
  raises `MissingReference`
  ([Module API](../jobs/spec.md#something-that-is-missing)). A job may catch
  it to leave that rule alone and go on with the next, but its step still ends
  as `failed`. The reason names each missing entity, with its ID and last
  name, and the rules that use it: "Ministry 4417 ('Lectors') is no longer
  found in ParishSoft, or no longer shared with Sync's account. It is used by
  rule 'Choir'." It names at most 5 entities and 3 rules for each, and the
  number of the others.
- **One rule that can't be used leaves its whole target alone.** The target is
  what it fills: the group, the list or the sheet. This holds for every module,
  whether something is missing, can't be used or wasn't loaded
  ([ParishSoft data](../parishsoft-download/spec.md#the-data)). Several
  sources or rules may fill one target, and comparing it with the others'
  people alone would remove everyone whom only this one brings. So a job looks
  up all that a target needs before its first change to it.
- **Each module that writes has a limit on removals of its own** (#2220, #2221),
  as today's tools have. The ParishSoft data can't tell everything: rosters that
  all come without a row look like rosters that nobody is in.
- **One message when an entity is missing and in use** (decided by the
  Administrator, 2027-01-01), which means that the newest config of a module, on
  or off, refers to it. It names the entity and the rules. What one answer
  finds missing makes one message together, as an account that loses its access
  loses many at once. There is no other while they stay missing, however many
  runs fail for it. An entity that is found again and then goes missing again
  makes a new one.
- **The message is never lost.** When the administrators were told is stored
  beside the time since when the entity is missing, once the message is handed
  over. Each answer about a kind of entity looks for those that are missing, in
  use and untold. So one that went missing while nothing used it makes its
  message once something does, as after an older revision is restored. If Sync
  stops between the message and storing it, the message is sent twice; so it
  can be if two processes store an answer at the same moment.
- **It stays visible until it is fixed:** the table marks the record and its
  page the entry. The [Dashboard](../ui/spec.md#dashboard) has an alert
  (decided by the Administrator, 2027-01-01), which comes with the Dashboard
  itself ([jobs task 10](../jobs/tasks.md)).
- **A test does this to every installed module** (`tests/sync/references_gone.py`):
  it takes away what each of its reference fields refers to, one at a time, and
  checks for each of its jobs that the rule changes nothing, that the others
  run and that the step fails with that reason. Then it makes the service
  refuse, and fail: nothing may be stored as missing, and no message sent. For a
  module that reads the ParishSoft data it also has the download leave out one
  roster at a time: nothing may change for that rule or for another that fills
  the same target, and the summary says so. And it has one roster at a time name
  only strangers: again nothing may change, and the step fails for it. Each module's case has two records
  that fill one target, or says why there can't be. Every reference of both is
  taken away in turn, and neither may change then. A
  module without such a case fails the test, and so does a reference field that
  its case doesn't fill. A reference in the module's own settings, outside a
  collection, can never pass, even when filled, as there is no second record
  that could go on: the first module with one needs a change to the test.

### No name patterns in stored config

Config never stores name prefixes or regular expressions. A selector that
the CLI tool expressed as a pattern (`ministry_prefix`, `ministry_pattern`)
becomes an explicit list of references. A ministry created later is not
picked up automatically; an administrator adds it with the picker. This is
deliberate: a rename can never silently move an entity into or out of a
rule.

## Legacy YAML import

A back-end management command, run inside the container (for example
`parishkit-sync import-legacy-config --dir /import [--dry-run]`). It is not
an administrator UI feature.

1. Imports credential files into the credential store.
2. Imports the repeated blocks (`common`, `logging`, `slack`, `parishsoft`,
   `google`, `email`) into core settings.
3. Imports each tool's domain config into its module, giving each imported
   record a new `id` (see [Config schema](#config-schema)).
4. Resolves every name to a durable ID against live ParishSoft, Google and
   Constant Contact.
5. Leaves out each name it can't resolve, and reports it (below).

**The import runs only into modules that are off, and leaves them off.**
Before it writes anything it checks every module it would import into, and
refuses, naming each one that is on. Turning a module on is a person's step,
after reading the report.

**A name is resolved only when exactly one entity fits it.** A name that no
ministry, workgroup, group, list or calendar has is unresolved. So is one
that fits more than one of the kind the field holds: the importer never
picks, and the report names the candidates with their IDs. A selector's
pattern is not such a name, as it is meant to match several.

**Unresolved names are left out, never stored.** A
[reference](#references) holds only an ID, so a name with no ID has nothing
to store. Nothing is dropped silently:

- The field, or the entry of a list, is left out. The report names the
  record, the field and the old name.
- A record that lost any name is imported turned off, if it passes the
  module's checks that way, even when the rest of it would work. A Google
  Group rule that lost one of its two ministries would otherwise remove that
  ministry's members at its next run. If the record doesn't pass, or its kind
  has no On/Off, it is not imported. The report lists it either way, with
  what became of it, and a person turns it on once it is right.
- A selector never silently becomes an empty one, which would match nothing
  or everything. A record with a selector or source left with nothing is
  treated the same way.
- **A record the import turned off keeps a mark** until a person has dealt
  with it:
  - The table's row and the record's page show it, with the reason: what was
    left out, by field and old name.
  - It goes when a person saves an edit to the record, or confirms on its
    page that it is right as it is.
  - A bulk Turn on skips marked records and says so, with how many and why
    ("Turned on 5 rules. 2 were skipped: the import left something out, so
    review each on its own page."). The records it can turn on are still one
    revision.
  - The framework keeps the mark beside the config, not in it, as a model
    refuses keys it doesn't know.

Selectors with a `ministry_prefix` and/or `ministry_pattern` (both must match
when both are set, as in the CLI tool) are resolved once, against today's
ministry names, to the list of every matching ministry's ID; the prefix and
pattern are then discarded. A selector with **neither** filter matches
every ministry in the CLI tool, so it is resolved to the IDs of all of
today's ministries, and the import report says that ministries created later
will not be added automatically. The import report lists each selector's
matches. A selector that matches no ministry is left with nothing, as above.

Google Groups workgroup sources follow the CLI tool's leader convention
before any name is classified as unresolved: for a source name "X", the
importer resolves "X" as the base workgroup and each existing "`X Ldr`" and
"`X Leader`" as leader workgroups. The report lists those found for each
source; having none is not a lost name. Having no base is: "X" is then
unresolved, even when a leader workgroup exists, because a renamed "X" looks
the same and its members would be removed from the group. The leader
workgroups found are kept in the rule, which is turned off, and the report
lists the source as one that may be meant to be leaders only, for a person
to confirm.

Ministry roster workgroup sources follow the rosters tool instead, which uses
**one** companion workgroup: the importer resolves "X" as the base and "X"
plus the configured `workgroup_leader_suffix` (default: a space followed by
`Ldr`) as the single leader reference. Here too "X" is unresolved when the
base doesn't exist. The roster is treated like any record that lost a name,
and the report lists it with the leader workgroup found, as one that may be
meant to be leaders only. If "X" validated in the CLI only through a sibling
with a different suffix (so the CLI built an empty roster), the import
report flags it.

`pk-cron-runner` settings map
to job schedules and timeouts. `--dry-run` prints only the resolution report.
Tests use sanitized fixtures; real parish configs never enter this
repository.

## Rejected approaches

- **Hand-written Django forms per module:** repeated work and inconsistent
  UX.
- **JSON Schema with a React form library:** too heavy for the footprint and
  the server-rendered UI.
- **Draft then Apply:** more UI and state for a small administrator team;
  Preview and revert cover the risk.
- **Matching upstream entities by name:** a ParishSoft rename has already
  broken production syncs.
