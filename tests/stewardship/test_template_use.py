"""The template render recorder sees every template a test renders (#2844).

These pin the Django behaviour the test map's templates section relies on
(``tests/stewardship/database/template_use.py``): under pytest-django,
``template_rendered`` fires for a page, each parent it extends, each
template it includes (a variable include only when it is rendered), an
inclusion tag's template and ``render_to_string``. A Django or pytest-django
upgrade that changes this fails here before the map silently loses renders.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.template import Context, Engine, Library, Template
from django.template.loader import render_to_string
from django.test import override_settings
from django.test.signals import template_rendered
from django.test.utils import instrumented_test_render

from parishkit.stewardship.quality_select import TEMPLATE_USE

from .database import template_use

PAGES = {
    "base.html": "<main>{% block body %}{% endblock %}</main>",
    "page.html": (
        '{% extends "layout.html" %}{% block body %}'
        '{% include "part.html" %}{% include chosen %}'
        '{% if show %}{% include "hidden.html" %}{% endif %}'
        "{% tagged %}{% endblock %}"
    ),
    "layout.html": '{% extends "base.html" %}',
    "part.html": "part",
    "a.html": "a",
    "b.html": "b",
    "hidden.html": "hidden",
    "tag.html": "tag",
}
CURRENT = "tests/stewardship/database/test_x.py::test_y"


@pytest.fixture
def pages(tmp_path):
    """A tiny real template set in ``templates/``, under a stand-in package."""
    directory = tmp_path / "templates"
    directory.mkdir()
    for name, text in PAGES.items():
        (directory / name).write_text(text)
    return directory


@pytest.fixture
def engine(pages):
    """A real engine over ``pages`` with an inclusion tag ``tagged``."""
    library = Library()
    library.inclusion_tag("tag.html", name="tagged")(lambda: {})
    built = Engine(dirs=[str(pages)])
    built.template_builtins.append(library)
    return built


@pytest.fixture
def heard():
    """The names of the templates ``template_rendered`` reports while open."""
    names = []

    def receive(sender, template, **kwargs):
        """Keep the reported template's name."""
        names.append(template.origin.template_name)

    template_rendered.connect(receive, weak=False)
    yield names
    template_rendered.disconnect(receive)


def test_pytest_django_instruments_template_rendering():
    """The recorder's precondition holds in every pytest-django session."""
    assert Template._render is instrumented_test_render


@pytest.mark.parametrize(
    "chosen,show,expected",
    [
        ("a.html", False, {"a.html"}),
        ("b.html", True, {"b.html", "hidden.html"}),
    ],
)
def test_signal_reports_extends_includes_and_inclusion_tags(
    engine, heard, chosen, show, expected
):
    """Every parent, include and inclusion tag fires; a variable or
    conditional include only when it is actually rendered."""
    page = engine.get_template("page.html")
    page.render(Context({"chosen": chosen, "show": show}))
    always = {"page.html", "layout.html", "base.html", "part.html", "tag.html"}
    assert set(heard) == always | expected
    # Rendering again (the compiled template reused) reports it again.
    heard.clear()
    page.render(Context({"chosen": chosen, "show": show}))
    assert "page.html" in heard


def test_signal_reports_render_to_string(pages, heard):
    """``render_to_string`` through the configured engine fires as well."""
    templates = [
        {
            "BACKEND": "django.template.backends.django.DjangoTemplates",
            "DIRS": [str(pages)],
        }
    ]
    with override_settings(TEMPLATES=templates):
        assert render_to_string("layout.html") == "<main></main>"
    assert heard == ["layout.html", "base.html"]


def recorder(tmp_path, pages, environ):
    """A started recorder over ``pages`` as the package's templates."""
    usage = tmp_path / TEMPLATE_USE
    usage.touch()
    made = template_use.TemplateUse(usage, environ, package=pages.parent)
    assert made.start()
    return made


