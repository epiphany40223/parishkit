# Stewardship test efficiency

## Execution policy

Use focused tests while implementing or correcting a finding. Commit and push
coherent checkpoints early; let draft-PR CI run the complete acceptance suite
while peer reviews proceed. Do not routinely repeat the same full suite locally
and in CI. Required exact-head checks remain mandatory, and so do the coverage
floors, in every full run ([what the gate checks](#what-the-coverage-gate-does)).
Following
the September 17 human decision, use protected auto-merge without a merge queue
or its duplicate CI run. A superseded PR run is cancelled; main runs retain
independent concurrency groups. The review gates are unchanged. This follows
[GitHub's workflow concurrency contract](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#concurrency).

This removes a second execution of the same suite, not an identical validation
context: the queue formerly retested against its then-current merge base. PR
checks use [GitHub's test merge](https://github.com/actions/checkout#checkout-pull-request-head-commit-instead-of-merge-commit)
when checking out a `pull_request` event, but do
not automatically rerun for every later change to `main`. The repository does
not require branches to be up to date, so two PRs that each passed against an
older base can still combine into a regression. The
[release-train policy](#release-trains) closes that gap: a release ships only
a tree that a successful full run already tested, which release trains
provide by testing the integrated tree before anything merges
([#158](https://github.com/epiphany40223/parishkit/issues/158)). A push to
`main` therefore does not rerun the suite. Its only job, `main-tree-evidence`,
reports whether a full run covers `main`'s tree; a tree none covers gets one
full run each night (see [Nightly evidence](#nightly-evidence),
[#2787](https://github.com/epiphany40223/parishkit/issues/2787)). Ready PRs, including one just marked ready
([#2451](https://github.com/epiphany40223/parishkit/issues/2451)), run the
jobs their changes can affect (see
[path-based job skipping](#path-based-job-skipping)); the full suite runs, by
default, on a manual `workflow_dispatch`, which a release requires for its
tagged tree (see
[release evidence](#release-evidence)). Do not represent auto-merge as
restoring the removed queue guarantee.

## Path-based job skipping

A full run costs about 280 runner minutes, most of it in the PostgreSQL shards
(see [#158](https://github.com/epiphany40223/parishkit/issues/158) and
[#626](https://github.com/epiphany40223/parishkit/issues/626)). A ready PR, or
a dispatch that explicitly asks for affected jobs, therefore skips each heavy
job group that none of its changed paths can affect. The `decide` job's
([Deciding first](#deciding-first)) "Classify changed paths" step (`parishkit.stewardship.quality_paths`) maps
every changed path to the groups it needs and exports one `true`/`false`
output per group:

| Group | Jobs |
| --- | --- |
| `postgresql` | database shards (and, in a full run, the combined coverage gate) |
| `browser` | browser engines |
| `compose` | compose-core |
| `operational` | operational scenarios |

| Changed path | Groups that run |
| --- | --- |
| Documentation (see below) | none, `validate` and `stewardship-baseline` only |
| Templates under `src/` | `postgresql`, `browser`, `compose` |
| Static assets under `src/` | `browser`, `compose` |
| Help topics (`src/parishkit/stewardship/help/*.md`) | `postgresql`, `browser`, `compose` |
| Python the browser tests can reach (see below) | all |
| Other application Python | all but `browser` |
| `tests/stewardship/*.py` the browser tests can reach | all but `compose` |
| Other `tests/stewardship/*.py` | `postgresql`, `operational` |
| Test fixtures (`tests/stewardship/fixtures/`) | as other paths, `compose` kept |
| Browser tests (`tests/stewardship/browser/`) | `browser`, `operational` |
| Database tests (`tests/stewardship/database/`) | `postgresql`, `operational` |
| `tests/test_*.py` the database or browser tests can load (see below) | `operational` and that group |
| `tools/`, `scripts/`, other `tests/test_*.py` | `operational` |
| Host tooling: `src/parishkit/hosttools/`, `src/parishkit/stewardship/host/` and their tests (see below) | none, `validate` only; `compose` for `src/` |
| Shared UI component checks (`tests/shared_ui/`) no database test reaches (see below) | all but `postgresql` |
| `ci.yml` changed only in Sync's jobs (see below) | all but `postgresql` |
| CI, deployment and test infrastructure (see below) | all |
| Anything else | all |

When the `operational` group runs in a pull request's run, it may run two of
its eight scenarios (see
[Two operational scenarios](#two-operational-scenarios-on-pull-requests)).

When the `browser` group runs in a pull request's run, it tests Chromium
alone; every dispatch, and a pull request labelled `ci: all-engines`, tests
every engine (#2788, see
[Chromium-only pull requests](stewardship-browser-ci.md#chromium-only-pull-requests-2788)).

Documentation means `docs/`, `AGENTS.md`, `CLAUDE.md`, `LICENSE`,
`.pymarkdown.json` and `scripts/*/README.md`. CI, deployment and test
infrastructure means `.github/`, `deploy/` (including the Dockerfile),
`tools/ci-pip-install.sh`, settings, schema, migrations, the `quality*.py` CI
tooling and the shared conftests. "Anything else" includes requirements,
`pyproject.toml`, `README.md` (an image input) and any new top-level path.

Two rules spare only the `postgresql` group, for changes no database test can
observe ([#2975](https://github.com/epiphany40223/parishkit/issues/2975)):

- `.github/workflows/ci.yml`, when its change touches only Sync's jobs (`sync`
  and `sync-*`). The classifier reads the file at the diff's base (the test
  merge commit's first parent, or an `affected` dispatch's merge base with
  `main`, so a `ci.yml` change `main` made after the pull request's base never
  counts as the pull request's own), parses both versions, drops Sync's jobs,
  and requires everything left to be equal: every top-level key (`on`, `env`,
  `permissions`, `concurrency`, ...) and every other job. Parsing expands
  YAML aliases, so an anchored step a Sync job shares with another job changes
  that job too. Values must match both as exact text and as typed values, so
  neither a YAML 1.1 coercion (`1` to `true`, `40` to `40.0`) nor a quoting
  change (`3.10` to `"3.10"`) passes as equal. A job outside Sync's that
  `needs` a Sync job, a new file, a failed `git show` or an unparsable version
  keeps every group.
- `tests/shared_ui/` (the shared UI component checks), unless the database
  tests reach the directory: the database tests' closure (`database_modules`,
  described below; it follows bare names such as `shared_ui.toggletip` that
  pytest resolves from `tests/`) must contain no module that names
  `shared_ui`. An unknown closure or an unreadable file keeps the group. The
  check covers the whole directory, since its helpers read each other and
  their sibling pages.

A mixed change runs the union. Compose-core builds the image, smokes it, runs
the few tests that need the image (`test_compose.IMAGE_TESTS`) and then its
host-side container tests
([#2790](https://github.com/epiphany40223/parishkit/issues/2790); see
[Compose validation](../development/stewardship-compose.md#validation)), so
besides the image inputs above, `compose` also runs for whatever compose-core
can observe ([#2800](https://github.com/epiphany40223/parishkit/issues/2800)):

- any path the development `tests` service bind-mounts into the image (what
  `IMAGE_TESTS` read, file by file, read from
  `deploy/stewardship/compose.development.yaml`);
- any checkout file the compose-core job's commands in `ci.yml` name (its
  host-side test files, the CI helpers it runs, the Compose files);
- the test modules those host-side tests import, and the sibling files and
  checkout paths they name in string constants, whole or in pieces
  (`ROOT / "tools" / "x"`), such as a probe script they run or an operator
  tool they call;
- any deleted path but documentation (a test may still name it).

Other test, tool, script and documentation changes skip `compose`. If the
classifier cannot read the Compose file, the workflow or a host-side test,
compose-core runs. A path a test assembles any other way (a variable piece,
an f-string) is not seen; a full run before each release covers that gap.
Files a database test reads from the checkout (the `DATABASE_INPUTS`
patterns: everything under `tools/stewardship-ops/` and the guides
[mail send report](stewardship-mail-send-report.md) and
[list the answers a restore loses](stewardship-answers-after-backup.md)) also
run `postgresql`.

"Reach" is the static import closure of the browser tests, the conftests
pytest loads for them, and Django's implicit entry points: settings, template
tag libraries and each app's `apps`, `models` and `admin` modules. Dotted
`parishkit.…` strings (settings entries, `include()` targets) count as
imports. The closure is computed from the checkout, so it cannot drift. It
covers most application modules, because the browser tests import forms,
views and helpers directly. A parse failure or a deleted module runs the
engines.

Test code also imports other test code by bare names, because pytest's
default "prepend" import mode puts `tests/` on `sys.path` (every test module
and conftest under it has `tests/` as its first directory without an
`__init__.py`): `from test_parishsoft_source import initialized` loads
`tests/test_parishsoft_source.py`, and `import shared_ui.toggletip` loads
`tests/shared_ui/toggletip.py`. Every closure here (browser reach, the
compose-core host tests' modules, the database tests' closure below) and the
selector's import graph resolve those names the way pytest does
(`quality_paths.pytest_path`, [#2981](https://github.com/epiphany40223/parishkit/issues/2981));
`test_quality_paths.py` pins the pytest settings that assumption rests on (no
`pythonpath`, `python_files`, import mode or namespace package setting, no
`tests/__init__.py`).
A top-level `tests/test_*.py` module runs `postgresql` when the database
tests' closure holds it: the static import closure of the database tree and
the conftests pytest loads above it (`DATABASE_ROOTS`), through `tests.…`,
relative and bare imports (`database_modules`). Database tests import
`tests/test_parishsoft_source.py` (and through it `tests/test_parishsoft.py`)
that way. The shared source sample builders import only the ParishSoft
samples, `tests/parishsoft_samples.py`, because shared test code never
imports a test module: an edit to a test module would otherwise run every
test that uses the builder (`tests/stewardship/test_helper_imports.py`
guards this, [#3068](https://github.com/epiphany40223/parishkit/issues/3068)).
A top-level test module runs `browser` when browser reach holds it, as above.
Test code can also load a module with no import
statement (`importlib.import_module`, `__import__`, `pytest.importorskip`, a
`pytest_plugins` string, a `spec_from_file_location` path), so as a backstop
a top-level test module a closure file names in a quoted module name, or in
a quoted `.py` path when the file calls a path loader, counts as held, and
its own imports are followed. (A path alone does not count: the top-level
conftest lists modules by path to steer collection.) A
deleted top-level test module always runs `postgresql` (and `browser`): an
import that still names it, such as `tests.test_gone` inside a function,
need not leave a name the checks below can catch. If a module in the
database closure imports a name that is in no import path entry, not in the
standard library and not installed (such as a deleted test module), or a
module cannot be parsed, the closure is unknown, the module and name are
logged, and every top-level test module runs `postgresql`. A name shaped
like a test module (`test_*`, `*_test`, `conftest`) never counts as a
library's. So the classifier must run where the database tests'
dependencies are installed, as `decide` does; elsewhere it errs toward
running.

An empty or failed diff, a git query past its one-minute limit (logged), a
pull request checkout that is not GitHub's two-parent test merge, and every
default dispatch run all groups (a push to `main` runs none of them; see
[release trains](#release-trains)). A false positive only costs
runner time; a false negative could merge an untested change, so new rules
must err toward running. `tests/stewardship/test_quality_paths.py` pins the
rules, the set of tracked top-level entries (a new one fails until its rules
are decided), and the database and browser tests and shared helpers that
read files outside `src/` and `tests/`.

Several non-database tests read documentation, workflows and deployment files,
and shards one to three normally run that complete non-database suite, as nine
parts beside their database tests. When the `postgresql` group is skipped,
two jobs run it instead, all of a job's parts at once, each part with its own
logged deadline (`quality_ci baseline --index`, `quality_ci.ALONE_TIMEOUT`):
`stewardship-baseline` runs parts 1, 3, 5, 7 and 9 and `validate` parts 2, 4, 6
and 8 (`quality_ci.alone_parts`). `validate` takes the smaller share because it
also runs the contracts. The suite cannot use
`--require-no-skips`: on the host, the browser, container and other
environment-gated tests skip by design.

`validate` starts its three beside its fast contracts, in the same step ("Fast
contracts beside the non-database suite or its split"), not after them
([#3334](https://github.com/epiphany40223/parishkit/issues/3334)). The
contracts are among the suite's own files, but still run on their own too, for
their `--require-no-skips` check and so that they fail early: the parts run at
a lower priority (`nice`) and are stopped when the contracts fail, which fails
`validate` and stops a pull request's run. The contracts' output lines start
`[contracts]`, a part's `[baseline N/9]`. A release pull request's change
alone skips the whole step, and `stewardship-baseline` (`baseline`, below), and
runs only the tests that read its files.

`validate` once ran all the parts, then six: with the contracts, seven
processes on four CPUs
([#3573](https://github.com/epiphany40223/parishkit/issues/3573)). In four
pull request runs of 2026-12-20, the tests' own time was:

| Run | Slowest of parts 1, 3, 5 | Slowest of parts 2, 4, 6 | Contracts |
| --- | --- | --- | --- |
| first | 969 s | 871 s | 742 s |
| second | 1,152 s | 1,022 s | 812 s |
| third | 1,482 s | 1,334 s | 1,108 s |
| fourth | 1,505 s | 1,271 s | 1,116 s |

With its start-up, the slowest part took 1,509 s, 97% of its 1,560 s limit,
and `validate` up to 29 minutes. On the carriers of four full runs of
2026-12-18 and 19, also three parts beside one other process but with
coverage, the parts took 501 to 1,329 s.

Three parts a job were projected at about half of the limit:
`validate` then has four busy processes on four CPUs and `stewardship-baseline`
three, where `validate` had seven, so the slowest parts above, scaled by 4/7,
come to about 550 to 860 s. In a pull request run of 2026-12-24 they took 281
to 664 s. Since [#3856](https://github.com/epiphany40223/parishkit/issues/3856)
the suite has nine parts, each about two thirds as long, so each job does the
same work as before in more, shorter processes. The second job costs a second
setup and split, about 5 to 8 more runner minutes for each such run, and holds
one more runner for about a quarter of an hour. Both jobs split the suite
themselves, as the carriers do.
The `stewardship-postgresql` gate requires `stewardship-baseline` to pass in
exactly these runs and to be skipped in every other, and compares the two
splits and the nine receipts: every part must have completed its whole share,
in one of the two jobs, once.

If a part nears its limit again, add a job (`quality_ci.ALONE_JOBS`) and name
it in the gate's check of the halves ("Require every part of the non-database
suite once"). More parts (`BASELINE_PARTS`) alone would put more processes on
each of the two jobs.

### Two operational scenarios on pull requests

Decided by the Administrator on December 28, 2026
([#4127](https://github.com/epiphany40223/parishkit/issues/4127)). The eight
start-up scenarios of `stewardship-operational` cost about 18 runner minutes
for each pull request that ran them, and in three weeks found no fault that
came from application code. A pull request that changes only the paths in this
list (`quality_paths.FEWER_SCENARIOS`) therefore runs two of them:

- page templates (`.html`) and static files (`.css`, `.js`, `.svg`) under
  `src/`;
- help topics;
- documentation, as [above](#path-based-job-skipping);
- test Python (`tests/`), except what the scenarios load.

The job then takes about 8 minutes instead of 18, an estimate from job logs
until CI measures it. By the same list, about 53 of the 344 pull requests
merged from December 17 to 28, 2026 that ran the job would have qualified, so
the average saving is about 1.5 minutes.

Everything else runs all eight, so a new kind of file does until someone adds
it to the list: all Python outside `tests/`, the image and its inputs,
settings, schema, migrations, scripts, workflows, tools and test data. So do a
deleted test file, a deleted page or document that a scenario file names, an
empty or unreadable list of changes, and every run that is not a pull
request's, an `affected` dispatch included. When none of the changed paths
needs the group (pages, help or documents without a test), the job is still
skipped whole, as before.

What the scenarios load is computed from the checkout
(`quality_paths.scenario_files`): the import closure of
`test_operational_compose.py` and its conftests, imports inside functions
included, with the scripts those files read by name. A new helper joins the
set by being used. `test_quality_paths.py` compares the set with what pytest
really loads.

The two scenarios are `complete-True`, the one that covers the most: it
completes the setup wizard in the Production topology and rehearses backup and
restore, and `configured-False`, a configured development site. They run side
by side, each in a lane of its own. `decide`'s log says `operational_scenarios=two` or `all`
and `operational_reason=`; the job's own log says which scenarios it ran, and
why.

The accepted risk: a start-up fault that shows only in one of the other six
is found in the next full run, not in the pull request. Every full run of
Stewardship has all eight, so no release ships without them. The job runs two
only in a pull request's run, whatever `decide` said, and the
`stewardship-compose` gate fails any other run that did not run all eight,
which refuses it as
[release evidence](#release-evidence).

### Compose-core's two long steps on pull requests

Decided by the Administrator on December 29, 2026
([#4271](https://github.com/epiphany40223/parishkit/issues/4271)). When
`decide` says `operational_scenarios=two`, `stewardship-compose-core` also
leaves out its two long steps: "Run one whole update with the real updater"
(about 150 seconds) and "Validate operational runtime and provisioning" (about
550 seconds). The image is still built, started and smoke-tested. In the 7.4
days before the decision, 25 runs changed only paths on the list and ran the
job, so this should save about 280 runner minutes a week, an estimate from job
logs. In the same days the two steps failed four times, always for a change
outside the list.

A test file or document that these steps load is no such path, though it is on
the list: a change to it runs everything, the eight scenarios included.
`quality_paths.long_step_files` computes them from the checkout, as above for
the scenarios. It finds the steps by the decision in their `if`.

A missing or unknown decision runs both steps, and so does every run that is
not a pull request's. The job reports how the two steps really ended, and the
`stewardship-compose` gate accepts a job without them only when both were
skipped in a ready pull request whose decision is `two`. Any other run without
them fails, so it is never [release evidence](#release-evidence).

The accepted risk is as above: a fault that only these steps show, in a change
of pages, help, documents or other tests, is found in the next full run.

### Deciding first

Every heavy job once waited for all of `validate`, a median of 9.8 minutes,
though what it needs from it, the decision of what to run, is ready after 1.2
([#3334](https://github.com/epiphany40223/parishkit/issues/3334); 48 green
pull request runs of 2026-12-15 and 16). So the decision is a job of its own:

| Job | Needs | Does |
| --- | --- | --- |
| `decide` | nothing | classifies the changed paths, plans both products' browser jobs, selects the database tests and keeps the selection's artifacts |
| heavy jobs and `help-check` | `decide` | as its outputs say |
| `validate` | `decide` | lint, contracts and, when the shards skip, half of the non-database suite |
| `stewardship-baseline` | `decide` | when the shards skip, its other half |
| `stop-heavy-jobs` | `decide`, `validate` | in a pull request whose `validate` did not pass, cancels the run |
| aggregate gates | `decide`, `validate` and their own jobs | fail unless all of them passed or were skipped on purpose |

- **Keep `decide` short.** Whatever is added to it delays every job. It runs
  no test and no lint.
- **A heavy job's success says nothing of `validate`'s.** Every gate therefore
  checks both `decide` and `validate` first, and refuses a decision that is
  neither `true` nor `false`, even when every job ran and passed.
- **`validate` is still the required check; `decide` is not one.** When
  `decide` fails, no heavy job starts, every gate fails, and so does
  `validate`, in its first step: skipped, it would count as passed. A new run
  of a head that is already green shows the earlier run's checks, and may be
  mergeable on them, until `decide` ends and `validate` is queued.
- **One decision.** `validate` reads `decide`'s outputs instead of classifying
  again. Two decisions could differ, and each could leave the non-database
  suite to the other.
- **A failed `validate` stops a pull request's run.** It failed in 6 of 185
  pull request runs of 2026-12-13 to 17, after 8 to 13 minutes. The heavy jobs
  take about 320 runner minutes in all and have used about half of them by
  then. The cancel is the ordinary one, so the gates (`always()` jobs) still
  run and fail, naming `validate`; `validate` has ended, so it stays failed. A
  pull request from a fork has a read-only token: its jobs go on, and its
  gates fail just the same. A dispatched run is never stopped, because it may
  be release evidence. To retry a stopped run, use "Re-run failed jobs", which
  includes the cancelled ones; re-running `validate` alone leaves them
  cancelled, and the gates fail again.
- **Runners.** `validate` is now queued with the heavy jobs, where it was
  alone. It is listed first, but GitHub promises no order: with the 20
  runners busy it can wait for one like any other job. So can
  `stewardship-baseline`, in a run without the database group, and the
  `stewardship-postgresql` gate then waits for it.
- **The carriers make the baseline split themselves**, because `validate`'s
  comes too late; see [PostgreSQL partition
  packing](#postgresql-partition-packing). Whenever the shards ran, the
  `stewardship-postgresql` gate requires every carrier's split to be there and
  all of them to be the same: each carrier runs only its own parts, so splits
  that differ could leave a test file in none, with every shard green. Only
  `combine` would notice, and a narrowed run skips it.

`tests/stewardship/test_ci_events.py` follows a whole run for each kind of
event: it judges every job's `if` and runs every gate's script.

### Products: Stewardship and Sync

`decide` runs the classifier through `tools/ci/affected.py` (#2207), which
wraps `quality_paths` for the two server products. Each path is
`stewardship`, `sync`, `statements` (the desktop app, #3413), `shared`
(`src/parishkit` outside the product packages, and the top-level
`tests/*.py`) or `infrastructure` (everything else). Stewardship's groups come
from `quality_paths` over every path except Sync's own (`src/parishkit/sync/`,
`tests/sync/`, `deploy/sync/`, `requirements/sync.txt` and
`requirements/sync-build.*`), Sync's documentation (`docs/specs/sync/`,
`docs/plans/sync/` and `docs/guides/sync-*`, #2860), so a change with
none of them gets exactly the groups described above. The shared host
modules' tests (`tests/hosttools/`, #3521) are not left out: both runs
collect them (#3526). No database or browser test loads the host tooling
(the shared host modules, Stewardship's host package and their tests,
which `test_quality_paths.py` checks), so a change to it runs `validate`'s
non-database suite and, for its source, compose-core, which builds the
image from `src/`. The one test Stewardship's run collects that reads
Sync's documentation, `tests/test_prototypes.py`, Sync's run collects too.
Sync's documentation is still infrastructure to release evidence, which
reads `product_of` and `affects`. Six more outputs decide the rest:

- `stewardship` is false only for a change to Sync's or Statements' own
  paths, Sync's documentation, or Statements' release files (its version
  file and changelog, with the manifest or not), alone, which then skips
  `validate`'s fast contracts, the complete non-database suite (with
  `stewardship-baseline`) and the migration drift check as well as every
  heavy group and the pull request
  [help check](../specs/stewardship/ui/spec.md#keeping-help-accurate)
  (`help-check`, a small job that nothing needs).
- `statements` runs one `validate` step, the shared tests that read
  Statements' files (the import boundary, the scan for direct program
  starts, the workflows' container-test variable and the release files'
  test), for a change to Statements' own paths or release files when
  `stewardship` is false. Otherwise the suite runs them, or, for a
  release beside another product's, "Tests that read the release files"
  runs the release files' test. Statements' code beside its release files
  runs the Stewardship steps too, which only costs, since Release Please
  alone edits those files. Statements' own tests and builds run in its
  workflow, `statements.yml`, for its paths alone.
- `sync` runs Sync's test jobs, `sync-tests`, `sync-process` and
  `sync-podman`, for Sync's paths, infrastructure, shared non-Python files,
  and shared Python inside the static import closure of Sync's test run.
  Stewardship's own paths skip it, the root `.dockerignore` among them
  ([#3334](https://github.com/epiphany40223/parishkit/issues/3334)): it is
  the Stewardship image's policy, which every migration edits to list its
  frozen SQL file, and Sync's image has its own ignore file. Documentation no
  Sync test reads skips it too (#2665): Markdown and YAML under `docs/`, and
  the root `README.md`, `CLAUDE.md` and `AGENTS.md`. The docs Sync's run does read still run its
  tests: the UI prototypes under `docs/specs/sync/ui/prototypes/` and the UI
  conventions spec (`SYNC_READS_DOCS` in `tools/ci/affected.py`;
  `tests/sync/test_ci_scope.py`, which `sync-tests` runs, fails when a
  module Sync's run loads names any other `docs/` path). Any other file
  under `docs/` runs Sync's tests too.
- `sync_browser` runs Sync's browser shards, `sync-browser-engine` and
  `sync-browser`, only for what Sync's UI or its browser tests can see
  (#2665): Python in the import closure of the browser jobs (from the Sync
  package but its host tooling, `tests/sync/browser` and the conftests
  above it), and any other path `sync` runs for except documentation, the
  non-Python files of Sync's host tooling (`src/parishkit/sync/host/`,
  the shared `src/parishkit/hosttools/` its tools are built from, and
  their tests in `tests/sync/host/` and `tests/hosttools/`) and the
  image's own inputs. So templates, static
  files, settings, views, URLs, middleware, `src/parishkit/ui/`,
  requirements, `pyproject.toml` and workflows run them, while host
  tooling, docs and Sync tests the browser jobs never load do not. Host
  Python goes through the closure like any other: should anything the
  browser jobs load ever import it, its changes run them again. On a pull
  request they test Chromium alone
  ([below](#syncs-browser-engines-on-pull-requests)).
- `sync_image` runs Sync's image job, `sync-image`, whenever
  `sync_browser` is true, for the image's own inputs (`deploy/sync/`,
  `requirements/sync.txt`, `requirements/sync-build.*` and the built-image
  tests in `tests/sync/image/`, which only `sync-image` runs), and for any
  other path Sync's image ships, as its ignore file
  `deploy/sync/Dockerfile.dockerignore` admits it: shared Python outside
  Sync's closure changes the image but not Sync's tests (#2209), and
  `README.md` is the package's long description. Sync's host package
  (`src/parishkit/sync/host/`) and the shared one
  (`src/parishkit/hosttools/`, #3521) run it too: the image's build stage
  runs Sync's `tools.py`, which has the shared `build.py` pack `runtime.py`
  and the modules of both into the host command's zipapp, and the image
  ships that zipapp (#2225 task 6.1); `tests/sync/test_ci_scope.py` ties
  the files the zipapp packs to this rule. #2665 narrows #2209's "anything
  the image ships" in one place: the host tooling's tests
  (`tests/sync/host/`, `tests/hosttools/`) are not in the image, so a
  change to them alone skips the image job. The nightly full
  run on `main` still builds and smoke-tests the image
  (`security-scan.yml` scans it). Stewardship's own paths skip it too.
- `baseline` is `stewardship`, but false for a
  [release pull request](../specs/intro/spec.md#versioning-and-releases)'s
  change alone ([#3334](https://github.com/epiphany40223/parishkit/issues/3334)):
  nothing but the version files, the manifest and the changelogs
  (`release_only` in `tools/ci/affected.py`). Such a change sets version
  numbers and adds changelog text. It runs no Stewardship group, not even
  `compose-core`, which `quality_paths` would run for the version file under
  `src/` but which reads no version, and `stewardship-baseline` is skipped.
  `validate` runs, instead of its fast contracts and its half of the
  non-database suite, "Tests that read the release files":
  `tests/test_release_please.py`, which reads the files themselves, and the
  tests that import a version and compare it with what the code prints,
  records or links. `tests/test_ci_affected.py` finds those tests by what
  they import and name, through the helpers and `conftest.py` files that
  read one, and fails until a new one is listed; a test that reads the
  version only through an application module must be listed by hand. The
  same files beside any other change are decided as before. A
  `jobs=affected` dispatch of a release pull request's branch is classified
  the same way and trimmed too; release evidence refuses such a run in any
  case, since only a `jobs=all` dispatch counts.

These narrowings live in `decide_paths` alone: the path kinds and
`affects()`, which release evidence reads, are unchanged.

`sync-tests` is a job of its own, beside `validate`, because every gate of
Stewardship's needs `validate`: a failing Sync test inside it would fail them
all. It runs its tests in two lanes at once, the host tools' and all
others (#4553). So a Sync-only change runs `decide`, then `validate`'s lint beside
Sync's jobs, then their aggregate, `sync`, and no Stewardship job but the
gates. `sync-browser-engine` (#2458, #2490) runs
Sync's Playwright and axe tests, `tests/sync/browser`, once per engine
(WebKit in five shards, Firefox in six, Chromium in four; each is its own
job and pytest process, and WebKit's start first) in Stewardship's pinned
Playwright image, with the same Python pins
(`requirements/browser.txt`, which is therefore infrastructure
to the classifier) and an equal `axe-core` pin in Sync's own
`package.json` (`tests/test_browser_pins.py`, which both products' runs
collect). It is a separate job so that `sync-tests` needs no browser.
`PARISHKIT_SYNC_BROWSER_SHARD=I/N` picks a job's shard (#2531): a hash of
each test's id decides, the other shards' tests are deselected rather than
skipped, and a shard with no test, or a value that is not `I/N`, fails
(`tests/sync/browser/shards.py`). Unset, as in a local run, it is the whole
suite. A pull request starts its shards all at once; any other run at most
three at a time (`max-parallel`), since it shares the runner pool with
Stewardship's jobs. The tests have a time limit of their own, below the
job's, so a hung shard says so (the limit and the time spent), and its log
names the test that was running. A failed shard keeps its JUnit results as
an artifact: they cover the tests that ended, not the one that hung, and a
shard that had to be killed leaves none.
`sync-browser` gives the shards one check name, as `stewardship-browser`
does for Stewardship's: it passes only when `decide`, `validate` and every
planned shard passed. Unlike `stewardship-browser` it has no "skipped on
purpose" pass:
when no Sync path changed it is skipped too, because Sync evidence reads
its success, in a dispatched full run, as "every engine ran"; `sync` judges
that skip.
`tests/sync/browser` is collected only
when `PARISHKIT_RUN_SYNC_BROWSER_TESTS=1`, which only `sync-browser-engine`
sets, so `sync-tests` never sees those tests; in the engine jobs, as in
`sync-tests`, `--require-no-skips` fails a skip and an empty selection.

#### Sync's browser engines on pull requests

A pull request's run tests Sync's UI in Chromium alone, in its four shards
(the Administrator, 2026-12-16,
[#3334](https://github.com/epiphany40223/parishkit/issues/3334)), as
Stewardship's has since #2788
([Chromium-only pull requests](stewardship-browser-ci.md#chromium-only-pull-requests-2788)).
Every dispatch, so the [nightly run](#nightly-evidence) on `main` and the
full runs Sync's releases require, tests every engine, all fifteen shards. An
engine-specific break (WebKit's Tab order, Firefox's SVG geometry, date
inputs) therefore shows within a day rather than on the pull request.

The same label asks for the rest: `ci: all-engines` means every engine for
every browser job the pull request runs, of either product, so a shared UI
change needs one label. Add it and push; a run reads it when it starts, and
it never makes a browser job run that the changed paths do not call for.

`decide` plans the jobs with `tools/ci/sync_browser.py`, which writes
`sync_browser_jobs` (the matrix of `sync-browser-engine`) and
`sync_browser_engines`. The second step of `sync-browser` fails any run but a
pull request's whose plan lacks an engine, and any run whose plan is empty,
so a dispatch's success always means every engine passed, and release
evidence counts dispatched full runs only.

#### Why skipping the other product is safe

The import-boundary test (`tests/test_import_boundary.py`) is what makes
skipping one product for the other's paths safe: neither product imports the
other, and shared code imports neither. Because Sync's run collects it, it
also holds the repo-wide source rules Sync must obey (no `oauth2client`, no
ParishSoft write entry points in Sync's trees). Stewardship-only inventories
that scan the source tree skip Sync's trees through
`tests/stewardship/source_scope.py`. Some Stewardship-only tests still read
Sync's trees on purpose. None of them can be broken by a Sync change that
Sync's own run passes
([#2208](https://github.com/epiphany40223/parishkit/issues/2208)), which
matters because a Sync-only change no longer runs Stewardship's tests. Keep
it that way when adding one:

- `test_publication_worker.py`'s scan for ParishSoft write entry points is
  repeated for Sync's trees by the import-boundary test, with a stricter
  match, and a test keeps the two name lists in step.
- `test_quality_paths.py`'s browser-closure test cannot see Sync's tree at
  all: `quality_paths.BROWSER_EXCLUDED` keeps Sync's files from starting
  the closure (an L3 finding of #2443's review), and Stewardship may not
  import them.
- `test_compose.py`'s image-source test and `test_release_evidence.py`'s
  tracked-path tests read Sync's paths only to check that they stay out of
  the Stewardship image and are exactly what a Stewardship release may
  ignore. The `src/parishkit/sync/**` ignore rules and the exact Sync roots
  cover any new Sync file.

Each product's tests run in their own pytest process under their own Django
settings, which `tests/conftest.py` enforces. Plain `python -m pytest` uses
Stewardship's settings and collects everything except `tests/sync`, as before.
Sync's run collects `tests/sync` and the shared tests it names:

```sh
python -m pytest tests --ds parishkit.sync.settings.test
```

The run follows whichever settings pytest-django chooses, so an exported
`DJANGO_SETTINGS_MODULE=parishkit.sync…` also narrows a plain
`python -m pytest` to Sync's tests. CI always passes `--ds`.

To check a decision by hand, `python tools/ci/affected.py --paths PATH...`
prints each path's kind and every output. `tests/test_ci_affected.py` replays
every case `test_quality_paths.py` pins through the wrapper, with and without
Sync paths added.

### Dispatched runs

`gh workflow run ci.yml --ref BRANCH` runs every job: the `jobs` input
defaults to `all`, which is what release and merge evidence needs. Add
`-f jobs=affected` to apply the path rules to the branch's changes since its
merge base with `main`. Because the delivery cycle keeps PRs in draft and
merges on a dispatched run, this is where path selection saves most of its
runner time. If fetching `main` fails, the classifier finds no merge base and
runs everything.

A `product` input (`all`, the default, which runs every product, or
`stewardship` or `sync`, which run only that product's jobs, #2208) exists
for on-demand evidence on `main`:
`gh workflow run ci.yml --ref main -f jobs=all -f product=sync` is a
Sync-only full run, which Sync's release accepts. To narrow a branch's run, use `jobs=affected`, which skips only what its
changed paths cannot affect. A `stewardship` dispatch of a branch is
allowed: it runs every Stewardship job and is a full Stewardship run (its
`CI (stewardship: all)` title is Stewardship evidence), and it only skips
`sync-tests`. A `sync` dispatch runs
`validate`'s installation and lint and then `sync-tests` (which includes
the import-boundary test), and the Stewardship gates accept their jobs'
skip as intentional, saying the run is no Stewardship evidence. It does so
on `main` only: a Sync-only dispatch skips every Stewardship job whatever
the branch changes, so on any other ref `decide` refuses it at once, and
the gates would refuse the skip too, so no branch can show green
Stewardship checks without running them. A dispatched run is named `CI (jobs: all)` or
`CI (jobs: affected)` for every product, and `CI (stewardship: all)` or
`CI (sync: all)` (with `affected` likewise) for one. An
`affected` dispatch of a commit that is already on `main` when the run starts
has an empty diff and runs everything, but a run made before the commit
reached `main` may have skipped groups. `release.yml` and `release.sh`
therefore accept only a full run as release evidence: `CI (jobs: all)` or
`CI (stewardship: all)` for Stewardship, and `CI (jobs: all)` or
`CI (sync: all)` for Sync.

### Chosen test files

To run a few database or browser test files of a branch before it has a pull
request ([#4408](https://github.com/epiphany40223/parishkit/issues/4408)), push
the branch and start the `Stewardship chosen tests` workflow:

```sh
gh workflow run stewardship-chosen-tests.yml --ref BRANCH \
  -f database="tests/stewardship/database/test_A.py tests/stewardship/database/test_B.py" \
  -f browser="tests/stewardship/browser/test_C.py"
```

Give either list or both; each gets one runner and 20 minutes for its tests.
Browser tests run in Chromium unless you add `-f engine=all`; a test that names
no engine is then only counted as "deselected". The branch must
hold the workflow's file, so rebase an older one on `main` first. A newer run of
the same branch cancels the one before it. The repository is public, and so is
a branch once it is pushed.

Such a run is **never evidence** for a merge or a release, whatever its result:
it says nothing of the tests that were not named, and it tests the branch as
pushed, while a pull request's run tests it merged with `main`. The pull
request's own run stays required.

### Database test selection

When an `affected` dispatch runs the `postgresql` group, it also narrows the
group to the tests that can observe the change
([#858](https://github.com/epiphany40223/parishkit/issues/858)). Almost all
database tests exercise application behavior, so a schema-only rule would
skip too little, and every test imports enough of the package that a static
import closure selects almost nothing out. The selection uses measured
coverage instead (`parishkit.stewardship.quality_select`):

- Every run that measures coverage records per-test contexts
  (`--cov-context=test`). The PostgreSQL gate turns them into a map from each
  `src/` file to the database tests that execute it and keeps it as the
  `stewardship-test-map` artifact.
- The `decide` job's "Select database tests" step takes the map from the
  newest successful full Stewardship run (`CI (jobs: all)` or
  `CI (stewardship: all)`) of `main`, a `train/*` branch or a release tag,
  fetches that run's commit and diffs it against the dispatched head. The
  diff starts at the map's commit, not the merge base, so changes `main` made
  after the map are selected too.
- The run keeps the tests whose recorded files changed, every test in a
  changed database test file or in any database test file that imports one
  (directly or through helper modules anywhere under `tests/stewardship`,
  from a static parse of the imports, bare names included; see
  [Path-based job skipping](#path-based-job-skipping)),
  and every test the map does not know (new tests). The shard jobs partition
  only that set and print how many tests the selection ran and skipped, in
  the log and the job summary.
- Tests marked `sql_rules` only assert that the database refuses something:
  a trigger, guard or grant. The marker documents which tests are pure
  database-rule checks; it rarely skips anything. Such a test still runs
  whenever the map or a changed file selects it, and the marker only keeps
  out a `sql_rules` test the map does not know that sits outside every
  changed file, unless the change touches the grants registry or
  provisioning (`src/*grants*.py`, `src/*provisioning*.py`). Schema and
  migration changes already run the whole group.
- A test that restores a
  [prepared database snapshot](stewardship-database-tests.md#prepared-database-snapshots)
  never runs the setup code that built it, so coverage credits that code
  only to the test that built the snapshot
  ([#2742](https://github.com/epiphany40223/parishkit/issues/2742)). Each
  partition therefore records every successful snapshot freeze and restore
  (a fallback build records nothing), with the
  key and the test phase's coverage context, in `snapshot-use.jsonl` beside
  its `tests.json`. The shard runner creates that file before the run, so
  it exists even when empty, and records its digest in the partition
  receipt. A baseline part never records: a snapshot requested there stops
  the run. When the gate builds the map, every file the building phase
  executed is also credited to each test that used that snapshot, in any
  partition, and so is every file the builder's earlier phases executed
  (setup for a build in the test body; setup and the body for a build in
  teardown), because the snapshot holds their database state too. Later
  phases do not count at first, so the body of a test that built in setup
  stays its own. Chains are then followed by test, in any phase: once a
  test's use of one snapshot is credited, so is every snapshot that test
  built, for example in its body on top of a restore in setup. Any record
  the map cannot trust (missing or not matching its receipt, malformed, a
  test outside the collection, a key restored but never built, a building
  phase with no coverage at all) leaves the map out, so the next `affected`
  runs run the whole group.
- Coverage cannot see Django templates, so a measured partition also records
  which templates each test phase renders
  ([#2844](https://github.com/epiphany40223/parishkit/issues/2844), step 1
  of its template render map; only the shadow-measured
  [template-aware decisions](#template-aware-shadow-decisions) use it). Under
  pytest-django every render already sends Django's `template_rendered`
  signal: the page, each parent it extends, each template it includes (a
  variable include only when it is rendered), inclusion tags and
  `render_to_string`. The database conftest's session fixture
  (`tests/stewardship/database/template_use.py`) connects to it and appends
  one line to `template-use.jsonl`, beside `snapshot-use.jsonl`, the first
  time each coverage context renders each `parishkit` template file. It
  writes a `started` line first, or a single `broken` line instead when
  Django's instrumented render is not in place. It also writes `broken`, and
  stops recording, when a line cannot be written (never failing the test
  that rendered) or when the session ends with the instrumented render or
  its receiver lost. If even that `broken` line cannot be written, the
  session's teardown errors, so the shard fails rather than leave a partial
  record that looks sound. The shard runner creates the file only for
  measured runs (an unmeasured or selected run records nothing) and records
  its digest in the receipt. `tests/stewardship/test_template_use.py` pins
  the Django behaviour, so an upgrade that changes it fails there. The gate
  adds an optional `templates` object to the map, with no map schema change:
  its own `version` (so a later reader can reject an older shape
  deliberately), `known` (every tracked `src/*/templates/*` file), `files`
  (each rendered template's tests, with snapshot users credited as for
  coverage), `unattributed` (templates rendered outside every test phase)
  and `edges` (the templates each one names in a literal `{% extends %}` or
  `{% include %}` outside template comments and `{% verbatim %}` blocks).
  Any doubt leaves out only that object, never the coverage map: a record
  that is missing, not attested, malformed, `broken` or never started, a
  rendered template git does not track, a failed listing, or no test
  rendering `admin-page.html`. `load_map` drops a malformed `templates`
  object, or one of another `version`, the same way. A template rendered in
  a subprocess is not recorded, and rendered output reused across tests is
  credited only to the test that rendered it, as for coverage.

The whole group runs, unselected, whenever the selection cannot be trusted:
no usable map (none found, an expired artifact, an unfetchable commit, a
different schema), an empty or failed diff, any path the
path rules always run everything for (schema, migrations, settings, CI
tooling and workflows, the top-level conftests), the shared database
builders and conftests, templates and other non-Python inputs coverage
cannot see, and any Python file the map has no record of (including test
helpers outside `src/`, and top-level test modules the database tests' closure
holds or, when it is unknown, all of them; one outside it is skipped, as the
group decision skips it), any test module whose importers cannot be traced
(including every one when the database tests' closure is unknown), and any
mapped Python file whose change coverage cannot credit to every test
that depends on it. Coverage records code that runs once per process only
under the first test that triggers it, or under no test at all during
import, so an AST comparison of the map's version with the checkout's runs
the whole group for a change outside function bodies (module and class
statements, decorators, signatures and defaults), to a function decorated
with `cache`, `lru_cache` or `cached_property`, to a `ready()` method, to
a function that module or class code of the same file calls at import,
directly, through the file's other functions or as a decorator factory (for
example `admin_cli.py`'s `COMMANDS = COMMANDS + _read_specs() + ...`), or
to a method of a class that code builds or otherwise runs, and to a
function such a method calls
([#3023](https://github.com/epiphany40223/parishkit/issues/3023)). That
last check uses an import-time analysis
(`quality_select.module_summary`): a class built at
import (`THROTTLE = Throttle()`, `read_guards.py`'s `DEFAULT_LIMITS =
ReadLimits()`, whose `__post_init__` runs), formatted (`format(Money(),
"")`) or named by other import-time code reaches every method it has and
its local bases' methods, so a change to any of them, or to a function
they call, runs the whole group. It errs toward more tests: a class named
only as a base or an annotation counts as run. Other files' import-time
code counts too
([#3031](https://github.com/epiphany40223/parishkit/issues/3031)): the
check scans the checkout (`CheckoutScan.run_at_import`) for a `src` or
test-tree file whose
module-level code, class bodies, function default values, what
annotations run (`def f(a: G[int])` runs `G.__class_getitem__`) or simple
values' calls (a `sorted` key) can run a class of the changed file
owning a changed method or calling a changed function, or a function or
class of the changed file reading that class (a factory). An instance
built there (`content_forms.py`'s class body
building `field_rules.py`'s `RuleField`, `parishsoft_source.py`'s
module-level `RetryPolicy(...)`), a subclass, or a call there of a
function that builds one runs the whole group, followed through aliases,
re-exports, star imports and simple assignments, and through other
files' functions and classes reading the name (so an instance a function
of another module builds, which import-time code then calls, counts). A
test-tree module is also found under every bare name pytest's import path
can give it (`from rule_helpers import make`, as
[#2981](https://github.com/epiphany40223/parishkit/issues/2981) does for
the test import graph), in imports only: a string still has to spell its
full dotted name, as a short bare name is a common word.
The same-file check also counts a class with any decorator but
`dataclass` (one may build it), a nested class an outer class's body
builds, an `Enum`'s `__init__`, `__new__` and `_generate_next_value_`
(run as the class is created, with the functions they call), a function
decorated with the file's own code (`@run_now` may call it), and every
def sharing a qualified name (a property's getter beside its setter,
`if`/`else` defs, a redefinition). Its work is capped at 120 seconds over
one diff's files (`IMPORT_BUDGET_SECONDS`), the cross-module scan
included; a spent cap, a file the scan cannot parse, or an error in it
runs the whole group, and the logged reason names the cap and the time
spent, the file followed and the one it cannot parse, or the error's
type.
Code run once per process from another file counts as well (the
[deliberate breaks](https://github.com/epiphany40223/parishkit/issues/2844)
found the gap: `system_health`'s cached `_image_migrations` runs
`upgrade_check.disk_migrations`, so coverage credited it only to the first
test of each process, and a selection missed six failing tests). With the
checkout scan (`quality_select.once_change`), a changed, added or removed
function that a cached function, an `AppConfig.ready()` method or
import-time code of any checkout file reaches through calls
(`CheckoutScan.once_map`) runs the whole group: the reach follows the
file's own functions and classes (a class reached reaches its methods and
its bases), `self.helper()` and other calls on an object the scan cannot
type to the file's own function of that name, and other modules' functions
and classes through the file's imports. Within the changed file, a
function a cached function or `ready()` calls, directly or through the
file's other functions, is caught without the scan
(`help/topics.read_topics`, which the cached `load_topics` calls). Only
calls count, and decorators, which are called: a function only passed or
stored (a URL pattern's view, a table of handlers, a `sorted` key, a
lambda's body), or called from a nested function's body, is not followed,
nor is a call on another module's object (`service.run()`) or on a call's
result. The scan costs about 10 seconds once per run and counts against
the same 120-second cap.
Every git and gh call has a one-minute limit and the whole selection a
six-minute budget, inside the step's ten minutes; a kill or a spent budget
is logged with its limit and elapsed time and runs the whole group, as does
a failure of the step itself (its output is then empty).

Known limits: a selection trusts that a test which executed none of a
changed function's lines cannot observe the change. Code an ordinary
function runs only once per process, for example a session-scoped fixture
or a hand-written memo, is credited only to the first test that ran it (or
to none); code run in a subprocess (such as the upgrade-parity test's)
carries no test context at all. The cross-module class check follows
classes only ([#3031](https://github.com/epiphany40223/parishkit/issues/3031)):
following every name import-time code reads ran the whole group for about
a third of the otherwise narrow files in 300 merged pull requests, nearly
all views a URL module wraps or functions a test decorator receives, which
import never calls. The once-per-process check above follows calls
instead, so those stay narrow. The checks follow names only, so they miss code
run at import through a use the scan cannot see: a computed `getattr`, key
or import (literal names count: `getattr(module, "Name")`, also as
`builtins.getattr`, a literal key of `vars(module)` or `module.__dict__`,
and `importlib.import_module("a.b")` under any alias, assigned to plain names
or read from straight away; a relative `import_module`, or one stored
other than under plain names, does not), `globals()`, a class named only
in a settings string Django loads (an `AppConfig` or middleware path), an
imported decorator that calls what it decorates, and an imported `Enum`
base or metaclass whose local name does not end in `Enum`, `Flag` or
`Choices` (also one imported under another name, `from enum import
EnumMeta as M`). Full runs still execute every test, so such a miss
surfaces at the next train or release run, never in release evidence.

Coverage is evaluated only for full runs and release evidence, so an
`affected` dispatch, like a pull request
([#4088](https://github.com/epiphany40223/parishkit/issues/4088)), runs its
shards without coverage and the gate skips the combined report. Selected or
unmeasured partition evidence says so in its receipt, and `quality_ci combine`
refuses it, so it can never become full-run evidence. A map that cannot be built is logged and skipped, never failing a
full run; later `affected` runs then fall back to the whole group. `tests/stewardship/test_quality_select.py` covers every selection
rule and fallback.

Sync's own paths (`SYNC_OWN`, the same set as `OWNED["sync"]` in
`tools/ci/affected.py`, which leaves them out of Stewardship's group
decision) are skipped by the selection too, so a change that touches both
products is not run in full just because of its Sync files.

#### Shadow selection on pull requests

A ready pull request whose `postgresql` group runs also computes the
selection, in shadow mode
([#2844](https://github.com/epiphany40223/parishkit/issues/2844)), without
applying it: every database test still runs, apart from the one case in
[Applied empty own-diff selection](#applied-empty-own-diff-selection). The
point is to measure how often a selection would narrow the group, by how
much, and whether it would ever have skipped a failing test, before any
pull request relies on one.

The selector computes two decisions from the same map and diff:

- the strict rules above, the ones an `affected` dispatch applies;
- the refined rules, which also narrow two kinds of change the strict rules
  run in full. A changed test helper (in the database tree or outside it,
  but not a shared builder or a conftest pytest loads for the database
  tests) or non-database test module selects only the database test files
  that import it, directly or through
  other test modules (the import graph covers every test tree but Sync's);
  one no database test imports selects nothing, since the non-database
  baseline runs its own tests anyway. A changed file outside `src/` (ops
  scripts and SQL, tools, test data) selects the database test files whose
  code names it: its file name, its directory's name, or for Python its
  module name, in an import or a string (`quality_select.names_in_code`).
  A comment, a docstring or a function's name does not count, nor, for a
  file that is not Python, does an import from another package
  ([#3854](https://github.com/epiphany40223/parishkit/issues/3854)): the
  word "fixtures" in a conftest's docstring, and another conftest's import
  from `pytest_django.fixtures`, ran the whole group for any change to a
  file in a directory of that name. A conftest that pytest loads for the
  database tests, or a shared database builder, that imports such a module
  or names such a file still runs the whole group, as does run
  configuration (`pyproject.toml`, `requirements*`, the coverage scope) and
  anything under `src/` that coverage cannot see (templates, static files).

The step logs a `CI_DATABASE_SHADOW subset: ...` or `CI_DATABASE_SHADOW
all: reason` line, which `tools/ci/pr-ready` prints, and adds it to the job
summary. A subset line gives the refined selection's known tests, test
files and estimated seconds (`quality_sharding.estimated_seconds`) against
the whole map, a rough count of the shard jobs it would need at today's
per-job load (never fewer than the three baseline carriers), the strict
decision, the selector's own time and the age of the map's commit. The
`stewardship-database-shadow` artifact (kept 14 days) holds the full report,
`database-shadow.json`, and the refined selection itself,
`database-shadow-selection.json`. A whole-group reason about one changed
path names that path before any other file, such as the test module that
names or imports it (`tools/x.sh: tests/stewardship/test_y.py is imported
by shared test code ...`); some name it later in their text, but never
after another file (`cannot trace which test modules import
tests/stewardship/test_z.py`), so a report or a replay can tell which change ran the whole
group. Doubts about the whole diff, such as a rule's spent budget or
error, name no path. Because the step runs in `decide`
before any heavy job can start, a shadow run's gh and git calls share a
two-minute budget (`SHADOW_BUDGET_SECONDS`) rather than six; a spent budget
reports `all: shadow skipped: ...`, and a failed artifact upload never fails
`decide`.

The selector also makes a second, own-diff decision from the same map,
under the same rules, but from the pull request's own changes alone (#2844
step 2). The diff from the map's commit above also counts everything merged
to `main` since the map, so one `ALWAYS_RUN` or unmapped merge forced the
whole group on every later pull request until a newer map existed: 10 of
the first 18 shadow decisions were forced that way. The own diff is the test
merge commit against its first parent, the base branch head it was merged
onto. That lists exactly the paths the pull request's merge base to head
lists, less any path `main` already changed the same way, is inside
`decide`'s two-commit checkout, and is the diff that decided the
`postgresql` group runs at all. A mapped file's change is judged against
the base parent's version, so a module-level change `main` made since the
map is not taken for the pull request's. The step logs it as a
`CI_DATABASE_SHADOW_OWN subset: ...` or `CI_DATABASE_SHADOW_OWN all: reason`
line right after the other, in the job summary too, and `pr-ready` prints
it next to the other. The report's `own` entry holds its decision, sizes,
base commit and extra seconds, and a narrowed own-diff selection is kept as
`database-shadow-own-selection.json`. It is made only on pull requests,
after the other decision, so it cannot change that decision or take its
share of the two-minute budget first, and an `affected` dispatch makes
neither its call nor its time.

The own-diff decision assumes that `main`'s changes since the map were
tested where they landed. That holds only in part. A push to `main` does
not run the suite (its only job is `main-tree-evidence`, see
[Nightly evidence](#nightly-evidence)), so each change merged since the map
was tested only by its own pull request's run, which may itself have been
narrowed. Only the nightly full run, and every release's run, test every
database test without a selection. Tests added since the map are unknown
to it and always run.

The gap is an interaction the map cannot show: a test that reaches the
pull request's changed file only through code `main` changed since the map
(a new call, or a new import), so the map does not tie that test to the
file. The diff from the map's commit selects that test, or runs everything,
because the code `main` changed is in its diff; the own diff does not. Two
narrowed pull requests can therefore break each other unseen: the first
adds a call from X to F, and its run tests what X reaches today; the
second, merged before the next map, changes F, and its run does not select
X's tests. Both merge green, and nothing but the next full run of `main`
sees the failure. The window is the map's age (median about 8 hours, p90
about 20, measured on 2026-12-12), and the 2026-12-12 staleness report
found the next map selecting 1 to 26 more tests in 6 of 35 comparable
runs, which are the tests a stale map leaves out. The Administrator
accepted this on 2026-12-12: the own-diff decision applies on ready pull
requests (see [Applied own-diff selection](#applied-own-diff-selection)),
and the nightly full run catches such a miss before any release ships it.
A failing shard still checks every shadow decision for would-be misses.

A related gap follows every run, narrowed or not: a run tested the pull
request on `main` as it was when the run started, and branches need not
be up to date, so a pull request can merge after `main` changed code its
run never tested it with (7 of 16 narrowed pull requests in
[#3209](https://github.com/epiphany40223/parishkit/issues/3209)'s
measurement). A whole-group run behind `main` is no safer in kind; a
narrowed run is where this matters most, because fewer tests ran. So when
the run's `CI_DATABASE_APPLY` line says `subset` or `carriers only`,
`pr-ready` lists the files `main` changed since the run's base (Python and
templates under `src/` and Python under `tests/stewardship/`, leaving out
`src/parishkit/sync/`) and prints a `WARNING` naming up to ten and a count
([#3211](https://github.com/epiphany40223/parishkit/issues/3211)); it does
not check whole-group runs, to avoid noise. The warning never changes the
verdict or exit status. To test them together, merge `main` in (a new run
of the pull request's own selection on current `main`), or add the
`ci: all-database` label and push or close and reopen (every database
test; the label adds nothing to a `carriers only` run); or merge anyway
when they cannot interact. The check needs merge-tree's fetch, so
`--no-merge-tree` skips it; a failed fetch, a missing base or a failing
`git diff` gives a short `not checked` note instead.

A second gap is test state one file leaves behind for another. Since
[#3159](https://github.com/epiphany40223/parishkit/issues/3159) narrowed the
path check (`path_refusals`, see
[Applied empty own-diff selection](#applied-empty-own-diff-selection)), a
changed database test module runs only itself and the database test files
that import it. A change to it that leaves process or database state
behind can break tests in other files: a fake a module captures when a
test first imports it
([#3166](https://github.com/epiphany40223/parishkit/issues/3166)), a
catalog grant ([#2831](https://github.com/epiphany40223/parishkit/issues/2831)),
a log handler or a thread. Those files are not selected, so the pull
request merges green and only the next full run shows the failure. The
Administrator accepted this gap on 2026-12-13, on these mitigations: every
transactional test's data is flushed after it; `_schema_leak_guard`
(`tests/stewardship/database/conftest.py`) fails the test that commits a
schema or grant change, and that test is the changed one, which runs; and
a pull request that changes shared patching, fixtures or grants in test
code is labelled `ci: all-database`, which runs the whole group (see
[Applied own-diff selection](#applied-own-diff-selection)). The second
review of #3159 found that none of the four cross-file leaks of the ten
weeks before it (#549, #2246, #2831 and #3166) came from a module this rule
narrows.

When the nightly full run (or any full run of `main`) fails a database
test that the pull requests merged since the last green full run did not
fail:

1. Find the culprit. The candidates are those merges whose
   `CI_DATABASE_APPLY` line says `subset` or `carriers only`;
   `tools/ci/pr-ready` prints it for each. Replay each candidate's own
   diff through `quality_select.decide_shadow` (as the reports on
   [#2844](https://github.com/epiphany40223/parishkit/issues/2844) did)
   and check whether its selection held the failing test.
2. Fix forward on `main` (a revert is a fix too), then dispatch a full run
   on the fixed head so the night's release has evidence.
3. File the selector gap as an issue, with the failing test, the culprit
   and why its selection left the test out, and close it with a rule
   change and a regression test in `tests/stewardship/test_quality_select.py`
   that fails without it. Until then, label risky pull requests in that
   area `ci: all-database`.

One more gap breaks the premise that the base parent was tested. A pull
request stacked on another pull request's branch has that branch's head as
its first parent, and no `main` or nightly run tested its unmerged changes;
so when the pull request's base branch (`GITHUB_BASE_REF`) is not `main`,
the own-diff decision is `all: base is not main` and stacked pull requests
stay out of the data. An unexpected error in the own-diff pass becomes
`all: own diff error: <type>`, so the other decision's outputs, report and
artifact are still written.

Database shards record each failed test beside their receipt
(`tests.json.failed`). When a shard fails and any shadow selection was a
subset, the shard compares its failures with each selection and logs a
`CI_DATABASE_SHADOW_MISS nodeid` line (`CI_DATABASE_SHADOW_OWN_MISS` for
the own-diff selection, `CI_DATABASE_SHADOW_TEMPLATE_MISS` and
`CI_DATABASE_SHADOW_OWN_TEMPLATE_MISS` for the
[template-aware ones](#template-aware-shadow-decisions)) for each failure the
selection would have skipped, plus a count per selection in the job summary;
a selection whose decision was `all` has no file, and its line says
`misses: decision was all`. A
template-aware selection's miss line ends in `template` when its template
rule judged changed templates, so a miss the render record may have caused
is told apart from a coverage miss. Every such would-be miss
needs an explanation (a flaky test, or a selector gap to fix with a rule
and a regression test in `test_quality_select.py`) before pull requests
apply a selection. A test the map did not know counts as selected.

Applying every selection to pull requests is one switch in `ci.yml`: set
the "Select database tests" step's `SHADOW` to `false` for the strict rules,
and add `--refine` to apply the refined ones. The shards then partition only
the selection, and, as for an `affected` dispatch, they keep no coverage
evidence and the gate builds no coverage report or map. The merge
checklist and `pr-ready` must say then that a narrowed database selection
is enough. Release evidence never changes: dispatched full runs never
select, and `quality_ci combine` refuses selected evidence.

##### Applied own-diff selection

A ready pull request runs only the database tests its own diff can affect
([#2844](https://github.com/epiphany40223/parishkit/issues/2844), the
Administrator's decision of 2026-12-12, after the deliberate breaks):
the own diff's
[template-aware decision](#template-aware-shadow-decisions)
(`quality_select.apply_decision`), in as few shard jobs as it needs. The
"Select database tests" step passes `--apply`, and the whole group runs, as
before, wherever that rule runs it (schema, migrations, settings, CI
tooling, a file the map does not know, code run once per process, and
every other doubt above), and also:

- on any event but a ready pull request: pushes and every dispatch, so
  `main`, the nightly run and every release's run stay whole;
- on a release-train (`train/*`, `pr/train-*`), landing (`pr/land-*`,
  `pr/*-land`) or integration (`pr/stewardship-integration-*`) branch;
- for a pull request labelled `ci: all-database`, read when its run
  starts (a push or reopening applies a label added later; until then
  `pr-ready` says NOT READY for a narrowed run on a labelled pull
  request);
- when the own diff has a path that no selection can speak for, empty or
  not (`quality_select.unseen_paths`): a quoted or unprintable path, an
  unknown `path_refusals` list, or any path outside `src/` that
  [`path_refusals`](#applied-empty-own-diff-selection) refuses, such as
  `tests/stewardship/fake_gmail_helper.py`, which a database test runs as
  a subprocess. A refused path under `src/` does not: most are refused
  only because a test source names their stem, and coverage and the
  template map judge them.

A selection runs in fewer partitions, packed into fewer shard jobs
(`quality_sharding.selected_count`): each ordinary partition is planned at
about 830 estimated seconds (`SELECTED_PARTITION_SECONDS`, well under
a whole run's share, which leaves a margin under the shard timeout), the
carriers take three quarters of that each, and whole jobs of three partitions take
the rest, at least one such job so that tests the map does not know still
run. The estimate counts the selection's known tests, plus one estimate
for each test function in a selected test file the map knows nothing of,
such as a new or renamed database test module
(`quality_select.unknown_seconds`). So 6 partitions run
in 4 jobs, 9 in 5, and so on up to a pull request's full 33 in 13. An empty selection
that the carriers-only rule below accepts runs in the three carriers alone.
The step writes the selection with its partition count, and the outputs
`database_selection=subset`, `database_count` and `database_skip_jobs`
(the jobs left out, as the matrix's `exclude` entries). The shard jobs run
`quality_ci job --count "$COUNT"` with that count, and a partition refuses
a selection planned for another count. Coverage, the coverage floor and
the map are skipped, as for any applied selection (see below); no
coverage threshold applies to a narrowed run.

The step logs `CI_DATABASE_APPLY subset: N of M tests, J jobs (...)` or
`CI_DATABASE_APPLY all: reason`, in the job summary too, and `pr-ready`
prints it and requires the shard jobs that ran to be exactly jobs 1 to J.
The applied decision's own shadow line (`CI_DATABASE_SHADOW_OWN_TEMPLATE`)
is left out; the other rules stay shadow-only and keep their lines and
would-be-miss checks. `stewardship-postgresql` accepts left-out jobs only
for a ready pull request's applied selection, and only exactly the jobs
after those its `database_count` needs (by `quality_sharding.job_count`;
at 33, a pull request's full count, only the carriers-only list). Release evidence
cannot accept such a run: it is a `pull_request` run, never a dispatched
`CI (jobs: all)` run, and `quality_ci combine` refuses selected evidence.

`quality_select.APPLY_PULL_REQUESTS` is the one switch. Off, `--apply`
means `--apply-empty`: every rule is only reported again, apart from the
empty selection below, which also writes `database_count` (33, the full
count) for the gate, so no workflow change is needed to switch it off.

##### Applied empty own-diff selection

This was the first own-diff decision applied on pull requests; with the
switch above off it is the only one, and with it on it decides when an
empty selection runs in the carriers alone. It was applied, not only reported
([#2844](https://github.com/epiphany40223/parishkit/issues/2844), the third
shadow report's first step, `quality_select.carriers_only`). In 88 own-diff
decisions the refined rules selected no database test at all 9 times. Those
diffs changed only styles, scripts, documentation, browser tests and the
non-database test module `tests/stewardship/test_converted_sheet_rules.py`.
The `postgresql` group still ran for those pull requests because the shard
jobs also carry the non-database baseline, and its other jobs, then eleven,
cost about 150 runner-minutes more than the carriers, then two, alone.

The "Select database tests" step passes `--apply-empty` on pull requests
only. It applies when all of these hold, and otherwise every shard job runs
as before:

- the run is a `pull_request` run (`GITHUB_EVENT_NAME`; the step itself
  runs only for a ready one), never a push or a dispatch;
- the own-diff refined decision (`CI_DATABASE_SHADOW_OWN`) is a subset that
  selects nothing: no mapped test, no changed or importing test file (a new
  database test file is one) and no unmapped `sql_rules` tests;
- the own diff lists at least one path, and none of them is Python under
  `src/` (coverage cannot credit code run at import, so a mapped file no test
  executes maps to no test), a help topic
  (`src/parishkit/stewardship/help/*`: `topics.load_topics` reads them, and
  `test_admin_help_postgresql.py` checks every one) or a template (coverage
  cannot see help topics or templates);
- no path is quoted or unprintable: the selector lists the diff with
  `git -c core.quotePath=false diff --name-only -z`, because git's default
  C-quoting (`"src/.../caf\303\251.py"`) matches no pattern, and any path
  that still starts with `"` keeps every job;
- no path but Sync's own is one the database tests may load, run or read
  by a name or path the refined rules do not follow
  (`quality_select.path_refusals`, which needs the database tests' closure,
  `quality_paths.database_modules`, to be known). It refuses:
  - a symlink, and a path that a symlink under `tests/` points at or into;
  - test-tree Python (`tests/**.py`) that is deleted, or that is a helper
    (not named `test_*.py`) the database tests load or outside the test
    trees no database test loads (`quality_select.APART_TREES`: the
    browser, Sync, Statements and host tooling tests);
  - Python whose stem one of the sources below names in an import or a
    string, as a whole word;
  - any path whose file name appears in a string in one of those sources,
    unless the string puts it in another directory;
  - a test module (`test_*.py`) the database tests load, only when the
    import graph cannot tell the whole story (see below).

These refusals are there because the refined rules judge test-tree
Python by import edges alone, and their named-file scan reads only paths
the group rules send to the PostgreSQL group, and no test-tree Python. A
file that a database test runs, loads or reads by path, or by a name the
import graph does not record, therefore gets an empty selection, though
changing it changes what that test does. One case exists today:
`tests/stewardship/family_mail_session_fakes.py` runs
`tests/stewardship/fake_gmail_helper.py` as a subprocess for three
database tests. The verification of this rule also built cases that do
not exist today: a database test naming a browser-tree data file, a tool,
a guide or a static file the group rules leave out; a closure module
running a browser-tree script; a data file that only a helper run by path
names; and a database-tree symlink to a non-database test module.

Helpers are what tests run by path, and a helper may load a module or read
a file in turn, so the rule refuses every changed helper outside those
trees and every path that the database tests' modules or any helper that
counts names. A conftest is not read as a helper: pytest loads one only for
the tests under it, and the database tests' conftests are in their closure.
A file of those trees that nothing names is let through, because no
database test runs it.

The check was broader at first and kept most pull requests whole, so
[#3159](https://github.com/epiphany40223/parishkit/issues/3159) narrowed
it in three ways:

- **A browser-tree helper's names count only once something else names that
  helper** (`quality_select._namers`): a module the database tests load, a
  helper outside the browser tree, or another browser-tree helper that
  already counts. Browser page helpers import each other all the time, and
  no database test reaches them. A browser-tree script that a database
  test's fake runs by path still counts, and so does what it names.
- **Only code names a file** (`quality_select._code_names`): an import, or a
  string or bytes constant. Comments, docstrings and the names of functions
  and variables do not count; many test docstrings cite
  `docs/specs/.../spec.md`. A module's name counts only as a whole word, so
  `test_report_email_editor_postgresql` does not name
  `test_report_email_editor.py`. A file name still counts inside a longer
  one.
- **A test module the selection already runs is not refused for being
  loaded** (`quality_select._importing_namer`). The selection runs every
  database test file that imports a changed test module, even through
  another, and the module itself if it is a database test file; the baseline
  runs every other test module. It is still refused when a string, or the
  import of a helper no database test loads, names it or a module that
  imports it; when its importers cannot be traced; when shared test code (a
  conftest or a builder, as for any other test module) imports it, even
  through another; and when it is a browser test, which the selection
  skips. The selection runs the whole group for shared test code importing
  it too. A helper the database tests load still runs the whole group.
  State a changed database test module leaves behind for other database
  test files is not covered: see the
  [second gap](#shadow-selection-on-pull-requests) of the own-diff decision.

[#3854](https://github.com/epiphany40223/parishkit/issues/3854) removed
three more false alarms:

- **The top conftest's lists of test files name nothing**
  (`quality_select.COLLECTION_LISTS`). `tests/conftest.py` lists the
  container-only files and the shared tests Sync's run collects.
  Collection only compares paths with those lists.
  `test_selection_path_check.py` pins where the conftest reads them, so a
  new use fails that test. A change to the lists is a change to the
  conftest, which runs everything.
- **A path in another directory is another file**
  (`quality_select._elsewhere`). `tests/conftest.py` in a string does not
  name `tests/stewardship/browser/conftest.py`. A name with no directory,
  or with one the scan cannot be sure of (a piece of an f-string, a
  placeholder such as `$DIR` or `%s`, `..`, a wildcard), still counts.
- **The helpers of the Sync, Statements and host tooling tests count only
  once something else names them**, as the browser tree's do. Their stems
  are common words (`guard`, `tiers`), so a stem counts only in a file
  that also names its directory (`quality_select._apart_named`).
  `test_quality_paths.py` keeps the host tooling out of the database tests'
  closure, and a helper that is in the closure is still refused.

Over the 37 pull requests that ran the database group from 2026-12-10 to
2026-12-12, the applied selection with the broad check narrows 4 and saves
about 595 runner-minutes; with the three changes it narrows 12 and saves
about 1,650.

The scan cannot see a path that the sources build only from pieces
(`"test_" + name`, a directory and a glob, a directory in a variable). No
text scan can; the next full run of `main` covers it.

In the third report's window, 4 of the 6 qualifying runs passed the broad
check. The other two were #3049's, which qualifies again since #3159. The
second report's 3 changed `tests/shared_ui` helpers, which the rule
refuses.

So every path of a qualifying diff is one that none of those sources names,
and one of these:

- a path the group rules leave out of the PostgreSQL group: Sync's own
  paths, and paths `quality_paths.needs` does not send to it, such as
  static files, documentation and browser tests;
- a browser-tree file, or a test module no database test file imports;
- a file outside `src/` that is not test-tree Python and that no database
  test names (the named-file scan), including files the group rules do not
  recognise and send to every group, such as `README.md`, `.gitignore`,
  `.grype.yaml`, an image or a new file at the repository root.

Then the step writes that empty selection as the
`stewardship-database-selection` artifact, sets `database_selection` to
`subset`, `database_count` to 33 and `database_skip_jobs` to the
non-carrier shard jobs as the
shard matrix's `exclude` entries, so those jobs never start. Before it
writes them, the step checks again that the selection is empty; if not,
it names a selector fault and every shard job runs. Shard jobs 1 to 3,
the carriers, run the complete non-database baseline as always, beside
their partitions' share of the empty selection (tests added on `main`
since the map, which any selection runs).

Like any applied selection, such a run skips checks that only a full run
makes. The carriers measure no coverage, and the gate does not run
`quality_ci combine`. So these checks do not run for a qualifying pull
request:

- the coverage floor (80% of lines and of branches);
- the checks that every partition reported, from an unchanged source
  tree, and that every database test was accounted for (a pull request that
  runs every database test does make these,
  [what the gate checks](#what-the-coverage-gate-does));
- the check that the baseline split's parts cover the whole non-database
  baseline (`verify_baseline_split`); the gate still requires that both
  carriers made the same split ([Deciding first](#deciding-first)).

The next full run of `main` (the nightly run or a train's) makes all three
again. A pull request that, say, deletes the only tests of some code and
pulls coverage under the floor therefore fails that full run, not its own.

The own pass decides nothing, and both outputs stay empty, which runs
every job, in these cases:

- a stacked pull request;
- an own-pass error;
- a budget spent before the own pass has listed its diff. After that, an
  empty selection needs no further git or gh call, so a decision made past
  the budget still applies;
- a failure of the step before it writes its outputs.

The step writes the selection file, then its outputs, then the job
summary, so a failure after the outputs still leaves a consistent
decision.

"Re-run failed jobs" reuses `decide`, its outputs and its artifact, so the
matrix and the gate agree with the first attempt. "Re-run all jobs" runs
`decide` again, which may decide again with a newer map; its upload uses
`overwrite: true`, so it replaces the earlier attempt's artifact instead
of failing on the name, and the shards read the new decision.

The step logs a `CI_DATABASE_APPLY carriers only: ...` or
`CI_DATABASE_APPLY whole group: reason` line after the shadow lines, in the
job summary too, and `pr-ready` prints it. The shadow decisions, their lines
and the `stewardship-database-shadow` artifact are unchanged. Would-be-miss
checks still run on the carriers' failures, but they cannot catch a miss
of the applied decision itself: the database tests outside the selection
never run in a carriers-only run, so nothing there can fail. Such a miss
shows up only as a database test failure on a later full run of `main`,
and nothing links that failure to the pull request that caused it. The
`CI_DATABASE_APPLY carriers only` lines identify the carriers-only merges
since the last green full run, which are the candidates.

`stewardship-postgresql` accepts a matrix without its non-carrier jobs only
for a ready pull request whose `postgresql` group ran, whose preflight
passed and whose `database_selection` is `subset`, and only when
`database_skip_jobs` parses as the one value the selector writes: jobs 4 to
13, each `{"job": N}` with `N` a JSON integer. Anything else is a selector
fault and fails the gate: a carrier (jobs 1 to 3), another set of jobs, a
float, a string, an extra or repeated key, or text that is not JSON. When
the matrix passes, the gate says that only the carriers ran and that the
run is pull-request evidence, never release evidence. A
`database_skip_jobs` output in any other run fails the gate. When `decide` or
`validate` itself failed, the gate says that the preflight failed rather
than blaming the left-out jobs. Release evidence is unchanged: it needs a dispatched
`CI (jobs: all)` (or `CI (stewardship: all)`) run, which never selects, and
`quality_ci combine` refuses selected evidence. The other own-diff
decisions and the map-commit ones stay shadow-only until their
measurements support applying them.

##### Help topics and documents alone

A pull request that changes only the text of help topics and documents
(`docs/**/*.md`, `CLAUDE.md`, the scripts' READMEs) runs only the
database tests that can see it
([#3854](https://github.com/epiphany40223/parishkit/issues/3854),
`quality_select.documents_only`): the files in
`quality_select.DOCUMENT_READERS`, and every test the map records opening a
help page. The other rules judge the diff as before when it holds any other
file, when a file is added, deleted or renamed, when a topic changes its
`pages` or `roles` (other pages' Help controls depend on those), or when test
code outside the list names a changed file.
`test_selection_documents.py` fails when a database test, or a helper it
loads, names the help or a document and isn't listed. Tests newer than the
map run too. A name built from pieces, or a test changed since the map to open
a help page without naming it, is missed until the next full run.

##### Other workflow files

The database jobs run from `ci.yml` alone. So for the template-aware
decisions below, one of which a pull request applies, a
change to another file in `.github/workflows/` selects only the database
test files whose code names it or `.github`
([#3854](https://github.com/epiphany40223/parishkit/issues/3854),
`quality_select.other_workflow`). It still runs the whole group when a line
of `ci.yml` that is no comment names the file (a `uses:` or a step reading
it), or when shared test code names it. Today `ci.yml` names no other
workflow file. A workflow it called could call a third, which the rule
would miss, so `test_selection_workflows.py` fails as soon as `ci.yml`
names one: make the rule follow such calls then. `ci.yml` itself, every
other file under `.github/` and `tools/ci/` still run everything, and the
browser and image jobs still run for every workflow file.

##### Template-aware shadow decisions

Coverage cannot see templates, so under the rules above any changed
template runs the whole group; in the second shadow report that was the
largest single reason nothing narrowed. A shadow run therefore makes two
more decisions ([#2844](https://github.com/epiphany40223/parishkit/issues/2844)
step 2): the refined rules plus a template rule, from the map-commit diff
(`CI_DATABASE_SHADOW_TEMPLATE`) and from the own diff
(`CI_DATABASE_SHADOW_OWN_TEMPLATE`). Each is logged after the own-diff line,
in the job summary too, and printed by `pr-ready`; the report holds them as
`template` and `own.template`, and narrowed ones are kept as
`database-shadow-template-selection.json` and
`database-shadow-own-template-selection.json`. They come after every other
decision, so they take nothing from their budget. An unexpected error in
them, or in describing, logging or writing them, becomes
`all: template rule error: <type>`, and their own judgements together stop
after a minute (`TEMPLATE_BUDGET_SECONDS`) with
`all: template rule over budget: ...`, which names the cap and the time
spent; either way the other decisions keep their lines and artifact.
Nothing applies them: neither the strict rules nor `--refine` uses the
template rule.

The template rule (`quality_select.TemplateRules`) judges each changed file
under `src/*/templates/` (after Sync's paths and the always-run paths), in
this order:

1. The map has no usable `templates` section: the whole group.
2. Not an `.html` file in the `stewardship/` template namespace: the whole
   group, since another namespace could shadow a third-party template that
   no Stewardship file names. Two guards also run the whole group for every
   template: a checkout template that uses `{% cache %}` outside template
   comments (a cached fragment, and what it includes, renders once for many
   tests), and test code a database test runs that reads template files as
   text, found statically (a `templates` path segment in a string constant
   and a file read or directory listing): a database test file, shared
   database test code, or the helpers (not the test functions) of a module
   a database test imports. Such a test asserts on a template without
   rendering it, so the render record cannot credit it.
3. Rendered outside every test phase (`unattributed`): the whole group.
4. Known to the map and still present: the tests that rendered it, plus the
   database test files whose code names it (its `stewardship/...` name
   or its file name), with their importers. A conftest or shared database
   builder naming it runs the whole group.
5. Known and deleted: as 4, plus every file under `src` that still names
   it, as in 6.
6. Not known (added by the pull request, or on `main` after the map): as
   4, plus every file under `src` that names it. A Python file names it in
   a string constant (not a docstring) or an f-string whose literal parts
   match it (`f"stewardship/components/report-copy/{key}.html"` names any
   `report-copy/*.html`); a template, in its text outside template comments
   and `{% verbatim %}` blocks. A mapped Python file adds its mapped tests
   and an unmapped one runs the whole group; a template adds its own
   judgement, so a new template named only by another new template follows
   that one's namers. If nothing under `src` names it, or following its
   namers up through new templates never reaches a Python file or a known
   template (new templates naming only each other), the whole group runs,
   because it may be reached by a name the scan cannot see; a database test
   naming it does not count.

The own-diff decision also runs a drift check for each known template it
judges, because its map is from an older `main` commit. It walks the
template's namers upward through the checkout's static `{% extends %}` and
`{% include %}` links. Each namer whose link is missing from the map's
`edges` adds its own judgement, and so does each `src` Python file that
names the template or any template on that walk now but did not at the
map's commit (`git show`, as the map's commit is already fetched). The
map-commit decision needs no drift check: its diff already holds what
`main` changed since the map.

The template rule shares the coverage map's known limits: a template
rendered in a subprocess is not recorded, and rendered output reused across
tests (a session-scoped fixture or a hand-written memo) is credited only to
the test that rendered it. `test_quality_select.py` checks that no function
decorated with `cache`, `lru_cache` or `cached_property` renders a
template. Python drift that names no template (a view that newly calls a
helper that renders it) is the own-diff decision's general gap above, and
a variable include whose name only a database row holds is reached only
through tests that rendered it before. Full runs, which never select, still
catch any such miss.

### Release evidence

A release needs a successful full run of its product (see the
[run names](#dispatched-runs)) on a commit whose tree
is identical to the tagged commit's, or differs only in docs-safe paths
([#662](https://github.com/epiphany40223/parishkit/issues/662)) and the files
a release pull request changes
([#3241](https://github.com/epiphany40223/parishkit/issues/3241)), or, for one
product's release, also in the other product's own paths, and that run's own
product jobs must have passed (see below). A release's commit is the merge of
its [release pull request](../specs/intro/spec.md#versioning-and-releases).
Stewardship merges it first and tests it then: `release.yml` starts a full run
on the tag when none covers it yet. That commit need not be an ancestor of the tag: after a release train's head passes one full
run and its PRs merge into `main` in the same order, `main` has the same tree
under a new SHA, and the release reuses the train's run instead of paying for
the whole suite again. A documentation change merged after a fully tested
commit is reused the same way.

[`release_evidence.py`](../../tools/stewardship-ops/release_evidence.py) holds
the rule and its closed allowlist: Markdown under `docs/` (except the
send-report guide, whose SQL `send-report.sh` runs) and the root `AGENTS.md`
and `CLAUDE.md`. `README.md` is not docs-safe, because the image and the
package metadata include it, and neither is anything under `.github/`,
`tools/`, `src/`, `tests/`, `deploy/` or `requirements/`, with three
exceptions, by exact path (`RELEASE_FILES` in `tools/ci/affected.py`):
`.release-please-manifest.json` and each product's `version.py`. They can hide
nothing else, since `tests/test_release_please.py`, which the release runs on
the tagged tree, holds them to a version number. For the same reason a
release pull request runs no heavy job of its own, only `validate`, and
there only the tests that read its files (`baseline`,
[above](#products-stewardship-and-sync)). Only the newest full
run on each commit counts, so a later failed or cancelled run withdraws an
earlier success, and the newest run whose commit qualifies decides: it must
have passed (a pending run is waited for). Whether a run's commit can be read
is decided by the remote (the commit is fetched by SHA into an empty
repository, all candidates in one fetch first, and each alone when that
fails), never by a local checkout, so `release.sh` and `release.yml`'s
fresh clone choose the same run. A newer full run whose commit cannot be
fetched is refused rather than skipped, since it might be a newer failure.
`release.yml` applies the rule on every tag push, independently of
`release.sh`, and names the evidence run and commit in the GitHub release
notes. Its first job starts a `CI (jobs: all)` run on the release's tag when
no run decides for the tagged tree, and its evidence step waits for whichever
run decides, for up to about three hours. A failed deciding run is never
answered with another. `release.sh` never starts a run: before it merges, it
refuses when the deciding run failed, and with `--test-first` it requires one
that passed, waiting for one still running. It then passes that run to
`release_evidence.py select --run`, which also reads that run directly
([#730](https://github.com/epiphany40223/parishkit/issues/730)). The run
listing still decides alone, as it does for `release.yml`, and is used only
when it agrees with the direct read. While it omits the run (a partial page),
shows it in a state the direct read contradicts (a lagging page or a re-run),
or lets another run decide, it is read again up to three more times; a
disagreement that persists is refused, so `release.sh` never releases on a stale
success or on a run `release.yml` could not see. Each listing logs how many
runs it returned against how many it asked for.

Each product's evidence ignores the other product
([#2208](https://github.com/epiphany40223/parishkit/issues/2208)), in two
ways. First, a path the classifier (`tools/ci/affected.py`, see
[Products](#products-stewardship-and-sync)) gives to another product alone,
and which cannot affect this product's jobs, does not break the tree match:
for Stewardship that is exactly `src/parishkit/sync/` and `tests/sync/`, so a
Sync-only change merged after a Stewardship run reuses that run. A hard-coded
ceiling bounds the classifier: only paths under a product's own roots
(`src/parishkit/<product>/`, `tests/<product>/`, `docs/specs/<product>/`,
`docs/plans/<product>/`) can ever be ignored. Shared code, top-level tests and
anything under `.github/`, `tools/`, `deploy/`, `requirements/` or `scripts/`,
and every root file, break every product's match, even when the name says
Stewardship. Second, a run passes for a product when every job that is not
another product's own passed and the product's own aggregate jobs
(`REQUIRED_JOBS`: `validate` plus `sync-tests`, `sync-browser`,
`sync-image`, `sync-process` and `sync`, or Stewardship's three gates) ran and
passed: a red Sync job does not cost Stewardship its evidence, while a red
shared job (`decide` or `validate`)
fails both, and a run whose product jobs never ran is no evidence for that
product. Which product owns each job is an explicit table, `CI_JOBS`, pinned
to `ci.yml`'s jobs; a job it does not list counts as shared, so a new job's
failure counts against every product until it is listed (a test pins the table
to `ci.yml`). A successful run counts for Sync only when `sync-tests`,
`sync-browser`, `sync-image`, `sync-process` and `sync` passed in it, so a
full
run from before Sync had those jobs is not Sync evidence; a Stewardship
success is taken as it
always was. `release_evidence.py select` reads the jobs of a completed run
that failed (and, for Sync, one that passed) and prints that product's
conclusion, so `release.yml` and `release.sh` apply it, and say so in a
`WARNING:` line (a warning annotation in Actions), since the other product is
broken at that commit. Only a run that failed is forgiven: a cancelled or
timed-out run still fails (jobs that never started may read as skipped), and
so does a run with more jobs than one page of the jobs listing. `release.sh`'s
watch of the CI run ignores the other product's failed jobs the same way
(`release_evidence.py foreign-jobs` names their job ids, and a matrix job's
entries share its id), and counts a job that completed without a conclusion as
failed.

Landing a release train is not a release, so `merge-train.sh` asks
`select --product all`: every product's paths and jobs count, only
docs-safe paths are ignored, and only `CI (jobs: all)` counts, so a train
that breaks `sync-tests` is refused. `main-tree-evidence` instead asks each
product in turn (see [Release trains](#release-trains)): after a Sync-only
push to `main`, Stewardship's earlier run still covers the tree and only Sync
is reported uncovered; a `CI (sync: all)` run, which runs `validate`'s
whole-tree lint and `sync-tests` (including the import-boundary test), would
cover Sync and never decides for Stewardship. The path rule asks whether a change can affect the product's
job groups, not the whole-tree checks, so a release re-checks those itself
(below).

Documentation is still a test input. When the evidence tree differs from the
tagged one, `release.yml` runs Markdown lint over every tracked Markdown file
and the documentation-reading tests (`release_evidence.py docs-tests` lists
them: `test_traceability.py`, `test_build.py`, `test_ops_scripts.py`,
`test_local_script.py` and `test_release_please.py`, no database) on the
tagged tree before building, and the release notes name those checks. A
release pull request always changes its changelog, so some check always runs.
When nothing but a release pull request's files differ from the evidence tree
(its version files, the manifest and the changelogs, `affected.py`'s
`release_only`), which is the usual release, every other file is the one the
evidence run linted and tested. Then `release.yml` lints only the changed
changelogs and runs only the documentation tests that read those files
(`RELEASE_DOCS_TESTS`: `test_release_please.py`)
([#3334](https://github.com/epiphany40223/parishkit/issues/3334)).
`tests/test_ci_affected.py` holds that list equal to the documentation
tests its reader finder sees reading a release file, less its `NAMES_ONLY`.
The finder sees a test that imports a version module or names a release
file's path. It misses a read through an application module, a path built
from parts and a glob (a link checker over every Markdown file in `docs/`
would read the changelogs), and `NAMES_ONLY` exempts `test_build.py` and
`test_ops_scripts.py`; such a reader is added to the list by hand. Any other
differing path runs the whole check. So does any doubt (a decision that fails
or times out, a comparison git cannot make, no differing path, a release file
missing from the tagged tree, a checkout that does not hold the tagged tree,
an unexpected answer), with a warning in the run. The step's log says which
check ran and why, and the release notes say whether other paths differed or
the decision failed. These checks should never fail there:
every pull request that changed what they read ran them, and the release
pull request's own run checks its changelog and version files with
`test_release_please.py`.

Another product's own paths are not covered by the evidence run either. They
cannot affect the released product's jobs, but `ruff`, the import-boundary
test and that product's own tests never ran on them. So whenever such paths
differ, `release.yml` also runs
`release_evidence.py recheck` on the tagged tree
([#2208](https://github.com/epiphany40223/parishkit/issues/2208)): `ruff
check .`, `ruff format --check .`, `tests/test_import_boundary.py`, and each
changed product's fast tests (`FAST_TESTS`; for Sync `sync-tests`' options,
with the paths its `tests` collects under Sync's settings named outright:
`tests/sync`, `tests/hosttools` and `SYNC_SHARED_TESTS` in
`tests/conftest.py`, so a re-check
runs nothing outside them
([#2743](https://github.com/epiphany40223/parishkit/issues/2743)); and the
two `ruff` commands exactly `validate`'s, which tests pin).
It runs in a clean checkout of the tagged tree and refuses a dirty one.
Sync's fast tests start real scripts that may not run on a developer's Mac,
and Sync marks those `container_only` only as it finds them
([#2838](https://github.com/epiphany40223/parishkit/pull/2838)), so the
re-check runs them only where the `container_only` gate would run marked
tests, on Linux with `PARISHKIT_CONTAINER_TESTS=1` (`release.yml`'s runner);
anywhere else, such as a Mac, it refuses before running any
of its checks
([#2839](https://github.com/epiphany40223/parishkit/issues/2839)). Every check
of the re-check runs with only
`PATH`, `HOME`, `TMPDIR`, `PYTHONPATH`, `LANG` and `LC_*` from the
environment, plus
`PARISHKIT_CONTAINER_TESTS=1` where that gate holds (so `release.yml` still
runs the `container_only` tests CI runs): an operator's `PYTEST_ADDOPTS`,
`DJANGO_SETTINGS_MODULE` or Sync opt-in such as
`PARISHKIT_RUN_SYNC_IMAGE_TESTS` cannot change what runs. The
release notes name what ran. A failed `ruff` or import-boundary check
refuses the release. A failure of another product's fast tests does not,
because a red Sync job never costs Stewardship its evidence (above): the
release goes ahead with a warning, as a `::warning::` annotation, a line in
the release notes ("Sync's fast tests failed on this tag; its code in
parishkit.sync, which this release does not ship, may be broken"). Only a
failure warns: if those tests pass their time limit instead, the re-check stops with a timeout and the release is refused, as
for any other check. A hang is an anomaly to investigate, not a test result.
A product with no fast tests listed (Stewardship, until Sync releases exist
in [#2209](https://github.com/epiphany40223/parishkit/issues/2209)) makes
the re-check refuse rather than skip. A docs-only difference runs no
re-check.

In `release.yml` the documentation checks and the re-check run after the tag
exists, so a failure there stops the release workflow, not the tag. One
accepted trade-off:
reading the evidence commit is a network fetch, so a transient fetch failure
fails the release workflow after the tag was pushed. Re-running the failed
workflow recovers; nothing needs re-tagging.

A run that passed only after its failed jobs were re-run (`gh run rerun
--failed`) is still evidence, since most reruns are known flakes unrelated to
the change. Its attempt number is never hidden, though: `release_evidence.py
select` prints it, `release.yml` warns and adds "passed on attempt N" to the
release notes, and `release.sh`, `merge-train.sh` and `main-tree-evidence` say
so too. To check any run by hand, `gh run view RUN --json attempt` shows its
latest attempt, and `gh run view RUN --attempt 1` shows the first attempt's
jobs.

### Release trains

The policy: a release ships only a tree that, for each product, a
successful full run of that product covers: one on an identical tree, or on
one differing only in docs-safe paths or the other product's own (the
[release evidence](#release-evidence) rule, which `main-tree-evidence`
applies per product)
([#158](https://github.com/epiphany40223/parishkit/issues/158)). Release
trains are how the policy is met, and before each release window the
[nightly evidence check](#nightly-evidence) dispatches a full run for
whatever else landed on `main` that no run covers. Intermediate commits inside one train's
merge sequence are untested for the seconds or minutes the sequence takes;
never tag or deploy one, and the release gate refuses such a tag unless its
tree matches anyway.

A train is an integration branch, `train/<date><letter>`, that merges the
approved PR heads in a fixed order on top of current `main`:

1. Build the branch, and run
   [`tools/stewardship-preflight.py --browsers --base origin/main`](../development/stewardship.md#pre-flight-before-a-release-train)
   on it. Each PR should already have passed pre-flight on its own, but
   cross-PR collisions only show up on the merged tree.
2. Dispatch exactly one full run on it:
   `gh workflow run ci.yml --ref train/<name> -f jobs=all`. Cancel superseded
   PR-push runs. When the run fails, fix the PRs, rebuild the train and
   dispatch again; never merge a red train. Record each rerun of failed jobs,
   and why, in the train record.
3. When it passes, merge with
   [`tools/stewardship-ops/merge-train.sh`](../../tools/stewardship-ops/merge-train.sh)
   `TRAIN PR:SHA ...`, in train order. It refuses unless the train's full
   run passed. It retargets stacked PRs, marks drafts ready, admin-merges
   each PR pinned to its tested head (and afterwards waits briefly for, and
   cancels, the CI run that marking it ready started, #2451), and reads each
   merge commit from the PR itself, never from `main`'s head. When it stops
   partway, fix the cause and run it again with the same arguments: it
   skips the PRs already merged, in order, at the head of the list. Copy its
   output into the train record. Run `-h` for details. Train PRs must be
   branches of this repository, not forks.
4. `main` need not stand still while the train merges, so other products
   need not hold their merges
   ([#2659](https://github.com/epiphany40223/parishkit/issues/2659)). A
   commit that lands on `main` before or between the train's merges ends up
   in the release commit, so the script judges it by the release evidence
   rule (`release_evidence.py covers`, for Stewardship). A change only to
   docs-safe paths or Sync's own is tolerated, and `release.yml` re-checks
   it. A change to Stewardship or shared paths prints
   `FOREIGN-CHANGE` and stops before the next PR merges: rebuild the train
   on `main` and run its CI again.
5. The script compares the last PR's merge commit with the train under the
   same rule and prints `TREE-EQUAL` (the same tree) or `TREE-COVERED` (only
   tolerated paths differ), then `RELEASE-COMMIT` and its SHA: the train's run
   is evidence for a release made now
   ([`release.sh`](stewardship-operator-scripts.md#releases)), which then
   publishes in minutes. Once another Stewardship or shared change has reached
   `main`, a release, being `main`'s head plus its release pull request, runs
   the full suite on its own tag. Otherwise the script prints `TREE-DIFFERS`
   and exits non-zero: nothing has tested `main` as it is. The
   [nightly evidence run](#nightly-evidence) will, or start a run now with
   `gh workflow run ci.yml --ref main -f jobs=all -f product=stewardship`.
6. Leave the push runs on `main` alone. `main-tree-evidence` is `main`'s
   check, and cancelling it defeats it. Never cancel the nightly evidence
   run either.

Never put a release pull request in a train: Release Please rebuilds it as
`main` changes, and merging it releases. Keep the train branch until the
release run has passed: `release.yml` fetches the evidence commit by SHA, and
a deleted branch's head may no longer be served.

A lone hotfix outside a train meets the same rule. Bring its branch up to
date with `main`, dispatch a full run on its exact head, and merge it once
that run passes. Then run `release.sh`. When nothing landed on `main` between
the update and the merge but docs-safe or Sync's own changes, that run is the
release's evidence; otherwise `release.yml` runs the full suite on the tag.

Every push to `main` runs one cheap job, `main-tree-evidence`, instead of the
suite. For each product (Stewardship, then Sync) it asks
`release_evidence.py select --product PRODUCT` (the release gate's rule, see
[Release evidence](#release-evidence)) which full run decides for `main`'s
head, and acts on each answer. It never dispatches a run
([#2787](https://github.com/epiphany40223/parishkit/issues/2787)):

| Deciding run | The job |
| --- | --- |
| Completed successfully | passes in about a minute, warning if it passed on a later attempt |
| Queued or in progress | passes with a notice naming that run, whose own result is the signal |
| Completed without success | fails, naming the run; a human decides whether to fix `main` or rerun |
| None, or an unreadable newer run | passes with a notice naming the uncovered products; the [nightly evidence run](#nightly-evidence) covers them |

The job fails when any product's deciding run did not pass, after reporting
every product. Both this job and the nightly check run
[`tools/ci/main-evidence.sh`](../../tools/ci/main-evidence.sh). The job only
detects an untested or red `main`; it does not block the merge itself:
`--admin` merges bypass required checks.

#### Nightly evidence

Until #2787, `main-tree-evidence` dispatched a backfill full run after almost
every merge that no run covered: about 16% of all runner time, mostly for
evidence no release used, and each backfill raced the release, since the
newest full run on a commit decides. Instead, the `Nightly evidence` workflow
([`.github/workflows/nightly-evidence.yml`](../../.github/workflows/nightly-evidence.yml))
runs once a night at 06:23 UTC: 01:23 EST or 02:23 EDT, one to two hours
before the nightly Stewardship release cutoff (about 03:23 US Eastern; the
operators' release schedule sets it, not this repository). GitHub's cron is
UTC only. A full run often takes longer than that, so a release of `main`'s
head may still wait for the nightly run.

It reads `main`'s head and asks each product's deciding run, as
`main-tree-evidence` does, then treats each product by its answer:

- passed, or a queued or running run: the product gets no new run. The
  newest qualifying full run decides, so a new run would replace this one
  as the product's evidence, and its failure, cancellation or mere pending
  state would withdraw or delay the passing evidence, even mid-release;
- no covering run (or only an unreadable newer one): the product is
  missing. One run on `main` covers the missing products: `CI (sync: all)`
  or `CI (stewardship: all)` for one, `CI (jobs: all)` (every product's
  jobs) for both. A Sync-only dispatch is never Stewardship's evidence, so
  the usual case (Sync merges after a train) cannot touch the train's
  Stewardship evidence for a release commit that `main` has since passed;
  and whenever Sync is missing, the run includes all of Sync's jobs, which
  is Sync's release evidence (`sync-release.yml`);
- did not pass, or a lookup failed: the product gets no new run, since a
  fresh run of the same tree could turn a real failure green on a retry,
  and the check fails after dispatching for the other products. Fix `main`
  (a new tree has no deciding run, so the next night tests it) or dispatch
  a run by hand.

A dispatch tests whatever `main`'s head is when it runs, so the check reads
the head again just before dispatching and checks a head that moved instead,
up to three times. After dispatching it waits up to a minute for the new run
to be listed. Checks share one concurrency group: a running check is never
cancelled, and GitHub keeps only the newest pending one, so a manual check
during the scheduled one sees the run it dispatched. The dispatched run is a
`workflow_dispatch` of `ci.yml`, whose concurrency group is unique to the
run and never cancels it, so no push to `main` can cancel the nightly run and
withdraw its commit's evidence.

On demand, a coordinator can:

- run the same check now: `gh workflow run nightly-evidence.yml`;
- dispatch a full run regardless:
  `gh workflow run ci.yml --ref main -f jobs=all`, adding
  `-f product=sync` or `-f product=stewardship` for one product (a Sync-only
  dispatch runs on `main` only). Prefer the one-product form when the other
  product is already covered, for the reason above; `main-tree-evidence`'s
  notice names the right one.

A release whose tree the nightly run's head covers uses that run as its
evidence, and one made just after a train the train's own. Any other starts a
run of its own.

Do not cancel a full run on the tree `main` rests on, even a redundant one: the
newest full run on an equivalent tree decides, so a cancelled one makes the
next push check (a docs-only merge, say) fail, and the release gate refuse.

### Protected gates

The protected gates (`stewardship-postgresql`, `stewardship-browser`,
`stewardship-compose`) pass only when the preflight did, that is both
`decide` and `validate` ([Deciding first](#deciding-first)), when `decide`
said `true` or `false` for their jobs, and when each of those jobs succeeded
or was skipped on purpose: a ready (non-draft) `pull_request`, an
`affected` dispatch or a `product=sync` dispatch of `main` (#2208), that
job's group classified `false`, and the job `skipped`.
`stewardship-compose` judges compose-core and the operational scenarios
separately, so a template change can run one and skip the other. It accepts an
operational job that ran two of its eight scenarios only in a ready pull
request ([#4127](https://github.com/epiphany40223/parishkit/issues/4127)), and
fails any run that does not say which it ran. It accepts compose-core without
its [two long steps](#compose-cores-two-long-steps-on-pull-requests) only in a
ready pull request for which `decide` said so
([#4271](https://github.com/epiphany40223/parishkit/issues/4271)).
`stewardship-browser` also fails any run but a pull request's whose browser
plan lacks an engine (#2788), and any run whose plan is empty, so a
dispatch's browser success always means every engine passed.
`stewardship-postgresql` accepts shard jobs left out of
the matrix only in a ready pull request that applied its empty own-diff
selection
([Applied empty own-diff selection](#applied-empty-own-diff-selection)), and
fails any other run that leaves one out. Drafts,
failed or skipped preflight, missing classification, `jobs=all` dispatches
of `product=all` or `product=stewardship`, a `product=sync` dispatch of any
other ref (even with `jobs=affected`), failures and cancellations still
fail. A skip in a `product=sync` run logs that the run is no Stewardship
evidence. The PostgreSQL gate combines coverage, and keeps the database
test map, only when the shards ran and measured every test, never on a pull
request, an `affected` dispatch or a run that applied a selection. A pull
request whose shards ran every test has each accounted for instead
([what the gate checks](#what-the-coverage-gate-does)). It also requires
`stewardship-baseline` to have passed exactly when the shards were skipped
and `validate` ran its half of the non-database suite, and to have been
skipped in every other run, and then checks both halves' splits and receipts
([Path-based job skipping](#path-based-job-skipping),
[#3573](https://github.com/epiphany40223/parishkit/issues/3573)).

Sync's gate, `sync` (#2814), applies the same rule to `sync-tests`,
`sync-process`, `sync-browser` and `sync-image`, each judged by its own
output (`sync`, `sync_browser` for the browser jobs, #2665, or
`sync_image` for the image; `sync-browser` itself fails a dispatch that
planned fewer than every engine, #3334), with one leg mirrored: the
dispatch whose skips may be on purpose is a `product=stewardship` dispatch
of `main`, which turns Sync's outputs off whatever its paths. The same
dispatch of any other ref, even with `jobs=affected`, fails it, so a
Stewardship-only dispatch cannot show a green `sync` for a change that
affects Sync; `CI_JOBS` lists `sync` as Sync's, so that red never costs
Stewardship its evidence, and its skip logs that the run is no Sync
evidence. It does not need `sync-podman`, which proves a fact about the
runner rather than the change (#2225), and nothing of Stewardship's needs
it, so it never skips their gates. The Administrator decided (2026-12-07)
that Sync failures block merges: once `sync` has been seen passing on a
Stewardship-only pull request (a filter skip) and on a Sync one, the Sync
PM adds it to `main`'s required status checks. From then on, an open pull
request whose newest run predates `sync` has no `sync` check and stays
blocked (`tools/ci/pr-ready` reports `sync missing`). Re-running that run
does not help: a re-run reuses its original merge commit, and so the old
workflow. The pull request needs a new push, or a close and reopen. Full
runs from before `sync` also stop counting as Sync evidence, as they lack
it, so a Sync release needs a full run made since. When a
`product=stewardship` dispatch of another ref fails `sync`, the gate's log
says why, and release evidence warns that Sync's jobs did not run rather
than that they failed.
`tests/stewardship/test_quality_paths.py` executes each gate's complete truth
table, and `tests/test_ci_affected.py` the `sync` gate's, in two crossings
(the skip contexts, then each job's result against its own output).

The branch ruleset's required status checks must name only jobs that report on
every ready PR. A skipped job reports success to required checks, so required
matrix jobs still pass on an intentional skip, but renaming a matrix entry
leaves its old required context unreported and blocks every PR until the
ruleset is updated. Update the ruleset in the same change that renames a
required job or matrix value.

The commit message check, `commits` (#3241,
[Commit messages](../specs/intro/spec.md#commit-messages)), is no
aggregate's: it runs on every pull request whatever its paths, needs
nothing, and nothing needs it, so a reworded message never waits for, or
skips, a test job. It also checks that Release Please will read the pull
request right: its title's form and strength, and any commit override block
([What Release Please reads](../specs/intro/spec.md#what-release-please-reads)).
A change to its own files under `tools/ci/commitlint/`
runs only it and `validate`, none of the heavy jobs. Once it has been seen
passing on a pull request, the Administrator adds `commits` to `main`'s
required status checks; as with `sync`, an open pull request whose newest
run predates the job then needs a new push, or a close and reopen, before
the ruleset lets it merge (`tools/ci/pr-ready` does not require the job of
such a run). Release evidence ignores it (`CI_JOBS` lists it as shared, and
no dispatch runs it).

A change to the two files of the
[whole install in CI](../specs/host-tooling/spec.md#periodic-installer-tests)
(#3688) is as light: its own workflow, `validate`, and for the workflow file
`compose`, whose tests see the workflows.

### Checking a pull request

`tools/ci/pr-ready N` checks the mechanical part of the merge-readiness
checklist ([#2817](https://github.com/epiphany40223/parishkit/issues/2817)).
It judges only PR N's own `pull_request` run on its current head, never a
dispatched run, and ends with one line: `READY`, `NOT READY: reasons` or
`WAIT: pending` (exit status 0, 1 or 3; 2 for a `gh` or `git` error). It also
repeats the `commits` job's title check (but not commitlint), because editing
a title or a description after that job passed starts no run. It
flags a missing run on the current head, a draft, a base other than `main`, a
cancelled or pending run, any job that did not succeed or skip, and a
`git merge-tree` conflict with `origin/main`. `--no-merge-tree` skips that
check and its `git fetch`. It reads `decide`'s outputs from that job's log
(`validate`'s, in a run from before `decide`),
where `tools/ci/affected.py` and the browser plan print them, for the
report only: the aggregates, Stewardship's three and `sync` (#2814), judge
their own jobs' skips, and a run without one of them (such as a run from
before `sync` existed) is not ready; `sync-podman`, which no aggregate
gates, may skip with Sync's jobs, `help-check` for a Sync-only change, and
`stop-heavy-jobs` whenever `validate` passed. In a run stopped because
`validate` failed, `validate` is named first and the cancelled jobs are
counted in one reason.
The commit message check, `commits`, must pass: its skip, or its absence
from a finished run created since the check reached `main`
(`COMMITS_CHECK_SINCE`), is a reason too. An older run, whose workflow had
no such job, is reported without it and not held to it.
It prints the help check's `CI_HELP_CHECK` line from that job's log; that
job's failure is the reason. It reports the browser engines and the
`ci: all-engines` label, and Sync's browser engines, without judging them,
and the
[shadow database selection](#shadow-selection-on-pull-requests) lines (from
the map's commit and from the pull request's own diff, each also with the
template rule), which never change the verdict. It also prints `decide`'s
`CI_DATABASE_APPLY` line as `database shard jobs: ...`: `subset: N of M tests, J jobs` or `all: reason`
([Applied own-diff selection](#applied-own-diff-selection)). For a subset
it leaves out the own-diff template-aware shadow line, which applied, says
that only the selection ran by design, and requires the shard jobs that ran
to be exactly jobs 1 to J; with `stewardship-postgresql` passed, the run is
complete pull-request evidence. With the switch off, `carriers only` names
the own-diff decision as applied
([Applied empty own-diff selection](#applied-empty-own-diff-selection)).
Reviews and `gh pr merge --match-head-commit` stay manual. It never merges,
dispatches, cancels or edits.

#### Merge-readiness checklist

Stewardship and Sync agreed this checklist on 2026-12-06. `pr-ready` covers
items 2 to 6, 9 and part of 10; the rest stay manual.

1. The PR head is the reviewed SHA; merge with
   `gh pr merge --match-head-commit SHA`.
2. Every check on that head is `success` or an explained skip. `pr-ready`
   reads only `ci.yml`'s run, so look at any other workflow's check
   yourself. Pending, cancelled, failure, `timed_out` and `neutral` are not
   ready.
3. A skip must come from the affected filter, not from a failed or cancelled
   needed job. The aggregates prove this themselves: Stewardship's three for
   theirs, `sync` (#2814) for Sync's.
4. The aggregates are `success`, and every shard under them ran or was
   filter-skipped. A run whose `CI_DATABASE_APPLY` line says
   `subset: N of M tests, J jobs` ran only its own diff's database test
   selection, in shard jobs 1 to J, by design
   ([Applied own-diff selection](#applied-own-diff-selection)); with
   `stewardship-postgresql` passed it is complete merge evidence, and
   `pr-ready` says so and checks that exactly jobs 1 to J ran. An
   `all: reason` line means every shard job ran. With
   `quality_select.APPLY_PULL_REQUESTS` off, `carriers only` means shard
   jobs 1 to 3 ran by design
   ([Applied empty own-diff selection](#applied-empty-own-diff-selection)).
   No pull request run checks the coverage floor
   ([#4088](https://github.com/epiphany40223/parishkit/issues/4088)). A
   narrowed run also does not check that every partition reported or that the
   baseline split covers the whole baseline; one of every database test does.
   The next full run of `main` checks all three.
5. The run is on the current head; a cancelled, superseded or other-SHA run
   does not count.
6. A green PR run that selected every relevant group is enough. A CI,
   workflow or tools change makes `affected.py` select every group. PR runs
   test Chromium only, for both products, so label an engine-sensitive or
   shared UI change `ci: all-engines` and push. A narrowed database selection
   (item 4) is enough too; label a risky change, such as shared test
   patching, fixtures or grants, `ci: all-database` and push or close and
   reopen, so every database test runs. Dispatched `jobs=all` runs are
   release evidence, not merge evidence. A change to how coverage is measured
   or combined (`quality_ci.py`, `quality.py`, `coverage-stewardship.toml`,
   the `coverage` or `pytest-cov` pins, the shard or gate jobs) also needs one
   dispatched `jobs=all` run on its branch, because no pull request run
   measures ([#4088](https://github.com/epiphany40223/parishkit/issues/4088)).
7. An independent review, plus the other product's review when its files are
   touched. Changes to `release.sh`, `release_evidence.py` or the evidence
   parts of the workflows need two.
8. The PR's closing issue references are exactly as planned.
9. The PR is mergeable, `git merge-tree` against current `origin/main` is clean,
   and no merge hold or release window is open. If something that landed on
   main since the run's base changed the same logic, run CI again.
10. A stacked PR merges only after its base has merged and it is retargeted to
    `main`, with its run on the retargeted head.

## PostgreSQL partition packing

After launch, several PRs' CI runs overlap, so runner slots and runner-minutes
limit throughput more than one run's wall time
([#625](https://github.com/epiphany40223/parishkit/issues/625)). The account
runs at most 20 jobs at once. In the 2026-10-04/05 baseline the 14 PostgreSQL
partition jobs took a median 13.2 minutes each (maximum 18.9), about 65% of a
full run's runner-minutes, and a full run needed more slots than a second run
could find, so overlapping runs queued serially.

Each `stewardship-postgresql-shard` job therefore runs `PARTITIONS_PER_JOB` (in
`parishkit.stewardship.quality_ci`) partitions at once with `quality_ci job`.
Every partition is still an ordinary `quality_ci shard` child with its own
receipt, `--require-no-skips`,
[deadline](stewardship-database-tests.md#parallel-ci-and-live-progress),
`partition-N` output directory and pytest temporary root. Each slot has its own
PostgreSQL cluster and Valkey service on its own ports (SQL roles are
cluster-wide, so partitions never share a cluster). The job starts the
PostgreSQL clusters itself, each from one
[migrated template](#migrated-template-database). The ports sit below Linux's ephemeral range,
so no outbound connection on the host (for example during the image pulls)
can hold one when Docker binds it (#2085). Port 56380, which the
unavailable-service tests keep closed, is never assigned. Child output is relayed live with a
`[partition N]` prefix, so a job killed at its time limit still shows each
partition's last `CI_PROGRESS` record. A job fails if any of its partitions
fails, after all of them finish; if the job is interrupted, or a partition
cannot start, the partitions already running are stopped. The gate merges every
job's artifact into one directory and checks it exactly as before; the
path-selection skips above are unchanged.

The packing is three per job, the smallest that frees at least eight slots:
five jobs instead of fourteen frees nine per full run, while two per job would
free only seven. A standard hosted runner for a public repository has 4 vCPUs
and 16 GB. The partitions spend much of their time waiting on PostgreSQL and on
real lease, drain and deadline waits, so three rarely need more than three
cores at once, leaving one for the PostgreSQL backends. Three 2 GiB tmpfs
clusters and three pytest processes stay well inside 16 GB; four would
oversubscribe the CPUs whenever the partitions are all busy. The first job
took the short remainder: partition one also ran the CPU-heavy non-database
baseline (since #2707 each carrier partition, now three, has a job to itself;
see below). The partition deadline and job limit were raised to absorb sharing
the runner, not to permit a slower suite.

By October 2026 both had outgrown that layout
([#1200](https://github.com/epiphany40223/parishkit/issues/1200)). Release
trains p, q and r measured these times:

- The baseline took 1,310 to 1,330 s.
- Partition one's database share took about 470 s after the baseline, under
  the same 1,800 s deadline. It was killed at the deadline twice.
- Three-packed partitions took 1,120 to 1,690 s of pytest each.

So the baseline now runs beside partition one's database tests, each with its
own deadline, and the baseline's coverage is merged into the partition's file
before the receipt is written. The count went from fourteen to sixteen, which
is six jobs. Job one holds only partition one and the baseline, so the
baseline shares its runner with one database partition, as before. Run
against the measured per-test seconds, sixteen partitions put the heaviest at
about 1,170 s of work, about 24 minutes of wall time with each partition's
fixed schema and collection cost. A refresh of the stale hints for a few
large cases keeps the heaviest within about 9% of the average.

The tradeoff is one more runner per full run: twelve concurrent jobs at peak
instead of eleven. PostgreSQL runner-minutes stay about the same (six jobs of
about 25 minutes instead of five of about 29 to 31), and the browser jobs
remain a full run's critical path. When a partition again nears its deadline,
raise the count (keeping job one's single partition: 16, 19, 22 and so on)
rather than the deadline.

The baseline then neared its own deadline
([#1205](https://github.com/epiphany40223/parishkit/issues/1205)). In the
thirteen successful full runs from October 11 to 13, it took 765 to 1,310 s,
depending mostly on the runner. On slow runners that is about 78 ms a test,
and the suite gained about 900 tests a day, so 25 minutes was days away. It was
then split by node ID into two parts (`quality_ci.BASELINE_PARTS`, three
since #2065, four since #2508, six on two carriers since #2707 and nine on
three since #3856; see below), which run at once beside partition one's database tests. Each part
has its own deadline and its own coverage file. Job one then had three
pytest processes, like the other jobs (each carrier job now has four; see
below). The split first counted every
test equally, because the database hints would give heavy weights to
database tests that the baseline only skips; it now has hints of its own
(see below).

A single pytest run's exit status proves it ran the whole suite, but parts
need receipts. Each part's receipt records the count and digest of the whole
suite, of its share and of the tests it completed after teardown (a part
now collects only its share; see below). It
stores digests, not node IDs, because a few parametrized node IDs carry
megabytes of test data. `quality_ci combine` (and `account`, in a pull
request) takes every part's share from a
split that no carrier made (`validate`'s, see [What the coverage gate
does](#what-the-coverage-gate-does); without one it collects the unsplit
baseline itself) and requires each receipt to match. It also requires the
shares to be disjoint and to add up to the whole collection.
A missing, stale or partial part fails the gate. A stray receipt, such as
`baseline-10.json` when there are nine parts, is ignored, because each
carrier's receipt lists only its own parts' receipts, by digest. When a part
nears its deadline, raise `BASELINE_PARTS`. If a carrier job would then hold
more than one pytest process beyond `PARTITIONS_PER_JOB`, the contract test
fails; add a carrier (`quality_sharding.BASELINE_CARRIERS`) first.

Packing was expected to cut the PostgreSQL group from about 185
runner-minutes (#625) to about 100. By October 2026 the suite had grown, and
fourteen partitions on five jobs used about 135 to 150 runner-minutes per
full run; sixteen on six jobs should stay near 150. Check a change to the
packing or the count against a dispatched `CI (jobs: all)` run: the jobs'
times and runner-minutes, each partition's and the baseline's margin to its
deadline, and, for runner-minutes, a week of ordinary PR runs. To retune,
change `DATABASE_PARTITIONS` or `PARTITIONS_PER_JOB` (in
`quality_sharding.py`); `tests/stewardship/test_quality_ci.py` then names the
counts, the job matrix and the `valkey-N` services `ci.yml` must declare.

Sixteen partitions then neared their deadline
([#1529](https://github.com/epiphany40223/parishkit/issues/1529)). In five
full runs on 2026-10-17 the slowest partition took 1,620 to 1,757 s against
1,800 s, and two partitions were killed at it. Every partition carried about
the same hint-seconds and the three on one runner finished within about 10%
of each other, but the same load took 825 s on one runner and 1,757 s on
another, so better placement could not help. Each partition also has about
175 s of fixed collection and schema cost. The count is now twenty-two, on
eight jobs, which projects the slowest observed partition to about
(1,757 - 175) x 16/22 + 175, or 1,330 s, 26% under the deadline. That is two
more concurrent runners, eight of the account's twenty, and only a few more
runner-minutes for their setup and the new partitions' fixed cost. Test maps
record their count, so until the first full run at twenty-two publishes a
map, test selection runs the whole PostgreSQL group.

Twenty-two then lost their margin
([#2065](https://github.com/epiphany40223/parishkit/issues/2065)). In four
full runs on 2026-10-23, partition one's database tests took 1,687 to 1,740 s
every time and were killed at the deadline once, beside two baseline parts of
1,284 to 1,549 s. The other partitions took 910 to 1,200 s on fast runners and
1,450 to 1,720 s on slow ones; which jobs drew slow runners changed from run
to run, and a replay of each test's measured seconds showed their content
within about 14% of each other, so placement again could not help. On a slow
runner each partition's fixed cost is about 232 s (collection and the first
test's schema). Three changes followed:

- Partition one carries half an ordinary database share
  (`quality_sharding.FIRST_SHARE`): `partition()` gives it a head start of
  half a share before the heaviest-first assignment. The baseline split kept
  equal parts (since changed; see below).
- The baseline had three parts (since changed; see below), about 1,060 s
  each projected before any extra CPU contention. Job one then ran four
  pytest processes but only one PostgreSQL cluster, and less work than
  before; the contract test allowed job one one process beyond
  `PARTITIONS_PER_JOB`, never two.
- The count is twenty-eight, on ten jobs, which projects the slowest
  slow-runner partition of that day to about 232 + (1,722 - 232) x 22/27.5,
  or 1,424 s, a job of about 25 minutes; the slowest of the run that prompted
  the change projects to about 23 minutes, and job one to about 20.

That is ten of the account's twenty concurrent slots and roughly ten more
runner-minutes per full run. As before, selection runs the whole PostgreSQL
group until a full run at twenty-eight publishes a map.

Three baseline parts then lost their margin
([#2508](https://github.com/epiphany40223/parishkit/issues/2508)). In the 46
job-one logs of 2026-11-30 and 2026-12-01, the parts took 750 to 1,670 s,
again mostly by runner, and part one of three was killed at the deadline on
the slowest runner while the others took 1,499 and 1,553 s. Partition one
took 605 to 1,183 s. Three things showed in the logs:

- Each part spends 140 to 260 s collecting the whole suite before its
  first test, so a part costs that fixed time plus its share.
- A few baseline cases are far slower than the rest:
  `test_each_site_lists_exactly_its_importers` took 114 to 267 s, and the
  3,653-day participation rendering case 64 to 153 s. Dealt out by node
  digest, they made the slowest part of a run 4 to 14% (median 9%) slower
  than the mean of the three.
- `tests/test_import_boundary.py`, where the killed part stopped, took
  13 to 34 s; it was not the cause.

So the baseline has four parts, and `baseline_partition` places the slowest
cases first by their median seconds
(`quality_sharding.BASELINE_CASE_SECONDS`), then deals every other node out
at an average 1/16 s, so the parts end within a fraction of a second of
each other by estimate. On the slowest runner of those days that projects
to about 259 + (4,852 - 3 x 259) / 4, or 1,280 s, or about 1,520 s if all
five pytest processes on job one's 4 vCPUs were CPU-bound until partition
one ended. Job one then ran two processes beyond `PARTITIONS_PER_JOB`,
which the contract test allowed: its one PostgreSQL cluster and half-share
partition left room that the other jobs' three clusters did not.

Four parts then reached the deadline as well
([#2707](https://github.com/epiphany40223/parishkit/issues/2707)). In ten
full runs on 2026-12-04 and 2026-12-05 they took 900 to 1,742 s, and part one
of four was killed at the deadline at 99%, while coverage combined its
data. Each part spent 170 to 327 s collecting, and
partition one took 647 to 1,219 s. Four parts were no faster than three had
been, so job one's 4 vCPUs were saturated, and more parts on that runner
would only add collection.

So the baseline moved to two carriers (`quality_sharding.carriers`),
partitions one and two, each alone in its job with half a database share,
in six parts (three carriers and nine parts
[since #3856](#baseline-parts-at-their-limit-again)).
`quality_ci.baseline_parts` deals them out in turn, then parts 1, 3 and 5 to
partition one and 2, 4 and 6 to partition two, so the
heaviest hinted cases land on different runners. Each carrier's receipt
lists only its own parts; `combine` checks each part's receipt against its
share, then requires all the carriers' shares together to cover the suite
exactly once. A carrier runs one pytest process beyond
`PARTITIONS_PER_JOB`, and the contract test allows one, never two. On the
slowest runner of those days (parts of up to 1,742 s after 314 s of
collection) that projects to about 314 x 4/5 + (1,742 - 314) x 4/6 x 4/5,
or 1,010 s, if four processes share the CPUs as five did, and to about
1,270 s if halving each runner's work freed no CPU at all. Those runs and
projections predate
[#2675](https://github.com/epiphany40223/parishkit/issues/2675), which cut
the importer case to under a second, so they now err high; measure again
before changing the number of parts or carriers.

The count is twenty-nine, on eleven jobs: the second carrier is the new
partition, and the other twenty-seven stay three to a job, each with about
2% less work (27.5 shares became 28). Their count was not otherwise raised.
In the same ten runs the 267 ordinary partitions that finished took 606 to
1,488 s (95th percentile 1,366 s), at least 17% under the deadline. One
job's three partitions were killed at the deadline with 74 to 87% of their
tests done, on a runner that took 176 s to collect against 112 to 119 s on
that run's other slow runners. They would have needed about 2,100 to
2,400 s, which thirty-one partitions would not have brought under the
deadline either.

That is eleven of the account's twenty concurrent slots. Each carrier job
does about half of the baseline job one did, so the PostgreSQL group costs
about 5 to 15 more runner-minutes per full run (about 200 now), and its
longest job on a slow runner drops from job one's 31 minutes to the slowest
database job's 25 or so. As before, selection runs the whole PostgreSQL
group until a full run at twenty-nine publishes a map. When the parts near
their deadline again, refit the hints from the parts' slowest-20 durations,
and add parts while each carrier has a process to spare, or a carrier.

Twenty-nine then lost their margin
([#3365](https://github.com/epiphany40223/parishkit/issues/3365)). On
2026-12-17 one job's three partitions were killed at the deadline, all still
passing tests. The shard logs of 2026-12-13 to 17 (77 full runs, 2,280
ordinary partitions, 1,800 s each) showed:

- **The suite grew.** From 9,150 to 10,010 tests in four days. An ordinary
  partition's median went from 895 to 1,032 s and its 95th percentile from
  1,258 to 1,448 s, 80% of the deadline. The slowest to finish took 1,710 s.
- **The runner decides most.** Against the median runner, the same tests took
  0.78 times as long on the fastest twentieth, 1.36 times on the slowest
  and 1.8 times on the one where the three were killed. The three partitions
  of a job finished within a median 8% of each other.
- **One weight was far off.** The test that reads every Admin page three ways
  (`test_no_page_or_secret_form_leaks_...`) took 294 s on the median runner
  and weighed 3, so the partition that held it was usually its run's slowest,
  by up to 23%. Seven modules were each 200 to 566 s off in total. More
  partitions alone would not have shortened that partition.
- **Three at once cost each other** about a quarter: beside one other
  partition a test took 10% less time than beside two, and alone 19% less.
  Two to a job would need sixteen jobs for the same tests.
- **A job costs about 3 minutes** before and after its tests: 57 s of setup,
  95 s of collection and template (inside the deadline), 15 s of upload.

So the count became thirty-five (`quality_sharding.DATABASE_PARTITIONS`,
[thirty-three](#baseline-parts-at-their-limit-again) since #3856,
[forty-two](#sixteen-database-jobs) in full runs since #4209), on
thirteen jobs, and those weights are corrected. Replaying each test's median
on every runner measured, with the weights fitted to half of the jobs and
judged on the other half, gives for the suite of 2026-12-17:

| Partitions, jobs, weights | 95th percentile | On the slowest runner | Slowest of a run (mean) |
| --- | --- | --- | --- |
| 29, 11, as they were | 1,478 s (82%) | 2,289 s (over) | 1,525 s |
| 32, 12, as they were | 1,349 s (75%) | 2,350 s (over) | 1,471 s |
| 29, 11, corrected | 1,463 s (81%) | 2,022 s (over) | 1,457 s |
| 32, 12, corrected | 1,351 s (75%) | 1,866 s (over) | 1,369 s |
| 35, 13, corrected | 1,234 s (69%) | 1,740 s (97%) | 1,258 s |

The replay puts the old layout's 95th percentile 2% over what that day's runs
took. The two further jobs cost about 6 runner-minutes of about 200 in a full
run, and the group ends about 4 minutes sooner. It holds thirteen of the
account's twenty slots instead of eleven, each for a shorter time. A pull
request's narrowed run is planned as before: only a selection of more than
25,200 estimated seconds, three quarters of the suite, reaches the new jobs
(21,000 since [the refit of #3334](#refitting-the-hints)).

Test maps still record their count, but a map now serves a run of any count
(`quality_select.load_map`), so this change does not send every pull request
through the whole group until the next full run. A checkout from before it
refuses the new maps, and looks for an older one or runs the whole group.

Each part still collected the whole suite
([#2789](https://github.com/epiphany40223/parishkit/issues/2789)), about
48,500 tests, and then deselected five sixths of it: 219 s at the median and
318 s at the 90th percentile per part, three parts at once on each carrier.
Collection costs per test file (importing it), so the parts now hold whole
files:

- `baseline_partition` deals test files rather than nodes, heaviest first by
  their tests' baseline hints. On the suite of December 2026 (1,614 files)
  the six parts' estimates came out equal; the heaviest file was about a
  fifth of a part.
- `quality_ci baseline-split` collects the baseline once and writes each
  part's files and the count and digest of the tests they hold, bound to the
  tree digest. CI's validate job runs it beside its contract tests, for
  `combine`, when the shards run; when they skip, each `quality_ci baseline`
  makes its own split before its parts start. The carriers
  start beside validate since
  [#3334](https://github.com/epiphany40223/parishkit/issues/3334), so each
  makes its own split before its tests start: 73 to 112 s in validate's logs
  of 2026-12-16 and 17. Until then they downloaded validate's.
- A part (`--ci-baseline-split`) does not collect the other parts' test
  files, and runs only if it collected exactly the tests the split expects
  of it. Directories, `conftest.py` and support modules load as before, so
  node IDs do not change.

The receipts are unchanged: a part records the whole suite's count and digest
from the split it has just matched, and `combine` compares it with a split
from a collection of the unsplit suite on another runner, requires each
receipt to match and the shares to cover the suite exactly once. A
stale or altered split cannot pass: a carrier refuses a split made from
another tree (a test file added since is in no part's files, so every part
would skip it) or without every part, a part refuses to run tests the split
does not expect of it, and `combine`'s split would not match it. The
PostgreSQL gate compares the three splits first and names the test files that
differ; use "Re-run all jobs" then, because "Re-run failed jobs" keeps the
split of a job that passed. One change of
behavior: each test module is now imported in only one part, so a test
that passed only because another module had been imported in the same
process now fails.

Measured locally on 48,893 tests from a fresh checkout (no bytecode yet, as
on CI), the whole suite took 53 s to collect and the six parts 16 to 22 s
each: 116 s together instead of 318 s. A part still pays the shared imports
(Django and the package), and three pay `test_quality_paths`' module-level
import-closure scan, so a sixth of the files costs about a third of the
time. With bytecode already compiled it was 15 s against 2.7 to 8.5 s.
Scaled to the 275 s the parts of one carrier took to collect in CI run
47571919565, the heaviest part should collect in about 115 s and the others
in about 85 s: about 2.5 to 3 minutes off each part's run, and about two
thirds of the CPU the carriers spent collecting. If one file grows to a large share of a
part, split the file; dealing a file's nodes to several parts would bring
back its collection in each.

Each part is its own pytest process, so a setup that tests share through
`functools.cache` or a module-scoped fixture runs again in every part that
holds one of them
([#2801](https://github.com/epiphany40223/parishkit/issues/2801)). In one
full run, when parts were still dealt node by node, the package scan behind
`test_build.py`'s image-lock and reach checks took about 35 s in all four
parts, and `test_task_creators.py`'s parse about 11 s in each part that
showed it. Parts now hold whole files, which keeps each of those in one
part. `quality_sharding.BASELINE_AFFINITY` still names such groups:
`baseline_partition` counts each group's shared setup once in its part's
estimate, and keeps a group whose tests span several files in one part. A
new group belongs there only when its setup is measurably shared and
expensive. A member that names no collected test is ignored, and
`test_quality_ci` checks that each member still names a real module-level
test and that no test file belongs to two groups.

The script tests then filled one part
([#3133](https://github.com/epiphany40223/parishkit/issues/3133)). Every case
without a hint weighed 1/16 s, but each of `test_upgrade_script.py`'s 413
cases took about 1.45 s, so on 2026-12-12 its part took 1,363 to 1,513 s in
three runs while other parts took 296 to 1,045 s. In the carrier logs of 26
runs of 2026-12-08 to 2026-12-12, seventeen files took two thirds of the
baseline's time. So `quality_sharding.BASELINE_FILE_CASE_SECONDS` now gives
files of many slow cases their own seconds per case. `BASELINE_CASE_SECONDS`
still wins, and holds the few slow cases of `test_quality_select.py`, whose
other cases are quick. Every other case weighs 1/32 s.

In those runs the same files took 0.65 to 1.45 times their median, depending
on the runner; on 2026-12-05 one runner took about twice as long.
[#3129](https://github.com/epiphany40223/parishkit/issues/3129) then added 39
upgrade cases and made the others dearer. The first two green runs with them
took 3.4 and 2.9 s a case on runners 1.41 and 1.08 times slower than usual:
about 2.6 s on an ordinary one, so the file filled a part by itself. Most of
that went into starting processes: a full upgrade's case started about 1,400,
and more than half were a `cat`, `tr`, `touch`, `grep` or `mv`, or a subshell
around one, inside the stand-ins for `docker`, `date` and `sleep`.
[#3139](https://github.com/epiphany40223/parishkit/issues/3139) wrote those
parts with the shell's own commands. The same case now starts about 640, and
the whole file, each version always running beside one other process in the same
container, takes 0.53 of the time: about 1.4 s a case. Check it against green
runs. The real split projects to these slowest parts, collection included:

| Suite | Weights | Ordinary runner | 1.45 times slower | Twice as slow |
| --- | --- | --- | --- | --- |
| before #3129 | before | 1,581 s (88%) | 2,293 s (over) | 3,162 s (over) |
| before #3129 | after | 786 s (44%) | 1,139 s (63%) | 1,572 s (87%) |
| with #3129 | after | 1,235 s (69%) | 1,790 s (99%) | 2,469 s (over) |
| with #3139 | after | 813 s (45%) | 1,178 s (65%) | 1,625 s (90%) |

Add up to a fifth for parts that used to finish alone on their runner: equal
parts now share it to the end.

To measure again, take both carrier jobs' logs (`gh api
--allow-escape-sequences repos/OWNER/REPO/actions/jobs/ID/logs`) from ten or
more runs, and for each file use only those that have its present cases. A part
logs a line of dots as each file ends, or each time the line fills, so a file
took the time from the line before its first to its last.
Divide by the runner's factor, the median over all files of their time there
against their median time. Take off the file's hinted cases and its
`BASELINE_AFFINITY` setup, then divide by its other cases. Correct a rate that
is off by about 30% or 15 s in all. A file earns a rate when it takes 30 s or
more and its cases at least twice the default. A new file, or one split off a
listed file, needs its own entry: without one it weighs next to nothing.

A file stays whole, so weights cannot help once one outgrows a part, as
`test_upgrade_script.py` did until #3139. Count its processes first: the
container's `/proc/sys/kernel/ns_last_pid` before and after a case says how many
it started, and what a stand-in runs for every call costs most. If cheaper cases
aren't enough, split the file along a natural line. `test_upgrade_script.py`'s
part would pass 70% of the deadline on a runner 1.45 times slower at about
580 cases.

### Baseline parts at their limit again

On 2026-12-24 baseline part 1 took 949 to 1,755 s in ten full runs and was
stopped at its 1,800 s limit in an eleventh, in its last tests
([#3856](https://github.com/epiphany40223/parishkit/issues/3856)). It was the
slowest part of its carrier in all eleven, though it held the fewest tests.
The runner decides most: the same baseline files took 0.82 to 1.44 times
their median there. But the split was also uneven, for two reasons:

- **A group that could not be split.** `test_quality_paths.py` and
  `test_ci_affected.py` share one import-closure scan of about 32 s, so
  `BASELINE_AFFINITY` kept them in one part. Together they had grown to about
  910 s on a median runner, near a whole part, and more parts would not have
  shortened the one that held them. They are no longer a group; the scan runs
  once more.
- **Stale hints.** `test_quality_select.py` weighed 503 s and took 258, and
  some new files of slow cases weighed next to nothing. The baseline hints are
  refitted from those ten runs' carrier logs
  ([Refitting the hints](#refitting-the-hints)).

Replayed on the ten runs' medians, the six parts go from 785 to 1,146 s to 925
to 1,008 s. `test_ci_affected.py`, at about 670 s, was then the largest file,
and no number of parts makes the slowest one shorter than its largest file.

[#3864](https://github.com/epiphany40223/parishkit/issues/3864) made that file
scan the checkout once instead of in nearly every case: 29 s instead of 190 on
a developer's machine. Its rate went from 1.4 to 0.25 s a case, 122 s in all.
That is an estimate from one pull request run without coverage (51703665502),
rounded up:

- The file took 17.6 s there, and the import closures it shares with
  `test_quality_paths.py`, which ran before it in the same part, at most
  19.5 s: 37 s when it runs in another part.
- `test_quality_paths.py`, which does the same kind of work, took a third of
  its weight there, as the median file of 15 s or more in that job did. So the
  37 s are about 112 s on a carrier. The developer machine's ratio gives
  about 102 s.

At the old rate the file would fill one of the nine parts alone, for about
122 s, while the other eight take 655 s each on a median runner. At the new one
all nine take about 596 s, before each part's start of about 19 s. The
largest file is now `test_upgrade_script.py`, at about 460 s. Refit the rate
from carrier logs once there are some.

The split itself had grown too: 89 to 147 s on each carrier, before any part
starts. Weighing the files takes about 3 s of it. The rest is one pytest
process compiling and importing 1,900 test files from a fresh checkout, while
the carrier's other CPUs are almost idle. So a carrier now collects the
database tests, the browser tests and everything else in three processes at
once (`quality_ci.carrier_collection`). On a developer's machine that took
33 s instead of 66 for the 71,520 tests under `tests/stewardship`, with the
same node IDs; CI's time shows in each carrier's `Split ... baseline tests`
line. `validate`'s split, and those of the two jobs that run the suite when the
shards skip, still come from one collection of the whole suite. The
`stewardship-postgresql` gate and `combine` compare the carriers' with
`validate`'s, so a test that only one way of collecting finds fails the run.

Even at that, the slowest of six even parts would have passed 80% of the limit
on that day's slowest runner. So job 3 of the thirteen became a third carrier
(`quality_sharding.BASELINE_CARRIERS`), with nine parts
(`quality_ci.BASELINE_PARTS`), three a carrier as before, thirty-three
partitions instead of thirty-five, and three quarters of a database share on
each carrier instead of half (`quality_sharding.FIRST_SHARE`). Replayed on
eight full runs of that day, in seconds on a median runner, fixed costs
included but not the faster split:

| Layout | Baseline parts | Carriers' database run | Ordinary partitions | Longest | Machine minutes |
| --- | --- | --- | --- | --- | --- |
| 13 jobs, 2 carriers, six parts, as they were | 810-1,204 | 528-542 | 839-978 | 1,309 | 231 |
| 13 jobs, 2 carriers, six parts, new hints | 969-1,083 | 528-542 | 839-978 | 1,188 | 228 |
| 13 jobs, 3 carriers, six parts, new hints | 969-1,083 | 764-833 | 902-1,051 | 1,188 | 240 |
| **13 jobs, 3 carriers, nine parts, new hints** | 617-710 | 764-833 | 902-1,051 | 1,051 | 229 |
| 14 jobs, 3 carriers, nine parts, new hints | 617-710 | 691-750 | 864-988 | 988 | 228 |

The day's slowest runners took 1.46 times the median runner's time. If they
still do, with as many processes beside each other, the slowest part takes
about 1,040 s there, and up to 1,160 s as the model came out 5 to 12% low for
part 1: 58 to 65% of the limit, where it was stopped at 100%.

The ordinary partitions pay for the carrier. On such a runner the slowest
takes about 1,460 to 1,530 s, up to 85% of the limit, and a runner about 1.7
times slower than the median one would reach it, where it took 1.84 times
before. Scaled from the 98 full runs of 2026-12-21 to 24, about 4% of full
runs would show a `report_margins` warning for one instead of 2%, and none
would be stopped. A fourteenth job would take about 60 s off the slowest, for
one more of the account's twenty slots: it is the next step, once those
warnings become regular.

A pull request's narrowed run holds one more job, for about as many machine
minutes in all, and its carriers end sooner.

### Sixteen database jobs

In the full run of 2026-12-29, nine partitions took 81 to 87% of the limit, and
four had been stopped at it since 2026-12-15 with every test still passing
([#4209](https://github.com/epiphany40223/parishkit/issues/4209)). The shard
logs of the six dispatched full runs of 2026-12-26 to 29 whose shards all
passed (78 jobs, 180 ordinary partitions) showed:

- **The suite grew.** From 10,907 database tests to 12,084 in three days, 11%,
  and from 83,048 to 91,510 in the baseline. An ordinary partition's median went
  from 1,054 s in the first four runs to 1,187 s in the last two, although
  [#4125](https://github.com/epiphany40223/parishkit/issues/4125) had made
  emptying the tables cheaper in between.
- **The runner decides most.** Against the median runner, the same tests took
  0.71 times as long on the fastest, 1.34 times at the 90th percentile, 1.40 at
  the 95th and 1.50 on the slowest. With so many jobs in a run, most full runs
  meet a runner of the slowest tenth. These six runs were chosen because every
  shard passed, so they flatter: of 1,191 shards of saved red or repeated runs,
  0.8% took over 1.6 times their run's median, at most 1.83.
- **Stale hints** cost less: one baseline part took 1,631 s, and the slowest
  ordinary partition was 5% longer than with fitted hints.

The hints are refitted from the two runs since #4125 (52342232694 and
52448820152), and a full run's count became forty-two, on sixteen jobs. Replayed on
those two runs, in seconds on a median runner:

| Partitions, jobs, hints | Slowest ordinary partition | 1.40 times slower | 1.50 times slower | Longest job | Machine minutes |
| --- | --- | --- | --- | --- | --- |
| 33, 13, as they were | 1,301 | 1,821 (over) | 1,951 (over) | 1,301 | 272 |
| 33, 13, new hints | 1,255 | 1,756 (98%) | 1,882 (over) | 1,255 | 265 |
| 36, 14, new hints | 1,138 | 1,593 (89%) | 1,707 (95%) | 1,138 | 267 |
| 39, 15, new hints | 1,081 | 1,513 (84%) | 1,621 (90%) | 1,081 | 271 |
| **42, 16, new hints** | 989 | 1,385 (77%) | 1,484 (82%) | 996 | 274 |

Fitted on one of the two runs and replayed on the other, the slowest ordinary
partition of the forty-two took 1,011 and 989 s, and the longest baseline part
1,000 and 1,059 s. Sixteen jobs are the fewest that stay under 80% on a runner
1.40 times slower, and one about 1.7 times slower would still finish. They take
about as many machine minutes as thirteen did, but sixteen of the account's
twenty slots. A full run does not end later for it, since its browser jobs end
last. That is as far as the count goes: at 20% more tests a shard would be lost
in about one full run of nine, so next, make tests cheaper. The baseline keeps
its nine parts, now 769 to 891 s against the limit; if they warn, split
`test_upgrade_script.py`, the largest file. `SHARD_TIMEOUT` stays, because a
longer limit would only hide the growth.

**A pull request keeps thirty-three partitions on thirteen jobs**
(`quality_sharding.PULL_REQUEST_PARTITIONS`). Since
[#4088](https://github.com/epiphany40223/parishkit/issues/4088) it measures no
coverage and its shards take 0.71 of the time, so it does not come near the
limit. With sixteen it would have 24 jobs for the twenty slots: simulated, it
would end about 3 minutes later alone, and about 10 with a second pull request
beside it. `decide` makes the plan from the kind of run
(`quality_sharding.database_plan`), the shard matrix is that plan, and the
`stewardship-postgresql` gate has each kind's own written down: a run planned
with a job too few, or as the other kind, fails there although every shard that
ran is green. Every dispatched run, the nightly one and a release's among them,
has forty-two.

### Cheaper database tests

[#3367](https://github.com/epiphany40223/parishkit/issues/3367) took the
largest costs whose cause was clear out of the database tests. The total of
each test's median over four full runs of 2026-12-17 was 28,110 s: 16,698 in
the tests, 7,437 in their setup and 3,975 in their teardown.

- **JIT is off in the test databases** (`settings.database_test`). PostgreSQL
  forgets a table's size when a flush truncates it and guesses until the next
  `ANALYZE`, so it compiled small queries on every call: 25 ms instead of 0.6
  for the ministry leader scope, which every Admin request reads. The compiler
  changes how long a query takes, never its result or its plan. Tests that
  time a parish-sized population, or check that the product turns JIT off,
  turn it on again with the `jit_on` fixture.
- **A login's grants are one message** (`role_grants.grant_runtime`), not
  about a hundred: 15 ms instead of 53, about 25,000 times in the suite.
- **The test that reads every Admin page** is three, one for each way a page
  is printed, so they can run in different partitions. Each finds the pages
  from the links by itself and makes every check. Its commands share one
  login, which had cost almost as much as the pages. Under CI's coverage
  measurement the whole took 223 s locally, and a part takes 45 to 50 s with
  its setup.
- **Cases that each built a campaign to check one refused value** are a loop
  in one test, in six modules. The loop names the case that fails. Do this only
  where a case leaves nothing behind: a refused value, or a change rolled back.

In a random sample of 130 tests, run locally, about 275 s without its database
creation, JIT had compiled for 13 s and the grants took 11 s less. The sample's
wall clock varied more than that from run to run, so measure a change here by
what it replaces, not by a run's time. The longest database test is now the
closure one, hinted at 182 s since #3334; the longest test of all is a 214 s
baseline case.

[#4125](https://github.com/epiphany40223/parishkit/issues/4125) took on the
teardown: only
[the tables that hold rows](stewardship-database-tests.md#emptying-the-tables-after-a-test)
are emptied. On a developer's Mac that took 13 ms a test instead of 137, but CI's
machines gain more. In the full trial run 52288257261, which also checked every
flush, the teardown of 11,705 tests took 2,415 s. In six runs before it, it took
4,413 to 5,384 s, always 16 to 17.5 % of the time of set-up and tests; in the trial
it was 8 %. At the trial's speed that is about 2,700 s, or 15 machine minutes a
run. Compare the shares, not a run's total: the trial had slow machines, and its
396 tests that never flush were slower by the same factor as the others. Without
coverage measurement about 12 to 14 minutes should remain: the teardown is mostly
PostgreSQL's work, so it hardly gets shorter. No run has had both yet.

### Refitting the hints

After #3365 and #3374 the scheduling hints in `quality_sharding` no longer
matched the tests
([#3334](https://github.com/epiphany40223/parishkit/issues/3334)). Most
database tests had become cheaper, a few much dearer, and one new baseline
case, `test_real_tree_src_change_narrows_unless_beside_the_helper`, took
214 s at a weight of 1/32 s, so the baseline part that held
`test_quality_select.py` was the slowest in seven of eleven full database
runs, by 1.6 to 7 minutes, and the carriers ended last in most of them. Both
kinds of hint were
refitted. Hints only move tests between partitions and parts; every test
still runs in exactly one of them.

To measure again, pick three or four recent dispatched full runs (`jobs=all`)
whose `stewardship-postgresql-shard` jobs all succeeded, with the present test
costs. A pull request's run measures no coverage since
[#4088](https://github.com/epiphany40223/parishkit/issues/4088), so its times
are not comparable, and the tool refuses it (a run whose failed jobs were re-run and then passed counts: the tool
reads only its latest attempt), and run
`python -m parishkit.stewardship.quality_database_hints RUN_ID ...`
([#3400](https://github.com/epiphany40223/parishkit/issues/3400); add
`--cache DIR` to keep the logs for a rerun). Run it from the checkout, with a
`gh` that has `--allow-escape-sequences`. It fetches the shard logs with
`gh`, divides out each runner's speed (its factor is the median, over its
database tests, of each one's seconds against its own median, taken in turn
until both settle; a carrier's baseline files get the same factor), and
applies the rule of #2739 (off by more than about 30% or 15 s):

- **Database tests**, from each test's `CI_PROGRESS ... END ... elapsed=`
  seconds less each partition's first test (it pays the schema):
  `SLOW_TEST_SECONDS` and `CASE_SECONDS` at their tests' mean, rounded up,
  plus any function of 15 s or more off its present weight;
  `MODULE_SECONDS` for each module whose other tests are off by 30 s and
  30% in all (less its share of a `SNAPSHOT_AFFINITY` group's build); and
  `DEFAULT_SECONDS` at the mean of the tests left.
- **Baseline**, from each file's seconds on its part's progress lines and
  each case's setup, call and teardown in the parts' slowest-20 lists:
  `BASELINE_CASE_SECONDS` (plus cases of 15 s or more in files without a
  rate), `BASELINE_FILE_CASE_SECONDS` (plus files off by 15 s or more), a
  `BASELINE_AFFINITY` setup that is off, and `BASELINE_DEFAULT_SECONDS` at
  the remaining cases' average. A `BASELINE_AFFINITY` group's files keep
  their rates, so its proposed setup also takes their error against those
  rates: it is not the setup's own cost.

It prints the changes as diff lines, never editing a file, then each job's
replayed seconds with the present and the proposed hints, and the slowest
job when fitted on all runs but one and replayed on the one left out, so
that the replay does not only flatter the fit. Apply the changes only when
that check improves. Hinted baseline cases that no slowest-20 list names
are printed as candidates for removal (a case that became fast keeps its
old hint otherwise). It replays on the tests the logs name, with stand-in
names for the baseline cases outside the slowest lists. When the estimates'
total moves, scale `SELECTED_PARTITION_SECONDS` by the ratio it prints, so
a small selection keeps its jobs (a large one can move by one, as its
estimate moves nearer its real seconds).

The refit of #3334 took the database hints from the four full database runs
after #3374
(pull request runs 50174846217, 50248285981, 50283953380 and 50283975350)
and the baseline hints from the carriers of those and seven earlier runs of
2026-12-17 and 18. The tests' estimates came to 28,300 s instead of 33,900,
close to what they take on a median runner, so `SELECTED_PARTITION_SECONDS`
went from 900 to 750. Replayed on those four runs' medians, in seconds of
work on a median runner (each job also spends about 70 s setting up and
uploading):

| Job | Before | After |
| --- | --- | --- |
| 1 (carrier: partition 1, baseline parts 1, 3, 5) | 1,172 | 1,015 |
| 2 (carrier: partition 2, baseline parts 2, 4, 6) | 1,150 | 1,001 |
| 3 (partitions 3 to 5) | 978 | 896 |
| 4 | 1,009 | 889 |
| 5 | 1,027 | 969 |
| 6 | 801 | 947 |
| 7 | 914 | 927 |
| 8 | 838 | 917 |
| 9 | 889 | 902 |
| 10 | 894 | 915 |
| 11 | 937 | 931 |
| 12 | 910 | 893 |
| 13 | 935 | 951 |

The baseline parts went from 781 to 1,172 s to 955 to 1,015 s, and the
ordinary partitions from 715 to 1,027 s to 826 to 969 s. Fitted on three of
the runs and replayed on the fourth, the slowest job came down from 1,172 to
1,251 s to 1,015 to 1,059 s: about 2.7 minutes off the database group's
wall clock on average, before the runners' own differences. The carriers then
ended last by under a minute, and their baseline parts well after their
database partitions, at half a share. Since
[#3856](#baseline-parts-at-their-limit-again) the ordinary partitions ended
last, and on a carrier its database partition; with
[sixteen jobs](#sixteen-database-jobs) all end about together, and a carrier's
baseline parts after its database partition again.

[#4209](#sixteen-database-jobs) refitted both kinds from only two runs, since
older ones had the dearer teardown. The estimates came to 37,200 s instead of
33,800, so `SELECTED_PARTITION_SECONDS` went from 750 to 830. With so few runs
the tool found the runners more alike than they are (each test's median lay
halfway between its two times), so the projections above solve for the
runners' speeds and the tests' times in turn until both settle, as the tool
does since #4411. Rates below twice the default are left out, as a test
requires.

[#4411](https://github.com/epiphany40223/parishkit/issues/4411) looked again a
day later, at the three full runs that had forty-two partitions (52586885978,
52687476620 and 52771100757), and first had to correct the tool. It took a
carrier's speed from its baseline files, but heavy files often keep their
carrier from run to run: the third carrier's runner was slow in all three runs,
and the heavy files that were on it each time looked slow, not the runner. The
carrier's database tests, which other runners measured too, tell the two apart. In those three runs and in ten pull
requests' the files followed them closely (a correlation of 0.98 and 0.97),
with somewhat more of a spread. Name the oldest run first: the tool divides a
file's seconds by the number of cases it had in the last run named.

Only the baseline hints were changed. Replayed in seconds on a median runner,
fixed costs included, the longest job of each plan is:

| Plan | Before | Baseline hints refitted | The tool's whole proposal |
| --- | --- | --- | --- |
| Full run, 42 partitions, 16 jobs | 1,016 | **981** | 970 |
| Pull request, 33 partitions, 13 jobs | 936 | **936** | 982 |

- **Baseline parts** ended after 783 to 1,016 s in a full run, and now after
  877 to 981. That is on the runs they were fitted to; fitted on two of the runs
  and replayed on the third, the longest part got 37 s shorter for two of them
  and 11 s longer for the other.
- **The database hints stay.** One replay is partly luck, since a few tests more
  or less deal the rest anew. On 60 suites that each lacked another 1% of the
  tests, the refitted ones took the longest ordinary partition from 991 to
  979 s on average in a full run, and from 950 to 959 in a pull request (on the
  medians of ten pull requests' runs of 2026-12-30). A tighter rule, with 538
  changed hints instead of 28, took off 26 and 4 s on 20 such suites: too little
  for so many hints to keep up.
- **The runner decides the rest.** The same tests took 0.76 to 1.41 times as
  long as on the median runner in the full runs (48 jobs), and 0.75 to 1.41
  times in the pull requests' (130). Even with every test's own seconds as its
  hint, a pull request's longest partition would take about 50 s less.
- **The limit.** The longest ordinary partition of a full run takes 54% of
  `SHARD_TIMEOUT` on a median runner, 71% on one of the slowest twentieth
  (1.32) and 76% on the slowest of the 48. The longest any took was
  1,382 s, 77%.

### What the coverage gate does

Every run of all database tests ends in `stewardship-postgresql`, which
downloads the partitions' evidence (42, a pull request's 33) after the last
shard. A full run then
runs `quality_ci combine`: it proves that every test ran, then applies the
coverage floors and writes the test map. A pull request measures no coverage
([#4088](https://github.com/epiphany40223/parishkit/issues/4088)) and runs
`quality_ci account`, which is the first half of `combine`, the same code:

- there is exactly one receipt for each of the run's partitions;
- each receipt has the expected count, schema and place of the baseline
  parts, and was made from this same source tree;
- each partition's `tests.json` has the digest its receipt names, and holds
  this job's own collection of the database tests, with exactly the
  partition's share of it selected and completed;
- each of the nine baseline parts ran its whole share of `validate`'s split
  once, and the shares cover the whole baseline;
- every partition is of the run's kind: `combine` refuses one without
  coverage, so release evidence stays measured, and `account` one with it;
  both refuse a selected one.

Without coverage the partitions no longer show that their measured files
belong to the checkout, and nothing checks the floors; both need the
measurement itself. Two more kinds of fault pass a pull request and fail the
next full run, so look for them when only the full run fails: a test that
imports the package from another place, such as a built archive, whose
measured path `combine` refuses with no more than a `ValueError`
(`coverage_paused` in `tests/stewardship/host/test_check_host.py` avoids it),
and a test whose upper time limit holds only without the tracer, which makes
tests take about 1.3 to 1.4 times as long. The same database tests took 0.71 and 0.76 of the time
in two unmeasured runs, against eight measured ones.

What makes a run measure is its event, not its branch: every dispatch with
`jobs=all`, on `main`, a tag or any branch, measures. A pull request never
does, whatever its labels (`ci: all-engines` and `ci: all-database` choose
tests, not measurement) and whatever its branch, a release train's
included. There is no merge queue, and the gate would fail for its event.
"Re-run failed jobs" adds the new receipts to those the passed jobs left, and
the checks above hold for them together.

The rest of this section describes `combine`. It
was usually the last job of a pull request to end
([#3334](https://github.com/epiphany40223/parishkit/issues/3334)). In the 93
pull request runs of 2026-12-14 to 17 that combined coverage, it took a
median of 316 s (90th percentile 373 s), and the five dispatched full runs a
median of 265 s:

| Step | Median |
| --- | --- |
| Check out, set up Python, install | 33 s |
| Download the evidence (0.9 GB) | 8 s |
| `quality_ci combine` | 255 s (90th percentile 312 s) |
| Keep the report and the map | 2 s |

`combine`'s own time, on the evidence of one full run (4 CPUs, 67 million
recorded arcs, one for each line transition of each test):

| Part | Before | Now |
| --- | --- | --- |
| Collect the non-database tests | 58 s (75 to 110 s in CI) | none: `validate`'s split |
| Collect the database tests | 22 s | 25 s, beside the next line |
| Check the receipts, read and merge the arcs | 55 s | 19 s |
| Coverage's JSON report | 29 s | 10 s |
| The test map | 67 s | 10 s |
| All | 241 s | 48 s |

- **The floors need no contexts.** Coverage's own merge copies every arc of
  every test into one 3 GB file, and the report then reads all of it.
  `read_arcs` takes each file's distinct arcs (`CoverageData.arcs`) instead,
  about 260,000 in all.
- **The map needs no merge.** `quality_select.file_contexts` asks each
  partition's file which tests ran which source file, so SQLite does the work
  that Python did row by row.
- **`validate` already collects the non-database suite**, in every run and
  apart from the carriers, so it keeps its split as an artifact and `combine`
  reads that. The split is bound to the tree digest, and a missing or
  different one fails the gate. The database tests are still collected here.

On that evidence the report and the map were the same, byte for byte but for
the report's time stamp, as CI's own and as the earlier code's. With the arcs
of 43 files removed, both failed the branch floor at the same percentages.
The partitions' artifacts did not change.

### Deadline margin warnings

Each retune above came after a child was killed at the deadline, and the
warning signs were in green runs first: a baseline part took 1,790 s of
1,800 s in a passing run on 2026-12-04, before one failed. So each packed
job now reports how much of its deadline every child used. Each shard
records its database run's and its baseline parts' elapsed seconds in
`timings.json` beside its receipt. Once its partitions finish, `quality_ci
job` prints a GitHub Actions `::warning::` annotation for every child that
used at least `MARGIN_WARNING_FRACTION` (80%, 1,440 s) of `SHARD_TIMEOUT`,
naming the job, the child, its seconds, the limit, the share and the runner,
and adds a margin table for all its children to the job summary. The
warning never fails the job; a child stopped at its deadline fails as before
and has no row. When a warning appears, treat it as the retune signal the
sections above describe (more partitions, parts or carriers, or refit
hints), before a slower runner turns it into a failure. Since
[#4088](https://github.com/epiphany40223/parishkit/issues/4088) only full runs
come near the limit, about one a night: read their job summaries.

### Migrated template database

Every partition's pytest session used to create and migrate its own empty
test database
([#2534](https://github.com/epiphany40223/parishkit/issues/2534)). In the
full run measured in
[#2526](https://github.com/epiphany40223/parishkit/issues/2526) that took
84 to 156 s per partition, about 11% of each job, with the three migrates on
a runner competing for its CPUs. Almost all of it is Django rebuilding its
migration state in Python: locally the migrate took about 34 s, of which
about 1.8 s was PostgreSQL running statements. Coverage tracing added about
15 s more locally (46 s against 31 to 33 s). Running the migrate without
coverage is not an option on its own: it is the only code that imports most
migration modules, about 21,700 of the scope's measured lines.

So each job migrates once, and every partition gets an exact copy
(`parishkit.stewardship.quality_template`):

- `quality_ci job` starts its partitions first, so their collection overlaps
  the migrate. Each session waits for a file the job writes once every
  cluster is up (`PARISHKIT_TEST_DATABASE_READY`). It waits after
  collection and before its first test (the database conftest's
  `pytest_collection_finish`), so no test runs before its cluster exists,
  whether or not it uses a database fixture, and the wait is outside every
  test's stack-dump timer.
- Meanwhile the job starts a template cluster on a fresh Docker volume and,
  in a child process, calls the same `setup_databases` that pytest-django's
  `django_db_setup` calls, so the template is migrated from an empty cluster
  in every job. It labels the migrated database with a digest of every
  migration input: every file in the imported `parishkit` package (frozen
  SQL, Django migration modules, the schema baseline, models, settings) and
  every installed distribution's version. It then stops the cluster and
  checks that PostgreSQL shut down cleanly (the container's exit code is 0);
  a cluster docker had to kill is never copied.
- Each partition's cluster starts in its own 2 GiB tmpfs from a byte-for-byte
  copy of the template's data directory. The job checks that each copy
  carries the label.
- The database conftest overrides pytest-django's `django_db_keepdb`: a
  session keeps the database only if its label equals the digest of the tree
  it runs, and it clears the label first. Django's no-op migrate then
  confirms nothing is pending, and the fresh-install sentinels check the
  copied migration as before.

The copy is physical because a logical one is not faithful. A database
restored with `pg_dump` and `pg_restore` deparses some CHECK constraints and
trigger conditions differently, drops explicit owner ACLs and loses
dropped-column slots, so `test_fresh_schema_matches_verified_baseline` fails
on it. `CREATE DATABASE ... TEMPLATE` would be exact, but partitions never
share a cluster.

A database is never used stale or twice. The digest covers the whole package
and every installed version, and only the job that built a template releases
its sessions; local runs never take this path. Any
mismatch, a missing label or any error leaves pytest-django's normal path,
which drops the database and migrates from scratch. If the template cannot be
pulled, started, migrated or cleanly stopped, or a copy does not start or
lacks the label, that partition's cluster starts empty, as the workflow's
service containers did, and migrates itself; an unusable template's last
log lines are printed first. The whole template path, every copy's start
included, has six minutes (`TEMPLATE_SECONDS`); past that the template is
dropped and the remaining clusters start empty. Every step has its own
limit too, so `provide` has a worst case below the partitions' wait for it
(`READY_WAIT_SECONDS`), which is below the shard deadline and the job's
`timeout-minutes`; `test_quality_template.py` pins that order. Only a
cluster that cannot start even empty fails the job, after its partitions
are stopped. A failed partition's cluster log ends the job log, as the
services' logs did.

Every container and the template volume carry the job's run id in their
names and a label: the workflow run, matrix job and attempt in GitHub
Actions, a random token in a local `quality_ci job`. The job removes only
containers with its own label, so two runs on one host never remove each
other's clusters.

Locally, the first test's setup took 1.3 s with coverage on a copied
template, against 46 s for a migrate; the template's own migrate took about
33 s, and starting and stopping the template and starting a copy about 4 s
more. Migrations still run from scratch in every run. The template is
migrated from an empty cluster in every job, and
`test_fresh_schema_matches_verified_baseline` and the fresh-install
sentinels check that migration's byte-for-byte copy. The tests that build
their own databases do not change: `test_upgrade_parity_postgresql.py`
(previous release, upgrade and a fresh install), the users-swap closure
steps in `test_users_swap_postgresql.py`, and the container scenarios of
`stewardship-compose-core` (`test_database_provisioning_container.py`).

## Transient infrastructure failures

Hosted runners occasionally fail a dependency install with "no matching
distribution" for a pin that exists on PyPI, or with "Connection broken:
IncompleteRead". Every CI pip install therefore goes through
`tools/ci-pip-install.sh`, which adds pip's own `--retries 5 --timeout 60` and
retries the whole install up to three times, 20 seconds apart. A genuine
resolution conflict fails every attempt and still fails the job. Changing the
wrapper runs every job group, like changing `ci.yml` outside Sync's jobs.

Two more losses from fetching get another try
([#4209](https://github.com/epiphany40223/parishkit/issues/4209)). A test is
never repeated by itself, and a fetch that keeps failing still fails the job:

- **Ubuntu packages.** After a package's update, some of a mirror's servers can
  lack its new version for hours, on and off, while the lists already name it,
  and the install answers 404 (five times on 2026-12-16, each seconds after a
  fresh `apt-get update`). Another try may reach a server that has it, so
  `tools/ci-apt-install.sh` runs `apt-get update` and `install` together, up to
  five times, 20 seconds apart; packages already fetched are kept. Every
  workflow step that installs packages uses it. `sync-process` starts in a
  bare Ubuntu image, so it checks out twice: first without git, for the script,
  then with the git the script installed.
- **Checkout.** On 2026-12-18 five shards of one run could not reach GitHub,
  which cost 126 machine minutes. In the database and browser jobs, where a
  repeat costs most, a second checkout runs 90 seconds after a first that did
  not succeed within 5 minutes. The pause matters: that failure lasted about
  two and a half minutes, and the action's own tries give up after 40 seconds.
  Only the first may fail without failing the job, so no job goes on without its
  files.

One check installs LibreOffice from Ubuntu's mirror, to save a campaign
archive again with it, and so has a workflow of its own,
`archive-libreoffice.yml`
([#3564](https://github.com/epiphany40223/parishkit/issues/3564)). It runs
when a pull request changes the archive's code, its test or the lock that pins
openpyxl, or on demand, so a slow mirror holds up no other pull request and no
release. It is no required check, and `pr-ready`, which reads only `ci.yml`'s
run, does not see it: before merging such a pull request, look at the check
itself. When only the mirror failed, use "Re-run failed jobs".

Browser assertions that follow a navigation, a disclosure or a script render
use the auto-waiting `visible()` helper in `tests/stewardship/browser/waits.py`
(Playwright's `expect(...).to_be_visible()`), not an immediate
`assert locator.is_visible()`, which raced on slower engines. A check that an
element is hidden right after a click, fill, clock advance or script update
uses the matching `hidden()` helper (`expect(...).to_be_hidden()`), because
the script that hides it can lag the same way. Initial-state checks right
after a navigation, and negative checks that prove an element never shows,
stay immediate.

## Measured bottlenecks

The successful PR #47 merge-group run `35243208902` measured PostgreSQL partition
execution at 789–1,175 seconds, Firefox at 712 seconds, WebKit at 310 seconds,
Chromium at 257 seconds, and the credential-free baseline at 132 seconds.
Dependencies took about 25 seconds per PostgreSQL runner; database initialization
took 11–26 seconds. Test execution, not package installation, dominates.

A focused nine-case weekly manual-report profile on September 17, 2026 took
52.47 seconds with profiling overhead: one fresh database/migration setup took
23.38 seconds, SQL execution 15.64 seconds across the run, and nine teardown
flushes 3.74 seconds. These nested times overlap and must not be added. The
profile is diagnostic, not a CI performance comparison or acceptance receipt.

Firefox's per-test startup repeatedly took about 2.5 seconds in CI. Browser
process creation was deliberately repeated for all engines after a known WebKit
hang when reusing a process across the 64th scenario. That specific workaround
does not establish a need to restart Chromium and Firefox for every scenario.

## First bounded optimizations

- Reuse Chromium and Firefox processes for an engine's run, while every scenario
  retains a fresh context for cookies, storage, routes and clocks. Leaked
  contexts fail the fixture and are closed before another scenario. Mixed-engine
  local runs release the cache before WebKit to avoid nested synchronous driver
  loops. WebKit retains its fresh driver and process for every case.
- Put only each disposable PostgreSQL CI service's data directory on bounded
  2 GiB tmpfs. Keep normal SQL transactions, fsync, constraints and role checks;
  do not relax database semantics or change application/deployment storage.
  Container persistence checks remain in the separate Compose suite using its
  real durable storage. Each partition already owns a fresh isolated service.
- Cancel superseded PR heads, retaining every current-head test and coverage
  check. No selectors, assertions or required check names are removed.

Measure the resulting GitHub jobs before claiming a speedup. Do not substitute a
longer timeout for a performance fix, share mutable database rows/roles between
concurrent cases, or lower a coverage floor to reduce elapsed time. Pull
requests leave the measurement to full runs, which every release needs
([what the gate checks](#what-the-coverage-gate-does)); nothing else may drop
it.

## Relevance and repeated-bootstrap audit

Retain a test when it protects ParishKit behavior, a required integration
assumption, or a documented dependency regression. Do not add tests merely to
prove a dependency implements its documented primitives. Review expensive
end-to-end parameter matrices for cases that can exercise the same ParishKit
decision through a cheaper layer; preserve representative real-service paths.

The initial sample covers storage/session guards, cryptographic envelopes,
fresh-schema contracts, browser fixtures, and the slow report/setup-disposal
cases. The storage guards and cryptographic tests exercise ParishKit's own
constraints, key-purpose separation and context binding, not PostgreSQL or AES
correctness. Fresh-schema comparisons protect our separately maintained SQL
baseline against our model declarations; they are not upgrade tests. Real
worker-disposal waits verify lease ownership and safe cancellation. None of
these should be deleted merely because a dependency is involved.

Further candidates are repeated creation of identical configuration/source
fixtures, unnecessary database access in validation-only tests, and repeated
application bootstrap within parameter matrices. Shared infrastructure must
preserve fresh mutable state, exact-role admission, genuine commit boundaries,
and concurrent-race tests. The whole-suite relevance audit remains in progress;
no wholesale removal or bootstrap caching is claimed by this first optimization.

### Follow-up measurements and grouping

The PR #48 run `35284928521` completed all Chromium and Firefox scenarios:
their test steps took 99 and 232 seconds, respectively, versus 257 and 712 in
the earlier run. These are observed CI comparisons, not controlled benchmarks;
the suite also gained five scenarios. WebKit keeps its documented workaround.

The setup wizard's five public pages now run as one authenticated journey,
retaining every page's save/revisit/passive-session assertion and adding a final
check that all five saved drafts coexist. This eliminates four repeated
configuration bootstraps, OAuth logins and database flushes. Separate pure-form
tests still cover individual input cases. On the same disposable local database,
the focused before/after commands took 14.46 and 12.15 seconds including fresh
schema setup. Five test nodes became one journey; no page case was removed.

Code-generation validation now controls the sampler to verify our alphabet,
length and rehearsal-prefix wiring, instead of assuming 1,000 random samples
never collide. The real-database allocation test still forces a collision and
verifies our retry and reservation behavior. No material timing gain is claimed
for this relevance correction.

CI had three complete baseline executions: standalone lint/validation, coverage
shard one, and image parity. Remove only the first duplicate. The mandatory
PostgreSQL gate still requires the full host baseline's successful execution and
coverage receipt; Compose still runs the complete image baseline and compares
its collection against the host. The lint/drift job retains those separate
responsibilities. Release validation uses the same disposable tmpfs service as
PR coverage, as required by the existing service-consistency test. Neither
application persistence tests nor deployment storage use this optimization.

### Compatible database fixture reuse

The next bounded maintenance increment reuses expensive setup only where the
application scenarios require the same starting state:

- All 26 financial guard cases call ParishKit's immutable SQL scalar/JSON
  function without inserting application rows. They now use rollback isolation
  rather than a committed-test flush. Expected SQL errors remain inside their
  own savepoints. A focused marker-only comparison took 15.07 seconds with
  flushes versus 9.61 seconds with rollback, including fresh schema creation;
  this is a local diagnostic, not a full-suite speedup claim.
- The 15 member field reconstruction comparisons now read one immutable source
  snapshot in a single test. Every field still compares SQL and Python source
  values and availability, with the field name included on failure.
- Four ministry authority fixture groups retain all 14 forged aggregate cases.
  Eleven cases share identical campaign prerequisites; the other three retain
  independent setup. Every rejected write still runs with the real web role in
  a separate genuine transaction, checking that no submission or ministry
  request survived. A final valid submission in each group proves failed
  attempts did not poison the baseline or session.

No shared mutable fixture crosses independent tests, no SQL authorization or
deferred-constraint semantics are weakened, and no input cases are dropped.
This maintenance does not complete additional feature tasks or release Gate 3.

A [prepared database snapshot](stewardship-database-tests.md#prepared-database-snapshots)
keeps this isolation
([#2742](https://github.com/epiphany40223/parishkit/issues/2742)). Each test
gets its own physical copy of a freshly built database under the usual name,
so nothing a test commits reaches another test. The keyed build must cover
everything the test has committed before the snapshot call: fixtures that
write rows belong inside the build, and a restore over rows its build did not
start from builds normally instead. Commit boundaries, extra connections,
worker threads and leases behave as they do on a database built in the test,
and so do advisory locks taken after the restore; a session that holds an
advisory lock, a changed setting or a temporary table when the copy is made
builds normally, because the copy closes its connection. Test roles are never
shared, because a snapshot carries no grants to them. Rollback isolation
around a shared state is still ruled out for these fixtures: they commit, and
they run workers on their own connections.

After rebasing onto PR #48's verified merge, the three affected PostgreSQL
modules passed all 81 collected tests in 65.04 seconds. Grouped case counts are
separate from collected test nodes; all original fault/field inputs are retained.

### Avoid large rejected-statement dumps

In PR #48's final run `35287511489`, shard three spent 235.08 seconds between
the runner's PostgreSQL `docker logs` command and container removal. Its log
contained individual rejected SQL statements of 8,389,913 and 1,049,469 bytes.
Shard four's corresponding interval was about 0.09 seconds with no comparable
large statement. These timestamps identify log copying, not database shutdown,
as the observed teardown bottleneck; they are not a promise of a fixed speedup.

Set only `log_min_error_statement=panic` through `POSTGRES_INITDB_ARGS` in the
disposable PR and release validation services. PostgreSQL's
[logging contract](https://www.postgresql.org/docs/18/runtime-config-logging.html#GUC-LOG-MIN-ERROR-STATEMENT)
separates this from error-message filtering: error messages, details, hints and
contexts remain at their defaults. Do not change `log_min_messages`, error
verbosity, transaction durability or deployment configuration. Pytest retains
its assertion tracebacks and client-side errors. The existing exact-service
parity test also checks this bounded setting. A one-time pinned-image probe
verified initdb accepts the setting and error messages still reach server logs;
do not add recurring tests of PostgreSQL's own logging implementation.

## Maintenance review ledger

### Round one

Session `20260917-201132-a6800c` reviewed `32d9006` against merged PR #48's
`8998542`. Both vendors completed without degradation; Codex reported no
findings. Claude reported eleven raw findings: five Medium and six Low, with
no High or Critical. All five validated Medium concerns were dispositioned:

| Concern | Disposition |
| --- | --- |
| Intro specification still requires queue CI | Updated its authoritative CI description and linked this execution policy. |
| Fault closure depends on rebinding the setup variable | Separate explicit setup selector and per-case fault argument; bind each validator using `partial`. |
| Failed rejection does not name its fault | Explicit named failure if SQL accepts the forged aggregate. Keep fail-fast after an unexpectedly committed write: continuing from a consumed baseline would manufacture misleading later results. Every successful run still executes all cases. |
| Fixture selection depends on tuple ordering | Parametrize the prerequisite selector alongside each fault tuple; selecting setup no longer depends on the first input. |
| Queue removal obscures merged-result tradeoff | Document current non-strict protection and possible concurrent-base drift. Correct the review's stronger claim: PR checkout already tests a merge result, but not every later base revision. Main CI remains. |

The four grouped authority tests pass in 18.73 seconds after these corrections,
retaining all fourteen rejected inputs and four positive controls. Ruff and
changed-document lint pass. The log-copy reduction was committed after this
round's fixed snapshot and belongs to round two's review scope. The remaining
review rounds and exact-head CI are still required before merge.

### Round two

Session `20260917-202005-b4ad42` reviewed `bca0d68` against `32d9006`, including
the log-copy reduction and every first-round correction. Both vendors completed
without degradation; Codex reported no findings. Claude reported eight raw
findings: one Medium and seven Low, with no High or Critical.

The one validated Medium concern was missing per-fault attribution when a
grouped attempt raises an unexpected exception. Add an exception note naming
that input and re-raise the original exception unchanged, preserving its type
and traceback. Expected SQL rejection and named unexpected-commit failures keep
their existing paths. No dependency or runtime behavior changed. The third
review round and final exact-head CI remain required.

### Round three and protected delivery

Session `20260917-202912-9484a0` reviewed `c7513a0` against `bca0d68`. Both
vendors completed without degradation, with no validated findings and no High
or Critical issues. Claude reported two raw Low items, one outside the changed
file set; Codex reported no findings. The corrected four grouped authority tests
passed in 17.77 seconds. All three review/fix rounds are complete and every
accepted Medium-or-higher issue is resolved.

[PR #49](https://github.com/epiphany40223/parishkit/pull/49) auto-merged at
`70797cb2531062be298c94647253c960138a073d` on September 18, 2026 at 00:49:59 UTC,
verified on refreshed `origin/main`. Exact reviewed head `c7513a0` passed all
24 jobs in run `35291396014` and DCO, without a merge-queue run. Combined
coverage is unchanged at 30,443/32,387 lines (94.00%) and 8,554/10,040 branches
(85.20%). No complete local acceptance suite was duplicated.

In that run, shard-three teardown took one second rather than the earlier
236 seconds. Its full log shrank from 9,931,809 to 391,522 bytes, retaining
normal error details. The slowest PostgreSQL job still took 19 minutes and
26 seconds: this fixes specific overhead, not the overall database-test
bottleneck. Further profiling and compatible grouping remain appropriate; no
coverage or test gate was waived. No deployment or release occurred.
