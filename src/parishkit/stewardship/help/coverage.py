"""The pull request help check: the help topics a change can make wrong (#3017).

The rules, what a topic covers and the ``Help checked:`` line's form, are in
docs/specs/stewardship/ui/spec.md, "Keeping help accurate"; this module
applies them. ``covered()`` works out each topic's files, ``affected()`` the
topics a change covers, ``checked()`` the topics a description names and
``judge()`` the verdict, whose last line starts ``CI_HELP_CHECK``.

``python -m parishkit.stewardship.help.coverage --body-file pr.md`` checks the
current branch's change from its merge base with ``origin/main`` (``--base``);
``--list`` prints what each topic covers, for the pre-campaign help audit.
CI's help-check job runs it on a pull request's own diff (``--base HEAD^1``
of the test merge commit), with the description as it is when the job runs.
"""

import argparse
import inspect
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from parishkit.child_start import start_child

ROOT = Path(__file__).resolve().parents[4]
TEMPLATES = ROOT / "src/parishkit/stewardship/accounts/templates"
STATIC = ROOT / "src/parishkit/stewardship/accounts/static"
TOPIC_FILE = "src/parishkit/stewardship/help/en/{}.md"
# A file the pages of more topics than this draw is shared UI. The review
# worklist's parts, which the review streams' sections and the hub draw too,
# are past it, so review-lists names them in its covers.
SHARED = 5
# A template's name, in a module's string or a template's include or extends.
TEMPLATE_NAME = re.compile(r"""["'](stewardship/[\w/.-]+\.html)["']""")
# A page script a template loads; vendor libraries are no page's.
STATIC_NAME = re.compile(r"""\{% *static +["'](stewardship/[\w.-]+\.js)["']""")
HEADING = re.compile(r"(#{1,6}) +(.*?)(?: +#+)? *")
# A hunk of a -U0 diff: where its lines start in the new file, and how many.
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
# A "Help checked:" line, perhaps a bulleted, numbered or quoted list item
# (nested too), its label perhaps bold with the colon inside or out: its topics
# and its reason.
CHECKED = re.compile(
    r"^[ \t]*(?:>[ \t]*|(?:[-*+]|\d+[.)])[ \t]+)*(?:\*\*|__)?"
    r"help checked(?:\*\*|__)?:(?:\*\*|__)?[ \t]*"
    r"(.+?)[ \t]+unchanged because[ \t]+(.*)$",
    re.MULTILINE | re.IGNORECASE,
)
# An HTML comment that starts a line, which the rendered description does not
# show, to its end; one left open hides the rest. An inline "<!--" is text.
COMMENT = re.compile(r"^[ \t]*<!--.*?(?:-->|\Z)", re.DOTALL | re.MULTILINE)
PLACEHOLDER = "<reason>"
LINE = "CI_HELP_CHECK"
GIT_SECONDS = 120


def _relative(path):
    """``path`` as git names it: relative to the repository, with ``/``."""
    return Path(path).resolve().relative_to(ROOT).as_posix()


def _templates(text):
    """The template files ``text`` names, those they name in turn, and the
    page scripts those templates load."""
    found, waiting = set(), TEMPLATE_NAME.findall(text)
    while waiting:
        path = TEMPLATES / waiting.pop()
        if path not in found and path.is_file():
            found.add(path)
            template = path.read_text(encoding="utf-8")
            waiting += TEMPLATE_NAME.findall(template)
            found |= {STATIC / name for name in STATIC_NAME.findall(template)}
    return {_relative(path) for path in found if path.is_file()}


