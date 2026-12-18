"""Blanking whole-line comments in shipped scripts and sheets (#3109).

``shipped_bytes`` is what collect-static writes for every first-party
script and stylesheet: each whole-line comment becomes an empty line, so
line numbers still match the source, and a file the rule cannot be sure of
ships whole. One wrong blank would break the Family form, so each case
here names a way a line that starts with ``//`` or ``/*`` is not a comment,
or a comment that must stay.
"""

import time
from pathlib import Path

import pytest

from parishkit.stewardship import static_assets
from parishkit.stewardship.static_assets import (
    blank_comment_lines,
    shipped_bytes,
    strips,
)


def script(text):
    """A script's shipped text, or None when it ships whole."""
    return blank_comment_lines(text, script=True)


def sheet(text):
    """A stylesheet's shipped text, or None when it ships whole."""
    return blank_comment_lines(text, script=False)


@pytest.mark.parametrize(
    ("source", "shipped"),
    [
        # Line comments, indented or not, become empty lines; trailing ones
        # stay with their code.
        ("// why\nrun();\n", "\nrun();\n"),
        (
            "if (a) {\n    // why\n    run(); // and how\n}\n",
            "if (a) {\n\n    run(); // and how\n}\n",
        ),
        # A block comment over several lines keeps one empty line each.
        ("/**\n * Why.\n * @param x it\n */\nrun();\n", "\n\n\n\nrun();\n"),
        ("  /* one */  \nrun();\n", "\nrun();\n"),
        ("/**/\nrun();", "\nrun();"),
        # Its own star does not close it.
        ("/*/ still a comment\n*/\nrun();\n", "\n\nrun();\n"),
        # Code after the */ keeps the whole comment and the code.
        ("/* a\n b */ run();\n// c\n", "/* a\n b */ run();\n\n"),
        ("/* a */ run();\n", "/* a */ run();\n"),
        # A comment on the last line, with no line ending.
        ("run();\n// end", "run();\n"),
        # // and /* inside strings and URLs are text; the next line's
        # comment still goes.
        (
            'const url = "https://example.org/a";\n// c\n',
            'const url = "https://example.org/a";\n\n',
        ),
        ("const glob = '/*';\n// c\n", "const glob = '/*';\n\n"),
        ('const end = "*/";\n/* c */\n', 'const end = "*/";\n\n'),
        ("// see https://example.org/*.js and `this`\nrun();\n", "\nrun();\n"),
        # Regular expressions with // or a quote or a backtick in them.
        ("const slashes = /\\/\\//g;\n// c\n", "const slashes = /\\/\\//g;\n\n"),
        ("const tick = /[`'\"]/;\n// c\n", "const tick = /[`'\"]/;\n\n"),
        ("return /'/.test(x);\n// c\n", "return /'/.test(x);\n\n"),
        # Division, after a name, a number, ")" or a dotted keyword.
        (
            "const half = (a + b) / 2 + 'px';\n// c\n",
            "const half = (a + b) / 2 + 'px';\n\n",
        ),
        ("x = a / b / c + `/`;\n// c\n", "x = a / b / c + `/`;\n\n"),
        ("x = y.return / 2 + '/';\n// c\n", "x = y.return / 2 + '/';\n\n"),
        # After ")" a "/" may be either; here only one reading is valid code
        # (the other leaves a string open), so the line is sure.
        ("if (x) /'/.test(y);\n// c\n", "if (x) /'/.test(y);\n\n"),
        (
            "const half = (a + b) / 2 + 'px/em';\n// c\n",
            "const half = (a + b) / 2 + 'px/em';\n\n",
        ),
        # A name divides, so the backtick opens a template literal whose
        # text holds the next line.
        (
            'x = a / 2 + `b/\n// in template\n"` + /"/.source;\n// c\n',
            'x = a / 2 + `b/\n// in template\n"` + /"/.source;\n\n',
        ),
        # A backtick in a string or a comment opens no template literal.
        ('const q = "`";\n// c\n', 'const q = "`";\n\n'),
        # Template literals: a line of their text that starts with // or /*
        # is text and stays; the code after them strips again.
        (
            "const t = `\n// text\n/* text */\n`;\n// c\n",
            "const t = `\n// text\n/* text */\n`;\n\n",
        ),
        ("const t = `a\\`b\n// text\n`;\n", "const t = `a\\`b\n// text\n`;\n"),
        (
            "const t = `a ${cond ? `\n// text\n` : ''} b`;\n",
            "const t = `a ${cond ? `\n// text\n` : ''} b`;\n",
        ),
        (
            "const t = `${{ a: 1 }.a}\n// text\n`;\n",
            "const t = `${{ a: 1 }.a}\n// text\n`;\n",
        ),
        # A line in a template literal's ${...} is code, so its comment goes.
        ("const t = `a ${\n    // c\n    x} b`;\n", "const t = `a ${\n\n    x} b`;\n"),
        # Licence and tool comments stay.
        ("/*! Example | MIT */\nrun();\n", "/*! Example | MIT */\nrun();\n"),
        ("/**\n * @license MIT\n */\nrun();\n", "/**\n * @license MIT\n */\nrun();\n"),
        ("// @preserve this\nrun();\n", "// @preserve this\nrun();\n"),
        (
            "run();\n//# sourceMappingURL=run.js.map\n",
            "run();\n//# sourceMappingURL=run.js.map\n",
        ),
        # CRLF line endings are kept, on blanked lines too.
        ("// a\r\nrun();\r\n/* b\r\n c */\r\n", "\r\nrun();\r\n\r\n\r\n"),
        # No comments: the same text.
        ("run();\nconst a = 1;\n", "run();\nconst a = 1;\n"),
        ("", ""),
    ],
)
def test_script_lines(source, shipped):
    """Each whole-line comment blanked, nothing else, every line kept."""
    assert script(source) == shipped
    assert shipped.count("\n") == source.count("\n")


