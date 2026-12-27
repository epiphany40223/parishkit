"""Last year's starting file on a new site (#527), on PostgreSQL: the table and its
guard, the three addresses, their audit entries, and who gets in.

The files are the writer's own example and changes of it. An upload may be large, so
what refuses it before its body is read is held with a body that counts its reads.
"""

import base64
import hashlib
import json
import threading
from contextlib import contextmanager
from html import unescape
from io import BytesIO
from uuid import uuid4

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.test.client import BOUNDARY, encode_multipart

from parishkit.stewardship.accounts import campaign_setup_upload as files
from parishkit.stewardship.accounts import campaign_setup_upload_views as views
from parishkit.stewardship.accounts.campaign_setup_reader import REFUSALS
from parishkit.stewardship.accounts.campaign_setup_upload_models import (
    CampaignSetupUpload,
)
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.source.snapshot_models import SourceCurrent

from ..campaign_setup_example import SAMPLE
from ..policy_factory import address
from ..source_samples import source
from .admin_cli_helpers.generic import generic, out
from .auth_builders import signed_in, unguarded
from .automation_builders import paired
from .campaign_builders import add_draft, change
from .task_logins import task_login, web_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_source_families_postgresql import (  # noqa: F401
    publish,
    source_singletons,
)

pytestmark = pytest.mark.django_db(transaction=True)
CREATE = "/admin/campaign/first/"
FOUND = CREATE + "file/"
UPLOAD = FOUND + "uploads/"
REMOVE = FOUND + "removal/"
NAME = "stewardship-campaign-setup-2055.json"
FILE = SAMPLE.read_bytes()
DIGEST = hashlib.sha256(FILE).hexdigest()
MIB = 1024 * 1024
UNAVAILABLE = "The campaign can't be created right now."


@pytest.fixture
def offered(monkeypatch):
    """The choice as it will be for a browser once the file can be used."""
    monkeypatch.setattr(files, "OFFERED", True)


@pytest.fixture
def browser(auth_service, google, offered):
    """An Administrator of a new site whose ParishSoft data is loaded."""
    publish(source())
    return signed_in()[0]


def token(client):
    """The Admin CSRF secret, which the page script sends in the header."""
    return client.cookies["pk_admin_csrf"].value


def upload(client, data=FILE, name=NAME, **fields):
    """Post one file as the page script does."""
    sent = {"start": "file", "file": SimpleUploadedFile(name, data)} | fields
    return client.post(UPLOAD, sent, HTTP_X_CSRFTOKEN=token(client))


def start_fresh(client, version, sha256=DIGEST):
    """Start fresh's confirmation, on a page that showed this version of this file."""
    values = {"version": version, "sha256": sha256}
    values["csrfmiddlewaretoken"] = token(client)
    return client.post(REMOVE, values)


def text(response):
    """A page's text, unescaped."""
    return unescape(response.content.decode())


def trail():
    """Every audit entry about a starting file: its kind and its context."""
    kinds = AuditEvent.objects.filter(event_type__startswith="campaign_setup_file_")
    return [
        (event.event_type, AuditContext.objects.get(event=event).context)
        for event in kinds.order_by("created_at")
    ]


