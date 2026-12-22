"""Stewardship's questions to whoever installs it, their checks and their
summary (host-tooling spec, Stewardship, #3655).

``asked`` gives the four ``Question``s for the shared
``hosttools.questions``, which asks them, saves the answers and keeps the
client secret out of every message; ``summary`` shows the answers. This
module writes nothing: the only programs it runs are two lookups of the
public name, through the lookup it is given.

The site checks each value again with parsers of its own, which this
package may not import. Every check here is at least as strict, and the
tests pass what it accepts through the site's. The one exception is the
backup key's numbers, which only the release image can check
(``backup-key-check``, during set-up).
"""

import base64
import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass, field

from parishkit.hosttools import names
from parishkit.hosttools.jsondata import parsed
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.questions import UNCHANGED, Checked, Question, Refused, Wrong
from parishkit.hosttools.supervise import Call, Result, program_answer

from . import docker, paths

# The questions' ids, in the order they are asked.
NAME, ADMINISTRATOR = "public_name", "first_administrator"
CLIENT, BACKUP_KEY = "google_oauth", "backup_key"

# A lookup's limit and its grace, in seconds: a resolver that does not
# answer must not hold the questions up for long.
LIMIT, GRACE = 30, 5.0
CALLS = {"addresses": (str(paths.GETENT), "ahostsv<family>", "<host>")}
# getent's documented status for a name it has nothing for.
NO_ENTRY = 2
# A line of ``getent ahostsv4 NAME``: an address, the kind of socket, and
# the canonical name, which only the first line has.
AHOSTS = re.compile(r"(\S+) +(?:STREAM|DGRAM|RAW)(?: +\S*)?")

# A plain address in lowercase: a dotted local part, then a domain of two
# labels or more, of the characters and lengths Django's own check admits.
EMAIL_LIMIT = 254
EMAIL = re.compile(
    r"[a-z0-9/!#$%&'*+=?^_`{}|~-]+(?:\.[a-z0-9/!#$%&'*+=?^_`{}|~-]+)*"
    r"@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:[a-z]{2,63}|xn--[a-z0-9]{1,59})"
)

# The two fields of the client file the site reads, and the most
# characters of each.
FIELDS = ("client_id", "client_secret")
VALUE_LIMIT = 2048
# The local test environment's placeholder, by its client ID.
PLACEHOLDER = "local-environment-sentinel.invalid"
# How Google's client IDs end and its newer secrets start.
USUAL_ID, USUAL_SECRET = ".apps.googleusercontent.com", "GOCSPX-"
MAKE_WEB = (
    "in the Google Cloud console, under Google Auth Platform, Clients, create a "
    "client of the type Web application, then download its file"
)
DOWNLOAD = "download the client's file again from the Google Cloud console"

# An ML-KEM-1024 public key (a SubjectPublicKeyInfo in DER): its fixed
# first bytes, which hold its lengths and its algorithm, and its length.
KEY_LIMIT = 4096
KEY_PREFIX = bytes.fromhex("30820632300b06096086480165030404030382062100")
KEY_LENGTH = 1590
PRIVATE = re.compile(rb"PRIVATE\s+KEY", re.IGNORECASE)
# How the common private keys start in DER, which no public key does: a
# sequence whose first element is the number 0 or 1 (PKCS#8, RSA's and EC's
# own forms), or a password's algorithm (PKCS#5, an encrypted PKCS#8 key).
PRIVATE_DER = re.compile(
    rb"\x30(?:[\x00-\x7f]|\x81.|\x82..)"
    rb"(?:\x02\x01[\x00\x01]|\x30.\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x05)",
    re.DOTALL,
)
PEM_BEGIN, PEM_END = "-----BEGIN PUBLIC KEY-----", "-----END PUBLIC KEY-----"

