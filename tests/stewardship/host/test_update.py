"""``parishkit-stewardship-update --check`` against the fake host (tier L).

Every network answer is the fake curl's (GitHub's list of releases, each
release's ``release.json`` and bundle, cosign's download) and every
verification the fake cosign's, so each refusal is shown here with
nothing reaching a server. Each run goes through the tool's own ``main``
and the shared entry point (``updater.main``, whose grammar
``tests/hosttools/test_updater.py`` tests), over the fake host in place
of the real machine. The release list, the records and the
bundles are built per test; a record is written as release.yml writes
one (tools/ci/release_record.py's fields). The slice's risks are each a
test: a good signature of the wrong tag, of Sync's workflow and of
another repository, a record changed after it was signed, and an image
signed by nobody.
"""

import contextlib
import hashlib
import io
import json
import re
import secrets
import sys

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.imports import SOURCE
from hosttools.neutral import within_a_word
from hosttools.test_supervise import Fake
from hosttools.test_updater import Holding

from parishkit.hosttools import (
    cosign,
    flow,
    hooks,
    layout,
    locks,
    output,
    releases,
    resolve,
    selfupdate,
    statefiles,
    updater,
)
from parishkit.hosttools.layout import SERVER_LOCK
from parishkit.hosttools.output import EVENT_KEYS
from parishkit.hosttools.supervise import Supervisor
from parishkit.stewardship.host import docker, paths, programs, release, update

from .fakedocker import SCHEMA
from .stewardshiphost import StewardshipHost

RUNNING = "1.50.0"
# The updater an update run is (``started``): the newest release the
# tests install, so it updates itself to none of them; and the options of
# such a run.
UPDATES = "1.62.0"
RUNS = {"--now", "--timer", "--resume", "--record-running"}
SYSLOG = 102
PIN = hashlib.sha256(fakecosign.BINARY).hexdigest()
COSIGN_URL = release.PINNED.url("amd64")
REPOSITORY = "ghcr.io/epiphany40223/parishkit/stewardship"
CADDY = "caddy:2.10.2@sha256:" + "a" * 64
POSTGRES = "postgres:18.1@sha256:" + "b" * 64
VALKEY = "valkey/valkey:8.1@sha256:" + "d" * 64
NEVER = "https://other.example/never"
TOOL = "/usr/local/sbin/parishkit-stewardship-update"
# What every check says first.
ASSUMES = (
    "This check assumes Stewardship 1.50.0 runs: it is this updater's own "
    "release, and the check does not read the release the host runs."
)


def image(version):
    """Release ``version``'s image by its digest, one per version."""
    return f"{REPOSITORY}@sha256:{hashlib.sha256(version.encode()).hexdigest()}"


def entry(version, tag=None, draft=False, prerelease=False):
    """One release on GitHub's list."""
    return {
        "tag_name": tag or f"stewardship-v{version}",
        "draft": draft,
        "prerelease": prerelease,
        "published_at": None if draft else "2026-12-01T12:00:00Z",
        "body": "Release notes.",
    }


def listing(*entries):
    """A page of GitHub's list of releases, newest first as GitHub lists."""
    return json.dumps(list(entries)).encode()


def record(release_of, min_from="1.0.0", prerequisites=(), **fields):
    """A ``release.json`` as release.yml writes one, ``fields`` more or in
    place (None removes one)."""
    content = {
        "product": "stewardship",
        "version": release_of,
        "stewardship_image": image(release_of),
        "postgres_image": POSTGRES,
        "valkey_image": VALKEY,
        "caddy_image": CADDY,
        "upgrade": {
            "min_from_version": min_from,
            "manual_prerequisites": list(prerequisites),
        },
    }
    content.update(fields)
    content = {key: value for key, value in content.items() if value is not None}
    return json.dumps(content, indent=2).encode() + b"\n"


def fingerprint(version, objects=SCHEMA, **fields):
    """Release ``version``'s ``schema-fingerprint.json``, as its image's own
    command prints it, ``fields`` more or in place."""
    header = {"format": "parishkit-schema-fingerprint", "format_version": 1}
    header |= {"product": "stewardship", "release": version}
    header |= {"engine": "postgresql", "engine_version": "18.7"}
    return json.dumps(header | {"objects": objects} | fields).encode()


def publish_fingerprint(host, version, data=None, signed_by=None):
    """Publish release ``version``'s schema fingerprint (``data``, by default
    ``fingerprint``'s) with a bundle attesting it for ``signed_by``."""
    data = fingerprint(version) if data is None else data
    tag, who = (
        f"stewardship-v{version}",
        signed_by or release.SIGNED_BY.identity(version),
    )
    made = {
        releases.FINGERPRINT: data,
        releases.FINGERPRINT_BUNDLE: fakecosign.bundle(data, who),
    }
    for name, body in made.items():
        host.curl.defaults[releases.asset_url(tag, name)] = scripted(body=body)