@pytest.mark.parametrize(
    "source",
    [
        # A string continued onto the next line with a backslash.
        'const s = "a\\\n// text";\n',
        # A block comment that opens after code, or never closes.
        "run(); /* a\n// b */\n",
        "/* never closed\nrun();\n",
        # A template literal never closed.
        "const t = `a\n// text\n",
        # ")" then "/": read as a regular expression and as division, the
        # rest of the line ends differently, so neither is trusted (the
        # first is right, but only a parser would know).
        "if (x) /`/.test(y) + `/`;\n// c\n",
        # A "/" after an operator that closes no regular expression.
        "x = / 2;\n",
        # An HTML-like comment hides the backtick from the browser, not
        # from a plain reading.
        "--> `\nconst t = `\n// text\n`;\n",
        "x <!-- `\nconst t = `\n// text\n`;\n",
        # Line endings other than LF and CRLF.
        "// a\rrun();\n",
        "// a\u2028run();\n",
    ],
)
def test_script_unsure_ships_whole(source):
    """Wherever the rule could be wrong, the file ships unchanged."""
    assert script(source) is None
    name = "stewardship/example.js"
    assert shipped_bytes(name, source.encode()) == source.encode()


# Template text that a wrong reading of one "/" would take for code: the
# second line is inside a template literal, so blanking it would change
# the string (#3109 review H1). Each ``/`` here follows a token this reader
# cannot class for sure, so both readings are walked; they end the line
# differently, and the file ships whole.
TEMPLATE_TAIL = ' + `b/\n// in template\n"` + /"/.source;\n// c\n'


@pytest.mark.parametrize(
    "source",
    [
        # Keywords that are names here: after a "." that ends the line
        # before, or "of", "await" and "yield" in a classic script.
        "x = foo.\n  return / 2" + TEMPLATE_TAIL,
        "var of = 4; x = of / 2" + TEMPLATE_TAIL,
        "var await = 4; x = await / 2" + TEMPLATE_TAIL,
        "var yield = 4; x = yield / 2" + TEMPLATE_TAIL,
        # Spaces other than space and tab before the "/".
        "a = 4; x = a\f/ 2" + TEMPLATE_TAIL,
        "a = 4; x = a\v/ 2" + TEMPLATE_TAIL,
        "a = 4; x = a\u2003/ 2" + TEMPLATE_TAIL,
        # A keyword then a non-breaking space or BOM: "/" starts a regular
        # expression, and the backtick after it opens a template literal.
        # Read as division instead, the third line's backticks would bring
        # the reading back in step, so only the second line would differ.
        *(
            f"function f() {{ return{space}/`/.source + `\n// in template\n"
            "` + /`/.source; }\n// c\n"
            for space in ("\u00a0", "\ufeff")
        ),
    ],
)
def test_unclassed_token_before_a_slash_never_changes_meaning(source):
    """Wherever the token before a ``/`` is in doubt, both readings must
    agree, so the template text stays: the file ships whole, or strips
    only the real comment on the last line."""
    shipped = source.removesuffix("// c\n") + "\n"
    assert script(source) in (None, shipped)
    assert (
        "// in template" in shipped_bytes("stewardship/a.js", source.encode()).decode()
    )


