"""Stewardship's questions, their checks and their summary (tier L, #3655).

The keys are made in memory, new in each run. What each check accepts also
goes through the site's own parser of it.
"""

import base64
import errno
import io
import json
from pathlib import Path, PurePosixPath

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, mlkem, rsa
from hosttools.fakehost import FakeHost
from hosttools.fakeprogram import Outcome, ended
from hosttools.test_supervise import Fake

from parishkit.hosttools import flow, questions
from parishkit.hosttools.questions import Answer, Refused, Wrong
from parishkit.hosttools.supervise import Interrupted, Supervisor
from parishkit.stewardship import backup_sealing, runtime_web
from parishkit.stewardship.accounts.policy_schema import normalized_email
from parishkit.stewardship.deployment import DeploymentProfile, _origin
from parishkit.stewardship.host import install_questions, paths
from parishkit.stewardship.host.install_questions import (
    ADMINISTRATOR,
    BACKUP_KEY,
    CLIENT,
    NAME,
)

REPOSITORY = Path(__file__).resolve().parents[3]
RUNBOOK = "docs/guides/stewardship-backup-runbook.md"
RUNTIME_GUIDE = "docs/guides/stewardship-runtime.md"
ROOT = PurePosixPath("/srv/stewardship")
SITE = "stewardship.example.org"
ADDRESS = "8.8.4.4"
CLIENT_ID = "123456789012-abc.apps.googleusercontent.com"
# One whose first part is 43 characters, the length of a token.
LONG_ID = f"1234567890-{'a1' * 16}.apps.googleusercontent.com"
SECRET = "not-a-real-client-secret"
TWO = {"client_id": CLIENT_ID, "client_secret": SECRET}
CALLBACK = f"https://{SITE}/admin/oauth/callback"
WEB = {"web": {**TWO, "project_id": "example", "redirect_uris": [CALLBACK]}}
SAVED = {"answers": {NAME: SITE, ADMINISTRATOR: "first@example.org"}}
PEM, DER = serialization.Encoding.PEM, serialization.Encoding.DER
SPKI = serialization.PublicFormat.SubjectPublicKeyInfo


def public_pem(private):
    """The public half of a key, as ``openssl`` writes it."""
    return private.public_key().public_bytes(PEM, SPKI)


KEY = public_pem(mlkem.MLKEM1024PrivateKey.generate())


def lines(*addresses):
    """getent's answer for ``addresses``: three lines each, the name on the
    first line of all."""
    kinds = ("STREAM", "DGRAM", "RAW")
    found = [f"{a:<15} {kind:<6} " for a in addresses for kind in kinds]
    found[0] += SITE
    return Outcome(0, "".join(f"{line}\n" for line in found).encode())


NONE = Outcome(install_questions.NO_ENTRY)
# getent's answer about IPv6 for a name that has an IPv4 address alone.
MAPPED = lines(f"::ffff:{ADDRESS}")


class Getent:
    """A fake getent: its answer for IPv4 and the one for IPv6."""

    def __init__(self, four=None, six=MAPPED):
        self.answers = {"ahostsv4": four or lines(ADDRESS), "ahostsv6": six}
        self.calls = []

    def __call__(self, call):
        """The run's supervised lookup."""
        self.calls.append(call)
        program, database, _ = call.argv
        assert program == str(paths.GETENT)
        return ended(self.answers[database], call)


def ask(look=None, saved=None, installed=False, in_place=(), settled=()):
    """The questions by their ids."""
    found = install_questions.asked(
        saved, installed, in_place, ROOT, look or Getent(), settled
    )
    return {question.id: question for question in found}


def check(name, given, look=None):
    """What the check of the question ``name`` makes of ``given``."""
    return ask(look)[name].check(given)


def wrong(name, given, look=None):
    """The reason it gives for refusing ``given``."""
    with pytest.raises(Wrong) as refused:
        check(name, given, look)
    assert str(refused.value).isprintable()
    return str(refused.value)


def dumped(fields):
    """A client file's bytes."""
    return json.dumps(fields).encode()


# The public name.


