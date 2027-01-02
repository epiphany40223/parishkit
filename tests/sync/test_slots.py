"""Credential kinds, module credentials and slots (#2213, the API #2216 uses).

``modules`` stands in for the module framework (#2216) with a small
registry and storage of the same shapes: ``registry.get(name)`` returns a
manifest whose ``credentials`` maps slot names to ``Slot`` (or raises a
``LookupError``), and ``storage.is_enabled(name)`` says whether a module is
on. The tests with real manifests list ``fake_module.slots``.
"""

import dataclasses
import json
import sys
import types
from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from parishkit.sync import secrets as store
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.secrets import credentials, kinds, slots
from parishkit.sync.secrets.kinds import CheckFailed, InvalidValue
from parishkit.sync.secrets.slots import Slot, SlotUnavailable, UnknownSlot

from .leaks import leaked

pytestmark = pytest.mark.django_db

ACTOR = "admin@example.org"
API_KEY = "ps-api-key-0123456789abcdef"
# Shaped like a key, but random: never a real one.
PRIVATE_KEY = (
    "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANnotArealKeyJustTheShape0123==\n"
    "-----END PRIVATE KEY-----\n"
)
SERVICE_ACCOUNT = {
    "type": "service_account",
    "client_email": "sync@parish-project.iam.gserviceaccount.com",
    "private_key": PRIVATE_KEY,
    "private_key_id": "abc123",
}


class UnknownModule(LookupError):
    """The fake registry's error, like #2216's (a LookupError)."""


@pytest.fixture
def modules(monkeypatch):
    """A fake module framework: two modules; returns their enabled flags."""
    manifests = {
        "parishsoft": types.SimpleNamespace(
            credentials={"api": Slot(("api_key",), "ParishSoft API key")}
        ),
        "google": types.SimpleNamespace(
            credentials={
                "directory": Slot(("google_service_account",), "Google directory"),
                "groups": Slot(("google_service_account",), "Google groups", False),
            }
        ),
        # ``Manifest.credentials``'s default: a module that needs none.
        "plain": types.SimpleNamespace(credentials={}),
    }
    enabled = {"parishsoft": True, "google": True, "plain": True}

    def get(name):
        """Return a manifest or raise like the real registry."""
        try:
            return manifests[name]
        except KeyError:
            raise UnknownModule(name) from None

    package = types.ModuleType("parishkit.sync.modules")
    package.registry = types.SimpleNamespace(get=get, UnknownModule=UnknownModule)
    package.storage = types.SimpleNamespace(is_enabled=lambda name: enabled[name])
    monkeypatch.setitem(sys.modules, "parishkit.sync.modules", package)
    monkeypatch.setitem(
        sys.modules, "parishkit.sync.modules.registry", package.registry
    )
    monkeypatch.setitem(sys.modules, "parishkit.sync.modules.storage", package.storage)
    return enabled


@pytest.fixture(autouse=True)
def no_checks(monkeypatch):
    """Each test starts with no provider checks registered."""
    monkeypatch.setattr(kinds, "CHECKS", {})


def api_key(label="ParishSoft", key=API_KEY, **kwargs):
    """Save an API key credential and return its name."""
    name, errors = credentials.save(
        "api_key", {"key": key}, label=label, actor=ACTOR, **kwargs
    )
    assert errors == {}
    return name


def audit_text() -> str:
    """Every audit record's action, target and details, as one text."""
    return "\n".join(
        f"{r.action} {r.target} {r.details}" for r in AuditRecord.objects.all()
    )


# --- kinds ------------------------------------------------------------------


def test_an_api_key_is_one_token():
    """Blank or spaced keys are refused beside the field; the key is kept."""
    build = kinds.KINDS["api_key"].build
    assert build({"key": f"  {API_KEY}\n"}) == API_KEY
    for bad in ("", "   ", "two words"):
        with pytest.raises(InvalidValue) as raised:
            build({"key": bad})
        assert raised.value.field == "key"


