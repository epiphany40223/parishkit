# ParishKit Sync — Calendar reservations tasks

Implementation tasks for the [calendar reservations spec](spec.md), tracked in
[#2223](https://github.com/epiphany40223/parishkit/issues/2223) (epic
[#2205](https://github.com/epiphany40223/parishkit/issues/2205)). Each task is
a pull request. Every one but the last says `Refs #2223`.

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Tasks

- [x] **1** Settings and decisions: `parishkit/sync/calendar_reservations/` with `manifest.py`, `events.py` (what is kept of an event) and `decide.py` (who gets the room), and the comparison with today's tool. Nothing asks Google yet, and `SYNC_MODULES` doesn't list the module.
  _Spec: spec.md#behavior, spec.md#differences_
- [ ] **2** Google: reading the events and sending one answer, with limits and retries, against a made-up Google. No test asks the real one. The Administrator decides when the first real request is made; it only reads.
  _Spec: spec.md#access_
- [ ] **3** The job: read every calendar, decide, check the limit, answer; Preview, log and summary; a calendar that is missing or can't be used. An invitation left for a person is logged once for each version of its event.
  _Spec: spec.md#behavior, spec.md#what-a-run-says_
- [ ] **4** The module in Sync: its line in `SYNC_MODULES`, its `World` for the test of missing references, the check of a Google credential, memory, browser tests and the guide for the Administrator.
  _Spec: ../modules/spec.md, ../credential-store/spec.md#kinds_
- [ ] **5** Retire `pk-validate-gcalendar-reservations`, once those who use it have moved, with the comparison. Closes #2223.
  _Spec: ../spec.md#retiring-the-command-line-tools_
