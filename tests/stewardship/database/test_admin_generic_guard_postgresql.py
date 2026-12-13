"""The Admin automation guard: every page it reaches, every secret form (#2779).

One test drives ``pk-admin get`` over every page and status read of the
admin route set that the test data reaches (each argument-free route, then
every admin page a reached document links to), and ``pk-admin post`` of
every form that holds a secret, with a seeded key and another field
invalid, so the page drawn again after the refusal is checked too. Across
every output (documents, ``data``, errors, standard error) and every log
record it fails on:

- a seeded secret (the sign-in provider's client secret and the pasted
  keys, with quotes and line breaks, and the stored credentials setup
  installed), the automation session's secret, a command session's key or
  its CSRF secret, in any of its written forms: raw, HTML-escaped or
  JSON-escaped (``cli.secret_forms``; AUTO-R-019);
- a CSRF token, checked by structure, since Django masks it differently on
  every render: no output names ``csrfmiddlewaretoken`` (Stewardship's only
  CSRF token element) and no document has a field of that name (AUTO-R-019);
- a test-data Family's name, email or code in the document of a route
  declared free of personal data (AUTO-R-013);
- a page that fails with an unexpected error (``internal``), an unknown
  outcome or ``unavailable`` (the command assembles the runtimes the
  web's views read, so no reached page answers 503), or a route of the
  set the data no longer reaches and that is not listed as unreached
  (AUTO-R-002, AUTO-R-008).

Personal-data pages are read here as well, so their secrets are checked
too: the test lifts the refusal of printing them, and checks Family data
against the real declarations. A positive control shows that check can
fail: the Family directory, read so, shows every Family fact searched
for, and under the real declarations it is refused with none of them in
any output. Read with ``--out`` under the real declarations, the directory
sends every one of them as the payload alone, which the host wrapper
writes to an owner-only file (``test_pk_admin`` checks that half), and its
summary on standard error and every log record name none of them. Each
reached page is also read with ``--html`` and ``--text`` after the posts,
and those outputs join the search; in the masked HTML a CSRF token's
element stays, so there its value must be the mask instead (AUTO-R-005).
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json
import logging
import re
from uuid import uuid4

import pytest

from parishkit.automation import cli
from parishkit.stewardship import admin_automation
from parishkit.stewardship.accounts import admin_session_store
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.runtime_web import google_provider_settings
from parishkit.stewardship.source.version_models import SourceFamily, SourceMember

from . import test_go_live_cleanup_postgresql as cleanup
from .admin_cli_helpers.generic import runner
from .admin_cli_helpers.go_live import approved
from .campaign_builders import campaign_clock
from .credential_builders import family_code
from .snapshots import db_snapshots  # noqa: F401
from .test_setup_credential_installation_postgresql import MATERIAL
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)

pytestmark = pytest.mark.django_db(transaction=True)

# The test data's one Family, renamed from the shared fixture's "Example"
# (which also names the test parish) so a page showing it is noticed.
FAMILY = {"lastName": "Quillfeather"}
MEMBER = {
    "firstName": "Ottoline",
    "emailAddress": "ottoline.quillfeather@example.org",
}


@pytest.fixture(autouse=True)
def distinctive_family(monkeypatch):
    """Load the setup's ParishSoft data with the distinctive Family above."""
    pages = cleanup.pages
    monkeypatch.setattr(
        cleanup,
        "pages",
        lambda **options: pages(
            **{"family_change": FAMILY, "member_change": MEMBER, **options}
        ),
    )


SEED = uuid4().hex
# The sign-in provider's client secret, with quotes and a line break.
OAUTH_SECRET = f'oauth-"{SEED}"\n<&line-2>'

# What each secret-holding form is posted with: the seeded secret, and
# another field's invalid value, so the page is drawn again after the
# refusal, with the posted secret still in the request. Keyed by page and
# its arguments; a secret form the guard finds without an entry fails.
SECRET_POSTS = {
    ("integration_settings", (("target", "parishsoft"),)): [
        # A key that passes its rule, with the schedule's time invalid.
        (
            f"psk{SEED}",
            {"refresh_schedule_mode": "advanced", "rules-0-at": "25:99"},
        ),
        # A key with quotes and a line break, which its own rule refuses.
        (f'ps-"{SEED}"\nkey', {}),
    ],
    ("integration_settings", (("target", "google_workspace"),)): [
        (
            json.dumps(
                {
                    "type": "service_account",
                    "private_key": f"-----BEGIN KEY-----\n{SEED}\n<&>'\n",
                    "client_email": "mailer@example.iam.gserviceaccount.com",
                },
                indent=2,
            ),
            {"delegated_email": "not-an-address"},
        ),
    ],
    # The Backup encryption key change's public key, a field only --secret
    # fills: a value that is no public key, which the page refuses.
    ("integration_settings", (("target", "backup_key"),)): [
        (f'bk-"{SEED}"\n<&line-2>', {}),
    ],
}

