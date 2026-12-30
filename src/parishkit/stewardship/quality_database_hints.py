"""Refit the database partition and baseline part hints from CI job logs (#3400).

Usage: python -m parishkit.stewardship.quality_database_hints RUN_ID ...

Each RUN_ID is a dispatched full CI run (jobs=all) whose
stewardship-postgresql-shard jobs all succeeded. A pull request's run is
refused: it measures no coverage (#4088), so its tests take about a quarter
less time, each by its own share. The tool fetches their logs with ``gh``
(read-only; ``--cache`` keeps them for a rerun), reads each database test's
``CI_PROGRESS ... END`` seconds and each baseline file's seconds from its
part's progress lines, divides out each runner's speed, and applies #2739's
rule: refit a hint off by more than about 30% or 15 s. It prints the proposed
changes to quality_sharding's MODULE_SECONDS, SLOW_TEST_SECONDS, CASE_SECONDS,
DEFAULT_SECONDS and the BASELINE_* hints as diff lines, then each job's
replayed seconds with the present and the proposed hints, and a check that fits
on all runs but one and replays on the one left out. It never edits a file:
paste what you accept, note the run IDs there, and rerun.
docs/guides/stewardship-test-efficiency.md ("Refitting the hints") has the
procedure.
"""

import argparse
import contextlib
import copy
import math
import re
import statistics
import tempfile
from collections import defaultdict
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from . import quality_sharding as sharding
from .quality_ci import BASELINE_PARTS, baseline_parts, job_partitions
from .quality_hint_logs import END, fetch_logs, normalized_medians, runner_factors

SHARD_JOB = "stewardship-postgresql-shard"
# The checkout this module runs from, whose tests the hints must name.
ROOT = Path(__file__).resolve().parents[3]
# The hints this tool refits, by their quality_sharding names.
HINTS = (
    "CASE_SECONDS",
    "SLOW_TEST_SECONDS",
    "MODULE_SECONDS",
    "DEFAULT_SECONDS",
    "BASELINE_CASE_SECONDS",
    "BASELINE_FILE_CASE_SECONDS",
    "BASELINE_DEFAULT_SECONDS",
    "BASELINE_AFFINITY",
)
# Seconds a replayed job spends beside its tests, as #3334 measured them: a
# partition's collection and schema, the carrier's baseline split, and each
# baseline part's own start. They only shift the totals, the same for both
# sets of hints, and decide which of a full run's jobs end last. The split
# runs in three processes since #3856 and should take less: measure it again.
PARTITION_FIXED = 103
BASELINE_SPLIT = 105
PART_FIXED = 19

# GitHub's timestamp starts each log line; the first carries a byte order mark.
STAMP = re.compile(r"^\ufeff?(\d{4}-\d\d-\d\dT\S+Z) ")
PARTITION = re.compile(r"\[partition (\d+)\] ")
BASELINE = re.compile(r"\[partition \d+\] \[baseline (\d+)/\d+\] ?(.*)$")
# pytest's progress line: a file's name opens its first line, and a long
# file's letters wrap onto lines of their own.
PROGRESS = re.compile(r"^(?:(\S+\.py) )?\s*([.sxXFEp]*)\s*\[\s*\d+%\]\s*$")
DURATION = re.compile(r"^([0-9.]+)s (?:setup|call|teardown)\s+(\S.*)$")


def case_of(node):
    """A node ID's last part: the test name with its parameters."""
    return node.rsplit("::", 1)[-1]


def function_of(node):
    """A node ID's test function name, without parameters."""
    return case_of(node).split("[", 1)[0]


def path_of(node):
    """A node ID's test file path."""
    return node.split("::", 1)[0]


def module_of(node):
    """A node ID's test file name, as MODULE_SECONDS keys it."""
    return path_of(node).rsplit("/", 1)[-1]


