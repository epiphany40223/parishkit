# ParishKit Sync — Google Groups tasks

Implementation tasks for the [Google Groups spec](spec.md), tracked in
[#2220](https://github.com/epiphany40223/parishkit/issues/2220) (epic
[#2205](https://github.com/epiphany40223/parishkit/issues/2205)). Each task is
a pull request. Every one but the last says `Refs #2220`.

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Tasks

- [x] **1** Settings and decisions: `parishkit/sync/google_groups/` with `manifest.py`, `addresses.py` (when two addresses are one) and `decide.py` (who should be in a group, and what to change), and the comparison with today's tool. Nothing asks Google yet, and `SYNC_MODULES` doesn't list the module.
  _Spec: spec.md#behavior, spec.md#differences, spec.md#the-forms_
- [!] **1b** The limits, in the place that `decide.py` has for them, and their settings. They make a type of their own, which nothing else makes and without which a job can't carry out a plan. It takes the place of the test that nothing uses `compare`. Waits for the Administrator's answers.
  _Spec: spec.md#limits_
- [ ] **2** The picker for Google Groups, and Check now.
  _Spec: ../modules/spec.md#pickers_
- [ ] **3** Google: read members, ask about one address, and the three changes, with limits and retries, against a made-up Google. A command for a first look, which only reads; the Administrator decides when.
  _Spec: spec.md#what-is-changed_
- [ ] **4** The job: read, decide, stop or change, log and mail; Preview; a roster or a group that is missing or can't be used.
  _Spec: spec.md#behavior, ../modules/spec.md#missing-references_
- [!] **5** Letting through once what a limit stopped. Waits for the same answers.
  _Spec: spec.md#limits_
- [ ] **6** The module in Sync: its line in `SYNC_MODULES`, its `World` for the test of missing references, memory, browser tests and the guide for the Administrator.
  _Spec: ../modules/spec.md_
- [ ] **7** Retire `pk-sync-ps-to-ggroup`, once those who use it have moved, with the comparison. Closes #2220.
  _Spec: ../spec.md#retiring-the-command-line-tools_

## The tests of today's tool

What becomes of those in `tests/test_sync_google_group.py`:

| They test | In Sync |
|---|---|
| who should be in a group: sources, selectors, static members, leader roles, several addresses, a shared one, what is no address | `test_groups_decide.py`, and the comparison |
| what to add, remove and change, aliases and Google's ID | the same |
| that settings with a doubled group, an unknown key or no source are refused | `test_groups_manifest.py`, and the framework's own tests |
| the pattern for ministry names, a selector that fits none, the mail's sender | nothing: no setting has them any more |
| large and complete removals | task 1b |
| additions that Google calls doubled, the order of changes, credentials and their scopes | task 3; the order is decided already in `decide.py` |
| the whole run: dry run, mail, a group or a source that is missing, one failure among others | task 4 |
| whether members may post to the group | nothing, if the Administrator agrees: that needs a permission to change each group's settings |
