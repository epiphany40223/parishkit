"""The codes and reasons pages with a refusal body of their own record (#1444).

The strict test settings refuse an Admin refusal the log can say nothing
about; these tests pin what each page fixed for it records. No database:
``record_refusal`` is replaced by a list, as in ``test_admin_refusal_log.py``,
and a page's drawing is stubbed where it would read the database. The
hosted-file rename's ``in_use`` code is checked against PostgreSQL in
``database/test_hosted_files_postgresql.py``.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import IntegrityError, OperationalError
from django.http import HttpResponse, QueryDict

from parishkit.stewardship.accounts import setup_views
from parishkit.stewardship.audit import log_views
from parishkit.stewardship.jobs import delivery_views
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import ErrorCode
from parishkit.stewardship.web.refusals import unexpected_fields, with_default_code

from .test_admin_refusal_log import answer, recorded, request_for  # noqa: F401


def counted_refusal():
    """An unexpected-fields refusal that counts one extra submitted name."""
    return unexpected_fields(QueryDict("note=a&zz=1"), allowed={"note"})


def test_the_mail_error_page_records_its_code_and_refusal(recorded):  # noqa: F811
    """Sent mail's error page: its code, and the refusal it shows."""
    answer(delivery_views._error(ErrorCode.INVALID, 400, counted_refusal()))
    answer(delivery_views._error(ErrorCode.DENIED, 403))
    first, second = (record.context() for record in recorded)
    assert first["codes"] == ["invalid"]
    assert first["reason"] == "unexpected_fields"
    assert first["unexpected_count"] == 1
    assert second["codes"] == ["denied"] and second["reason"] == "unclassified"


def test_a_refusal_about_one_email_links_to_it_by_name():
    """#4332: also one that only the database makes; an outage has no link, and a
    refusal about something else keeps the previous page."""
    email = uuid4()
    link = f'<a href="/admin/mail/sent/{email}/">Open the email</a>'
    previous = '<a href="/admin/mail/">Return to the previous page</a>'
    refused, lost = IntegrityError(), OperationalError()
    refused.__cause__ = Exception()
    refused.__cause__.sqlstate = "23514"
    for answered, status, shown in (
        (delivery_views._error(ErrorCode.STALE, 409, email=email), 409, link),
        (delivery_views._database_error(refused, email=email), 409, link),
        (delivery_views._database_error(lost, email=email), 503, None),
        (
            delivery_views._error(ErrorCode.INVALID, 400, back="/admin/mail/"),
            400,
            previous,
        ),
    ):
        html = answered.content.decode()
        assert answered.status_code == status
        for words in (link, previous):
            assert (words in html) is (words == shown), (status, words)


def stale_preview(*_, **__):
    """A review whose emails changed since it was drawn."""
    raise StaleRecordError()


@pytest.mark.parametrize(
    ("data", "reason", "codes", "unexpected"),
    [
        # A stale form's extra field: the refusal's own reason and count.
        (
            {"action": "preview", "kind": "a", "scope": "page", "zz": "1"},
            "unexpected_fields",
            ["invalid"],
            1,
        ),
        # A review that changed: its step's reason, and its key as the code.
        (
            {"action": "continue", "preview": "p", "note": "c"},
            "stale_page",
            ["changed"],
            None,
        ),
    ],
)
def test_a_refused_bulk_action_records_its_refusal(
    recorded,  # noqa: F811
    monkeypatch,
    data,
    reason,
    codes,
    unexpected,
):
    """A refused bulk step answers with the review dialog's fragment (#2296),
    which records the refusal's reason, its code and any unexpected count."""
    monkeypatch.setattr(delivery_views, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(
        delivery_views, "_principal", lambda *_, **__: SimpleNamespace(identity="a")
    )
    monkeypatch.setattr(delivery_views.delivery_bulk, "load_preview", stale_preview)
    # A bulk action names its action; any other POST is a filtered read.
    request = request_for("/admin/mail/sent/", data=data)
    answer(delivery_views.delivery_list(request), request)
    (record,) = recorded
    context = record.context()
    assert context["reason"] == reason
    assert context["codes"] == codes
    assert context.get("unexpected_count") == unexpected


def test_the_logs_error_page_records_its_code(recorded):  # noqa: F811
    """System logs' own error page."""
    answer(log_views._error(ErrorCode.INVALID, 400, query_string=True))
    (record,) = recorded
    assert record.context()["codes"] == ["invalid"]


def test_setups_error_page_keeps_the_refusals_reason(recorded, monkeypatch):  # noqa: F811
    """The wizard page drawn from the JSON answer keeps its reason and class."""
    monkeypatch.setattr(
        setup_views, "runtime", lambda: (_ for _ in ()).throw(PermissionError())
    )
    monkeypatch.setattr(
        setup_views,
        "render",
        lambda request, template, context, status: HttpResponse(status=status),
    )
    request = request_for()
    request.method = "GET"
    page = setup_views.page_error(
        request, StaleRecordError(), fallback=lambda _: HttpResponse(status=409)
    )
    answer(page, request)
    (record,) = recorded
    context = record.context()
    assert context["status"] == 409
    assert context["exception_class"] == "stale_record_error"


def test_a_default_code_must_be_a_closed_identifier():
    """As for ``with_codes``: a page names closed codes only."""
    with pytest.raises(TypeError):
        with_default_code(HttpResponse(status=400), "Not a code")