def test_a_slack_token_names_its_prefix():
    """Only bot and user tokens are Slack tokens."""
    build = kinds.KINDS["slack_token"].build
    assert build({"token": "xoxb-1-2-abc"}) == "xoxb-1-2-abc"
    with pytest.raises(InvalidValue, match="xoxb-"):
        build({"token": "not-a-slack-token"})


def test_a_service_account_needs_its_key_and_subject():
    """The JSON key must be a service account's, and the subject an
    address; refusals never repeat the pasted key."""
    kind = kinds.KINDS["google_service_account"]
    good = {"key_json": json.dumps(SERVICE_ACCOUNT), "subject": " Admin@Parish.org "}
    value = kind.build(good)
    assert json.loads(value)["subject"] == "admin@parish.org"
    facts = kind.facts(value)
    assert facts == {
        "Service account": SERVICE_ACCOUNT["client_email"],
        "Acts as": "admin@parish.org",
    }
    assert leaked(PRIVATE_KEY.encode(), str(facts)) == []
    broken = [
        {**SERVICE_ACCOUNT, "type": "user"},
        {**SERVICE_ACCOUNT, "client_email": ""},
        {**SERVICE_ACCOUNT, "private_key": "PRIVATE KEY"},
        {**SERVICE_ACCOUNT, "private_key": PRIVATE_KEY.replace("BEGIN", "START")},
        {k: v for k, v in SERVICE_ACCOUNT.items() if k != "private_key_id"},
    ]
    for key_json in ("", "{not json", *map(json.dumps, broken)):
        with pytest.raises(InvalidValue) as raised:
            kind.build({**good, "key_json": key_json})
        assert raised.value.field == "key_json"
        assert PRIVATE_KEY not in str(raised.value)
    with pytest.raises(InvalidValue) as raised:
        kind.build({**good, "subject": "not an address"})
    assert raised.value.field == "subject"


def test_an_oauth_client_gains_tokens_and_an_expiry():
    """The client first, the tokens after the provider authorizes Sync.
    Its expiry is the refresh token's (an administrator must act), never
    the hourly access token's (the core refreshes that)."""
    kind = kinds.KINDS["oauth"]
    value = kind.build({"client_id": "cid", "client_secret": "csecret"})
    assert kind.expires_at(value) is None and not kind.ready(value)
    assert kind.facts(value) == {"Client ID": "cid", "Authorized": "Not yet"}
    hour = datetime(2026, 12, 1, 8, tzinfo=UTC)
    value = kinds.with_tokens(value, access="at", refresh="rt", expires=hour)
    assert kind.expires_at(value) is None and kind.ready(value)
    assert kind.facts(value)["Authorized"] == "Yes"
    assert "csecret" not in str(kind.facts(value))
    later = datetime(2027, 5, 1, tzinfo=UTC)
    value = kinds.with_tokens(
        value, access="at2", refresh="rt2", expires=hour, refresh_expires=later
    )
    assert kind.expires_at(value) == later


def test_a_new_oauth_secret_keeps_the_tokens_a_new_client_does_not():
    """Replacing only the secret keeps the authorization; another client
    must be authorized again."""
    kind = kinds.KINDS["oauth"]
    old = kinds.with_tokens(
        kind.build({"client_id": "cid", "client_secret": "s1"}),
        access="at",
        refresh="rt",
        expires=datetime(2026, 12, 1, tzinfo=UTC),
    )
    same = kind.carry(old, kind.build({"client_id": "cid", "client_secret": "s2"}))
    assert json.loads(same)["refresh_token"] == "rt"
    assert json.loads(same)["client_secret"] == "s2"
    other = kind.carry(old, kind.build({"client_id": "new", "client_secret": "s2"}))
    assert not kind.ready(other)


