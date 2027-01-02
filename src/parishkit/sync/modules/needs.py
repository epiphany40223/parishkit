"""Which modules need which others, and the questions about it (modules spec,
"Modules that need one another").

A module needs those that make the datasets it consumes, and what those need in
turn. The manifests say it all, so no module writes anything for this.
"""

from collections.abc import Collection, Iterable

from . import registry
from .manifest import Manifest
from .models import ModuleState

COUNTS = ("three", "four", "five", "six", "seven", "eight", "nine")
# Said on the question's line when it came again, as others are needed by now.
CHANGED = "This has changed since you were asked. Nothing was turned on or off."


def needed(name: str) -> list[Manifest]:
    """What module ``name`` needs to run, each after what it needs itself."""
    makers = {data: each for each in registry.all() for data in each.produces}
    found: dict[str, Manifest] = {}

    def add(module: Manifest) -> None:
        """Add what a module needs. None waits for itself (``check_datasets``)."""
        for data in module.consumes:
            maker = makers[data]
            if maker.name not in found:
                add(maker)
                found[maker.name] = maker

    add(registry.get(name))
    return list(found.values())


def off(name: str) -> list[Manifest]:
    """What module ``name`` needs and is off."""
    on = enabled()
    return [each for each in needed(name) if each.name not in on]


def using(name: str) -> list[Manifest]:
    """The modules that are on and need module ``name``."""
    on = enabled()
    return [
        each
        for each in registry.all()
        if each.name in on and any(name == other.name for other in needed(each.name))
    ]


def enabled() -> set[str]:
    """The names of the modules that are on."""
    return set(
        ModuleState.objects.filter(enabled=True).values_list("module", flat=True)
    )


def question(name: str, on: bool, others: Collection[Manifest]) -> dict:
    """What a person is asked who turns module ``name`` on or off, as ``others``
    are off that it needs, or on and need it."""
    title, called = registry.get(name).title, listed(each.title for each in others)
    one = len(others) == 1
    asked = {"on": on, "names": [each.name for each in others]}
    if not on:
        return asked | {
            "title": f"Turn {title} off?",
            "body": f"{called} {'needs' if one else 'need'} it. "
            f"{'It stays' if one else 'They stay'} on, but "
            f"{'it' if one else 'they'} can't run until {title} is on again.",
            "go": "Turn off",
        }
    all_of_them = "both" if one else f"all {counted(len(others) + 1)}"
    return asked | {
        "title": f"Turn {all_of_them} on?",
        "body": f"{title} needs {called}, which {'is' if one else 'are'} off. It "
        f"can't run without {'it' if one else 'them'}.",
        "go": f"Turn {all_of_them} on",
    }


def outcome(name: str, on: bool, changed: Collection[Manifest]) -> str:
    """What is said once module ``name`` is on or off, and these were really
    ``changed`` for it: somebody else may have been first."""
    title = registry.get(name).title
    others = [each.title for each in changed if each.name != name]
    if not others:
        return f"Saved: {title} is {'on' if on else 'off'}."
    if len(others) == len(changed):
        return f"Turned {listed(others)} on. {title} was on already."
    return f"Turned on, and {listed(others)} too."


def counted(number: int) -> str:
    """Three or more, as a word if it is a short one."""
    return COUNTS[number - 3] if number - 3 < len(COUNTS) else str(number)


def listed(titles: Iterable[str]) -> str:
    """Names in a sentence: A, B and C."""
    *first, last = titles
    return f"{', '.join(first)} and {last}" if first else last
