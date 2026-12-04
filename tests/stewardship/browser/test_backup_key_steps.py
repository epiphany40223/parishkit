"""The Backup encryption key page's openssl steps in the browser (#2548).

The key-making steps sit in a closed disclosure that opens in place; each
fixed command is in a code box whose Copy button copies it whole, with no
line ending, so a paste never runs before Enter; the key folder's date is
the browser's own; Copy moves nothing on the page; and the open steps, the
challenge step included, fit 320 px and pass axe. Your computer swaps the
commands in place and is kept from one step to the next. The markup is in
test_conditional_integrations.py; the pages are
``integration_gate_components``'.
"""

import pytest

from parishkit.stewardship import backup_sealing

from .test_in_place import MARK, MARKED
from .waits import eventually, has_text

pytestmark = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)

# The browser's own date, as the page's script writes it.
LOCAL_DAY = (
    "(() => { const now = new Date();"
    " const pad = (n) => String(n).padStart(2, '0');"
    " return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-"
    "${pad(now.getDate())}`; })()"
)


def opened(page, origin, path, width=1280):
    """Load ``path`` with copying allowed; return the script errors it raises."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    page.evaluate(MARK)
    return failures


def shown_text(button):
    """A Copy button's visible word; the rest of its name is visually hidden."""
    return button.locator("[data-copy-text]").inner_text()


# The two closed disclosures' toggles. By their summary, not their text:
# the paste step's visible line names the key making disclosure too
# (critique finding 7), so the text alone matches two elements.
MAKE_SUMMARY = "details.backup-key-make > summary"
FILE_SUMMARY = "details.backup-key-file-route > summary"


COMPUTERS = {"mac": "Mac", "windows": "Windows (Git Bash)", "linux": "Linux"}


def choose(page, kind):
    """Choose one of Your computer's kinds."""
    page.get_by_role("radio", name=COMPUTERS[kind], exact=True).check()


READ_CLIPBOARD = "navigator.clipboard.readText()"


def clipboard(page):
    """What the page's clipboard holds now."""
    return page.evaluate(READ_CLIPBOARD)


def copied_to_clipboard(page, text):
    """Wait until the clipboard holds exactly ``text`` (Copy writes it a
    moment after the click). waits.eventually, not wait_for_function, whose
    in-page polling the CSP blocks (test_browser_waits)."""
    eventually(page, READ_CLIPBOARD, text)


@pytest.mark.parametrize("kind", list(COMPUTERS))
def test_the_steps_open_in_place_and_copy_each_command_whole(
    page, component_origin, kind
):
    """The disclosure starts closed and opens without a reload; each Copy
    puts exactly the chosen computer's form of its command, with the
    browser's date, on the clipboard, and only that form shows."""
    failures = opened(page, component_origin, "/backup-key-new")
    steps = page.locator("details.backup-key-make")
    assert not steps.evaluate("node => node.open")
    assert not page.locator("#backup-key-show").is_visible()
    page.locator(MAKE_SUMMARY).click()
    assert steps.evaluate("node => node.open")
    choose(page, kind)
    day = page.evaluate(LOCAL_DAY)
    expected = []
    for name, text in backup_sealing.KEY_COMMANDS.items():
        if name == "folder" or (name == "make_passphrase" and kind == "windows"):
            # Windows offers no passphrase until it is tested (#2595).
            continue
        text = text.replace(backup_sealing.DATE_PLACEHOLDER, day)
        expected.append(backup_sealing.mac_form(text) if kind == "mac" else text)
    shown = page.locator("details.backup-key-make .copy-command:visible")
    assert shown.locator("code").all_text_contents() == expected
    for index, text in enumerate(expected):
        button = shown.nth(index).get_by_role("button")
        assert shown_text(button) == "Copy command"
        button.click()
        copied_to_clipboard(page, text)
        assert not clipboard(page).endswith(("\n", "\r", " "))
    assert page.evaluate(MARKED) == "kept"
    assert not failures