def test_a_check_that_breaks_is_a_refusal_that_hides_the_value(caplog):
    """A network error or bug in a provider check (whose message may hold
    the value) becomes a plain refusal; only the kind and error type are
    logged, and nothing is chained."""

    def broken(value):
        """Fail the way an HTTP client might, with the value in the error."""
        raise RuntimeError(f"GET https://api.example/?key={value} timed out")

    kinds.register_check("api_key", broken)
    with pytest.raises(CheckFailed) as raised:
        kinds.run_check("api_key", API_KEY)
    assert "try again" in str(raised.value).lower()
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert "RuntimeError" in caplog.text
    assert leaked(API_KEY.encode(), caplog.text, str(raised.value)) == []
    name, errors = credentials.save("api_key", {"key": API_KEY}, label="x", actor=ACTOR)
    assert name is None and "check" in errors


def test_one_check_per_known_kind():
    """A check is registered once, for a kind that exists."""

    def check(value):
        """Accept everything."""

    kinds.register_check("api_key", check)
    kinds.register_check("api_key", check)  # the same one again is harmless
    with pytest.raises(ValueError):
        kinds.register_check("api_key", lambda value: None)
    with pytest.raises(ValueError):
        kinds.register_check("no_such_kind", check)
    assert kinds.run_check("api_key", API_KEY) is True
    assert kinds.run_check("slack_token", "xoxb-1") is False


# --- saving a credential ----------------------------------------------------


def test_with_no_check_it_saves_and_reads_not_checked():
    """A kind with no provider check saves without one: "Not checked"."""
    name = api_key()
    assert store.get(name) == API_KEY
    (summary,) = credentials.summaries()
    assert (summary.name, summary.label, summary.kind) == (
        name,
        "ParishSoft",
        "api_key",
    )
    assert summary.checked is False


def test_a_passing_check_marks_it_checked():
    """The check sees the value, and passing it marks the credential."""
    seen = []
    kinds.register_check("api_key", seen.append)
    name = api_key()
    assert seen == [API_KEY]
    assert credentials.summaries()[0].checked is True
    assert store.get(name) == API_KEY


def test_a_failed_check_keeps_the_old_value():
    """The provider refuses a replacement: nothing changes, and the reason
    is shown under ``check``."""
    name = api_key()

    def refuse(value):
        """Refuse like a provider would."""
        raise CheckFailed("ParishSoft did not accept this API key.")

    kinds.register_check("api_key", refuse)
    saved, errors = credentials.save(
        "api_key", {"key": "a-new-key"}, label="ParishSoft", actor=ACTOR, name=name
    )
    assert saved is None
    assert errors == {"check": "ParishSoft did not accept this API key."}
    assert store.get(name) == API_KEY
    created, errors = credentials.save(
        "api_key", {"key": "another-key"}, label="Other", actor=ACTOR
    )
    assert created is None and "check" in errors
    assert len(credentials.summaries()) == 1


def test_a_form_with_problems_saves_nothing(settings):
    """A missing label, a bad field or no keyring: errors by field."""
    _, errors = credentials.save("api_key", {"key": ""}, label=" ", actor=ACTOR)
    assert set(errors) == {"label", "key"}
    settings.SYNC_KEYRING_DIR = None
    _, errors = credentials.save("api_key", {"key": API_KEY}, label="x", actor=ACTOR)
    assert "parishkit-sync create-key" in errors["keyring"]
    assert credentials.summaries() == []


def test_a_credential_deleted_meanwhile_is_not_recreated():
    """If the credential goes while a replacement is being checked, the
    save says so instead of bringing it back."""
    from django.db import connection

    name = api_key()

    def delete_it(value):
        """Another administrator deletes it during the provider check."""
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM sync_secrets_credential")

    kinds.register_check("api_key", delete_it)
    saved, errors = credentials.save(
        "api_key", {"key": "new-key"}, label="x", actor=ACTOR, name=name
    )
    assert saved is None and "deleted" in errors["credential"]
    assert credentials.summaries() == []
    assert not AuditRecord.objects.filter(action="credential.replaced").exists()
    # Deleted before the save even started: the same answer.
    saved, errors = credentials.save(
        "api_key", {"key": "new-key"}, label="x", actor=ACTOR, name=name
    )
    assert saved is None and "deleted" in errors["credential"]


