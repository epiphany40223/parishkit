"""The question of the portal's name, its check, and the summary (tier L).

The shared installer's asking has its own tests; here are what it is given, and that
a check only looks.
"""

import pytest

from parishkit.hosttools import questions
from parishkit.hosttools.install_steps import NEW, REPAIR, UNFINISHED
from parishkit.hosttools.questions import Wrong
from parishkit.sync.host import install_questions, paths

from .fakepodman import Outcome
from .synchost import SyncHost
from .test_preflight import looked
from .test_units import Hook

NAME, OTHER = "sync.example.org", "new.example.org"
SAVED = {"format": 1, "answers": {"public_name": NAME}}
CHECK = (
    "(check that this is the public address of this server. Behind a router or a "
    "provider's NAT it may differ from the address that the server itself has: that "
    "is no fault)"
)
KINDS = pytest.mark.parametrize("kind", [NEW, UNFINISHED, REPAIR])


@pytest.fixture
def host():
    made = SyncHost()
    made.getent.names = {NAME: ["203.0.113.7"], OTHER: ["203.0.113.8"]}
    made.plant(paths.SYNC_YAML, b"allowed_hosts: []\n")
    return made


def asked(host, kind, saved=SAVED):
    """The question and the summary's function, for a run of ``kind``."""
    hook = Hook(host)
    hook.state = {"release": "sync-v1.2.3"} if kind == REPAIR else {}
    (question,), summary = install_questions.questions(hook, kind, saved)
    return question, summary


def checked(host, kind, given, saved=SAVED):
    """What the check makes of an answer; it must only have looked."""
    question, _ = asked(host, kind, saved)
    allowed = {("/usr/bin/getent", "ahosts", name) for name in (NAME, OTHER)}
    return looked(host, lambda: question.check(given), allowed)


@KINDS
def test_the_one_question_is_the_portals_name_with_the_saved_one_as_default(host, kind):
    question, _ = asked(host, kind)
    assert (question.id, question.what) == ("public_name", "the portal's public name")
    assert question.text == "The portal's public name, such as sync.example.org"
    assert question.default == NAME and question.fixed is None and not question.file
    for saved in (None, {"format": 1}, {"answers": {"public_name": 7}}):
        assert asked(host, kind, saved)[0].default is None
    assert host.calls == []


@KINDS
def test_a_name_that_resolves_is_shown_with_its_addresses(host, kind):
    host.getent.names[NAME] = ["203.0.113.7", "2001:db8::7"]
    found = checked(host, kind, "Sync.Example.ORG")
    assert (found.value, found.hide) == (NAME, ())
    assert found.shown == f"{NAME}, at 203.0.113.7, 2001:db8::7 {CHECK}"
    four = "203.0.113.1, 203.0.113.2, 203.0.113.3, 203.0.113.4"
    for count, more in ((4, ""), (5, ", and more")):
        host.getent.names[NAME] = [f"203.0.113.{n}" for n in range(1, count + 1)]
        found = checked(host, kind, NAME)
        assert found.shown == f"{NAME}, at {four}{more} {CHECK}"


ITSELF = (
    ". Warning: {} this server itself, so the answer came from its own settings "
    "and shows nothing about the public DNS. Check there that the name has this "
    "server's public address"
)
PRIVATE = (
    ". Warning: {}, which visitors from outside cannot use unless something forwards "
    "to this server"
)


@KINDS
@pytest.mark.parametrize(
    ("addresses", "said"),
    [
        # Cloud images map the server's own name so.
        (["127.0.1.1"], ITSELF.format("127.0.1.1 is")),
        (["::1", "127.0.0.1"], ITSELF.format("::1, 127.0.0.1 are")),
        (["10.0.0.5"], PRIVATE.format("10.0.0.5 is a private address")),
        (
            ["fd00::5", "10.0.0.5"],
            PRIVATE.format("fd00::5, 10.0.0.5 are private addresses"),
        ),
        (
            ["fd00::5", "203.0.113.7"],
            f" {CHECK}" + PRIVATE.format("fd00::5 is a private address"),
        ),
        (
            ["127.0.1.1", "192.168.1.5"],
            ITSELF.format("127.0.1.1 is")
            + PRIVATE.format("192.168.1.5 is a private address"),
        ),
    ],
)
def test_an_address_that_no_visitor_reaches_passes_with_a_warning(
    host, kind, addresses, said
):
    host.getent.names[NAME] = addresses
    found = checked(host, kind, NAME)
    assert found.value == NAME
    assert found.shown == f"{NAME}, at {', '.join(addresses)}{said}"


@pytest.mark.parametrize(
    "given",
    [
        "https://sync.example.org",
        "sync.example.org/",
        "sync.example.org:443",
        "localhost",
        "203.0.113.7",
        "sync..example.org",
        "sync.example.org..",
        "",
    ],
)
def test_what_is_no_public_name_is_refused_before_it_is_looked_up(host, given):
    with pytest.raises(Wrong, match="^it is not a public DNS name .*give the name alo"):
        checked(host, REPAIR, given)
    assert host.calls == []


LETTERS = (
    "it has letters that are not plain a to z: give the form of the name that the DNS "
    "has, whose parts with such letters start with xn--"
)