def test_the_name_is_lowercased_and_its_address_shown():
    getent = Getent()
    found = check(NAME, "Stewardship.Example.ORG", getent)
    assert found.value == SITE
    assert found.shown == (
        f"{SITE}, at {ADDRESS} (check that this is the public address that your "
        "hosting company or router shows for this server)"
    )
    assert [call.argv[1:] for call in getent.calls] == [
        ("ahostsv4", SITE),
        ("ahostsv6", SITE),
    ]
    assert all(0 < call.limit <= 60 for call in getent.calls)


@pytest.mark.parametrize(
    "name",
    [SITE, "a.org", "1-2.xn--p1ai", ".".join(["a" * 63] * 3 + ["b" * 57, "org"])],
)
def test_the_site_takes_every_name_that_is_accepted(name):
    origin = f"https://{check(NAME, name).value}"
    assert _origin(origin, DeploymentProfile.PRODUCTION) == origin


@pytest.mark.parametrize(
    "given",
    [
        *(f"https://{SITE}", f"{SITE}/", "stewardship", "192.0.2.7", "parish.local"),
        # U+212A, whose lowercase is an ASCII k.
        "\u212aparish.example.org",
    ],
)
def test_a_wrong_name_is_told_its_form_and_never_looked_up(given):
    getent = Getent()
    said = wrong(NAME, given, getent)
    assert "give the name alone, such as stewardship.example.org" in said
    assert "no https:// and no slash" in said
    assert getent.calls == []


def test_a_name_without_an_ipv4_address_is_refused():
    said = wrong(NAME, SITE, Getent(NONE))
    assert "its DNS A record may be missing, or this server's DNS may be" in said


@pytest.mark.parametrize(
    ("four", "why"),
    [
        (Outcome(timed_out=True), "did not finish within its limit"),
        (Outcome(1, b"junk"), "getent exited with status 1)"),
        (Outcome(0), "could not be read"),
        (Outcome(0, b"junk\n"), "could not be read"),
        (Outcome(0, b"8.8.4.4 STREAM x\n\n"), "could not be read"),
        (Outcome(0, b"8.8.4.4 STREAM x\n8.8.4"), "could not be read"),
        (Outcome(0, b"2001:4860::1 STREAM x\n"), "could not be read"),
        (Outcome(raises=OSError(errno.ENOENT, "gone")), "could not be run: gone"),
    ],
)
def test_an_ipv4_lookup_with_no_clear_answer_is_refused(four, why):
    said = wrong(NAME, SITE, Getent(four))
    assert "could not be looked up" in said and why in said
    assert "junk" not in said


def test_an_ipv6_address_is_refused_with_the_reason():
    said = wrong(NAME, SITE, Getent(six=lines("2001:4860:4860::8888")))
    assert "cannot use yet. Remove its DNS AAAA record" in said
    assert "the sign-in limits would block them together" in said
    # One beside an IPv4 address in IPv6 form counts too.
    mixed = lines(f"::ffff:{ADDRESS}", "2001:4860:4860::8888")
    assert "AAAA" in wrong(NAME, SITE, Getent(six=mixed))


def test_an_ipv4_address_in_ipv6_form_does_not_count():
    found = check(NAME, SITE, Getent(six=MAPPED))
    assert "Warning" not in found.shown


@pytest.mark.parametrize(
    ("six", "why"),
    [
        (Outcome(timed_out=True), "did not finish within its limit"),
        (Outcome(3), "exited with status 3"),
        (Outcome(0, b"junk\n"), "could not be read"),
        # What a server with no IPv6 of its own gets, whatever the name has.
        (NONE, "this server may have no IPv6 itself"),
    ],
)
def test_an_ipv6_lookup_with_no_clear_answer_is_a_warning(six, why):
    found = check(NAME, SITE, Getent(six=six))
    assert found.value == SITE
    assert "Warning: could not check that it has no IPv6 address (" in found.shown
    assert why in found.shown and "check that it has no AAAA record" in found.shown


@pytest.mark.parametrize("inside", ["10.0.0.5", "100.64.0.1", "0.0.0.0"])
def test_an_address_that_is_not_public_is_a_warning(inside):
    found = check(NAME, SITE, Getent(lines(ADDRESS, inside)))
    assert f"at {ADDRESS}, {inside} (" in found.shown
    assert f"Warning: {inside} is not a public address" in found.shown
    assert "hosts file" not in found.shown