def page_files():
    """Each Admin page's files by its key: its view's module and templates.

    The view is the one its URL name resolves to; Django must be set up.
    """
    # Imported here so that the command can set Django up first.
    from django.urls import URLResolver, get_resolver

    from parishkit.stewardship.accounts import admin_navigation as navigation

    def views(patterns, namespace):
        """``(URL name, view)`` of each pattern in the Admin namespace."""
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                yield from views(pattern.url_patterns, pattern.namespace or namespace)
            elif namespace == navigation.NAMESPACE and pattern.name:
                yield pattern.name, pattern.callback

    files = {}
    for name, view in views(get_resolver().url_patterns, None):
        if name in navigation.PAGES and name not in files:
            code = inspect.unwrap(getattr(view, "view_class", view))
            module = Path(inspect.getsourcefile(code))
            files[name] = {_relative(module), *_templates(module.read_text())}
    return files


def covered(topics, pages):
    """Each topic's files by name: its pages' files but shared ones, and ``covers``.

    ``pages`` is ``page_files()``. A page it lacks, which
    test_every_page_has_its_view_module_and_templates reports, adds nothing.
    """
    drawn = {
        slug: set().union(*(pages.get(page.key, set()) for page in topic.pages))
        for slug, topic in topics.items()
    }
    readers = Counter(path for files in drawn.values() for path in files)
    return {
        slug: {path for path in files if readers[path] <= SHARED}
        | set(topics[slug].covers)
        for slug, files in drawn.items()
    }


def anchor(heading):
    """The anchor GitHub gives a Markdown heading's text."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def sections(text):
    """Each heading's anchor, and the lines (from 1) of its section.

    A section runs from its heading to the next heading of its level or
    above, so it holds the sections under it. Fenced examples hold none.
    """
    lines, headings, fence = text.split("\n"), [], None
    for number, line in enumerate(lines, 1):
        if line.startswith(("```", "~~~")):
            marker = line[:3]
            fence = None if fence == marker else marker if fence is None else fence
        elif fence is None and (found := HEADING.fullmatch(line)):
            headings.append((number, len(found[1]), anchor(found[2])))
    spans = {}
    for index, (start, level, name) in enumerate(headings):
        ends = (line for line, deeper, _ in headings[index + 1 :] if deeper <= level)
        spans.setdefault(name, range(start, next(ends, len(lines) + 1)))
    return spans


def hunk_lines(diff):
    """The new file's lines a ``-U0`` diff changes; a removal counts the line
    before it."""
    lines = set()
    for start, count in HUNK.findall(diff):
        start, count = int(start), int(count or 1)
        lines.update(range(start, start + count) if count else (start,))
    return lines


def _git(*args):
    """The output of a git command run in the repository.

    Started through start_child, like every child in package code (PS-R-003);
    a command that outlasts GIT_SECONDS is stopped and the timeout raised, and
    a failing one raises CalledProcessError, as ``subprocess.run`` would.
    """
    command = ["git", *args]
    process = start_child(
        command,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        out, err = process.communicate(timeout=GIT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        print(
            f"help check: stopped {' '.join(command)} after {GIT_SECONDS} s",
            file=sys.stderr,
        )
        raise
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command, out, err)
    return out


def changes(base, specs):
    """``{path: lines}``: each path changed since ``base``'s merge base with HEAD.

    The lines, in HEAD's file, are worked out only for the paths in ``specs``;
    every other path has none. Renames count as a removal and an addition.
    """
    span = f"{base}...HEAD"
    names = _git("diff", "--name-only", "--no-renames", "-z", span).split("\0")
    found = {name: set() for name in names if name}
    for path in sorted(set(specs) & found.keys()):
        diff = _git("diff", "-U0", "--no-color", "--no-ext-diff", span, "--", path)
        found[path] = hunk_lines(diff)
    return found


def _text(path):
    """A spec file's text in the working tree; empty when it is gone."""
    file = ROOT / path
    return file.read_text(encoding="utf-8") if file.is_file() else ""


def within(name, path):
    """Whether a changed file ``name`` is the covered ``path``, or is under it
    when ``path`` is a folder (ending in ``/``)."""
    return name == path or (path.endswith("/") and name.startswith(path))