def test_a_replacement_keeps_its_kind():
    """Replacing writes over the same credential, never another kind's."""
    name = api_key()
    with pytest.raises(ValueError):
        credentials.save(
            "slack_token", {"token": "xoxb-1"}, label="x", actor=ACTOR, name=name
        )
    replaced, errors = credentials.save(
        "api_key", {"key": "key-two"}, label="Renamed", actor=ACTOR, name=name
    )
    assert (replaced, errors) == (name, {})
    assert store.get(name) == "key-two"
    assert credentials.summaries()[0].label == "Renamed"


def test_saves_are_audited_without_values():
    """Created and replaced, with the kind and label; no form of the value."""
    name = api_key()
    api_key(key="replacement-key-value", name=name)
    actions = list(AuditRecord.objects.order_by("pk").values_list("action", flat=True))
    assert actions == ["credential.created", "credential.replaced"]
    text = audit_text()
    assert leaked(API_KEY.encode(), text) == []
    assert leaked(b"replacement-key-value", text) == []


# --- slots -------------------------------------------------------------------


def test_a_slot_names_real_kinds():
    """A slot no credential could fill is refused when the manifest loads."""
    with pytest.raises(ValueError):
        Slot((), "Nothing")
    with pytest.raises(ValueError):
        Slot(("password",), "Unknown kind")


def test_unknown_modules_and_slots_are_lookup_errors(modules):
    """The registry's error for a module; UnknownSlot for a slot, including
    every slot of a manifest that declares none."""
    with pytest.raises(LookupError):
        slots.status("nope", "api")
    with pytest.raises(UnknownSlot):
        slots.status("parishsoft", "nope")
    with pytest.raises(UnknownSlot):
        slots.status("plain", "api")


def test_status_follows_the_binding(modules):
    """Not set, then valid with the credential's label and "Not checked"."""
    assert slots.status("parishsoft", "api") == slots.SlotStatus("not_set")
    name = api_key()
    slots.bind("parishsoft", "api", name, actor=ACTOR)
    status = slots.status("parishsoft", "api")
    assert (status.state, status.credential, status.checked) == (
        "valid",
        "ParishSoft",
        False,
    )


def test_expiring_refresh_failed_and_unreadable(modules, sync_keyring):
    """The states a module page warns about (the fixture installs the fake
    framework)."""
    store.put(
        "oauth.test",
        json.dumps({"client_id": "c", "client_secret": "s"}),
        kind="google_service_account",
        label="Soon",
        expires_at=timezone.now() + timedelta(days=2),
    )
    slots.bind("google", "directory", "oauth.test", actor=ACTOR)
    assert slots.status("google", "directory").state == "expiring"
    store.put(
        "oauth.test",
        "{}",
        kind="google_service_account",
        label="Soon",
        expires_at=timezone.now() + timedelta(days=30),
        refresh_failed_at=timezone.now(),
    )
    assert slots.status("google", "directory").state == "refresh_failed"
    store.put(
        "oauth.test",
        "{}",
        kind="google_service_account",
        label="Soon",
        expires_at=timezone.now() - timedelta(minutes=1),
        refresh_failed_at=None,
    )
    # A passed expiry means it no longer works: as bad as a failed refresh.
    assert slots.status("google", "directory").state == "refresh_failed"
    (old,) = sync_keyring.iterdir()
    old.unlink()
    from parishkit.sync.secrets import keyring

    keyring.create(sync_keyring)
    status = slots.status("google", "directory")
    assert status.state == "unreadable" and status.credential == "Soon"