def lines(tmp_path):
    """The recorded lines, parsed."""
    text = (tmp_path / TEMPLATE_USE).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_recorder_records_each_context_and_template_once(tmp_path, pages, engine):
    """One line per new (coverage context, template) pair, by repository
    path; a string template and a later phase are told apart."""
    environ = {"PYTEST_CURRENT_TEST": f"{CURRENT} (setup)"}
    made = recorder(tmp_path, pages, environ)
    try:
        engine.get_template("layout.html").render(Context())
        engine.get_template("layout.html").render(Context())
        Template("made from a string").render(Context())
        environ["PYTEST_CURRENT_TEST"] = f"{CURRENT} (call)"
        engine.get_template("base.html").render(Context())
        # After the last test (a session finalizer, say): no test at all.
        del environ["PYTEST_CURRENT_TEST"]
        engine.get_template("base.html").render(Context())
    finally:
        made.stop()
    engine.get_template("part.html").render(Context())
    prefix = "src/parishkit/templates"
    assert lines(tmp_path) == [
        {"started": True},
        {"context": f"{CURRENT}|setup", "template": f"{prefix}/layout.html"},
        {"context": f"{CURRENT}|setup", "template": f"{prefix}/base.html"},
        {"context": f"{CURRENT}|run", "template": f"{prefix}/base.html"},
        {"context": "|", "template": f"{prefix}/base.html"},
    ]


def test_recorder_leaves_out_templates_outside_the_package(tmp_path, pages, engine):
    """A template file outside the package (a third party's) is not ours."""
    environ = {"PYTEST_CURRENT_TEST": f"{CURRENT} (call)"}
    usage = tmp_path / TEMPLATE_USE
    usage.touch()
    made = template_use.TemplateUse(usage, environ, package=tmp_path / "elsewhere")
    assert made.start()
    try:
        engine.get_template("base.html").render(Context())
    finally:
        made.stop()
    assert lines(tmp_path) == [{"started": True}]


def test_recorder_reports_a_broken_instrumentation(tmp_path, pages, monkeypatch):
    """Without Django's instrumented render it records why, not nothing."""
    # As if a future pytest-django no longer set the instrumented render.
    monkeypatch.setattr(Template, "_render", lambda self, context: "")
    usage = tmp_path / TEMPLATE_USE
    usage.touch()
    made = template_use.TemplateUse(usage, {}, package=pages.parent)
    assert not made.start()
    assert list(lines(tmp_path)[0]) == ["broken"]


def failing_opens(monkeypatch, usage, count):
    """Make the next ``count`` opens of ``usage`` raise, as a full disk would."""
    real = Path.open
    left = [count]

    def opener(self, *args, **kwargs):
        """Fail while failures are left for ``usage``; else open normally."""
        if self == usage and left[0]:
            left[0] -= 1
            raise OSError(28, "No space left on device")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opener)


def test_a_failed_write_marks_the_record_broken_not_the_test(
    tmp_path, pages, engine, monkeypatch
):
    """A write failure inside the receiver does not reach the rendering
    test: the record is marked broken (dropping only the map's templates
    section) and nothing more is recorded."""
    environ = {"PYTEST_CURRENT_TEST": f"{CURRENT} (call)"}
    made = recorder(tmp_path, pages, environ)
    failing_opens(monkeypatch, tmp_path / TEMPLATE_USE, 1)
    try:
        assert engine.get_template("part.html").render(Context()) == "part"
        engine.get_template("a.html").render(Context())
    finally:
        made.stop()
    recorded = lines(tmp_path)
    assert recorded[0] == {"started": True}
    assert list(recorded[1]) == ["broken"] and "No space" in recorded[1]["broken"]
    assert len(recorded) == 2


