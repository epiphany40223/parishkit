"""The shared updater's resolution: the release an update would install,
found and verified (host-tooling spec, Resolution and Verification;
#3216, #3526).

Every product's updater finds its target the same way, so the walk is
here, given the product's values (``Source``) and the run it is part of
(a ``flow.Run``: its host, durable store, calls, messages and step).
Stewardship's ``update --check`` calls it and prints what it found. The
engine takes its target from its product's ``releases.resolve``;
Stewardship's (``published.Releases.resolve``) calls this walk.

``Downloads`` makes a run's working directory (``workdir``) and holds
cosign open (``cosign.kept``), once the run holds the product's locks; the
shared installer verifies its own release with it too. Then ``Resolver``:

1. ``newer``: GitHub's public list of releases, a page at a time, no
   token (``releases.listed``), until a page reaches the running release
   (``releases.last_page``), at most ``PAGES`` pages; then the product's
   published releases newer than the running one (``releases.newer``:
   drafts, prereleases and withdrawn releases dropped, HT-R-016, P-5).
2. ``walk``: each of those, oldest first (HT-R-015), its ``release.json``
   and its build-provenance bundle downloaded, the bundle verified for
   that release's exact identity (its release workflow's run of its tag)
   before anything in the record is read (Verification, step 3), then
   the record read (``releases.record``). A release that fails
   verification, or whose record cannot be used, stops the walk:
   something is wrong that a person must look at. One that waits for
   manual prerequisites ends the walk, whatever its floor, as every later
   release waits behind it (P-16); one too new to install over the
   running release (its floor) is passed over. The chosen release is the
   newest that fits before the first that waits.
3. ``check_image``: the chosen release's image, by the digest its record
   names: its signature and both attestations, for the same identity
   (``cosign.verify_calls``, Verification, step 4).

The whole resolution is bounded in time (``LIMIT``), checked before each
page and each release: a host far behind verifies a record per release,
and a slow GitHub or Sigstore must not keep the product's locks for
hours. Each download and each cosign call has its own bound besides.
"""

import contextlib
import dataclasses

from . import cosign, download, releases, workdir
from .supervise import said
from .supervise import status as status_of

# The most pages of GitHub's list read before giving up (100 releases a
# page, every product's): far more than lie between two runs, so a list
# that does not reach the running release by then is not read on.
PAGES = 10
# Each download's name in the working directory, and its time limit, in
# seconds: a page of the list may be a few megabytes of release notes
# (releases.PAGE_LIMIT says why 8 MiB is enough).
PAGE_FILE = "releases.json"
PAGE_TOTAL = 120
ASSET_TOTAL = 60
# cosign's time for a schema fingerprint, far less than its own limit: an
# update waits for it with the change just made (HT-R-043).
FINGERPRINT_VERIFY = 60
# The most seconds the resolution may take, checked before each page and
# each release. A release normally takes a few seconds (two small
# downloads and one cosign check); one at every bound takes about seven
# minutes, so half an hour allows a few slow ones and a month of nightly
# releases at a normal pace.
LIMIT = 30 * 60


class Refused(Exception):
    """The resolution cannot go on: the message says why."""


@dataclasses.dataclass(frozen=True)
class Source:
    """A product's releases as the walk reads them: its records
    (``product``, a ``releases.Product``, whose signer gives each
    release's identity), the cosign that verifies them and where it and
    the downloads go (``pinned``, a ``cosign.Pinned``), and where a
    failure that is the release's, not the host's, is reported."""

    product: object
    pinned: object
    report: str