def affected(topics, files, changed, text=_text):
    """``{topic: what of it changed}``, for each topic the change covers.

    ``files`` is ``covered()``, ``changed`` is ``changes()`` and ``text(path)``
    a spec's text. A spec section whose anchor is gone counts as changed.
    """
    found = {}
    for slug, topic in topics.items():
        hits = {name for path in files[slug] for name in changed if within(name, path)}
        for spec in topic.specs:
            path, _hash, name = spec.partition("#")
            if path in changed:
                span = sections(text(path)).get(name)
                if span is None or changed[path] & set(span):
                    hits.add(spec)
        if hits:
            found[slug] = sorted(hits)
    return found


def checked(body):
    """The topics a description's ``Help checked:`` lines name with a real
    reason, as the spec's "Keeping help accurate" defines them."""
    names = set()
    for topics, reason in CHECKED.findall(COMMENT.sub("", body)):
        if re.search(r"\w", reason.replace(PLACEHOLDER, "")):
            names.update(name.strip(".:") for name in re.split(r"[,;\s`*]+", topics))
    return names - {""}


def judge(found, changed, body):
    """``(report lines, passed)`` for the topics ``affected()`` found.

    Each must be changed too, or named in a ``Help checked:`` line of the
    pull request's description, ``body``.
    """
    named, lines, missing = checked(body), [], []
    for slug, hits in sorted(found.items()):
        if TOPIC_FILE.format(slug) in changed:
            state = "changed"
        elif slug in named:
            state = "checked in the description"
        else:
            state, missing = "NOT CHECKED", [*missing, slug]
        lines.append(f"  {slug}: {state}; covers {', '.join(hits)}")
    if missing:
        lines += [
            "Change each topic NOT CHECKED to match what the code does, or add",
            "this line to the pull request's description, with your reason:",
            f"Help checked: {', '.join(missing)} unchanged because {PLACEHOLDER}",
            f"{LINE} fail: not checked: {', '.join(missing)}",
        ]
    elif found:
        lines.append(f"{LINE} ok: changed or checked: {', '.join(sorted(found))}")
    else:
        lines.append(f"{LINE} ok: no help topic covers this change")
    return lines, not missing


def listing(topics, files):
    """Report lines of what each topic covers, for the help audit."""
    lines = []
    for slug, topic in sorted(topics.items()):
        lines.append(f"{slug} ({topic.audience}, {topic.phase}): {topic.title}")
        lines += [f"  page {page}" for page in topic.pages]
        lines += [f"  file {path}" for path in sorted(files[slug])]
        lines += [f"  spec {spec}" for spec in topic.specs]
    return lines


def main(argv=None):
    """Check the current branch's change, or list what each topic covers.

    Exits 0 when every topic the change covers is changed or checked, 1 when
    one is not, and 2 on a usage or git error.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--base", default="origin/main", help="compare from the merge base with this"
    )
    parser.add_argument(
        "--body-file", type=Path, help="the pull request's description, if any"
    )
    parser.add_argument(
        "--list", action="store_true", help="list what each topic covers"
    )
    args = parser.parse_args(argv)
    # The topics and the page registry need Django, set up as the tests do.
    os.environ.setdefault(
        "DJANGO_SETTINGS_MODULE", "parishkit.stewardship.settings.test"
    )
    import django

    django.setup()
    from .topics import load_topics

    topics = load_topics()
    files = covered(topics, page_files())
    if args.list:
        print("\n".join(listing(topics, files)))
        return 0
    specs = {
        spec.partition("#")[0] for topic in topics.values() for spec in topic.specs
    }
    try:
        changed = changes(args.base, specs)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        # A timeout's stderr may be bytes, or None.
        detail = error.stderr if isinstance(error.stderr, str) else ""
        print(f"help check: git failed: {error} {detail.strip()}", file=sys.stderr)
        return 2
    body = args.body_file.read_text(encoding="utf-8") if args.body_file else ""
    lines, passed = judge(affected(topics, files, changed), changed, body)
    print("\n".join(["Help topics this change covers:", *lines]))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