# The guides by their titles and addresses: a path would mean nothing on a
# server.
GUIDES = "https://github.com/epiphany40223/parishkit/blob/main/docs/guides/"
RUNBOOK = f"the Stewardship backup runbook ({GUIDES}stewardship-backup-runbook.md)"
RUNTIME_GUIDE = (
    f"the Stewardship runtime operator guide ({GUIDES}stewardship-runtime.md)"
)
# The runbook's own commands, character for character (a test holds them
# equal). A Mac's name Homebrew's openssl, so they are left to the runbook.
MAKE_PUBLIC = (
    "openssl pkey -in stewardship-backup.key -pubout -out stewardship-backup.pub"
)
MAKE_PAIR = (
    "cd && (umask 077 && mkdir stewardship-backup-key-YYYY-MM-DD) && "
    "cd stewardship-backup-key-YYYY-MM-DD && (umask 077 && set -C && "
    "openssl genpkey -algorithm ML-KEM-1024 -provparam "
    f"ml-kem.output_formats=seed-only > stewardship-backup.key) && {MAKE_PUBLIC}"
)
KEY_SIZE = "wc -c stewardship-backup.key"
FINGERPRINT = (
    "openssl pkey -pubin -in stewardship-backup.pub -outform DER | "
    "openssl dgst -sha256 -r | cut -c1-16"
)
NO_KEY = f"""\
Stewardship needs a backup public key. Make the pair on another computer, never on \
this server, because whoever has the private key can read every backup:
1. Use a computer with OpenSSL 3.5 or newer ("openssl version" says which), in a \
terminal on Linux or in Git Bash on Windows. On a Mac, or to protect the key with a \
passphrase, use the commands under "Making the pair" in {RUNBOOK} instead of these.
2. Make the pair, with today's date in place of YYYY-MM-DD both times:
   {MAKE_PAIR}
   It prints nothing when it works. If it prints an error, no key was made: put that \
right, add -2 to the folder's name in both places and run it again.
3. Check the private key's size:
   {KEY_SIZE}
   It must print 172. With any other number the key cannot be used: make a new pair, \
with -2 added to the folder's name in both places.
4. Write down the key's fingerprint:
   {FINGERPRINT}
5. Keep stewardship-backup.key in two safe places away from this server and out of \
any cloud folder, and give a copy, with its fingerprint, to a second trusted person. \
Without it, no backup can be read.
6. Copy only stewardship-backup.pub to this server, run the installer again, and \
give the full path of that file."""
# On an installed server whose key file is gone: a new pair there would
# leave the old backups to a key that nobody may think to keep.
KEY_LOST = f"""\
This server's copy of the backup public key is missing. Give it the same key again, \
not a new one, since the backups made so far need that key's private half:
1. Find stewardship-backup.pub where the pair is kept. If only that file is lost, \
make it again beside stewardship-backup.key, on the computer that has it (on a Mac, \
with Homebrew's openssl):
   {MAKE_PUBLIC}
2. Copy only stewardship-backup.pub to this server, run the installer again, and \
give the full path of that file. Its fingerprint must be the one written down when \
the pair was made.
Only if the private key is lost too, make a new pair, as "Making the pair" in \
{RUNBOOK} says."""

NAME_FIXED = (
    "the public name cannot be changed here once Stewardship is installed, "
    "since links already sent and the Google sign-in use it"
)
# In a first install that did not finish.
NAME_BEGUN = (
    "the public name cannot be changed any more, since the site's files on this "
    "server were made for it; if it is wrong, ask for help before you go on"
)
RECOVER = (
    'recover-admin command, as "Offline work and upgrade boundary" in '
    f"{RUNTIME_GUIDE} says"
)
ADMINISTRATOR_BEGUN = (
    "the site has already recorded this address as its first Administrator; if it "
    f"is wrong, finish the installation, then add the right one with the {RECOVER}"
)
ADMINISTRATOR_FIXED = (
    "once Stewardship is installed, Administrators are changed in its Admin "
    "portal, on the Users page; if nobody can sign in there, add one with the "
    f"{RECOVER}"
)
KEY_FIXED = (
    "once Stewardship is installed, its backup key is changed only as "
    f'"Replacing the key" in {RUNBOOK} says, and a damaged key file is put right '
    'as "Installing the public key" there says'
)


@dataclass(frozen=True)
class Client:
    """A Google sign-in client: its ID, the two-field file the site reads
    (``document``, which holds the secret), and the redirect addresses the
    given file lists, None if it is a two-field file, which lists none."""

    client_id: str
    document: bytes = field(repr=False)
    redirects: object = None