@pytest.mark.parametrize(
    ("given", "said"),
    [
        (
            "Sync.Example.org.",
            "it ends with a dot: give it without, as sync.example.org",
        ),
        (
            "B\u00fccher.example.org",
            f"{LETTERS} (here xn--bcher-kva.example.org)",
        ),
        ("b\u00fccher.example.org.", f"{LETTERS} (here xn--bcher-kva.example.org)"),
        # Letters that only look like ASCII's, or become them in lower case.
        ("syn\u0441.example.org", f"{LETTERS} (here xn--syn-6ed.example.org)"),
        ("\u212aync.example.org", LETTERS),
        # Python's rule writes these in another way than the DNS has them.
        ("b\u00fccherstra\u00dfe.example.org", LETTERS),
        ("B\u00dcCHERSTRA\u1e9eE.example.org", LETTERS),
        # A sigma at the end of a word is one of them, and a capital does not say
        # which of the two it stands for. The other one has one form.
        ("\u03bb\u03cc\u03b3\u03bf\u03c2.example.org", LETTERS),
        ("\u039b\u038c\u0393\u039f\u03a3.example.org", LETTERS),
        ("\u03c3.example.org", f"{LETTERS} (here xn--4xa.example.org)"),
        # No form to give: too long, and no public name.
        ("\u00fc" * 70 + ".example.org", LETTERS),
        ("b\u00fccher", LETTERS),
    ],
)
def test_a_name_with_a_dot_at_its_end_or_other_letters_is_told_its_form(
    host, given, said
):
    with pytest.raises(Wrong) as wrong:
        checked(host, NEW, given)
    assert str(wrong.value) == said and host.calls == []


@pytest.mark.parametrize(
    ("kind", "saved", "given"),
    [
        (NEW, None, NAME),
        (UNFINISHED, SAVED, NAME),
        # A repair that changes the name, or that knows of none.
        (REPAIR, SAVED, OTHER),
        (REPAIR, None, NAME),
    ],
)
def test_a_new_name_that_does_not_resolve_is_refused(host, kind, saved, given):
    host.getent.names = {}
    with pytest.raises(Wrong) as wrong:
        checked(host, kind, given, saved)
    said = str(wrong.value)
    assert said.startswith(f"{given} does not resolve from this host (getent ahosts")
    assert "Check the name for a typo, point its DNS record at this machine" in said
    assert said.isprintable()


@pytest.mark.parametrize(
    ("outcome", "why"),
    [
        (Outcome(2), f"{NAME} does not resolve from this host (getent ahosts "),
        (Outcome(timed_out=True), f"Could not tell whether {NAME} resolves from "),
    ],
)
def test_a_repair_of_the_same_name_only_warns_when_it_does_not_resolve(
    host, outcome, why
):
    # A fault of the DNS must not keep anybody from repairing Sync.
    host.getent.scripted["ahosts"] = [outcome]
    found = checked(host, REPAIR, NAME.upper())
    assert found.value == NAME
    assert found.shown.startswith(f"{NAME}. Warning: {why}")
    assert found.shown.endswith(
        "). Sync has this name already, so the repair can go on, but nobody reaches "
        "the portal until its DNS works"
    )


def collected(host, kind, name, saved=SAVED):
    """The summary for the answer ``name``, given in a file of answers."""
    question, summary = asked(host, kind, saved)
    given = questions.Checked(name, question.check(name).shown)
    return summary({question.id: given})


def test_the_summary_of_an_install_says_what_will_be_changed(host):
    said = collected(host, NEW, NAME, None)
    # A run that was cut short may have started Sync already.
    stops = (
        "- Sync, if it runs already, stops for some minutes. If a job runs then, this "
        "waits until it has ended, for as long as Sync's settings let an update wait: "
        "an hour, if nobody changed that, and two at most."
    )
    assert collected(host, UNFINISHED, NAME) == f"{said}\n{stops}"
    assert said.startswith(f"- The portal's public name: {NAME}, at 203.0.113.7 (ch")
    for named in (
        "Podman",
        "TCP ports 80 and 443 are opened in this server's firewall",
        f"{paths.ACCOUNT} (number 10001)",
        "its keys in /etc/parishkit-sync",
        "swapfile of 1 GB, /swapfile.parishkit-sync, with its line in /etc/fstab, if "
        "this server has no swap",
        "multipathd is turned off, unless a disk uses it",
        "/etc/containers/systemd",
        str(paths.HOST_COMMAND),
        "updater and its timer",
    ):
        assert named in said, named
    assert all(line.startswith("- ") for line in said.splitlines())


def test_the_summary_of_a_repair_warns_that_the_settings_are_missing(host):
    host.fs_unlink(paths.SYNC_YAML)
    line = collected(host, REPAIR, NAME).splitlines()[1]
    assert line.startswith(f"- Warning: {paths.SYNC_YAML} is missing, so this run")
    assert "stop here, put the copy back" in line
    # On a first install there is none yet.
    for kind in (NEW, UNFINISHED):
        assert "Warning" not in collected(host, kind, NAME)


def test_the_summary_of_a_repair_says_what_is_lost_and_what_is_kept(host):
    same = collected(host, REPAIR, NAME)
    assert "is put back. A change that somebody made to one is lost." in same
    assert "Sync may stop for some minutes" in same
    assert "Sync's data and its keys are kept." in same
    assert "its swapfile of 1 GB, /swapfile.parishkit-sync, if this server has no" in (
        same
    )
    assert "the name changes" not in same and "multipathd" not in same
    warned = (
        f"- Warning: the name changes from {NAME}, and that address stops working. Add "
        "the new one to the settings of your sign-in provider (Google or Microsoft) "
        "first, or nobody can sign in."
    )
    for kind in (REPAIR, UNFINISHED):
        assert collected(host, kind, OTHER).splitlines()[1] == warned
        # With no name saved, nothing says that it changes.
        assert "Warning" not in collected(host, kind, NAME, None)