def test_an_address_from_the_hosts_file_is_told_as_one_not_looked_up():
    shown = check(NAME, SITE, Getent(lines("127.0.1.1"))).shown
    assert "Warning: 127.0.1.1 is this server itself, most likely from its" in shown
    assert "DNS record was not checked: look the name up from another" in shown
    assert "not a public address" not in shown
    shown = check(NAME, SITE, Getent(lines("127.0.1.1", "10.0.0.5"))).shown
    assert "127.0.1.1 is this server itself" in shown
    assert "Warning: 10.0.0.5 is not a public address" in shown


def test_an_interrupt_during_a_lookup_is_not_swallowed():
    with pytest.raises(Interrupted):
        check(NAME, SITE, Getent(Outcome(raises=Interrupted(2))))


# The first Administrator.


@pytest.mark.parametrize(
    "given",
    [
        *("First.Last+x@Example.org", "a@b.co", "o'neil/x@mail.example.org"),
        *("x@xn--e1afmkfd.xn--p1ai", "a" * 242 + "@example.org"),
    ],
)
def test_a_plain_address_is_kept_in_lowercase_as_the_site_does(given):
    found = check(ADMINISTRATOR, given)
    assert found.value == found.shown == given.lower() == normalized_email(given)


@pytest.mark.parametrize(
    "given",
    [
        *("first", "first@", "@example.org", "first@example", "a@b@example.org"),
        *("a b@example.org", "a@exam ple.org", ".a@example.org", "a..b@example.org"),
        *('"a b"@example.org', "a@[192.0.2.7]", "First <a@example.org>"),
        *("a@example.o", "a@-a.org", "é@example.org", "\u212a@example.org"),
        "a" * 243 + "@example.org",
    ],
)
def test_any_other_address_is_refused(given):
    assert "not one plain email address" in wrong(ADMINISTRATOR, given)


def test_the_question_says_it_must_be_a_google_account():
    text = ask()[ADMINISTRATOR].text
    assert "must be a Google account, which cannot be checked here" in text


# The Google sign-in client.


@pytest.mark.parametrize(
    ("fields", "redirects"), [(TWO, None), (WEB, (CALLBACK,)), ({"web": TWO}, ())]
)
def test_both_forms_give_the_two_field_file_the_site_reads(fields, redirects):
    found = check(CLIENT, dumped(fields))
    document = found.value.document
    assert json.loads(document) == TWO
    production = DeploymentProfile.PRODUCTION
    assert runtime_web.parse_google_client(document, profile=production) == TWO
    assert found.value.redirects == redirects
    assert found.shown == f"client ID {CLIENT_ID}"
    assert found.hide == (SECRET,)
    assert SECRET not in repr(found) + repr(found.value)


@pytest.mark.parametrize(
    ("given", "why"),
    [
        (b"\xff", "not UTF-8"),
        (b"{", "not whole JSON"),
        (b"[]", "not a JSON object"),
        (b'{"client_id": "a", "client_id": "b"}', "more than once"),
        (dumped({"installed": TWO}), "it is a desktop client: in the Google Cloud"),
        (
            dumped({"type": "service_account", "private_key": "x"}),
            "it is a service account's key, not a client: in the Google Cloud",
        ),
        (dumped({**TWO, "more": 1}), "not the file of a Web application client"),
        (dumped({**WEB, "more": 1}), "not the file of a Web application client"),
        (dumped({"web": []}), "not the file of a Web application client"),
        (dumped({"web": {"client_id": CLIENT_ID}}), "add a new secret to the client"),
        (dumped({**TWO, "client_secret": ""}), "add a new secret to the client"),
        (dumped({**TWO, "client_secret": 7}), "client_secret is missing, empty or not"),
        (dumped({**TWO, "client_id": ""}), "client_id is missing, empty"),
        (dumped({**TWO, "client_id": 7}), "client_id is missing, empty or not text"),
        (dumped({**TWO, "client_id": "a" * 2049}), "more than 2048 characters"),
        (dumped({**TWO, "client_secret": "a b"}), "client_secret has a space"),
        (dumped({**TWO, "client_secret": "a\nb"}), "client_secret has a space"),
        (dumped({**TWO, "client_secret": "a\u2028b"}), "client_secret has a space"),
        (dumped({**TWO, "client_secret": CLIENT_ID[:9]}), "part of its client_id"),
        (runtime_web.LOCAL_OAUTH_DOCUMENT, "local test environment's placeholder"),
    ],
)
def test_any_other_client_file_is_refused(given, why):
    said = wrong(CLIENT, given)
    assert why in said
    assert SECRET not in said and CLIENT_ID not in said


