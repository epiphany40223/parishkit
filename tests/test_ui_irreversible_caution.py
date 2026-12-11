"""Every caution about what cannot be undone is the family's (UI-R-024, #3050).

The family's irreversible caution, ``parishkit/irreversible-caution.html``,
is the one look of every such caution in every product: the warning notice
with the warning icon. This guard reads every product's templates and
scripts in this checkout: a phrase that says something cannot be undone,
recalled, restored or resumed, is not restored, or that an action
permanently ends something, must be the words of that partial, passed to
it directly or through Stewardship's confirmation dialog, whose caution
slot draws it, and handed nowhere else. The dialog's
caution slot in turn carries nothing but such a caution; any other note
beside an action is its plain_note. Comments, and a few reviewed sentences
that describe what a page does or what an action did rather than caution
before one, are exempt, each named below. That each caution draws the
warning tone and icon is checked in the browser
(tests/stewardship/browser/test_irreversible_caution.py).
"""

import re
from pathlib import Path

import pytest

# This checkout's package, not whichever one the interpreter imports: a
# worktree run without PYTHONPATH would otherwise check another tree.
SRC = Path(__file__).resolve().parents[1] / "src" / "parishkit"
COMPONENT = "parishkit/irreversible-caution.html"
DIALOG = "stewardship/components/confirm-dialog.html"
# What says an action cannot be taken back, or that it permanently ends
# something (Cancel setup; the Administrator's call, 2026-12-11).
# Whitespace is collapsed before matching (collapse), so a phrase wrapped
# over two lines is still found.
CAUTION = re.compile(
    r"(?:cannot|can[’']t|can\s+not)\s+be\s+(?:undone|recalled|restored|resumed)"
    r"|(?:is|are)\s+not\s+restored|never\s+recalled|cannot\s+undo"
    r"|permanently\s+ends?\b",
    re.I,
)
COMMENT = re.compile(r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}|{#.*?#}", re.S)
ABOUT = re.compile(r"{%\s*aboutpage\b.*?{%\s*endaboutpage\s*%}", re.S)
# A translated string kept in a variable, the way a caller names a caution.
KEPT = re.compile(
    r"""{%\s*translate\s+(?:"[^"]*"|'[^']*')\s+as\s+(?P<name>\w+)\s*%}"""
    r"|{%\s*blocktranslate\b[^%]*\basvar\s+(?P<block>\w+)[^%]*%}"
    r".*?{%\s*endblocktranslate\s*%}",
    re.S,
)
TAG = re.compile(r"{%.*?%}", re.S)
# A caution given as a literal, plain or marked for translation: its words.
LITERAL_CAUTION = re.compile(r"""\bcaution=(?:_\()?["']([^"']*)["']""")
# An include of the family's caution or of the confirmation dialog, whose
# caution= argument draws it.
CAUTION_INCLUDE = re.compile(
    r"""{%\s*include\s+["'](?:"""
    + re.escape(COMPONENT)
    + "|"
    + re.escape(DIALOG)
    + r""")["']"""
)
DIALOG_INCLUDE = re.compile(r"""{%\s*include\s+["']""" + re.escape(DIALOG) + "[\"']")
# About sentences that describe what a step does, in an About panel, rather
# than caution before an action (UI-R-005's page help): the template, and
# words of the sentence that must stay inside its About panel.
ABOUT_TEXT = {
    (
        "stewardship/accounts/templates/stewardship/go-live-check.html",
        "Starting deletes the Testing data, which cannot be restored",
    ),
    (
        "stewardship/accounts/templates/stewardship/go-live-confirm.html",
        "Testing data deleted earlier cannot be restored.",
    ),
    (
        "stewardship/accounts/templates/stewardship/schedule-settings.html",
        "Delete asks first, then removes the schedule; email already sent is "
        "never recalled.",
    ),
    (
        "stewardship/accounts/templates/stewardship/go-live-prepare.html",
        "Stop go-live returns the campaign to a Testing draft; Testing data "
        "already deleted is not restored.",
    ),
    (
        "stewardship/accounts/templates/stewardship/production-progress.html",
        "It returns the campaign to a Testing draft; Testing data deleted "
        "earlier is not restored, and going live again starts from Check.",
    ),
}
# Other reviewed words that are not a caution before an action, anywhere
# in their template: the template and the words, and why each is not one.
RECORDS = {
    (
        "stewardship/accounts/templates/stewardship/automation-notices.html",
        "An automation session took an action that cannot be undone",
    ): "A record of what an action already did",
    (
        "stewardship/accounts/templates/stewardship/setup-cancel-form.html",
        "This cannot undo a completed setup.",
    ): "What Cancel setup does not reach, not what it cannot take back",
    (
        "sync/modules/templates/sync/modules/history.html",
        "is the current one, so it can't be restored.",
    ): "Why Restore is unavailable for the current revision",
}
# A script's strings, kept, and its comments, blanked: a "//" inside a
# string ("https://…") is not a comment. A regular expression literal that
# holds a quote or "//" can still mislead it; the worst that does is keep
# a comment, which fails loudly rather than hiding a caution.
SCRIPT_TOKEN = re.compile(
    r'"(?:\\.|[^"\\\n])*"'
    r"|'(?:\\.|[^'\\\n])*'"
    r"|`(?:\\.|[^`\\])*`"
    r"|/\*.*?\*/"
    r"|//[^\n]*",
    re.S,
)


def blank(match):
    """A comment's text as spaces and its line breaks, so offsets and line
    numbers stay where they were."""
    return re.sub(r"[^\n]", " ", match.group(0))


def uncomment_script(match):
    """A script token as it should be read: a string as it is, a comment
    blanked (blank)."""
    token = match.group(0)
    return token if token[0] in "\"'`" else blank(match)


def collapse(text):
    """``text`` with each run of whitespace as one space, and for each of
    its characters the offset in ``text`` it came from.

    A caution wrapped over two lines then reads as one phrase, and the
    offsets still name the line it starts on.
    """
    out, where = [], []
    for index, char in enumerate(text):
        if char.isspace():
            if out and out[-1] == " ":
                continue
            char = " "
        out.append(char)
        where.append(index)
    return "".join(out), where


def handed_on(text, name):
    """Whether the template ``text`` hands its kept variable ``name`` to
    the family's caution, and only there.

    Every argument that names it is a ``caution=`` of an include of the
    partial or the confirmation dialog, at least one does, and it is never
    written out ({{ name }}) on its own. So one legitimate pass does not
    let the same words be drawn some other way too.
    """
    if re.search(r"{{\s*" + name + r"\b", text):
        return False
    given = False
    for tag in TAG.finditer(text):
        for key in re.findall(r"(\w+)\s*=\s*" + name + r"\b", tag.group(0)):
            if key != "caution" or not CAUTION_INCLUDE.match(tag.group(0)):
                return False
            given = True
    return given


def literal_cautions(text):
    """The spans of every literal ``caution="…"`` (or ``_("…")``) given to
    the partial or the dialog in ``text``."""
    return [
        (tag.start() + found.start(1), tag.start() + found.end(1))
        for tag in TAG.finditer(text)
        if CAUTION_INCLUDE.match(tag.group(0))
        for found in LITERAL_CAUTION.finditer(tag.group(0))
    ]


def exempt(relative, text):
    """The spans of ``text`` that are the template ``relative``'s reviewed
    words: its About sentences, each inside an About panel, and its
    records."""
    places = [panel.span() for panel in ABOUT.finditer(text)]
    spans = []
    for path, words in ABOUT_TEXT | RECORDS.keys():
        if path != relative:
            continue
        for start, end in places if (path, words) in ABOUT_TEXT else [(0, len(text))]:
            found = text.find(words, start, end)
            if found >= 0:
                spans.append((found, found + len(words)))
    return spans


def readings(relative, source):
    """Each caution phrase of ``source`` (a template's text), as
    ``(relative, line, kind)``: ``kind`` is "caution" when it is the
    family's caution's words, "exempt" for reviewed words, and "stray"
    otherwise."""
    text, where = collapse(COMMENT.sub(blank, source))
    kept = [
        (found.start(), found.end(), found.group("name") or found.group("block"))
        for found in KEPT.finditer(text)
    ]
    literal = literal_cautions(text)
    allowed = exempt(relative, text)
    found = []
    for phrase in CAUTION.finditer(text):
        at = phrase.start()
        names = [name for start, end, name in kept if start <= at < end]
        if any(handed_on(text, name) for name in names) or any(
            start <= at < end for start, end in literal
        ):
            kind = "caution"
        elif any(start <= at < end for start, end in allowed):
            kind = "exempt"
        else:
            kind = "stray"
        found.append((relative, source.count("\n", 0, where[at]) + 1, kind))
    return found


def strays(relative, source):
    """Each ``(relative, line)`` of ``source`` (a template's text) that
    says something cannot be undone outside the family's caution."""
    return [
        (name, line)
        for name, line, kind in readings(relative, source)
        if kind == "stray"
    ]


def dialog_notes(relative, source):
    """Each ``(relative, line)`` where ``source`` gives the confirmation
    dialog a caution that says nothing cannot be undone: such a note is
    the dialog's plain_note, so the warning look stays for what is
    irreversible (UI-R-024)."""
    text, where = collapse(COMMENT.sub(blank, source))
    words = {}
    for found in KEPT.finditer(text):
        words[found.group("name") or found.group("block")] = found.group(0)
    found = []
    for tag in TAG.finditer(text):
        if not DIALOG_INCLUDE.match(tag.group(0)):
            continue
        given = re.search(LITERAL_CAUTION.pattern + r"|\bcaution=(\w+)", tag.group(0))
        if given is None:
            continue
        said = given.group(1) if given.group(2) is None else words.get(given.group(2))
        # An empty caution says nothing; a context variable is the caller's
        # caller's to check.
        if said and not CAUTION.search(said):
            found.append((relative, source.count("\n", 0, where[tag.start()]) + 1))
    return found


def script_strays(relative, source):
    """Each ``(relative, line)`` of a script that says something cannot be
    undone outside a comment: a script never builds a caution of its own."""
    text, where = collapse(SCRIPT_TOKEN.sub(uncomment_script, source))
    return [
        (relative, source.count("\n", 0, where[phrase.start()]) + 1)
        for phrase in CAUTION.finditer(text)
    ]


def templates():
    """Every product's and the family's templates, by path under the
    package."""
    for path in sorted(SRC.glob("**/templates/**/*.html")):
        yield str(path.relative_to(SRC)), path.read_text(encoding="utf-8")


def scripts():
    """Every product's and the family's own scripts (not vendored ones), by
    path under the package."""
    for path in sorted(SRC.glob("**/static/**/*.js")):
        if "vendor" not in path.parts:
            yield str(path.relative_to(SRC)), path.read_text(encoding="utf-8")


def test_the_guard_reads_this_checkouts_templates_and_scripts():
    """Not vacuous: the guard reads this checkout's many templates, the
    partial and the dialog among them, and its scripts, and finds the
    cautions known to be drawn through the partial."""
    sources = dict(templates())
    assert len(sources) > 200
    assert f"ui/templates/{COMPONENT}" in sources
    assert f"stewardship/accounts/templates/{DIALOG}" in sources
    assert "stewardship/accounts/static/stewardship/ui-v1.js" in dict(scripts())
    drawn = [
        name
        for name, text in sources.items()
        for _, _, kind in readings(name, text)
        if kind == "caution"
    ]
    # Revoke automation sessions, Delete hosted files, Remove past campaign
    # years, Delete scheduled email, Cancel this change, the schedule
    # reviews, Start go-live, Confirm Production, Cancel go-live, Stop
    # go-live, Update ParishSoft, and Cancel setup on Initial setup and on
    # Finishing setup; more may follow.
    assert len(drawn) >= 13


def test_every_caution_about_what_cannot_be_undone_is_the_familys():
    """No template says something cannot be undone, recalled, restored or
    resumed, or is not restored, but through the family's irreversible
    caution (UI-R-024)."""
    assert [stray for name, text in templates() for stray in strays(name, text)] == []


def test_the_dialogs_caution_is_only_for_what_cannot_be_undone():
    """Every caution= given to the confirmation dialog says what cannot be
    undone; any other note is its plain_note (UI-R-024)."""
    assert [
        note for name, text in templates() for note in dialog_notes(name, text)
    ] == []


def test_no_script_builds_a_caution_of_its_own():
    """The scripts only show or hide a caution the templates drew."""
    found = [stray for name, text in scripts() for stray in script_strays(name, text)]
    assert found == []


def test_each_reviewed_exemption_is_still_where_it_was():
    """The exemptions name words that exist, an About sentence still in
    its About panel, so a reworded or moved one is reviewed again rather
    than silently exempt."""
    sources = dict(templates())
    for relative, words in ABOUT_TEXT | RECORDS.keys():
        text, _ = collapse(COMMENT.sub(blank, sources[relative]))
        assert [text[start:end] for start, end in exempt(relative, text)] == [words]


def test_the_confirmation_dialog_draws_its_caution_with_the_family_partial():
    """Stewardship's confirmation dialog draws its caution slot, marked or
    not, only through the family's partial, and its plain note as a plain
    notice."""
    text = COMMENT.sub(
        blank, dict(templates())[f"stewardship/accounts/templates/{DIALOG}"]
    )
    assert text.count(f'{{% include "{COMPONENT}" %}}') == 2
    assert "{{ caution }}" not in text
    assert "<div data-confirm-caution-marked hidden>" in text
    assert (
        '{% if plain_note %}<p class="notice">{{ plain_note }}</p>{% endif %}' in text
    )


def test_the_guard_finds_a_caution_drawn_any_other_way():
    """Mutation checks: a plain notice, a variable never given to the
    caution, a script's string, and an exempt About sentence copied out of
    its panel are each named; comments are not."""
    page = "stewardship/accounts/templates/stewardship/hosted-files.html"
    plain = '<p class="notice">{% translate "This cannot be undone." %}</p>'
    assert strays(page, plain) == [(page, 1)]
    kept = (
        '{% translate "Email already sent is never recalled." as words %}\n'
        "<p>{{ words }}</p>"
    )
    assert strays(page, kept) == [(page, 1)]
    given = kept.replace(
        "<p>{{ words }}</p>",
        '{% include "parishkit/irreversible-caution.html" with caution=words %}',
    )
    assert strays(page, given) == []
    through = kept.replace(
        "<p>{{ words }}</p>",
        f'{{% include "{DIALOG}" with dialog_id="x" caution=words %}}',
    )
    assert strays(page, through) == []
    block = (
        "{% blocktranslate asvar words %}Deleted data cannot be restored."
        "{% endblocktranslate %}"
        '{% include "parishkit/irreversible-caution.html" with caution=words %}'
    )
    assert strays(page, block) == []
    noted = "{% comment %}This cannot be undone.{% endcomment %}{# never recalled #}"
    assert strays(page, noted) == []
    about = "stewardship/accounts/templates/stewardship/go-live-confirm.html"
    words = "Testing data deleted earlier cannot be restored."
    inside = f'{{% aboutpage "x" %}}<p>{words}</p>{{% endaboutpage %}}'
    assert strays(about, inside) == []
    assert strays(about, f"<p>{words}</p>\n{inside}") == [(about, 1)]
    assert strays(page, inside) == [(page, 1)]
    script = "// cannot be undone\nshow('This cannot be undone.');"
    assert script_strays("x.js", script) == [("x.js", 2)]


@pytest.mark.parametrize(
    "words",
    [
        "Deleted data is not restored.",
        "Sent messages are not restored.",
        "This can't be undone.",
        "This can’t be undone.",
        "This can not be recalled.",
        "A cancelled change cannot be resumed.",
        "Stopping cannot undo a completed step.",
        "This will permanently end your attempt.",
        "Cancel permanently ends this attempt.",
    ],
)
def test_the_guard_names_each_wording_of_a_caution(words):
    """Mutation checks for each wording the pattern covers: each, as a
    plain notice, is named; given to the partial, it is not."""
    page = "stewardship/accounts/templates/stewardship/hosted-files.html"
    assert strays(page, f'<p class="notice">{{% translate "{words}" %}}</p>') == [
        (page, 1)
    ]
    given = (
        f'{{% translate "{words}" as words %}}'
        '{% include "parishkit/irreversible-caution.html" with caution=words %}'
    )
    assert strays(page, given) == []


def test_the_guard_reads_a_caution_wrapped_over_lines():
    """A caution wrapped over two lines is still found, and named by the
    line it starts on."""
    page = "stewardship/accounts/templates/stewardship/hosted-files.html"
    wrapped = (
        '<p>\n<p class="notice">{% blocktranslate trimmed %}This cannot be\n'
        "    undone.{% endblocktranslate %}</p>"
    )
    assert strays(page, wrapped) == [(page, 2)]
    script = "show(`This cannot\n  be undone.`);"
    assert script_strays("x.js", script) == [("x.js", 1)]


def test_one_legitimate_pass_does_not_exempt_other_uses():
    """A kept caution given to the partial is still named when the same
    variable is also written out, or handed to anything but the caution
    (UI-R-024)."""
    page = "stewardship/accounts/templates/stewardship/hosted-files.html"
    kept = '{% translate "This cannot be undone." as words %}'
    partial = '{% include "parishkit/irreversible-caution.html" with caution=words %}'
    assert strays(page, kept + partial) == []
    assert strays(page, kept + partial + '<p class="notice">{{ words }}</p>') == [
        (page, 1)
    ]
    assert strays(
        page, kept + f'{{% include "{DIALOG}" with body=words caution=words %}}'
    ) == [(page, 1)]
    assert strays(page, kept + '{% include "other.html" with caution=words %}') == [
        (page, 1)
    ]


def test_a_dialog_caution_that_is_not_about_what_cannot_be_undone_is_named():
    """Mutation checks: a note that says what can still be done, given to
    the dialog as its caution, is named; as its plain_note, or as a real
    caution, it is not (UI-R-024)."""
    page = "stewardship/accounts/templates/stewardship/signed-in-sessions.html"
    note = '{% translate "They can sign in again with Google." as words %}\n'

    def dialog(arguments):
        """An include of the confirmation dialog with ``arguments``."""
        return f'{{% include "{DIALOG}" with {arguments} %}}'

    assert dialog_notes(page, note + dialog("caution=words")) == [(page, 2)]
    assert dialog_notes(page, note + dialog("plain_note=words")) == []
    assert dialog_notes(page, dialog('caution="Nothing is lost."')) == [(page, 1)]
    real = dialog('caution="This cannot be undone." caution_marked=True')
    assert dialog_notes(page, real) == []
    assert dialog_notes(page, dialog('caution=""')) == []
    assert dialog_notes(page, dialog('caution=_("Nothing is lost.")')) == [(page, 1)]
    literal = dialog('caution=_("This cannot be undone.")')
    assert dialog_notes(page, literal) == [] and strays(page, literal) == []


def test_a_script_string_holding_a_url_is_still_read():
    """A "//" inside a script's string is not a comment, so the rest of
    the line is still read."""
    script = 'const a = "see https://x.org " + "This cannot be undone.";'
    assert script_strays("x.js", script) == [("x.js", 1)]
    assert script_strays("x.js", "const a = 1; // This cannot be undone.") == []
    assert script_strays("x.js", "/* This\ncannot be undone. */ const a = 1;") == []


@pytest.mark.parametrize(
    ("template", "words"),
    [
        (
            "stewardship/accounts/templates/stewardship/setup-cancel-form.html",
            "This will permanently end your initial setup attempt.",
        ),
        (
            "stewardship/accounts/templates/stewardship/setup.html",
            "Cancel permanently ends this attempt and clears its temporary "
            "settings. A new login is required to restart.",
        ),
    ],
)
def test_cancel_setup_cautions_through_the_family_partial(template, words):
    """Cancel setup, on Finishing setup and on Initial setup, says that it
    permanently ends the attempt through the family's caution (UI-R-024;
    the Administrator's call, 2026-12-11), and its plain line keeps what
    stays as it was out of the warning."""
    text, _ = collapse(COMMENT.sub(blank, dict(templates())[template]))
    assert [kind for _, _, kind in readings(template, text)].count("caution") == 1
    kept = re.search(r'{%\s*translate\s+"([^"]*)"\s+as\s+cancel_caution\s*%}', text)
    assert kept and kept[1] == words
    assert f'{{% include "{COMPONENT}" with caution=cancel_caution %}}' in text
