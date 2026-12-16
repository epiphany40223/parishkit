"""The HTML content editor with a text of the test's own (#3268).

``open_editor`` serves the real editor template for one page or email at
``PATH``, its live preview answered by the real sanitizer, and returns an
``Editor``: what a person does there (choose words, press a tool, type), and
the HTML source the form would post.
"""

from urllib.parse import parse_qs
from uuid import uuid4

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.content_forms import ContentForm
from parishkit.stewardship.web.content import (
    prepare_content,
    removed_markup,
    sanitize_html,
)
from parishkit.stewardship.web.security import CSP

PATH = "/editor-tools"
# An invitation's text: the button, the code, a list and a heading.
BUTTON = (
    '<p><strong><a href="{{ family_url }}" rel="noopener noreferrer">'
    "Begin your renewal</a></strong></p>"
)
EMAIL = (
    "<p>Dear {{ head_salutation }}:</p>"
    "<p>Please answer soon.</p>"
    "<p>Thank you for giving.</p>"
    + BUTTON
    + "<p>Your code: <strong>{{ family_code }}</strong></p>"
)

# Choose words: from the first place ``from`` is found to the end of the
# first place ``to`` is found after it, across lines and tags.
SELECT = """(pane, [from, to, caret]) => {
  const nodes = [];
  const walker = document.createTreeWalker(pane, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) nodes.push(walker.currentNode);
  const all = nodes.map((node) => node.data).join('');
  const place = (at, end) => {
    let sum = 0;
    for (const node of nodes) {
      const size = node.length;
      if (end ? at <= sum + size : at < sum + size) return [node, at - sum];
      sum += size;
    }
    throw new Error('not in the text');
  };
  const start = all.indexOf(from);
  const stop = all.indexOf(to, start) + to.length;
  if (start < 0 || stop < to.length) throw new Error(`no ${from} to ${to} in ${all}`);
  pane.focus();
  const range = document.createRange();
  range.setStart(...place(start, false));
  range.setEnd(...place(stop, true));
  if (caret !== null) range.collapse(caret === 'before');
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
}"""

PASTE = """(pane, text) => {
  const event = new Event('paste', {bubbles: true, cancelable: true});
  Object.defineProperty(event, 'clipboardData', {value: {getData: () => text}});
  pane.dispatchEvent(event);
}"""


def editor_html(html, *, kind="email", slot="initial", data=None, **context):
    """The editor as the server draws it for ``html``, or bound to ``data``."""
    form = ContentForm(
        data,
        kind=kind,
        slot=slot,
        initial={
            "base_digest": "a" * 64,
            "subject": "Please answer",
            "html": html,
            "generate_text": True,
        },
    )
    if data is not None:
        form.is_valid()
    return render_to_string(
        "stewardship/content-settings.html",
        {
            "csrf_token": "a" * 64,
            "campaign": {"pk": uuid4(), "active_configuration": {"name": "Sample"}},
            "label": "Initial invitation" if kind == "email" else "Family welcome",
            "visual": sanitize_html(form["html"].value() or ""),
            "placeholders": ["family_name"],
            "form": form,
            "change_gate": data is None,
            "post_url": PATH,
            "errors": summary_errors(form) if data is not None else [],
        }
        | context,
    )


def serve_preview(route):
    """Answer an HTML source edit as the server's live preview does."""
    html = parse_qs(route.request.post_data, keep_blank_values=True)["html"][0]
    prepared = prepare_content(html)
    route.fulfill(
        json={
            "html": prepared.html,
            "text": prepared.text,
            "removed": removed_markup(html),
        }
    )


class Editor:
    """One open editor page."""

    def __init__(self, page):
        """``page`` is already at the editor; script errors are kept."""
        self.page = page
        self.pane = page.locator("[data-content-editor]")
        self.status = page.locator("[data-editor-status]")
        self.failures = []
        page.on("pageerror", lambda error: self.failures.append(str(error)))
        self.apple = None

    def source(self):
        """The HTML source the form would post."""
        return self.page.locator('textarea[name="html"]').input_value()

    def stored(self):
        """The source as a save stores it, which must already be canonical."""
        source = self.source()
        assert sanitize_html(source) == source
        return source

    def select(self, start, end=None):
        """Choose the words from ``start`` to the end of ``end``."""
        self.pane.evaluate(SELECT, [start, end or start, None])

    def caret(self, words, *, before=False):
        """Put the caret after (or before) some words."""
        self.pane.evaluate(SELECT, [words, words, "before" if before else "after"])

    def selected(self):
        """The words selected now."""
        return self.page.evaluate("() => window.getSelection().toString()")

    def tool(self, name):
        """A toolbar button by its name."""
        return self.page.get_by_role("toolbar", name="Text tools").get_by_role(
            "button", name=name, exact=True
        )

    def press(self, name):
        """Choose a tool with the pointer."""
        self.tool(name).click()

    def pressed(self):
        """The names of the tools shown as on.

        Read a moment later: a browser reports a moved caret after the script
        that moved it.
        """
        return self.page.evaluate(
            """() => new Promise((done) => setTimeout(() => done(
                [...document.querySelectorAll('[data-editor-tool][aria-pressed=true]')]
                  .map((node) => node.dataset.editorTool)), 50))"""
        )

    def keys(self, keys):
        """Type a shortcut with this browser's command key."""
        if self.apple is None:
            self.apple = self.page.evaluate(
                "() => /Mac|iPhone|iPad/.test(navigator.platform)"
            )
        self.page.keyboard.press(f"{'Meta' if self.apple else 'Control'}+{keys}")

    def type(self, words):
        """Type words at the caret."""
        self.page.keyboard.type(words)

    def paste(self, text):
        """Paste plain text at the selection."""
        self.pane.evaluate(PASTE, text)


def open_editor(page, origin, html=EMAIL, *, body=None, width=1280, **options):
    """Serve and open the editor for ``html``; see ``editor_html``."""
    drawn = editor_html(html, **options) if body is None else body
    page.route("**/admin/content/plain-text", serve_preview)
    page.route(
        origin + PATH,
        lambda route: route.fulfill(
            status=200,
            content_type="text/html; charset=utf-8",
            headers={"Content-Security-Policy": CSP},
            body=drawn,
        ),
    )
    page.set_viewport_size({"width": width, "height": 900})
    editor = Editor(page)
    page.goto(origin + PATH)
    editor.pane.wait_for()
    # Named, or a failure in the editor's script says nothing of what it was.
    assert not editor.failures, f"the page's scripts failed: {editor.failures}"
    return editor