def asked(saved, installed, in_place, root, look, settled=(), key_there=None):
    """The four questions, in order.

    ``saved`` is the whole of what ``questions.load`` returned, None with no
    file; ``installed`` whether Stewardship is installed; ``in_place`` the
    ids of the file questions whose file the product has; ``root`` its
    runtime root. ``look`` makes one supervised lookup (as
    ``flow.Run.plain_run`` does). The checks call it while the questions are
    asked, after this returns, so it must work for as long as that takes.
    ``settled`` are the ids of the text answers that a first install which
    did not finish has already used for good (``install_setup.settled``).
    ``key_there`` is the content of the backup key's file in place, which
    an installed server's is compared with.

    On an installed server only the Google client may change. Saved
    answers that lack one that may not change are ``Refused``, to be
    told as any refusal: asking would let it change. A backup key file that
    is missing there is asked for, since the runbook's repair is to install
    it again.
    """
    answers = (saved or {}).get("answers", {})
    texts = {
        name: answers[name] if isinstance(answers.get(name), str) else None
        for name in (NAME, ADMINISTRATOR)
    }
    fixed = {NAME: NAME_BEGUN, ADMINISTRATOR: ADMINISTRATOR_BEGUN}
    fixed = {name: fixed[name] for name in settled}
    if installed:
        fixed = {NAME: NAME_FIXED, ADMINISTRATOR: ADMINISTRATOR_FIXED}
    said = {
        NAME: "its public name",
        ADMINISTRATOR: "its first Administrator's address",
    }
    lost = [name for name in said if name in fixed and texts[name] is None]
    if lost:
        words = " and ".join(f"{said[name]} ({name})" for name in lost)
        raise Refused(
            f"{paths.FILES.answers} no longer holds {words}, which Stewardship on "
            "this server already uses, so it cannot be changed here. "
            f"{UNCHANGED} Put that file right, then run this again."
        )

    def file(name, target):
        """What the shared questions need of a file question."""
        here = "the file already in place" if name in in_place else None
        kept = root / "credentials" / target / "credential"
        return {"file": True, "in_place": here, "destination": kept}

    def same(name):
        """What tells that a text is the saved one, which its check saved in
        lowercase: the same command must work again on an installed server."""
        return lambda given: given.lower() == texts[name].lower()

    key = file(BACKUP_KEY, "backup_data")
    path = "Full path, on this server, of the"
    none = (
        "" if key["in_place"] else " (press Enter if you have none, to see what to do)"
    )
    return (
        Question(
            NAME,
            "the public name",
            "The site's public name, such as stewardship.example.org",
            lambda given: _name(given, look),
            default=texts[NAME],
            fixed=fixed.get(NAME),
            same=same(NAME),
        ),
        Question(
            ADMINISTRATOR,
            "the first Administrator's address",
            "The first Administrator's email address (it must be a Google "
            "account, which cannot be checked here)",
            _administrator,
            default=texts[ADMINISTRATOR],
            fixed=fixed.get(ADMINISTRATOR),
            same=same(ADMINISTRATOR),
        ),
        Question(
            CLIENT,
            "the Google sign-in client",
            f"{path} Google sign-in client's file (the JSON file downloaded from "
            "the Google Cloud console)",
            _client,
            secret=True,
            **file(CLIENT, "google_oauth"),
        ),
        Question(
            BACKUP_KEY,
            "the backup public key",
            f"{path} backup public key's file, stewardship-backup.pub{none}",
            _backup_key,
            missing=KEY_LOST if installed else NO_KEY,
            fixed=KEY_FIXED if installed and key["in_place"] else None,
            # It may come with other line ends.
            same=lambda given: given.split() == (key_there or b"").split(),
            **key,
        ),
    )


def summary(answers):
    """The settled ``answers`` (all four, as ``questions.collect`` returns
    them) as lines to show before the confirmation (``questions.confirm``).
    A downloaded client file that does not list the site's own redirect
    address is warned about here alone, where the name is known."""
    lines = [
        "Stewardship will use:",
        f"- Public name: {answers[NAME].shown}",
        f"- First Administrator: {answers[ADMINISTRATOR].shown}",
        f"- Google sign-in client: {answers[CLIENT].shown}",
        f"- Backup public key: {answers[BACKUP_KEY].shown}",
    ]
    # None for a file kept in place, which was not read.
    client = answers[CLIENT].value
    callback = paths.oauth_callback(answers[NAME].value)
    if client and client.redirects is not None and callback not in client.redirects:
        lines.append(
            "Warning: the Google client's file does not list the redirect address "
            f"{shown(callback, len(callback))}. Without it, nobody can sign in to "
            "the Admin portal. In the Google Cloud console, add it under the "
            "client's Authorized redirect URIs, unless you have done so since the "
            "file was downloaded."
        )
    return "\n".join(lines)


