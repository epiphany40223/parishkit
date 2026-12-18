"""Build the Statements desktop app for the platform this runs on.

``python -m parishkit.statements.build [--self-test MASTER.pdf]`` packages
the app with PyInstaller (docs/specs/statements/spec.md, "Packaging"):

- macOS: dist/statements/ParishKit-Statements-VERSION-macOS-ARCH.zip,
  which holds "ParishKit Statements.app";
- Windows: dist/statements/ParishKit-Statements-VERSION-Windows.exe, one
  file.

VERSION comes from the commit's ``statements-vX.Y.Z`` tag; a commit without
one is a development build (see version_names()). With ``--self-test``, the
built app processes MASTER.pdf (``python tests/statements/sample_pdf.py
MASTER.pdf`` writes a synthetic one) and its output is checked.

Run from a checkout with the statements extra and requirements/
statements.txt installed; the ParishKit logo at the repository's top is
both the window's logo and, cropped and badged, the app's icon.
"""

import argparse
import os
import platform
import shutil
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from parishkit.statements import logo, processes

ROOT = Path(__file__).resolve().parents[3]
BUILD = ROOT / "build" / "statements"
DIST = ROOT / "dist" / "statements"
LOGO = ROOT / "parishkit-logo.png"
ENTRY = Path(__file__).resolve().parent / "__main__.py"

APP_NAME = "ParishKit Statements"
FILE_NAME = "ParishKit-Statements"
BUNDLE_ID = "io.github.epiphany40223.parishkit.statements"
# Statements' release tags (tools/release_tags.py's STATEMENTS_TAG_PREFIX).
TAG_PREFIX = "statements-v"
# The file the built window reads its version from (window.VERSION_FILE).
VERSION_FILE = "version.txt"

ICON_SIZE = 1024
# Statements' badge, on the emblem's corner: an envelope, in the amber of the
# logo's third tile. Another ParishKit app can use the same emblem with a
# badge of its own.
BADGE_COLOR = "#E7A83D"
BADGE_CENTER = (768, 768)
BADGE_RADIUS = 215
BADGE_RING = 30
# Draw the badge this many times bigger, then shrink it, to smooth its edges.
BADGE_SCALE = 4

MAC_ARCH_NAMES = {"arm64": "AppleSilicon", "x86_64": "Intel"}
# How long a git command may take (PS-R-012).
GIT_TIMEOUT = 60
# How long PyInstaller and ditto may take.
PACKAGE_TIMEOUT = 1200
# The app's own self-test gives up after 120 seconds.
SELF_TEST_TIMEOUT = 300
SELF_TEST_ERROR_FILE = "self-test-error.txt"


def git(*args):
    """A git command's output in ROOT, or "" when it fails."""
    status, output = processes.run(["git", "-C", ROOT, *args], GIT_TIMEOUT)
    return output.strip() if status == 0 else ""


def run_step(argv, limit):
    """Run one step of the build, show its output, and exit if it fails."""
    status, output = processes.run(argv, limit)
    print(output, end="", flush=True)
    if status != 0:
        sys.exit(f"{argv[0]} failed (exit {status})")


def version_names(tag, last_tag, commit, pr_number):
    """The version for the file names, and the text the window shows.

    tag is the commit's own release tag ("statements-v1.2.0"), if any;
    last_tag the newest release tag before it, if any; commit its short
    hash; and pr_number its pull request's number, if built for one:

    - "1.2.0" and "Version 1.2.0", for a commit tagged statements-v1.2.0;
    - "dev-pr10-a6b9a12" and "Development build after 1.2.0 (PR #10,
      a6b9a12)", for a later commit in pull request 10.
    """
    if tag:
        version = tag.removeprefix(TAG_PREFIX)
        return version, f"Version {version}"
    after = f" after {last_tag.removeprefix(TAG_PREFIX)}" if last_tag else ""
    pr = [f"pr{pr_number}"] if pr_number else []
    where = [f"PR #{pr_number}"] if pr_number else []
    return (
        "-".join(["dev", *pr, commit]),
        f"Development build{after} ({', '.join([*where, commit])})",
    )


def build_version():
    """version_names() for the commit being built: SOURCE_COMMIT (and
    PR_NUMBER), from the workflow, or else HEAD."""
    commit = os.environ.get("SOURCE_COMMIT") or "HEAD"
    match = f"{TAG_PREFIX}*"
    return version_names(
        tag=git("describe", "--tags", "--exact-match", "--match", match, commit),
        last_tag=git("describe", "--tags", "--abbrev=0", "--match", match, commit),
        commit=git("rev-parse", "--short", commit) or "unknown",
        pr_number=os.environ.get("PR_NUMBER", ""),
    )


