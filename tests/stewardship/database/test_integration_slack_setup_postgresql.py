"""Slack can be set up, replaced and removed after setup from its own page."""

import re
from dataclasses import replace
from html import escape
from types import MappingProxyType
from uuid import UUID, uuid4

import pytest
from django.db import connection

from parishkit.stewardship.accounts import integration_credentials as credentials
from parishkit.stewardship.accounts.configuration_errors import (
    ConfigurationReadinessUnavailable,
)
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.credential_files import CredentialFiles
from parishkit.stewardship.accounts.credential_handoff import PrivateHandoff
from parishkit.stewardship.accounts.credential_installation import CredentialInstaller
from parishkit.stewardship.accounts.cryptography import Key
from parishkit.stewardship.accounts.handoff_discovery import publish_handoff
from parishkit.stewardship.accounts.integration_credentials import selection_key
from parishkit.stewardship.accounts.integration_forms import KEY_RULES
from parishkit.stewardship.accounts.key_files import file_fingerprint
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.request_patch import build_candidate
from parishkit.stewardship.accounts.secret_models import SecretReplacementRequest
from parishkit.stewardship.credential_runtime import acknowledge_rotations
from parishkit.stewardship.deployment import ServiceRole, load_deployment
from parishkit.stewardship.runtime_grants import runtime_grants
from parishkit.stewardship.storage import StaleRecordError

from .auth_builders import signed_in
from .campaign_builders import change
from .test_configuration_service_postgresql import (  # noqa: F401
    as_config_installer,
    config_role,
)
from .test_credential_isolation_postgresql import identity, isolated_roles  # noqa: F401
from .test_integration_views_postgresql import INDEX, hidden, post

pytestmark = pytest.mark.django_db(transaction=True)
URL = INDEX + "slack/"
TOKEN = b"xoxb-synthetic-slack-token"
AGAIN = b"xoxb-synthetic-second-slack-token"


@pytest.fixture
def slack(request, monkeypatch, tmp_path, auth_service, google):
    """A signed-in Admin, Slack's installer and a worker reading its folder."""
    request.getfixturevalue("isolated_roles")
    request.getfixturevalue("config_role")
    private = PrivateHandoff("slack", Key("handoff", "active", b"s" * 32))
    with connection.cursor() as cursor:
        cursor.execute(
            "GRANT SELECT, INSERT ON stewardship_public_credential_handoff "
            "TO pk_stewardship_credential_slack"
        )
        tables, columns = runtime_grants(ServiceRole.WEB)
        for table, permissions in tables.items():
            cursor.execute(
                f'GRANT {", ".join(sorted(permissions))} ON "{table}" '
                "TO pk_stewardship_web"
            )
        for table, permissions in columns.items():
            for permission, names in permissions.items():
                selected = ", ".join(f'"{name}"' for name in sorted(names))
                cursor.execute(
                    f'GRANT {permission} ({selected}) ON "{table}" '
                    "TO pk_stewardship_web"
                )
    with identity("pk_stewardship_credential_slack"):
        publish_handoff(private)
    deployment = load_deployment(environ={"PARISHKIT_ROOT": str(tmp_path)})
    path = deployment.paths["credentials"] / "slack" / "credential"
    path.parent.mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(
        "parishkit.stewardship.consumer_runtime.publish_single_process_receipts",
        lambda configuration, receipts, deferred=frozenset(): None,
    )
    browser, _ = signed_in()
    return {
        "service": auth_service,
        "browser": browser,
        "installer": CredentialInstaller(
            CredentialFiles(path, private),
            validate=lambda value: value in {TOKEN, AGAIN},
        ),
        "worker": replace(
            deployment,
            service_role=ServiceRole.WORKER,
            secrets=MappingProxyType({"slack": path}),
        ),
    }


def records(value):
    """The applied integration records, by kind."""
    return {
        row["values"]["kind"]: row
        for row in value["service"]
        .store.active()
        .document()["sections"]["integrations"]
    }


def add_slack(slack, token, channel="C0123ABC"):
    """Set Slack up with its first token; return the key's request."""
    page = slack["browser"].get(URL)
    assert page.status_code == 200 and b"Slack is not set up" in page.content
    return save_slack(slack, token, channel)