def _name(given, look):
    """The public name: its form, then its addresses. It must have an IPv4
    address and no IPv6 one. The address is shown, never compared with the
    server's own, which a server behind a router does not know.

    ``getent ahostsv6`` should give a name's IPv4 addresses, in IPv6 form,
    when it has no IPv6 one, and may find nothing on a server that has no
    IPv6 itself, so finding nothing proves nothing (to confirm on Ubuntu)."""
    name = given.lower()
    if not given.isascii() or not names.public(name):
        raise Wrong(
            f"it is not a public DNS name ({names.RULE}): give the name alone, "
            "such as stewardship.example.org, with no https:// and no slash"
        )
    found, why = _addresses(look, name, 4)
    if why:
        raise Wrong(f"its IPv4 address could not be looked up ({why})")
    if not found:
        raise Wrong(
            "no IPv4 address was found for it: its DNS A record may be missing, "
            "or this server's DNS may be failing"
        )
    six, unclear = _addresses(look, name, 6)
    if any(address.ipv4_mapped is None for address in six):
        raise Wrong(
            "it has an IPv6 address, which Stewardship cannot use yet. Remove its "
            "DNS AAAA record, and any IPv6 line for it in this server's hosts "
            "file. Otherwise all IPv6 visitors would seem to be one, and the "
            "sign-in limits would block them together"
        )
    listed = ", ".join(map(str, found))
    said = (
        f"{name}, at {listed} (check that this is the public address that your "
        "hosting company or router shows for this server)"
    )
    inside = [address for address in found if not address.is_global]
    if own := ", ".join(str(address) for address in inside if address.is_loopback):
        said += (
            f". Warning: {own} is this server itself, most likely from its hosts "
            "file, so the name's DNS record was not checked: look the name up from "
            "another computer"
        )
    if inside := ", ".join(str(each) for each in inside if not each.is_loopback):
        said += (
            f". Warning: {inside} is not a public address, so visitors from the "
            "Internet cannot reach it"
        )
    if not six:
        said += (
            ". Warning: could not check that it has no IPv6 address "
            f"({unclear or 'this server may have no IPv6 itself'}). It must have "
            "none: where you manage its DNS, check that it has no AAAA record"
        )
    return Checked(name, said)


def _addresses(look, name, version):
    """The distinct addresses of ``name`` of one IP ``version``, and why
    there is no clear answer, or None. ``getent`` gives one status for a
    name with none and for a resolver that failed: no addresses. What it
    wrote is never said, being the resolver's words."""
    fields = {"family": str(version), "host": name}
    argv = docker.argv("addresses", CALLS, **fields)
    try:
        result = look(Call(f"looking up {name} (IPv{version})", argv, LIMIT, GRACE))
    except OSError as error:
        return [], f"getent could not be run: {reason(error)}"
    status, said = program_answer(Result(result.ended, None), "getent")
    if status == NO_ENTRY:
        return [], None
    if status != 0:
        return [], said
    *lines, rest = (result.output or b"").decode("utf-8", "replace").split("\n")
    found = []
    for line in lines:
        match = AHOSTS.fullmatch(line)
        try:
            found.append(ipaddress.ip_address(match[1] if match else ""))
        except ValueError:
            rest = line or "an empty line"
    if rest or not found or any(address.version != version for address in found):
        return [], "getent's answer could not be read"
    return list(dict.fromkeys(found)), None


def _administrator(given):
    """The first Administrator's address, in lowercase. Whether it is a
    Google account cannot be known here, so the question says it must be."""
    address = given.lower()
    if (
        not given.isascii()
        or len(address) > EMAIL_LIMIT
        or not EMAIL.fullmatch(address)
    ):
        raise Wrong(
            "it is not one plain email address, such as name@example.org, of at "
            f"most {EMAIL_LIMIT} characters"
        )
    return Checked(address, address)