def test_the_binding_url_opens_the_credentials_page(modules):
    """Module and slot ride in the query, quoted."""
    assert slots.binding_url("google", "directory") == (
        "/credentials/?module=google&slot=directory"
    )
    assert slots.binding_url("a b", "c&d") == "/credentials/?module=a+b&slot=c%26d"


def test_choices_fit_the_slot(modules):
    """Only credentials of the slot's kinds are offered."""
    name = api_key()
    credentials.save("slack_token", {"token": "xoxb-1"}, label="Slack", actor=ACTOR)
    assert [c.name for c in slots.choices("parishsoft", "api")] == [name]
    assert slots.choices("google", "directory") == []


def test_bind_refuses_a_credential_that_does_not_fit(modules):
    """The wrong kind, or no such credential: nothing is bound."""
    slack, _ = credentials.save(
        "slack_token", {"token": "xoxb-1"}, label="Slack", actor=ACTOR
    )
    with pytest.raises(ValueError):
        slots.bind("parishsoft", "api", slack, actor=ACTOR)
    with pytest.raises(ValueError):
        slots.bind("parishsoft", "api", "api-key.missing", actor=ACTOR)
    assert slots.status("parishsoft", "api").state == "not_set"


def test_one_credential_fills_several_slots(modules):
    """One Google service account for two slots; rebinding replaces."""
    value = {"key_json": json.dumps(SERVICE_ACCOUNT), "subject": "admin@parish.org"}
    name, _ = credentials.save(
        "google_service_account", value, label="Workspace", actor=ACTOR
    )
    slots.bind("google", "directory", name, actor=ACTOR)
    slots.bind("google", "groups", name, actor=ACTOR)
    assert slots.status("google", "groups").credential == "Workspace"
    other, _ = credentials.save(
        "google_service_account", value, label="Second", actor=ACTOR
    )
    slots.bind("google", "groups", other, actor=ACTOR)
    assert slots.status("google", "groups").credential == "Second"
    assert slots.status("google", "directory").credential == "Workspace"


def test_bind_and_unbind_are_audited_without_values(modules):
    """Names only; unbinding keeps the credential stored."""
    name = api_key()
    slots.bind("parishsoft", "api", name, actor=ACTOR)
    slots.unbind("parishsoft", "api", actor=ACTOR)
    slots.unbind("parishsoft", "api", actor=ACTOR)  # nothing bound: no record
    actions = list(AuditRecord.objects.order_by("pk").values_list("action", "target"))
    assert actions[1:] == [
        ("credential.bound", "parishsoft.api"),
        ("credential.unbound", "parishsoft.api"),
    ]
    assert leaked(API_KEY.encode(), audit_text()) == []
    assert slots.status("parishsoft", "api").state == "not_set"
    assert store.get(name) == API_KEY


def test_value_for_gives_jobs_the_value_or_refuses(modules, settings):
    """Bound and enabled: the value. Otherwise SlotUnavailable, naming the
    module and slot and never a value."""
    with pytest.raises(SlotUnavailable):
        slots.value_for("parishsoft", "api")
    name = api_key()
    slots.bind("parishsoft", "api", name, actor=ACTOR)
    assert slots.value_for("parishsoft", "api") == API_KEY
    modules["parishsoft"] = False
    with pytest.raises(SlotUnavailable) as raised:
        slots.value_for("parishsoft", "api")
    assert "parishsoft" in str(raised.value) and API_KEY not in str(raised.value)
    modules["parishsoft"] = True
    settings.SYNC_KEYRING_DIR = None
    with pytest.raises(SlotUnavailable) as raised:
        slots.value_for("parishsoft", "api")
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_an_oauth_slot_is_usable_only_once_authorized(modules):
    """Not authorized until the provider gives tokens; an hourly access
    token never makes it "expiring"; the refresh token's expiry does."""
    modules_manifest = sys.modules["parishkit.sync.modules"].registry
    modules_manifest.get("parishsoft").credentials["cc"] = Slot(("oauth",), "CC")
    name, _ = credentials.save(
        "oauth", {"client_id": "cid", "client_secret": "cs"}, label="CC", actor=ACTOR
    )
    slots.bind("parishsoft", "cc", name, actor=ACTOR)
    assert slots.status("parishsoft", "cc").state == "not_authorized"
    with pytest.raises(SlotUnavailable):
        slots.value_for("parishsoft", "cc")
    value = kinds.with_tokens(
        store.get(name),
        access="at",
        refresh="rt",
        expires=timezone.now() + timedelta(hours=1),
    )
    store.put(name, value, kind="oauth", label="CC", expires_at=None)
    assert slots.status("parishsoft", "cc").state == "valid"
    assert json.loads(slots.value_for("parishsoft", "cc"))["access_token"] == "at"
    soon = timezone.now() + timedelta(days=3)
    value = kinds.with_tokens(
        value, access="at", refresh="rt", expires=soon, refresh_expires=soon
    )
    store.put(name, value, kind="oauth", label="CC", expires_at=soon)
    assert slots.status("parishsoft", "cc").state == "expiring"


