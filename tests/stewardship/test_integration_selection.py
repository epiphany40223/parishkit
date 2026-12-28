"""Explicit credential-reference format and closed provider-scope interpretation."""

from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.utils import timezone

from parishkit.config import ConfigError
from parishkit.stewardship.accounts import integration_credentials as credentials
from parishkit.stewardship.accounts import integration_selection as selection
from parishkit.stewardship.accounts.configuration_errors import (
    ConfigurationReadinessUnavailable,
)
from parishkit.stewardship.accounts.integration_selection import authentication_scope
from parishkit.stewardship.accounts.request_patch import (
    CREDENTIAL_REQUEST_SCHEMA,
    build_candidate,
)
from parishkit.stewardship.accounts.secret_requests import initial_staging_reference
from parishkit.stewardship.storage import StaleRecordError

from .configuration_factory import configuration_version


def patch(base, **values):
    """The dedicated format nominates only one already-existing public reference."""
    return [
        {
            "operation": "update",
            "section": "integrations",
            "id": base.document()["sections"]["integrations"][0]["id"],
            "values": values,
        }
    ]


def test_only_explicit_reference_format_can_nominate_a_fingerprint():
    """Ordinary and retained parsers keep their original rejection behavior."""
    base = configuration_version()
    change = patch(base, credential_fingerprint="b" * 64)
    for schema in (
        None,
        "parish-integrations-patch-v1",
        "foundation-policy-patch-v2",
        "campaign-content-patch-v5",
    ):
        with pytest.raises(ConfigError):
            build_candidate(base, change, candidate_id=uuid4(), request_schema=schema)
    candidate = build_candidate(
        base, change, candidate_id=uuid4(), request_schema=CREDENTIAL_REQUEST_SCHEMA
    )
    assert candidate.patch() == change
    assert (
        base.document()["sections"]["integrations"][0]["values"][
            "credential_fingerprint"
        ]
        == "a" * 64
    )


def test_receipt_replay_does_not_select_the_future_emitted_schema(monkeypatch):
    """An existing v6 intent keeps identical canonical output after emission evolves."""
    base = configuration_version()
    change = patch(base, credential_fingerprint="b" * 64)
    identifier = uuid4()
    expected = build_candidate(
        base, change, candidate_id=identifier, request_schema=CREDENTIAL_REQUEST_SCHEMA
    )
    monkeypatch.setattr(
        "parishkit.stewardship.accounts.configuration_schema.schema_for",
        lambda doc: "future-v99",
    )
    assert (
        build_candidate(
            base,
            change,
            candidate_id=identifier,
            request_schema=CREDENTIAL_REQUEST_SCHEMA,
        )
        == expected
    )


@pytest.mark.parametrize(
    "values",
    [
        None,
        {},
        {"credential_fingerprint": None},
        {"credential_fingerprint": "private"},
        {"settings": {"organization_id": "3"}},
        {"credential_fingerprint": "b" * 64, "kind": "slack"},
        {"credential_fingerprint": "b" * 64, "settings": {"token": "private"}},
    ],
)
def test_reference_format_rejects_unrelated_or_private_values(values):
    """The format cannot be a settings-only, identity or raw-secret editor."""
    base = configuration_version()
    change = patch(base, credential_fingerprint="b" * 64)
    change[0]["values"] = values
    with pytest.raises(ConfigError):
        build_candidate(
            base, change, candidate_id=uuid4(), request_schema=CREDENTIAL_REQUEST_SCHEMA
        )


def test_reference_format_carries_the_settings_the_key_was_checked_against():
    """A new key and its organization ID are saved in one request."""
    base = configuration_version()
    change = patch(
        base, credential_fingerprint="b" * 64, settings={"organization_id": "3"}
    )
    candidate = build_candidate(
        base, change, candidate_id=uuid4(), request_schema=CREDENTIAL_REQUEST_SCHEMA
    )
    values = candidate.candidate.document()["sections"]["integrations"][0]["values"]
    assert values["credential_fingerprint"] == "b" * 64
    assert values["settings"] == {"organization_id": "3"}


@pytest.mark.parametrize("kind", ["count", "add", "remove", "section"])
def test_reference_format_has_exactly_one_existing_integration(kind):
    """Adding/removing a service or changing Parish/policy remains a separate owner."""
    base = configuration_version()
    change = patch(base, credential_fingerprint="b" * 64)
    if kind == "count":
        change.append(change[0])
    elif kind == "section":
        change[0]["section"] = "parish"
    else:
        change[0]["operation"] = kind
    with pytest.raises(ConfigError):
        build_candidate(
            base, change, candidate_id=uuid4(), request_schema=CREDENTIAL_REQUEST_SCHEMA
        )


@pytest.mark.parametrize(
    "organization", [None, 123, "0123", "１２３", "-1", "0", "2147483648"]
)
def test_scope_refuses_noncanonical_or_out_of_range_organization(organization):
    """Receipt comparison uses the same normalized tenant contract as provider IO."""
    records = {
        "parishsoft": {"values": {"settings": {"organization_id": organization}}}
    }
    with pytest.raises(ConfigError):
        authentication_scope("parishsoft", records)