def _client(given):
    """The Google sign-in client, from the file Google downloads (both
    fields under ``web``) or the two-field file the site reads. No message
    quotes the file but for the client ID, once it is known to be one. The
    output hides any other word of 43 characters in it (``paths.TOKEN``)."""
    try:
        # Windows programs may put a byte-order mark first.
        fields = parsed(given.removeprefix(b"\xef\xbb\xbf"), lambda found: None)
    except ValueError as error:
        raise Wrong(str(error)) from None
    if not isinstance(fields, dict):
        raise Wrong("it is not a JSON object")
    if "installed" in fields:
        raise Wrong(f"it is a desktop client: {MAKE_WEB}")
    if fields.get("type") == "service_account":
        raise Wrong(f"it is a service account's key, not a client: {MAKE_WEB}")
    redirects = None
    if set(fields) == {"web"} and isinstance(fields["web"], dict):
        fields = fields["web"]
        listed = fields.get("redirect_uris")
        redirects = tuple(listed) if isinstance(listed, list) else ()
    elif set(fields) != set(FIELDS):
        raise Wrong(f"it is not the file of a Web application client: {DOWNLOAD}")
    for name in FIELDS:
        if name == "client_secret" and not fields.get(name):
            raise Wrong(
                "its client_secret is missing or empty: Google gives it only when it "
                "is created, so add a new secret to the client in the Google Cloud "
                "console, then download the file"
            )
        if problem := _value_problem(fields.get(name)):
            raise Wrong(f"its {name} {problem}")
    client_id, secret = (fields[name] for name in FIELDS)
    # Before anything shows the ID, which is then the secret.
    if secret.endswith(USUAL_ID) or client_id.startswith(USUAL_SECRET):
        raise Wrong(
            "its client_id and client_secret look swapped: exchange the two values"
        )
    if client_id == PLACEHOLDER:
        raise Wrong("it is the local test environment's placeholder, not a client")
    said = f"client ID {client_id}"
    if not client_id.endswith(USUAL_ID):
        said += f". Warning: Google's client IDs end in {USUAL_ID}, and this does not"
    # The output hides the secret wherever it stands, so it cannot be a part
    # of what is shown.
    if secret in said:
        raise Wrong(
            f"its client_secret is too short, or is part of its client_id: {DOWNLOAD}"
        )
    document = json.dumps({"client_id": client_id, "client_secret": secret}) + "\n"
    return Checked(Client(client_id, document.encode(), redirects), said, (secret,))


def _value_problem(value):
    """What is wrong with one of the client's two values, or None."""
    if not isinstance(value, str) or not value:
        return "is missing, empty or not text"
    if len(value) > VALUE_LIMIT:
        return f"has more than {VALUE_LIMIT} characters"
    if " " in value or not value.isprintable():
        return "has a space or a control character in it"
    return None


def _backup_key(given):
    """The backup public key: one ``PUBLIC KEY`` block that holds an
    ML-KEM-1024 key, by its form alone. It is kept as it was given, and
    named by the fingerprint the runbook's command prints, which is of the
    decoded key and not of the file."""
    if _private(given):
        raise Wrong(
            "it holds a PRIVATE key, which must never be on this server. Anyone "
            "who has seen this server's files could read the backups made for "
            "that key, so delete the file from this server and make a new pair, "
            f'as "Making the pair" in {RUNBOOK} says'
        )
    # Two keys are more than the limit too, so they are told first.
    if given.count(b"-----BEGIN ") > 1:
        raise Wrong("it holds more than one key: give a file with one public key")
    if len(given) > KEY_LIMIT:
        raise Wrong(f"it holds more than {KEY_LIMIT} bytes, too many for a public key")
    der = _pem(given)
    if der is None:
        raise Wrong(
            f"it is not one whole public key, from {PEM_BEGIN} to {PEM_END} and "
            "nothing else"
        )
    if len(der) != KEY_LENGTH or not der.startswith(KEY_PREFIX):
        raise Wrong(
            "it is not an ML-KEM-1024 public key, the only kind backups use: make "
            f'the pair as "Making the pair" in {RUNBOOK} says'
        )
    fingerprint = hashlib.sha256(der).hexdigest()[:16]
    return Checked(
        given,
        f"fingerprint {fingerprint} (check that it is the one written down when "
        "the pair was made)",
    )


def _private(given):
    """Whether the file holds a private key: one with its label, or one that
    lost it or has a public key's (``PRIVATE_DER``), in base64 or not. A
    copy in UTF-16 has a zero byte beside each character. A raw key, with
    no such start, cannot be told from other bytes."""
    text = given.replace(b"\0", b"")
    start = re.sub(rb"-----[^-]*-----|[^A-Za-z0-9/+]", b"", text)[:40]
    der = base64.b64decode(start[: len(start) // 4 * 4])
    return bool(
        PRIVATE.search(text) or PRIVATE_DER.match(given) or PRIVATE_DER.match(der)
    )


def _pem(given):
    """The bytes in the one ``PUBLIC KEY`` block that is all of ``given``,
    or None. As the site reads it: any line ends, blanks at a line's ends
    dropped, and strict base64 with no empty line."""
    try:
        text = given.decode("ascii").replace("\r\n", "\n").replace("\r", "\n")
        first, *body, last = [line.strip(" \t") for line in text.strip().split("\n")]
        der = base64.b64decode("".join(body), validate=True)
    except ValueError:
        return None
    whole = (first, last) == (PEM_BEGIN, PEM_END) and all(body)
    # Another encoding of the same bytes is refused too, as the site does:
    # some versions of Python let a "=" too many by.
    return der if whole and base64.b64encode(der).decode() == "".join(body) else None
