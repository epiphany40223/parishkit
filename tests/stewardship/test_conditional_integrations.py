"""Integration, backup key and Share options forms gate what they send (#563).

The integration settings pages wait for their required fields (the complete
gate), and while Slack is not set up its token is one of them. Test access
on the off-site backups page is shown unavailable, with why, until Google
Workspace mail is set up. Both steps of a backup key change check their
entry's shape in the browser, with a pattern the server's own rule also
admits, and show a refusal at the field. A Share options row ticked Delete
greys its fields in place. The browser behavior is in
browser/test_conditional_integrations.py.
"""

import html as html_module
import json
import re
from pathlib import Path
from types import SimpleNamespace as Value

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship import backup_sealing
from parishkit.stewardship.accounts import backup_key, integration_views
from parishkit.stewardship.accounts.integration_forms import (
    KEY_RULES,
    InlineCredentialForm,
    IntegrationForm,
)
from parishkit.stewardship.accounts.share_forms import (
    ShareOptions,
    default_share_options,
)
from parishkit.stewardship.help import topics

from .backup_keys import OLD_STORED_KEY, private_key, private_pem, public_pem
from .test_share_forms import data_for, form_for

HINT = 'id="integration-complete-hint" data-complete-hint hidden'


def settings_page(target, *, credential=None, **context):
    """Render one integration settings page as the view draws it."""
    return render_to_string(
        "stewardship/integration-settings.html",
        {
            "target": target,
            "label": target,
            "form": IntegrationForm(target, initial={"base_digest": "a" * 64}),
            "credential": credential,
            "configured": credential is None
            or not credential["candidate"].field.required,
            "complete_gate": True,
            **context,
        },
    )


def tag(html, pattern):
    """The single opening tag matching ``pattern``."""
    (found,) = re.findall(pattern, html)
    return found


def field(html, name):
    """The opening tag of the form control called ``name``."""
    return tag(html, rf'<(?:input|textarea)[^>]*name="{name}"[^>]*>')


def test_a_slack_key_is_required_only_while_slack_is_not_set_up():
    """Not set up, the token is required with set-up wording and an empty
    hint (a malformed one says the key rule's words, #1577); once set up, a
    blank token keeps the current one."""
    setup = InlineCredentialForm("slack", initial={"intent": "x"}, required=True)
    candidate = setup.fields["candidate"]
    assert candidate.required and candidate.label == "Slack bot token"
    assert "Leave this blank" not in str(candidate.help_text)
    assert (
        candidate.widget.attrs["data-empty-hint"]
        == "Paste the Slack bot token to set up Slack."
    )
    assert candidate.widget.attrs["data-missing-hint"] == KEY_RULES["slack"].message
    refused = InlineCredentialForm(
        "slack", {"intent": "x", "candidate": ""}, required=True
    )
    assert not refused.is_valid()
    assert refused.errors["candidate"] == ["Paste the Slack bot token to set up Slack."]
    replace = InlineCredentialForm("slack", {"intent": "x", "candidate": ""})
    assert replace.is_valid()
    assert "data-empty-hint" not in replace.fields["candidate"].widget.attrs


def test_the_parishsoft_key_says_it_is_not_saved_with_a_schedule_change():
    """The field's own help warns before the server refuses the pair."""
    form = InlineCredentialForm("parishsoft", initial={"intent": "x"})
    assert "save the schedule change first" in str(form.fields["candidate"].tip)


@pytest.mark.parametrize("target", ["slack", "email", "google_workspace", "backup"])
def test_integration_settings_wait_for_their_required_fields(target):
    """Save is held by the complete gate, its hint after the buttons."""
    html = settings_page(target, workspace_configured=True)
    assert "data-require-complete" in tag(
        html, r'<form method="post"[^>]*id="integration-form"[^>]*>'
    )
    assert HINT in html
    save = tag(html, r"<button[^>]*>(?=Save<)")
    assert 'aria-describedby="integration-complete-hint"' in save
    # The hint follows every button of the form (the review dialog's own
    # come after it, #750), so it never moves one.
    form = html[html.index('id="integration-form"') :]
    form = form[: form.index("</form>")]
    assert form.index(HINT) > form.rindex("</button>")