def shard_seconds(lines):
    """One shard job log's database test seconds.

    Return ({node: seconds}, first nodes). Each partition's first test pays
    its schema, so it is set apart, not measured.
    """
    seconds, firsts, started = {}, set(), set()
    for line in lines:
        part, end = PARTITION.search(line), END.search(line)
        if not part or not end or "[baseline " in line:
            continue
        if part.group(1) not in started:
            started.add(part.group(1))
            firsts.add(end.group(1))
        else:
            seconds[end.group(1)] = float(end.group(2))
    return seconds, firsts


def baseline_seconds(lines):
    """One carrier log's baseline file seconds, case counts and slowest cases.

    A progress line ends when its last test ends (pytest ends a file's last
    line when the next file starts), so the time since the part's previous
    line is the time of that line's tests. Each case of the parts'
    slowest-20 lists gets its setup, call and teardown summed. Return
    ({file: seconds}, {file: cases}, {node: seconds}).
    """
    files, counts, cases = defaultdict(float), defaultdict(int), defaultdict(float)
    state = {}  # part: (previous line's time, current file, in the slowest list)
    for line in lines:
        stamp, match = STAMP.match(line), BASELINE.search(line)
        if not stamp or not match:
            continue
        part, text = match.groups()
        when = datetime.fromisoformat(stamp.group(1)).timestamp()
        previous, current, slowest = state.get(part, (None, None, False))
        if text.startswith("="):
            slowest = "slowest" in text and "durations" in text
        elif slowest and (duration := DURATION.match(text)):
            cases[duration.group(2)] += float(duration.group(1))
        elif previous is not None and (progress := PROGRESS.match(text)):
            current = progress.group(1) or current
            if current:
                files[current] += when - previous
                counts[current] += len(progress.group(2))
        state[part] = (when, current, slowest)
    return dict(files), dict(counts), dict(cases)


class Measurements:
    """Runner-normalised seconds from shard job logs, for any subset of runs.

    LOGS holds (run ID, job ID, lines) per shard job. Each job's database
    tests give that runner's speed (quality_hint_logs.runner_factors), a
    carrier's baseline files and slowest cases included. Those files don't
    give it reliably themselves: heavy files often keep their carrier from
    run to run, and when its runner is slow each time, the files look slow,
    not the runner (#4411). Its database tests move between runners.
    """

    def __init__(self, logs):
        """Parse every log."""
        self.tests, self.files, self.cases = {}, {}, {}
        self.nodes, self.counts = set(), {}
        for run, job, lines in logs:
            lines = list(lines)
            tests, firsts = shard_seconds(lines)
            self.tests[(run, job)] = tests
            self.nodes |= tests.keys() | firsts
            files, counts, cases = baseline_seconds(lines)
            if files:
                self.files[(run, job)] = files
                self.cases[(run, job)] = cases
                self.counts |= counts

    @property
    def runs(self):
        """The run IDs measured, in order."""
        return list(dict.fromkeys(run for run, _ in self.tests))

    def measured(self, runs=None):
        """(tests, files, cases) medians on a median runner, over RUNS (all).

        The runner factors come from RUNS' jobs only, so a run left out of
        the leave-one-run-out check does not shape the fit through them.
        """
        runs = set(self.runs if runs is None else runs)

        def pick(samples):
            return {job: values for job, values in samples.items() if job[0] in runs}

        factors = runner_factors(pick(self.tests))
        return tuple(
            normalized_medians(pick(samples), factors)
            for samples in (self.tests, self.files, self.cases)
        )


def current_hints():
    """A copy of quality_sharding's present hints, by name."""
    return {name: copy.deepcopy(getattr(sharding, name)) for name in HINTS}


@contextlib.contextmanager
def applied(hints):
    """Make quality_sharding estimate and split with HINTS for a moment.

    The replay runs quality_sharding's own split, which reads the hints as
    module globals; they are restored on exit.
    """
    saved = {name: getattr(sharding, name) for name in hints}
    try:
        for name, value in hints.items():
            setattr(sharding, name, value)
        yield
    finally:
        for name, value in saved.items():
            setattr(sharding, name, value)


