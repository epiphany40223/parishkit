"""Host-side commands: ``parishkit-sync setup`` and ``parishkit-sync recover``."""

import pytest
from django.core.management import CommandError, call_command

from parishkit.sync import notify
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.setup.models import IDENTITY, SETUP, SetupToken

pytestmark = [pytest.mark.django_db, pytest.mark.setup_unfinished]


@pytest.fixture
def sent(monkeypatch):
    """Capture notifications."""
    messages = []
    monkeypatch.setattr(
        notify, "send", lambda level, subject, body="": messages.append(subject + body)
    )
    return messages


def run(*args):
    """Run a command; return what it printed."""
    from io import StringIO

    out = StringIO()
    call_command(*args, stdout=out)
    return out.getvalue()


def printed_token(output):
    """The token line of the printed instructions."""
    return next(line.strip() for line in output.splitlines() if line.startswith("    "))


def test_setup_prints_a_token_and_the_address(settings):
    """The installer's command prints the wizard address and a token."""
    settings.ALLOWED_HOSTS = ["sync.example.org"]
    output = run("setup")
    assert "https://sync.example.org/setup/" in output
    token = printed_token(output)
    assert token not in output.split("\n")[0]  # not in the URL
    assert SetupToken.objects.get().scope == SETUP
    assert token not in repr(list(AuditRecord.objects.values()))


def test_setup_is_refused_after_setup_finished():
    """After setup only recovery issues tokens."""
    CoreSettings.load().finish_setup()
    with pytest.raises(CommandError, match="recover setup-token"):
        run("setup")


def test_recover_setup_token_after_setup_opens_the_provider_step(sent):
    """After setup, recovery's token is scoped to the identity provider."""
    CoreSettings.load().finish_setup()
    output = run("recover", "setup-token")
    token = printed_token(output)
    assert SetupToken.objects.get().scope == IDENTITY
    record = AuditRecord.objects.get()
    assert (record.action, record.actor, record.details) == (
        "recover.setup-token",
        "host recovery",
        {"scope": IDENTITY},
    )
    assert len(sent) == 1 and token not in sent[0]


def test_recover_setup_token_before_setup_opens_everything(sent):
    """Before setup has finished, it opens the whole wizard."""
    run("recover", "setup-token")
    assert SetupToken.objects.get().scope == SETUP


def test_recover_reset_binding(sent, django_user_model):
    """The binding and its sessions go; the entry stays."""
    user = django_user_model.objects.create(username="sync-1")
    AllowlistEntry.objects.create(
        address="admin@example.org", issuer="i", subject="s", user=user
    )
    run("recover", "reset-binding", "Admin@Example.org")
    entry = AllowlistEntry.objects.get()
    assert not entry.bound and not django_user_model.objects.exists()
    record = AuditRecord.objects.get()
    assert (record.action, record.target) == (
        "recover.reset-binding",
        "Admin@Example.org",
    )
    assert "admin@example.org" in sent[0]


def test_recover_add(sent):
    """An address is added to the allowlist, audited and notified."""
    run("recover", "add", "new@example.org")
    assert AllowlistEntry.objects.get().added_by == "host recovery"
    assert AuditRecord.objects.get().action == "recover.add"
    assert len(sent) == 1


@pytest.mark.parametrize(
    "args, message",
    [
        (("add", "not-an-address"), "Not an email address"),
        (("reset-binding", "nobody@example.org"), "not on the allowlist"),
    ],
)
def test_refused_recovery_is_audited(sent, args, message):
    """A refused use is still audited, and changes nothing."""
    with pytest.raises(CommandError, match=message):
        run("recover", *args)
    record = AuditRecord.objects.get()
    assert record.outcome == "refused"
    assert len(sent) == 1 and "refused" in sent[0]


def test_with_microsoft_recovery_names_the_sign_in_name(sent):
    """An email address would be added, and still not let the person in."""
    plain = run("recover", "add", "one@example.org")
    assert plain == "Added one@example.org to the administrator allowlist.\n"
    IdentityProvider.configure(
        "entra", "client-id", "0" * 8 + "-1111-2222-3333-" + "4" * 12
    )
    said = run("recover", "add", "two@example.org")
    assert "Microsoft 365 sign-in name (the User principal name" in said
    for action in ("add", "reset-binding"):
        with pytest.raises(CommandError, match="Not a Microsoft 365 sign-in name: 'x'"):
            run("recover", action, "x")


def test_recover_add_existing_is_refused(sent):
    """Adding an address twice is refused."""
    AllowlistEntry.objects.create(address="admin@example.org")
    with pytest.raises(CommandError, match="already"):
        run("recover", "add", "ADMIN@example.org")
    assert AuditRecord.objects.get().outcome == "refused"


def test_change_rolls_back_without_its_audit_record(sent, monkeypatch):
    """If the audit record cannot be written, the change is undone."""
    from parishkit.sync import audit

    def fail(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(audit, "record", fail)
    with pytest.raises(RuntimeError):
        run("recover", "add", "new@example.org")
    assert not AllowlistEntry.objects.exists()
    assert not sent