def test_a_slack_page_not_set_up_requires_its_token():
    """The token field is drawn required, so Save waits for it."""
    credential = InlineCredentialForm("slack", initial={"intent": "x"}, required=True)
    html = settings_page("slack", credential=credential)
    candidate = field(html, "candidate")
    assert " required" in candidate
    assert 'data-empty-hint="Paste the Slack bot token to set up Slack."' in candidate


def test_test_access_is_unavailable_with_why_until_workspace_mail_is_set_up():
    """Without Workspace mail, Test access is a disabled button named by its
    reason, which links to that setup; with it, Test access submits."""
    html = settings_page("backup", workspace_configured=False)
    button = tag(html, r"<button[^>]*>(?=Test access)")
    assert "disabled" in button and 'type="button"' in button
    assert 'aria-describedby="backup-test-reason"' in button
    reason = tag(html, r'<span class="help" id="backup-test-reason">[^<]*')
    assert "Google Workspace mail to be set up first" in reason
    assert 'href="/admin/system/integrations/google_workspace/"' in html
    ready = settings_page("backup", workspace_configured=True)
    button = tag(ready, r"<button[^>]*>(?=Test access)")
    assert "disabled" not in button and 'value="test"' in button
    assert "backup-test-reason" not in ready


def test_test_access_is_unavailable_with_why_in_the_local_environment(monkeypatch):
    """Where LOCAL does not reach Google Drive (no mail redirect, or the fake
    clock, #1399), Test access is drawn disabled and named by that reason
    even with Workspace mail set up, never offered and then refused (#519,
    #563); the page's context says so from the same check the view's
    refusal uses."""
    html = settings_page("backup", workspace_configured=True, drive_in_local=True)
    button = tag(html, r"<button[^>]*>(?=Test access)")
    assert "disabled" in button and 'type="button"' in button
    assert 'value="test"' not in button
    assert 'aria-describedby="backup-test-reason"' in button
    reason = tag(html, r'<span class="help" id="backup-test-reason">[^<]*')
    assert "not available in this local environment" in reason
    assert "deploy --mail-redirect" in reason
    monkeypatch.setattr(integration_views, "_drive_in_local", lambda: True)
    monkeypatch.setattr(integration_views, "backup_state", lambda *args: {})
    request = Value(portal_session=Value(principal_id="0" * 32))
    assert integration_views._backup_context(request, None) == {"drive_in_local": True}


def test_a_refused_key_is_shown_at_the_key_field(monkeypatch):
    """A refusal redraws the key field empty, marked and described by the
    message, with a fresh intent; a missing set-up key says what to paste."""
    monkeypatch.setattr(integration_views, "_handoff", lambda target: None)
    monkeypatch.setattr(
        integration_views, "_organization", lambda configuration, target: None
    )
    configuration = Value(active_configuration=Value(digest="a" * 64))
    request = Value(portal_session=Value(principal_id="0" * 32))
    missing = integration_views._refused_key(configuration, request, "slack")
    assert missing.errors["candidate"] == ["Paste the Slack bot token to set up Slack."]
    message = "Nothing was saved: save the schedule change first."
    paired = integration_views._refused_key(
        configuration, request, "parishsoft", message, code="key_with_schedule_change"
    )
    assert paired.errors["candidate"] == [message]
    assert paired.has_error("candidate", "key_with_schedule_change")
    # A message needs its closed code (#1437).
    with pytest.raises(TypeError):
        integration_views._refused_key(configuration, request, "parishsoft", message)
    html = str(paired["candidate"])
    assert 'aria-invalid="true"' in html and "value=" not in html
    assert paired["intent"].value()