@pytest.mark.parametrize("secret", ["GOCSPX-abcdefgh", "an-older-secret"])
@pytest.mark.parametrize("web", [True, False])
def test_a_client_file_with_its_values_swapped_is_refused_unquoted(secret, web):
    fields = {"client_id": secret, "client_secret": CLIENT_ID}
    said = wrong(CLIENT, dumped({"web": fields} if web else fields))
    assert "client_id and client_secret look swapped" in said
    assert secret not in said and CLIENT_ID not in said
    # A newer secret is known by its start, whatever stands for the ID.
    if secret.startswith("GOCSPX-"):
        fields["client_secret"] = "something-else"
        assert "look swapped" in wrong(CLIENT, dumped(fields))


def test_a_byte_order_mark_before_the_client_file_is_let_by():
    found = check(CLIENT, b"\xef\xbb\xbf" + dumped(TWO))
    assert json.loads(found.value.document) == TWO


def test_the_longest_values_are_accepted_and_an_unusual_id_is_a_warning():
    fields = {"client_id": "a" * 2048, "client_secret": "b" * 2048}
    found = check(CLIENT, dumped(fields))
    assert "Warning: Google's client IDs end in .apps.google" in found.shown
    runtime_web.parse_google_client(
        found.value.document, profile=DeploymentProfile.PRODUCTION
    )


# The backup public key.


def test_a_whole_key_is_kept_as_given_and_named_as_the_runbook_names_it():
    der = mlkem.MLKEM1024PrivateKey.generate().public_key()
    der = der.public_bytes(DER, SPKI)
    assert der[:22] == install_questions.KEY_PREFIX
    assert len(der) == install_questions.KEY_LENGTH
    blanks = b"\n" + KEY.replace(b"\n", b" \t\n") + b"\n"
    for given in (KEY, KEY.replace(b"\n", b"\r\n"), KEY.strip(), blanks):
        found = check(BACKUP_KEY, given)
        site = backup_sealing.parse_public_key(given.decode())
        assert found.value == given
        assert found.shown.startswith(f"fingerprint {site.fingerprint} (check that")


OTHER = public_pem(mlkem.MLKEM768PrivateKey.generate())
RSA = public_pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))
# A key that lost a whole line, and one of the right length whose algorithm
# (the last byte of its identifier) is ML-KEM-768's.
_LINES = KEY.splitlines(keepends=True)
SHORT = b"".join([*_LINES[:-2], _LINES[-1]])
MISNAMED = KEY.replace(b"MIIGMjALBglghkgBZQMEBAMD", b"MIIGMjALBglghkgBZQMEBAID")


@pytest.mark.parametrize(
    ("given", "why"),
    [
        (OTHER, "not an ML-KEM-1024 public key"),
        (RSA, "not an ML-KEM-1024 public key"),
        (SHORT, "not an ML-KEM-1024 public key"),
        (MISNAMED, "not an ML-KEM-1024 public key"),
        (KEY[:1000], "not one whole public key"),
        (KEY.replace(b"MII", b"", 1), "not one whole public key"),
        (KEY.replace(b"\n-----END", b"=\n-----END"), "not one whole public key"),
        (KEY.replace(b"-----\nMII", b"-----\n\nMII"), "not one whole public key"),
        (b"$ cat key\n" + KEY, "not one whole public key"),
        (KEY.replace(b"MII", b"M\xc9I"), "not one whole public key"),
        (b"", "not one whole public key"),
        (KEY + KEY, "more than one key"),
        (KEY + b" " * 4096, "more than 4096 bytes"),
        # First, whatever else is wrong with the file.
        (b"-----BEGIN PRIVATE KEY-----\n" + b"A" * 5000, "holds a PRIVATE key"),
        (KEY + b"-----BEGIN ENCRYPTED PRIVATE KEY-----\n", "holds a PRIVATE key"),
        (b"-----begin rsa private  key-----", "holds a PRIVATE key"),
    ],
    # The keys are new in each run, and a test's name must not be.
    ids=lambda given: "file" if isinstance(given, bytes) else None,
)
def test_any_other_key_file_is_refused_as_the_site_refuses_it(given, why):
    assert why in wrong(BACKUP_KEY, given)
    with pytest.raises(backup_sealing.KeyRefused):
        backup_sealing.parse_public_key(given.decode("latin-1"))