def test_a_binding_the_slot_no_longer_accepts_is_not_used(modules):
    """After a manifest change to the slot's kinds, the old binding reads
    as not set and jobs get nothing of the wrong shape."""
    name = api_key()
    slots.bind("parishsoft", "api", name, actor=ACTOR)
    registry = sys.modules["parishkit.sync.modules"].registry
    registry.get("parishsoft").credentials["api"] = Slot(("slack_token",), "Now Slack")
    # Not set, but saying which kind it is still bound to (task 5.0).
    assert slots.status("parishsoft", "api") == slots.SlotStatus(
        "not_set", stale_kind="api_key"
    )
    with pytest.raises(SlotUnavailable):
        slots.value_for("parishsoft", "api")


# --- the core's own slot ----------------------------------------------------


def test_the_core_owns_the_parishsoft_slot():
    """Declared by the store, not a manifest; the core is always on, so its
    jobs get the value without any module being enabled."""
    assert slots.declared("core", "parishsoft") == Slot(
        ("api_key",), "ParishSoft connection"
    )
    with pytest.raises(UnknownSlot):
        slots.declared("core", "nope")
    with pytest.raises(SlotUnavailable):
        slots.value_for("core", "parishsoft")
    slots.bind("core", "parishsoft", api_key(), actor=ACTOR)
    assert slots.value_for("core", "parishsoft") == API_KEY
    assert slots.status("core", "parishsoft").state == "valid"


def test_no_module_may_take_the_cores_name():
    """The registry refuses a module called "core" (test_modules_registry)."""
    from parishkit.sync.modules.manifest import RESERVED

    assert slots.CORE in RESERVED


def test_a_manifests_slots_come_back_through_declared(settings, fake_module):
    """What a real, registered manifest declares is what the store reads;
    a module that declares no slot has none."""
    from .fake_module.slots import GROUPS, PATHS

    settings.SYNC_MODULES = [*settings.SYNC_MODULES, *PATHS]
    assert GROUPS.credentials
    for name, slot in GROUPS.credentials.items():
        assert slots.declared("groups", name) is slot
    with pytest.raises(UnknownSlot):
        slots.declared("fake-module", "api")


def test_all_slots_lists_the_core_first_then_modules_by_name(settings):
    """The page's iterator: owner, its label, whether it is on, the slot."""
    from .fake_module.slots import PATHS

    settings.SYNC_MODULES = PATHS
    listed = [(o.owner, o.owner_label, o.on, o.name) for o in slots.all_slots()]
    assert listed == [
        ("core", "Sync itself", True, "mail"),
        ("core", "Sync itself", True, "parishsoft"),
        ("contact", "Constant Contact", False, "constant_contact"),
        ("groups", "Google Groups", False, "google.directory"),
        ("groups", "Google Groups", False, "slack"),
    ]
    settings.SYNC_MODULES = []
    assert [o.owner for o in slots.all_slots()] == ["core", "core"]


