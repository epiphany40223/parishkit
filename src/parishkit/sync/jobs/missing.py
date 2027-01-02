"""A job that can't find something its config refers to (modules spec,
Missing references; #2217). A module's author imports ``MissingReference``
from ``context``.

It must never pass for an empty source, which could remove everyone from a
Google Group. So whoever looks an entity up by its ID raises
``MissingReference`` when there is none, and ``reported`` sees to the rest:
the step fails, whatever the job does with the error.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from parishkit.sync.modules import missing, names, references, registry
from parishkit.sync.modules.references import Use
from parishkit.sync.modules.schema import ConfigModel

from .errors import StepFailed, Stopped

LOGGER = logging.getLogger(__name__)
# What was missing in this process's step, in order, once each (by its kind and
# ID as they were given), with its ``why``. Not in a context variable, as a job's
# threads would each have their own.
_noted: dict[str, tuple[Use, str]] = {}


class MissingReference(Exception):
    """The entity of ``kind`` (a key of ``references.KINDS``) with this ID
    doesn't exist, or Sync's account can't see it any more.

    An ``Exception``, so that a job can catch it for each of its rules, leave
    that rule alone and go on with the next. Making one is enough for the
    step to fail in the end, so nobody can swallow it.
    """

    # What is wrong with it, after its name: for a subclass. Empty: it is gone.
    why = ""

    def __init__(self, kind: str, entity_id: int | str):
        self.use = Use(kind, entity_id)
        super().__init__(kind, entity_id)
        # First, so that a job can't swallow the next line's error either.
        _noted[f"{kind} {entity_id!r}"] = self.use, self.why
        names.key_of(kind, entity_id)  # refuses another type of ID

    def __str__(self) -> str:
        """It by its ID, such as "Ministry 4417"."""
        return references.numbered(self.use)


@contextmanager
def reported(
    module: str, config: ConfigModel, record: str | None = None
) -> Iterator[None]:
    """Run a job of ``module`` in this block. If anything that its ``config``
    refers to was missing, the step fails with a reason that names it and the
    rules that use it, also when the job caught the error and went on, or
    gave a reason of its own. ``record`` is the one that a Preview is of.

    That is a failure the job reports, never a crash. An error of any other
    kind stays what it is, and the log then says what was missing.
    """

    def reason() -> str:
        """What was missing, and which rules use it, in plain words."""
        uses, why = [use for use, _ in _noted.values()], dict(_noted.values())
        try:
            tree = registry.tree(module)
            document = config.model_dump(mode="json")
            return missing.described(
                uses,
                lambda use: missing.users(document, tree, use, record),
                why=why,
            )
        except Exception:
            # Such as a locked database, which has the names. The step must
            # fail for what was missing, not for this.
            return missing.described(uses, lambda use: (), why=why, named=False)

    _noted.clear()
    try:
        yield
    except BaseException as error:
        if not _noted:
            raise
        ends = inside(error)
        if not all(isinstance(each, StepFailed | MissingReference) for each in ends):
            # After ``sys.exit`` and a cancelled task too, but not at a stop,
            # which leaves no time for it.
            if not any(isinstance(each, Stopped) for each in ends):
                LOGGER.warning("%s", reason())
            raise
        own = [each for each in ends if isinstance(each, StepFailed)]
        # What was missing comes first, as a long reason is cut at its end.
        said = [reason(), *dict.fromkeys(each.reason for each in own)]
        cause = own[0].__cause__ if own else None
        raise StepFailed(" ".join(said)) from cause
    if _noted:
        raise StepFailed(reason())


def inside(error: BaseException) -> list[BaseException]:
    """``error`` itself, or all that a group of them holds, as a job's task
    group makes."""
    if not isinstance(error, BaseExceptionGroup):
        return [error]
    return [each for part in error.exceptions for each in inside(part)]
