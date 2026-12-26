"""The messages a refused Submit shows (#3464). No database.

A Submit is known to be stale when a release changed the form while it was
open, or its form had already ended (it was replaced by a newer one). The
server then answers 409 ``reload_required`` and saves nothing; the page
shows the current form under one short message that says nothing was saved,
why, and to fill in the form again and submit (Administrator, 2026-12-20).
A Submit refused with ``review_required`` (the current form needs an answer
the page did not ask for) gets a message of the same plain form.

Opening the form again with the invitation link or Family code in the same
browser signs the earlier tab out instead: the ended screen says so, and
``test_family_form_shell`` holds its words. The PostgreSQL tests
(``database/test_changed_definition_postgresql.py`` and
``database/test_stale_submit_postgresql.py``) refuse real forms; the
browser test ``browser/test_family_response.py`` shows the message.
"""

import json
import re
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.test import RequestFactory

from parishkit.stewardship.responses import validation, views
from parishkit.stewardship.responses.inputs import (
    FORM_SCHEMA,
    PROJECTION_VERSION,
    FormInputsUnavailable,
)
from parishkit.stewardship.responses.validation import BaselineUnavailable

from .test_stewardship_accent import STATIC

NOW = datetime(2026, 12, 20, tzinfo=UTC)
IDENTIFIER = UUID("00000000-0000-4000-8000-000000000001")
MESSAGE = (
    "Your response was not saved, because the form was updated while you had it "
    "open. Please fill in the form again and submit."
)
CHANGED_MESSAGE = (
    "Your response was not saved, because the parish's records changed while you "
    "had the form open. Please fill in the form again and submit."
)


class _Rows:
    """One ORM manager's answers: every query finds ``row``."""

    def __init__(self, row, asked=None):
        self.row, self.asked = row, asked if asked is not None else []

    def select_for_update(self):
        """Locks nothing here."""
        return self

    def only(self, *names):
        """Every field is there."""
        return self

    def filter(self, **conditions):
        """Record what was asked for; the answer is ``row``."""
        self.asked.append(conditions)
        return self

    def first(self):
        """The row, or None when none matches."""
        return self.row

    def get(self, **conditions):
        """The row."""
        return self.row

    def exists(self):
        """A row is there."""
        return self.row is not None


class _Reached(Exception):
    """The check went past every reason to refuse a stale form."""


def _model(row, asked=None):
    """A model class whose manager finds ``row``."""
    return SimpleNamespace(objects=_Rows(row, asked))


def _baseline(**changes):
    """An open form drawn by this release, with the inputs it was drawn from."""
    return SimpleNamespace(
        **{
            "pk": IDENTIFIER,
            "form_schema": FORM_SCHEMA,
            "projection_version": PROJECTION_VERSION,
            "source_id": 1,
            "expires_at": NOW,
            "configuration_id": 5,
            "definition_digest": "definition",
            "projection_digest": "projection",
        }
        | changes
    )


@pytest.fixture
def check(monkeypatch):
    """Run ``validate_baseline`` against ``baseline`` and the retained inputs
    ``inputs`` (a callable), with no database. ``run.asked`` keeps what the
    baseline query asked for, so a test can see that only an open form is
    found."""
    asked = []

    def run(baseline, inputs=None):
        monkeypatch.setattr(validation, "require_work_order", lambda: None)
        monkeypatch.setattr(validation, "database_now", lambda: NOW)
        monkeypatch.setattr(validation, "FamilyFormBaseline", _model(baseline, asked))
        monkeypatch.setattr(
            validation,
            "SourceSnapshot",
            _model(SimpleNamespace(pk=1, state="promoted", compacted_at=None)),
        )
        monkeypatch.setattr(validation, "SourceSnapshotPin", _model(object()))
        parish = SimpleNamespace(name="Sample Parish")
        definition = SimpleNamespace(
            values={},
            configuration=SimpleNamespace(canonical_document={}, parish=parish),
        )
        monkeypatch.setattr(validation, "CampaignConfiguration", _model(definition))
        monkeypatch.setattr(
            validation,
            "load_census_inputs",
            inputs
            or (
                lambda *args, **kwargs: SimpleNamespace(
                    definition_digest="definition", projection_digest="projection"
                )
            ),
        )

        def current():
            """Reading the current form comes after every stale refusal."""
            raise _Reached

        monkeypatch.setattr(
            validation,
            "SourceCurrent",
            SimpleNamespace(
                objects=SimpleNamespace(
                    select_for_update=lambda: SimpleNamespace(get=current)
                )
            ),
        )
        validation.validate_baseline(
            IDENTIFIER,
            family=SimpleNamespace(pk=2, family_duid=3),
            session=SimpleNamespace(pk=4, mode="live", rehearsal_epoch_id=None),
            campaign=SimpleNamespace(pk=6),
        )

    run.asked = asked
    return run