def save_slack(slack, token, channel):
    """Save a channel with a token on the Slack page; return the key's request."""
    response = post_slack(slack, token, channel)
    assert response.status_code == 302, response.content
    return SecretReplacementRequest.objects.order_by("-created_at").first()


def post_slack(slack, token, channel):
    """Post the Slack page's own form with a channel and a token."""
    browser, store = slack["browser"], slack["service"].store
    page = browser.get(URL)
    with identity("pk_stewardship_web"):
        return post(
            browser,
            URL,
            {
                "action": "preview",
                "base_digest": store.active().digest,
                "channel_id": channel,
                "intent": hidden(page, "intent"),
                "candidate": token.decode(),
            },
        )


def install_key(slack, row):
    """Check, install and acknowledge a staged Slack key."""
    with identity("pk_stewardship_credential_slack"):
        assert slack["installer"].run_once().state == "awaiting_ack"
    with identity("pk_stewardship_worker"):
        assert acknowledge_rotations(slack["worker"], {}) == [row.pk]
    with identity("pk_stewardship_credential_slack"):
        assert slack["installer"].run_once().state == "applied"


def apply(slack, request_id):
    """Run the configuration installer once for one request."""
    with as_config_installer():
        return install_request(
            slack["service"].store,
            request_id=UUID(str(request_id)),
            correlation_id=uuid4(),
        )


def remove_slack(slack):
    """Preview, confirm and apply Remove Slack."""
    browser = slack["browser"]
    preview_page = post(browser, URL, {"action": "remove"})
    assert b"to set Slack up again later" in preview_page.content
    # Removal is a confirmation in the review dialog (#750), its question
    # the dialog's title, not a review page of its own.
    assert b'data-review-title="Remove Slack?"' in preview_page.content
    assert b"<html" not in preview_page.content
    preview = hidden(preview_page, "preview")
    response = post(browser, URL, {"action": "confirm", "preview": preview})
    assert response.status_code == 302
    assert (
        apply(slack, response["Location"].rstrip("/").rsplit("/", 1)[-1]).state
        == "applied"
    )
    # The status names Slack and leads back to its page, which still opens.
    status = browser.get(response["Location"]).content
    assert f'<a href="{URL}">Return to Slack notifications</a>'.encode() in status
    assert "slack" not in records(slack)


def test_slack_is_set_up_removed_and_set_up_again(slack):
    """One save adds Slack with its first token; removal takes it out again.

    Setting it up again afterwards must work (#307 M2): the removed
    integration's key file is still installed, so the new key names it as
    its predecessor, and the page shows no stale status line in between.
    """
    browser = slack["browser"]
    assert b"Set up Slack" in browser.get(INDEX).content
    row = add_slack(slack, TOKEN)
    assert row.expected_fingerprint is None
    selection = ConfigurationChangeRequest.objects.get(
        request_key=selection_key(row.pk)
    )
    assert selection.patch[0]["operation"] == "add"
    install_key(slack, row)
    assert apply(slack, selection.pk).state == "applied"
    added = records(slack)["slack"]["values"]
    assert added["credential_fingerprint"] == file_fingerprint(TOKEN)
    assert added["settings"] == {"channel_id": "C0123ABC"}
    page = browser.get(URL).content
    assert b"Key updated." in page and b"Remove Slack" in page and TOKEN not in page
    remove_slack(slack)
    # The old key cannot bring Slack back without a newly pasted, checked
    # token (#338 review): its selection is refused and not offered.
    count = ConfigurationChangeRequest.objects.count()
    assert post(browser, URL, {"action": "finish"}).status_code == 409
    assert ConfigurationChangeRequest.objects.count() == count
    # Removed: no leftover "installed" line or dead Finish switching button.
    page = browser.get(URL).content
    assert b"Slack is not set up" in page
    assert b'value="finish"' not in page and b"switching to it did not" not in page
    assert b"Key updated." not in page
    # Set it up again, with a new token and channel.
    again = add_slack(slack, AGAIN, channel="C0456DEF")
    assert again.pk != row.pk
    assert again.expected_fingerprint == file_fingerprint(TOKEN)
    install_key(slack, again)
    selection = ConfigurationChangeRequest.objects.get(
        request_key=selection_key(again.pk)
    )
    assert apply(slack, selection.pk).state == "applied"
    readded = records(slack)["slack"]["values"]
    assert readded["credential_fingerprint"] == file_fingerprint(AGAIN)
    assert readded["settings"] == {"channel_id": "C0456DEF"}
    page = browser.get(URL).content
    assert b"Key updated." in page and b"Remove Slack" in page


