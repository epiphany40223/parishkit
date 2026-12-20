"""``parishkit-stewardship-update --check`` against the fake host (tier L).

Every network answer is the fake curl's (GitHub's list of releases, each
release's ``release.json`` and bundle, cosign's download) and every
verification the fake cosign's, so each refusal is shown here with
nothing reaching a server. The release list, the records and the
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

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.test_supervise import Fake

from parishkit.hosttools import cosign, locks, releases, resolve
from parishkit.hosttools.supervise import Supervisor
from parishkit.stewardship.host import paths, release, update

from .stewardshiphost import StewardshipHost

RUNNING = "1.50.0"
SYSLOG = 102
PIN = hashlib.sha256(fakecosign.BINARY).hexdigest()
COSIGN_URL = release.PINNED.url("amd64")
REPOSITORY = "ghcr.io/epiphany40223/parishkit/stewardship"
CADDY = "caddy:2.10.2@sha256:" + "a" * 64
POSTGRES = "postgres:18.1@sha256:" + "b" * 64
VALKEY = "valkey/valkey:8.1@sha256:" + "d" * 64
NEVER = "https://other.example/never"
# What every check says first, until the updater reads the running release.
ASSUMES = (
    "This check assumes Stewardship 1.50.0 runs: it is this updater's own "
    "release, and the updater does not yet read the release the host runs."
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


def checked(host, *arguments, running=RUNNING):
    """Run the updater with ``arguments`` (``--check`` by default); return
    its status, output and errors."""
    arguments = arguments or ("--check",)
    supervisor = Supervisor(Fake(), None, held=paths.LAYOUT.held_programs)
    out, errors = io.StringIO(), io.StringIO()
    with pinned():
        status = update.run(list(arguments), host, supervisor, running, out, errors)
    return status, out.getvalue(), errors.getvalue()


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
        "marked failed on this host, which an update will.",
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


@pytest.mark.parametrize(
    "arguments", [(), ("--now",), ("--check", "--check"), ("hold",)]
)
def test_anything_but_check_is_a_usage_mistake(arguments):
    host = ready()
    supervisor = Supervisor(Fake(), None, held=())
    out = io.StringIO()
    status = update.run(list(arguments), host, supervisor, RUNNING, out, io.StringIO())
    assert status == 2
    assert "takes --check, not " in out.getvalue()
    assert "usage: sudo parishkit-stewardship-update --check" in out.getvalue()
    assert host.calls == [] and host.stat(paths.UPDATE_LOG) is None


def test_help_names_the_release_and_changes_nothing():
    host = ready()
    status, out, _ = checked(host, "--help")
    assert status == 0
    assert "(parishkit-stewardship-update 1.50.0)" in out
    assert host.calls == [] and host.stat(paths.UPDATE_LOG) is None


def test_no_test_here_reaches_a_url_it_did_not_script():
    # The fake curl fails a call of any URL with no download scripted;
    # this test shows it does, so no test above could reach a server.
    host = ready()
    with pytest.raises(AssertionError, match="no download is scripted"):
        host.curl(("curl", NEVER), None)
