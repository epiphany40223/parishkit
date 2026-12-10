"""Record which templates each database test phase renders, for the test map.

Coverage measures Python only, so the test map (``quality_select``) cannot
tell which database tests a template change affects (#2844). Django already
reports every render while tests run: pytest-django's session fixture
``django_test_environment`` calls ``setup_test_environment()``, which makes
``Template._render`` Django's ``instrumented_test_render``, and that sends
``template_rendered`` for each template rendered: the page, every parent it
extends, every template it includes (variable includes too, each only when
actually rendered), inclusion tags and ``render_to_string``. A recorder
connected to that signal therefore sees the whole chain each test renders,
and, unlike coverage of import-time code, every test that renders a template
even after the cached loader has compiled it.

In a measured CI partition (``--ci-evidence``, never ``--ci-baseline``),
whose runner created ``quality_select``'s ``TEMPLATE_USE`` file beside the
evidence, the database conftest's session fixture records into that file:

* ``{"started": true}`` once recording begins, so the map can tell a session
  that recorded nothing from one that never connected;
* ``{"context": ..., "template": ...}`` the first time each coverage context
  (``snapshots.current_context``, the same ``<nodeid>|<phase>`` as
  coverage's, so snapshot crediting works unchanged) renders each template
  file of the ``parishkit`` package, by repository path. Templates made from
  strings (no file origin) and third-party templates are left out;
* ``{"broken": reason}`` instead of both, when ``Template._render`` is not
  Django's instrumented render (a future Django or pytest-django change), so
  the map leaves its templates section out rather than map nothing; and
  after them, when writing a line fails or the session ends with the
  instrumented render or the recorder's receiver lost, since renders may
  then have gone unrecorded. A recording problem drops only the map's
  templates section, never fails a test or the run (unless even the
  ``broken`` line cannot be written, when the record cannot be trusted:
  the session's teardown then errors, so the shard fails).

Known limits, as for coverage: a template rendered in a subprocess is not
recorded, and rendered output reused across tests (a session fixture or a
memo) is credited only to the test that rendered it.
"""

import json
import os
from contextlib import contextmanager
from pathlib import Path

from django.template import Template
from django.test.signals import template_rendered
from django.test.utils import instrumented_test_render

import parishkit
from parishkit.stewardship.quality_select import TEMPLATE_USE

from .snapshots import current_context

# The installed package's directory, and its repository path: an editable
# install's (CI's) templates live under it.
PACKAGE = Path(parishkit.__file__).resolve().parent
PACKAGE_PATH = "src/parishkit"


class TemplateUse:
    """Append one ``TEMPLATE_USE`` line per new (context, template) pair.

    ``environ`` (where ``PYTEST_CURRENT_TEST`` is read) and ``package`` are
    injectable for tests. Each origin's path is resolved once, so once its
    pair has been seen a render costs two dictionary lookups, one
    environment read and the formatting of the context string.
    ``broken`` is set once the record is known broken; nothing more is
    recorded after that. ``marked`` is set once the ``broken`` line is
    actually in the file: without it the record would look sound.
    """

    def __init__(self, usage, environ=os.environ, package=PACKAGE):
        self.usage, self.environ, self.package = Path(usage), environ, package
        self.paths = {}
        self.seen = set()
        self.broken = False
        self.marked = False

    def _append(self, record):
        """Append one JSON line to the usage file."""
        with self.usage.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")

    def _mark_broken(self, reason):
        """Record that this session's record cannot be trusted, and stop.

        A failure to write even this line raises: the record would
        otherwise look sound. A render inside a broad ``except`` may swallow
        that, so ``stop`` raises again at the session's end.
        """
        self.broken = True
        self._append({"broken": reason})
        self.marked = True

    def _write(self, record):
        """Append one record, or mark the record broken if that fails.

        The receiver runs inside the rendering test, so a write failure (a
        full disk, say) must not fail the test: the map only loses its
        templates section. A half-written line is malformed, which drops
        the section as well.
        """
        try:
            self._append(record)
        except Exception as error:
            self._mark_broken(f"writing a template use line failed: {error!r}")

    def start(self):
        """Begin recording, or record why not; return whether it began."""
        if Template._render is not instrumented_test_render:
            self._mark_broken("Template._render is not Django's instrumented render")
            return False
        self._write({"started": True})
        if self.broken:
            return False
        template_rendered.connect(self.rendered, weak=False)
        return True

    def stop(self):
        """Stop recording, marking the record broken if renders were lost.

        Something in the session (a test, a fixture) may have replaced
        Django's instrumented render or disconnected this receiver, after
        which renders went unrecorded. Only the state at the end is
        visible here: a render replaced and restored mid-session is not.

        A record broken without its ``broken`` line (that write failed
        too, and code around the render swallowed the error) raises here,
        so the session's teardown errors and the shard fails with no
        receipt, rather than leave a partial record that looks sound.
        """
        connected = template_rendered.disconnect(self.rendered)
        if self.broken:
            if not self.marked:
                raise RuntimeError(
                    f"template use recording broke and {self.usage} could not "
                    "be marked broken; the record cannot be trusted"
                )
            return
        if not connected:
            self._mark_broken("the template_rendered receiver was disconnected")
        elif Template._render is not instrumented_test_render:
            self._mark_broken("Django's instrumented render was replaced")

    def path(self, template):
        """The repository path of a package template file, or None.

        A string-made template's origin is ``<unknown source>``, not an
        absolute path; a third-party template lies outside the package.
        """
        name = getattr(getattr(template, "origin", None), "name", None)
        if name not in self.paths:
            found = None
            if isinstance(name, str) and os.path.isabs(name):
                try:
                    relative = Path(name).resolve().relative_to(self.package)
                    found = f"{PACKAGE_PATH}/{relative.as_posix()}"
                except ValueError:
                    pass
            self.paths[name] = found
        return self.paths[name]

    def rendered(self, sender, template=None, **kwargs):
        """Record a render of ``template`` by the running test phase."""
        if self.broken:
            return
        path = self.path(template)
        if path is None:
            return
        pair = (current_context(self.environ), path)
        if pair not in self.seen:
            self._write({"context": pair[0], "template": path})
            self.seen.add(pair)


def usage_file(config):
    """The ``TEMPLATE_USE`` file this session records into, or None.

    Only a measured CI database partition records: ``--ci-evidence`` without
    ``--ci-baseline``, whose runner created the file. An unmeasured run has
    none, and the map then simply has no template section.
    """
    evidence = config.getoption("--ci-evidence", None)
    if evidence is None or config.getoption("--ci-baseline", None):
        return None
    usage = Path(evidence).with_name(TEMPLATE_USE)
    return usage if usage.is_file() else None


@contextmanager
def recording(config, environ=os.environ):
    """Record this session's template renders while open, when it should.

    Yields the recorder, or None when this session does not record.
    """
    usage = usage_file(config)
    recorder = TemplateUse(usage, environ) if usage is not None else None
    if recorder is None or not recorder.start():
        yield recorder
        return
    try:
        yield recorder
    finally:
        recorder.stop()
