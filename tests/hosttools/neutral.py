"""A product's layout that is not Sync's, for the shared modules' tests.

The modules every product's host tools will share (``layout``'s
docstring, #3469) are given a product's ``layout.Layout`` rather than
reading Sync's paths. Their own tests give them ``EXAMPLE``, an updater's
layout of a product that is not Sync, laid out as the shared updater's
spec lays out every product's files (HT-R-018): a test that passes only
on Sync's paths or words would fail here. Sync's ``test_imports``
(``tests/sync/host``) checks that it shares none of Sync's.
"""

from pathlib import PurePosixPath

from parishkit.hosttools.layout import Layout, LockFiles

RUN = PurePosixPath("/run")
LIB = PurePosixPath("/usr/local/lib/parishkit-example")

EXAMPLE = Layout(
    product="Example",
    log=PurePosixPath("/var/log/parishkit/example-update.log"),
    log_label="update log",
    locks=LockFiles(
        RUN / "parishkit-example-install.lock",
        RUN / "parishkit-example-install.intent",
        RUN / "parishkit-example-command.lock",
    ),
    work_dir=RUN / "parishkit-example-update",
    lib_dir=LIB,
    cosign=LIB / "cosign",
)