def off(measured, weight, seconds=15, share=0.3):
    """#2739's rule: MEASURED is off WEIGHT by more than 30% or 15 s."""
    difference = abs(measured - weight)
    return difference > seconds or difference > share * weight


def rate(seconds):
    """A per-case rate as BASELINE_FILE_CASE_SECONDS records it: 2 digits."""
    return Fraction(
        f"{max(seconds, 0.01):.2g}" if seconds < 10 else str(round(seconds))
    )


def describe(values):
    """A note on measured seconds: how many tests, and their mean."""
    return f"{len(values)} test(s), mean {statistics.mean(values):,.1f} s"


def fit_database(tests, hints):
    """Refit the database hints in HINTS to TESTS, {node: seconds}.

    By the guide's rule: CASE_SECONDS and SLOW_TEST_SECONDS entries off
    their tests' mean are set to it, rounded up; a function of 15 s or more
    off its present weight joins SLOW_TEST_SECONDS; a module whose other
    tests are off by 30 s and 30% in all (less its share of a
    SNAPSHOT_AFFINITY group's build) gets their mean, rounded (at least 1);
    DEFAULT_SECONDS becomes the mean of the tests left, which can move the
    modules, so the last two repeat until it settles. A module entry equal
    to the default goes. Return (new hints, {(name, key): note}).
    """
    hints, notes = copy.deepcopy(hints), {}
    present = {node: estimate(hints, node) for node in tests}
    cases = hints["CASE_SECONDS"]
    for key, old in list(cases.items()):
        values = [s for node, s in tests.items() if case_of(node) == key]
        if values:
            notes[("CASE_SECONDS", key)] = describe(values)
            if off(statistics.mean(values), old):
                cases[key] = math.ceil(statistics.mean(values))
    by_function = defaultdict(list)
    for node in tests:
        if case_of(node) not in cases:
            by_function[function_of(node)].append(node)
    slow = hints["SLOW_TEST_SECONDS"]
    for function, nodes in by_function.items():
        mean = statistics.mean(tests[node] for node in nodes)
        weight = slow.get(function, statistics.mean(present[node] for node in nodes))
        if (function in slow or mean >= 15) and off(mean, weight):
            slow[function] = math.ceil(mean)
            notes[("SLOW_TEST_SECONDS", function)] = describe([tests[n] for n in nodes])
    rest = defaultdict(list)
    for node, seconds in tests.items():
        if case_of(node) not in cases and function_of(node) not in slow:
            rest[module_of(node)].append(seconds)
    totals = {module: sum(values) for module, values in rest.items()}
    for module, build in snapshot_shares(totals).items():
        totals[module] -= build
    original, default = dict(hints["MODULE_SECONDS"]), hints["DEFAULT_SECONDS"]
    for _ in range(10):
        modules = {m: v for m, v in original.items() if m not in rest}
        for module, values in rest.items():
            count, total = len(values), totals[module]
            weight = original.get(module, default) * count
            if abs(total - weight) >= 30 and abs(total - weight) >= 0.3 * weight:
                modules[module] = max(1, round(total / count))
                notes[("MODULE_SECONDS", module)] = (
                    f"{count} test(s), mean {total / count:,.1f} s"
                )
            elif module in original:
                modules[module] = original[module]
        left = [m for m in rest if m not in modules]
        count = sum(len(rest[m]) for m in left)
        settled = (
            max(1, round(sum(totals[m] for m in left) / count)) if count else default
        )
        modules = {m: v for m, v in modules.items() if v != settled}
        if settled == default:
            break
        default = settled
    hints["MODULE_SECONDS"] = dict(sorted(modules.items()))
    hints["DEFAULT_SECONDS"] = default
    return hints, notes


def snapshot_shares(totals):
    """Each SNAPSHOT_AFFINITY module's share of its group's build seconds.

    The group's first test in a partition builds its snapshot, so that
    test's module measures the build too; each module of the group is
    charged the build in proportion to its measured TOTALS.
    """
    shares = {}
    for build, members in sharding.SNAPSHOT_AFFINITY.values():
        modules = {module_of(m) for m in members if "::" not in m} & totals.keys()
        whole = sum(totals[m] for m in modules)
        for module in modules if whole else ():
            shares[module] = build * totals[module] / whole
    return shares


