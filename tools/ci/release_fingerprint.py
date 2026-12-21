#!/usr/bin/env python3
"""Make a Stewardship release's schema fingerprint, and prove its upgrade (#3496).

    release_fingerprint.py --image IMAGE --out FILE
        (--previous-tag TAG | --previous-image IMAGE) [--name PREFIX]

release.yml's schema-fingerprint job, on the image it pushed and before
anything is signed (host-tooling spec, HT-R-045). With throw-away databases:

1. A fresh install of IMAGE, whose own command prints the fingerprint: FILE.
2. An install of the previous release by that release's own image, upgraded to
   IMAGE by the commands of tools/stewardship-upgrade-host.sh (a test holds the
   two together), and compared with FILE by IMAGE's own command.

--previous-tag takes the previous image, by its digest, from that release's
release.json, once cosign has verified the record and then the image for that
release's exact identity (SIGNER and OIDC_ISSUER, from the environment). To
try all of it without a release, name the image with --previous-image; IMAGE
may then be one that was only built here, as in
tests/stewardship/test_release_fingerprint_container.py.

Neither install has a site's configuration or data (no bootstrap), so the
steps of an upgrade that convert those are left out, and a migration that does
something else on a site's data isn't seen here.

It exits 0, or 1 with one ``::error::`` line that says what to do. A command
that passes its limit is stopped and named with the limit and the time it ran.
HUP, INT and TERM end it with 128 plus the signal, once what it made is removed
(PS-R-016). Only one run at a time works on one machine, as the installs'
networks are fixed.
The database passwords are made inside the installs' volumes by
provision-runtime and are never read here. Standard library only: the job
installs no packages.
"""

import argparse
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

_SPEC = importlib.util.spec_from_file_location(
    "release_record", Path(__file__).resolve().with_name("release_record.py")
)
release_record = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release_record)

DOWNLOADS = "https://github.com/epiphany40223/parishkit/releases/download"
PROVENANCE = "https://slsa.dev/provenance/v1"
# Where an install's volume is mounted, and the runtime root in it.
MOUNT = "/opt/parishkit-schema"
ROOT = f"{MOUNT}/runtime"
SERVICES = f"{ROOT}/config/services"
# A site's deployment YAML, cut down. Its networks overlap neither a runtime's
# defaults nor the pools Docker chooses from, so it can run beside either.
DEPLOYMENT = f"""\
deployment:
  schema_version: 1
  profile: production
  public_origin: https://schema.invalid
  trusted_proxy_hops: 1
  paths:
    root: {ROOT}
  runtime_network:
    backend: 10.221.0.0/24
    proxy: 10.222.0.0/24
    offline: 10.223.0.0/24
"""
# As the upgrade's host half runs an offline command ("isolated" there).
ISOLATED = (
    *("docker", "run", "--rm", "--init", "--network", "none"),
    *("--user", "10001:10001", "--read-only", "--cap-drop", "ALL"),
    *("--security-opt", "no-new-privileges:true"),
    *("--tmpfs", "/tmp:rw,nosuid,nodev,noexec,mode=1777"),
)
# Limits in seconds. A whole install takes about a minute on a hosted runner,
# nearly all of it the migrations; the rest takes seconds.
MIGRATION, NETWORK, SHORT = 600, 300, 120
SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
# How the comparison ends: its status, and the first word of its last line.
EQUAL, DIFFERENT = (0, "schema=equal"), (3, "schema=different")


class Failed(Exception):
    """A command failed or was stopped, which says nothing about the schema."""


class ImageFailed(Failed):
    """A release's own command ended by itself with a failure, such as a
    migration or a grant that it refuses: another try mostly ends the same."""


class Different(Exception):
    """The upgraded database isn't what a fresh install is."""


