"""Two made-up modules that share a dataset (#2214, task 4).

They are written as real ones would be. ``CENSUS`` is shaped like the
ParishSoft download (#2219): its loader gives records by id, with links to
each other, which a dataset can't hold, so each link becomes an id.
``GREETINGS`` reads the members and looks their family up.
``SOURCE`` stands for the service. All names and addresses are made up.
"""

from parishkit.sync.jobs.context import Context, StepFailed
from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.schema import ConfigModel

HERE = "sync.fake_module.sharing"
PATHS = [f"{HERE}.CENSUS", f"{HERE}.GREETINGS"]
# What the service returns, and what the greetings job sent.
SOURCE: dict[str, dict[int, dict]] = {"families": {}, "members": {}}
SENT: list[str] = []


class NoSettings(ConfigModel):
    """Nothing to set."""


def load() -> dict[str, dict[int, dict]]:
    """The service's records by id, linked both ways as its loader does."""
    families = {key: dict(each) for key, each in SOURCE["families"].items()}
    members = {key: dict(each) for key, each in SOURCE["members"].items()}
    for each in families.values():
        each["py members"] = []
    for each in members.values():
        each["py family"] = families[each["family"]]
        families[each["family"]]["py members"].append(each)
    return {"families": families, "members": members}


def take_census(ctx: Context) -> str:
    """Make the data."""
    data = load()
    phase = ctx.phase("Saving", total=len(data), unit="lists")
    with ctx.datasets.write("census.core", "families", "members") as out:
        for key, family in data["families"].items():
            out.add("families", {"id": key, "name": family["name"]})
        phase.advance()
        for key, member in data["members"].items():
            # The link to the family is its id, which the record has already.
            plain = {k: v for k, v in member.items() if not k.startswith("py ")}
            out.add("members", {"id": key, **plain})
        phase.advance()
    return f"Read {len(data['members'])} members."


def greet(ctx: Context) -> str:
    """Use it: read both to the end, check them, and only then act."""
    families = {
        each["id"]: each["name"]
        for each in ctx.datasets.read("census.core", "families")
    }
    wanted = [
        (each["email"], families[each["family"]])
        for each in ctx.datasets.read("census.core", "members")
    ]
    if not wanted:
        raise StepFailed("The census lists no members.")
    for email, family in wanted:
        ctx.change("Greet", email, family, loses=False)
        if not ctx.preview:
            SENT.append(email)
        ctx.count(added=1)
    return "Greeted them."


CENSUS = Manifest(
    name="census",
    title="Census",
    version="0.1.0",
    description="Makes data for others (made up).",
    config_model=NoSettings,
    jobs=(Job("sync", "Census", None, 600, 120, f"{HERE}.take_census"),),
    produces=("census.core",),
)
GREETINGS = Manifest(
    name="greetings",
    title="Greetings",
    version="0.1.0",
    description="Uses data of another module (made up).",
    config_model=NoSettings,
    jobs=(Job("sync", "Greetings", "every 1h", 600, 120, f"{HERE}.greet"),),
    consumes=("census.core",),
)