def test_a_file_is_checked_kept_shown_and_forgotten(browser):
    """The whole way, and what the audit log says of it."""
    drawn = text(browser.get(CREATE))
    assert drawn.index("campaign-setup-form") < drawn.index('id="settings-form"')
    empty = browser.get(FOUND)
    assert empty.status_code == 200 and "campaign-setup-form" in text(empty)

    answer = upload(browser)
    assert (answer.status_code, answer["Location"]) == (302, FOUND)
    row = CampaignSetupUpload.objects.get()
    assert bytes(row.data) == FILE and (row.name, row.version) == (NAME, 1)
    assert row.uploaded_by == PortalUser.objects.get().pk

    page = browser.get(FOUND)
    assert page.status_code == 200 and page["Cache-Control"] == "no-store"
    shown = text(page)
    for words in (
        NAME,
        "What comes along",
        "Family welcome",
        # The source's one fund and Ministries are others than last year's.
        "These are not the same in ParishSoft any more.",
        "Not taken over",
    ):
        assert words in shown, words
    assert "We began in 1950" not in shown
    assert f"{NAME} is checked and kept." in " ".join(text(browser.get(CREATE)).split())

    # Another file takes its place, and the page seen before is out of date.
    changed = json.loads(FILE)
    changed["campaign_year"] = "2056"
    assert upload(browser, json.dumps(changed).encode()).status_code == 302
    row.refresh_from_db()
    assert (CampaignSetupUpload.objects.count(), row.version) == (1, 2)
    # The earlier version, another file's digest, and both: none is the kept one.
    for shown_then in ((1, row.sha256), (2,), (1,)):
        late = start_fresh(browser, *shown_then)
        assert late.status_code == 409 and CampaignSetupUpload.objects.exists()

    gone = start_fresh(browser, 2, row.sha256)
    assert (gone.status_code, gone["Location"]) == (302, FOUND)
    assert not CampaignSetupUpload.objects.exists()
    assert start_fresh(browser, 2, row.sha256).status_code == 409
    first, second, last = trail()
    assert first[0] == second[0] == "campaign_setup_file_checked"
    assert first[1].keys() == {
        "outcome",
        "file_size",
        "file_fingerprint",
        "matching_count",
        "count",
    }
    assert first[1]["file_size"] == len(FILE) and first[1]["count"] == 2
    assert last == (
        "campaign_setup_file_discarded",
        {"outcome": "succeeded", "file_fingerprint": row.sha256},
    )


def test_start_fresh_forgets_only_the_file_that_was_seen(browser):
    """The version starts again at 1 when a file is kept after one was forgotten."""
    assert upload(browser).status_code == 302
    assert start_fresh(browser, 1).status_code == 302
    changed = json.loads(FILE)
    changed["campaign_year"] = "2056"
    assert upload(browser, json.dumps(changed).encode()).status_code == 302
    assert CampaignSetupUpload.objects.get().version == 1
    late = start_fresh(browser, 1)
    assert late.status_code == 409
    assert "changed in another tab or session" in text(late)
    assert CampaignSetupUpload.objects.exists()


HOSTILE = "<script>alert(1)</script>"


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", "unreadable"),
        (b"%PDF-1.4\n%%EOF", "unreadable"),
        (b"PK\x03\x04" + b"\0" * 100, "unreadable"),
        (b'{"a":' * 200_000, "unreadable"),
        (b'{"format": "' + HOSTILE.encode() + b'"}', "other"),
        (FILE.replace(b'"format_version": 1', b'"format_version": 2'), "newer"),
        (FILE.replace(b'"Synthetic stewardship"', b"5"), "damaged"),
    ],
)
def test_a_refused_file_is_said_at_its_field_and_the_kept_one_stays(
    browser, caplog, data, code
):
    """400 with the choices again. The audit has the code, and nothing of the file."""
    assert data != FILE
    assert upload(browser).status_code == 302
    answer = upload(browser, data, name=f"{HOSTILE}.json")
    assert answer.status_code == 400 and answer["Cache-Control"] == "no-store"
    shown = text(answer)
    assert 'id="campaign-setup-upload"' in shown and "data-error-summary" in shown
    assert str(REFUSALS[code]) in shown and HOSTILE not in shown
    assert bytes(CampaignSetupUpload.objects.get().data) == FILE
    kind, context = trail()[-1]
    assert kind == "campaign_setup_file_refused"
    assert (context["review_reason"], context["file_size"]) == (code, len(data))
    assert context["outcome"] == "denied" and len(context) == 4
    assert HOSTILE not in caplog.text and NAME not in caplog.text


def test_a_file_name_is_cleaned_and_escaped(browser):
    """It is a stranger's text too."""
    assert upload(browser, name=f"x/{HOSTILE}\u202e'&.json").status_code == 302
    kept = CampaignSetupUpload.objects.get().name
    assert not set('<>/"') & set(kept)
    page = browser.get(FOUND).content.decode()
    assert "<script>alert" not in page and "&#x27;&amp;.json" in page


class Tripwire:
    """A request body that counts every read and yields nothing."""

    def __init__(self):
        self.reads = 0

    def read(self, *args):
        """Count the read."""
        self.reads += 1
        return b""

    readline = read