def test_workspace_scope_binds_mailbox_sender_and_reply_not_delivery_readiness():
    """The stored recipient is inert scope here; selection does not send a message."""
    records = {
        "google_workspace": {
            "values": {"settings": {"delegated_email": "mail@example.org"}}
        },
        "email": {
            "values": {
                "settings": {
                    "sender": "mail@example.org",
                    "reply_to": "reply@example.org",
                }
            }
        },
    }
    assert authentication_scope(
        "google_workspace", records, recipient="test@example.org"
    ) == {
        "delegated_email": "mail@example.org",
        "sender": "mail@example.org",
        "reply_to": "reply@example.org",
        "recipient": "test@example.org",
    }
    del records["email"]
    with pytest.raises(ConfigError):
        authentication_scope("google_workspace", records, recipient="test@example.org")


def test_slack_scope_is_only_the_closed_channel_binding():
    """URLs and additional context keys cannot extend the provider scope."""
    records = {"slack": {"values": {"settings": {"channel_id": "C123"}}}}
    assert authentication_scope("slack", records) == {"channel_id": "C123"}
    records["slack"]["values"]["settings"]["url"] = "https://example.invalid/"
    with pytest.raises(ConfigError):
        authentication_scope("slack", records)


def test_reference_format_adds_only_slack_with_its_first_key():
    """Slack may be added with its first key; no other integration may be added."""
    base = configuration_version()
    for kind, allowed in (("slack", True), ("parishsoft", False)):
        change = [
            {
                "operation": "add",
                "section": "integrations",
                "id": str(uuid4()),
                "values": {
                    "kind": kind,
                    "settings": {"channel_id": "C123"},
                    "credential_fingerprint": "b" * 64,
                },
            }
        ]
        if allowed:
            build_candidate(
                base,
                change,
                candidate_id=uuid4(),
                request_schema=CREDENTIAL_REQUEST_SCHEMA,
            )
        else:
            with pytest.raises(ConfigError):
                build_candidate(
                    base,
                    change,
                    candidate_id=uuid4(),
                    request_schema=CREDENTIAL_REQUEST_SCHEMA,
                )
    # Ordinary patches still cannot add an integration with a key.
    with pytest.raises(ConfigError):
        build_candidate(base, change, candidate_id=uuid4())


def test_finish_switching_is_a_privileged_confirm(monkeypatch):
    """Finish switching's Apply is an integration change, privileged like the
    page's other confirm."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import integration_selection_views as views

    seen = {}
    monkeypatch.setattr(views, "form_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(views, "_preview_schema", lambda *args: "schema")
    monkeypatch.setattr(views, "confirm", lambda *args, **kwargs: seen.update(kwargs))
    request = SimpleNamespace(FILES={}, POST={"request_id": str(uuid4())})
    views.confirm_finish(request, object(), object(), "slack")
    assert seen["privileged"] is True


KEY = "a" * 64
OLDER = "b" * 64
# One integration's scope settings before and after the save, by kind.
SETTINGS = {
    "parishsoft": ({"organization_id": "12345"}, {"organization_id": "12345"}),
    "google_workspace": (
        {"delegated_email": "old@example.org"},
        {"delegated_email": "new@example.org"},
    ),
    "slack": ({"channel_id": "C0123ABC"}, {"channel_id": "C0456DEF"}),
}


# When the key changes of these tests expire.
DEADLINE = timezone.now()


class Rows(list):
    """The few query methods the receipt check uses, over plain rows."""

    @property
    def objects(self):
        """A model's manager."""
        return self

    def filter(self, **wanted):
        """Exact and ``__in`` lookups."""
        return Rows(
            row
            for row in self
            if all(
                getattr(row, name[:-4]) in value
                if name.endswith("__in")
                else getattr(row, name) == value
                for name, value in wanted.items()
            )
        )

    def order_by(self, *names):
        """Newest first; the rows are listed oldest first."""
        return Rows(reversed(self))

    def exists(self):
        """Whether any row matched."""
        return bool(self)

    def first(self):
        """The first row, or None."""
        return self[0] if self else None

    def get(self, **wanted):
        """The one matching row."""
        (row,) = self.filter(**wanted)
        return row

    def values_list(self, *names, flat=False):
        """Rows as tuples, or as one bare value."""
        return [
            getattr(row, names[0])
            if flat
            else tuple(getattr(row, name) for name in names)
            for row in self
        ]


