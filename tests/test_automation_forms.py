"""Form submission rules, the page document schema and the shared command line.

Product-neutral: no product module, database or view is involved
(AUTO-R-006, 007, 009, 010, 012, 019, 020).
"""

import html
import io
import json
import logging

import pytest

from parishkit.automation import cli, errors
from parishkit.automation.adapter import Route, SessionAdapter
from parishkit.automation.document import (
    PAGES_JSON_SCHEMA,
    error_document,
    page_document,
    validate,
)
from parishkit.automation.forms import parse_assignments, submission


def make_form(**changes):
    """A preview form: a reason, a choice, a conditional field, a request key."""
    form = {
        "id": "preview",
        "target": {"page": "controls", "args": {}, "query": {}},
        "method": "post",
        "action_label": "Preview",
        "submitters": [
            {
                "name": None,
                "value": None,
                "label": "Preview",
                "available": True,
                "reason": None,
            }
        ],
        "available": True,
        "reason": None,
        "prerequisites": [],
        "confirm": None,
        "fields": [
            {
                "name": "reason",
                "label": "Reason",
                "type": "textarea",
                "required": True,
                "value": "",
                "errors": [],
            },
            {
                "name": "kind",
                "label": "Kind",
                "type": "select",
                "required": False,
                "value": "all",
                "choices": [
                    {"value": "all", "label": "All"},
                    {"value": "some", "label": "Some"},
                ],
                "errors": [],
            },
            {
                "name": "which",
                "label": "Which",
                "type": "text",
                "required": False,
                "value": "",
                "errors": [],
                "disabled": True,
                "depends_on": {"field": "kind", "values": ["some"]},
            },
            {
                "name": "key",
                "label": "Key",
                "type": "password",
                "required": False,
                "value": None,
                "errors": [],
                "secret": True,
            },
        ],
        "hidden": {
            "action": "preview",
            "request_key": "11111111-1111-4111-8111-111111111111",
        },
    }
    form.update(changes)
    return form


def test_a_submission_sends_hidden_fields_current_values_and_the_callers():
    """Hidden fields as offered; a disabled field only when its condition holds."""
    data = submission(make_form(), {"reason": ["Hold mail"]})
    assert data == {
        "action": ["preview"],
        "request_key": ["11111111-1111-4111-8111-111111111111"],
        "reason": ["Hold mail"],
        "kind": ["all"],
    }
    data = submission(
        make_form(), {"reason": ["x"], "kind": ["some"], "which": ["one"]}
    )
    assert data["which"] == ["one"]


@pytest.mark.parametrize(
    "values",
    [
        {"action": ["other"]},
        {"nope": ["x"]},
        {"key": ["secret"]},
        {"kind": ["none"]},
        {"kind": ["all", "some"]},
        {"which": ["one"]},
    ],
)
def test_refusals_before_sending_are_usage_errors(values):
    """A hidden, unknown, secret, unoffered, repeated or disabled field (exit 2)."""
    with pytest.raises(errors.UsageError):
        submission(make_form(), values)


def test_request_key_unavailability_submitters_and_confirmation():
    """--request-key replaces the key; unavailable forms and --yes are enforced."""
    key = "22222222-2222-4222-8222-222222222222"
    data = submission(make_form(), {}, request_key=key, key_field="request_key")
    assert data["request_key"] == [key]
    with pytest.raises(errors.UsageError):
        submission(make_form(hidden={}), {}, request_key=key, key_field="request_key")
    with pytest.raises(errors.NotAvailable) as refused:
        submission(make_form(available=False, reason="Send a test first."), {})
    assert refused.value.detail == "Send a test first." and refused.value.exit == 1
    with pytest.raises(errors.ConfirmationRequired):
        submission(make_form(confirm="privileged"), {})
    assert submission(make_form(confirm="privileged"), {}, yes=True)["kind"] == ["all"]
    two = [
        {
            "name": "go",
            "value": "save",
            "label": "Save",
            "available": True,
            "reason": None,
        },
        {
            "name": "go",
            "value": "delete",
            "label": "Delete",
            "available": False,
            "reason": "Locked.",
        },
    ]
    with pytest.raises(errors.UsageError):
        submission(make_form(submitters=two), {})
    assert submission(make_form(submitters=two), {}, submitter="go=save")["go"] == [
        "save"
    ]
    with pytest.raises(errors.NotAvailable):
        submission(make_form(submitters=two), {}, submitter="go=delete")


def test_assignments_read_one_value_from_standard_input():
    """NAME=- reads standard input once; uploads are not built yet."""
    values = parse_assignments(["a=1", "a=2", "b=-"], stdin=io.BytesIO(b"from stdin\n"))
    assert values == {"a": ["1", "2"], "b": ["from stdin"]}
    for bad in (["noequals"], ["f=@/etc/hosts"], ["a=-", "b=-"]):
        with pytest.raises(errors.UsageError):
            parse_assignments(bad, stdin=io.BytesIO(b"x"))


