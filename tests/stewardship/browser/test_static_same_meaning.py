"""Shipped scripts and sheets mean what their source means (#3109).

collect-static blanks whole-line comments in every first-party script and
stylesheet (``shipped_bytes``). A wrong blank inside a template literal's
text, or one that removes the ``*/`` of a comment opened after code, gives
valid code that means something else, which no other browser test would
notice unless it asserted that exact text. So this parses each first-party
script and sheet Stewardship collects, before and after, and requires:

- scripts: the same tokens, each with the same type, value, line and
  column, from a full parse by acorn (``acorn/acorn.js``: acorn 8.19.2 from
  npm, ``dist/acorn.js`` unmodified, MIT, ``acorn/LICENSE``; tests only,
  loaded into the page as axe-core is);
- sheets: the same rules, as the engine's own CSS parser serializes them.

Two deliberately wrong strips (#3109 review H1 and H2) prove the check
catches a changed template text and a lost rule. A last test checks that
the browser tests' static server sends the shipped bytes, not the source.
"""

from pathlib import Path

import pytest

from parishkit.stewardship.static_assets import shipped_bytes, strips

ACORN = Path(__file__).parent / "acorn" / "acorn.js"
ENGINES = ["chromium", "firefox", "webkit"]

# The script's tokens as a full parse reads them, compared in the page; null
# when they match, else the first difference. A source that is not a
# classic script is read as a module, and its shipped text the same way.
SCRIPT_DIFFERENCE = """([source, shipped]) => {
  const read = (text, sourceType) => {
    const tokens = [];
    acorn.parse(text, {
      ecmaVersion: "latest",
      sourceType,
      locations: true,
      allowHashBang: true,
      onToken: (token) => tokens.push(JSON.stringify(
        [token.type.label, token.value, token.loc.start.line,
         token.loc.start.column, token.loc.end.line, token.loc.end.column],
        (key, value) => typeof value === "bigint" ? String(value) : value,
      )),
    });
    return tokens;
  };
  let sourceType = "script";
  let before;
  try {
    before = read(source, sourceType);
  } catch (error) {
    sourceType = "module";
    before = read(source, sourceType);
  }
  let after;
  try {
    after = read(shipped, sourceType);
  } catch (error) {
    return `the shipped text does not parse: ${error.message}`;
  }
  if (before.length < 2) return "the source has no tokens";
  for (let index = 0; index < Math.max(before.length, after.length); index++) {
    if (before[index] !== after[index]) {
      return `token ${index}: ${before[index]} became ${after[index]}`;
    }
  }
  return null;
}"""

# The sheet's rules as this engine's CSS parser serializes them; null when
# they match, else the first difference. A <style> element, not a
# constructed sheet, so @import rules are read too.
SHEET_DIFFERENCE = """([source, shipped]) => {
  const rules = (text) => {
    const style = document.createElement("style");
    style.textContent = text;
    document.head.append(style);
    const list = [...style.sheet.cssRules].map((rule) => rule.cssText);
    style.remove();
    return list;
  };
  const before = rules(source);
  const after = rules(shipped);
  if (!before.length) return "the source has no rules";
  for (let index = 0; index < Math.max(before.length, after.length); index++) {
    if (before[index] !== after[index]) {
      return `rule ${index}: ${before[index]} became ${after[index]}`;
    }
  }
  return null;
}"""


def first_party_files():
    """Each first-party script and sheet Stewardship collects, by its
    static name, from the file collectstatic would copy (the first finder
    to list a name wins, as collectstatic's does)."""
    from django.contrib.staticfiles import finders

    files = {}
    for finder in finders.get_finders():
        for name, storage in finder.list(["CVS", ".*", "*~"]):
            name = Path(name).as_posix()
            if strips(name):
                files.setdefault(name, Path(storage.path(name)))
    return dict(sorted(files.items()))


def difference(page, name, source, shipped):
    """How ``shipped`` reads differently from ``source`` in ``page``, or None."""
    check = SCRIPT_DIFFERENCE if name.endswith(".js") else SHEET_DIFFERENCE
    return page.evaluate(check, [source, shipped])


@pytest.fixture
def reader(page):
    """A blank page with acorn loaded."""
    page.goto("about:blank")
    page.add_script_tag(content=ACORN.read_text(encoding="utf-8"))
    return page


@pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)
def test_every_shipped_script_and_sheet_means_its_source(reader):
    """Every first-party file Stewardship ships reads as its source does."""
    files = first_party_files()
    assert "stewardship/family-v1.js" in files
    assert "stewardship/stewardship-family-form.css" in files
    assert "parishkit/help.js" in files
    changed = 0
    problems = []
    for name, path in files.items():
        data = path.read_bytes()
        shipped = shipped_bytes(name, data)
        changed += shipped != data
        found = difference(reader, name, data.decode(), shipped.decode())
        if found:
            problems.append(f"{name}: {found}")
    assert not problems, "\n".join(problems)
    # The comparison is not vacuous: the strip changed almost every file.
    assert changed > len(files) * 0.9


@pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)
@pytest.mark.parametrize(
    ("name", "source", "wrong"),
    [
        # Template text blanked as if it were a comment (review H1).
        (
            "stewardship/a.js",
            'var of = 4; x = of / 2 + `b/\n// in template\n"` + /"/.source;\n',
            'var of = 4; x = of / 2 + `b/\n\n"` + /"/.source;\n',
        ),
        # The blank removes the only */, so the comment swallows a rule
        # (review H2).
        (
            "stewardship/a.css",
            '.a\\" { } /* open "\n/* inner */\n.b { color: red }\n',
            '.a\\" { } /* open "\n\n.b { color: red }\n',
        ),
        # A code line moved: the same tokens on other lines.
        ("stewardship/b.js", "run();\nstop();\n", "run();\n\nstop();\n"),
    ],
)
def test_the_check_catches_a_wrong_strip(reader, name, source, wrong):
    """Each deliberately wrong strip is caught, and each source matches
    itself, so a failure above means a real change of meaning."""
    assert difference(reader, name, source, source) is None
    assert difference(reader, name, source, wrong)


@pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
def test_the_static_server_sends_shipped_bytes(
    page, component_origin, component_responses
):
    """The browser tests run what ships: each first-party file the static
    server sends is ``shipped_bytes`` of its source, not the source."""
    responses, _ = component_responses
    served = 0
    for name, path in first_party_files().items():
        response = responses.get(f"/static/{name}")
        if response is None:
            continue
        served += 1
        assert response[1] == shipped_bytes(name, path.read_bytes()).decode(), name
    assert served > 40
    name = "stewardship/family-v1.js"
    sent = page.request.get(f"{component_origin}/static/{name}").body()
    source = first_party_files()[name].read_bytes()
    assert sent == shipped_bytes(name, source)
    assert len(sent) < len(source)