def private_keys():
    """Private keys in DER as openssl writes them: ML-KEM's, RSA's and EC's,
    plain and with a passphrase, and the older form of the last two."""
    pkcs8 = serialization.PrivateFormat.PKCS8
    older = serialization.PrivateFormat.TraditionalOpenSSL
    plain = serialization.NoEncryption()
    locked = serialization.BestAvailableEncryption(b"x")
    ours = mlkem.MLKEM1024PrivateKey.generate()
    others = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
        ec.generate_private_key(ec.SECP256R1()),
    )
    found = [
        k.private_bytes(DER, pkcs8, c) for k in (ours, *others) for c in (plain, locked)
    ]
    return found + [key.private_bytes(DER, older, plain) for key in others]


def test_a_private_key_without_its_label_is_known_too():
    begin, end = install_questions.PEM_BEGIN, install_questions.PEM_END
    for der in private_keys():
        text = base64.encodebytes(der)
        relabelled = f"{begin}\n{text.decode()}{end}\n"
        labelled = relabelled.replace("PUBLIC", "PRIVATE")
        for given in (der, text, relabelled.encode(), labelled.encode("utf-16")):
            said = wrong(BACKUP_KEY, given)
            assert "holds a PRIVATE key" in said and "delete the file" in said


def test_no_public_key_is_taken_for_a_private_one():
    for given in (KEY, OTHER, RSA):
        der = serialization.load_pem_public_key(given).public_bytes(DER, SPKI)
        for form in (given, der, base64.encodebytes(der)):
            assert not install_questions._private(form)


def test_base64_that_is_not_canonical_is_refused():
    # Two texts of the same two bytes: only the first is how they are written.
    # (An ML-KEM-1024 key's length leaves no such spare bits.)
    begin, end = install_questions.PEM_BEGIN, install_questions.PEM_END
    assert install_questions._pem(f"{begin}\nQUI=\n{end}".encode()) == b"AB"
    assert install_questions._pem(f"{begin}\nQUJ=\n{end}".encode()) is None


def test_the_steps_for_making_a_pair_are_the_runbooks():
    missing = ask()[BACKUP_KEY].missing
    runbook = guide(RUNBOOK, install_questions.RUNBOOK)
    commands = (
        install_questions.MAKE_PAIR,
        install_questions.KEY_SIZE,
        install_questions.FINGERPRINT,
    )
    for command in commands:
        assert f"```sh\n{command}\n```" in runbook
        assert f"   {command}\n" in missing
    assert "It must print `172`" in runbook and "It must print 172." in missing
    for section in ("Making the pair", "Installing the public key"):
        assert f"### {section}\n" in runbook
    assert "### Replacing the key\n" in runbook
    for words in ("never on this server", "Git Bash on Windows", "no key was made"):
        assert words in missing
    assert "out of any cloud folder" in missing and "second trusted person" in missing


def guide(path, title):
    """The text of the guide at ``path``, which must have the ``title`` and
    the address that messages give it ("the ... (https://...)")."""
    text = (REPOSITORY / path).read_text(encoding="utf-8")
    title, _, address = title.partition(" (")
    assert text.startswith(f"# {title.removeprefix('the ')}\n")
    assert address == f"https://github.com/epiphany40223/parishkit/blob/main/{path})"
    return text


def test_a_missing_key_of_an_installed_server_is_to_be_given_again():
    missing = ask(saved=SAVED, installed=True)[BACKUP_KEY].missing
    assert "Give it the same key again, not a new one" in missing
    assert f"   {install_questions.MAKE_PUBLIC}\n" in missing
    assert install_questions.MAKE_PAIR not in missing


def test_enter_is_offered_only_with_no_key_in_place():
    offer = "(press Enter if you have none, to see what to do)"
    assert offer in ask()[BACKUP_KEY].text
    assert offer not in ask(in_place=(BACKUP_KEY,))[BACKUP_KEY].text