def make_emblem():
    """The logo's emblem, on a white square of ICON_SIZE."""
    emblem = Image.open(LOGO).convert("RGBA").crop(logo.EMBLEM)
    side = max(emblem.size)
    square = Image.new("RGBA", (side, side), "white")
    square.paste(emblem, ((side - emblem.width) // 2, (side - emblem.height) // 2))
    return square.resize((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)


def make_badge():
    """The badge, on a clear square of ICON_SIZE: a white-ringed circle
    holding a white envelope."""
    k = BADGE_SCALE
    badge = Image.new("RGBA", (ICON_SIZE * k,) * 2, (0, 0, 0, 0))
    draw = ImageDraw.Draw(badge)
    x, y = (c * k for c in BADGE_CENTER)
    r = BADGE_RADIUS * k
    ring = r + BADGE_RING * k
    draw.ellipse((x - ring, y - ring, x + ring, y + ring), "white")
    draw.ellipse((x - r, y - r, x + r, y + r), BADGE_COLOR)
    # The envelope, and its flap.
    w, h = 0.6 * r, 0.42 * r
    left, top, right, bottom = x - w, y - h, x + w, y + h
    draw.rounded_rectangle((left, top, right, bottom), radius=0.05 * r, fill="white")
    inset = 0.07 * r
    draw.line(
        [(left + inset, top + inset), (x, y + 0.08 * r), (right - inset, top + inset)],
        fill=BADGE_COLOR,
        width=round(0.09 * r),
        joint="curve",
    )
    return badge.resize((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)


def make_icon_image():
    """The app icon: the ParishKit emblem, with Statements' badge."""
    return Image.alpha_composite(make_emblem(), make_badge())


def make_icon():
    """Write the app icon (.icns on macOS, .ico elsewhere); return its
    path."""
    suffix = ".icns" if sys.platform == "darwin" else ".ico"
    path = BUILD / f"icon{suffix}"
    BUILD.mkdir(parents=True, exist_ok=True)
    make_icon_image().save(path)
    return path


def write_version_file(text):
    """Write the version text the built window shows; return its path."""
    BUILD.mkdir(parents=True, exist_ok=True)
    path = BUILD / VERSION_FILE
    path.write_text(f"{text}\n", encoding="utf-8")
    return path


def run_pyinstaller(icon, version_file):
    """Package the app into DIST with PyInstaller."""
    args = [
        str(ENTRY),
        "--name",
        APP_NAME,
        "--windowed",
        "--noconfirm",
        "--clean",
        "--icon",
        str(icon),
        "--add-data",
        f"{LOGO}{os.pathsep}.",
        "--add-data",
        f"{version_file}{os.pathsep}.",
        # The package's own source, whatever kind of install the build's
        # Python has of it.
        "--paths",
        str(ROOT / "src"),
        "--distpath",
        str(DIST),
        "--workpath",
        str(BUILD / "pyinstaller"),
        "--specpath",
        str(BUILD),
    ]
    if sys.platform == "darwin":
        args += ["--osx-bundle-identifier", BUNDLE_ID]
    else:
        args += ["--onefile"]
    run_step([sys.executable, "-m", "PyInstaller", *args], PACKAGE_TIMEOUT)


def app_executable():
    """The built app's executable, as PyInstaller left it."""
    if sys.platform == "darwin":
        return DIST / f"{APP_NAME}.app" / "Contents" / "MacOS" / APP_NAME
    return DIST / f"{APP_NAME}.exe"


def package(version):
    """Make the file to publish; return its path."""
    if sys.platform == "darwin":
        arch = MAC_ARCH_NAMES.get(platform.machine(), platform.machine())
        path = DIST / f"{FILE_NAME}-{version}-macOS-{arch}.zip"
        # ditto keeps the app bundle's symbolic links and signature intact.
        run_step(
            ["ditto", "-c", "-k", "--keepParent", DIST / f"{APP_NAME}.app", path],
            PACKAGE_TIMEOUT,
        )
    else:
        path = DIST / f"{FILE_NAME}-{version}-Windows.exe"
        shutil.copyfile(app_executable(), path)
    return path


def self_test(sample_pdf):
    """Run the built app on sample_pdf, and check its output; exit with a
    message when it fails."""
    output = BUILD / "self-test"
    shutil.rmtree(output, ignore_errors=True)
    argv = [app_executable(), "--self-test", sample_pdf, output]
    try:
        code, _ = processes.run(argv, SELF_TEST_TIMEOUT)
        status, failed = f"exit {code}", code != 0
    except processes.TimedOut:
        status, failed = f"no exit after {SELF_TEST_TIMEOUT}s", True
    error_file = output / SELF_TEST_ERROR_FILE
    if failed or error_file.exists():
        details = error_file.read_text() if error_file.exists() else ""
        sys.exit(f"Self-test failed ({status})\n{details}")
    letters = list((output / "individual-letters").glob("*.pdf"))
    # As named by pdf.double_sided_name().
    double_sided = output / f"{Path(sample_pdf).stem}-double-sided.pdf"
    if not letters or not double_sided.exists():
        sys.exit("Self-test failed: the output is missing")
    print(f"Self-test passed: {len(letters)} letters")


def main(argv=None):
    """Build, package and, when asked, self-test the app; an interrupt
    stops the step in progress, then ends the build by its signal."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--self-test", metavar="MASTER_PDF", type=Path)
    args = parser.parse_args(argv)
    processes.catch_interrupts()
    try:
        build(args)
    except processes.Interrupted as interrupt:
        processes.end_by(interrupt.args[0])


def build(args):
    """Build, package and, when asked, self-test the app."""
    version, text = build_version()
    print(f"Building: {text}", flush=True)
    run_pyinstaller(make_icon(), write_version_file(text))
    path = package(version)
    print(f"Built {path}", flush=True)
    if args.self_test:
        self_test(args.self_test)


if __name__ == "__main__":
    main()