# These tests guard against runaway work, so they assert the characters
# the reader scanned (its work budget's ``spent``), not the time it took: a
# wall-clock bound measures the runner, and flaked under parallel CI load
# (#3394). Each keeps a generous clock bound only to catch a hang.
HANG_SECONDS = 30


@pytest.fixture
def budgets(monkeypatch):
    """Every work budget the reader opens, in order, to read its ``spent``."""
    opened = []

    class Recorded(static_assets._Budget):
        """A work budget that records itself when opened."""

        def __init__(self, size):
            super().__init__(size)
            opened.append(self)

    monkeypatch.setattr(static_assets, "_Budget", Recorded)
    return opened


# Characters scanned per character of input that a linear read may take.
# Measured 2026-12-18: 1.00 for plain chains, 2.06-2.10 for chains of
# calls (each "/" after ")" is read both ways). A reader change that
# legitimately scans a third time should raise this, with a new measure.
LINEAR_WORK = 3


@pytest.mark.parametrize("count", [1_000, 2_000])
def test_long_division_chain_reads_in_linear_time(count, budgets):
    """A thousand ``/`` on one line read in linear work, with no recursion
    (#3109 review M1): about two characters scanned per character."""
    for chain in (
        "x = " + " / ".join(["a"] * count) + ";\n// c\n",
        "x = " + " / ".join(f"f(a{index})" for index in range(count)) + ";\n// c\n",
    ):
        started = time.monotonic()
        shipped = script(chain)
        assert budgets[-1].spent <= LINEAR_WORK * len(chain)
        assert shipped == chain.removesuffix("// c\n") + "\n"
        assert time.monotonic() - started < HANG_SECONDS


def test_forty_chained_divisions_after_calls_complete_fast(budgets):
    """After ``)`` each ``/`` is read both ways; the ways that meet again
    are read once, so 45 divisions cost about as much per character as
    one."""
    chain = "x = " + " / ".join(f"f(a{index})" for index in range(45)) + ";\n"
    started = time.monotonic()
    shipped = script(chain + "// c\n")
    assert budgets[-1].spent <= LINEAR_WORK * len(chain + "// c\n")
    assert shipped == chain + "\n"
    assert time.monotonic() - started < HANG_SECONDS


def test_work_past_the_budget_ships_whole(budgets):
    """A line built to make every ``/`` scan to its end stops at the work
    budget and ships whole: the reader goes past its limit by at most the
    one scan that crossed it, never on to the end of the quadratic work."""
    source = "x = " + "(a) /[ " * 3_000 + "\n// c\n"
    started = time.monotonic()
    shipped = script(source)
    (budget,) = budgets
    assert budget.limit < budget.spent <= budget.limit + len(source)
    assert shipped is None
    assert time.monotonic() - started < HANG_SECONDS


def test_any_failure_ships_the_file_whole(monkeypatch):
    """A bug in the reader never stops collect-static: the file ships as
    it is (#3109 review M1)."""

    def broken(text, *, script):
        """Fail as a bug would."""
        raise RecursionError

    monkeypatch.setattr(static_assets, "blank_comment_lines", broken)
    data = b"// a\nrun();\n"
    assert shipped_bytes("stewardship/a.js", data) == data