def test_the_way_back_for_administrators_who_cannot_sign_in_exists():
    fixed = ask(saved=SAVED, installed=True)[ADMINISTRATOR].fixed
    runtime = guide(RUNTIME_GUIDE, install_questions.RUNTIME_GUIDE)
    assert "if nobody can sign in there" in fixed
    section = runtime.partition("\n## Offline work and upgrade boundary\n")[2]
    assert '"Offline work and upgrade boundary"' in fixed
    assert "recover-admin" in fixed and "`recover-admin`" in section


# What may change, and where each file is kept.


def test_on_a_new_server_nothing_is_fixed():
    found = ask()
    assert list(found) == [NAME, ADMINISTRATOR, CLIENT, BACKUP_KEY]
    assert [q.fixed for q in found.values()] == [None] * 4
    assert [q.default for q in found.values()] == [None] * 4
    assert [q.secret for q in found.values()] == [False, False, True, False]
    assert found[CLIENT].destination == ROOT / "credentials/google_oauth/credential"
    assert found[BACKUP_KEY].destination == ROOT / "credentials/backup_data/credential"
    assert found[CLIENT].in_place is found[BACKUP_KEY].in_place is None
    # An unfinished install shows what was saved, and may change it all.
    found = ask(saved=SAVED, in_place=(BACKUP_KEY,))
    assert (found[NAME].default, found[ADMINISTRATOR].default) == (
        SITE,
        "first@example.org",
    )
    assert found[BACKUP_KEY].in_place is not None
    assert [q.fixed for q in found.values()] == [None] * 4


def test_on_an_installed_server_only_the_client_may_change():
    found = ask(saved=SAVED, installed=True, in_place=(CLIENT, BACKUP_KEY))
    assert found[CLIENT].fixed is None and found[CLIENT].in_place is not None
    assert "links already sent" in found[NAME].fixed
    assert "Admin portal" in found[ADMINISTRATOR].fixed
    assert '"Replacing the key" in the Steward' in found[BACKUP_KEY].fixed
    assert '"Installing the public key" there' in found[BACKUP_KEY].fixed
    # The same answer given again is no change; the key's is compared with the
    # file in place.
    assert found[NAME].same("Stewardship.Example.ORG")
    assert found[ADMINISTRATOR].same("First@Example.org")
    assert not found[NAME].same("other.example.org")
    assert not found[ADMINISTRATOR].same("second@example.org")
    assert not found[BACKUP_KEY].same(KEY)
    # A key file that is missing there is asked for: that is its repair.
    found = ask(saved=SAVED, installed=True)
    assert found[BACKUP_KEY].fixed is None


@pytest.mark.parametrize(
    "saved",
    [None, {"answers": {NAME: SITE}}, {"answers": {**SAVED["answers"], NAME: {}}}],
)
def test_an_installed_server_without_its_fixed_answers_is_refused(saved):
    with pytest.raises(Refused, match="Nothing was changed"):
        ask(saved=saved, installed=True)


def test_an_unfinished_install_keeps_only_the_answers_it_has_used_for_good():
    found = ask(saved=SAVED, settled=(NAME,))
    assert "were made for it" in found[NAME].fixed and found[NAME].default == SITE
    assert [q.fixed for q in found.values()][1:] == [None] * 3
    # The key is still a new one, not one that backups were made for.
    assert found[BACKUP_KEY].missing == install_questions.NO_KEY
    found = ask(saved=SAVED, settled=(NAME, ADMINISTRATOR))
    # There may be no Admin portal yet to change it in.
    fixed = found[ADMINISTRATOR].fixed
    assert "finish the installation, then add the right one" in fixed
    assert "recover-admin" in fixed and "Admin portal" not in fixed
    # What it has used must be there; what it has not may be asked for.
    ask(saved={"answers": {NAME: SITE}}, settled=(NAME,))
    address = r"its first Administrator's address \(first_administrator\)"
    with pytest.raises(Refused, match=f"no longer holds {address}, which"):
        ask(saved={"answers": {NAME: SITE}}, settled=(NAME, ADMINISTRATOR))
    both = rf"no longer holds its public name \(public_name\) and {address}"
    with pytest.raises(Refused, match=both):
        ask(settled=(ADMINISTRATOR, NAME))


# The summary.