# Page and status routes of the admin route set the test data does not
# reach, each because no reached page links to one of its records: the
# campaign does not have them. A route reached later fails the test until
# it is removed from this list.
UNREACHED = frozenset(
    {
        # Review work's pages exist only while it has work to review, and
        # the Information and Ministry follow-up queues are empty.
        "review_wizard_page",
        "information_item",
        "ministry_followup_item",
        # The test-mail Families page closes once the campaign is live.
        "campaign_mail_families",
        # Records the campaign does not have: sent mail, refusals, report
        # emails and their sends, digests, exports and configuration
        # requests.
        "delivery",
        "delivery_refusal",
        "report_email_edit",
        "report_email_send",
        "report_email_send_item",
        "weekly_digest_snapshot",
        "weekly_digest_item",
        "daily_digest_snapshot",
        "report_export",
        "configuration_request",
        # No hosted file is uploaded (uploads come in #2779's next slice).
        "hosted_file_rename",
    }
)


def written(values):
    """Every written form of each value (raw, HTML- and JSON-escaped)."""
    return {form for value in values if value for form in cli.secret_forms(value)}


def csrf_fields(document):
    """The names of any CSRF fields a page document still carries."""
    found = []
    for form in _forms(document):
        names = {field["name"] for field in form.get("fields", ())}
        names |= set(form.get("hidden") or {})
        found += [name for name in names if "csrf" in name.lower()]
    return found


def _forms(document):
    """Every form of a document, its table rows' included."""
    yield from document.get("forms") or ()
    for table in document.get("tables") or ():
        for row in table.get("rows") or ():
            yield from row.get("forms") or ()


def _links(document):
    """Every admin page a document links to or one of its forms targets,
    its table rows' included (reading a form's target page sends nothing)."""
    yield from document.get("links") or ()
    for table in document.get("tables") or ():
        for row in table.get("rows") or ():
            yield from row.get("links") or ()
    for form in _forms(document):
        yield form.get("target") or {}


def family_facts(ring):
    """The test-data Family's names, email address and codes.

    The distinctive values above, checked to be loaded (earlier source
    versions keep the shared fixture's "Example", which also names the
    test parish, so it is not searched for), and each Family's code.
    """
    assert FAMILY["lastName"] in {
        row.payload.get("lastName") for row in SourceFamily.objects.all()
    }
    assert MEMBER["firstName"] in {
        row.payload.get("firstName") for row in SourceMember.objects.all()
    }
    codes = {
        family_code(ring, family)
        for family in FamilyCampaign.objects.exclude(code_ciphertext=None)
    }
    assert codes
    return {FAMILY["lastName"], *MEMBER.values(), *codes}


def mentions(text, fact):
    """Whether ``fact`` appears in ``text`` as a whole word."""
    return re.search(rf"(?<![\w@.]){re.escape(fact)}(?![\w@])", text) is not None


def targets(document):
    """The pages a page document's forms post to."""
    return {(form.get("target") or {}).get("page") for form in _forms(document)}