def backup_key_page(**context):
    """Render the backup encryption key page."""
    return render_to_string(
        "stewardship/backup-key.html",
        {
            "label": "Backup encryption key",
            "page_url": "/key/",
            "current": Value(source="unknown"),
        }
        | backup_key.page_context(context.get("challenge"))
        | context,
    )


def pattern(html, name):
    """The HTML pattern of the field called ``name``, as a Python regex."""
    value = re.search(r'pattern="([^"]*)"', field(html, name)).group(1)
    return re.compile(value.replace("\\/", "/"))


def test_the_new_public_key_refuses_a_private_key_in_the_browser():
    """The text area's gate refuses any text with PRIVATE KEY, in any case
    as the server's parser reads it, and admits a public key; Continue
    waits for it (#2548)."""
    html = backup_key_page()
    control = field(html, "public_key")
    assert control.startswith("<textarea") and 'rows="14"' in control
    # The whole of a pasted private key reaches the parser (#2548).
    assert f'maxlength="{backup_key.MAX_KEY_TEXT}"' in control
    rules = gate_rules(control)
    assert [words for _, words in rules] == [
        str(words) for _, words in backup_key.KEY_FIELD_REFUSALS
    ]
    private = private_key()
    public = public_pem(private)
    for text in (public, public.replace("\n", "\r\n"), ""):
        assert gate_says(rules, text) is None
    for text in (
        private_pem(private),
        private_pem(private, b"passphrase"),
        public + "\n-----begin private key-----",
    ):
        assert gate_says(rules, text) == (
            "This is a PRIVATE key. Never paste a private key into any web page. "
            "It was not sent. Clear this field and paste the public key "
            "(stewardship-backup.pub) instead."
        )
    # An empty field says what to paste.
    assert "data-empty-hint=" in control and "required" in control
    # Continue posts in place (#750), to the page's own address.
    assert (
        '<form method="post" action="/key/#backup-key-change"'
        ' id="backup-key-form" autocomplete="off" data-require-complete'
        ' data-in-place="backup-key-continue">'
    ) in html


def gate_rules(control):
    """The key field's refusals as the page script reads them: (rule, words)."""
    value = html_module.unescape(re.search(r'data-refusals="([^"]*)"', control)[1])
    return [(re.compile(pattern), words) for pattern, words in json.loads(value)]


def gate_says(rules, text):
    """The words of the first refusal whose pattern matches all of ``text``."""
    return next((words for rule, words in rules if rule.fullmatch(text)), None)


def pem_body(pem):
    """A PEM's base64 lines alone, without its BEGIN and END lines."""
    return "\n".join(pem.strip().splitlines()[1:-1]) + "\n"


def test_the_new_public_key_refuses_a_bare_base64_private_key_in_the_browser():
    """#2548, in the parser's order: after PRIVATE KEY, base64 alone (no PEM
    lines) longer than the old one-line key is refused before it is sent;
    the browser cannot decode it, so it refuses any such text, and the
    server admits none. The old one-line key still goes to the server,
    which names it."""
    rules = gate_rules(field(backup_key_page(), "public_key"))
    private = private_key()
    public = public_pem(private)
    stored = backup_sealing.public_text(backup_sealing.parse_public_key(public))
    assert backup_key.BARE_KEY_LIMIT == 44
    words = str(backup_key.KEY_FIELD_BARE)
    assert words.startswith("This has no -----BEGIN and -----END lines")
    for text in (
        pem_body(private_pem(private)),
        pem_body(private_pem(private, b"pass")),
    ):
        for form in (
            text,
            text.replace("\n", "\r\n"),
            text.replace("\n", ""),
            "  " + text,
        ):
            assert gate_says(rules, form) == words
            # The server names the same text a private key.
            with pytest.raises(backup_sealing.KeyRefused) as refused:
                backup_sealing.parse_public_key(form)
            assert refused.value.code == "key_private"
        # Cut where the gate starts to refuse it: one character over.
        flat = text.replace("\n", "").replace("=", "A")
        assert gate_says(rules, flat[:44]) is None
        assert gate_says(rules, flat[:45]) == words
    # Bare base64 of a public key has no PEM lines either.
    for text in (pem_body(public), stored):
        assert gate_says(rules, text) == words
    for text in (OLD_STORED_KEY, public, public + "\n" + "A" * 2000):
        assert gate_says(rules, text) is None