def settled(client, name=SITE):
    """Settled answers with this client file's."""
    found = check(CLIENT, client) if client else None
    return {
        NAME: Answer(name, "the name's words"),
        ADMINISTRATOR: Answer("a@b.org", "a@b.org"),
        CLIENT: Answer(found and found.value, found.shown if found else "in place"),
        BACKUP_KEY: Answer(KEY, "the key's words"),
    }


def test_the_summary_shows_each_answer_and_nothing_secret():
    said = install_questions.summary(settled(dumped(WEB)))
    for words in ("the name's words", "a@b.org", CLIENT_ID, "the key's words"):
        assert words in said
    assert "Warning" not in said and SECRET not in said
    # True on a new server and on an installed one.
    assert said.startswith("Stewardship will use:\n")


@pytest.mark.parametrize(
    ("client", "warned"),
    [
        (dumped(WEB), True),
        (dumped({"web": TWO}), True),
        (dumped({"web": {**TWO, "redirect_uris": "https://x"}}), True),
        # A two-field file lists none, and one in place was not read.
        (dumped(TWO), False),
        (None, False),
    ],
)
def test_a_download_without_the_sites_redirect_address_is_warned_about(client, warned):
    said = install_questions.summary(settled(client, "other.example.org"))
    address = "https://other.example.org/admin/oauth/callback"
    assert (f"does not list the redirect address {address}." in said) is warned
    assert ("add it under the client's Authorized redirect URIs" in said) is warned


def test_the_redirect_address_is_the_sites_own():
    source = REPOSITORY / "src/parishkit/stewardship/smoke.py"
    source = source.read_text(encoding="utf-8")
    path = paths.oauth_callback(SITE).removeprefix(f"https://{SITE}")
    assert f'"{path}"' in source


# The whole set, asked and saved by the shared questions.


class Install(flow.Run):
    """A run that asks Stewardship's questions, confirms and saves."""

    REFUSALS = (*flow.Run.REFUSALS, Refused)

    def go(self):
        """The install run's order."""
        found = install_questions.asked(None, False, (), ROOT, self.plain_run)
        self.answers = questions.collect(self, found, None, True)
        questions.confirm(
            self, install_questions.summary(self.answers), "Go on?", False
        )
        questions.save(self, paths.FILES, found, self.answers, None)
        return 0


BAD_ID = {"web": {**TWO, "client_id": "a b"}}
SWAPPED = {"client_id": SECRET, "client_secret": CLIENT_ID}


@pytest.mark.parametrize("indent", [None, 2])
@pytest.mark.parametrize("fields", [WEB, BAD_ID, SWAPPED], ids=["good", "id", "swap"])
def test_the_client_secret_is_in_no_message_log_or_saved_file(fields, indent):
    good = fields is WEB
    host = FakeHost()
    getent = Getent()
    host.programs[str(paths.GETENT)] = lambda argv, call: getent(call)
    for directory in ("/run", "/var", "/var/lib", "/var/log", "/root"):
        host.plant_dir(directory)
    host.plant("/root/client.json", json.dumps(fields, indent=indent).encode())
    host.plant("/root/key.pub", KEY)
    files = ["/root/client.json"] * (1 if good else 3)
    host.answers = [SITE, "First@example.org", *files, "/root/key.pub", "y"]
    out, errors = io.StringIO(), io.StringIO()
    launcher = ("/usr/bin/python3", "-IS", "/root/installer")
    supervisor = Supervisor(Fake(), None, held=())
    run = Install(paths.LAYOUT, host, supervisor, launcher, terminal=out, errors=errors)
    assert run.perform() == (0 if good else 1)
    saved = host.read(paths.FILES.answers)
    log = host.read(paths.UPDATE_LOG).decode()
    everything = out.getvalue() + errors.getvalue() + log + repr(host.calls)
    everything += repr(getattr(run, "answers", None)) + repr(saved)
    assert SECRET not in everything
    # And the scrubber knows it, whatever a later message holds.
    if good:
        assert run.out.scrub(f"x {SECRET} y").find(SECRET) == -1
        assert json.loads(saved)["answers"][ADMINISTRATOR] == "first@example.org"
        assert f"- Google sign-in client: client ID {CLIENT_ID}\n" in out.getvalue()
        assert LONG_ID in run.out.scrub(f"client ID {LONG_ID}.")
    else:
        assert saved is None