# --- last used --------------------------------------------------------------


def listed(name):
    """The page's facts about the credential (its times included)."""
    return next(item for item in credentials.listing() if item.name == name)


def last_used(name):
    """The credential's ``last_used_at``."""
    return listed(name).last_used_at


def test_a_jobs_read_records_when_it_was_last_used():
    """value_for sets last_used_at, without moving set_at (no save())."""
    name = api_key()
    slots.bind("core", "parishsoft", name, actor=ACTOR)
    set_at = listed(name).set_at
    assert last_used(name) is None
    slots.value_for("core", "parishsoft")
    assert last_used(name) is not None
    assert listed(name).set_at == set_at


def test_last_used_moves_at_most_once_a_minute(monkeypatch):
    """Within a minute nothing is written; after it, the time moves."""
    name = api_key()
    slots.bind("core", "parishsoft", name, actor=ACTOR)
    start = timezone.now()
    monkeypatch.setattr(slots.timezone, "now", lambda: start)
    slots.value_for("core", "parishsoft")
    assert last_used(name) == start
    monkeypatch.setattr(slots.timezone, "now", lambda: start + timedelta(seconds=59))
    slots.value_for("core", "parishsoft")
    assert last_used(name) == start
    later = start + timedelta(minutes=1, seconds=1)
    monkeypatch.setattr(slots.timezone, "now", lambda: later)
    slots.value_for("core", "parishsoft")
    assert last_used(name) == later


def test_a_failed_last_used_write_never_fails_the_read(monkeypatch, caplog):
    """A database error while recording the use is logged by type only and
    dropped: the job still gets its value, and the caller's transaction
    stays usable."""
    from django.db import OperationalError, transaction
    from django.db.models.query import QuerySet

    name = api_key()
    slots.bind("core", "parishsoft", name, actor=ACTOR)

    def locked(self, **kwargs):
        """Fail as a locked database would."""
        raise OperationalError("database is locked")

    monkeypatch.setattr(QuerySet, "update", locked)
    with transaction.atomic():
        assert slots.value_for("core", "parishsoft") == API_KEY
        assert store.is_set(name)  # the transaction still works
    monkeypatch.undo()
    assert last_used(name) is None
    assert "could not record when a credential was last used (OperationalError)" in (
        caplog.text
    )
    assert API_KEY not in caplog.text and name not in caplog.text


@pytest.mark.django_db(transaction=True)
def test_outside_a_transaction_the_write_waits_only_briefly():
    """Outside a caller's transaction, the write waits at most USE_WAIT_MS
    for SQLite's lock, and the connection's own wait comes back after."""
    from django.db import connection

    def wait():
        """The connection's lock wait now, in ms."""
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA busy_timeout")
            return cursor.fetchone()[0]

    before = wait()
    seen = []
    with slots._short_wait():
        seen.append(wait())
    assert seen == [slots.USE_WAIT_MS] and wait() == before
    name = api_key()
    slots.bind("core", "parishsoft", name, actor=ACTOR)
    assert slots.value_for("core", "parishsoft") == API_KEY
    assert last_used(name) is not None


# --- the connect hook -------------------------------------------------------


def test_a_kind_without_a_connect_flow_has_no_connect_address(monkeypatch):
    """No real kind has one yet (#2221 adds OAuth's); a kind that does gets
    the credential's internal name and gives the address."""
    name = api_key()
    assert all(kind.connect_url is None for kind in kinds.KINDS.values())
    assert credentials.connect_url(name) is None
    assert credentials.connect_url("no-such.credential") is None
    hooked = dataclasses.replace(
        kinds.KINDS["api_key"], connect_url=lambda n: f"/connect/{n}/"
    )
    monkeypatch.setitem(kinds.KINDS, "api_key", hooked)
    assert credentials.connect_url(name) == f"/connect/{name}/"
