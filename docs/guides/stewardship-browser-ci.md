# Browser CI parallelization increment

[Coordinating tasks](../tasks/stewardship/overall.md#phase-3b-complete-family-flow) ·
[OPS-09 plan](../plans/stewardship/operations.md#ops-09-ci-coverage-browser-acceptance-and-release-pipeline) ·
[Quality specification](../specs/stewardship/operations/spec.md#ci-and-local-validation)

## Boundary

Branch `pr/stewardship-browser-ci` starts from PR #27's verified main merge,
`6e493657da0b48985a642ddcd38430837640e06e`, after complete merge-group CI passed.
This is an OPS-09 maintenance increment before financial forms. The owner
requested materially shorter CI delays; PR #26's browser job took 16 minutes
36 seconds, and PR #27's first run took 17 minutes 23 seconds. Its corrected
run took 14 minutes 50 seconds. All 639 browser cases passed in both PR #27 runs.

Partition CI by the actual Chromium/Firefox/WebKit fixture parameter, never by
substring test-name matching. Each test belongs to exactly one supported engine;
unknown, unowned, duplicate or partially selected cases fail the CI selector.
Retain the existing full-suite local command, fresh processes per test, normal
timeouts/skip protection, and the required `stewardship-browser` check name as
an always-running aggregate that fails on failed, missing or cancelled work.
No application behavior, database schema, dependency version, deployment or
release changes belong here. OPS-09's later release/load-test work remains open.

## Checkpoints

Later maintenance supersedes only this increment's per-test process policy:
the [test-efficiency policy](stewardship-test-efficiency.md) now reuses Chromium
and Firefox processes with isolated contexts. WebKit retains fresh processes.
The historical measurements below describe the original increment.

1. Add pure engine partitioning and an explicit opt-in pytest CI selector with
   strict complete-collection validation; preserve ordinary local behavior.
2. Run engine matrix jobs in parallel, install only their required browser,
   retain no-skips/progress diagnostics, and preserve the protected aggregate.
3. Test disjoint/exhaustive ownership, invalid/partial selection, failure/skip
   propagation and workflow gate behavior. Collect the actual complete suite
   and run every engine's selected tests locally.
4. Complete at least three dual-model review/fix rounds, then final-head and
   protected merge-group CI. Compare observed critical-path runtime without
   claiming a guaranteed speedup before measurement.

## Engine partitions (#627)

Issue #627 later split the slowest engine across CI jobs.
`quality_sharding.BROWSER_JOBS` lists the jobs, and the workflow matrix runs
one job per entry: Firefox in eighths and Chromium in sixths, two partitions of
one engine side by side in each job, and WebKit in eighths, one to a job (#4235;
[The full run](#the-full-run-4235)). Before that, Firefox ran in quarters, one
to a job (#2051), and a job ran a ninth of Chromium and then one of WebKit
(#3359; both were split less finely before, as told below).
A pull request's run tests Chromium alone (#2788; see
[Chromium-only pull requests](#chromium-only-pull-requests-2788)), so the
matrix is not written in the workflow: `decide` writes it
(`quality_browser --plan`), and `test_browser_ci.py` requires every engine's
partitions in each job list to appear exactly once. An engine's partitions
split its cases by whole test file, balanced by estimated seconds for that engine (scheduling
hints only), so module fixtures stay together. A file's estimate is its
engine's fixed seconds per file plus its seconds per case
(`BROWSER_ENGINE_SECONDS`), plus any engine-independent extra seconds recorded
for that file (`BROWSER_FILE_EXTRA_SECONDS`). `quality_browser --runs` runs a
job's partitions of one engine
[side by side](#partitions-side-by-side-4090) and those of several engines in
turn, and fails the job if any partition fails; see
[Partition budgets](#partition-budgets-1112) for the time limits of the latter. Every
partition still uses `--require-no-skips` and must return a receipt naming its
engine and partition that matches its exact selection, and
`stewardship-browser` still requires every matrix job. Before the split,
WebKit's test step took a median 22.6 minutes (job 24.0), Firefox's 14.5 (job
15.6) and Chromium's 7.8 (job 10.0); each job now runs about 15 minutes of
tests. The same change runs all four operational provider modes on one runner
(about 18 minutes), so a full run uses no more runner slots than before.

By October 2026 the halves had grown to fill their jobs: on slow runners the
`chromium:2/2 webkit:2/2` job ran 2,958 of its 3,000 test seconds, and one
WebKit half was killed at its partition budget (#1151). The suite then needed
about 3,340 seconds on WebKit, 2,130 on Chromium and 1,570 to 1,750 on
Firefox. The old estimates were about 1.7 times low for WebKit, and gave a
file no fixed cost, so the halves were also 15 to 25% out of balance. With
per-engine estimates and thirds, each paired job runs about 1,800 seconds of
tests and Firefox about 1,650, near 60% of the budget. The fourth job adds one
concurrent runner for about 33 minutes, against three for up to 50.

Firefox then outgrew its single job. In CI run 38719928786 it ran 2,343
seconds against a 1,838-second estimate, and in run 38731308882, on a runner
about 27% slower throughout, it was killed at its 3,000-second budget with
1,295 of its 1,303 cases done and no test failed (#1380). Firefox now runs in
two halves, one per job, of about 1,200 seconds each, near 40% of the budget,
so a runner even 50% slower still finishes. The same change refitted every
engine's hints to run 38719928786: `test_system_health.py`, whose fixed waits
cost about 440 seconds on every engine, had been estimated at 121. Replayed on
that run's file times, each partition's estimate fell within about 4% of its
actual time, where the Chromium and WebKit thirds had been off by up to 480
seconds. The fifth job adds one concurrent runner for about 22 minutes.

The paired thirds then filled their jobs again (#1529). In five full runs on
2026-10-17 a paired job ran 2,700 to 2,930 seconds of tests on ordinary
runners, against the 3,000-second budget, and two were killed with no test
failed: in one, Chromium took 1,219 seconds and left WebKit 1,767, which it
outran. The estimates were 1.3 to 1.5 times low on those runners, uniformly
across files, while the thirds of one engine agreed within about 7%, so the
split was balanced and the jobs were simply too full. WebKit and Chromium now
run in fifths, about 1,800 seconds of tests per job on the same runners, near
60% of the budget. The two extra jobs cost about 1.5 minutes of setup each and
shorten the paired jobs from 47 to 49 minutes to about 31. When a job's tests
near 75% of the budget again, split further rather than raising `JOB_SECONDS`.

Within a week the suite outgrew both splits (#2051). By train run 39905434294 on 2026-10-23 the tests took about 5,750 seconds on Firefox, 4,710 on Chromium and 6,590 on WebKit, against estimates 1.2 to 2.1 times low. One Firefox half ran 2,704 seconds and the other was killed at its 3,000-second budget on all four attempts, each time in a different test and with no test failed, including on quiet runners. The paired fifths ran 1,840 to 2,940 seconds, and one WebKit fifth was killed. `quality_browser_hints` refitted every hint to that run's four attempts. Replayed on the same tests, every partition's estimate is within about 7% of its actual seconds, the Firefox quarters take about 1,430 seconds each (48% of the budget) and the paired sevenths 1,580 to 1,690 (53 to 56%), so a runner 60% slower still finishes. Firefox thirds (62 to 64%) and paired sixths (61 to 64%) would already have been above 60%. The four extra jobs run the same test seconds; they add about 1.5 minutes of setup each and shorten the longest job from over 50 minutes to about 30. Split further, and refit, when a job's tests near 60% of the budget again.

In December 2026 they did (#3334). In five runs with every engine, 2026-12-16 and 17, the slowest browser job of a run took 37 to 41 minutes. The paired sevenths took about 1,680 to 1,940 seconds of tests (56 to 65% of the budget) and 2,336 (78%) on the slowest runner. An engine's suite now takes about 4,380 seconds on Chromium, 6,050 on Firefox and 8,410 on WebKit. Most of the unevenness between jobs is the runners', not the split's: with each job's own speed divided out, the Chromium quarters were within 5% of each other and the paired sevenths within 6% (one Firefox quarter was 11% over the average), while the slowest runner took about 1.7 times as long as the fastest for the same tests. No hint can even that out; only shorter jobs reduce what a slow runner adds. So the hints were refitted and the pairs split in eighths, about 1,540 to 1,690 seconds each (27 to 29 minutes a job), near the Firefox quarters' 1,500 to 1,610. The extra job costs about 1.5 runner minutes.

Two limits were near. `test_system_health.py` took about 570 seconds in every engine, most of it waiting for real 10- and 20-second polls, and was alone a whole Chromium eighth. #3380 moved those tests' page clock forward instead of waiting for the real polls, and did the same for `test_campaign_stepper.py`'s load-step polls (#3359). In full run 50236742026 `test_system_health.py` took 47 seconds on Chromium, 71 on Firefox and 91 on WebKit, and `test_campaign_stepper.py` 26 to 49 (166 to 187 before, in #3380's local runs). The other limit, at most eight partitions per engine, was only an input check in `quality_sharding` (`parse_browser_partition` and `browser_partition`); it is now one named constant, `MAX_BROWSER_PARTITIONS` (twelve), and since #3380 no file takes more than about 110 seconds on Chromium or 220 on WebKit, so none stands in the way of a finer split. The hints were refitted to full run 50236742026, where Chromium's suite took about 4,310 seconds, Firefox's 5,330 and WebKit's 8,730. The old hints still weighed `test_system_health.py` at 545 extra seconds, so its eighth ran 64 seconds of Chromium tests and the other seven filled up: the paired jobs ran 19 to 69% of the budget. Replayed on the run they were fitted to, the refitted hints put the paired eighths at 1,520 to 1,760 seconds (51 to 59%), each estimate within about 11% of its seconds. The slowest eighth was then a day or two of the suite's growth (about 60 seconds a day per paired job at December's pace) from the 60% mark, and a runner 1.7 times slower already reached the budget, so the pairs were split in ninths in the same change: 1,350 to 1,510 seconds (45 to 50%), each estimate within about 12% on the same run. The Firefox quarters stay at 1,300 to 1,410 (43 to 47%) and the pull requests' Chromium fifths at 810 to 950 (27 to 32%). The ninth paired job costs about 1.6 runner minutes per full run, and a full run's Stewardship browser jobs then held 13 of the 20 shared runner slots, against 12. Setup is not worth shortening: a job spends about 65 seconds before its tests (27 pulling the image, 25 installing the locked requirements, the rest checkout and caches) and about 15 seconds per partition collecting them, against 16 to 27 minutes of job.

By December 29 the suite took 4,900 to 5,650 seconds on Chromium, 7,790 to 9,070 on Firefox and 10,000 to 11,260 on WebKit (four full runs), and one Firefox quarter 2,521 seconds, 84% of its budget. #4235 refitted the hints to the three newest green full runs (52058745285, 52236828448 and 52448820152). Replayed on full run 52487862713, which they were not fitted to, the longest partition falls from 1,139 to 1,000 seconds for Chromium's sixths, and from 1,250 to 1,232 for Firefox in eighths; WebKit's longest eighth hardly changes (1,515 and 1,524). Chromium's longest sixth is shorter in three of the four runs, and about half a minute longer in the fourth. The rest of the unevenness is mostly the runners'. #4411 replayed the plan on the two full runs of December 30 (52687476620 and 52771100757): the longest partition was a WebKit eighth both times, 1,669 and 1,731 seconds (56 and 58% of the budget), but not the same eighth. That is just under the 60% mark, so nothing was refitted or split; WebKit is the next to need it.

Each partition logs its estimate on its `CI_BROWSER_PARTITION` line and
`CI_BROWSER_TIMING <label>: estimated N s, actual M s` when it finishes, pass
or fail (#666). Estimates are per engine, so each estimate should be close to
its actual time on a normal runner. To refresh the hints:

1. Save the logs of every `stewardship-browser-engine` job of a recent full run (not a pull request's, which has Chromium alone, three partitions to a runner; in a full run Firefox and Chromium run in pairs, so their seconds include what sharing the runner costs, and WebKit runs alone, #4235), every attempt (`gh api repos/OWNER/REPO/actions/runs/RUN/attempts/N/jobs` lists them; `gh api --allow-escape-sequences repos/OWNER/REPO/actions/jobs/ID/logs > ID.log` saves one, where a `gh` older than that option needs no option; the API sometimes answers 502, so retry). Or let the tool fetch them: `--run RUN` instead of the logs (#3400), with `--cache DIR` to keep them. `--run` needs a `gh` with `--allow-escape-sequences` and must be run from the checkout (`gh` fills in the repository from it); it skips a re-run's copies of jobs that had already succeeded.
2. Run `python -m parishkit.stewardship.quality_browser_hints *.log`. It takes each test's median `CI_PROGRESS ... END ... elapsed=` seconds across the logs, sums them per file and engine, fits each engine's fixed and per-case seconds by least squares, and records as extra seconds the files that stay more than 10 seconds (`--threshold`) above the fit on average across engines, refitting without them.
3. Paste the printed `BROWSER_ENGINE_SECONDS` and `BROWSER_FILE_EXTRA_SECONDS` into `quality_sharding`, note the source run IDs there, and rerun the tool. Its replay of `BROWSER_JOBS`, then of the pull requests' `BROWSER_PR_JOBS`, on the same tests prints each partition's estimate beside its actual seconds and each job's total (the longest partition where they run side by side) as a share of `JOB_SECONDS`. If a job is above about 60%, raise that engine's count in `BROWSER_JOBS` or `BROWSER_PR_JOBS` and rerun. The 60% are meant for the seconds as the job runs them, sharing its runner included, since that is what the budget must hold: a full run's logs since #4235 show them so, and need no correction. A partition that is to share its runner should take at most about 1,300 seconds alone (1,800 divided by the 1.4 that sharing may cost). The list needs no other change: the workflow reads both from `decide`'s plan, and `test_browser_ci.py` checks the new list covers every partition once. A count above `quality_sharding.MAX_BROWSER_PARTITIONS` also needs that constant raised (its comment says what to weigh first); the rejection cases and the split test's collection in `test_browser_ci.py` follow it. Then update the counts and replayed seconds the `BROWSER_JOBS` comment, `ci.yml`'s `stewardship-browser-engine` comment, `quality_browser.JOB_SECONDS`'s comment and this guide give.

Tests a budget kill never finished are missing from the logs, so include every attempt of a killed job. Hints change only placement and logged estimates, never which tests run.

## Chromium-only pull requests (#2788)

Stewardship's browser jobs were about 36% of all runner minutes in the CI review of 2026-12-06, and every pull request that could affect the UI ran all three engines in eleven jobs. Engine-specific breaks are real (Firefox SVG geometry, WebKit focus and Tab order, date inputs) but rare, so a pull request's run now tests Chromium alone, and every engine runs in every dispatched full run (release trains and release evidence, and the [nightly run](stewardship-test-efficiency.md#nightly-evidence) on `main`, #2787), where an engine-specific break shows within a day.

`decide`'s "Choose the browser jobs" step runs `python -m parishkit.stewardship.quality_browser --plan EVENT`, which writes two outputs from `quality_sharding.browser_jobs`: `browser_jobs`, the JSON list `stewardship-browser-engine`'s matrix expands, and `browser_engines`, the engines those jobs test. A `pull_request` run gets `BROWSER_PR_JOBS`, Chromium alone in sixths, three side by side in each of two jobs ([below](#partitions-side-by-side-4090)); every other run, every dispatch included, gets `BROWSER_JOBS`. Whether the browser jobs run at all is still the `browser` path group's decision ([path-based job skipping](stewardship-test-efficiency.md#path-based-job-skipping)), so a change that cannot affect the UI still runs no browser job.

By the hints first fitted for it, Chromium's suite (2,963 cases in CI run 47634433843) was about 5,270 seconds, so a quarter was about 1,320 seconds, 44% of `JOB_SECONDS`, and 66% on a runner 50% slower; thirds would have been about 1,760 seconds, 88% on that runner. Measured, that run's Chromium tests took 2,705 seconds in all: those hints ran about twice too high. Refitted in #2739, the hints put Chromium's suite (2,992 cases in CI run 47789334927) at about 2,560 seconds, so a quarter is about 640 seconds, 21% of `JOB_SECONDS` and 32% on a runner 50% slower, and thirds would be about 850 seconds, 43% on that runner. Run 47634433843's eleven browser jobs took about 200 runner minutes; the four Chromium quarters take about 50, so a pull request that affects the UI saves about 150 runner minutes and seven of the twenty concurrent job slots.

By 2026-12-17 the suite had grown to about 4,380 seconds, and #3334 split it in fifths. In 92 pull request runs over three days a quarter's job took a median of 18 to 19 minutes and at most 24, and the slowest quarter of a run a median of 21.6. Where the run's shards all ran, `stewardship-postgresql` still finished last, so the browser jobs held nothing up. But in 13 of the 66 complete first attempts, mostly runs whose database shards were skipped or narrowed, a browser job finished last, up to 12.6 minutes (median 5.8) after everything else. Fifths (about 880 seconds each, 15 to 17 minutes a job) end about when `stewardship-compose-core` does (median 17.6 minutes), the next job in line, so sixths would mostly wait for that one. Replayed on those 66 runs, fifths end 12 of them about 3 minutes sooner and cost each run about 1.5 runner minutes of some 340. #4090 replaced them with sixths in pairs, and #4231 put three on each runner.

A pull request that changes engine-sensitive code (date inputs, SVG geometry, focus behaviour) can ask for every engine: add the `ci: all-engines` label (`quality_sharding.ALL_ENGINES_LABEL`) and push. A run reads the label when it starts, and adding a label starts no run, so the label takes effect at the pull request's next run; a re-run of an older run does not see it. A `gh workflow run ci.yml --ref BRANCH` dispatch (`jobs=all` by default) also runs every engine. Cheaper still, `tools/stewardship-preflight.py --browsers` runs Firefox and WebKit locally in the CI image ([Local Linux Firefox and WebKit runs](#local-linux-firefox-and-webkit-runs-1156)).

`stewardship-browser`, the required check, still passes only when every planned job passed or the group was skipped on purpose. Its second step, "Require every engine outside a pull request", fails any run but a pull request's whose plan lacks an engine, so a dispatch's success always means every engine passed. Release evidence accepts only dispatched full runs (`release_evidence.is_full_run`), so a Chromium-only pull request run can never stand in for one; `test_release_evidence.py` pins that.

Sync's browser jobs follow the same rule and the same label since #3334 ([Sync's browser engines on pull requests](stewardship-test-efficiency.md#syncs-browser-engines-on-pull-requests)).

## Partitions side by side (#4090)

One pytest process drives one page at a time, so alone it leaves most of a runner's four CPUs idle. Until December 28, 2026 a pull request's Chromium ran in fifths, one to a job, five jobs of about 94 machine minutes together. #4090 made that sixths, two side by side in each of three jobs: in six runs of December 29 the three jobs took 52 to 58 machine minutes together, the tests took about 6% longer than alone, and at least 11.5 of 15.3 GB of memory stayed free. So since #4231 three sixths run side by side in each of two jobs, as the database jobs run three partitions ([PostgreSQL partition packing](stewardship-test-efficiency.md#postgresql-partition-packing)). #4235 did the same for the full run's Firefox and Chromium, two to a job ([The full run](#the-full-run-4235)). Partitions of one engine named in one job run side by side (`quality_sharding.side_by_side`); those of several engines would run in turn. The `ci: all-engines` label gives a pull request the full run's jobs.

- **Nothing shared.** Each partition has its own pytest process, page server (on a free port), browser, temporary folder and receipt. They share the checkout, which they only read, the image's one copy of their engine, its fonts, and the runner's shared memory (`--ipc=host`).
- **Log.** Each line of a partition's output starts with its name in brackets, `[chromium 1/6]`. The `CI_BROWSER_*` lines the job itself prints name the partition instead. `quality_browser_hints` reads both kinds of log.
- **Budgets.** Each partition may use the whole job budget, since none waits for another. Alone, a pull request's sixths take 860 to 1,000 seconds; 1.4 times that is at most about 1,400, and on a runner 1.7 times slower as well about 2,400, under the 3,000 of `JOB_SECONDS`. So no limit changed.
- **Failures.** A partition that fails, or is killed at its budget (with the usual report of its running and last tests), does not stop the others, which finish and report. The job then fails. When `quality_browser` itself is interrupted or gets TERM, it stops each partition's process group before it exits.
- **Rerun.** A rerun of a job runs all of its partitions again, with new receipts.
- **Memory.** The job ends with `CI_BROWSER_MEMORY lowest available A GB of T GB`, read every five seconds. Shared memory in use counts as unavailable.
- **No empty partition.** The browser tests run whole or not at all, so a pull request never narrows them. A partition without a test file would fail with "Browser partition would select no tests".

### Measuring it

Only a ready pull request's run uses these jobs: a dispatched run, on any branch, runs every engine in the full run's jobs, and a draft runs no browser job. Take two such runs of the change (its first, and the one after its next push; or rerun its browser jobs). For each run:

1. **Longest job:** the longer of the two `stewardship-browser-engine` jobs' durations, and their sum, from GitHub's own job times (the run's page, or `gh run view RUN --json jobs`); the logs do not give them.
2. **Slowdown:** save the two jobs' logs and run `python -m parishkit.stewardship.quality_browser_hints *.log`. Add the six "actual" figures and divide by 5,645, their sum when each partition had its runner to itself; then average the two runs. In full run 52487862713 the sixths were, by today's hints (#4235) and from 1/6 to 6/6, 939, 949, 1,000, 944, 957 and 856 seconds; divide each partition's figure by its own as well. In pairs their sum was 5,474 to 6,545 in seven runs of December 29, 0.97 to 1.16 times that, so compare with the pairs too. Ignore the two lines of hints the tool prints. If many browser tests were added or removed since, take the figures to divide by from a run alone of the same tree instead (step 3), with the same tool.
3. **Failures:** every failed test and every `CI_BROWSER_BUDGET_KILLED`. To learn whether a failed test passes when its engine runs alone, dispatch a branch whose `BROWSER_JOBS` names that engine's partitions one to an entry (`gh workflow run ci.yml --ref BRANCH`), and look for the same test there and in full runs of `main` from before #4235. A rerun of the job does not tell: it runs the same partitions side by side again.
4. **Memory:** the lower `CI_BROWSER_MEMORY` of the two jobs.
5. **Completeness:** one `CI_BROWSER_COMPLETE` line for each sixth, with as many cases as the first number of its `CI_BROWSER_PARTITION` line.

Go back to two on each of three runners (`BROWSER_PR_JOBS` with two sixths per entry) if any of these holds:

- the slowdown of the six together, averaged over the runs, is more than 1.4;
- the longest job takes more than 30 minutes in either run (in pairs the longest of seven runs took 24.4, on a slow runner). At a slowdown of 1.4 the heaviest sixth, 1,000 seconds alone, makes a job of about 25 minutes, so on an ordinary runner the slowdown decides first, and this rule catches a job that is slower still;
- a test fails that passes when Chromium runs alone, or a partition is killed at its budget;
- less than 4 GB of memory was available at any time, or a browser or page crashed;
- a sixth lacks its `CI_BROWSER_COMPLETE` line, or its cases differ.

One partition above 1.4 is no reason to go back: runners differ by about a quarter either way, and the three partitions of a job share one. Take a third run then, and judge the six together over all three.

Two runs show only failures that happen often. If, in the first ten pull request runs after the merge, more than one test fails by chance, go back too: it needs no other change to code or tests, only to the comments that say "three".

### The full run (#4235)

`BROWSER_JOBS` has fifteen jobs: Firefox in eighths and Chromium in sixths, two partitions of one engine side by side in each of seven jobs, and WebKit in eighths, one to a job. Everything above about jobs side by side holds for the pairs. Before #4235 there were thirteen jobs, which took 403 to 455 machine minutes together (four full runs of December 27 to 29, 2026), the longest 37 to 44 minutes.

All three engines were first tried in pairs, WebKit in tenths, and measured in two dispatched full runs of December 29, 52586885978 and 52613150012. An engine's slowdown is the sum of its partitions' seconds divided by its sum alone, the average of those four earlier runs. The paired runs had more tests than the earlier ones, so the slowdown was also taken on the tests that all six runs have:

| Engine in pairs | Alone, seconds | In pairs, seconds | Slowdown, all tests, and average | Slowdown, same tests, and average | Longest job, minutes | Lowest free memory | Failed tests |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Firefox, eighths | 8,290 (7,790 to 9,070) | 9,560 and 11,452 | 1.15 and 1.38, 1.27 | 1.11 and 1.33, 1.22 | 27 and 31 | 8.0 GB | none |
| Chromium, sixths | 5,190 (4,900 to 5,650) | 6,566 and 5,847 | 1.27 and 1.13, 1.20 | 1.23 and 1.08, 1.15 | 23 and 19 | 11.9 GB | none |
| WebKit, tenths | 10,430 (10,000 to 11,260) | 15,516 and 14,498 | 1.49 and 1.39, 1.44 | 1.45 and 1.35, 1.40 | 32 and 32 | 12.1 GB | one |

Firefox and Chromium stayed in the pairs. WebKit left them to be safe, not because it was clearly too slow: on the same tests it was right at the limit of 1.4, one of the two runs was over it, and its longest pair took 32 minutes. The failed test was a fault of the test, since corrected. The earlier runs differ among themselves by more than that margin (0.95 to 1.06). WebKit alone costs about 50 machine minutes more than in pairs.

By estimate from the four earlier runs (its tests' average, placed by today's hints, and about 100 seconds of each job outside its tests), WebKit alone takes about 187 machine minutes in eighths, 189 in ninths and 191 in tenths, and its longest job 24 to 27, 22 to 24 and 20 to 22 minutes. So eighths should cost the fewest minutes and runners, with a longest job no longer than a Firefox pair's; shorter WebKit jobs would not end a run sooner.

With the pairs' jobs as measured (149 and 157 minutes for Firefox and Chromium together) and this estimate for WebKit, a full run's browser jobs should take about 335 to 345 machine minutes, some 80 fewer than the 421 they took on average before. The longest job should take about 31 minutes. No time limit changed.

Measure the pairs again as [above](#measuring-it), with these differences. Dispatch the branch twice (`gh workflow run ci.yml --ref BRANCH`), and judge each engine by itself:

- **Slowdown.** Run the tool with `--run RUN` for one run at a time. Add an engine's "actual" figures in the lines of `BROWSER_JOBS` (not in the two last lines, which place Chromium's tests as a pull request does) and divide by its sum alone in the table. The runs alone had up to 6% fewer cases than the two measured ones, so the slowdown reads a little high (by 0.04 to 0.05 above): near the limit, count only the tests that all the runs have. Then average the two runs.
- **Completeness.** One `CI_BROWSER_COMPLETE` line for each partition, twenty-two today.

An engine leaves the pairs if, in its jobs, one of these holds: a slowdown over 1.4; a job of more than 35 minutes; a failed test, unless it also failed in a full run from before #4235, or a partition killed at its budget; less than 4 GB of memory available, or a crash; a missing or incomplete partition. After the merge the same holds if, in the first five full runs, more than one of its tests fails by chance, again without those that failed before: such a failure costs a release its evidence.

One Firefox test is known to have failed by chance with its engine alone on its runner, so it does not count: `test_family_financial.py::test_the_full_year_sentence_moves_nothing_and_is_said_once[phone-firefox]`, in run 52487862713.

To take an engine out of the pairs, name its partitions one to an entry; the others stay as they are. Firefox alone would then best run in sixths, about 1,420 seconds each (17 browser jobs in all). That is a change of `BROWSER_JOBS` and the comments and this guide that describe it, with no test to change.

## Partition budgets (#1112)

This section is about jobs whose partitions run in turn, as the full run's Chromium and WebKit did until #4235; no job does today. For the others see [above](#partitions-side-by-side-4090).

A job's partitions share a 50-minute budget (`JOB_SECONDS`), which leaves 10
minutes of the 60-minute job limit for setup and post-job steps. Each
partition reserves an equal share (25 minutes in a two-partition job), and a
partition may not run into the shares still reserved for the partitions after
it, so a slow first partition cannot starve the second. Time an earlier
partition leaves unused rolls forward to the next.

Equal shares are not proportional to need: a WebKit partition took about 1.6
times as long as its Chromium partner. So a job of both ran its
Chromium partition first and its WebKit partition last, and WebKit got its own
share plus whatever Chromium left unused.

The budget also ends 3 minutes (`RESERVE_SECONDS`) before the 60-minute job limit, counted from the job's first step, which records the start time in `BROWSER_JOB_STARTED` (#2050). On 2026-10-23 a slow Ubuntu package mirror (about 48 kB/s) stretched `playwright install --with-deps` to 25 to 42 minutes. A full 50-minute budget then outlasted the job, and GitHub cancelled it mid-test with no `CI_BROWSER_*` line. Now a slow setup shrinks the shared budget, so a slow job still ends with `CI_BROWSER_BUDGET_KILLED` and the "rerun once" rule applies. Every job logs `CI_BROWSER_JOB_BUDGET N s for K partition(s); setup used S s of the 3,600 s job limit` before its first partition.

Before #1112 one 38-minute deadline covered the whole job, and WebKit ran
first. On 2026-10-12 a slow runner took WebKit 1/2 about 1,451 seconds against
a 902-second estimate, and Chromium 1/2 was killed with the remaining 819
seconds although no test had failed. With Chromium first, a Chromium half of
about 830 seconds leaves WebKit 2,170 seconds.

A partition that runs out of its budget is killed. The child pytest records
each failed phase, and the test it last started, beside its completion receipt
as it happens, so the parent can still tell what happened after a kill (#2001):

- If no test phase had failed, the kill is most likely a slow runner, and the
  log says `CI_BROWSER_BUDGET_KILLED <label>: running <node id> after N s
  (budget M s)`, where the node id is the last test that started.
- If a test phase had already failed, the log says `CI_BROWSER_FAILED <label>:
  killed after N s when its M s partition budget (its share of the job budget)
  ran out; K test phase(s) had already failed: ...`.

Whatever happened, the log's last lines name each failed test once more, as
`CI_BROWSER_FAILED_TEST <label>: <node id>`: beside another partition, the
failure's own report can stand far above the end.

Every kill, whether the budget ran out or a cancel or interrupt reached the
job, also prints a `CI_BROWSER_KILL_REPORT <label>: <why>; killed pytest and
its process group after N s (limit M s); K test(s) had completed` block. It
lists the tests running at that moment (`running: <node id>`, or `none`) and
the last 10 completed with their seconds, so a hung test is named without a
rerun (#2355). The child pytest appends a `START <node id>` and an `END <node
id> elapsed=S` line per test to a progress sidecar beside the receipt; the
parent reads it after the kill. When `BROWSER_PROGRESS_DIR` is set (the
workflow sets it), each partition also copies that log to
`<label>.progress.log` there, and an `if: failure()` step uploads the
directory as the `browser-progress-<matrix entry>` artifact (7 days). No
per-test timeout was added: `pytest-timeout` is not a dependency, and the
child's `--ci-stack-dump=120` (`quality_browser.STACK_DUMP_SECONDS`) already
dumps a hung test's stacks into the log. It is the shards' safe dump, which
holds the GIL, not `faulthandler_timeout`'s watchdog dump that can crash
([A safe dump](stewardship-shard-watchdog.md#a-safe-dump-2688), #2697).

Both fail the job. The GitHub job summary lists the failed test node ids
first, then the budget kills with their last started test, then every other failed
partition, so the cause is visible without reading the log. The child pytest
runs in its own process group, and the kill ends the whole group, so no
orphaned Playwright driver or browser slows the next partition. The group
gets TERM, then five seconds later KILL, before pytest is reaped (#2671).

## Browser job container (#2053)

The `stewardship-browser-engine` jobs run inside the
`mcr.microsoft.com/playwright/python:v1.65.3-noble` image, pinned by its
multi-arch index digest. The image already has Chromium, Firefox and WebKit
and their OS packages. Before #2053, every job ran `playwright install
--with-deps`, which fetched about 119 MB of Ubuntu packages. On a slow mirror
(48 kB/s) that took 25 to 42 minutes of the 60-minute job limit.

- `actions/setup-python` does not run in the container: it calls
  `lsb_release`, which the image lacks, and the job failed in seconds. The
  job checks that the image's `python3` is 3.12.x and installs the locked
  requirements into a virtualenv made with the image's `virtualenv` (the
  image has no `ensurepip`, so `python -m venv` fails, and Ubuntu noble
  refuses a system-wide pip install). `actions/cache` keeps `~/.cache/pip`.
  The image has no Node, so `actions/setup-node` (npm cache) still runs, and
  `npm ci` for axe-core installs as before.
- A container job's `run` steps default to `sh`, not the runner's `bash`, so
  the job sets `defaults.run.shell: bash -e {0}` to keep the steps' bash
  features working.
- A container job's `HOME` is the runner user's directory, and Firefox
  refuses to launch as root there, so the job sets `HOME: /root` as
  Playwright's GitHub Actions guidance says.
- `python -m playwright install <engines>` stays, without `--with-deps`. It
  downloads nothing while the image's browsers match the `playwright` pin in
  `requirements/browser.txt`. `test_browser_ci.py` requires the
  image tag to match that pin, and the workflow and
  `tools/stewardship-preflight.py` to name the same digest. To upgrade
  Playwright, change all three together.
- The job runs as the image's root user, which owns the checked-out
  workspace. The job uses no services.
- The image's default sans-serif font is WenQuanYi Zen Hei. The runner's
  DejaVu fonts (`/usr/share/fonts/truetype/dejavu`) are mounted into the
  container, so text wraps as it did on the runner. The "Require the
  runner's DejaVu fonts" step fails the job if `fc-match` does not resolve
  sans-serif, serif and monospace to DejaVu.
- `--ipc=host` gives Chromium the shared memory that Playwright's Docker
  guide recommends.
- The microsoft.com apt-source workaround (#1990) is gone, because no job
  runs apt any more.
- GitHub pulls the image before the first step runs, so the time it takes is
  not counted in a job's setup time.

## Local Linux Firefox and WebKit runs (#1156)

Firefox and WebKit behave differently on Linux than on macOS. Linux has
different default fonts (so text wraps at different widths), and wheel
scrolling and Tab focus differ too. Most cross-engine train failures came from
this. `tools/stewardship-preflight.py --browsers` (see the
[pre-flight guide](../development/stewardship.md#pre-flight-before-a-release-train))
runs the changed browser test files for Firefox and WebKit in the same
digest-pinned image that CI's browser jobs run in (see
[Browser job container](#browser-job-container-2053)). A file whose cases run only in Chromium is left out.

- The first run builds a local `parishkit-preflight-browser:<hash>` image. It
  adds `fonts-dejavu-core` to match CI's DejaVu fonts, the locked Python
  requirements, and axe-core at its locked version and integrity. Later runs
  reuse it until a requirements file or `package-lock.json` changes.
- Each run copies the checkout, including uncommitted and untracked files, into
  a fresh container. Nothing in the worktree changes, and no `node_modules`
  symlink is needed.
- pytest runs with `--require-no-skips` and `-k "firefox or webkit"`, as CI
  would for those engines.
- The container has a unique name, an init that reaps orphans (`--init`), a
  4,096-process limit, no network (the tests reach only their own local
  server), and runs as the image's non-root `pwuser` with `HOME` set, as the
  process-safety rule for test containers asks (PS-R-019,
  [#2671](https://github.com/epiphany40223/parishkit/issues/2671)). Its name
  is `parishkit-preflight-<PID>-<random>`. On timeout (`--browser-timeout`,
  60 to 7,200 seconds, default 1,800) or Ctrl-C the script removes exactly
  that container.
- Every program the script starts, here and in the other checks, runs in a
  session of its own under a time limit. To stop one, the script sends TERM
  to the program's group, waits up to 10 seconds for it to end, sends KILL to
  the group, and reaps it. A stopped `docker build` may still finish in the
  Docker daemon.
- **On a timeout** the script prints a `--- timeout ---` block naming what it
  stopped, the limit and the elapsed time, marks that check `FAIL` and goes
  on with the next one; the run then ends with status 1. This terminal
  output is the only record; the script keeps no log file.
- **On Ctrl-C, or HUP or TERM,** the script stops the program that is
  running, prints a `--- stopped ---` block naming it and the elapsed time,
  removes the browser container if one is running, prints
  `Pre-flight interrupted by SIGINT` (or `SIGHUP`, `SIGTERM`), and exits
  with 128 plus the signal's number (130 for Ctrl-C). A second Ctrl-C does
  not cut that cleanup short. A group that does not end even after KILL is
  named in either block.

## Evidence

The selector uses each collected item's actual `browser_engine` parameter.
It rejects empty, duplicate, unknown/unowned and missing-engine collections,
partial paths, `-k`/`-m`/`--deselect`/`--lf`/stepwise/ignore selectors, mixed
database profiles, and missing browser opt-in or no-skips protection. The
ordinary local browser command still runs the full suite unchanged.
Review corrections also reject collect-only/setup-only/setup-plan execution,
alternate configuration files, discovery configuration and every CLI INI override
(`-o`); the diagnostic stack dump is `--ci-stack-dump` (#2697). Every selected assertion body
must actually pass before a zero exit is accepted. For independent collection
inspection use the ordinary serial `--collect-only --collection-manifest`
command without the CI selector; CI execution itself cannot be collection-only.

The CI workflow invokes `python -m parishkit.stewardship.quality_browser --engine
<engine>` (since #627: `--runs`, two engines per job; see
[Engine partitions](#engine-partitions-627)). This bounded runner clears
inherited pytest selectors, keeps output live, and requires a fresh private completion receipt outside the checkout.
Only an exact selected/executed case match for the requested engine produces
`CI_BROWSER_COMPLETE`; early `--help`/`--version` exits cannot satisfy the parent
check. Receipts are invocation-local and removed when that runner exits, never
reused as proof for another run. Effective discovery settings use pytest's
public `getini` API, not deprecated configuration internals.

CI runs three independent engine jobs with 15-minute bounds, fresh per-case
browser processes, timestamped start/end progress and 120-second diagnostic
stack dumps. Only the selected engine is installed (since #627: `--runs`, two
engines per job). The existing protected `stewardship-browser` aggregate always
runs and requires matrix success.

Initial local validation: 112 CI/sharding/gate regressions passed; the full
default suite passed 5,082 tests (3,106 explicit opt-in skips); Ruff lint/format
and all tracked Markdown checks passed. Actual independent collection returned
639 serial cases and 213 per engine, with an exact disjoint union. The tests
also execute real synthetic pytest partitions, assertion failures, per-case
and whole-module skips, forbidden selectors and the workflow's aggregate shell
condition. The first local browser run passed all Chromium and WebKit cases,
but reproduced one pre-existing Firefox assertion race in isolation: a second
Submit click could return before its route callback populated the capture list.
The test now awaits the second response and requires exactly two submissions;
all six engine/choice cases pass. No application behavior changed.

### Review round 1

Session `20260914-021405-9329f8` reviewed the complete diff from
`6e493657da0b48985a642ddcd38430837640e06e` to
`53e6467654fcd3abfc0a4edc54e209a3b023052b`, tree
`4fe5703c3145ecfd261aedc4688b7fc8574b0d8e`. Both reviewers completed without
failure, degradation, mismatch or salvage. Raw severities: one High, two Medium,
three below-cutoff Low; three validated findings, all accepted and fixed:

- Codex High: execution-suppressing pytest modes could exit green without test
  bodies. Reject them and verify every selected passing call, including a real
  `pytest.exit(..., returncode=0)` incomplete-execution regression.
- Codex Medium: discovery overrides could retain three owners while omitting
  cases. Reject CLI/configuration discovery overrides and alternate INI files;
  allow only the exact harmless diagnostic timeout override.
- Claude Medium: negative probes accepted any nonzero code. Require the exact
  assertion/skip/collection error exit and diagnostic markers, including proof
  that the expected partition was selected.

Finalized artifact SHA-256:
`3d475b845dde60baff27f4a1b4a42201ef20539794a019f3ea3f26a532bdffe4`.
Post-correction CI/sharding/gate regressions: 128 passed. Complete browser and
default-suite validation is recorded with the following rounds.

### Review round 2

Session `20260914-022510-04a058` reviewed the correction diff from
`53e6467654fcd3abfc0a4edc54e209a3b023052b` to
`7bf804fe41c3c164255956d0b84aeda6b04138c7`, tree
`85cfb9a654a63fdc133aa2577003e6056412dc49`, with surrounding selector/workflow
context and the independently reproduced test synchronization correction.
Both reviewers completed without failure, degradation, mismatch or salvage.
Raw severities: one High, two Medium, five below-cutoff Low. All three validated
findings were accepted:

- Codex High: help/version/marker early exits can precede pytest session hooks.
  Add the external completion-receipt runner and real subprocess probes, reject
  markers explicitly, and keep the aggregate dependent on the runner's result.
- Claude Medium: replace deprecated `config.inicfg` access with public effective
  discovery values; test real INI-file overrides as well as CLI overrides.
- Claude Medium: reject implicit stepwise skip/reset flags before builtin hook
  ordering can enable partial selection; verify both real CLI destinations.

Finalized artifact SHA-256:
`271be9b8a5f87d1855f5f497fa80f284f327f0b26f516624119fb0c40c5c7954`.
Round-1 correction validation completed: 5,098 default tests passed; all 639
browser cases passed in parallel (Chromium 115.77 seconds, WebKit 190.08 seconds,
Firefox 395.19 seconds). Their executed teardown IDs and selected manifests
exactly matched the independent serial collection, 213 per engine. Final
external-runner validation is recorded below.

### Review round 3

Session `20260914-023939-b19499` reviewed the correction diff from
`7bf804fe41c3c164255956d0b84aeda6b04138c7` to
`27a1f1b864f4d48c409a51c96611099fc7e1dfb6`, tree
`546a2ff64f5bf227aea1b4712db34b9995f6ff2b`, including the external runner,
workflow, surrounding selector, and regression tests. Both reviewers completed
without failure, degradation, mismatch or salvage. The finalized result is
APPROVE: zero validated findings; raw seven Low, zero Medium/High/Critical.
Six Low findings were below cutoff and one referenced a path outside the diff.
Codex's actual structured result is APPROVED with an empty findings list and
exit 0 (244 seconds, no timeout/stall); finalize's `parsed: false` telemetry for
that empty list is not a missing review.

Finalized artifact SHA-256:
`9ad1c2d46dd7eb4023dd9200c3d508fbb026e6cb48ee6f7b9b82098f7749a4ac`.
All six accepted Medium-or-higher findings from rounds 1 and 2 are fixed. Three
dual-source rounds are complete, and the final round has no High/Critical
findings. No accepted Medium-or-higher issue remains unresolved.

### Final local validation and delivery

- 5,129 default tests passed; 3,106 explicit runtime opt-in skips remain outside
  the default profile. CI/sharding/gate regressions: 159 passed.
- The exact `quality_browser` CI command passed all 639 cases, 213 per engine:
  Chromium 130.02 seconds, WebKit 194.79 seconds, Firefox 395.56 seconds. Each
  parent runner validated a fresh completion receipt. Selected and executed
  IDs exactly matched the independent complete serial collection with no
  overlaps, omissions or skips.
- Ruff lint/format, all tracked Markdown, whitespace checks and current
  model/baseline drift checks passed. No development database was deleted or
  upgraded and no application/provider/deployment/release action occurred.

Consolidation preserves the complete reviewed history on local branch
`pr/stewardship-browser-ci-reviewed`. Implementation `1bb17476d4ae2a8f37be5d3fc9da6cd1d253e9fe`
has exactly the same tree as reviewed `27a1f1b`; the direct diff is empty. Keep
the pre-squash review endpoint mapping, not a misleading triple-dot correction
comparison across the rewritten ancestry. Subsequent changes only record this
review/validation evidence and task status.

PR final-head CI and protected merge-group CI remain required. The human's
standing merge/continue authority applies after these pass. Measure actual
GitHub engine/gate timing before claiming a CI speedup. The next implementation
increment is financial forms, only after this PR's merge is verified on main;
Gate 2 and later OPS-09 release/load-test work remain open.

### First PR CI correction

PR #28's first head `ee2c28d8f0dd9f0f73c40abf123924c8b6bb68d1` ran CI
`34814952418`. Baseline validation passed 5,129 tests in 97.64 seconds; model
drift and lint checks passed. The Compose core job reached its old 120-second
per-command limit while executing the complete in-container baseline. This was
not a failed assertion or evidence that the browser partitions omitted tests.

Give only that full-suite command a finite 300-second maximum; other command
limits stay unchanged. The maximum adds no sleep or delay to passing tests.
Enable per-test progress and retain the last 40 lines/up to 8,000 characters
on timeout so the active test is not hidden behind the collection manifest.
Injected byte/text/empty-output tests prove the timeout still fails and the
same UUID-owned project's existing cleanup runs. Focused unit validation:
21 passed, 12 daemon-opt-in skips. A fresh local image and complete Compose
validation plus a focused dual-model CI-correction review precede the next push.

### Review round 4 and CI correction validation

Session `20260914-025905-339e07` reviewed the CI-correction delta from
`ee2c28d8f0dd9f0f73c40abf123924c8b6bb68d1` to
`285e6f2a54ffbc2233e49caad552815c2125bc7a`, tree
`c348f5b3c68bfbe25e73db4f6d08e28ffe77dadd`. Both reviewers completed without
failure, degradation, mismatch or salvage. Raw severities: three Medium,
five Low, no High/Critical. Two validated findings were dispositioned:

- Agreed Medium, fixed: translating every timeout would suppress native
  `TimeoutExpired` handling in live-probe retries and cleanup. Make diagnostic
  conversion an explicit opt-in for the baseline command only. All other
  callers preserve their original exception type and behavior.
- Claude-only Medium, duplicate: the cleanup/original-error concern is the same
  issue already included in the agreed finding and fixed by the same change.

Fault-injection tests now execute the actual nested Compose helper and liveness
retry loop, proving a five-second probe timeout retries successfully. A combined
baseline/cleanup timeout preserves the original 300-second failure and emits
the existing cleanup warning. Byte/text/empty diagnostic cases remain covered.
Focused validation passed 31 tests, with 12 explicit daemon-opt-in skips.

Finalized artifact SHA-256:
`839c658650dab45a451726bfd457f9ca5d71a1677fceb78b385bba2ac802ea70`.
These fixes and post-fix validation complete the fourth round under the
controlling delivery cycle; a finding-free extra round is not required. Final
local validation passed 5,134 default tests (51.04 seconds) and all 30 Compose
checks (102.75 seconds), including 5,134 in-container tests (65.40 seconds) and
exact host/container collection parity. Ruff, tracked Markdown and whitespace
checks passed. The reviewed CI-correction endpoint remains on local branch
`pr/stewardship-browser-ci-ci-reviewed`; its native-timeout corrections and
evidence are consolidated into the same logical CI-correction commit before
pushing. New final-head and protected merge-group CI remain before merge.

The first PR run finished with every other check passing, including all eight
PostgreSQL partitions and their coverage aggregate. All 639 browser cases passed;
the browser stage took 10 minutes 10 seconds from the first engine start to
aggregate completion, versus PR #27's 14 minutes 50 seconds (about 31% shorter
in these runs). This is an observed comparison, not a guaranteed runtime.

### Review round 5: bounded baseline log replay

Corrected-head run `34816353816` stalled in Compose and exceeded its job limit;
GitHub retained a timeout annotation but no downloadable runner log. A retry
of only the failed checks also stopped reporting at the same step. Both runs
were cancelled without increasing deadlines. Inspection of the passing local
run found 27,381,382 bytes of replayed output, almost entirely progress lines;
one synthetic parameterized test identifier occupied over five megabytes.
This is a concrete log-volume defect and a suspected cause of the hosted-runner
stall, not proof of an application or database deadlock.

The success path now filters captured progress and the collection manifest
before replaying its human-readable summary. Exact collection parity continues
to use the untouched output. Timeout diagnostics retain their bounded tail.
Local full Compose validation passed all 30 checks in 103.21 seconds, including
5,135 baseline tests in 65.20 seconds; output shrank to 812 bytes. The default
host suite passed 5,135 tests in 48.31 seconds.

Session `20260914-033827-0e4541` reviewed the correction from
`1610ea020c844c1af51ffa2df208fcf931ef5325` to
`1575923b6332915197c2c62509f06c8aef1d555d`, tree
`771ddc7c0aee6f1143b539687480a8f2688c916f`. Both reviewers completed without
failure, degradation, mismatch or salvage. Raw severities: one Medium, five Low,
zero High/Critical. The one validated Claude Medium was accepted and fixed:
nonzero baseline exits must also avoid replaying the giant manifest/progress
and unbounded traceback. That path now retains a bounded failure tail and
service diagnostics, with an actual nested-helper regression proving failure
and UUID-owned cleanup still occur. Focused tests passed 25 cases, with 12
explicit daemon opt-in skips. Codex returned APPROVED with no findings and
exit 0; its empty findings list is not a missing review.

Finalized artifact SHA-256:
`8f91cff9c7ce5f40549cf524a6c721b5842c2c4826947309c4f2b87261c1791f`.
The reviewed endpoint is retained on `pr/stewardship-browser-ci-logging-reviewed`.
Five successful dual-source review/fix rounds are complete; the accepted
failure-path correction and its tests belong to round 5. Final post-correction
validation passed 5,136 host tests in 53.83 seconds and all 30 Compose checks in
107.98 seconds, including 5,136 in-container tests in 68.92 seconds and exact
collection parity. Ruff, tracked Markdown and whitespace checks passed.
Exact-head/merge-group CI remain required before delivery.

### Protected delivery complete

Final-head run `34819275741` passed every check at
`139936f0d71671096dbcb250b55e39aab2fc258c`. Compose passed all 30 checks in
189.07 seconds, including 5,136 in-container tests in 126.44 seconds, followed
by 17 operational-runtime checks. All 639 browser cases and all eight
PostgreSQL partitions passed; combined coverage was 93.98% statements and
85.55% branches. The browser stage took 11 minutes 33 seconds in this run.

PR #28 entered the normal protected queue using that exact expected head.
Complete merge-group run `34820311292` passed, including Compose again. The
PR merged on September 14, 2026 at 08:12:18 UTC as
`c0ab9a1259c6a2c459b6568917e2da56278f061b`; a fresh fetch verified that commit
on `origin/main`. This closes the scoped browser-CI maintenance increment,
not Gate 2 or later release/load-test work. The next branch is
`pr/stewardship-financial-responses`, starting from that verified main tip.
