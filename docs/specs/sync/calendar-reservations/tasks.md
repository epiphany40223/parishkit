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
- [x] **2** Google: `google.py` reads the events and sends one answer, with limits and retries, against a made-up Google. No test asks the real one. `tools/calendar_first_look.py` is the first real request, which only reads; the Administrator decides when.
  _Spec: spec.md#access, spec.md#asking-google, spec.md#the-first-real-request_
- [x] **3** The job (`job.py`): read every calendar, decide, check the limit, answer; Preview, log and summary; a calendar that is missing or can't be used. An invitation left for a person is logged once, and again if its time, who booked it or the reason is another. A test plants a guest, a description, a place, a link and a key in every answer of the made-up Google, and finds them nowhere; a planted title and booker only in the log line of their answer and in a Preview's list.
  _Spec: spec.md#behavior, spec.md#what-a-run-says_
- [x] **4** The module in Sync: its line in `SYNC_MODULES`, its `World` for the test of missing references, the check of a Google credential (`apps.py`, `google.check`), memory, browser tests and [the guide for the Administrator](../../../guides/sync-calendar-reservations.md). The first look has shown that Google behaves as planned. `trial.py` holds Sync to one answer in one calendar, and another needs settings that are saved again.
  _Spec: spec.md#access, ../modules/spec.md, ../credential-store/spec.md#kinds_
- [ ] **4b** End the hold: `TRIAL = False` in `trial.py`, once the Administrator's made-up event has shown that all guests stay. It goes to Stewardship first, with what the event showed. The words on the hold go from the guide and the spec too: `grep -nE "holds itself|no more|one answer|trial\.py" docs/guides/sync-calendar-reservations.md docs/specs/sync/calendar-reservations/spec.md` finds each place, and nothing once it is done.
  _Spec: spec.md#the-first-real-request_
- [ ] **5** Retire `pk-validate-gcalendar-reservations`, once those who use it have moved, with the comparison and `tools/calendar_first_look.py`. Closes #2223.
  _Spec: ../spec.md#retiring-the-command-line-tools_