def test_documents_follow_their_schema():
    """A page document, a failure document and a pages list validate."""
    document = page_document(
        correlation_id="c",
        session={"id": "s", "expires_at": "2026-12-20T00:00:00+00:00"},
        extracted={
            "title": "Controls",
            "forms": [make_form()],
            "notices": [],
            "tables": [],
        },
        page={
            "name": "controls",
            "args": {},
            "query": {},
            "title": None,
            "group": "Mail",
        },
        status=200,
        outcome={"result": "saved", "reason": None, "message": None, "status": 302},
    )
    assert validate(document) == []
    assert document["page"]["title"] == "Controls"
    failure = error_document(
        correlation_id="c", session=None, code="usage", message="m", reason=None
    )
    assert validate(failure) == [] and "reason" not in failure["error"]
    listing = {"schema": "pk-pages/1", "pages": [Route("controls", "page").listing()]}
    assert validate(listing, PAGES_JSON_SCHEMA) == []
    broken = dict(document, outcome={"result": "maybe"})
    assert validate(broken) == [
        "$.outcome.result: not one of ['saved', 'refused', 'invalid', 'none']"
    ]


class FakeAdapter(SessionAdapter):
    """A product-free adapter for the command line's own checks."""

    program = "pk-fake"

    def routes(self):
        """Two routes, one excluded."""
        return [
            Route("controls", "page", title="Pause and resume", personal_data=False),
            Route("login", "page", excluded="browser sign-in"),
        ]

    def secrets(self, invocation):
        """One known secret."""
        return ["S3CRET-VALUE-123"]


def run(argv, adapter=None):
    """Run the shared command line; returns (exit, document)."""
    out = io.StringIO()
    code = cli.main(
        adapter or FakeAdapter(),
        argv,
        stdin=io.BytesIO(),
        stdout=out,
        stderr=io.StringIO(),
    )
    return code, json.loads(out.getvalue())


def test_pages_and_help_describe_the_interface():
    """pages lists every route, with exclusions; help without topics gives usage."""
    code, document = run(["pages"])
    assert code == 0 and validate(document, PAGES_JSON_SCHEMA) == []
    assert [page["name"] for page in document["pages"]] == ["controls", "login"]
    assert document["pages"][1]["excluded"] == "browser sign-in"
    code, document = run(["pages", "--search", "PAUSE"])
    assert [page["name"] for page in document["pages"]] == ["controls"]
    code, document = run(["help"])
    assert code == 0 and document["topics"] == []
    assert document["usage"].startswith("pk-fake pages")
    code, document = run(["help", "nope"])
    assert code == 2 and document["error"]["code"] == "usage"


def test_a_product_with_help_topics_lists_them_beside_the_usage():
    """AUTO-R-004: the topics never take the usage's place (#3805)."""

    class Helpful(FakeAdapter):
        """A product with one help topic."""

        def help_topics(self):
            """Its one topic."""
            return {"pausing": "Pause the mail"}

        def help_text(self, topic):
            """The topic's text."""
            return f"All about {topic}."

    code, document = run(["help"], Helpful())
    assert code == 0 and document["usage"].startswith("pk-fake pages")
    assert document["topics"] == [{"topic": "pausing", "title": "Pause the mail"}]
    code, document = run(["help", "pausing"], Helpful())
    assert code == 0 and document["text"] == "All about pausing."


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["frobnicate"],
        ["get"],
        ["post", "controls"],
        ["get", "controls", "--form", "x"],
        ["post", "--from", "x.json"],
        ["post", "controls", "--form", "x", "--request-key", "not-a-uuid"],
        ["get", "controls", "--nope"],
    ],
)
def test_malformed_command_lines_exit_2_without_echoing_input(argv):
    """argparse's own message, which may echo input, is never printed."""
    code, document = run(argv)
    assert code == 2 and document["ok"] is False
    assert document["error"] == {
        "code": "usage",
        "message": "The command line is not valid; see --help.",
    }


def test_output_redacts_known_secrets_raw_and_json_escaped():
    """Every printed document passes through redaction (AUTO-R-019)."""
    text = cli.redact(
        '{"a": "S3CRET\\"VALUE", "b": "plain S3CRET-VALUE-123"}',
        ['S3CRET"VALUE', "S3CRET-VALUE-123"],
    )
    assert "S3CRET" not in text and text.count(cli.REDACTED) == 2
    # A short value is never searched for: it could match ordinary text.
    assert cli.redact("abc", ["abc"]) == "abc"