def estimate(hints, node):
    """NODE's database estimate under HINTS."""
    with applied(hints):
        return sharding.estimated_seconds(node)


def fit_baseline(files, counts, cases, hints):
    """Refit the baseline hints in HINTS to measured FILES, COUNTS and CASES.

    BASELINE_CASE_SECONDS entries off their cases' mean are set to it,
    rounded up, and a case of 15 s or more in a file without a rate joins
    them. A file's other cases (those no case hint covers) refit its
    BASELINE_FILE_CASE_SECONDS rate when off it in all, and a file without
    a rate off its weight by 15 s or more gets one; BASELINE_DEFAULT_SECONDS
    becomes the remaining cases' average, repeated until it settles. A
    BASELINE_AFFINITY group's files keep their rates, and the group's setup
    is refitted to what its files take beyond their cases' weight, so it
    also takes the files' error against those rates. Return
    (new hints, {(name, key): note}).
    """
    hints, notes = copy.deepcopy(hints), {}
    case_hints, original = (
        hints["BASELINE_CASE_SECONDS"],
        hints["BASELINE_FILE_CASE_SECONDS"],
    )
    affinity = hints["BASELINE_AFFINITY"]
    grouped = {path_of(m) for _, members in affinity.values() for m in members}
    for key, old in list(case_hints.items()):
        values = [s for node, s in cases.items() if case_of(node) == key]
        if values:
            notes[("BASELINE_CASE_SECONDS", key)] = describe(values)
            if off(statistics.mean(values), old):
                case_hints[key] = math.ceil(statistics.mean(values))
    for node, seconds in cases.items():
        if (
            seconds >= 15
            and case_of(node) not in case_hints
            and path_of(node) not in original
            and path_of(node) not in grouped
        ):
            case_hints[case_of(node)] = math.ceil(seconds)
            notes[("BASELINE_CASE_SECONDS", case_of(node))] = describe([seconds])
    hinted = defaultdict(lambda: [0, 0.0])
    for node, seconds in cases.items():
        if case_of(node) in case_hints:
            hinted[path_of(node)][0] += 1
            hinted[path_of(node)][1] += seconds
    rest = {
        path: (
            counts.get(path, 0) - hinted[path][0],
            max(0.0, seconds - hinted[path][1]),
        )
        for path, seconds in files.items()
    }
    default = hints["BASELINE_DEFAULT_SECONDS"]
    for _ in range(10):
        rates = {p: r for p, r in original.items() if p not in rest or p in grouped}
        for path, (count, seconds) in rest.items():
            if path in grouped or count <= 0:
                continue
            weight = float(original.get(path, default)) * count
            if (
                off(seconds, weight)
                if path in original
                else abs(seconds - weight) >= 15
            ):
                rates[path] = rate(seconds / count)
                notes[("BASELINE_FILE_CASE_SECONDS", path)] = (
                    f"{count} case(s), {seconds:,.1f} s"
                )
            elif path in original:
                rates[path] = original[path]
        left = [v for p, v in rest.items() if p not in rates and p not in grouped]
        cases_left, seconds_left = sum(c for c, _ in left), sum(s for _, s in left)
        settled = (
            Fraction(1, max(1, round(cases_left / seconds_left)))
            if cases_left and seconds_left
            else default
        )
        if settled == default:
            break
        default = settled
    hints["BASELINE_FILE_CASE_SECONDS"] = dict(sorted(rates.items()))
    hints["BASELINE_DEFAULT_SECONDS"] = default
    for name, (setup, members) in list(affinity.items()):
        paths = {path_of(m) for m in members} & files.keys()
        if not paths:
            continue
        weight = sum(
            hinted[p][1]
            + float(rates.get(p, default)) * (counts.get(p, 0) - hinted[p][0])
            for p in paths
        )
        measured = sum(files[p] for p in paths) - weight
        # The files keep their rates, so the setup also takes their error.
        notes[("BASELINE_AFFINITY", name)] = (
            f"its files took {measured:,.1f} s beyond their cases' kept rates"
            " (their error included)"
        )
        if off(measured, setup):
            affinity[name] = (max(0, round(measured)), members)
    return hints, notes