@pytest.mark.parametrize(
    ("source", "shipped"),
    [
        ("/* Why. */\na { color: red; }\n", "\na { color: red; }\n"),
        (
            "a {\n  /* why\n     at length */\n  color: red;\n}\n",
            "a {\n\n\n  color: red;\n}\n",
        ),
        ("a { color: red; } /* trailing */\n", "a { color: red; } /* trailing */\n"),
        # // is no comment in CSS: blanking it would change which rule a
        # broken selector swallows, so it stays.
        (
            "// not a comment\na { color: red; }\n",
            "// not a comment\na { color: red; }\n",
        ),
        ('a::before { content: "/*"; }\n/* c */\n', 'a::before { content: "/*"; }\n\n'),
        (
            "a { background: url(https://example.org/a.png); }\n/* c */\n",
            "a { background: url(https://example.org/a.png); }\n\n",
        ),
        # An unquoted URL may hold /* or a quote, and opens no comment.
        ("a { b: url(x/*y'.png); }\n/* c */\n", "a { b: url(x/*y'.png); }\n\n"),
        ("a { b: url( 'x).png' ); }\n/* c */\n", "a { b: url( 'x).png' ); }\n\n"),
        ("/*! Example | MIT */\na {}\n", "/*! Example | MIT */\na {}\n"),
        # A backslash escapes the next character, so an escaped quote opens
        # no string and an escaped "/" no comment (#3109 review H2).
        ('.a\\" {}\n/* c */\n', '.a\\" {}\n\n'),
        (".a\\/* b {}\n/* c */\n", ".a\\/* b {}\n\n"),
        ("/* a */\r\na {}\r\n", "\r\na {}\r\n"),
        ("a {}\n", "a {}\n"),
    ],
)
def test_stylesheet_lines(source, shipped):
    """Only ``/* … */`` comments are blanked in a stylesheet."""
    assert sheet(source) == shipped


@pytest.mark.parametrize(
    "source",
    [
        'a::before { content: "a\\\n/* text */"; }\n',
        "a {} /* open\n*/\n",
        "/* open\n",
        # A URL the line does not close.
        "a { b: url(x/*y\n/* c */\n",
        # The escaped quote opens no string, so the comment it seemed to
        # hide opens after code and the line does not close it.
        '.a\\" { } /* open "\n/* inner */\n.b { color: red }\n',
    ],
)
def test_stylesheet_unsure_ships_whole(source):
    """A continued string or an unclosed comment ships the sheet whole."""
    assert sheet(source) is None


@pytest.mark.parametrize(
    ("name", "stripped"),
    [
        ("stewardship/family-v1.js", True),
        ("stewardship/stewardship-family-form.css", True),
        ("parishkit/toggletip.js", True),
        ("stewardship/vendor/vega-6.2.0.min.js", False),
        ("stewardship/vendor/other.js", False),
        ("stewardship/bundle.min.js", False),
        ("account/js/account.js", False),
        ("stewardship/icons.svg", False),
        ("parishkit/icons.svg", False),
    ],
)
def test_only_first_party_scripts_and_sheets_strip(name, stripped):
    """Third-party files keep their licences and their published bytes."""
    assert strips(name) is stripped
    data = b"/* a comment */\nrun();\n"
    assert (shipped_bytes(name, data) != data) is stripped


def test_shipped_bytes_are_deterministic_and_skip_other_encodings():
    """The same bytes give the same output; non-UTF-8 ships as it is."""
    data = "/* é */\nrun();\n".encode()
    assert shipped_bytes("parishkit/a.js", data) == b"\nrun();\n"
    assert shipped_bytes("parishkit/a.js", data) == shipped_bytes(
        "parishkit/a.js", data
    )
    latin = "// \xe9\nrun();\n".encode("latin-1")
    assert shipped_bytes("parishkit/a.js", latin) == latin


def test_vendored_rule_attribution_ships():
    """chart-v1.css restyles vega-tooltip's rules; their attribution is a
    ``/*!`` comment, so it ships while the sheet's other comments go."""
    path = (
        Path(static_assets.__file__).parent / "accounts/static/stewardship/chart-v1.css"
    )
    data = path.read_bytes()
    shipped = shipped_bytes("stewardship/chart-v1.css", data)
    assert len(shipped) < len(data)
    assert b"vega-tooltip's defaults" in shipped
    assert b"BSD-3-Clause" in shipped