@pytest.mark.parametrize("used_before", [False, True])
def test_a_failed_slack_add_can_finish_switching(slack, used_before):
    """A Slack add whose own selection failed says so and re-adds on Finish.

    The token is installed but Slack is not configured, so the page shows
    the error line, and Finish switching repeats the whole add on the
    current settings. So it does for a token that Slack used before it was
    removed, since the token was pasted and checked again (#3795).
    """
    browser, store = slack["browser"], slack["service"].store
    if used_before:
        set_up(slack)
        remove_slack(slack)
    row = add_slack(slack, TOKEN)
    install_key(slack, row)
    base = store.active()
    parish = base.document()["sections"]["parish"][0]
    change(
        store,
        base,
        uuid4(),
        [
            {
                "operation": "update",
                "section": "parish",
                "id": parish["id"],
                "values": {"name": "Renamed first"},
            }
        ],
    )
    selection = ConfigurationChangeRequest.objects.get(
        request_key=selection_key(row.pk)
    )
    result = apply(slack, selection.pk)
    assert result.state == "failed" and result.failure_code == "stale_base"
    page = browser.get(URL).content
    assert b"Slack alerts are not sent" in page
    # Finish switching opens the page's review dialog (#1568).
    assert b'<input type="hidden" name="action" value="finish">' in page
    preview = hidden(post(browser, URL, {"action": "finish"}), "preview")
    with identity("pk_stewardship_web"):
        response = post(
            browser,
            URL,
            {"action": "confirm", "preview": preview, "request_id": str(row.pk)},
        )
    assert response.status_code == 302, response.content
    finish = response["Location"].rstrip("/").rsplit("/", 1)[-1]
    assert apply(slack, finish).state == "applied"
    added = records(slack)["slack"]["values"]
    assert added["credential_fingerprint"] == file_fingerprint(TOKEN)
    assert added["settings"] == {"channel_id": "C0123ABC"}
    assert b"Key updated." in browser.get(URL).content


def test_settings_alone_cannot_set_up_slack(slack):
    """Without a token, Slack is not added and nothing is queued.

    The page requires the token while Slack is not set up, and a request
    without one is redrawn with the refusal at the token field and the
    channel kept, not sent to an error page (#563).
    """
    browser, store = slack["browser"], slack["service"].store
    page = browser.get(URL)
    (field,) = re.findall(r'<input[^>]*name="candidate"[^>]*>', page.content.decode())
    assert " required" in field
    assert "data-require-complete" in page.content.decode()
    response = post(
        browser,
        URL,
        {
            "action": "preview",
            "base_digest": store.active().digest,
            "channel_id": "C0123ABC",
            "intent": hidden(page, "intent"),
            "candidate": "",
        },
    )
    assert response.status_code == 400
    html = response.content.decode()
    (field,) = re.findall(r'<input[^>]*name="candidate"[^>]*>', html)
    assert 'aria-invalid="true"' in field
    assert "Paste the Slack bot token to set up Slack." in html
    assert 'value="C0123ABC"' in html
    # The error summary, focused on load, links to the token field.
    assert re.search(
        r'data-error-summary.*?<a href="#id_candidate">Paste the Slack bot token',
        html,
        re.S,
    )
    assert not ConfigurationChangeRequest.objects.exists()
    assert not SecretReplacementRequest.objects.exists()