def commands_in(html):
    """Each code box's text, by id, with its date filled in."""
    return {
        box: html_module.unescape(re.sub(r"<[^>]+>", "", body))
        for box, body in re.findall(
            r'<pre><code id="([^"]+)">(.*?)</code></pre>', html, re.S
        )
    }


# The rest of each key-making Copy command button's name, after its visible
# words (Impeccable critique of #2560, finding 1: the two making commands
# are one step's choice, so their names say which choice).
MAKE_LABELS = {
    "version": "for step 2",
    "make": "without a passphrase",
    "make_passphrase": "with a passphrase",
    "form": "for step 4",
    "fingerprint": "for step 5",
    "show": "for step 6",
}


def copy_button(box, words, rest):
    """A code box's Copy button and live region, as copy-command.html draws
    them: the visible ``words`` (which the script turns into their
    data-copied-text) over an invisible copy of the copied words, which
    keeps the button's room, and then ``rest`` in visually hidden text."""
    copied = words.replace("Copy", "Copied")
    hidden = f'<span class="visually-hidden"> {rest}</span>' if rest else ""
    return (
        f'data-copy="{box}" hidden><span class="sized-text"><span data-copy-text'
        f' data-copied-text="{copied}">{words}</span><span aria-hidden="true">'
        f"{copied}</span></span>{hidden}</button>"
        '<span class="visually-hidden" role="status" aria-live="polite"'
        ' aria-atomic="true" data-copy-status></span>'
    )


def test_the_steps_give_the_fixed_commands_with_copy_buttons():
    """Every command is the fixed text in each computer's form, the date
    filled in, in a box of its own with a Copy command button that names
    it; the steps start closed."""
    html = backup_key_page(today="2026-12-03")
    assert re.search(
        r'<details class="disclosure backup-key-disclosure backup-key-make">'
        r"<summary>Make a new key pair on your own computer</summary>",
        html,
    )
    assert not re.search(r"<details[^>]*backup-key-make[^>]* open", html)
    expected = {}
    for name, rest in MAKE_LABELS.items():
        text = backup_sealing.KEY_COMMANDS[name].replace(
            backup_sealing.DATE_PLACEHOLDER, "2026-12-03"
        )
        mac = backup_sealing.mac_form(text)
        box = "backup-key-" + name.replace("_", "-")
        # A command without openssl is one box for every computer.
        forms = {f"{box}-mac": mac, f"{box}-windows": text} if mac != text else {}
        for shown, form in (forms or {box: text}).items():
            expected[shown] = form
            # The button's name is its own text, the visible Copy command
            # then which command in visually hidden text, so the name
            # contains what it shows (WCAG 2.5.3) and Copied is never hidden
            # behind an aria-label; a polite live region announces it.
            assert copy_button(shown, "Copy command", rest) in html
    assert commands_in(html) == expected
    assert "aria-label" not in "".join(
        re.findall(r'<button[^>]*data-copy="[^"]*"[^>]*>', html)
    )
    # The date is the browser's once the script runs: twice in each making
    # command's folder name, in both of its forms.
    assert html.count("<span data-local-today>2026-12-03</span>") == 8


