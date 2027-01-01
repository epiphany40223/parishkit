"""The fake quadlet generator: what ``SyncHost.run`` answers its dry run with.

The host-tooling spec's Testing (The host boundary). The tools run it through
bash, which names the directory of the units (``oneoff.DRY_RUN``), and through
bash alone, so this stands for bash too. As Podman 4.9's does, with
``--dryrun`` it says "Loading source unit file" for each unit, then for each it
can use prints the service, headed ``---NAME.service---``, and ends with 0; or
it says what is wrong with a unit and ends with 1. Wrong are: a key that is not
Podman's (``UNKNOWN`` stands for any), and a container with no image. A file
whose name is no unit's it passes over, and with no unit at all it ends with 0.

``calls`` has the directories it was given. Anything else that bash is asked
fails the test. Part of the fake host's harness, held to the structural rules.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from hosttools.fakeprogram import Outcome, ended

from parishkit.sync.host import oneoff, paths

UNKNOWN = "NoSuchKey="
KINDS = {"container": "", "volume": "-volume", "network": "-network"}


@dataclass
class FakeQuadlet:
    """The generator, with the fake host's ``names`` and ``read``."""

    names: Callable
    read: Callable
    calls: list = field(default_factory=list)

    def __call__(self, argv, call):
        """Answer one dry run."""
        arguments = tuple(argv)
        if arguments[:-1] != (*oneoff.DRY_RUN, str(paths.GENERATOR)):
            raise AssertionError(f"the fake quadlet does not model: {arguments}")
        where = arguments[-1]
        self.calls.append(where)
        said, printed, failed = [], [], False
        for name in sorted(self.names(where)):
            stem, _, kind = name.rpartition(".")
            if kind not in KINDS:
                continue
            path = PurePosixPath(where) / name
            said.append(f"quadlet-generator[1]: Loading source unit file {path}")
            lines = self.read(path).decode().splitlines()
            wrong = [line for line in lines if line.startswith(UNKNOWN)]
            if kind == "container" and not [x for x in lines if x.startswith("Image=")]:
                wrong.append("no Image or Rootfs key specified")
            if wrong:
                said.append(f'quadlet-generator[1]: converting "{name}": {wrong[0]}')
                failed = True
            else:
                printed += [f"---{stem}{KINDS[kind]}.service---", "[Service]", ""]
        text = "".join(f"{line}\n" for line in said + printed)
        return ended(Outcome(1 if failed else 0, text.encode()), call)