class Downloads:
    """One run's working directory and cosign, for its downloads and their
    checks: ``source``'s (``Source``), whose ``pin(machine)`` gives cosign's
    name and sha256 there; ``tool`` is what messages call the run's
    ("updater"). ``did`` lists what fetching cosign changed (its directory
    and file, ``cosign.install``), and ``refused`` is the class of the
    working directory's refusals."""

    def __init__(self, source, pin, tool, refused):
        self.source, self.pin, self.tool = source, pin, tool
        self.workdir = workdir.WorkDir(source.pinned.layout, tool, refused)
        self.cosign_fd = None
        self.did = []

    def make(self, run):
        """Make the working directory, then have cosign for this machine
        (kept, or downloaded), open it for the checks, and make its
        ``HOME`` in the working directory."""
        pinned = self.source.pinned
        run.step = f"making the {self.tool}'s working directory"
        self.workdir.make(run.store, run.record)
        run.step = "checking cosign"
        pin = self.pin(run.host.machine())
        cosign.install(
            pinned,
            pin,
            run.plain_run,
            run.store,
            run.say,
            run.record,
            self.did.append,
        )
        self.cosign_fd = cosign.kept(pinned, run.store, pin[1])
        home = run.store.make_dir_at(self.workdir.fd, pinned.home.name, 0o700, 0, 0)
        run.store.close(home)

    def resolver(self, run, running, limit=None):
        """The resolution (``Resolver``), for a host that runs version
        ``running``."""
        return Resolver(
            self.source, run, self.workdir.fd, self.cosign_fd, running, limit
        )

    def close(self, run):
        """Close cosign, if it is open, and remove the working directory
        this run made, whether or not that worked."""
        fd, self.cosign_fd = self.cosign_fd, None
        try:
            if fd is not None:
                run.store.close(fd)
        finally:
            self.workdir.remove(run.store, run.say)


@dataclasses.dataclass(frozen=True)
class Found:
    """What the walk found: ``chosen``, the newest release that fits, as
    (tag, version, ``releases.Record``), or None; ``passed``, those too new
    to install over the running release, as (tag, why); and ``waits``,
    the first that waits for a person, as (tag, why), or None."""

    chosen: object
    passed: tuple
    waits: object