class Install:
    """A configured deployment and the save of one integration's key.

    ``save`` records a key change and returns its selection request;
    ``check`` runs the installer's receipt check on that request.
    """

    def __init__(self, monkeypatch, target, *, add=False):
        """Every integration is applied with ``KEY``, except one being added."""
        self.target, self.actor = target, uuid4()
        self.ids = {kind: str(uuid4()) for kind in (*SETTINGS, "email")}
        self.before = self.document(0)
        if add:
            self.before["sections"]["integrations"] = [
                row
                for row in self.before["sections"]["integrations"]
                if row["values"]["kind"] != target
            ]
        self.changes, self.acknowledgements, self.contexts = Rows(), Rows(), Rows()
        for name, rows in {
            "AppliedConfigurationVersion": Rows(
                [SimpleNamespace(digest="base", canonical_document=self.before)]
            ),
            "SecretReplacementRequest": self.changes,
            "CredentialConsumerAcknowledgement": self.acknowledgements,
            "ProviderValidationContext": self.contexts,
        }.items():
            monkeypatch.setattr(selection, name, rows)
        self.now = DEADLINE - timedelta(minutes=59)
        monkeypatch.setattr(selection, "_now", lambda: self.now)

    def document(self, side, fingerprint=KEY):
        """The configuration with the target's old (0) or new (1) settings."""
        email = {"sender": "from@example.org", "reply_to": "reply@example.org"}
        values = {
            kind: {
                "kind": kind,
                "settings": pair[side if kind == self.target else 0],
                "credential_fingerprint": fingerprint if kind == self.target else KEY,
            }
            for kind, pair in SETTINGS.items()
        } | {
            "email": {
                "kind": "email",
                "settings": email,
                "credential_fingerprint": None,
            }
        }
        return {
            "predecessor_digest": "base",
            "sections": {
                "integrations": [
                    {"id": self.ids[kind], "values": row}
                    for kind, row in values.items()
                ]
            },
        }

    def save(self, state, *, expected=KEY, fingerprint=KEY, side=1, reason=""):
        """Record one key change in ``state``; return its selection request."""
        records = selection.integration_records(self.document(side, fingerprint))
        applied = state == "applied"
        change = SimpleNamespace(
            pk=uuid4(),
            target=self.target,
            requested_by_id=self.actor,
            state=state,
            cleanup_reason=reason,
            staging_reference=uuid4(),
            expires_at=DEADLINE,
            expected_fingerprint=expected,
            resulting_fingerprint=fingerprint if applied else None,
            required_consumers=[
                role.value
                for role, names in selection.ALLOWED_SECRETS.items()
                if self.target in names
            ],
        )
        self.changes.append(change)
        self.contexts.append(
            SimpleNamespace(
                request=change,
                target=self.target,
                settings=authentication_scope(
                    self.target, records, recipient="test@example.org"
                ),
            )
        )
        if applied:
            self.acknowledgements.extend(
                SimpleNamespace(request=change, consumer=name, fingerprint=fingerprint)
                for name in change.required_consumers
            )
        return self.request(
            {"credential_fingerprint": fingerprint},
            key=selection.selection_key(change.pk),
        )

    def request(self, values, *, key=None):
        """A configuration request that changes the target to ``values``."""
        return SimpleNamespace(
            actor_id=self.actor,
            request_key=key or uuid4(),
            patch=[
                {
                    "operation": "update",
                    "section": "integrations",
                    "id": self.ids[self.target],
                    "values": values,
                }
            ],
        )

    def check(self, request, *, fingerprint=KEY, side=1):
        """The check both of the configuration installer's callers make."""
        document = self.document(side, fingerprint)
        selection.validate_installation(document, request=request)


@pytest.mark.parametrize("target", sorted(SETTINGS))
def test_a_key_pasted_again_waits_for_its_own_check(monkeypatch, target):
    """The same key with new settings is held, then applied or refused (#3794)."""
    install = Install(monkeypatch, target)
    # The receipt of the key in use, from the save that first replaced it.
    install.save("applied", expected=OLDER, side=0)
    for state in selection.SECRET_PENDING:
        request = install.save(state)
        with pytest.raises(ConfigurationReadinessUnavailable):
            install.check(request)
        install.changes.pop()
    for state in ("failed", "expired", "cancelled"):
        with pytest.raises(ConfigError) as refused:
            install.check(install.save(state))
        # Refused for good: a wait would leave the request queued for ever.
        assert not isinstance(refused.value, ConfigurationReadinessUnavailable)
    install.check(install.save("applied"))


@pytest.mark.parametrize("fingerprint", [KEY, "c" * 64])
@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("staged", ""),
        ("testing", ""),
        ("installing", ""),
        ("awaiting_ack", ""),
        ("cleanup_pending", "expired"),
        ("cleanup_pending", "failed"),
        ("cleanup_pending", "cancelled"),
    ],
)
def test_a_stopped_installer_is_waited_for_only_for_a_time(
    monkeypatch, state, reason, fingerprint
):
    """Its request is then refused for good, so the queue moves on (#3795)."""
    install = Install(monkeypatch, "google_workspace")
    install.save("applied", expected=OLDER, side=0)
    request = install.save(state, reason=reason, fingerprint=fingerprint)
    # A running installer ends the change by itself just after its deadline.
    install.now = DEADLINE + selection.INSTALLER_GRACE - timedelta(seconds=1)
    with pytest.raises(ConfigurationReadinessUnavailable):
        install.check(request, fingerprint=fingerprint)
    install.now += timedelta(seconds=1)
    with pytest.raises(selection.StaleCredentialReceipt):
        install.check(request, fingerprint=fingerprint)


def test_an_earlier_save_applies_once_a_later_key_is_given_up_on(monkeypatch):
    """A save whose own key was accepted does not wait for the next one's."""
    install = Install(monkeypatch, "slack")
    first = install.save("applied")
    install.save("testing")
    install.now = DEADLINE + selection.INSTALLER_GRACE
    install.check(first)