def test_a_current_form_is_not_refused_as_stale(check):
    """The control: a form this release drew, still open, goes on to be
    compared with the current form."""
    with pytest.raises(_Reached):
        check(_baseline())


def test_an_ended_form_is_refused_as_stale(check):
    """A form already ended (replaced by a newer one) or expired is not
    found, since only an open, unexpired one of this session is looked for."""
    with pytest.raises(BaselineUnavailable):
        check(None)
    assert check.asked[0]["pk"] == IDENTIFIER
    assert check.asked[0]["state"] == "open"
    assert check.asked[0]["expires_at__gt"] == NOW
    assert check.asked[0]["family_session_id"] == 4


@pytest.mark.parametrize(
    "changes",
    [
        {"form_schema": "family-response-v0"},
        {"projection_version": "family-inputs-v0"},
    ],
    ids=["schema", "projection-version"],
)
def test_a_form_a_release_changed_is_refused_as_stale(check, changes):
    """A release that changed the form's schema or projection version."""
    with pytest.raises(BaselineUnavailable):
        check(_baseline(**changes))


def test_a_form_whose_definition_a_release_changed_is_refused_as_stale(check):
    """#3265: the definition, and so the projection, changed under the form."""
    with pytest.raises(BaselineUnavailable):
        check(
            _baseline(),
            lambda *args, **kwargs: SimpleNamespace(
                definition_digest="newer", projection_digest="newer"
            ),
        )


def test_retained_inputs_a_release_cannot_read_are_refused_as_stale(check):
    """A release with other rules cannot read the inputs the form was drawn
    from."""

    def unreadable(*args, **kwargs):
        """The new release refuses the retained records."""
        raise FormInputsUnavailable("unreadable")

    with pytest.raises(BaselineUnavailable):
        check(_baseline(), unreadable)


@pytest.mark.parametrize("baseline", [str(IDENTIFIER), "not-a-form"])
def test_the_page_is_told_reload_required(monkeypatch, baseline):
    """Each stale refusal reaches the page as one closed reply, with nothing
    saved and nothing recorded as a failure: it is a refusal."""
    recorded = []

    def submit_family(*args, **kwargs):
        """The baseline check refuses the form as stale."""
        raise BaselineUnavailable("A fresh authorized Family form is required.")

    monkeypatch.setattr(views, "submit_family", submit_family)
    monkeypatch.setattr(views, "runtime", lambda: None)
    monkeypatch.setattr(views.FamilyWaits, "transaction", nullcontext)
    monkeypatch.setattr(
        views, "record_submit_failure", lambda *args, **kwargs: recorded.append(args)
    )
    body = {"baseline": baseline, "answers": {"members": {}}}
    request = RequestFactory().post(
        "/family/submit", json.dumps(body), content_type="application/json"
    )
    response = views.submit(request)
    assert response.status_code == 409
    assert json.loads(response.content) == {"error": "reload_required"}
    assert recorded == []


def _script():
    """The Family form's script."""
    return (STATIC / "family-v1.js").read_text(encoding="utf-8")


def _words(name):
    """The words of the script's one ``const name`` string, joined from its
    concatenated literals."""
    script = _script()
    assert script.count(f"const {name} = ") == 1
    found = re.search(rf"const {name} = ((?:\"[^\"]*\"\s*\+?\s*)+);", script)
    return "".join(re.findall(r"\"([^\"]*)\"", found.group(1)))


@pytest.mark.parametrize(
    ("name", "message"),
    [("RELOADED", MESSAGE), ("CHANGED", CHANGED_MESSAGE)],
    ids=["reload-required", "review-required"],
)
def test_each_refusal_says_nothing_was_saved_why_and_what_to_do(name, message):
    """#3464: one short, plain message for each refusal, in one place in the
    script."""
    words = _words(name)
    assert words == message
    assert len(words.split()) <= 25
    for jargon in ("out of date", "baseline", "reload", "session", "replaced"):
        assert jargon not in words.lower(), jargon


def test_the_stale_message_is_shown_in_place_and_takes_focus():
    """Every reload_required reply shows it over the current form, as a
    warning, and moves focus to it (``showMessage``); nothing reloads."""
    script = _script()
    assert script.count("RELOADED") == 2
    start = script.index('result.error === "reload_required")')
    branch = script[start : script.index('result.error === "validation"', start)]
    assert re.search(
        r"accept\(fresh\);\s*refusedSubmit = true;\s*"
        r'say\(result\.error === "review_required" \? '
        r'CHANGED : RELOADED, "warning"\);\s*showMessage\(\);',
        branch,
    )
    assert "location" not in branch