def test_your_computer_starts_from_the_browsers_platform(page, component_origin):
    """An unset choice follows the platform the browser reports, an Intel
    Mac's included; anything unknown is Linux."""
    for platform, kind in (
        ("MacIntel", "mac"),
        ("Win32", "windows"),
        ("Linux x86_64", "linux"),
        ("", "linux"),
    ):
        page.add_init_script(
            "Object.defineProperty(navigator, 'userAgentData', {value: undefined,"
            " configurable: true}); Object.defineProperty(navigator, 'platform',"
            f" {{value: '{platform}', configurable: true}});"
        )
        opened(page, component_origin, "/backup-key-new")
        page.locator(MAKE_SUMMARY).click()
        assert page.locator("[data-key-computer] input:checked").input_value() == kind


def test_choosing_a_computer_never_moves_the_choice(page, component_origin):
    """The commands swap below the radios, in place, at 320 px too."""
    failures = opened(page, component_origin, "/backup-key-new", width=320)
    page.locator(MAKE_SUMMARY).click()

    def spots():
        """Where the three radios are, in page pixels."""
        return page.locator("[data-key-computer] input").evaluate_all(
            "nodes => nodes.map(e => { const b = e.getBoundingClientRect();"
            " return [Math.round(b.left), Math.round(b.top + scrollY)]; })"
        )

    before = spots()
    for kind in COMPUTERS:
        choose(page, kind)
        assert spots() == before
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
    assert page.evaluate(MARKED) == "kept"
    assert not failures


@pytest.mark.parametrize("kind", list(COMPUTERS))
def test_the_challenge_step_copies_its_commands_and_the_challenge(
    page, component_origin, kind
):
    """The folder command has the browser's date; the chosen computer's
    proof command is the fixed text; the challenge line is copied alone,
    whole, by its own Copy challenge; the file route is the steps on Linux
    and a closed disclosure elsewhere (Impeccable critique of #2560,
    findings 2 and 3)."""
    failures = opened(page, component_origin, "/backup-key-code")
    choose(page, kind)
    day = page.evaluate(LOCAL_DAY)
    folder = ("backup-key-folder", f"cd ~/stewardship-backup-key-{day}")
    challenge = "A" * 2092
    boxes = {
        "mac": [
            folder,
            ("backup-key-macos", backup_sealing.PROOF_COMMANDS["macos"]),
            ("backup-key-challenge", challenge),
        ],
        "windows": [
            folder,
            ("backup-key-git-bash", backup_sealing.PROOF_COMMANDS["git_bash"]),
            ("backup-key-challenge", challenge),
        ],
        "linux": [
            folder,
            ("backup-key-challenge-linux", challenge),
            ("backup-key-file-linux", backup_sealing.PROOF_COMMANDS["file"]),
        ],
    }[kind]
    shown = page.locator(".copy-command:visible code")
    assert shown.evaluate_all("nodes => nodes.map(node => node.id)") == [
        box for box, _ in boxes
    ]
    # The steps are numbered without a gap: hidden ones take no number.
    assert page.locator("ol.backup-key-steps > li:visible").count() == (
        5 if kind == "linux" else 4
    )
    route = page.locator("details.backup-key-file-route")
    assert route.is_visible() is (kind != "linux")
    if kind != "linux":
        assert not route.evaluate("node => node.open")
        page.locator(FILE_SUMMARY).click()
        mac = kind == "mac"
        boxes += [
            ("backup-key-challenge-file", challenge),
            (
                "backup-key-file-mac" if mac else "backup-key-file",
                backup_sealing.PROOF_COMMANDS["macos_file" if mac else "file"],
            ),
        ]
        assert page.get_by_text("In TextEdit").is_visible() is mac
    for box, expected in boxes:
        page.locator(f'button[data-copy="{box}"]').click()
        copied_to_clipboard(page, expected)
        if expected == challenge:
            has_text(
                page.locator(f'button[data-copy="{box}"] [data-copy-text]'),
                "Copied challenge",
            )
    assert not failures