@pytest.mark.parametrize("case", ["decided", "setup"])
def test_a_key_that_still_ends_as_applied_is_always_waited_for(monkeypatch, case):
    """Refusing it would leave its key installed but never selected (#3795)."""
    install = Install(monkeypatch, "slack")
    if case == "decided":
        request = install.save("cleanup_pending", reason="applied")
    else:
        request = install.save("awaiting_ack")
        change = install.changes[-1]
        change.staging_reference = initial_staging_reference(change.pk)
    install.now = DEADLINE + timedelta(days=30)
    with pytest.raises(ConfigurationReadinessUnavailable):
        install.check(request)


def test_only_the_configuration_installer_gives_up(monkeypatch):
    """Go-live still waits: the abandoned key's file may be in place (#3795)."""
    install = Install(monkeypatch, "slack")
    install.save("applied", side=0)
    install.save("awaiting_ack")
    install.now = DEADLINE + timedelta(days=30)
    records = selection.integration_records(install.before)
    with pytest.raises(ConfigurationReadinessUnavailable):
        selection.current_receipt("slack", KEY, records)


def pending_change(target, state, tested, *, now, late=True):
    """A key change in ``state``, given up on at ``now`` if ``late``."""
    past = selection.INSTALLER_GRACE if late else -selection.INSTALLER_GRACE
    return SimpleNamespace(
        pk=uuid4(),
        target=target,
        staging_reference=uuid4(),
        state=state,
        cleanup_reason="",
        resulting_fingerprint=tested,
        created_at=now - timedelta(hours=1),
        updated_at=now - timedelta(hours=1),
        expires_at=now - past,
    )


@pytest.mark.parametrize(
    ("late", "state", "tested", "stops"),
    [
        (False, "awaiting_ack", "c" * 64, False),
        (True, "testing", None, False),
        # The new key's file may be in place, so its integration has stopped.
        (True, "awaiting_ack", "c" * 64, True),
        # The same key pasted again stops nothing.
        (True, "awaiting_ack", KEY, False),
    ],
)
@pytest.mark.parametrize("target", sorted(SETTINGS))
def test_the_page_says_when_a_key_change_was_given_up_on(
    monkeypatch, target, late, state, tested, stops
):
    """The page, the banner, Home and the list agree on what waits (#3795)."""
    now = timezone.now()
    rows = Rows([pending_change(target, state, tested, now=now, late=late)])
    rows.distinct = lambda *names: rows
    monkeypatch.setattr(rows, "order_by", lambda *names: rows, raising=False)
    monkeypatch.setattr(rows, "filter", lambda **wanted: rows, raising=False)
    monkeypatch.setattr(credentials, "SecretReplacementRequest", rows)
    monkeypatch.setattr(credentials, "_now", lambda: now)
    record = {
        "id": str(uuid4()),
        "values": {"kind": target, "credential_fingerprint": KEY, "settings": {}},
    }
    line = credentials.summary(target, record)
    words = str(line.message)
    assert line.kind == ("abandoned" if late else "pending")
    assert ("it is not undone yet" in words) == late
    assert (str(credentials.STOPPED[target]) in words) == stops
    # A mailbox or channel is saved with these keys.
    saved = late and target != "parishsoft"
    assert ("Nothing saved with the key was applied." in words) == saved
    assert credentials.changes_in_progress() == ([] if late else [target])
    document = {"sections": {"integrations": [record]}}
    configuration = SimpleNamespace(
        active_configuration=SimpleNamespace(canonical_document=document)
    )
    unfinished = credentials.unfinished_switches(configuration)
    assert unfinished == ({target: "abandoned"} if stops else {})
    # It stays until the installer has run, so it cannot be dismissed.
    assert "abandoned" not in credentials.DISMISSIBLE


@pytest.mark.parametrize("target", sorted(SETTINGS))
def test_an_undone_google_key_change_names_the_servers_clock(monkeypatch, target):
    """Google gives no verdict on a key while the clock is wrong (#4066), so
    the change runs out of time; no other key has that cause."""
    now = timezone.now()
    row = pending_change(target, "expired", None, now=now, late=True)
    row.updated_at = now
    rows = Rows([row])
    monkeypatch.setattr(rows, "order_by", lambda *names: rows, raising=False)
    monkeypatch.setattr(rows, "filter", lambda **wanted: rows, raising=False)
    monkeypatch.setattr(credentials, "SecretReplacementRequest", rows)
    monkeypatch.setattr(credentials, "_dismissed", lambda row: False)
    record = {
        "id": str(uuid4()),
        "values": {"kind": target, "credential_fingerprint": KEY, "settings": {}},
    }
    line = credentials.summary(target, record)
    words = str(line.message)
    assert line.kind == "failed" and "so it was undone" in words
    assert ("date and time" in words) == (target == "google_workspace")