def run(limit, *command, what=None, tries=1, accept=(0,), text=None, refusal=Failed):
    """Run one command, log how long it took, and return its result.

    One that fails, or is stopped at its limit, is tried again when ``tries``
    allows (for what only reads from a registry or GitHub); then its output
    is printed and it raises: ``refusal`` for a status that isn't accepted,
    Failed for the limit.
    """
    what = what or " ".join(command[:3])
    for left in reversed(range(tries)):
        began, failure = time.monotonic(), refusal
        try:
            result = subprocess.run(
                command, input=text, capture_output=True, text=True, timeout=limit
            )
            output, problem = result.stdout + result.stderr, None
            if result.returncode not in accept:
                problem = f"failed (exit {result.returncode})"
        except subprocess.TimeoutExpired as error:
            # Bytes even in text mode, or None.
            output = b"".join(filter(None, (error.stdout, error.stderr))).decode(
                errors="replace"
            )
            problem = f"was stopped at its limit of {limit} s"
            failure = Failed
        elapsed = f"{time.monotonic() - began:.1f} s"
        if problem is None:
            print(f"{what}: {elapsed}", flush=True)
            return result
        print(f"{output}\n{what} {problem} after {elapsed}", flush=True)
        if left:
            time.sleep(10)
    raise failure(f"{what} {problem} after {elapsed}")


def previous_image(tag):
    """The image of a published release, by digest: its record's provenance and
    then the image's signature are verified for that release's identity.

    Only the image is read from the record, so a field that a later release
    adds or drops never stops the one after it.
    """
    who = (
        *("--certificate-identity", f"{os.environ['SIGNER']}@refs/tags/{tag}"),
        *("--certificate-oidc-issuer", os.environ["OIDC_ISSUER"]),
    )
    with tempfile.TemporaryDirectory() as folder:
        record, bundle = (
            f"{folder}/{release_record.NAME}{suffix}"
            for suffix in ("", ".sigstore.json")
        )
        for path in (record, bundle):
            url = f"{DOWNLOADS}/{tag}/{Path(path).name}"
            curl = ("curl", "-fsSL", "--max-time", "60", "-o", path, url)
            run(SHORT, *curl, what=f"download {url}", tries=3)
        blob = ("cosign", "verify-blob-attestation", "--bundle", bundle)
        run(SHORT, *blob, "--type", PROVENANCE, *who, record, tries=3)
        read = release_record.strict_json(release_record.read(record), tag)
    image = read.get("stewardship_image")
    if not release_record.APPLICATION.fullmatch(str(image)):
        raise Failed(f"{tag}'s release.json names no image by digest")
    run(SHORT, "cosign", "verify", *who, image, tries=3)
    print(f"{tag} is {image}, signed by its own release.")
    return image