def test_the_computer_is_chosen_above_the_steps_and_outside_the_forms():
    """Your computer (#2548) is the disclosure's first control, and the
    challenge step's; it is in no form, so it is never posted, and Linux
    shows until the page's script runs."""
    group = (
        '<fieldset class="key-computer" data-key-computer>'
        "<legend>Your computer</legend>"
    )
    paste = backup_key_page()
    proof = backup_key_page(challenge="AAAA", intent="x", new_fingerprint="f")
    assert f"Make a new key pair on your own computer</summary>\n{group}" in paste
    assert proof.index(group) < proof.index('<ol class="backup-key-steps">')
    for html in (paste, proof):
        assert html.count(group) == 1
        for form in re.findall(r"<form\b.*?</form>", html, re.S):
            assert "backup-key-computer" not in form
        choices = re.findall(
            r'<input type="radio" name="backup-key-computer" value="(\w+)"'
            r' autocomplete="off"( checked)?> ([^<]+)</label>',
            html,
        )
        assert choices == [
            ("mac", "", "Mac"),
            ("windows", "", "Windows (Git Bash)"),
            ("linux", " checked", "Linux"),
        ]
        # Only what Linux needs is drawn before the script runs.
        for kinds, hidden in re.findall(
            r'data-computer-only="([a-z ]+)"( hidden)?', html
        ):
            assert bool(hidden) is ("linux" not in kinds.split()), kinds


def test_windows_makes_a_key_without_a_passphrase():
    """Windows offers no passphrase until Git Bash prompting is tested
    (#2595): the choice is replaced by a sentence."""
    html = backup_key_page()
    shown = re.search(
        r'<div data-computer-only="mac linux"><p><strong>With a passphrase:.*?</div>\n'
        r'<p data-computer-only="windows" hidden>(.*?)</p>',
        html,
        re.S,
    )
    assert shown[1] == (
        "Make the key without a passphrase on Windows: whether openssl can ask "
        "for one in Git Bash is not tested yet."
    )
    assert 'id="backup-key-make-passphrase-mac"' in shown[0]


def test_the_passphrase_choice_is_one_step():
    """A reader who follows the list in order never runs both making
    commands: they are one step's two choices, and the later steps are
    numbered after it (critique finding 1); the visible line names the
    closed disclosure (finding 7)."""
    html = backup_key_page(today="2026-12-03")
    steps = re.search(
        r'<details class="disclosure backup-key-disclosure backup-key-make">.*?'
        r'<ol class="backup-key-steps">(.*?)</ol>',
        html,
        re.S,
    ).group(1)
    items = re.findall(r"<li>(.*?)</li>", steps, re.S)
    assert len(items) == 7
    making = items[2]
    assert "Run one of these two commands, not both." in making
    assert 'id="backup-key-make-mac"' in making
    assert 'id="backup-key-make-passphrase-mac"' in making
    assert making.index("Without a passphrase") < making.index("With a passphrase")
    assert "Git for Windows (install it first from git-scm.com" in items[0]
    assert "paste with Shift+Insert; Ctrl+V does not paste there" in items[0]
    assert "It must print OpenSSL 3.5 or newer" in items[1]
    assert "If it prints an older version, run brew update" in items[1]
    assert "It must print 172, or 347 if you chose a passphrase" in items[3]
    assert "and nothing before or after (36 lines)" in items[5]
    assert (
        "open Make a new key pair on your own computer, below, for the steps." in html
    )


def test_the_help_topic_asks_for_the_pages_openssl_version():
    """The backup-encryption-key topic quotes the version the page's check
    step asks for, so the two can't drift apart (a guard for a number moved
    from the page's About panel into help, #3196)."""
    page = re.search(r"It must print OpenSSL ([\d.]+) or newer", backup_key_page())
    topic = (topics.DIRECTORY / "backup-encryption-key.md").read_text(encoding="utf-8")
    quoted = re.findall(r"`openssl` command, version ([\d.]+) or\s+newer", topic)
    assert quoted == [page.group(1)]


def test_the_last_step_gives_the_key_holder_rule_in_its_own_paragraph():
    """Every later key replacement goes through this page, so its last
    making step says the private key is never held by one person only
    (#2548 delta review, finding 1), as a paragraph of its own."""
    html = backup_key_page()
    steps = re.search(r'<ol class="backup-key-steps">(.*?)</ol>', html, re.S).group(1)
    last = re.findall(r"<li>(.*?)</li>", steps, re.S)[-1]
    paragraphs = re.findall(r"<p>(.*?)</p>", last, re.S)
    assert len(paragraphs) == 2
    assert paragraphs[0].startswith("Keep stewardship-backup.key, the private key")
    assert paragraphs[0].endswith("Run step 4's check on each copy.") or (
        "Run step 4&#x27;s check on each copy." in paragraphs[0]
    )
    assert html_module.unescape(paragraphs[1]) == (
        "Give a copy of the private key, with its fingerprint, to at least one "
        "other trusted person (for example whoever runs the server), so it is "
        "never held by one person only."
    )