class Resolver:
    """One run's resolution (the module's steps): ``source``'s releases
    newer than the version ``running``, found and verified by ``run`` (a
    ``flow.Run``) in its working directory, open as ``work_fd``, with the
    cosign it holds open as ``cosign_fd``; within ``limit`` seconds from
    now (``LIMIT`` unless a test gives another)."""

    def __init__(self, source, run, work_fd, cosign_fd, running, limit=None):
        self.source = source
        self.run = run
        self.work_fd = work_fd
        self.cosign_fd = cosign_fd
        self.running = running
        self.limit = LIMIT if limit is None else limit
        self.layout = source.pinned.layout
        self.signer = source.product.signer
        self.started = run.host.clock()

    def newer(self):
        """The product's releases newer than the running one (step 1),
        newest first, as (tag, version); GitHub's list read a page at a
        time up to the first page that reaches the running release, every
        entry of each page read in order; more than ``PAGES`` refuses.
        Every entry read is kept as ``listed`` (``releases.Listed``), for
        the update policy's deferral (``timer.Timing.aged``)."""
        found = self.listed = []
        for page in range(1, PAGES + 1):
            what = f"page {page} of GitHub's list of releases"
            self.in_time(f"reading {what}")
            self.fetch(PAGE_FILE, releases.list_url(page), releases.PAGE_LIMIT, what)
            data = self.received(PAGE_FILE, releases.PAGE_LIMIT)
            self.remove(PAGE_FILE)
            entries = releases.listed(data)
            found += entries
            if releases.last_page(entries, self.source.product, self.running):
                return releases.newer(found, self.source.product, self.running)
        raise Refused(
            f"GitHub's first {PAGES} pages of releases hold no "
            f"{self.layout.product} release at or below {self.running}, so the "
            f"newer ones cannot all be found. Report it at {self.source.report}."
        )

    def walk(self, newer):
        """Each of ``newer`` (step 2), oldest first, verified and read
        (``verified``): a release that waits for a person ends the walk
        (P-16), whatever its floor, since every later one waits behind
        it; one too new to install over the running release is passed
        over. Return a ``Found``."""
        chosen, passed, waits = None, [], None
        for tag, version in reversed(newer):
            self.in_time(f"verifying {tag}")
            record = self.verified(tag, version)
            if record.unknown:
                self.run.say(
                    f"{releases.RECORD} of {tag} has fields this updater does not "
                    f"know, which it ignores: {', '.join(record.unknown)}."
                )
            waiting = record.waiting()
            if waiting is not None:
                waits = (tag, waiting)
                break
            floor = record.below_floor(self.running)
            if floor is not None:
                passed.append((tag, floor))
                continue
            chosen = (tag, version, record)
        return Found(chosen, tuple(passed), waits)

    def verified(self, tag, version):
        """Release ``version``'s record, verified (``asset``) and only
        then read (``releases.record``)."""
        names = (releases.RECORD, releases.BUNDLE)
        data = self.asset(tag, version, names, releases.RECORD_LIMIT)
        return releases.record(data, self.source.product, version)

    def fingerprint(self, tag, version):
        """The bytes of release ``version``'s schema fingerprint, verified
        as its record is (HT-R-045), with ``FINGERPRINT_VERIFY`` seconds
        for cosign."""
        names = (releases.FINGERPRINT, releases.FINGERPRINT_BUNDLE)
        limit = releases.FINGERPRINT_LIMIT
        return self.asset(tag, version, names, limit, FINGERPRINT_VERIFY)

    def asset(self, tag, version, names, limit, within=None):
        """The bytes of an asset of release ``version``, at most ``limit``,
        once cosign has verified its bundle for the release's exact
        identity (``within`` seconds, else cosign's own limit); ``names``
        are the asset's and the bundle's. Both files are removed from the
        working directory afterwards, whatever happened."""
        work = self.layout.work_dir
        asset, bundle = names
        limits = (limit, releases.BUNDLE_LIMIT)
        try:
            for name, most in zip(names, limits, strict=True):
                self.run.step = f"downloading {name} of {tag}"
                url = releases.asset_url(tag, name)
                self.fetch(name, url, most, f"{name} of {tag}", tag)
            self.run.step = f"verifying {asset} of {tag}"
            call = cosign.verify_blob_call(
                self.source.pinned,
                self.signer,
                work / asset,
                work / bundle,
                version,
                self.cosign_fd,
            )
            if within is not None:
                call = dataclasses.replace(call, limit=within)
            self.checked(
                call,
                f"{asset} of {tag} is not verified as signed by its "
                f"release workflow for {tag}",
            )
            return self.received(asset, limit)
        finally:
            for name in names:
                self.remove(name)

    def check_image(self, tag, version, record):
        """The chosen release's image, by its digest (step 3): its
        signature, then its build provenance and SBOM attestations, each
        for the release's identity; any that fails refuses."""
        calls = cosign.verify_calls(
            self.source.pinned,
            self.signer,
            record.image,
            self.signer.identity(version),
            self.cosign_fd,
        )
        for call in calls:
            self.run.step = call.what
            self.checked(
                call,
                f"{tag}'s image {record.image} is not verified as signed by its "
                f"release workflow for {tag}",
            )

    def in_time(self, what):
        """Refuse if the resolution has run past its ``limit`` before
        ``what`` begins, and say ``what`` is the step in hand."""
        self.run.step = what
        if self.run.host.clock() - self.started > self.limit:
            raise Refused(
                f"Finding the release to install took more than "
                f"{self.limit // 60} minutes, so it stopped before {what}: GitHub "
                "or Sigstore may be slow. Nothing was installed; try again "
                f"later, and if it happens again report it at {self.source.report}."
            )

    def checked(self, call, refused):
        """Run cosign's ``call``; any end but 0 refuses with ``refused``,
        what cosign said, and that nothing will install it."""
        result = self.run.plain_run(call)
        if status_of(result) != 0:
            tool = self.source.pinned.rerun
            raise Refused(
                f"{refused} ({said(result, 'cosign')}). {tool[:1].upper()}{tool[1:]} "
                "installs nothing it cannot verify; report it at "
                f"{self.source.report}."
            )

    def fetch(self, name, url, limit, what, tag=None):
        """Download ``url`` to ``name`` in the working directory; a
        download that fails refuses in its words, with a hint for 404
        (release ``tag``'s asset, or the list) and for GitHub's limits."""
        total = PAGE_TOTAL if tag is None else ASSET_TOTAL
        try:
            download.fetch(
                self.layout,
                self.run.plain_run,
                self.run.store,
                self.work_fd,
                what,
                url,
                self.layout.work_dir / name,
                limit,
                total,
            )
        except download.Failed as failed:
            if tag is None:
                missing = "Is GitHub's list of releases where it was?"
            else:
                page = releases.page_url(tag)
                missing = f"Is {tag} published with its {name}? See {page}."
            raise Refused(f"{failed}{cosign.hint(failed, missing)}") from None

    def received(self, name, limit):
        """The bytes of the download ``name`` in the working directory."""
        try:
            return download.received(
                self.layout, self.run.store, self.work_fd, name, limit
            )
        except download.Failed as failed:
            raise Refused(str(failed)) from None

    def remove(self, name):
        """Remove ``name`` from the working directory, none there being
        fine; any other failure is the directory's removal's, at cleanup,
        to say."""
        with contextlib.suppress(OSError):
            self.run.store.unlink_at(self.work_fd, name)