class Site:
    """One throw-away install: a Docker volume and a Compose project."""

    def __init__(self, name, folder):
        """Name it; nothing exists until ``install``."""
        self.name, self.uuid = name, str(uuid4())
        self.topology = Path(folder) / f"{name}.json"
        # Compose's own, also given to what plain Docker runs, for ``remove``.
        self.label = f"com.docker.compose.project={name}"

    def offline(self, image, *arguments, options=()):
        """Run one offline command of an image on the install's volume."""
        mount = f"type=volume,source={self.name},target={MOUNT}"
        return run(
            *(SHORT, *ISOLATED, "--label", self.label, "--mount", mount),
            *(*options, image, *arguments),
            what=f"{self.name}: {arguments[0]}",
            refusal=ImageFailed,
        ).stdout

    def render(self, image, command, topology, *more):
        """Have the image write the install's documents, and take its topology.

        Production admits only an image of the release's package by digest, so
        one built here goes in under its own ID, and comes out by its name.
        """
        recorded = image
        if not release_record.APPLICATION.fullmatch(image):
            inspect = ("docker", "image", "inspect", "--format", "{{.Id}}", image)
            identity = run(SHORT, *inspect).stdout.strip()
            recorded = f"{release_record.REPOSITORY}@{identity}"
        yaml = ("--config", f"{MOUNT}/deployment.yaml")
        self.offline(image, command, *yaml, "--image", recorded, *more)
        rendered = self.offline(
            image, f"{SERVICES}/{topology}", options=("--entrypoint", "cat")
        )
        self.topology.write_text(rendered.replace(recorded, image))

    def compose(self, limit, *arguments, **options):
        """One Docker Compose command on the install's project."""
        project = ("--project-name", self.name, "--file", str(self.topology))
        what = f"{self.name}: {' '.join(arguments[:5])}"
        return run(
            limit, "docker", "compose", *project, *arguments, what=what, **options
        )

    def oneoff(self, limit, service, *arguments, options=(), **more):
        """One command of a one-shot service, as the host half's ``oneoff``."""
        command = ("run", "--rm", "-T", *options, service, *arguments)
        return self.compose(limit, *command, refusal=ImageFailed, **more)

    def provision(self, command, *more):
        """database-roles or database-grants, as the operator-only profile."""
        config = ("--config", f"{SERVICES}/database-provision.yaml")
        confirm = ("--confirm-deployment", self.uuid)
        service = "database-provision"
        self.oneoff(SHORT, service, command, *more, *config, *confirm)

    def start_database(self):
        """Start the PostgreSQL image that the topology pins."""
        self.compose(NETWORK, "pull", "postgres", tries=3)
        self.compose(SHORT, "up", "--detach", "--wait", "postgres")

    def psql(self, statement):
        """One statement as the operator, as the host half gives it."""
        self.compose(
            SHORT,
            *("exec", "-T", "postgres", "psql", "-U", "pk_stewardship_operator"),
            *("-d", "stewardship", "-At", "-v", "ON_ERROR_STOP=1", "-c", statement),
        )

    def migrate(self):
        """The release's migrations, then its grants."""
        self.oneoff(MIGRATION, "migration")
        self.provision("database-grants")

    def install(self, image):
        """A first installation (the runtime guide), up to its grants."""
        run(SHORT, "docker", "volume", "create", self.name)
        prepare = (
            "umask 077; cat >deployment.yaml; chmod 700 .; "
            "chown 10001:10001 deployment.yaml ."
        )
        run(
            SHORT,
            *("docker", "run", "--rm", "--interactive", "--network", "none"),
            *("--label", self.label),
            *("--user", "0:0", "--workdir", MOUNT, "--entrypoint", "sh"),
            *("--mount", f"type=volume,source={self.name},target={MOUNT}"),
            *(image, "-euc", prepare),
            what=f"{self.name}: deployment.yaml",
            text=DEPLOYMENT,
        )
        inspect = ("volume", "inspect", "--format", "{{.Mountpoint}}", self.name)
        source = f"{run(SHORT, 'docker', *inspect).stdout.strip()}/runtime"
        bind = ("--bind-source-root", source)
        self.render(image, "provision-runtime", "compose-initial.json", *bind)
        self.start_database()
        self.provision("database-roles")
        self.migrate()

    def upgrade(self, image):
        """Steps 3 and 4 of tools/stewardship-upgrade-host.sh, in its order."""
        self.render(image, "retarget-image", "compose.json")
        self.start_database()
        # The release's source rules, when its PostgreSQL isn't recreated.
        self.psql("SELECT pg_reload_conf()")
        self.psql("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
        self.provision("database-grants", "--limits-only")
        self.migrate()

    def fingerprint(self, *more, **options):
        """Read the schema with the image's own command, as the updater will."""
        command = ("schema-fingerprint", "--config", f"{SERVICES}/migration.yaml")
        return self.oneoff(SHORT, "migration", *command, *more, **options)

    def remove(self):
        """Remove it all, trying every step; what can't be removed never costs
        a release."""

        def containers():
            # One whose client was stopped outlives ``down`` (#2894).
            filters = ("--filter", f"label={self.label}")
            listed = run(SHORT, "docker", "ps", "-aq", *filters).stdout.split()
            if listed:
                run(SHORT, "docker", "rm", "-fv", *listed)

        def project():
            if self.topology.exists():
                self.compose(SHORT, "down", "--volumes", "--remove-orphans")

        def volume():
            run(SHORT, "docker", "volume", "rm", "--force", self.name)

        for step in (containers, project, volume):
            try:
                step()
            except (Failed, OSError) as error:
                print(f"::warning::{self.name} is not wholly removed: {error}")


def make(image, previous, out, prefix):
    """Write the fingerprint of a fresh install, and hold the upgrade to it."""
    names = f"{prefix}-fresh", f"{prefix}-upgraded"
    # Before anything is put under clean-up, which would remove that run's.
    volumes = run(SHORT, "docker", "volume", "ls", "--quiet").stdout.split()
    if taken := sorted(set(names) & set(volumes)):
        raise Failed(
            f"the volume {' and '.join(taken)} exists: another run is using it, or "
            "one was killed before it could remove it"
        )
    for each in (image, previous):
        if release_record.APPLICATION.fullmatch(each):
            run(NETWORK, "docker", "pull", "--quiet", each, tries=3)
    expected = "/run/schema-fingerprint.json"
    with tempfile.TemporaryDirectory() as folder:
        # One after the other: they share the networks above.
        fresh, upgraded = (Site(name, folder) for name in names)
        try:
            fresh.install(image)
            out.write_text(fresh.fingerprint().stdout)
        finally:
            fresh.remove()
        # The image's user must read it through the mount below.
        out.chmod(0o644)
        try:
            upgraded.install(previous)
            upgraded.upgrade(image)
            result = upgraded.fingerprint(
                *("--expected", expected),
                options=("--volume", f"{out.resolve()}:{expected}:ro"),
                accept=(EQUAL[0], DIFFERENT[0]),
            )
        finally:
            upgraded.remove()
    print(result.stdout)
    last = (result.stdout.splitlines() or [""])[-1]
    said = result.returncode, last.partition(" ")[0]
    if said == DIFFERENT:
        raise Different(last)
    if said != EQUAL:
        raise ImageFailed(
            "the comparison did not say whether the schemas are equal (exit "
            f"{result.returncode}, last line {last!r})"
        )


def stop(signum, _frame):
    """End on a signal by way of the clean-up, which no second one cuts short."""
    for each in SIGNALS:
        signal.signal(each, lambda *_: None)
    name = signal.Signals(signum).name
    os.write(2, f"Stopped by {name}; removing what was made.\n".encode())
    sys.exit(128 + signum)


def main(argv=None):
    """Run it; the module docstring describes the options."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--image", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--name", default="pk-release-schema")
    start = parser.add_mutually_exclusive_group(required=True)
    start.add_argument("--previous-tag")
    start.add_argument("--previous-image")
    args = parser.parse_args(argv)
    try:
        previous = args.previous_image or previous_image(args.previous_tag)
        make(args.image, previous, args.out, args.name)
    except Different as difference:
        print(
            "::error::Never publish this release: a database upgraded from "
            f"{args.previous_tag or previous} is not what a fresh install is "
            f"({difference}, each named above). Its version is spent: fix the "
            "migrations or the grants, and release the next one, as the summary of "
            "this run's recovery job says."
        )
        return 1
    except ImageFailed as error:
        print(
            f"::error::A release's own command refused or failed: {error}. Its output "
            "is above, and nothing was signed or published. Re-run this run's failed "
            "jobs, once, only if that output names Docker or the runner. Otherwise "
            "this version is spent: fix the cause and release the next one, as the "
            "summary of this run's recovery job says."
        )
        return 1
    except (Failed, release_record.Refused, OSError) as error:
        print(
            f"::error::The schema fingerprint was not made or not compared: {error}. "
            "Nothing was signed or published. Unless the output above shows a fault "
            "of the release itself, re-run this run's failed jobs."
        )
        return 1
    print(
        f"A database upgraded from {previous} equals a fresh install of {args.image}."
    )
    return 0


if __name__ == "__main__":
    for number in SIGNALS:
        signal.signal(number, stop)
    sys.exit(main())