def fit(tests, files, counts, cases, hints):
    """Refit both kinds of hint; return (new hints, notes)."""
    hints, notes = fit_database(tests, hints)
    hints, baseline_notes = fit_baseline(files, counts, cases, hints)
    return hints, notes | baseline_notes


def baseline_collection(counts, cases):
    """Stand-in baseline node IDs: each file's measured cases, by count.

    The slowest cases keep their real IDs, so case hints find them, and a
    file's BASELINE_AFFINITY functions keep theirs, so groups form; the
    rest are numbered. The split weighs them as the CI split would.
    """
    known = defaultdict(set)
    for node in cases:
        known[path_of(node)].add(node)
    for _, members in sharding.BASELINE_AFFINITY.values():
        for member in members:
            if "::" in member:
                known[path_of(member)].add(member)
    nodes = []
    for path, count in counts.items():
        named = sorted(known[path])
        nodes += named + [f"{path}::case-{n}" for n in range(count - len(named))]
    return nodes


def split(hints, nodes, collection):
    """Each database partition's and baseline part's nodes under HINTS."""
    count = sharding.DATABASE_PARTITIONS
    with applied(hints):
        partitions = {
            i: sharding.partition(nodes, i, count) for i in range(1, count + 1)
        }
        parts = sharding.split_baseline(collection, BASELINE_PARTS)["split"]
    return partitions, {i: part["files"] for i, part in enumerate(parts, 1)}


def replay(layout, tests, files, fallback):
    """Each CI job's seconds for LAYOUT (from ``split``) and measured seconds.

    A database partition takes its tests' seconds (FALLBACK's for a test
    measured only as a partition's first) plus PARTITION_FIXED; a baseline
    part its files' seconds plus its own start. On a carrier both start after
    its baseline split. A job's partitions and parts run at once, so it takes
    the longest. Return
    [(label, seconds, [(partition or part label, seconds)])].
    """
    partitions, parts = layout
    count = sharding.DATABASE_PARTITIONS
    result = []
    for job in range(1, sharding.job_count(count) + 1):
        pieces = []
        for index in job_partitions(job, count):
            held = baseline_parts(index, count)
            begins = BASELINE_SPLIT if held else 0
            seconds = sum(
                tests[n] if n in tests else fallback[n] for n in partitions[index]
            )
            pieces.append((f"partition {index}", begins + PARTITION_FIXED + seconds))
            for part in held:
                seconds = sum(files.get(path, 0.0) for path in parts[part])
                pieces.append((f"baseline {part}", begins + PART_FIXED + seconds))
        result.append((job_label(job, count), max(s for _, s in pieces), pieces))
    return result


def job_label(job, count):
    """Name a job as the efficiency guide's tables do."""
    indexes = job_partitions(job, count)
    parts = [p for i in indexes for p in baseline_parts(i, count)]
    if parts:
        listed = ", ".join(map(str, parts))
        return f"{job} (carrier: partition {indexes[0]}, baseline parts {listed})"
    if len(indexes) > 1:
        return f"{job} (partitions {indexes[0]} to {indexes[-1]})"
    return f"{job} (partition {indexes[0]})"


def render(name, key, value):
    """One map entry or scalar as quality_sharding writes it."""
    if name == "BASELINE_FILE_CASE_SECONDS":
        return (
            f'"{key.removeprefix("tests/").removesuffix(".py")}": "{float(value):g}",'
        )
    if name == "BASELINE_AFFINITY":
        return f'"{key}": ({value[0]}, ...),'
    if name == "BASELINE_DEFAULT_SECONDS":
        return f"{name} = Fraction({value.numerator}, {value.denominator})"
    if key is None:
        return f"{name} = {value!r}"
    return f'"{key}": {value!r},'


