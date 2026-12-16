"""Integration, backup key and Share options forms in the browser (#563).

Slack not set up waits for its channel and token; off-site backups shows
Test access unavailable with why until Google Workspace mail is set up; both
steps of a backup key change wait for a well-formed entry; and a Share
options row ticked Delete greys its fields in place, so nothing below moves.
Each hint sits after its button, and every state is worked out again on
pageshow, when a page restored from history gets its values back without
change events. The rendered markup is pinned in
test_conditional_integrations.py.
"""

import pytest

from ..backup_keys import private_key, private_pem, public_pem
from .waits import hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

RESTORE = "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
CHANNEL_HINT = "Enter a Slack channel ID, such as C0123456789."
TOKEN_HINT = "Paste the Slack bot token to set up Slack."
KEY_HINT = "Paste the public key: all of the lines cat stewardship-backup.pub printed."
PRIVATE_HINT = (
    "This is a PRIVATE key. Never paste a private key into any web page. It "
    "was not sent. Clear this field and paste the public key "
    "(stewardship-backup.pub) instead."
)
BARE_HINT = (
    "This has no -----BEGIN and -----END lines, and it may be a PRIVATE key. "
    "Never paste a private key into any web page. It was not sent. Clear this "
    "field and paste all the lines of the public key (stewardship-backup.pub)."
)
CODE_HINT = "Paste the 16-character code the command printed."


def spot(locator):
    """The element's page position in whole pixels, to show it did not move."""
    return tuple(
        round(value)
        for value in locator.evaluate(
            "e => { const box = e.getBoundingClientRect();"
            " return [box.left + window.scrollX, box.top + window.scrollY]; }"
        )
    )


def waits_with(button, hint, text):
    """Assert the button is unavailable and its linked hint says ``text``."""
    assert button.is_disabled()
    visible(hint)
    assert hint.text_content() == text
    assert hint.get_attribute("id") in button.get_attribute("aria-describedby").split()


def ready(button, hint):
    """Assert the button is available and its hint is gone."""
    assert button.is_enabled()
    hidden(hint)