@pytest.mark.parametrize(
    ("late", "installed", "logged"),
    [(True, True, 1), (True, False, 0), (False, True, 0)],
)
def test_mail_held_by_a_key_change_given_up_on_is_logged(
    monkeypatch, late, installed, logged
):
    """As an unfinished switch is: at most hourly, and mail still waits (#3795)."""
    now, new = timezone.now(), "c" * 64
    change = pending_change("google_workspace", "awaiting_ack", new, now=now, late=late)
    alerts = []
    monkeypatch.setattr(selection, "SecretReplacementRequest", Rows([change]))
    monkeypatch.setattr(selection, "_now", lambda: now)
    monkeypatch.setattr(selection, "_alerted", {})
    monkeypatch.setattr(selection, "emit", lambda *a, **k: alerts.append(k))
    for _ in range(2):
        assert selection.switching("google_workspace", new if installed else KEY)
    assert len(alerts) == logged


@pytest.mark.parametrize("target", sorted(SETTINGS))
def test_an_earlier_receipt_does_not_admit_a_refused_check(monkeypatch, target):
    """The same key and settings passed once before; this save's check failed."""
    install = Install(monkeypatch, target)
    install.check(install.save("applied"))
    refused = install.save("failed")
    with pytest.raises(selection.StaleCredentialReceipt):
        install.check(refused)


def test_a_superseded_check_does_not_apply_its_settings(monkeypatch):
    """Of two saves of the same key, only the newest one's settings apply."""
    install = Install(monkeypatch, "slack")
    first = install.save("applied", side=0)
    second = install.save("applied")
    with pytest.raises(ConfigError):
        install.check(first, side=0)
    install.check(second)


def test_only_the_savers_own_key_change_is_matched(monkeypatch):
    """Another Administrator's key change is never taken for this request's."""
    install = Install(monkeypatch, "slack")
    install.save("applied")
    request = install.save("failed")
    install.changes[-1].requested_by_id = uuid4()
    install.check(request)


def test_slack_is_not_added_back_with_a_refused_leftover_token(monkeypatch):
    """A removed Slack's old receipt does not stand in for the new check."""
    install = Install(monkeypatch, "slack", add=True)
    install.save("applied", expected=None)
    refused = install.save("failed")
    with pytest.raises(selection.StaleCredentialReceipt):
        install.check(refused)
    install.check(install.save("applied"))


def test_slack_added_back_without_a_key_looks_up_no_receipt(monkeypatch):
    """A null fingerprint selects no key, so there is nothing to have checked."""
    install = Install(monkeypatch, "slack", add=True)
    install.check(install.request({"credential_fingerprint": None}), fingerprint=None)


def test_finish_switching_needs_no_key_change_of_its_own(monkeypatch):
    """A changed key still switches on the latest receipt, as before."""
    install = Install(monkeypatch, "slack")
    install.save("applied", fingerprint="c" * 64)
    finish = install.request({"credential_fingerprint": "c" * 64})
    install.check(finish, fingerprint="c" * 64)


def test_settings_alone_and_setup_look_up_no_receipt(monkeypatch):
    """A change without a key, and setup's own keys, are as before."""

    def refuse(*args, **kwargs):
        """No receipt may be asked for."""
        raise AssertionError("A receipt was looked up.")

    install = Install(monkeypatch, "google_workspace")
    monkeypatch.setattr(selection, "current_receipt", refuse)
    settings = SETTINGS["google_workspace"][1]
    install.check(install.request({"settings": settings}))
    install.check(None)
    # Setup's predecessor has no ParishSoft yet.
    install.before["sections"]["integrations"] = [
        row
        for row in install.before["sections"]["integrations"]
        if row["values"]["kind"] != "parishsoft"
    ]
    install.check(install.request({"credential_fingerprint": KEY}))


def test_preparing_the_files_repeats_the_check_for_its_request(monkeypatch):
    """The installer's second check, before any file is chosen, has the request."""
    from parishkit.stewardship.accounts import branding_validation
    from parishkit.stewardship.accounts.configuration_installation import (
        DatabaseMaterializer,
    )

    class Reached(Exception):
        """Stops ``prepare`` once the credential check is reached."""

    seen = {}

    def check(document, *, request):
        """Keep what the caller passed."""
        seen["request"] = request
        raise Reached

    monkeypatch.setattr(
        branding_validation, "validate_installation", lambda *a, **k: None
    )
    monkeypatch.setattr(selection, "validate_installation", check)
    actor, version = uuid4(), configuration_version()
    request = SimpleNamespace(
        authority="admin",
        actor_id=actor,
        candidate_version_id=version.version_id,
        candidate_digest=version.digest,
    )
    materializer = DatabaseMaterializer(
        None, actor_id=actor, correlation_id=uuid4(), request=request
    )
    materializer._guard = SimpleNamespace(check=lambda: None)
    with pytest.raises(Reached):
        materializer.prepare(version)
    assert seen["request"] is request


@pytest.mark.parametrize(
    ("state", "kind", "words"),
    [
        ("staged", "pending", "The new key is installed. Switching to it now."),
        ("applied", "updated", "Key updated."),
        (
            "failed",
            "failed",
            "The key was accepted, but the settings saved with it were not "
            "applied. Make that change again if you still need it.",
        ),
    ],
)
@pytest.mark.parametrize("settings", [True, False])
def test_the_line_says_whether_the_settings_saved_with_the_key_applied(
    monkeypatch, state, kind, words, settings
):
    """The fingerprint in use can't tell when the same key was pasted again."""
    line = line_after(
        monkeypatch, state, saved={"channel_id": "C0456DEF"} if settings else None
    )
    # Without other settings there is nothing left to apply.
    assert line == ((kind, words) if settings else ("updated", "Key updated."))