def proposal(old, new, notes):
    """Diff lines: each hint whose value changes, old (-) then new (+)."""
    lines = []
    for name in HINTS:
        before, after = old[name], new[name]
        if not isinstance(before, dict):
            if before != after:
                lines += [
                    f"-{render(name, None, before)}",
                    f"+{render(name, None, after)}",
                ]
            continue
        changed = [
            k
            for k in sorted(before.keys() | after.keys())
            if before.get(k) != after.get(k)
        ]
        if changed:
            lines.append(f"# {name}: {len(changed)} change(s)")
        for key in changed:
            if key in before:
                lines.append(f"-    {render(name, key, before[key])}")
            if key in after:
                note = notes.get((name, key))
                lines.append(
                    f"+    {render(name, key, after[key])}"
                    + (f"  # {note}" if note else "")
                )
    return lines


def unfindable(hints):
    """New case hints that test_every_baseline_hint_names_a_real_test refuses.

    That guard wants ``def NAME(`` (the key's function name, without its
    parameters) in some test file and, when the key has a parameter id,
    the id in a file that defines NAME. A generated id fails it, so its
    file needs a rate instead.
    """
    new = hints["BASELINE_CASE_SECONDS"].keys() - sharding.BASELINE_CASE_SECONDS.keys()
    if not new:
        return []
    sources = [
        path.read_text(encoding="utf-8", errors="replace")
        for path in (ROOT / "tests").rglob("test_*.py")
    ]
    names = []
    for key in sorted(new):
        name, _, rest = key.partition("[")
        defined = [text for text in sources if f"def {name}(" in text]
        case = rest.rstrip("]")
        if not defined or (case and not any(case in text for text in defined)):
            names.append(key)
    return names


def stale_case_hints(hints, cases):
    """BASELINE_CASE_SECONDS keys of HINTS that no measured case in CASES has.

    A case that became fast drops out of the slowest-20 lists, so its hint
    is never refitted; it may be stale.
    """
    measured = {case_of(node) for node in cases}
    return [key for key in hints["BASELINE_CASE_SECONDS"] if key not in measured]


def report(measurements, old, new, notes):
    """The printed report: the proposal, the replay, and leave one run out."""
    tests, files, cases = measurements.measured()
    nodes = sorted(measurements.nodes)
    collection = baseline_collection(measurements.counts, cases)
    fallback = {node: estimate(old, node) for node in nodes}
    lines = proposal(old, new, notes) or ["(no hint is off by the rule)"]
    for key in unfindable(new):
        lines.append(f"# {key!r} is not in the test sources: give its file a rate")
    for key in stale_case_hints(old, cases):
        lines.append(f"# {key!r} is in no slowest-20 list: consider removing it")
    before_total = sum(estimate(old, n) for n in nodes)
    after_total = sum(estimate(new, n) for n in nodes)
    selected = sharding.SELECTED_PARTITION_SECONDS
    lines.append(
        f"# The database estimates total {after_total:,.0f} s, were"
        f" {before_total:,.0f} s (measured {sum(tests.values()):,.0f} s);"
        f" SELECTED_PARTITION_SECONDS scaled by as much:"
        f" {selected} -> {round(selected * after_total / before_total, -1):.0f}"
    )
    old_layout, new_layout = (
        split(old, nodes, collection),
        split(new, nodes, collection),
    )
    before = replay(old_layout, tests, files, fallback)
    after = replay(new_layout, tests, files, fallback)
    lines += [
        "",
        f"Replayed on the medians of runs {', '.join(measurements.runs)}, in seconds"
        " on a median runner (each job also spends about 70 s setting up):",
        "",
        "| Job | Before | After |",
        "| --- | --- | --- |",
    ]
    for (label, old_seconds, _), (_, new_seconds, _) in zip(before, after, strict=True):
        lines.append(f"| {label} | {old_seconds:,.0f} | {new_seconds:,.0f} |")
    lines += ["", *spans(before, after)]
    if len(measurements.runs) > 1:
        lines += [
            "",
            "Fitted on the other runs, replayed on the one left out (slowest job):",
        ]
        for run in measurements.runs:
            others = [r for r in measurements.runs if r != run]
            fold, _ = fit(*fold_measured(measurements, others), old)
            # What this run did not measure (a test it ran first in its
            # partition) takes all the runs' median.
            own_tests, own_files, _ = measurements.measured([run])
            own_tests, own_files = tests | own_tests, files | own_files
            slowest = [
                max(s for _, s, _ in replay(layout, own_tests, own_files, fallback))
                for layout in (old_layout, split(fold, nodes, collection))
            ]
            lines.append(
                f"- run {run}: {slowest[0]:,.0f} s before, {slowest[1]:,.0f} s after"
            )
    return lines