def unread(client, *, csrf=True, length="1000"):
    """Post a body that counts its reads; the answer and the count."""
    body = Tripwire()
    extra = {
        "wsgi.input": body,
        "CONTENT_LENGTH": length,
        "CONTENT_TYPE": "multipart/form-data; boundary=x",
    }
    if csrf:
        extra["HTTP_X_CSRFTOKEN"] = token(client)
    return client.generic("POST", UPLOAD, **extra), body.reads


def test_what_can_be_refused_is_refused_before_the_body_is_read(browser, monkeypatch):
    """The token, the length, the switch and the site's state."""
    answer, reads = unread(browser, csrf=False)
    assert (answer.status_code, reads) == (403, 0)
    answer, reads = unread(browser, length="")
    assert (answer.status_code, reads) == (400, 0)
    answer, reads = unread(browser, length=str(views.MAX_REQUEST + 1))
    assert (answer.status_code, reads) == (400, 0)
    assert str(REFUSALS["too_large"]) in text(answer)
    assert trail()[-1][1]["review_reason"] == "too_large"
    monkeypatch.setattr(files, "OFFERED", False)
    answer, reads = unread(browser)
    assert (answer.status_code, reads) == (409, 0)
    assert not CampaignSetupUpload.objects.exists()


def test_the_limit_is_28_mib(browser):
    """One byte more is refused by its size, before it is parsed."""
    answer = upload(browser, b"x" * (28 * MIB + 1))
    assert answer.status_code == 400
    assert trail()[-1][1] == {
        "outcome": "denied",
        "review_reason": "too_large",
        "file_size": 28 * MIB + 1,
    }


def test_only_the_forms_own_fields_are_taken(browser):
    """No file, two files, another field, the other choice, or a query."""
    empty = browser.post(UPLOAD, {"start": "file"}, HTTP_X_CSRFTOKEN=token(browser))
    assert empty.status_code == 400 and str(views.NO_FILE) in text(empty)
    two = [SimpleUploadedFile(NAME, FILE), SimpleUploadedFile(NAME, FILE)]
    for fields in ({"file": two}, {"extra": "x"}, {"start": "fresh"}):
        assert upload(browser, **fields).status_code == 400
    assert browser.get(FOUND, {"x": "1"}).status_code == 400
    assert start_fresh(browser, "x").status_code == 400
    assert start_fresh(browser, 1, "x").status_code == 400
    for method in ("get", "put", "delete"):
        assert getattr(browser, method)(
            UPLOAD, HTTP_X_CSRFTOKEN=token(browser)
        ).status_code in (405, 403)
    assert not CampaignSetupUpload.objects.exists() and not trail()


@contextmanager
def held(key):
    """Somebody else's hold of one of the two locks, on another connection."""
    taken, release = threading.Event(), threading.Event()

    def other():
        """Hold it until the caller is done."""
        try:
            with files.FileLock(key):
                taken.set()
                release.wait(60)
        finally:
            connection.close()

    thread = threading.Thread(target=other)
    thread.start()
    try:
        assert taken.wait(10)
        yield
    finally:
        release.set()
        thread.join(20)


BUSY = "Another starting file is being checked right now."


def test_one_file_is_sent_at_a_time(browser):
    """The second person hears so at once, before the file is read. Pages stay open."""
    assert upload(browser).status_code == 302
    with held(files.UPLOAD_LOCK):
        answer, reads = unread(browser)
        page = browser.get(FOUND)
    assert (answer.status_code, reads) == (503, 0)
    assert BUSY in text(answer)
    assert "Wait a few minutes, then try again." in text(answer)
    assert page.status_code == 200 and "What comes along" in text(page)
    assert upload(browser).status_code == 302


def test_a_kept_file_is_never_answered_as_busy(browser, monkeypatch):
    """While another one is read, its page has its name and says to open it again."""
    monkeypatch.setattr(views, "PAGE_WAIT", 0.5)
    monkeypatch.setattr(views, "UPLOAD_WAIT", 0.5)
    with held(files.READ_LOCK):
        # Without a kept file there is nothing to wait for.
        empty = browser.get(FOUND)
        busy = upload(browser)
    assert empty.status_code == 200 and "campaign-setup-form" in text(empty)
    assert busy.status_code == 503 and BUSY in text(busy)
    assert upload(browser).status_code == 302
    with held(files.READ_LOCK):
        page = browser.get(FOUND)
    shown = text(page)
    assert page.status_code == 200 and NAME in shown
    assert "This file is kept." in shown
    assert "It is being checked right now. Open this page again in a moment." in shown
    assert "What comes along" in text(browser.get(FOUND))