def publish(host, version, data=None, signed_by=None, bundle=None, image_signed=True):
    """Publish release ``version`` on the fake: its record (``data``, by
    default ``record(version)``) and a bundle attesting it for
    ``signed_by`` (by default the release's own identity), and its image
    signed and attested for that identity unless not ``image_signed``."""
    data = record(version) if data is None else data
    who = release.SIGNED_BY.identity(version) if signed_by is None else signed_by
    tag = f"stewardship-v{version}"
    made = fakecosign.bundle(data, who) if bundle is None else bundle
    host.curl.defaults[releases.asset_url(tag, releases.RECORD)] = scripted(body=data)
    host.curl.defaults[releases.asset_url(tag, releases.BUNDLE)] = scripted(body=made)
    publish_fingerprint(host, version)
    if image_signed:
        own = release.SIGNED_BY.identity(version)
        kinds = (fakecosign.SIGNATURE, *fakecosign.TYPES)
        host.cosign.signed[image(version)] = {
            (kind, own, cosign.OIDC_ISSUER) for kind in kinds
        }


def listed(host, *pages):
    """GitHub's list of releases on the fake, page by page."""
    for number, page in enumerate(pages, start=1):
        host.curl.defaults[releases.list_url(number)] = scripted(body=page)


def ready(cosign_there=True):
    """A fake host as a Stewardship server has it: /run, /var/log as
    stock Ubuntu has it, and the updater's cosign kept, unless not
    ``cosign_there``; cosign's download is the fakes' cosign either way."""
    host = StewardshipHost()
    host.plant_dir("/run")
    host.plant_dir("/var")
    host.plant_dir("/var/log", mode=0o775, gid=SYSLOG)
    host.plant_dir(paths.LIB_DIR.parent)
    if cosign_there:
        host.plant(paths.COSIGN, fakecosign.BINARY, mode=0o755)
    host.curl.defaults[COSIGN_URL] = scripted(body=fakecosign.BINARY)
    return host


@contextlib.contextmanager
def pinned(pin=PIN):
    """``release.COSIGN_PINS`` with ``pin`` for x86_64 while a run lasts."""
    real = release.COSIGN_PINS
    release.COSIGN_PINS = {"x86_64": ("amd64", pin)}
    try:
        yield
    finally:
        release.COSIGN_PINS = real


def started(host, *arguments, running=None, check=docker.check, tool=TOOL):
    """Run the tool of release ``running`` with ``arguments`` from its own
    ``main``, the shared entry point's real machine replaced by ``host``
    and a supervisor over a fake ``Syscalls``; return its status, output
    and errors. ``check`` is the check of every call the tool must give
    it, the update run's unless a mode has its own. Unless given,
    ``running`` is ``UPDATES`` for an update run (``RUNS``), no older than
    any release the tests install, whose records name no updater, which a
    newer release's must (#3584); else ``RUNNING``. ``tool`` is the
    file it runs from, planted for an update run unless it is there: one
    that is gone counts as replaced (#3636)."""
    if running is None:
        running = UPDATES if RUNS & set(arguments) else RUNNING
    if RUNS & set(arguments) and host.stat(tool) is None:
        host.plant(tool, b"PK the updater", mode=0o755)

    def machine(given, held):
        """``entry.machine``, given Stewardship's check and cosign."""
        assert given is check and held == (str(paths.COSIGN),)
        return host, Supervisor(Fake(), None, held=held)

    out, errors = io.StringIO(), io.StringIO()
    with pytest.MonkeyPatch.context() as patched, pinned():
        patched.setattr(updater.entry, "start", lambda: None)
        patched.setattr(updater.entry, "machine", machine)
        patched.setattr(sys, "argv", [tool, *arguments])
        patched.setattr(sys, "stdout", out)
        patched.setattr(sys, "stderr", errors)
        status = update.main(running)
    return status, out.getvalue(), errors.getvalue()


def checked(host):
    """Run the tool with ``--check`` (``started``)."""
    return started(host, "--check", check=programs.check)


def lines(out):
    """The messages, one a line (the terminal's have no timestamps)."""
    return out.splitlines()


def left_clean(host):
    """Nothing left behind but cosign, the log and the locks' files: no
    working directory, no descriptor open."""
    assert host.stat(paths.WORK_DIR) is None
    assert not host._handles
    assert host.names(paths.LIB_DIR) == ["cosign"]
    return True