# The live region beside the first making command's Copy command button
# (copy-command.html).
STATUS = 'button[data-copy="backup-key-make-windows"] ~ [data-copy-status]'


def test_copy_moves_nothing(page, component_origin):
    """Copied replaces Copy on the button's own line: the field and the
    steps after it stay where they were, and a screen reader is told."""
    opened(page, component_origin, "/backup-key-new", width=320)
    page.locator(MAKE_SUMMARY).click()
    choose(page, "linux")
    after = page.locator("#backup-key-make-passphrase-windows")
    field = page.get_by_label("New public key")

    def spots():
        """Where the next code box and the field are, in page pixels."""
        return [
            node.evaluate(
                "e => { const box = e.getBoundingClientRect(); return"
                " [Math.round(box.left + scrollX), Math.round(box.top + scrollY)]; }"
            )
            for node in (after, field)
        ]

    before = spots()
    button = page.get_by_role(
        "button", name="Copy command without a passphrase", exact=True
    )
    status = page.locator(STATUS)
    assert status.text_content() == ""
    button.click()
    # By its data-copy, not ``button``: that locator finds the button by its
    # name, which no longer matches once Copied replaces Copy.
    has_text(
        page.locator('button[data-copy="backup-key-make-windows"] [data-copy-text]'),
        "Copied command",
    )
    assert spots() == before
    # A screen reader hears it: the name starts with the visible text (no
    # aria-label hides the change), and the polite live region says it too
    # (#2548).
    copied = page.get_by_role(
        "button", name="Copied command without a passphrase", exact=True
    )
    assert copied.get_attribute("data-copy") == "backup-key-make-windows"
    assert status.text_content() == "Copied command without a passphrase"
    assert status.get_attribute("aria-live") == "polite"
    has_text(status, "")
    assert shown_text(button) == "Copy command"


@pytest.mark.parametrize("kind", list(COMPUTERS))
@pytest.mark.parametrize("path", ["/backup-key-new", "/backup-key-code"])
def test_the_open_steps_fit_320_px_and_pass_axe(
    page, component_origin, axe_source, path, kind
):
    """Long commands and the 2,092-character challenge wrap in their boxes."""
    failures = opened(page, component_origin, path, width=320)
    if path == "/backup-key-new":
        page.locator(MAKE_SUMMARY).click()
    choose(page, kind)
    if path == "/backup-key-code" and kind != "linux":
        page.locator(FILE_SUMMARY).click()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    for box in page.locator(".copy-command pre:visible").all():
        assert box.evaluate("e => e.scrollWidth <= e.clientWidth")
    page.evaluate(axe_source)
    violations = page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']}
    })).violations.map(v => v.id)""")
    assert violations == []
    assert not failures


# Draw one refusal in New public key's reserved error line, as the in-place
# redraw after Continue does, or empty and hide it again.
SHOW_REFUSAL = """message => {
    const line = document.getElementById('backup-key-public_error');
    line.querySelector('li').textContent = message;
    line.hidden = !message;
}"""


@pytest.mark.parametrize("width", [320, 1280])
def test_no_server_refusal_moves_continue(page, component_origin, width):
    """The reserved error line keeps the height of the longest refusal it
    can show, so no server refusal, the longest (key_incomplete) included,
    moves Continue as it comes or goes (#2548 delta review, finding 2)."""
    failures = opened(page, component_origin, "/backup-key-new", width=width)
    proceed = page.get_by_role("button", name="Continue")

    def top():
        """Continue's top edge, in page pixels."""
        return proceed.evaluate(
            "e => Math.round(e.getBoundingClientRect().top + scrollY)"
        )

    where = top()
    refusals = [
        *backup_sealing.KEY_REFUSALS.values(),
        backup_sealing.KEY_ALGORITHM_REFUSAL.format(name="ML-KEM-768"),
    ]
    for message in refusals:
        page.evaluate(SHOW_REFUSAL, message)
        assert top() == where, message
    page.evaluate(SHOW_REFUSAL, "")
    assert top() == where
    assert not failures