def test_the_new_public_key_has_a_reserved_error_line_with_clear():
    """The field's refusal line is reserved under it, sized by every refusal
    it can show (the gate's and each of the server's, so the longest, such
    as key_incomplete, never moves Continue: #2548 delta review, finding 2),
    with a hidden Clear the field button (finding 5)."""
    html = backup_key_page()
    control = field(html, "public_key")
    assert "data-refuse-at-once" in control
    size = '<span class="field-error-size" aria-hidden="true">{}</span>'
    sizes = "".join(
        size.format(html_module.escape(text))
        for text in map(str, backup_key.KEY_ERROR_SIZES)
    )
    assert (
        f'</textarea>\n<div class="field-error-line" role="status">{sizes}'
        '<ul class="errorlist" id="backup-key-public_error" hidden><li></li></ul></div>'
    ) in html
    # Every message the server can put in the line has a sizing copy.
    for message in backup_sealing.KEY_REFUSALS.values():
        assert message in backup_key.KEY_ERROR_SIZES
    for _, words in backup_key.KEY_FIELD_REFUSALS:
        assert words in backup_key.KEY_ERROR_SIZES
    assert any("This is an ML-KEM" in str(text) for text in backup_key.KEY_ERROR_SIZES)
    assert re.search(
        r'<button type="button" class="button-secondary backup-key-clear btn"'
        r' data-clear-field="backup-key-public" hidden>Clear the field</button>',
        html,
    )
    # The help line sits under the label, before the field.
    assert html.index('id="backup-key-public-help"') < html.index("<textarea")


@pytest.mark.parametrize("key_error", [None, "This is not one whole public key."])
def test_only_continue_is_described_by_its_reason(key_error):
    """The field is described by its help and error lines, never by
    Continue's reason, which repeats the refusal: a screen reader reads it
    once (#2548 delta review, finding 4)."""
    html = backup_key_page(key_error=key_error)
    described = (
        re.search(r'aria-describedby="([^"]*)"', field(html, "public_key"))
        .group(1)
        .split()
    )
    expected = ["backup-key-public-help"]
    if key_error:
        expected.append("backup-key-public_error")
    assert described == expected
    assert re.search(
        r'<button type="submit"[^>]*aria-describedby="backup-key-public-hint"', html
    )


def test_a_marked_key_field_keeps_its_mark_in_forced_colors():
    """Forced colors draw no box-shadow, so the inset invalid mark of the
    key and the code fields gets an outline there, as the other
    inset-marked fields do (#2548 delta review, finding 3). On the converted
    base (#3074) the shared sheet draws both for every field in the page
    column, and the page's own sheet draws no mark that could win over it."""
    sheets = Path(backup_key.__file__).parent / "static/stewardship"
    css = (sheets / "stewardship-parts.css").read_text(encoding="utf-8")
    field = (
        ".page :where(input:not([type=checkbox], [type=radio]), select, textarea)"
        '[aria-invalid="true"]'
    )
    mark = "border-color: var(--danger); box-shadow: inset 0 0 0 1px var(--danger);"
    assert f"{field} {{ {mark} }}" in css
    assert (
        "@media (forced-colors: active) {\n"
        f"  {field}:not(:focus-visible)"
        " { outline: 1px solid CanvasText; outline-offset: -2px; }\n}"
    ) in css
    own = (sheets / "stewardship-backup.css").read_text(encoding="utf-8")
    assert "aria-invalid" not in own and "outline" not in own
    html = backup_key_page(today="2026-12-03")
    assert html.index('<div class="page">') < html.index('id="backup-key-public"')