def test_a_refused_slack_set_up_keeps_its_token_required(slack):
    """A token sent with a malformed channel is refused at the channel, and
    the redrawn token field stays required, with its hint, for the gate."""
    browser, store = slack["browser"], slack["service"].store
    page = browser.get(URL)
    response = post(
        browser,
        URL,
        {
            "action": "preview",
            "base_digest": store.active().digest,
            "channel_id": "general",
            "intent": hidden(page, "intent"),
            "candidate": TOKEN.decode(),
        },
    )
    assert response.status_code == 400
    html = response.content.decode()
    (field,) = re.findall(r'<input[^>]*name="candidate"[^>]*>', html)
    assert " required" in field
    # The token has a format rule (#1577): its message is the missing hint and
    # the empty-field words moved to data-empty-hint.
    assert 'data-empty-hint="Paste the Slack bot token to set up Slack."' in field
    assert f'data-missing-hint="{escape(KEY_RULES["slack"].message)}"' in field
    assert TOKEN.decode() not in html
    assert re.search(r'data-error-summary.*?<a href="#id_channel_id">', html, re.S)
    assert not SecretReplacementRequest.objects.exists()


def selection_of(row):
    """The selection request recorded by the save of ``row``'s key."""
    return ConfigurationChangeRequest.objects.get(request_key=selection_key(row.pk))


def refuse_key(slack, row):
    """Let Slack refuse a staged token."""
    refusing = CredentialInstaller(slack["installer"].files, validate=lambda _: False)
    with identity("pk_stewardship_credential_slack"):
        refusing.run_once()
    row.refresh_from_db()
    assert row.state == "failed"


def set_up(slack):
    """Set Slack up with TOKEN and the first channel, applied."""
    row = add_slack(slack, TOKEN)
    install_key(slack, row)
    assert apply(slack, selection_of(row).pk).state == "applied"


def channel_in_use(slack):
    """The applied Slack channel."""
    return records(slack)["slack"]["values"]["settings"]["channel_id"]


def change_channel(slack, channel):
    """Apply another channel without pasting a token."""
    store = slack["service"].store
    return change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "integrations",
                "id": records(slack)["slack"]["id"],
                "values": {"settings": {"channel_id": channel}},
            }
        ],
    )


@pytest.mark.parametrize("accepted", [True, False])
def test_the_same_token_with_a_new_channel_waits_for_its_check(slack, accepted):
    """The token in use, pasted again with a new channel, is checked first (#3794).

    The channel stays until that check's receipt is written, which happens
    for an unchanged fingerprint too, and stays for good when Slack refuses.
    """
    browser = slack["browser"]
    set_up(slack)
    row = save_slack(slack, TOKEN, "C0456DEF")
    assert row.expected_fingerprint == file_fingerprint(TOKEN)
    selection = selection_of(row)
    assert selection.patch[0]["operation"] == "update"
    with pytest.raises(ConfigurationReadinessUnavailable):
        apply(slack, selection.pk)
    assert channel_in_use(slack) == "C0123ABC"
    assert b"Checking and installing" in browser.get(URL).content
    if accepted:
        install_key(slack, row)
        assert channel_in_use(slack) == "C0123ABC"
        assert b"Switching to it now" in browser.get(URL).content
        assert apply(slack, selection.pk).state == "applied"
        assert channel_in_use(slack) == "C0456DEF"
        assert b"Key updated." in browser.get(URL).content
        return
    refuse_key(slack, row)
    result = apply(slack, selection.pk)
    assert result.state == "failed" and result.failure_code == "invalid_candidate"
    assert channel_in_use(slack) == "C0123ABC"
    page = browser.get(URL).content
    assert b"Slack did not accept the new bot token for this channel" in page
    assert b"This save changed nothing." in page


def test_an_earlier_check_does_not_admit_the_channel_slack_now_refuses(slack):
    """The same token passed for this channel before, but not this time."""
    set_up(slack)
    row = save_slack(slack, TOKEN, "C0456DEF")
    install_key(slack, row)
    assert apply(slack, selection_of(row).pk).state == "applied"
    assert change_channel(slack, "C0123ABC").state == "applied"
    again = save_slack(slack, TOKEN, "C0456DEF")
    refuse_key(slack, again)
    result = apply(slack, selection_of(again).pk)
    assert result.state == "failed" and result.failure_code == "invalid_candidate"
    assert channel_in_use(slack) == "C0123ABC"