def free():
    """Whether both locks can be taken from another connection."""
    found = []

    def other():
        """This test's own connection could take its own locks again."""
        try:
            with files.FileLock(files.UPLOAD_LOCK), files.FileLock(files.READ_LOCK):
                found.append(True)
        except files.FileBusy:
            found.append(False)
        finally:
            connection.close()

    thread = threading.Thread(target=other)
    thread.start()
    thread.join(20)
    return found == [True]


def test_the_locks_are_given_back(browser, monkeypatch):
    """After a kept file, its page, a refused one, a malformed body and a mistake."""
    with files.FileLock(files.READ_LOCK):
        assert not free()
    assert upload(browser).status_code == 302 and free()
    assert browser.get(FOUND).status_code == 200 and free()
    assert upload(browser, b"{}").status_code == 400 and free()
    malformed = browser.generic(
        "POST",
        UPLOAD,
        b"nothing",
        content_type="multipart/form-data; boundary=x",
        HTTP_X_CSRFTOKEN=token(browser),
    )
    assert malformed.status_code == 400 and free()

    def fail(data):
        """A mistake of our own."""
        raise RuntimeError

    monkeypatch.setattr(files, "check", fail)
    for act in (lambda: upload(browser), lambda: browser.get(FOUND)):
        with pytest.raises(RuntimeError):
            act()
        assert free()


class Broken(Tripwire):
    """A body whose connection breaks while it is read."""

    def read(self, *args):
        """What the server raises then."""
        raise OSError("The connection was reset.")

    readline = read