def spans(before, after):
    """Lines giving the baseline parts' and ordinary partitions' ranges.

    BEFORE and AFTER are ``replay`` results. The carriers' own database
    partitions take a smaller share, so they are left out of the second range.
    """
    count = sharding.DATABASE_PARTITIONS
    carriers = {f"partition {i}" for i in range(1, sharding.carriers(count) + 1)}
    lines = []
    for title, wanted in (
        ("Baseline parts", lambda name: name.startswith("baseline")),
        (
            "Ordinary partitions",
            lambda name: name.startswith("partition") and name not in carriers,
        ),
    ):
        low_high = []
        for result in (before, after):
            seconds = [s for _, _, pieces in result for n, s in pieces if wanted(n)]
            low_high.append(f"{min(seconds):,.0f} to {max(seconds):,.0f} s")
        lines.append(f"{title}: {low_high[0]} before, {low_high[1]} after.")
    return lines


def fold_measured(measurements, runs):
    """(tests, files, counts, cases) for ``fit`` from RUNS only."""
    tests, files, cases = measurements.measured(runs)
    return tests, files, measurements.counts, cases


def main(argv=None):
    """Fetch the runs' shard logs and print the proposal and its replay."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("runs", nargs="+", help="dispatched full CI run IDs")
    parser.add_argument(
        "--cache",
        type=Path,
        help="keep the fetched logs here (default: a temporary directory)",
    )
    args = parser.parse_args(argv)
    with contextlib.ExitStack() as stack:
        cache = args.cache or stack.enter_context(tempfile.TemporaryDirectory())
        # The latest attempt lists every job once, a rerun's and the copies
        # of those that had already succeeded (quality_hint_logs.run_jobs).
        logs = fetch_logs(args.runs, SHARD_JOB, cache, successful=True, latest=True)
        # Unmeasured since #4088, so its seconds are no full run's.
        requests = {run for run, job, _ in logs if job.get("event") == "pull_request"}
        if requests:
            parser.exit(
                1,
                "Pull request runs, which measure no coverage; name dispatched"
                f" full runs (jobs=all): {', '.join(sorted(requests))}\n",
            )
        jobs = sharding.job_count(sharding.DATABASE_PARTITIONS)
        found = defaultdict(int)
        for run, _, _ in logs:
            found[run] += 1
        # A narrowed pull request run measures only some tests; the runs
        # must each have every job of a full run.
        partial = [run for run in args.runs if found[str(run)] != jobs]
        if partial:
            parser.exit(
                1,
                f"Not full runs (all {jobs} shard jobs successful):"
                f" {', '.join(partial)}\n",
            )
        measurements = Measurements(
            (
                run,
                job["id"],
                path.read_text(encoding="utf-8", errors="replace").splitlines(),
            )
            for run, job, path in logs
        )
    old = current_hints()
    new, notes = fit(*fold_measured(measurements, measurements.runs), old)
    print("\n".join(report(measurements, old, new, notes)))


if __name__ == "__main__":
    main()