def test_the_page_says_when_a_channel_saved_with_the_same_token_is_lost(slack):
    """The check passed, but another change applied first (#3794).

    The token in use is the installed one, so nothing is stopped and there is
    no switch to finish: the page asks for the change again.
    """
    set_up(slack)
    row = save_slack(slack, TOKEN, "C0456DEF")
    install_key(slack, row)
    store = slack["service"].store
    base = store.active()
    parish = base.document()["sections"]["parish"][0]
    change(
        store,
        base,
        uuid4(),
        [
            {
                "operation": "update",
                "section": "parish",
                "id": parish["id"],
                "values": {"name": "Renamed first"},
            }
        ],
    )
    result = apply(slack, selection_of(row).pk)
    assert result.state == "failed" and result.failure_code == "stale_base"
    assert channel_in_use(slack) == "C0123ABC"
    # The line's time, and so its hour, is the settings' own (#3795).
    row.refresh_from_db()
    line = credentials.summary("slack", records(slack)["slack"])
    failed = selection_of(row).checkpoints.order_by("-sequence").first()
    assert line.at == failed.created_at > row.updated_at
    page = slack["browser"].get(URL).content
    assert b"The key was accepted, but the settings saved with it were not" in page
    assert b"Key updated." not in page and b'value="finish"' not in page
    # Made again without the token, the change is no longer asked for.
    result = change_channel(slack, "C0456DEF")
    assert result.state == "applied"
    page = slack["browser"].get(URL).content
    assert b"Key updated." in page and b"were not applied" not in page


def test_a_refused_leftover_token_does_not_set_slack_up_again(slack):
    """After Remove Slack, its old token's earlier check admits nothing."""
    set_up(slack)
    remove_slack(slack)
    again = add_slack(slack, TOKEN)
    assert again.expected_fingerprint == file_fingerprint(TOKEN)
    refuse_key(slack, again)
    page = slack["browser"].get(URL).content
    assert b"This save changed nothing." in page and b"Slack is not set up" in page
    result = apply(slack, selection_of(again).pk)
    assert result.state == "failed" and result.failure_code == "invalid_candidate"
    assert "slack" not in records(slack)


def select_another_file(slack):
    """Select a newer configuration file, as the installer does first.

    The database still names the old version, as it does until the installer
    activates the new one. Returns the version to select again.
    """
    store = slack["service"].store
    base = store.active()
    parish = base.document()["sections"]["parish"][0]
    patch = [
        {
            "operation": "update",
            "section": "parish",
            "id": parish["id"],
            "values": {"name": "Being applied"},
        }
    ]
    newer = build_candidate(base, patch, candidate_id=uuid4()).candidate
    store.write_version(newer)
    store.select(newer)
    return base


def meet_another_change(slack, monkeypatch, step):
    """Post the token in use with a new channel; the file changes after ``step``.

    ``step`` names the function of the save after which another change's file
    is selected. The file is put back, as for a change that is then refused.
    """
    bases, real = [], getattr(credentials, step)

    def wrapped(*args, **kwargs):
        """Run the step; the other change's file is selected right after it."""
        result = real(*args, **kwargs)
        if not bases:
            bases.append(select_another_file(slack))
        return result

    with monkeypatch.context() as patched:
        patched.setattr(credentials, step, wrapped)
        response = post_slack(slack, TOKEN, "C0456DEF")
    (base,) = bases
    slack["service"].store.select(base)
    assert response.status_code == 409, response.content


def test_a_token_saved_while_another_change_is_applied_is_not_staged(
    slack, monkeypatch
):
    """The file is ahead of the database before the token is sealed (#3795)."""
    set_up(slack)
    kept = set(SecretReplacementRequest.objects.values_list("pk", flat=True))
    meet_another_change(slack, monkeypatch, "sign_in_instant")
    assert set(SecretReplacementRequest.objects.values_list("pk", flat=True)) == kept


def test_a_token_staged_as_another_change_is_applied_is_cancelled(slack, monkeypatch):
    """The file moves ahead while the token is staged: nothing is installed."""
    set_up(slack)
    meet_another_change(slack, monkeypatch, "sealed_secret_request")
    row = SecretReplacementRequest.objects.order_by("-created_at").first()
    assert (row.state, row.cleanup_reason) == ("cleanup_pending", "cancelled")
    assert not ConfigurationChangeRequest.objects.filter(
        request_key=selection_key(row.pk)
    ).exists()
    with identity("pk_stewardship_credential_slack"):
        slack["installer"].run_once()
    row.refresh_from_db()
    assert row.state == "cancelled"
    page = slack["browser"].get(URL).content
    assert b"The key change was cancelled." in page and b"Key updated." not in page
    assert channel_in_use(slack) == "C0123ABC"