@pytest.mark.parametrize(
    "case",
    [
        # The lost change was made again, without the key.
        {"current": {"channel_id": "C0456DEF"}},
        # A changed key in use was selected later, by Finish switching.
        {"expected": OLDER},
        # So was the key of a Slack set up again with its removed token.
        {"operation": "add"},
    ],
)
def test_a_failed_selection_whose_key_and_settings_are_in_use_is_updated(
    monkeypatch, case
):
    """Nothing is left to do, so the page does not ask for a change again."""
    line = line_after(monkeypatch, "failed", saved={"channel_id": "C0456DEF"}, **case)
    assert line == ("updated", "Key updated.")


def test_settings_changed_to_something_else_do_not_hide_the_loss(monkeypatch):
    """Only the settings saved with the key count as made again."""
    saved, current = {"channel_id": "C0456DEF"}, {"channel_id": "C0789GHI"}
    line = line_after(monkeypatch, "failed", saved=saved, current=current)
    assert line[0] == "failed"


@pytest.mark.parametrize(
    ("checked", "expected", "kind"),
    [
        ({"channel_id": "C0456DEF"}, KEY, "failed"),
        # Saved with no other change, or changed again without the key.
        ({"channel_id": "C0123ABC"}, KEY, "updated"),
        # A changed key in use was selected later, by Finish switching.
        ({"channel_id": "C0456DEF"}, OLDER, "updated"),
    ],
)
def test_a_key_left_without_a_request_does_not_hide_lost_settings(
    monkeypatch, checked, expected, kind
):
    """What the key was checked with says that its settings are not in use (#3795)."""
    line = line_after(monkeypatch, None, saved=checked, expected=expected)
    assert line[0] == kind


def test_a_key_installed_by_setup_lost_no_settings(monkeypatch):
    """Setup's keys have no request of their own, and setup applied them (#3795).

    The server was set up again with the key it had, and the channel was
    changed on purpose since.
    """
    line = line_after(
        monkeypatch, None, saved={"channel_id": "C0456DEF"}, by_setup=True
    )
    assert line == ("updated", "Key updated.")


def test_a_key_without_a_request_compares_only_its_own_settings(monkeypatch):
    """An organization's type and the Outgoing email addresses don't count."""
    row = SimpleNamespace(pk=uuid4())
    context = SimpleNamespace(request=row, settings={"organization_id": 12345})
    monkeypatch.setattr(credentials, "ProviderValidationContext", Rows([context]))
    current = {"organization_id": "12345", "nightly_time": "04:15"}
    assert credentials._checked_settings(row, current) == current
    context.settings = {"delegated_email": "a@example.org", "sender": "b@example.org"}
    for mailbox in ("a@example.org", "c@example.org"):
        assert credentials._checked_settings(row, {"delegated_email": mailbox}) == {
            "delegated_email": "a@example.org"
        }


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("target", sorted(SETTINGS))
def test_finish_switching_takes_the_settings_a_key_was_checked_with(
    monkeypatch, target, recorded
):
    """A changed key can be switched to after its settings changed (#3795).

    Its own request, saved without another setting, names none; or the save
    stopped before it was recorded.
    """
    install, changed = Install(monkeypatch, target), "c" * 64
    own = install.save("applied", fingerprint=changed)
    assert "settings" not in own.patch[0]["values"]
    monkeypatch.setattr(
        credentials, "original_selection", lambda found: own if recorded else None
    )
    monkeypatch.setattr(credentials, "ProviderValidationContext", install.contexts)
    records = selection.integration_records(install.before)
    (item,) = credentials.switch_patch(install.changes[0], records)
    old, new = SETTINGS[target]
    assert item["values"] == {"credential_fingerprint": changed} | (
        {"settings": new} if new != old else {}
    )
    # The page's and the installer's own checks admit exactly that.
    proposed = {"id": item["id"], "values": records[target]["values"] | item["values"]}
    after = records | {target: proposed}
    assert selection.current_receipt(target, changed, after) == install.changes[0]
    install.check(install.request(item["values"]), fingerprint=changed)


def test_finish_switching_refuses_settings_never_checked_with_the_key(monkeypatch):
    """Outgoing email addresses changed since are not saved with the key."""
    install, changed = Install(monkeypatch, "google_workspace"), "c" * 64
    install.save("applied", fingerprint=changed)
    records = selection.integration_records(install.document(1, changed))
    records["email"]["values"]["settings"]["reply_to"] = "other@example.org"
    with pytest.raises(selection.StaleCredentialReceipt):
        selection.current_receipt("google_workspace", changed, records)