def test_the_newest_release_that_fits_is_verified_and_would_be_installed():
    host = ready()
    listed(host, listing(entry("1.52.0"), entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0")
    publish(host, "1.52.0")
    status, out, errors = checked(host)
    assert (status, errors) == (0, "")
    assert lines(out) == [
        ASSUMES,
        f"An update would install stewardship-v1.52.0 over Stewardship 1.50.0: "
        f"its release record and its image {image('1.52.0')} are verified as "
        "signed by its release workflow for stewardship-v1.52.0. This check "
        "does not yet apply the update policy's deferral or the releases "
        "marked failed on this host, which an update will. Nor does it compare "
        "the database with its release, which may refuse the update: "
        "--check-schema does.",
    ]
    assert left_clean(host)
    # Both records were verified, oldest first, each for its own tag;
    # then the chosen image's three checks.
    blobs = [call for call in host.cosign.calls if call[1] == "verify-blob-attestation"]
    identities = [call[call.index("--certificate-identity") + 1] for call in blobs]
    assert identities == [
        release.SIGNED_BY.identity("1.51.0"),
        release.SIGNED_BY.identity("1.52.0"),
    ]
    images = [
        call for call in host.cosign.calls if call[1] != "verify-blob-attestation"
    ]
    assert [call[-1] for call in images] == [image("1.52.0")] * 3
    # The update log has what was said.
    assert "would install stewardship-v1.52.0" in host.read(paths.UPDATE_LOG).decode()


def test_nothing_newer_published_is_said_and_succeeds():
    host = ready()
    listed(host, listing(entry("1.50.0"), entry("1.49.0")))
    status, out, _ = checked(host)
    assert status == 0
    assert lines(out) == [
        ASSUMES,
        "No Stewardship release newer than 1.50.0 is published: an update "
        "would install nothing.",
    ]
    assert host.cosign.calls == [] and left_clean(host)


def test_drafts_prereleases_other_products_and_older_releases_are_never_candidates():
    host = ready()
    listed(
        host,
        listing(
            entry("1.60.0", draft=True),
            entry("1.59.0", prerelease=True),
            entry("9.0.0", tag="sync-v9.0.0"),
            entry("1.51.0"),
            entry("1.49.0"),
        ),
    )
    publish(host, "1.51.0")
    status, out, _ = checked(host)
    assert status == 0 and "would install stewardship-v1.51.0 " in out
    fetched = [call[-1] for call in host.curl.calls]
    assert not any(
        "1.60.0" in url or "1.59.0" in url or "sync-v" in url for url in fetched
    )


def test_the_list_is_read_page_by_page_until_it_reaches_the_running_release():
    host = ready()
    first = [entry(f"1.{n}.0", tag=f"sync-v1.{n}.0") for n in range(200, 100, -1)]
    listed(host, listing(*first), listing(entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0")
    status, out, _ = checked(host)
    assert status == 0 and "would install stewardship-v1.51.0 " in out
    pages = [call[-1] for call in host.curl.calls if "api.github.com" in call[-1]]
    assert pages == [releases.list_url(1), releases.list_url(2)]


def test_a_list_longer_than_its_bound_refuses():
    host = ready()
    full = listing(*[entry(f"9.{n}.0", tag=f"sync-v9.{n}.0") for n in range(100)])
    listed(host, *[full] * resolve.PAGES)
    status, out, _ = checked(host)
    assert status == 1
    assert f"GitHub's first {resolve.PAGES} pages of releases hold no " in out
    assert left_clean(host)


@pytest.mark.parametrize(
    ("signed_by", "what"),
    [
        (release.SIGNED_BY.identity("1.52.0"), "another release's tag"),
        (
            "https://github.com/epiphany40223/parishkit/.github/workflows/"
            "sync-release.yml@refs/tags/stewardship-v1.51.0",
            "Sync's workflow",
        ),
        (
            "https://github.com/someone/parishkit/.github/workflows/release.yml"
            "@refs/tags/stewardship-v1.51.0",
            "another repository",
        ),
        (
            "https://github.com/epiphany40223/parishkit/.github/workflows/"
            "release.yml@refs/heads/main",
            "a branch",
        ),
    ],
)
def test_a_good_signature_of_another_identity_stops_the_check(signed_by, what):
    host = ready()
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0", signed_by=signed_by)
    status, out, _ = checked(host)
    assert status == 1, what
    assert (
        "release.json of stewardship-v1.51.0 is not verified as signed by its "
        "release workflow for stewardship-v1.51.0 (cosign exited with status 1"
    ) in out
    assert "installs nothing it cannot verify" in out
    assert not any(call[1] != "verify-blob-attestation" for call in host.cosign.calls)
    assert left_clean(host)


def test_a_record_changed_after_it_was_signed_stops_the_check():
    host = ready()
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    signed = record("1.51.0")
    changed = record("1.51.0", stewardship_image=image("evil"))
    publish(
        host,
        "1.51.0",
        data=changed,
        bundle=fakecosign.bundle(signed, release.SIGNED_BY.identity("1.51.0")),
    )
    status, out, _ = checked(host)
    assert status == 1 and "is not verified as signed" in out
    assert image("evil") not in out


def test_a_verification_failure_anywhere_stops_the_whole_check():
    # An older release that fails stops the check before the newer one is
    # even looked at: something is wrong that a person must see.
    host = ready()
    listed(host, listing(entry("1.52.0"), entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0", bundle=b"{}")
    publish(host, "1.52.0")
    status, out, _ = checked(host)
    assert status == 1 and "release.json of stewardship-v1.51.0 is not verified" in out
    assert not any("1.52.0" in call[-1] for call in host.curl.calls)


def test_an_image_signed_by_nobody_stops_the_check():
    host = ready()
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0", image_signed=False)
    status, out, _ = checked(host)
    assert status == 1
    assert (
        f"stewardship-v1.51.0's image {image('1.51.0')} is not verified as signed "
        "by its release workflow for stewardship-v1.51.0 (cosign exited with "
        "status 1: Error: no matching signatures"
    ) in out
    assert "would install" not in out


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({"product": "sync"}, "it is for the product sync, not stewardship"),
        ({"version": "1.51.1"}, "it is for version 1.51.1, not 1.51.0"),
        (
            {"stewardship_image": "ghcr.io/someone/stewardship@sha256:" + "f" * 64},
            "stewardship_image is not stewardship's image by its digest",
        ),
        ({"upgrade": None}, "it has no upgrade"),
    ],
)
def test_a_verified_record_that_cannot_be_used_stops_the_check(changed, why):
    host = ready()
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0", data=record("1.51.0", **changed))
    status, out, _ = checked(host)
    assert status == 1
    assert f"release.json of stewardship-v1.51.0 cannot be used: {why}" in out


def test_a_release_too_new_to_install_over_the_running_one_is_passed_over():
    host = ready()
    listed(host, listing(entry("1.53.0"), entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0")
    publish(host, "1.53.0", data=record("1.53.0", min_from="1.51.0"))
    status, out, _ = checked(host)
    assert status == 0
    assert lines(out)[1] == (
        "Passed over stewardship-v1.53.0: it installs only over 1.51.0 or later, "
        "and 1.50.0 runs."
    )
    assert "would install stewardship-v1.51.0 " in out


def test_every_newer_release_too_new_refuses_naming_why():
    host = ready()
    listed(host, listing(entry("1.53.0"), entry("1.50.0")))
    publish(host, "1.53.0", data=record("1.53.0", min_from="1.52.0"))
    status, out, _ = checked(host)
    assert status == 1
    assert lines(out)[-1] == (
        "An update would install nothing: every newer release installs only "
        "over a newer release than Stewardship 1.50.0."
    )


def test_a_release_that_waits_for_a_person_ends_the_walk():
    host = ready()
    listed(
        host,
        listing(entry("1.53.0"), entry("1.52.0"), entry("1.51.0"), entry("1.50.0")),
    )
    publish(host, "1.51.0")
    waits = {"id": "postgres-18", "guide": "docs/guides/upgrade.md#postgres-18"}
    publish(host, "1.52.0", data=record("1.52.0", prerequisites=[waits]))
    publish(host, "1.53.0")
    status, out, _ = checked(host)
    assert status == 0
    assert "would install stewardship-v1.51.0 " in out
    assert lines(out)[-1] == (
        "After it, stewardship-v1.52.0 waits: it needs manual prerequisites, "
        "which a person supplies by following its guide: postgres-18 "
        "(docs/guides/upgrade.md#postgres-18)."
    )
    # The release behind it is never downloaded.
    assert not any("1.53.0" in call[-1] for call in host.curl.calls)


def test_the_first_newer_release_waiting_refuses():
    host = ready()
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0", data=record("1.51.0", prerequisites=["unknown form"]))
    status, out, _ = checked(host)
    assert status == 1
    assert "An update would install nothing: stewardship-v1.51.0 waits: " in out
    assert "its guide, named in its release notes" in out


def test_a_release_that_waits_is_waited_behind_even_above_its_floor():
    # Its floor alone would pass it over and choose the next release, whose
    # own floor the running one meets, with its prerequisites never
    # supplied (P-16): the wait comes first.
    host = ready()
    listed(host, listing(entry("1.52.0"), entry("1.51.0"), entry("1.50.0")))
    waits = {"id": "postgres-18", "guide": "docs/guides/upgrade.md#postgres-18"}
    data = record("1.51.0", min_from="1.50.5", prerequisites=[waits])
    publish(host, "1.51.0", data=data)
    publish(host, "1.52.0")
    status, out, _ = checked(host)
    assert status == 1
    assert lines(out)[-1] == (
        "An update would install nothing: stewardship-v1.51.0 waits: it needs "
        "manual prerequisites, which a person supplies by following its guide: "
        "postgres-18 (docs/guides/upgrade.md#postgres-18)."
    )
    assert not any("1.52.0" in call[-1] for call in host.curl.calls)


def test_a_check_past_its_time_limit_stops(monkeypatch):
    # Each reading of the fake clock moves it on, so with no time allowed
    # the resolution stops before its first page.
    monkeypatch.setattr(resolve, "LIMIT", 0)
    host = ready()
    host.clock.step = 0.5
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    status, out, _ = checked(host)
    assert status == 1
    assert lines(out)[-1] == (
        "Finding the release to install took more than 0 minutes, so it stopped "
        "before reading page 1 of GitHub's list of releases: GitHub or Sigstore "
        "may be slow. Nothing was installed; try again later, and if it happens "
        f"again report it at {release.REPORT}."
    )
    assert host.curl.calls == [] and left_clean(host)


def test_unknown_fields_are_noted_and_ignored():
    host = ready()
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0", data=record("1.51.0", later_field=True))
    status, out, _ = checked(host)
    assert status == 0
    assert (
        "release.json of stewardship-v1.51.0 has fields this updater does not "
        "know, which it ignores: later_field."
    ) in out


# The shape every product's tools scrubbed before #3538 let each name its
# own (a Sync setup code's, one-off names spared): Stewardship's still
# scrubs everything this did.
BEFORE = re.compile(
    r"(?<![A-Za-z0-9_-])(?!parishkit-sync-run-[1-9][0-9]*-[0-9a-f]{16}"
    r"(?![A-Za-z0-9_-]))[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])"
)
# What Stewardship's messages say in place of a token.
REMOVED = "[secret removed]"


@pytest.mark.parametrize(
    "text",
    [
        "a",
        "Q" * 43,
        "Q" * 42,
        "Q" * 44,
        "é" + "Q" * 43,
        "Q" * 43 + "/" + "Q" * 43,
        # No one-off name of Sync's is spared: it is no name of Stewardship's.
        " parishkit-sync-run-1000000-00000000000000aa.",
    ],
)
def test_stewardships_secrets_are_its_own_and_cover_what_were_scrubbed(text):
    assert paths.LAYOUT.secrets is paths.SECRETS
    scrub = output.Scrubber(paths.LAYOUT.secrets)
    assert all(found not in scrub(text) for found in BEFORE.findall(text))
    assert scrub(text) == paths.TOKEN.sub(REMOVED, text)


def test_stewardships_secrets_have_its_own_words_and_keep_within_a_word():
    # Stewardship has no setup codes: its messages never speak of one.
    assert layout.Secrets(paths.TOKEN, REMOVED) == paths.SECRETS
    assert "setup code" not in REMOVED
    # HT-R-030: so no escape that shown writes hides a token.
    assert within_a_word(paths.TOKEN)


def test_a_google_client_id_is_shown_and_nothing_else_of_its_length_is():
    # A project number of 10 digits makes the ID's start as long as a token.
    start = "1234567890-" + "a1" * 16
    ending = ".apps.googleusercontent.com"
    scrub = output.Scrubber(paths.SECRETS)
    assert len(start) == 43
    for after in ("", ".", ". Warning", " x", "\\x0a"):
        text = f"client ID {start}{ending}{after}"
        assert scrub(text) == text
    # The same characters without Google's whole ending, and a token with it.
    for after in ("", ".", ".apps", f"{ending}.evil.org", f"{ending}x", f"{ending}-x"):
        assert scrub(f"{start}{after}") == f"{REMOVED}{after}"
    for token in ("Q" * 43, "1234567890-" + "A1" * 16, "1" * 43, f"_{start[1:]}"):
        assert scrub(f"{token}{ending}") == f"{REMOVED}{ending}"


# The code that makes or checks Stewardship's secrets, and what each must
# still say for them to be 43 URL-safe characters: read as text, since the
# host tests import none of it (it needs what a host lacks).
MADE_AND_CHECKED = {
    # The database passwords, made and checked.
    "runtime_provisioning.py": ("token_urlsafe(32)", 'rb"[A-Za-z0-9_-]{43}"'),
    # Local sign-in and automation tokens, made or checked.
    "accounts/local_sign_in.py": ("token_urlsafe(32)", 'r"[A-Za-z0-9_-]{43}"'),
    "accounts/automation_tokens.py": ('r"[A-Za-z0-9_-]{43}"',),
}


@pytest.mark.parametrize(("name", "said"), MADE_AND_CHECKED.items())
def test_stewardships_token_shape_is_that_of_its_real_secrets(name, said):
    sample = secrets.token_urlsafe(32)
    assert paths.TOKEN.fullmatch(sample) and not paths.TOKEN.fullmatch(sample + "A")
    text = (SOURCE / "parishkit" / "stewardship" / name).read_text(encoding="utf-8")
    assert all(each in text for each in said)


def test_a_token_in_a_value_shown_is_scrubbed_on_the_terminal_and_in_the_log():
    # A field name of a token's shape, which --check shows as untrusted.
    token = secrets.token_urlsafe(32)
    host = ready()
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0", data=record("1.51.0", **{token: True}))
    status, out, _ = checked(host)
    log = host.read(paths.UPDATE_LOG).decode()
    assert status == 0 and f"ignores: {REMOVED}." in out
    assert token not in out and token not in log and REMOVED in log


def test_a_token_in_a_usage_mistake_is_scrubbed():
    token = secrets.token_urlsafe(32)
    status, out, errors = started(ready(), token)
    assert (status, out) == (64, "")
    assert token not in errors and REMOVED in errors


@pytest.mark.parametrize(
    ("asset", "code", "hint"),
    [
        (
            releases.RECORD,
            b"404",
            "Is stewardship-v1.51.0 published with its release.json?",
        ),
        (releases.BUNDLE, b"404", "published with its release.json.sigstore.json?"),
        (releases.RECORD, b"429", "GitHub may be limiting this host's requests"),
    ],
)
def test_a_missing_asset_or_githubs_limit_refuses_with_a_hint(asset, code, hint):
    host = ready()
    listed(host, listing(entry("1.51.0"), entry("1.50.0")))
    publish(host, "1.51.0")
    url = releases.asset_url("stewardship-v1.51.0", asset)
    host.curl.defaults[url] = scripted(22, said=b"curl: (22) error\n", code=code)
    status, out, _ = checked(host)
    assert status == 1 and hint in out
    assert left_clean(host)


def test_a_list_github_cannot_serve_refuses():
    host = ready()
    host.curl.defaults[releases.list_url(1)] = scripted(
        22, said=b"curl: (22) The requested URL returned error: 403\n", code=b"403"
    )
    status, out, _ = checked(host)
    assert status == 1
    assert "Could not download page 1 of GitHub's list of releases" in out
    assert "GitHub may be limiting this host's requests: try again later." in out


def test_a_list_that_is_not_githubs_refuses():
    host = ready()
    listed(host, b'{"message": "Not Found"}')
    status, out, _ = checked(host)
    assert status == 1
    assert "GitHub's list of releases cannot be used: it is not a list" in out


def test_a_missing_cosign_is_downloaded_and_said_as_the_one_change():
    host = ready(cosign_there=False)
    listed(host, listing(entry("1.50.0")))
    status, out, _ = checked(host)
    assert status == 0
    assert lines(out)[0] == f"Downloading cosign v3.1.6 to {paths.COSIGN}."
    assert host.read(paths.COSIGN) == fakecosign.BINARY


def test_a_failure_after_cosigns_download_names_that_change():
    host = ready(cosign_there=False)
    listed(host, b"[]x")
    status, out, _ = checked(host)
    assert status == 1
    assert lines(out)[-1].endswith(
        f"Before this, the updater made {paths.LIB_DIR}; and installed "
        f"cosign v3.1.6 at {paths.COSIGN}."
    )


def test_a_machine_with_no_pinned_cosign_refuses():
    host = ready()
    host.architecture = "aarch64"
    status, out, _ = checked(host)
    assert status == 1
    assert "This host's machine is 'aarch64', and the updater pins cosign only " in out
    assert host.curl.calls == []


def test_a_second_run_is_refused_while_one_holds_the_locks():
    host = ready()
    listed(host, listing(entry("1.50.0")))
    other = Supervisor(Fake(), None, held=())
    other.prepare()
    theirs = locks.Locks(host.durable(), other, [].append, paths.LAYOUT.locks)
    taken = theirs.for_installer()
    status, out, _ = checked(host)
    theirs.release(*taken)
    assert status == 1
    assert "Another installer or update is running" in out
    assert host.curl.calls == []


def test_a_full_update_log_is_rotated_once_the_check_holds_its_locks(monkeypatch):
    # HT-R-030: as an update run does, and only under the locks that keep
    # another run from rotating it too.
    monkeypatch.setattr(flow, "LOG_CAP", 11)
    host = ready()
    listed(host, listing(entry("1.50.0")))
    host.plant_dir(paths.LOG_DIR, mode=0o700)
    host.plant(paths.UPDATE_LOG, b"an old line\n")
    status, _, _ = checked(host)
    assert status == 0
    earlier = paths.UPDATE_LOG.with_name(f"{paths.UPDATE_LOG.name}.1")
    assert host.read(earlier) == b"an old line\n"
    log = host.read(paths.UPDATE_LOG).decode()
    assert f"The update log was rotated: its earlier lines are in {earlier}." in log
    assert "No Stewardship release newer than 1.50.0 is published" in log
    names = host.operation_names()
    assert names.index("fs_flock") < names.index("fs_rename_at")


def test_a_check_and_an_update_run_write_one_log_of_json_events():
    # HT-R-030: both write the same log, so a reader of it, line by line,
    # meets JSON alone, each line with every key; the terminal still gets
    # the plain messages.
    host = ready(cosign_there=False)
    listed(host, listing(entry("1.50.0")))
    status, out, errors = checked(host)
    assert (status, errors) == (0, "")
    assert lines(out) == [
        f"Downloading cosign v3.1.6 to {paths.COSIGN}.",
        ASSUMES,
        "No Stewardship release newer than 1.50.0 is published: an update "
        "would install nothing.",
    ]
    assert started(host, "--now")[0] == 1
    found = [json.loads(line) for line in host.read(paths.UPDATE_LOG).splitlines()]
    assert {tuple(line)[: len(EVENT_KEYS)] for line in found} == {EVENT_KEYS}
    assert {line["product"] for line in found} == {"stewardship"}
    check, engine = dict.fromkeys(line["run"] for line in found)
    said = [line["message"] for line in found if line["run"] == check]
    assert [text for text in said if text in lines(out)] == lines(out)
    assert [line["event"] for line in found if line["run"] == engine] == [
        "start",
        "policy",  # #3574: there is no policy file, so the default is used
        "end",
        "status",  # with no state directory, no status file either
    ]


@pytest.mark.parametrize(
    "arguments", [("--check", "--check"), ("--check", "--now"), ("--later",)]
)
def test_a_usage_mistake_is_the_shared_entry_points_and_touches_nothing(arguments):
    host = ready()
    status, out, errors = started(host, *arguments)
    assert (status, out) == (64, "")
    assert "       parishkit-stewardship-update --check\n" in errors
    assert host.calls == [] and host.stat(paths.UPDATE_LOG) is None


@pytest.mark.parametrize(
    "arguments", [("--timer",), ("--now",), ("--now", "--to", "stewardship-v1.51.0")]
)
def test_a_server_not_set_up_for_updates_is_refused_with_nothing_fetched(arguments):
    host = ready()
    status, out, _ = started(host, *arguments)
    assert status == 1
    assert f"{paths.STATE_DIR} cannot be used: " in out
    assert host.calls == [] and host.stat(paths.STATE_DIR) is None
    host.plant_dir(paths.STATE_DIR, mode=0o700)
    status, out, _ = started(host, *arguments)
    assert status == 1 and "state.json is missing. Record the running" in out
    assert host.calls == [] and host.stat(paths.WORK_DIR) is None


def test_its_module_is_whole_and_its_coarse_change_covers_the_rest():
    # HT-R-039, over the module the updater really has.
    module = update.parts(RUNNING).module
    assert hooks.defects(module) == []
    assert set(module.covered()) == hooks.COARSE["change"]


def holding(*argv):
    """What the holder mode says of a call, given both locks an update
    run's holder inherits; its check comes before anything is run."""
    host = ready()
    store = host.durable()
    fake = Holding()
    for fd, path in enumerate((paths.DEPLOYMENT_LOCK, SERVER_LOCK), start=3):
        store.close(store.open_lock(path))
        fake.inherited[fd] = (store.lstat(path), frozenset({"exclusive"}))
    hold = updater.holder_mode(update.parts(RUNNING))
    errors = io.StringIO()
    arguments = [locks.HOLD, "a step", "5.0", "1.0", *argv]
    assert hold(arguments, fake, store, {}, None, errors=errors) == 64
    assert host.calls == []
    return errors.getvalue()


def test_its_holder_mode_accepts_only_the_tables_calls():
    said = holding(str(paths.COSIGN))
    assert f"{paths.COSIGN} is not /usr/bin/docker or " in said
    assert "Nothing was run." in said
    said = holding(str(paths.DOCKER), "system", "prune")
    assert "docker system prune is not a call the flow holds" in said


def test_its_self_test_starts_its_own_cosign_and_changes_nothing():
    # What an installed updater asks of a newer one (HT-R-049): with
    # Stewardship's pin, its files and its check of every call.
    host = ready()
    host.plant_dir(paths.STATE_DIR, mode=0o700)
    running = {"release": f"stewardship-v{RUNNING}"}
    statefiles.write_state(host.durable(), paths.FILES, running)
    before = host.snapshot()
    status, out, errors = started(host, "self-test", "1")
    assert (status, errors) == (0, "")
    assert selfupdate.read_line(out.encode()) == {
        "self_test": 1,
        "release": f"stewardship-v{RUNNING}",
        "handoffs": [1],
        "cosign_pinned": True,
    }
    assert host.snapshot() == before and host.calls == []


def test_its_check_of_every_call_does_not_yet_let_a_new_updater_be_tried():
    # ``programs.check`` names only curl and cosign: the part that calls
    # ``prove`` must allow this one too. Until then it is a plain failure.
    host = ready()
    installed, source = paths.LIB_DIR / "updater", paths.LIB_DIR / "new"
    host.plant_dir(paths.LIB_DIR)
    host.plant(source, b"PK new")
    target = {"release": "x", "sha256": hashlib.sha256(b"PK new").hexdigest()}
    launcher = ("/usr/bin/python3", "-IS")
    with pytest.raises(selfupdate.Failed, match="could not be tried") as failed:
        selfupdate.prove(
            host.durable(), host.run, installed, source, target, launcher, {}
        )
    assert "the updater runs only /usr/bin/curl" in str(failed.value)
    assert host.names(paths.LIB_DIR) == ["cosign", "new"]


def test_help_names_the_check_and_the_release_and_changes_nothing():
    host = ready()
    status, out, errors = started(host, "--help")
    assert (status, errors) == (0, "")
    assert "       parishkit-stewardship-update --check\n" in out
    assert "  --check           say what an update would install" in out
    assert "       parishkit-stewardship-update --check-host\n" in out
    assert "  --check-host      check that this server has what" in out
    assert "       parishkit-stewardship-update --check-schema\n" in out
    assert "  --check-schema    compare the database's schema" in out
    # #3577's two runs, with the rest of the update run's own.
    assert "       parishkit-stewardship-update --resume [--to TAG]\n" in out
    assert "       parishkit-stewardship-update --record-running\n" in out
    assert "  --record-running  by hand, record the release that runs" in out
    assert out.endswith("(parishkit-stewardship-update stewardship-v1.50.0)\n")
    assert host.calls == [] and host.stat(paths.UPDATE_LOG) is None


def test_no_test_here_reaches_a_url_it_did_not_script():
    # The fake curl fails a call of any URL with no download scripted;
    # this test shows it does, so no test above could reach a server.
    host = ready()
    with pytest.raises(AssertionError, match="no download is scripted"):
        host.curl(("curl", NEVER), None)


def test_the_timer_runs_the_installed_updater_and_outlasts_its_clean_up():
    # #3574: the units this zipapp carries; the host half is given an
    # hour between TERM and KILL (HT-R-047), and systemd waits longer.
    service = update.UNITS["parishkit-stewardship-update.service"].splitlines()
    assert "ExecStart=/usr/local/sbin/parishkit-stewardship-update --timer" in service
    (stop,) = [line for line in service if line.startswith("TimeoutStopSec=")]
    assert int(stop.partition("=")[2]) == docker.HOST_HALF_GRACE + 900
    # Ordered after Docker's units, which it neither wants nor requires:
    # a shutdown stops the run, its clean-up included, before Docker.
    after = "After=network-online.target docker.service containerd.service"
    assert after in service
    assert not [line for line in service if "docker" in line and line != after]
    assert "parishkit-stewardship-update.timer" in update.UNITS
    # Its policy file, with the campaign hold, root's or the portal's
    # account's (#3214).
    where = update.parts(RUNNING).policy
    assert str(where.path) == "/etc/parishkit-stewardship/policy/update-policy.json"
    assert (where.owners, where.campaigns) == ((0, 10001), True)
