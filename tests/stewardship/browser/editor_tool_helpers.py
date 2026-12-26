"""The HTML content editor with a text of the test's own (#3268).

``open_editor`` serves the real editor template for one page or email at
``PATH``, its live preview answered by the real sanitizer, and returns an
``Editor``: what a person does there (choose words, press a tool, type), and
the HTML source the form would post. ``ImageLibrary`` is the Hosted files that
the Insert image dialog lists and uploads to, and the Link dialog lists (#3268).
"""

import io
import json
from types import SimpleNamespace
from urllib.parse import parse_qs
from uuid import uuid4

from django.template.loader import render_to_string
from PIL import Image, ImageDraw

from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.content_forms import ContentForm
from parishkit.stewardship.accounts.hosted_file_content import draw_images
from parishkit.stewardship.accounts.hosted_file_views import (
    IMAGE_REFUSALS,
    _file_row,
    _image_row,
)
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


def png(width, height, colour):
    """One sample picture: a plain scene in ``colour``, small to send."""
    image = Image.new("RGB", (width // 4 or 1, height // 4 or 1), "#dfe9ee")
    across, down = image.size
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, down * 0.7, across, down), fill="#8fae86")
    draw.ellipse((across * 0.3, down * 0.2, across * 0.7, down * 0.9), fill=colour)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


class ImageLibrary:
    """Hosted files as the editor's dialog meets it: list, upload, pictures.

    ``files`` may be changed while a page is open, as another person could.
    ``answer`` is what the next upload gets: a new file's (name, width,
    height), a refusal's reason, or an HTTP status alone. ``shown`` is each
    picture sent, by its slug. ``documents`` are the files only the Link dialog
    lists, after the images, and ``giving`` and ``website`` are the parish's
    addresses.
    """

    website = "https://www.example.org"
    giving = "https://give.example.org/parish"

    def __init__(self, *files):
        """``files`` are (slug, width, height), the newest first."""
        self.files = [self.file(*file) for file in files]
        self.documents = []
        self.full = False
        self.answer = None
        self.uploads = 0
        self.asked = []
        self.shown = []

    @staticmethod
    def file(slug, width, height, name=None):
        """One image's row, with a link of its own."""
        return SimpleNamespace(
            slug=slug,
            original_name=name or f"{slug}.jpg",
            token=slug.replace("-", "_").ljust(43, "x"),
            kind="jpeg",
            width=width,
            height=height,
        )

    def state(self):
        """The dialog's list, as ``hosted_file_views`` answers it."""
        return {"images": [_image_row(row) for row in self.files], "full": self.full}

    def serve(self, page):
        """Answer the page's requests for the list, uploads and pictures."""
        self.pictures = {row.token: row for row in self.files}
        page.route("**/admin/content/images", self._list)
        page.route("**/admin/content/link-targets", self._targets)
        page.route("**/admin/parish/files/uploads/", self._upload)
        page.route("**/files/*", self._picture)

    def _list(self, route):
        self.asked.append("list")
        route.fulfill(json=self.state())

    def document(self, slug, name, kind="pdf"):
        """Put a document in the library."""
        row = self.file(slug, None, None, name)
        row.kind = kind
        self.documents.append(row)
        return row

    def _targets(self, route):
        self.asked.append("targets")
        rows = [_file_row(row) for row in [*self.files, *self.documents]]
        route.fulfill(
            json={"files": rows, "website": self.website, "giving": self.giving}
        )

    def _picture(self, route):
        row = self.pictures.get(route.request.url.rsplit("/", 1)[-1])
        if row is None:
            self.asked.append(route.request.url)
            route.fulfill(status=404)
            return
        self.shown.append(row.slug)
        colour = ["#b5544a", "#2f7d72", "#7b5a94", "#c07a2c"][len(row.slug) % 4]
        route.fulfill(body=png(row.width, row.height, colour), content_type="image/png")

    def _upload(self, route):
        self.uploads += 1
        assert route.request.headers["x-csrftoken"]
        if isinstance(self.answer, int):
            route.fulfill(status=self.answer, body="")
        elif isinstance(self.answer, str):
            refused = str(IMAGE_REFUSALS[self.answer])
            route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({"refused": refused}),
            )
        else:
            name, width, height = self.answer
            row = self.file(name.rsplit(".", 1)[0].lower(), width, height, name)
            self.files.insert(0, row)
            self.pictures[row.token] = row
            route.fulfill(json=self.state() | {"uploaded": row.slug})


def editor_html(
    html,
    *,
    kind="email",
    slot="initial",
    data=None,
    library=None,
    values=None,
    **context,
):
    """The editor as the server draws it for ``html``, or bound to ``data``. A page's
    form parts are those of a campaign with these ``values``."""
    form = ContentForm(
        data,
        kind=kind,
        slot=slot,
        campaign=values,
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
            "visual": drawn(sanitize_html(form["html"].value() or ""), library),
            "placeholders": ["family_name"],
            "form": form,
            "change_gate": data is None,
            "post_url": PATH,
            "errors": summary_errors(form) if data is not None else [],
        }
        | context,
    )


def drawn(html, library):
    """Sanitized HTML as the server's ``visual_html`` draws it."""
    return draw_images(html, library.files if library else [])


def serve_preview(route, library=None):
    """Answer an HTML source edit as the server's live preview does."""
    html = parse_qs(route.request.post_data, keep_blank_values=True)["html"][0]
    prepared = prepare_content(html)
    route.fulfill(
        json={
            "html": prepared.html,
            "visual": drawn(prepared.html, library),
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
    library = options.get("library")
    page.route(
        "**/admin/content/plain-text", lambda route: serve_preview(route, library)
    )
    if library:
        library.serve(page)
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
