# ParishKit Statements — Specification

ParishKit Statements is a desktop app for Windows and macOS that prepares
a parish's end-of-year contribution statements for mailing. ParishSoft
exports every family's statement as one PDF; Statements splits it into a
PDF per family and makes a copy of it that prints double-sided with every
statement on sheets of its own.

It is offline: it reads only the PDF a person chooses, writes only to the
folder they choose, and never connects to ParishSoft or anything else. It
is the third ParishKit product, beside Stewardship and Sync, and shares
none of their code; it shares the repository's assets (the ParishKit logo)
and its infrastructure (Release Please, the commit rules and CI's
selection).

It came from a standalone repository, where it was released as 1.0.0
([#3413](https://github.com/epiphany40223/parishkit/issues/3413),
[#3414](https://github.com/epiphany40223/parishkit/issues/3414)).

## Goals

1. **Nothing to install.** A person downloads one file for their computer
   and opens it. No Python, no installer, no administrator rights.
2. **Nothing leaves the computer.** The app reads the chosen PDF and
   writes its results; it makes no network connection.
3. **Earlier results are never lost by accident.** A run replaces earlier
   results only after asking, and only once the new results are made.
4. **The same split everywhere.** Both outputs come from one grouping of
   the PDF's pages into letters, so they always agree.

## The master PDF

ParishSoft's statement PDF (the *master PDF*) holds one letter per family,
each one or more pages:

- every page of a letter has a footer, `Page X of Y`;
- a letter's first page has a line `<envelope number> Date Printed: …`,
  and the family's name on the line after it.

The app groups pages into letters by their footers
(`parishkit.statements.pdf.group_letter_pages`): a letter starts at
`Page 1 of Y` and ends at `Page Y of Y`. A page without a footer belongs to
the letter before it; a letter whose last page is missing ends where the
next one starts; pages before the first letter (a cover page) are skipped.
A PDF without a single footer has no letters, and the app says so rather
than writing anything.

## Outputs

A person chooses either output or both:

- **The double-sided PDF**, `<master PDF's name>-double-sided.pdf`: every
  letter in order, with a blank page, the size of the letter's last page,
  after each letter with an odd number of pages.
- **The individual letters**, in a folder `individual-letters`: one PDF per
  letter, named `<envelope number>_<family name>.pdf` (spaces become
  underscores, and characters that Windows or macOS refuse in a file name
  are dropped). A letter without an envelope number is `<family
  name>.pdf`, and one without a name `letter_unknown_<n>.pdf`; a name
  already taken gets `_1`, `_2` and so on.

Both go in the folder the person chooses. The app makes them in a
temporary folder inside it (`.new-results-…`), then, if the master PDF had
letters, removes the chosen outputs of an earlier run for the same master
PDF and moves the new ones in. If the PDF has no letters or cannot be
read, the earlier results stay as they were. Other files in the folder,
and the double-sided PDFs of other master PDFs, are never touched.

The temporary folder is removed when the run ends, however it ends:
done, failed, or stopped by a signal or by quitting (see Processes). Only
a run killed outright (a forced kill, a power cut, Windows' End task)
cannot remove it. Each run therefore first removes any such folder in
the chosen folder that has gone an hour unchanged, as far down as it
goes; no run's own folder goes that long without a change.

The app refuses to run when the chosen PDF is itself one of the outputs it
would replace, or inside one (an individual letter, say), since replacing
them would delete it. It compares files, not names, so a link or a file
system that ignores case does not hide this.

## The window

One window (`parishkit.statements.window`), in four steps:

1. **Choose the ParishSoft PDF.**
2. **Choose the folder for the results.** The dialog can make a new
   folder.
3. **Choose what to make:** a checkbox for each output, both checked at
   first.
4. **Make them:** Go, enabled once there is a PDF, a folder and at least
   one output.

Above the steps are the ParishKit emblem (the logo's house, without its
"ParishKit" lettering), the title "ParishKit Statements", which is also
the window's, what the app does ("End of year contribution PDF
processing") and, smaller and in grey, the version: "Version X.Y.Z" in a
release, "Development build (…)" in any other build, and "Development
version" run from a checkout.

The logo file is drawn on white paper, which on the window's grey would
show as a white block. The app crops the emblem from it and lifts the
artwork off the paper as it loads, so no second copy of the logo is kept:
the paper around the artwork becomes transparent, its antialiased edge is unmixed from the
paper colour so that no light fringe shows, and the white inside the
artwork is kept. On macOS the window stays light in dark mode, as on
Windows, since the logo's navy lettering would all but vanish on a dark
window.

When Go is pressed, if earlier results would be replaced, the app lists
them and asks first. The work runs in a background thread, with a progress
bar; every step is disabled until it ends. Then the window says how many
letters the PDF had and links each output that was made: a link opens it
in Finder or File Explorer, by a click, or by Return or space when it has
the focus. **Start Over** clears every step; **Quit** asks first if the
work is still running. A failure is shown in a dialog, and the steps can
be used again.

The window follows the [ParishKit UI conventions](../ui-conventions/spec.md)
where a desktop window can: its links are underlined, not only coloured
([UI-A-006](../ui-conventions/spec.md#accessibility)), and their colour
meets 4.5:1 on the window's background
([UI-A-001](../ui-conventions/spec.md#accessibility)). The rest of those
conventions are about web pages, which Statements has none of: it ships
no HTML, CSS or JavaScript.

## Processes

The app starts one program: the desktop's opener (`open` on macOS,
`xdg-open` on Linux; Windows needs none) when a link is clicked. The build
starts git, PyInstaller and ditto. Each goes through
`parishkit.statements.processes.run`, which meets the
[process-safety rules](../process-safety/spec.md) this way:

- an argument vector, never a shell
  ([PS-R-001](../process-safety/spec.md#starting-programs));
- no program starts while a signal is blocked or ignored
  ([PS-R-003](../process-safety/spec.md#starting-programs)): a desktop app
  or a CI job starts with none, so the call is refused rather than wrapped
  as `parishkit.child_start` wraps it, whose wrapper would start a built
  app again, and which does not run on Windows;
- a group of its own, standard input from `/dev/null`, and its output read
  to the end ([PS-R-004, PS-R-005](../process-safety/spec.md#starting-programs));
- a time limit: 10 seconds for the opener, 60 for git and 20 minutes for
  PyInstaller and ditto; past it, TERM to the group, a grace of 5 seconds
  without reaping the leader, KILL to the group, then a wait that reaps it
  ([PS-R-012, PS-R-013, PS-R-015](../process-safety/spec.md#limits-stopping-and-reaping));
  a reaped program is never signalled, and no group below 2 is
  ([PS-R-008, PS-R-009](../process-safety/spec.md#signalling));
- the build catches HUP, INT and TERM, stops the call in progress, and
  then ends by that signal; later signals are counted
  ([PS-R-016](../process-safety/spec.md#limits-stopping-and-reaping));
- the window catches them too, also if they were blocked or ignored when
  it started. Its handler only notes the signal; the window, which looks
  every 100 ms, then stops the work at its next page and waits while the
  work removes its temporary folder, `.new-results-…`, or finishes moving
  the new results in if it has begun, so the earlier results are never
  half replaced. Then it closes and the app ends by that signal. Quitting
  while the work runs stops it the same way. The opener returns at once,
  so a signal during its call acts when it returns, within its limit.

On Windows, which has neither signals nor process groups that can be
signalled, a program past its limit is terminated, which ends it at once.

Every test of this is stubbed
([PS-R-017](../process-safety/spec.md#tests)): Statements' tests replace
`os.killpg` and Popen's signalling with a guard that fails the test, so
they may run on a developer's machine.

## Departures from the repository's conventions

- **No console entry point.** Statements runs from a checkout as
  `python -m parishkit.statements`, and ships only as the built apps. An
  entry point would install a desktop app into both server images. The
  Administrator approved this on 2026-12-18
  ([#3413](https://github.com/epiphany40223/parishkit/issues/3413);
  CLAUDE.md).
- **Timeouts are reported, not recorded**
  ([PS-R-014](../process-safety/spec.md#limits-stopping-and-reaping)). A
  call stopped at its limit is reported on standard error, and the build
  fails; there is no persistent log to write it to. In the build, the CI
  job's log keeps it; the app's only call is the opener, and a failure to
  open a result is not worth a log of its own. The Administrator
  approved this on 2026-12-18
  ([#3414](https://github.com/epiphany40223/parishkit/issues/3414)).
- **Its own Python.** The apps are built with Python 3.14, not the 3.15 of
  ParishKit's images: on 3.15, cryptography (which pdfplumber uses)
  installs a wheel that needs a DLL PyInstaller does not bundle, so the
  Windows app cannot start. The package still imports on 3.12, the oldest
  Python ParishKit supports.
- [SEC-R-001](../security/spec.md#authentication) does not apply: the app
  has no sign-in.

## Code and tests

| Path | Holds |
|---|---|
| `src/parishkit/statements/pdf.py` | Grouping, both outputs, safe replacement |
| `src/parishkit/statements/window.py` | The window |
| `src/parishkit/statements/__main__.py` | Start-up, and the built app's self-test |
| `src/parishkit/statements/processes.py` | The time-limited runner |
| `src/parishkit/statements/build.py` | Packaging: version, icon, PyInstaller, self-test |
| `src/parishkit/statements/release-notes.md` | The download notes added to each release |
| `tests/statements/` | Its tests, on synthetic PDFs (`sample_pdf.py`) |
| `.github/workflows/statements.yml` | Tests, builds and releases |

Statements imports no other ParishKit code, and no other product imports
it (`tests/test_import_boundary.py`). Its tests run only in its own
workflow, without the repository's top conftest
(`--confcutdir tests/statements`); the window's tests need a display, and
there they fail rather than skip without one (`STATEMENTS_REQUIRE_GUI`).
Every test uses synthetic PDFs, drawn with reportlab, with made-up
families.

## Packaging and release

`python -m parishkit.statements.build [--self-test MASTER.pdf]` packages
the app with PyInstaller for the computer it runs on, with the ParishKit
logo from the repository's top (never a copy):

| File | Computer |
|---|---|
| `ParishKit-Statements-X.Y.Z-Windows.exe` | Windows: one file |
| `ParishKit-Statements-X.Y.Z-macOS-AppleSilicon.zip` | Macs with Apple Silicon: holds `ParishKit Statements.app` |
| `ParishKit-Statements-X.Y.Z-macOS-Intel.zip` | Macs with an Intel processor |

X.Y.Z comes from the commit's `statements-vX.Y.Z` tag. Any other build is
a development build, `dev-<commit>` (`dev-pr<N>-<commit>` for a pull
request's), which the window shows as `Development build after X.Y.Z (PR
#N, <commit>)`. The icon is the logo's emblem with Statements' badge, an
envelope in the amber of the logo's third tile; another desktop app would
use the same emblem with a badge of its own. The apps are not signed:
the [release notes](../../../src/parishkit/statements/release-notes.md)
say how to open them the first time.

With `--self-test`, the build runs the built app on a synthetic master
PDF, without showing its window: the app loads its window, logo included,
processes the PDF and exits, writing any error to a file, since a built
Windows app has no console. The build checks both outputs were made.

Statements' versions are its own ([versioning](../intro/spec.md)):
Release Please keeps them in `src/parishkit/statements/version.py` and
`docs/changelog/statements.md`, and tags a merged release pull request
`statements-vX.Y.Z`. Its release pull request is rebuilt only on demand
(`gh workflow run release-please.yml -f product=statements`), and must be
released within about 500 commits of main of a Statements change, which
Release Please would otherwise not read. Release Please makes a draft
release; then `.github/workflows/statements.yml`, on the tag:

1. runs the tests, and builds and self-tests the three apps, as it does
   for every pull request that changes Statements' files;
2. checks the tag: it matches `version.py` and the manifest, it still
   names the commit pushed, and that commit is on main;
3. checks the three apps are exactly those named above, and writes their
   `SHA256SUMS`;
4. attests each app's build provenance;
5. adds the apps, `SHA256SUMS` and the download notes to the draft, and
   publishes it, never as the repository's latest release, which is
   Stewardship's. No asset is ever replaced.

Statements' release needs no full-CI evidence, unlike Stewardship's and
Sync's: its workflow's own tests and self-tests are its evidence.