def leave_without_request(slack, monkeypatch, token, channel):
    """Save and install a token whose selection request is never recorded.

    As when the web process stops before it can record or cancel (#3795).
    Returns the key's request.
    """

    def refuse(**kwargs):
        """The selection request is never recorded."""
        raise StaleRecordError("The integration settings changed.")

    with monkeypatch.context() as patched:
        patched.setattr(credentials, "record_request", refuse)
        patched.setattr(credentials, "cancel_secret_request", lambda **kwargs: None)
        assert post_slack(slack, token, channel).status_code == 409
    row = SecretReplacementRequest.objects.order_by("-created_at").first()
    install_key(slack, row)
    return row


@pytest.mark.parametrize(
    ("recorded", "checked", "since"),
    [
        (False, "C0456DEF", None),
        # The channel was changed again before Finish switching.
        (False, "C0456DEF", "C0789GHI"),
        # The token was saved alone, so its own request names no channel.
        (True, "C0123ABC", "C0789GHI"),
    ],
)
def test_finish_switching_takes_the_channel_the_token_was_checked_with(
    slack, monkeypatch, recorded, checked, since
):
    """With or without a recorded request, whatever the channel is now (#3795)."""
    browser = slack["browser"]
    set_up(slack)
    if recorded:
        row = save_slack(slack, AGAIN, checked)
        install_key(slack, row)
    else:
        row = leave_without_request(slack, monkeypatch, AGAIN, checked)
    if since:
        assert change_channel(slack, since).state == "applied"
    if recorded:
        result = apply(slack, selection_of(row).pk)
        assert result.state == "failed" and result.failure_code == "stale_base"
    before = channel_in_use(slack)
    assert b"switching to it did not finish" in browser.get(URL).content
    with identity("pk_stewardship_web"):
        review = post(browser, URL, {"action": "finish"})
        assert review.status_code == 200, review.content
        # The confirmation lists the channel it changes.
        assert before.encode() in review.content
        assert checked.encode() in review.content
        fields = {"preview": hidden(review, "preview"), "request_id": str(row.pk)}
        response = post(browser, URL, {"action": "confirm"} | fields)
    assert response.status_code == 302, response.content
    finish = response["Location"].rstrip("/").rsplit("/", 1)[-1]
    assert apply(slack, finish).state == "applied"
    values = records(slack)["slack"]["values"]
    assert values["credential_fingerprint"] == file_fingerprint(AGAIN)
    assert values["settings"] == {"channel_id": checked}
    assert b"Key updated." in browser.get(URL).content


@pytest.mark.parametrize("used_before", [False, True])
def test_a_first_token_left_without_a_request_asks_for_slack_again(
    slack, monkeypatch, used_before
):
    """Nothing recorded the add, so there is no switch to finish (#3795).

    The token may be the one that Slack used before it was removed.
    """
    browser = slack["browser"]
    if used_before:
        set_up(slack)
        remove_slack(slack)
    leave_without_request(slack, monkeypatch, TOKEN, "C0123ABC")
    page = browser.get(URL).content
    assert b"The key was accepted, but Slack is not set up." in page
    assert b'value="finish"' not in page
    # What the page asks for works.
    set_up(slack)
    assert channel_in_use(slack) == "C0123ABC"


def test_a_token_left_without_a_request_does_not_read_key_updated(slack, monkeypatch):
    """The token in use is accepted again, but nothing will apply the channel.

    The page reads what the token was checked with, as the web's own login.
    """
    set_up(slack)
    leave_without_request(slack, monkeypatch, TOKEN, "C0456DEF")
    with identity("pk_stewardship_web"):
        page = slack["browser"].get(URL).content
    assert b"The key was accepted, but the settings saved with it were not" in page
    assert b"Key updated." not in page
    assert change_channel(slack, "C0456DEF").state == "applied"
    page = slack["browser"].get(URL).content
    assert b"Key updated." in page and b"were not applied" not in page