@pytest.mark.parametrize(
    ("by_setup", "age", "selected"),
    [
        (False, 1, True),
        # Selected before Slack was removed; the token was pasted again since.
        (False, 10, False),
        # Setup records its request before its keys' rows.
        (True, 10, True),
    ],
)
def test_only_requests_made_since_a_key_was_staged_count(
    monkeypatch, by_setup, age, selected
):
    """An earlier use of the same key says nothing about this save (#3795)."""

    class Requests(Rows):
        """Applied requests that select the key; only their time is filtered."""

        def filter(self, **wanted):
            """Apply a lower limit on the time, if there is one."""
            since = wanted.get("created_at__gte")
            return Requests(r for r in self if since is None or r.created_at >= since)

        def select_related(self, *names):
            """The rows are whole already."""
            return self

    now, identifier = timezone.now(), uuid4()
    row = SimpleNamespace(
        pk=identifier,
        staging_reference=(
            initial_staging_reference(identifier) if by_setup else uuid4()
        ),
        resulting_fingerprint=KEY,
        created_at=now - timedelta(minutes=5),
    )
    request = SimpleNamespace(state="applied", created_at=now - timedelta(minutes=age))
    monkeypatch.setattr(credentials, "ConfigurationChangeRequest", Requests([request]))
    monkeypatch.setattr(credentials, "_status", lambda found: found)
    assert credentials._was_selected(row) == selected


@pytest.mark.parametrize(
    ("operation", "kind"),
    [
        # Finish switching repeats the whole add.
        ("add", "unselected"),
        # Nothing recorded the add, or Slack was removed since.
        (None, "failed"),
        ("update", "failed"),
    ],
)
def test_a_key_for_slack_not_set_up_offers_only_what_works(
    monkeypatch, operation, kind
):
    """Finish switching is refused without a recorded add, so it isn't offered."""
    line = line_after(
        monkeypatch,
        "failed" if operation else None,
        saved={"channel_id": "C0456DEF"},
        expected=OLDER,
        operation=operation,
        set_up=False,
    )
    assert line[0] == kind
    assert ("Slack is not set up" in line[1]) == (kind == "failed")


@pytest.mark.parametrize("state", ["failed", "applied"])
@pytest.mark.parametrize(
    ("accepted", "settled", "shown"),
    [
        # The configuration installer was stopped after the key was accepted.
        (180, 5, True),
        (180, 61, False),
        # Another change made the settings fail while the key was checked.
        (5, 61, True),
    ],
)
def test_the_hour_counts_from_when_the_whole_save_finished(
    monkeypatch, state, accepted, settled, shown
):
    """The later of the key's and its settings' own time counts (#3795)."""
    line = line_after(
        monkeypatch,
        state,
        saved={"channel_id": "C0456DEF"},
        accepted=accepted,
        settled=settled,
        whole=True,
    )
    assert (line is not None) == shown
    if shown:
        age = timezone.now() - line.at
        assert timedelta(minutes=5) <= age < timedelta(minutes=6)


def test_a_request_status_carries_the_time_of_its_latest_state():
    """The page counts its hour from this checkpoint."""
    from parishkit.stewardship.accounts.configuration_requests import _status

    at = timezone.now()
    latest = SimpleNamespace(
        state="failed", sequence=3, failure_code="stale_base", created_at=at
    )
    request = SimpleNamespace(
        pk=uuid4(),
        checkpoints=Rows([latest]),
        base=SimpleNamespace(digest="base"),
        candidate_version_id=uuid4(),
        candidate_digest="candidate",
    )
    assert _status(request).recorded_at == at


class Save:
    """One save of a ParishSoft key, with every store and service replaced.

    ``steps`` lists what happened, in order. ``files`` are the digests of the
    configuration file as each read finds it, the last one repeated.
    """

    def __init__(self, monkeypatch, files, *, refusal=None, newer=False):
        """``refusal`` is what recording the selection request raises.

        ``newer``: a key change with a later time than the clock's is recorded.
        """
        self.steps, self.files, self.refusal = [], list(files), refusal
        self.identifier = uuid4()
        handoff = SimpleNamespace(seal=self.step("sealed"))
        for name, stand_in in {
            "transaction": SimpleNamespace(atomic=nullcontext),
            "sign_in_instant": lambda *a, **k: None,
            "credential_receipt": lambda *a: KEY,
            "credential_request_schema": lambda document: "schema",
            "sealed_secret_request": self.step("staged"),
            "record_request": self.record,
            "cancel_secret_request": self.step("cancelled"),
            "SecretReplacementRequest": SimpleNamespace(
                objects=SimpleNamespace(
                    filter=lambda **wanted: Rows(
                        [SimpleNamespace(created_at=DEADLINE)] if newer else []
                    )
                )
            ),
        }.items():
            monkeypatch.setattr(credentials, name, stand_in)
        monkeypatch.setattr(
            "parishkit.stewardship.accounts.handoff_discovery.public_handoff",
            lambda target: handoff,
        )

    def step(self, name):
        """A stand-in that only notes that it was called."""
        return lambda *args, **kwargs: self.steps.append(name)

    def record(self, **kwargs):
        """Record the selection request, or refuse it."""
        if self.refusal is not None:
            raise self.refusal
        self.steps.append("selected")

    def active(self):
        """The configuration file selected now."""
        digest = self.files.pop(0) if len(self.files) > 1 else self.files[0]
        return SimpleNamespace(digest=digest, document=dict)

    def run(self):
        """Save the key against the configuration ``base``."""
        settings = {"organization_id": "12345"}
        record = {
            "id": str(uuid4()),
            "values": {
                "kind": "parishsoft",
                "settings": settings,
                "credential_fingerprint": KEY,
            },
        }
        document = {"sections": {"integrations": [record]}}
        return credentials.save_credential(
            None,
            SimpleNamespace(store=self),
            SimpleNamespace(
                active_configuration=SimpleNamespace(canonical_document=document),
                testing_recipient=None,
            ),
            SimpleNamespace(identity=uuid4()),
            target="parishsoft",
            intent={
                "request": str(self.identifier),
                "staging": str(uuid4()),
                "base": "base",
            },
            value=b"synthetic",
            record=record,
            settings=settings,
        )