def test_output_redacts_html_escaped_secrets_too():
    """A secret drawn into a page is HTML-escaped, and JSON-escaped once
    printed in a document; every one of its forms is redacted (AUTO-R-019)."""
    secret = "<k&y\"one'\nline-2>"
    forms = cli.secret_forms(secret)
    assert {
        secret,
        "&lt;k&amp;y&quot;one&#x27;\nline-2&gt;",
        "&lt;k&amp;y\"one'\nline-2&gt;",
        "<k&y\\\"one'\\nline-2>",
        "&lt;k&amp;y&quot;one&#x27;\\nline-2&gt;",
    } <= forms
    text = json.dumps(
        {
            "html": f'<input value="{html.escape(secret)}">',
            "text": html.escape(secret, quote=False),
        }
    )
    assert "line-2" not in cli.redact(text, [secret])


def test_the_invocation_log_names_closed_facts_only(caplog):
    """The log line has the verb and exit, never a field value (AUTO-R-020)."""
    caplog.set_level(logging.INFO, logger="parishkit.automation")

    class Admitting(FakeAdapter):
        """Admits nothing: the command fails before anything is sent."""

        def invocation(self, args, **options):
            """Refuse the session."""
            raise errors.UsageError("no session")

    code, _ = run(
        ["post", "controls", "--form", "f", "reason=DISTINCTIVE-VALUE"], Admitting()
    )
    assert code == 2
    [record] = [item for item in caplog.records if item.name == "parishkit.automation"]
    assert record.automation["verb"] == "post" and record.automation["exit"] == 2
    assert record.automation["route"] == "controls"
    assert "DISTINCTIVE-VALUE" not in repr(vars(record))


def test_a_multiple_choice_can_be_cleared_and_disabled_choices_refused():
    """FIELD= clears ticked boxes; a disabled choice is never offered."""
    boxes = {
        "name": "types",
        "label": "Types",
        "type": "checkbox",
        "required": False,
        "multiple": True,
        "value": ["receipt"],
        "choices": [
            {"value": "receipt", "label": "Receipts"},
            {"value": "report", "label": "Reports", "disabled": True},
        ],
        "errors": [],
    }
    form = make_form(fields=[boxes], hidden={"action": "save", "tag": ["a", "b"]})
    assert submission(form, {}) == {
        "action": ["save"],
        "tag": ["a", "b"],
        "types": ["receipt"],
    }
    assert "types" not in submission(form, {"types": [""]})
    with pytest.raises(errors.UsageError):
        submission(form, {"types": ["report"]})


def test_get_only_options_and_from_arguments_are_refused():
    """--submit and --row need --from on get; --arg never goes with --from."""
    for argv in (
        ["get", "controls", "--submit", "go"],
        ["get", "controls", "--row", "1"],
        ["post", "--from", "x.json", "--form", "f", "--arg", "a=b"],
        ["get", "--from", "x.json", "--form", "f", "--table", "t"],
    ):
        code, document = run(argv)
        assert code == 2 and document["error"]["code"] == "usage", argv


def test_temporary_unavailability_exits_3():
    """A form unavailable during an update is a retry, not a refusal."""
    with pytest.raises(errors.Unavailable) as refused:
        submission(make_form(available=False, temporary=True, reason="Updating."), {})
    assert refused.value.exit == 3 and refused.value.code == "unavailable"


def test_a_clearing_submitter_sends_only_the_kept_fields():
    """A filter form's Clear (the adapter's clear marker) sends its hidden
    fields not marked as filters and its view fields, never its own name
    or the other fields; Apply, the one submitter that sends values, is
    the default, so no --submit is needed for it (#2779)."""
    from parishkit.automation.extract import Markup, extract

    markup = Markup(
        clear_attribute="data-clear",
        filter_attribute="data-filter",
        view_attribute="data-view",
    )
    document = extract(
        """<main><form id="table-filters" method="get" action="/logs/">
<input type="hidden" name="zone" value="America/New_York">
<input type="hidden" name="sort" value="-at">
<input type="hidden" name="subject" value="abc" data-filter>
<label for="mode">Mode</label><select id="mode" name="mode" data-view>
<option value="live" selected>Live</option><option value="test">Test</option></select>
<label for="kind">Kind</label><input id="kind" name="kind" value="sign_in">
<button type="submit">Apply filters</button>
<button type="submit" name="filters" value="clear" data-clear>Clear filters</button>
</form></main>""",
        markup=markup,
        resolve_link=lambda href: {"url": href},
    )
    [form] = document["forms"]
    assert form["kept"] == ["zone", "sort", "mode"]
    assert [item.get("clears", False) for item in form["submitters"]] == [False, True]
    applied = submission(form, {"kind": ["refused"]})
    assert applied == {
        "zone": ["America/New_York"],
        "sort": ["-at"],
        "subject": ["abc"],
        "mode": ["live"],
        "kind": ["refused"],
    }
    cleared = submission(form, {}, submitter="filters=clear")
    assert cleared == {
        "zone": ["America/New_York"],
        "sort": ["-at"],
        "mode": ["live"],
    }
    with pytest.raises(errors.UsageError):
        submission(form, {"kind": ["refused"]}, submitter="filters=clear")