def test_slack_not_set_up_waits_for_its_channel_and_token(page, component_origin):
    """Save waits for a well-formed channel ID, then for the token; a page
    restored from history with both filled is ready again."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(component_origin + "/slack-not-set-up")
    save = page.get_by_role("button", name="Save", exact=True)
    hint = page.locator("#integration-complete-hint")
    channel = page.get_by_label("Slack channel ID")
    token = page.get_by_label("Slack bot token")
    waits_with(save, hint, CHANNEL_HINT)
    where = spot(save)
    channel.fill("general")
    waits_with(save, hint, CHANNEL_HINT)
    channel.fill("C0123ABC")
    waits_with(save, hint, TOKEN_HINT)
    token.fill("   ")
    waits_with(save, hint, TOKEN_HINT)
    token.fill("xoxb-synthetic")
    ready(save, hint)
    assert spot(save) == where
    # Back to the page with the token cleared, without events, then restored.
    token.evaluate("e => { e.value = ''; }")
    page.evaluate(RESTORE)
    waits_with(save, hint, TOKEN_HINT)
    token.evaluate("e => { e.value = 'xoxb-synthetic'; }")
    page.evaluate(RESTORE)
    ready(save, hint)
    assert not failures


def test_test_access_is_unavailable_with_why_before_workspace_mail(
    page, component_origin
):
    """Test access is disabled and names its reason; Save waits for the link."""
    page.goto(component_origin + "/backup-no-workspace")
    test = page.get_by_role("button", name="Test access")
    assert test.is_disabled()
    reason = page.locator("#backup-test-reason")
    visible(reason)
    assert "Google Workspace mail to be set up first" in reason.text_content()
    assert test.get_attribute("aria-describedby") == "backup-test-reason"
    assert reason.get_by_role("link", name="Set up Google Workspace mail").is_visible()
    save = page.get_by_role("button", name="Save", exact=True)
    hint = page.locator("#integration-complete-hint")
    waits_with(save, hint, "Paste the Google Drive folder link.")
    page.get_by_label("Google Drive folder link").fill(
        "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUv"
    )
    ready(save, hint)
    # The gate never takes over the server's unavailable Test access.
    assert test.is_disabled()


def test_a_new_backup_key_refuses_a_private_key_before_sending(page, component_origin):
    """Continue waits for a paste, and refuses a private key in the browser,
    PEM or bare base64, at the field, with nothing sent (#2548); a public
    key is let through, with nothing moved."""
    sent = []
    page.on(
        "request",
        lambda request: sent.append(request.url) if request.method == "POST" else None,
    )
    page.goto(component_origin + "/backup-key-new")
    proceed = page.get_by_role("button", name="Continue")
    hint = page.locator("#backup-key-public-hint")
    key = page.get_by_label("New public key")
    waits_with(proceed, hint, KEY_HINT)
    where = spot(proceed)
    private = private_key()
    pems = (private_pem(private), private_pem(private, b"passphrase"))
    # Its base64 alone, without the PEM lines, as the parser's rule 2 names
    # it before the length: refused too, whole (maxlength is MAX_KEY_TEXT).
    bare = tuple("\n".join(pem.strip().splitlines()[1:-1]) for pem in pems)
    line = page.locator("#backup-key-public_error")
    clear = page.get_by_role("button", name="Clear the field", exact=True)
    assert not line.is_visible() and not clear.is_visible()
    cases = [(pem, PRIVATE_HINT) for pem in pems] + [(text, BARE_HINT) for text in bare]
    for text, words in cases:
        key.fill(text)
        assert key.input_value() == text
        waits_with(proceed, hint, words)
        # Said at the field at once, before the field is left, in its
        # reserved error line, with Clear the field (critique of #2560,
        # finding 5); nothing moves.
        assert line.inner_text() == words
        assert key.get_attribute("aria-invalid") == "true"
        # The field is described by its error line, not by Continue's
        # reason too, so the refusal is read once (#2548 delta review,
        # finding 4); Continue keeps the reason.
        described = key.get_attribute("aria-describedby").split()
        assert hint.get_attribute("id") not in described
        assert "backup-key-public_error" in described
        assert (
            hint.get_attribute("id")
            in proceed.get_attribute("aria-describedby").split()
        )
        assert clear.is_visible()
        assert spot(proceed) == where
        key.blur()
        assert key.get_attribute("aria-invalid") == "true"
        # Pressing Enter cannot send it either: the button is held.
        assert proceed.is_disabled()
    # Clear the field empties it, puts focus back in it, and the refusal
    # and the button go, with nothing moved.
    clear.click()
    assert key.input_value() == ""
    assert page.evaluate("document.activeElement?.id") == "backup-key-public"
    assert not line.is_visible() and not clear.is_visible()
    described = key.get_attribute("aria-describedby").split()
    assert "backup-key-public_error" not in described
    waits_with(proceed, hint, KEY_HINT)
    assert spot(proceed) == where
    key.fill(public_pem(private))
    ready(proceed, hint)
    assert key.get_attribute("aria-invalid") != "true"
    assert spot(proceed) == where
    assert not sent


def test_the_openssl_code_waits_for_all_sixteen_digits(page, component_origin):
    """Check code waits for 16 hexadecimal digits, typed any way the server
    reads."""
    page.goto(component_origin + "/backup-key-code")
    check = page.get_by_role("button", name="Check code and continue")
    hint = page.locator("#backup-key-code-hint")
    code = page.get_by_label("Code from openssl")
    waits_with(check, hint, CODE_HINT)
    for short in ("3f9a-0c27", "3f9a0c27b1d45e8", "3g9a0c27b1d45e88"):
        code.fill(short)
        waits_with(check, hint, CODE_HINT)
    code.fill("3f9a0c27b1d45e88")
    ready(check, hint)
    code.fill("3F9A 0C27-B1D4 5E88")
    ready(check, hint)


def test_a_deleted_share_row_greys_its_fields_in_place(page, component_origin):
    """Delete greys the row's label, details choice and position without
    moving anything; Undo gives them back; a restored tick of its hidden
    Delete box greys them again."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(component_origin + "/share-settings")
    label = page.locator("#id_options-1-label")
    free = page.locator("#id_options-1-free_text")
    order = page.locator("#id_options-1-ORDER")
    delete = page.locator("#id_options-1-DELETE")
    after = page.locator("#id_options-2-label")
    button = page.locator("[data-share-delete]").nth(1)
    where = (spot(label), spot(after))
    button.click()
    for control in (label, free, order):
        assert control.is_disabled()
    assert page.locator("#id_options-1-id").is_enabled()
    assert (spot(label), spot(after)) == where
    # Other rows are untouched.
    assert after.is_enabled()
    button.click()
    for control in (label, free, order):
        assert control.is_enabled()
    assert label.input_value()
    delete.evaluate("e => { e.checked = true; }")
    page.evaluate(RESTORE)
    assert label.is_disabled()
    assert button.inner_text().startswith("Undo")
    assert not failures
