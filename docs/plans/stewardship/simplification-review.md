# Simplification review

The written review that
[#143](https://github.com/epiphany40223/parishkit/issues/143) asks for: it
measures the code on `main` at `4544d9c704` (December 25, 2026) and records what
the Administrator decided. It changes nothing itself.

## Summary

- **Stewardship has grown about 2.5 times since launch:** its Python from
  136,000 to 334,000 lines, its tests from 198,000 to 757,000. Dropping
  multiple campaigns now removes well under 1%.
- **The code is large, but not because it is copied.** About 1% of the Python
  has a second copy. The one copy that costs much is in SQL.
- **The largest cost is not on the issue's list:** each change to a database
  function stores the whole function again. Two thirds of the 122,600 lines of
  SQL added since launch are repeats.

## Decisions

The Administrator said yes to every recommendation on December 25, 2026. The
application changes only after the campaign has ended.

- **D1. Stop starting nine idle programs**
  ([#3901](https://github.com/epiphany40223/parishkit/issues/3901)): credential
  installers that nothing can send work to. This frees 0.8 GiB of memory. The
  rest of their setup stays.
- **D2. Keep the rules that both the database and the program check, and split
  two very large ones into parts**
  ([#3904](https://github.com/epiphany40223/parishkit/issues/3904)). No check
  becomes weaker.
- **D3. Remove the "exact" participation export**
  ([#3902](https://github.com/epiphany40223/parishkit/issues/3902)). Ordinary
  downloads stay; the records of old exact exports go.
- **D4. Keep the safeguards of background work as they are.** Nothing to do.
- **D5. Make one report function out of each of five pairs**
  ([#3903](https://github.com/epiphany40223/parishkit/issues/3903)), one for real
  and one for Testing answers. Reports look the same.
- **D6. Start the database's change history afresh between campaigns, but only
  when no installation is left that must be upgraded**
  ([#3905](https://github.com/epiphany40223/parishkit/issues/3905)). This removes
  up to 122,600 lines of SQL. It needs a change to the schema policy, and older
  backups would need the old release.
- **D7. Keep storing passwords and keys as now**
  ([#144](https://github.com/epiphany40223/parishkit/issues/144), closed). On one
  server, a separate secret store would replace little and add a service to run,
  back up and unlock.
- **D8. Share one encryption helper between Stewardship and Sync**
  ([#2470](https://github.com/epiphany40223/parishkit/issues/2470)): its tests
  first, the merge after the campaign.

Without D6, about 8,300 of 1.3 million lines go: D3 2,500, D5 and the dead
functions 2,000, single campaign (#145) 2,550, other clusters 1,250. The 40 to
50% once hoped for would mean giving up features.

## 1. Size today and growth

Physical lines in tracked files, comments and blank lines included, at
`4544d9c704`; the launch column is `940b39891b`.

| Stewardship | Launch, October 3 | Today | Growth |
| --- | ---: | ---: | ---: |
| Python, without Django migrations | 135,953 | 334,216 | 2.5 × |
| Django migration files | 19,220 | 38,675 | 2.0 × |
| SQL baseline (what a new installation starts from) | 31,404 | 33,741 | 1.1 × |
| SQL migrations (each change since) | 313 | 122,590 | 263 files, from 1 |
| Templates | 3,816 | 13,501 | 3.5 × |
| JavaScript | 4,848 | 24,824 | 5.1 × |
| CSS | 712 | 6,853 | 9.6 × |
| Shell | 855 | 14,276 | 17 × |
| Tests, Python | 198,229 | 756,826 | 3.8 × |

- **Database:** a new installation ends with 872 functions of 35,376 lines (the
  last definition of each, over the baseline and then every migration in order)
  and 701 triggers, checks the database runs itself at each change.
  `schema-baseline.json` holds both counts.
- **Elsewhere:** Sync, new since launch, has 24,789 lines of Python and 65,196
  of tests. Shared Python went from 13,693 to 41,596 lines, 18,289 of them the
  new host tools; Markdown, everywhere, from 59,011 to 156,354.
- **Tests:** 2.3 lines for each line of Stewardship Python, 1.5 at launch.
  Database tests are 304,296 lines, browser tests 143,656.

To repeat it, in `bash`:

```sh
REV=4544d9c704 S=src/parishkit/stewardship T=tests/stewardship
lines() { # PATH PATTERN [PATTERN TO LEAVE OUT]
  git ls-tree -r --name-only "$REV" -- "$1" | grep -E "$2" |
    grep -vE "${3:-^$}" | while read -r f; do git show "$REV:$f"; done | wc -l
}
lines $S '\.py$' /migrations/; lines $S '/migrations/.*\.py$'
lines $S '\.sql$' /migrations/; lines $S '/migrations/.*\.sql$'
lines $S '\.html$'; lines $S '\.js$'; lines $S '\.css$'
lines tools '^tools/stewardship.*(\.sh|/pk-[^/]*)$'
lines $T '\.py$'; lines $T/database '\.py$'; lines $T/browser '\.py$'
lines src/parishkit/sync '\.py$' /migrations/; lines tests/sync '\.py$'
lines src/parishkit '\.py$' 'parishkit/(stewardship|sync)/'
lines src/parishkit/hosttools '\.py$'; lines . '\.md$'
```

## 2. What makes it large

### Rules enforced in SQL and in Python: keep, in smaller parts (D2)

- **Protects against:** a mistake in Python, two requests at once, or a stolen
  service login writing what must not exist
  (`test_credential_isolation_postgresql.py`). No record was found of a trigger
  that stopped a real error on a site.
- **Costs:** 529 of the 872 functions serve triggers (20,252 lines). A rule
  written twice can disagree with itself: the database refused a Family's
  answer that Python accepted
  ([#1909](https://github.com/epiphany40223/parishkit/issues/1909)), refused
  one Family's invitation at every attempt
  ([#439](https://github.com/epiphany40223/parishkit/issues/439)), and read a
  table its caller had no right to read
  ([#2163](https://github.com/epiphany40223/parishkit/issues/2163)).
- **Split, with every check unchanged:**
  - `stewardship_safe_context_v1` holds the closed list of details that each
    kind of audit record may have, which `audit/schemas.py` holds too. It has
    been stored again 32 times (7,046 lines). The four kinds that change most
    get a function each, as do the rules that kinds share, and a change stores
    only that one
    ([#3904](https://github.com/epiphany40223/parishkit/issues/3904)).
    Checking only the shape would save more,
    but let a name or an address in under a new key, which the
    [data spec](../../specs/stewardship/data/spec.md) forbids.
  - `stewardship_submission_guard_v1` checks a Family's answers at every
    Submit. It had 267 lines, stored whole by four migrations (992 lines). It
    keeps who may submit, on which form and when;
    `stewardship_answer_sections_guard_v1` holds the closed list of answers and
    calls one function for each section, so a new kind of answer stores only
    what is new
    ([#3904](https://github.com/epiphany40223/parishkit/issues/3904)).
  - `stewardship_response_derived_guard_v1` checks what follows from an answer,
    such as a proposed change. It had 658 lines, stored again 21 times (10,348
    lines). It keeps the rules of every row, the receipt and the request for
    information, and calls a function for each kind of change: a new one, and an
    update by publication, by a refresh or by the web login
    ([#3904](https://github.com/epiphany40223/parishkit/issues/3904)).

### One container for each credential: do not start the idle nine (D1)

- **Protects against:** one broken-into service reading every secret. Each
  installer can write one credential and open only the sealed messages for it.
- **Costs:** memory. On one production site with 16 GB, `docker stats` on
  December 25, 2026 showed 85 to 94 MiB for each idle installer, of about 2.4
  GiB for all 20 containers.
- **Finding:** only `parishsoft`, `google_workspace` and `slack` can get work:
  the only senders, the setup wizard and the Integrations page, offer just
  those (`accounts/setup_credentials.py`, `integration_credentials.py`). The
  other nine publish a public key that nothing reads, and wait.
- **Do:** give the nine a Compose profile, as the one-shot services have: still
  defined, never started. Logins, addresses, PostgreSQL's access rules, grants
  and the connection budget stay as they are. One PR changes
  `runtime_topology.py`, `deploy/stewardship/compose.yaml`, the fixed list in
  `host/install_start.py` (which starts them by name), the tests' Compose
  files, the operations spec and the installer guide.
- **A running site:** the upgrade stops the nine as always and does not start
  them again. As built (#3901), it also removes their stopped containers,
  System health leaves their last records out, and the installer has no fixed
  list any more but starts what the Compose file does. The upgrade's check
  of database sources starts each once, briefly. All this is read from the
  code: try it on a local site first.
- **Not a complete removal:** the Compose file is refused unless logins and
  services agree (`runtime_hba.py`), so services, logins, grants, connection
  budget, upgrade check and System health would all change in one release. The
  three that stay would get new addresses, and so new access rules. Each site's
  recorded settings name the nine and must still load, and nothing deletes old
  logins. It would save no more memory.
- **[#2347](https://github.com/epiphany40223/parishkit/issues/2347)** says that
  any fix "must keep one process per target" and rejects starting installers on
  demand; on November 1 the Administrator declined its redesign as not worth
  the complexity. D1 departs from "one process" for the nine. Its reason still
  holds: no process gets a second secret, and nine folders lose the process
  that can write to them. Nothing starts on demand; replacing those keys is
  planned as an operator's command
  ([#3711](https://github.com/epiphany40223/parishkit/issues/3711)).
- **Keep the three others separate:** sharing one would save only 0.2 GiB more.

### Exact, reproducible exports: one part is already dead (D3)

- **Protects against:** a file that mixes old and new figures, and a page that
  waits minutes for it. A report email can be built again with the same
  numbers.
- **Costs:** about 6,900 lines for exports and the stored report figures
  ("facts"), and three recorded failures of background work
  ([#287](https://github.com/epiphany40223/parishkit/issues/287),
  [#3061](https://github.com/epiphany40223/parishkit/issues/3061),
  [#3064](https://github.com/epiphany40223/parishkit/issues/3064)).
- **Drop:** the "exact" participation export. Its page button went in #1537 and
  its command in #2780, and only tests still create a request. That is
  `reports/exact_*.py` (679 lines), most of `schema/exact_exports.sql` (254)
  and 1,700 lines of tests. Done
  ([#3902](https://github.com/epiphany40223/parishkit/issues/3902)); the
  file keeps the three tables, because frozen migrations alter them.
- **What must stay or change:** `stewardship_exact_fact_pin_guard_v1` also
  protects the figures of report emails, so it stays, without its export part.
  Nine other functions name the exact ones and need new versions, among them
  `stewardship_export_request_guard_v1`, `stewardship_fact_disposable` and
  `stewardship_source_pin_guard`; so does `reports/fact_tasks.py`.
- **Condition:** no old request is unfinished or can still be retried. Single
  requests can never be deleted, so the migration drops their tables whole.
- **Keep:** ordinary exports and facts, which emails and dashboards use too.
- **Risk:** medium, for report emails.

### Hardened background work: keep (D4)

- **Protects against:** sending an email twice or losing one when a service
  stops midway, as every deploy makes it do
  (`test_crash_after_submitting_never_resends`,
  `test_two_bulk_senders_never_send_a_message_twice`). A search of the issues
  found none about a duplicate Family email from a stopped worker.
- **Costs:** about 3,600 lines in `jobs/`, shared by every task. A claim
  ("lease") that ran out has caused failures (#287, #3061), since repaired.

### The fifth driver: every database change stores whole functions

- **Protects against:** a database that is not what the code expects.
  Migrations never change once released, and each checks itself.
- **Costs:** of 122,590 lines, 78,153 repeat a function that already existed
  and 13,342 are self-checks. Some 177 database test files (85,700 lines) name
  a frozen file, many to test the step from one version to the next.
- **Between campaigns (D6):** each campaign is a fresh installation. Once every
  older one has been taken down, no database needs the old steps, so a new
  baseline can replace all migrations and the tests of the steps between them.
  No released file is edited: a new set starts.
- **What it needs:** the
  [schema policy](../../specs/stewardship/operations/spec.md#post-launch-schema-policy)
  must allow it. The new release must refuse a database with the old history,
  in case a site was overlooked. The upgrade-parity test, the updater's schema
  fingerprint and the image-upgrade test need a planned break. Before the old
  files go, compare the schema of the old chain with the new baseline's, once.
- **Risk:** high if an installation is overlooked, otherwise low.

## 3. Duplicated code

Method: scripts compared Python functions of about seven lines or more by their
tokens, runs of five to eight equal lines in all files, and the final SQL
functions of 15 lines or more. Lines saved are estimates.

| # | What is repeated | Where | Saves | Deliberate differences, home and risk |
| --- | --- | --- | ---: | --- |
| 1 | Report functions for live and Testing answers, 90 to 98% equal (D5) | `stewardship_financial_report_v1`/`v2`, `ministry_report_v3`/`v5`, `ministry_packet_v1`/`v2`, `ministry_followup_v1`/`v3`, `information_report_v1`/`v3` | 1,400 | The second takes the mode and the rehearsal; a Testing request never counts as consent. Keep the second and call it with `live`, also from the export triggers and the leader email function, which call the first. `information_report_v3` also needs a time zone and counts days in it; `financial_report_v2` finds each response singly, so time it on a full-size campaign. Medium risk: compare results on the same data first. Done ([#3903](https://github.com/epiphany40223/parishkit/issues/3903)), 2 PRs |
| 2 | "Historical records are append-only" trigger functions | 60 of 81 have one body, spacing aside | 460 | None but the name. One function, only as part of D6: replacing the triggers on a live site gains nothing. Low risk |
| 3 | Report and review page plumbing: `_error`, `_audit`, `_principal`, `paging_values`, page building | `reports/*_views.py`, 8 to 10 places | 350 | Template, words and audit action differ: pass them in. New `reports/view_support.py`. Low risk. 2 PRs |
| 4 | Task handlers, `deliver_*`, worker `main` | Nine `*_handler` functions in `reports/`, `campaigns/`, `jobs/`, `source/`, `accounts/`; five `*_delivery.py`; five workers | 230 | Admission rules differ and stay. Shared part in `jobs/`. Medium risk: mail. 2 PRs |
| 5 | Test helpers: a second database session, scroll and layout checks, script stubs, claims | About 40 files in `tests/stewardship`, 4 in `tests/sync` | 300 | Small time limits differ. Each product's own helper file. Low risk. 2 PRs |
| 6 | Setup wizard checks: `run_pending`, `recover_pending`, `live`, test-message views | `accounts/setup_checks.py`, `setup_lookups.py`, `setup_mail*.py`, `setup_notification*.py` | 125 | The provider call differs. A shared `accounts/setup_relay.py`. Medium risk: handles sealed keys. 1 PR |
| 7 | Mount checks | `backup_`, `offline_` and `uploader_boundaries.py` | 70 | Messages differ. `service_boundaries.py`. Low risk. 1 PR |
| 8 | Settings page admission block | `campaign_views`, `campaign_create_views`, `option_editing`, `parish_views`, `reminder_workgroup_views` | 70 | Permission differs. Same folder. Low risk. 1 PR |
| 9 | Sync form error and leave-page handling | `config-form.js`, `settings.js`, `wizard.js` | 60 | None found. One file beside them in Sync. Low risk. 1 PR |
| 10 | Encryption step and length-prefixed packing (#2470) | `accounts/cryptography.py`, `sync/secrets/crypto.py` | 25 | Storage form, key names and errors all differ. It would be `parishkit/aead.py`. High care: it opens every Family's code. See D8 |

Also dead: `stewardship_directory_report_v1`, `ministry_report_v2` and
`limitations_report_v1` have no caller but tests, and `ministry_report_v1` only
a branch of `stewardship_ministry_export_capture_v2` that the application no
longer reaches. Drop all four (609 lines) with cluster 1, and replace that
trigger function in the same migration. Done, with the cluster.

**Alike, but best left apart:**

- **Host scripts:** four share marked blocks, about 900 lines of copies, which
  tests keep equal, since each script goes to a server alone. Once the
  [updater](../../specs/host-tooling/spec.md#stewardship) has replaced the
  scripted upgrade, that script (3,475 lines) and its copies go.
- **The older command-line tools** repeat some 200 lines, mostly loading Google
  credentials. They retire with
  [#2227](https://github.com/epiphany40223/parishkit/issues/2227).
- **`daily_digest` and `weekly_digest` modules:** retired, but report emails
  use much of this code.

## 4. What #145 will remove

PRs C and D are described in the
[root spec](../../specs/stewardship/spec.md#one-campaign-per-installation),
which still matches the code. Checked against the inventory of December 14:

- **C1 (Python):** the actions archive, unarchive, Return to Testing and purge
  in `campaigns/lifecycle.py`, with the purge gate, the test-only
  `draft_creation_admitted` and `Capability.PURGE`.
- **C2 (Python):** branches for archived and purging campaigns in views, reads,
  templates and help. Today 82 source files (86 then) and 80 test files (74
  then) hold one of the names; new are `source/ministry_catalog.py`,
  `help/en/sent-mail.md` and `users-emails.html`.
- **D (one migration):** fewer campaign states and two narrower guards. Its
  number 0239 is long taken; the next free one is 0265 today.
- **Size:** still about 2,900 lines out and 350 in, mostly tests: 3 to 4 PRs.

Despite their names, these stay: **Cancel go-live** (`withdrawal_commands.py`)
is the way back to Testing before the start; `campaigns/cleanup_*.py` deletes
Testing data at go-live; the session "purge" removes expired sign-ins.

## 5. Proposed order

**During a campaign** (tests, tools and documents only): the tests of #2470
that pin both stored forms (2 PRs); shared test helpers, cluster 5 (2 PRs);
fewer database tests per pull request
([#3854](https://github.com/epiphany40223/parishkit/issues/3854)); and the
decisions made here, written into the specs (1 PR).

**After the campaign and its close-out,** in this order:

1. D1: stop starting the nine idle installers (1 PR).
2. Single campaign (#145): C1, C2, D (3 to 4 PRs).
3. D3: remove the exact export (2 PRs).
4. D5: one report function in place of two, and drop the dead ones (3 PRs).
5. D2: split the audit check, then the guard of the answers
   (`stewardship_submission_guard_v1`) and the guard of the changes
   (`stewardship_response_derived_guard_v1`) (3 PRs).
6. Clusters 3, 4, 6, 7, 8 and 10 (D8) (9 PRs); 9 when Sync's work resumes.
7. The scripted upgrade, when the updater has replaced it (1 to 2 PRs).

**Between campaigns, with no installation left to upgrade:** D6, with cluster 2
(2 PRs). If D6 is certain, do D2 and D5 with it: until the first site is
installed from the new baseline, they need no migration.

**Leave as they are:** the 59 old review guides in `docs/guides` (`*review*`,
8,906 lines). Other documents link to 58 of them, on 225 lines in 64 files,
some as proof that a phase was accepted, and some reasons are written nowhere
else.

**Never:** edit a released migration; put several secrets in one installer;
rewrite `campaign_id`, which emailed codes and links depend on; or merge the
marked blocks of the host scripts into a file that must travel with them.