def test_the_challenge_step_orders_its_commands_and_challenge():
    """The folder command, the computer's clipboard command, then the
    challenge alone, in a box of its own look, with Enter last; the file
    route is Linux's steps, and the others' closed disclosure (findings 2
    and 3)."""
    challenge = "A" * backup_sealing.CHALLENGE_LENGTH
    html = backup_key_page(
        challenge=challenge, intent="x", new_fingerprint="f" * 16, today="2026-12-03"
    )
    boxes = commands_in(html)
    assert boxes == {
        "backup-key-folder": "cd ~/stewardship-backup-key-2026-12-03",
        "backup-key-macos": backup_sealing.PROOF_COMMANDS["macos"],
        "backup-key-git-bash": backup_sealing.PROOF_COMMANDS["git_bash"],
        "backup-key-challenge": challenge,
        "backup-key-challenge-linux": challenge,
        "backup-key-file-linux": backup_sealing.PROOF_COMMANDS["file"],
        "backup-key-challenge-file": challenge,
        "backup-key-file-mac": backup_sealing.PROOF_COMMANDS["macos_file"],
        "backup-key-file": backup_sealing.PROOF_COMMANDS["file"],
    }
    assert list(boxes)[:4] == [
        "backup-key-folder",
        "backup-key-macos",
        "backup-key-git-bash",
        "backup-key-challenge",
    ]
    for box, rest in (
        ("backup-key-folder", "that goes back to the key folder"),
        ("backup-key-macos", "for a Mac"),
        ("backup-key-git-bash", "for Windows"),
        ("backup-key-file", "that reads challenge.txt"),
        ("backup-key-file-mac", "that reads challenge.txt"),
        ("backup-key-file-linux", "that reads challenge.txt"),
    ):
        assert copy_button(box, "Copy command", rest) in html
    # The challenge does not look like a command: its own caption, a
    # dashed box (.copy-challenge) and Copy challenge, wherever it is.
    for box in (
        "backup-key-challenge",
        "backup-key-challenge-linux",
        "backup-key-challenge-file",
    ):
        assert (
            '<div class="copy-command copy-challenge"><p class="copy-caption">'
            f'Challenge (copy only)</p><pre><code id="{box}">'
        ) in html
        assert copy_button(box, "Copy challenge", "") in html
    text = re.sub(r"<[^>]+>", "", html)
    assert (
        text.index("Only if you closed the terminal")
        < text.index("do not press Enter yet")
        < text.index("Do not paste it anywhere")
        < text.index("Press Enter in the terminal.")
        < text.index("named challenge.txt, in the key folder")
        < text.index("If the command above does not work")
    )
    assert (
        '<details class="disclosure backup-key-disclosure backup-key-file-route"'
        ' data-computer-only="mac windows" hidden>'
        "<summary>If the command above does not work</summary>"
    ) in html
    assert "The challenge works for 15 minutes." in text
    assert "the challenge was pasted into the terminal" in text
    assert "or the passphrase was wrong." in text
    assert "choose Format > Make Plain Text before saving." in text
    assert "It must match the fingerprint you wrote down." in text
    assert 'label for="backup-key-code">Code from openssl<' in html
    assert "Paste the 16-character code the command printed." in html


def test_the_code_from_openssl_is_read_as_leniently_as_the_server_reads_it():
    """Grouped, lower-case or spaced codes pass; a short one waits."""
    html = backup_key_page(challenge="AAAA", intent="x", new_fingerprint="f")
    code = pattern(html, "code")
    for typed in (
        "3f9a0c27b1d45e88",
        "3F9A0C27B1D45E88",
        " 3f9a 0c27-b1d4 5e88 ",
    ):
        assert code.fullmatch(typed), typed
        assert backup_sealing.read_code(typed) == "3f9a0c27b1d45e88"
    for wrong in ("", "3f9a0c27b1d45e8", "3f9a0c27b1d45e880", "3g9a0c27b1d45e88"):
        assert not code.fullmatch(wrong), wrong