def test_an_upload_that_broke_off_is_said_so(browser):
    """Whether the server raises or ends the body early: no error page, the kept file
    stays, and the audit log doesn't say that the file was bad."""
    assert upload(browser).status_code == 302
    sent = {"start": "file", "file": SimpleUploadedFile(NAME, FILE * 3)}
    content_type = f"multipart/form-data; boundary={BOUNDARY}"
    whole = encode_multipart(BOUNDARY, sent)
    for body, length in (
        (Broken(), 1000),
        (BytesIO(whole[: len(whole) // 3]), len(whole) + views.FORM_ROOM),
    ):
        answer = browser.generic(
            "POST",
            UPLOAD,
            HTTP_X_CSRFTOKEN=token(browser),
            **{
                "wsgi.input": body,
                "CONTENT_LENGTH": str(length),
                "CONTENT_TYPE": content_type,
            },
        )
        assert answer.status_code == 400
        assert str(views.CUT_OFF) in text(answer)
        assert 'id="campaign-setup-input_error"' in text(answer)
        assert free()
    assert bytes(CampaignSetupUpload.objects.get().data) == FILE
    assert [kind for kind, _context in trail()] == ["campaign_setup_file_checked"]


@pytest.mark.parametrize(
    ("state", "post", "get"),
    # Under a restore review every Admin page leads to that review's.
    [
        ({"mode": "production"}, 409, 409),
        ({"restore_review_required": True}, 503, 302),
    ],
)
def test_in_production_and_under_a_restore_review_it_is_closed(
    browser, state, post, get
):
    """All three addresses, and the upload before its body is read."""
    assert upload(browser).status_code == 302
    with unguarded():
        SystemConfiguration.objects.update(**state)
    answer, reads = unread(browser)
    assert (answer.status_code, reads) == (post, 0)
    assert start_fresh(browser, 1).status_code == post
    page = browser.get(FOUND)
    assert page.status_code == get and NAME not in text(page)
    assert CampaignSetupUpload.objects.exists()


def test_the_webs_own_login_does_all_of_it(browser):
    """Its rights are enough for the row, and for what the guard reads."""
    with web_login():
        assert upload(browser).status_code == 302
        assert upload(browser).status_code == 302
        assert "What comes along" in text(browser.get(FOUND))
        assert start_fresh(browser, 2).status_code == 302
    assert not CampaignSetupUpload.objects.exists()


def test_a_browser_is_kept_out_while_it_is_not_offered(auth_service, google):
    """Nothing is drawn, and each address answers as an unavailable campaign does."""
    publish(source())
    browser, _ = signed_in()
    assert "campaign-setup-form" not in text(browser.get(CREATE))
    for answer in (browser.get(FOUND), upload(browser), start_fresh(browser, 1)):
        assert answer.status_code == 409 and UNAVAILABLE in text(answer)
    assert not CampaignSetupUpload.objects.exists() and not trail()


def test_staff_and_strangers_are_refused(auth_service, google, offered):
    """Administrators alone, as for Create the campaign."""
    publish(source())
    store = auth_service.store
    rule = address("staff@example.org", ("staff",))
    added = [{"operation": "add", "section": "login_rules", **rule}]
    change(store, store.active(), uuid4(), added)
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    browser, _ = signed_in()
    answer, reads = unread(browser)
    assert (answer.status_code, reads) == (403, 0)
    assert browser.get(FOUND).status_code == 403
    assert start_fresh(browser, 1).status_code == 403


def test_without_parishsoft_data_a_kept_file_is_shown_and_not_compared(browser):
    """A new file has to wait, as the campaign itself."""
    assert upload(browser).status_code == 302
    with unguarded():
        SourceCurrent.objects.update(snapshot=None, generation=0, organization_id=None)
    shown = text(browser.get(FOUND))
    assert "Not compared yet." in shown and "What comes along" in shown
    assert upload(browser).status_code == 409
    assert start_fresh(browser, 1).status_code == 302
    waiting = browser.get(FOUND)
    assert waiting.status_code == 200 and "No file is kept." in text(waiting)


def test_once_a_campaign_exists_it_is_closed(browser, auth_service):
    """The addresses and the table's guard refuse; the row itself stays."""
    assert upload(browser).status_code == 302
    add_draft(auth_service.store, auth_service.store.active(), uuid4())
    assert Campaign.objects.exists()
    for answer in (browser.get(FOUND), upload(browser), start_fresh(browser, 1)):
        assert answer.status_code == 409
    row = CampaignSetupUpload.objects.get()
    with pytest.raises(DatabaseError, match="first campaign only"):
        CampaignSetupUpload.objects.update(name="other.json")
    assert row.version == 1


def test_a_kept_file_that_can_no_longer_be_read(browser, monkeypatch):
    """The page says why and lets it go."""
    assert upload(browser).status_code == 302

    def refuse(data):
        """Today's rules refuse it."""
        raise views.SetupFileRefused("newer")

    monkeypatch.setattr(files, "check", refuse)
    shown = text(browser.get(FOUND))
    assert "This file can't be used any more." in shown
    assert "This release of Stewardship doesn't accept it." in shown
    assert start_fresh(browser, 1).status_code == 302


def test_pk_admin_reaches_it_in_testing(auth_service, google, monkeypatch, tmp_path):
    """Not offered to a browser, the choice is there for ``get`` and ``post``."""
    publish(source())
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    code, page, _ = run("get", "campaign_create", secret=secret)
    assert code == 0, page
    frame = f"pk-admin-file/1 file {NAME} ".encode() + base64.b64encode(FILE) + b"\n"
    code, landed, summary = out(
        run,
        "post",
        "--from",
        run.save(page, "create"),
        "--form",
        "campaign-setup-form",
        "start=file",
        "file=@-",
        secret=secret,
        extra=frame,
    )
    assert code == 0, summary
    assert bytes(CampaignSetupUpload.objects.get().data) == FILE
    code, landed, _ = run("get", "campaign_setup_upload", secret=secret)
    assert code == 0 and "This file can be used." in json.dumps(landed)
    code, _, summary = out(
        run,
        "post",
        "--from",
        run.save(landed, "found"),
        "--form",
        "campaign-setup-discard",
        "--yes",
        secret=secret,
    )
    assert code == 0 and not CampaignSetupUpload.objects.exists(), summary


# ------------------------------------------------------------- the table

TABLE = "stewardship_campaign_setup_file"
GUARD = f"{TABLE}_guard_v1"
INSERT = (
    f"INSERT INTO {TABLE} (id,version,name,sha256,data,uploaded_by) VALUES "
    "(%s,%s,%s,encode(sha256(%s),'hex'),%s,%s)"
)


def sql(statement, params=()):
    """One statement on this connection."""
    with connection.cursor() as cursor:
        cursor.execute(statement, params or None)
        return cursor.fetchone() if cursor.description else None


def refused(statement, params=(), message=""):
    """The database refuses the statement, for this reason."""
    with pytest.raises(DatabaseError, match=message), transaction.atomic():
        sql(statement, params)


def test_the_table_keeps_one_row_with_its_own_digest(browser):
    """Whoever writes it: an Administrator's, one, whole, and counted by itself."""
    admin = PortalUser.objects.get().pk

    def row(*, key=1, name=NAME, data=b"{}", digest=None, actor=admin):
        """One row's values."""
        return (key, 7, name, digest or data, data, actor)

    for values, message in (
        (row(actor=uuid4()), "needs an Administrator"),
        (row(key=2), "campaign_setup_file_one"),
        (row(name="a/b"), "campaign_setup_file_name"),
        (row(name="a\nb"), "campaign_setup_file_name"),
        (row(name=""), "campaign_setup_file_name"),
        (row(data=b""), "own size and digest"),
        (row(digest=b"other"), "own size and digest"),
        (row(data=b"x" * (28 * MIB + 1)), "own size and digest"),
    ):
        refused(INSERT, values, message)
    sql(INSERT, row())
    assert sql(f"SELECT version FROM {TABLE}") == (1,)
    refused(INSERT, row(), "duplicate key")
    sql(f"UPDATE {TABLE} SET name='b.json',version=90,uploaded_at='2001-01-01'")
    assert sql(f"SELECT version,uploaded_at>now()-interval '1 hour' FROM {TABLE}") == (
        2,
        True,
    )
    refused(f"UPDATE {TABLE} SET data='x'", (), "own size and digest")
    with unguarded():
        SystemConfiguration.objects.update(mode="production")
    refused(f"UPDATE {TABLE} SET name='c.json'", (), "first campaign only")
    with unguarded():
        SystemConfiguration.objects.update(mode="testing", restore_review_required=True)
    refused(f"UPDATE {TABLE} SET name='c.json'", (), "first campaign only")
    sql(f"DELETE FROM {TABLE}")


@pytest.mark.parametrize(
    "role", [ServiceRole.WORKER, ServiceRole.SCHEDULER, ServiceRole.MAIL_DISPATCH]
)
def test_no_other_login_reads_or_writes_it(role):
    """Web alone has rights."""
    with task_login(role, exact=True):
        for statement in (
            f"SELECT name FROM {TABLE}",
            f"DELETE FROM {TABLE}",
            f"UPDATE {TABLE} SET name='x'",
        ):
            refused(statement, (), "permission denied")


# The migration.

(FROZEN_FILE,) = (SCHEMA_FILES / "migrations").glob("*_campaign_setup_file.sql")
NUMBER = FROZEN_FILE.name[:4]
FROZEN = FROZEN_FILE.read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]


def test_the_file_installs_whole_again():
    """On a database without its objects, as an upgraded site is."""
    with transaction.atomic():
        sql(f"DROP TABLE {TABLE}")
        sql(f"DROP FUNCTION {GUARD}()")
        sql(FROZEN)
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (f"DROP TABLE {TABLE}", "not installed"),
        (f"GRANT SELECT ON {TABLE} TO PUBLIC", "PUBLIC holds"),
        (f"ALTER TABLE {TABLE} DROP CONSTRAINT campaign_setup_file_one", "a check"),
        (f"GRANT EXECUTE ON FUNCTION {GUARD}() TO PUBLIC", "guard is not"),
        (f"ALTER FUNCTION {GUARD}() SECURITY DEFINER", "guard is not"),
        (f"ALTER FUNCTION {GUARD}() SET search_path TO public", "guard is not"),
        (f"ALTER TABLE {TABLE} DISABLE TRIGGER {TABLE}_guard", "trigger was not"),
        (f"DROP TRIGGER {TABLE}_guard ON {TABLE}", "trigger was not"),
    ],
)
def test_the_closing_check_refuses(statement, message):
    """It passes on what the file installed, and refuses each other state."""
    with transaction.atomic():
        sql(CHECK)
        sql(statement)
        refused(CHECK, (), f"Migration {NUMBER}.*{message}")
        transaction.set_rollback(True)