def test_no_page_or_secret_form_leaks_a_secret_csrf_token_or_family_data(
    scheduled, monkeypatch, tmp_path, caplog, settings
):
    """The guard of AUTO-R-019 and AUTO-R-013 over the pages the data reaches."""
    caplog.set_level(logging.DEBUG)
    login, service, _ = scheduled.arguments
    settings.SOCIALACCOUNT_PROVIDERS = google_provider_settings(
        {"client_id": "client.apps.example.org", "client_secret": OAUTH_SECRET}
    )
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)
    adapter = admin_automation.StewardshipAdapter()
    routes = {route.name: route for route in adapter.routes()}
    declared = dict(admin_automation.PERSONAL_DATA)
    # Read personal-data pages too, so their secrets are checked; Family
    # data is checked against the real declarations below.
    monkeypatch.setattr(
        admin_automation, "PERSONAL_DATA", dict.fromkeys(declared, False)
    )

    # Every command session's keys and CSRF secret, as each request gets them.
    keys = []
    prepare = admin_automation.StewardshipAdapter.prepare

    def recording(self, invocation, request):
        """Keep the request's session keys and CSRF secret for the search."""
        prepare(self, invocation, request)
        keys.extend(
            [
                request.session.session_key,
                admin_session_store.stored_key(request.session),
                request.META.get("CSRF_COOKIE"),
            ]
        )

    monkeypatch.setattr(admin_automation.StewardshipAdapter, "prepare", recording)

    # The secret a post sends, put in the request as --secret will put it,
    # never through an argument.
    pending = {}
    submission = cli.submission

    def with_secret(form, assignments, **options):
        """The form's data, with the pending secret field added."""
        data = submission(form, assignments, **options)
        return {**data, **{name: [value] for name, value in pending.items()}}

    monkeypatch.setattr(cli, "submission", with_secret)

    documents = {}
    codes = {}
    failures = []

    def read(name, args):
        """``get`` one page; keep its document; returns it."""
        argv = ["get", name, *(f"{key}={value}" for key, value in args)]
        code, document, _ = run(*argv, secret=secret)
        documents[(name, args)] = document
        codes[(name, args)] = code
        error = (document.get("error") or {}).get("code")
        unexpected = {"internal", "outcome_unknown", "unavailable"}
        if error in unexpected or code not in {0, 1}:
            failures.append((name, args, code, error))
        return document

    def crawl(queue):
        """Read each queued page, then every admin page its document links to."""
        while queue:
            name, args = queue.pop(0)
            if (name, args) in documents:
                continue
            for link in _links(read(name, args)):
                route = routes.get(link.get("page"))
                if route and not route.excluded and route.kind in {"page", "status"}:
                    linked = tuple(sorted((link.get("args") or {}).items()))
                    queue.append((route.name, linked))

    # Each argument-free page and status read, and what they link to.
    crawl(
        [
            (route.name, ())
            for route in routes.values()
            if not route.excluded
            and route.kind in {"page", "status"}
            and not route.args
        ]
    )
    # A status read is polled, not linked: it takes the arguments of a
    # reached page with the same argument names (a task's page and its
    # status read, an integration's page and its status).
    reached = {name for name, _ in documents}
    by_names = {frozenset(key for key, _ in args): args for _, args in documents}
    crawl(
        [
            (route.name, by_names[frozenset(route.args)])
            for route in routes.values()
            if route.kind == "status"
            and route.args
            and route.name not in reached
            and frozenset(route.args) in by_names
        ]
    )

    # The stored credentials setup installed and the provider's secret;
    # each pasted key joins them as it is posted.
    seeded = [OAUTH_SECRET, *(value.decode() for value in MATERIAL.values())]
    # Each form that holds a secret, posted with the seeded key and another
    # field invalid, so the page drawn again is checked too.
    found = set()
    for (name, args), document in list(documents.items()):
        for form in _forms(document):
            if form.get("method") != "post":
                continue
            fields = {field["name"]: field for field in form.get("fields", ())}
            holding = [
                field
                for field in fields
                # A password input, or a field the adapter declares for
                # --secret (secret_fields), which a write-only textarea is.
                if fields[field].get("secret")
            ]
            if not holding:
                continue
            found.add((name, args))
            for value, invalid in SECRET_POSTS.get((name, args), ()):
                seeded.append(value)
                pending.clear()
                pending.update(dict.fromkeys(holding, value))
                code, posted, _ = run(
                    "post",
                    name,
                    *(f"--arg={key}={item}" for key, item in args),
                    "--form",
                    form["id"],
                    *(f"{key}={item}" for key, item in invalid.items()),
                    secret=secret,
                )
                pending.clear()
                # Refused as invalid: nothing was saved, and the page with
                # its field errors was drawn again.
                result = (posted.get("outcome") or {}).get("result")
                assert (code, result) == (1, "invalid"), (name, args, posted)
                documents[(name, args, "posted", value)] = posted
    assert found == set(SECRET_POSTS), "every secret form has its posts"

    # Each reached page again as its masked HTML and its text, after the
    # posts, so those outputs are searched too (AUTO-R-005, AUTO-R-019).
    mark = len(run.outputs)
    for name, args in [key for key in documents if len(key) == 2]:
        if routes[name].kind == "page":
            for mode in ("--html", "--text"):
                code, _, err = run.raw(
                    "get", name, *(f"{k}={v}" for k, v in args), mode, secret=secret
                )
                # Each renders as its JSON read did, so a render that fails
                # (and prints its error document instead) cannot quietly
                # narrow the search.
                assert code == codes[(name, args)], (name, args, mode, err)
    rendered = run.outputs[mark:]

    # The search: every output and every log record.
    logs = [record.getMessage() + repr(vars(record)) for record in caplog.records]
    outputs = run.outputs + logs
    # Every seeded value carries SEED, so a part of one (cut short, its
    # line breaks changed or escaped another way) is found too.
    secrets = written([*seeded, secret, *keys]) | {SEED}
    leaked = [
        (index, value[:12])
        for index, text in enumerate(outputs)
        for value in secrets
        if value in text
    ]
    assert leaked == [], "a seeded secret reached an output or a log"
    assert not any("csrfmiddlewaretoken" in text for text in run.outputs[:mark] + logs)
    # The masked HTML keeps each token's element, with the mask as its value.
    tokens = [
        tag
        for text in rendered
        for tag in re.findall(r"<input[^>]*csrfmiddlewaretoken[^>]*>", text)
    ]
    assert tokens and all('value="[redacted]"' in tag for tag in tokens)
    assert not [key for key, item in documents.items() if csrf_fields(item)]

    # Family data appears only in the documents of personal-data routes.
    facts = family_facts(scheduled.ring)
    shown = [
        (key, fact)
        for key, document in documents.items()
        if declared.get(key[0]) is False
        for fact in facts
        if mentions(json.dumps(document, ensure_ascii=False), fact)
    ]
    assert shown == []

    # The positive control: that check can fail. The Family directory, read
    # with the refusal lifted, shows every fact searched for, so it would
    # fail were the directory declared free of personal data ...
    directory = json.dumps(documents[("family_directory", ())], ensure_ascii=False)
    assert [fact for fact in facts if not mentions(directory, fact)] == []
    # The campaign has not started, so the directory says so and offers no
    # Open form (#3142). From the start on its buttons target the hand-off,
    # which is excluded as answering with a one-use secret (AUTO-R-019).
    assert "Not available until the campaign starts on " in directory
    assert "family_open_form" not in targets(documents[("family_directory", ())])
    starts = scheduled.campaign.active_configuration.starts_at
    with campaign_clock(starts):
        code, started, _ = run("get", "family_directory", secret=secret)
    assert code == 0
    assert "family_open_form" in targets(started) and routes["family_open_form"].secret
    # ... and under the real declarations it is refused before anything is
    # sent, with none of them in its output.
    monkeypatch.setattr(admin_automation, "PERSONAL_DATA", declared)
    code, refused, _ = run("get", "family_directory", secret=secret)
    assert (code, refused["error"]["code"]) == (2, "personal_data")
    assert [fact for fact in facts if mentions(run.outputs[-1], fact)] == []
    # With --out it is read: every fact goes in the payload, the host
    # wrapper's owner-only file, and none in the summary on standard error,
    # which names the page and the payload it checks, or in that read's
    # own log records.
    logged = len(caplog.records)
    code, payload, err = run.raw("get", "family_directory", "--out", "-", secret=secret)
    assert code == 0, err
    assert [fact for fact in facts if not mentions(payload.decode(), fact)] == []
    summary = json.loads(err.splitlines()[-1])
    assert summary["ok"] and summary["page"] == {"name": "family_directory"}
    assert summary["file"]["size"] == len(payload)
    assert [fact for fact in facts if mentions(err, fact)] == []
    assert len(caplog.records) > logged
    # No log record of the whole run names a Family fact, the reads that
    # printed them included (AUTO-R-013, AUTO-R-020).
    records = [record.getMessage() + repr(vars(record)) for record in caplog.records]
    assert [fact for text in records for fact in facts if mentions(text, fact)] == []

    # Nothing failed unexpectedly, and the data reaches every page and
    # status read of the set, but those listed as unreached.
    assert failures == []
    reached = {key[0] for key in documents}
    wanted = {
        route.name
        for route in routes.values()
        if not route.excluded and route.kind in {"page", "status"}
    }
    missing = sorted(wanted - reached - UNREACHED)
    assert not missing, f"reach these or list them in UNREACHED: {missing}"
    stale = sorted(UNREACHED & reached)
    assert not stale, f"reached now; remove from UNREACHED: {stale}"