@pytest.mark.parametrize(
    ("context", "name", "message"),
    [
        ({"key_error": "Not a key."}, "public_key", "Not a key."),
        (
            {
                "challenge": "AAAA",
                "intent": "x",
                "new_fingerprint": "f",
                "code_error": "That code does not match.",
            },
            "code",
            "That code does not match.",
        ),
    ],
)
def test_backup_key_refusals_are_shown_at_their_field(context, name, message):
    """The field is marked and described by the message beside it; no notice.

    The key's refusal is its error list; the code's is its reserved error
    line under the field, the one its form names as its refusal line
    (#2548)."""
    html = backup_key_page(**context)
    control = field(html, name)
    assert 'aria-invalid="true"' in control
    (error_id,) = re.findall(
        rf'<ul class="errorlist" id="([^"]+)"><li>{message}</li>'
        rf'|<p class="field-refusal" id="([^"]+)"[^>]*>{message}</p>',
        html,
    )
    error_id = "".join(error_id)
    assert (
        error_id in re.search(r'aria-describedby="([^"]*)"', control).group(1).split()
    )
    # The review dialog's refusal area (empty and hidden) is no notice.
    assert "notice-error" not in re.sub(r"<dialog.*?</dialog>", "", html, flags=re.S)


def test_the_code_refusal_line_is_reserved_under_the_code_field():
    """Before any refusal the code's error line is already drawn, empty,
    right after the field and before Check code and continue, sized by an
    invisible copy of each refusal, so a refusal said there moves nothing;
    the form names it as its refusal line, never the change region's status
    line (#2548)."""
    html = backup_key_page(challenge="AAAA", intent="x", new_fingerprint="f")
    form = tag(html, r'<form[^>]*id="backup-key-proof"[^>]*>')
    assert 'data-review-refused="backup-key-code-error"' in form
    assert "data-review-outcome" not in form
    proof = html[html.index('id="backup-key-proof"') :]
    line = proof.index('<p class="field-refusal" id="backup-key-code-error"')
    assert proof.index('name="code"') < line < proof.index("Check code and continue")
    assert re.search(r'id="backup-key-code-error" role="status"[^>]*></p>', proof)
    for refusal in backup_key.CODE_REFUSALS.values():
        sized = html_module.escape(str(refusal))
        assert f'class="field-error-size" aria-hidden="true">{sized}</span>' in proof
    # No error yet: the field is neither marked nor described by the line.
    assert "aria-invalid" not in field(html, "code")


def test_a_share_row_ticked_delete_greys_its_fields():
    """Each row's label, free text and order name its own Delete box."""
    formset = ShareOptions(prefix="options", previous=default_share_options())
    for form in formset:
        rule = f"{form.add_prefix('DELETE')}!=on"
        for name in ("label", "free_text", "ORDER"):
            assert form.fields[name].widget.attrs["data-enabled-when"] == rule
        assert "data-enabled-when" not in form.fields["DELETE"].widget.attrs
        assert "data-enabled-when" not in form.fields["id"].widget.attrs


def test_a_deleted_row_redraws_its_saved_values_and_is_still_deleted():
    """A greyed row sends no label; the redrawn row shows the saved one,
    disabled, and the saved options lose only that row."""
    previous = default_share_options()
    data = data_for(previous)
    del data["options-1-label"]
    data["options-1-DELETE"] = "on"
    formset = form_for(previous, data)
    assert formset.is_valid(), (formset.errors, formset.non_form_errors())
    assert [row["id"] for row in formset.values()] == [
        row["id"] for index, row in enumerate(previous) if index != 1
    ]
    deleted = formset.forms[1]
    assert deleted.fields["label"].disabled
    shown = str(deleted["label"]).replace("&#x27;", "'")
    assert f"{previous[1]['label']}</textarea>" in shown
    assert deleted.removed and not formset.forms[0].removed
    assert not formset.forms[0].fields["label"].disabled