def test_a_save_stages_its_key_and_records_its_request(monkeypatch):
    """The ordinary save cancels nothing."""
    save = Save(monkeypatch, ["base"])
    assert save.run() == save.identifier
    assert save.steps == ["sealed", "staged", "selected"]


def test_a_save_that_meets_another_change_seals_nothing(monkeypatch):
    """The newer file is selected before the database says so (#3795)."""
    save = Save(monkeypatch, ["newer"])
    with pytest.raises(StaleRecordError):
        save.run()
    assert save.steps == []


def test_a_save_behind_the_last_keys_time_seals_nothing(monkeypatch):
    """After the clock was set back, a new key would never be selected (#3795)."""
    save = Save(monkeypatch, ["base"], newer=True)
    with pytest.raises(credentials.KeyClockBehind, match="clock") as refused:
        save.run()
    assert refused.value.until == DEADLINE
    assert save.steps == []


@pytest.mark.parametrize(
    ("files", "refusal"),
    [
        # Another change's file was selected while the key was staged.
        (["base", "newer"], None),
        (["base"], PermissionError("Not admitted.")),
        (["base"], ConfigError("Refused.")),
    ],
)
def test_any_refusal_after_the_staging_cancels_the_key(monkeypatch, files, refusal):
    """No staged key is left without a request that selects it (#3795)."""
    save = Save(monkeypatch, files, refusal=refusal)
    with pytest.raises(type(refusal) if refusal else StaleRecordError):
        save.run()
    assert save.steps == ["sealed", "staged", "cancelled"]


def line_after(
    monkeypatch,
    state,
    *,
    saved,
    current=None,
    expected=KEY,
    operation="update",
    accepted=1,
    settled=1,
    whole=False,
    by_setup=False,
    set_up=True,
):
    """The Slack page's line, as its kind and words, once ``KEY`` is accepted.

    ``saved`` are the settings saved with the key, whose selection request is
    in ``state``, or was never recorded when that is None; ``current`` are the
    settings in use now. The key was accepted ``accepted`` minutes ago and its
    request reached its state ``settled`` minutes ago. ``whole`` returns the
    line itself, or None when the page shows none. ``by_setup`` is a key that
    the setup wizard installed. Without ``set_up``, Slack has no settings.
    """
    now = timezone.now()
    identifier = uuid4()
    row = SimpleNamespace(
        pk=identifier,
        staging_reference=(
            initial_staging_reference(identifier) if by_setup else uuid4()
        ),
        state="applied",
        expected_fingerprint=expected,
        resulting_fingerprint=KEY,
        created_at=now,
        updated_at=now - timedelta(minutes=accepted),
    )
    values = {"credential_fingerprint": KEY}
    if saved:
        values["settings"] = saved
    at = now - timedelta(minutes=settled)
    checkpoint = SimpleNamespace(
        state=state, sequence=1, failure_code="", created_at=at
    )
    own = SimpleNamespace(
        pk=uuid4(),
        patch=[{"operation": operation, "values": values}],
        checkpoints=Rows([checkpoint]),
        base=SimpleNamespace(digest="base"),
        candidate_version_id=uuid4(),
        candidate_digest="candidate",
    )
    if state is None:
        own = None
    context = SimpleNamespace(request=row, settings=saved)
    monkeypatch.setattr(credentials, "ProviderValidationContext", Rows([context]))
    rows = SimpleNamespace(
        filter=lambda **k: SimpleNamespace(order_by=lambda *a: Rows([row]))
    )
    monkeypatch.setattr(
        credentials, "SecretReplacementRequest", SimpleNamespace(objects=rows)
    )
    monkeypatch.setattr(credentials, "original_selection", lambda found: own)
    # The real status, except that an applied one also reads its activation.
    if state == "applied":
        status = SimpleNamespace(state=state, recorded_at=at)
        monkeypatch.setattr(credentials, "_status", lambda found: status)
    monkeypatch.setattr(credentials, "_dismissed", lambda found: False)
    settings = current or {"channel_id": "C0123ABC"}
    record = {
        "id": str(uuid4()),
        "values": {"credential_fingerprint": KEY, "settings": settings},
    }
    if not set_up:
        # As the page's stand-in; no request selected or is selecting the key.
        record = {"id": None, "values": {"credential_fingerprint": None}}
        record["values"]["settings"] = {}
        for name in ("_switching", "_was_selected"):
            monkeypatch.setattr(credentials, name, lambda found: False)
    line = credentials.summary("slack", record)
    return line if whole else (line.kind, str(line.message))