def test_a_record_that_cannot_even_be_marked_broken_raises(
    tmp_path, pages, engine, monkeypatch
):
    """When the broken line cannot be written either, the record would look
    sound, so the failure is raised into the render, and raised again when
    recording stops: code around a render (a mail task's broad ``except``)
    may swallow the first, leaving a partial record that looks sound."""
    environ = {"PYTEST_CURRENT_TEST": f"{CURRENT} (call)"}
    made = recorder(tmp_path, pages, environ)
    failing_opens(monkeypatch, tmp_path / TEMPLATE_USE, 2)
    with pytest.raises(OSError, match="No space"):
        engine.get_template("part.html").render(Context())
    # Later renders are not recorded, and the file shows no sign of it.
    engine.get_template("a.html").render(Context())
    assert lines(tmp_path) == [{"started": True}]
    with pytest.raises(RuntimeError, match="could not be marked broken"):
        made.stop()
    # stop() disconnected the receiver before raising.
    assert not template_rendered.disconnect(made.rendered)


def test_a_failed_start_does_not_connect(tmp_path, pages, engine, monkeypatch):
    """If the started line cannot be written, the record is broken and the
    recorder never connects."""
    usage = tmp_path / TEMPLATE_USE
    usage.touch()
    failing_opens(monkeypatch, usage, 1)
    made = template_use.TemplateUse(usage, {}, package=pages.parent)
    assert not made.start()
    engine.get_template("part.html").render(Context())
    assert [list(line) for line in lines(tmp_path)] == [["broken"]]


def test_stop_marks_a_disconnected_receiver_broken(tmp_path, pages, engine):
    """A receiver disconnected mid-session missed renders: broken at stop."""
    environ = {"PYTEST_CURRENT_TEST": f"{CURRENT} (call)"}
    made = recorder(tmp_path, pages, environ)
    template_rendered.disconnect(made.rendered)
    engine.get_template("part.html").render(Context())
    made.stop()
    assert lines(tmp_path) == [
        {"started": True},
        {"broken": "the template_rendered receiver was disconnected"},
    ]


def test_stop_marks_a_lost_instrumented_render_broken(tmp_path, pages, monkeypatch):
    """Django's instrumented render replaced by the session's end means
    renders went unreported: broken at stop. A sound session ends clean."""
    environ = {"PYTEST_CURRENT_TEST": f"{CURRENT} (call)"}
    made = recorder(tmp_path, pages, environ)
    made.stop()
    assert lines(tmp_path) == [{"started": True}]
    made = recorder(tmp_path, pages, environ)
    monkeypatch.setattr(Template, "_render", lambda self, context: "")
    made.stop()
    replaced = {"broken": "Django's instrumented render was replaced"}
    assert lines(tmp_path)[-1] == replaced


def config(**options):
    """A stand-in pytest config answering ``getoption``."""
    return SimpleNamespace(getoption=lambda name, default=None: options.get(name))


def test_only_a_measured_database_partition_records(tmp_path):
    """Recording needs --ci-evidence, no --ci-baseline and the runner's file."""
    evidence = str(tmp_path / "tests.json")
    usage = tmp_path / TEMPLATE_USE
    assert template_use.usage_file(config()) is None
    # An unmeasured run's runner creates no file.
    assert template_use.usage_file(config(**{"--ci-evidence": evidence})) is None
    usage.touch()
    assert template_use.usage_file(config(**{"--ci-evidence": evidence})) == usage
    baseline = config(**{"--ci-evidence": evidence, "--ci-baseline": "1/2"})
    assert template_use.usage_file(baseline) is None
    with template_use.recording(baseline) as made:
        assert made is None


def test_recording_connects_only_while_open(tmp_path, pages, engine):
    """The session context manager records while open and disconnects after."""
    (tmp_path / TEMPLATE_USE).touch()
    measured = config(**{"--ci-evidence": str(tmp_path / "tests.json")})
    environ = {"PYTEST_CURRENT_TEST": f"{CURRENT} (call)"}
    with template_use.recording(measured, environ) as made:
        made.package = pages.parent
        engine.get_template("part.html").render(Context())
    engine.get_template("a.html").render(Context())
    assert [line.get("template", "") for line in lines(tmp_path)] == [
        "",
        "src/parishkit/templates/part.html",
    ]
