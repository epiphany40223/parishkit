"""Every migration that was ever in Sync, each with its file's sha256.

``fixtures/migrations.json`` has them, Django's and allauth's too, and
``test_migrations_list.py`` holds Sync's files and ``dbcopy.LEFT`` against it. After
adding a migration, or a package that brings one, run::

    PYTHONPATH=src python -m tests.sync.migrations_list

It adds what is new and takes nothing away. For one that was edited it stops: a server
that ran it before keeps the old form of its tables (``edits`` says what to do).
Where no edit changes anything in a database (a comment, a package's new layout of its
code), name all that were edited, in one call, to accept them::

    PYTHONPATH=src python -m tests.sync.migrations_list auth.0001_initial
"""

import hashlib
import json
import os
import sys
from pathlib import Path

LIST = Path(__file__).parent / "fixtures" / "migrations.json"
COMMAND = "PYTHONPATH=src python -m tests.sync.migrations_list"


def found():
    """This checkout's migrations, by ``app.name``, with their files' sha256."""
    from django.db.migrations.loader import MigrationLoader

    loader = MigrationLoader(None, ignore_no_migrations=True)
    return {
        f"{app}.{name}": hashlib.sha256(
            Path(sys.modules[type(each).__module__].__file__).read_bytes()
        ).hexdigest()
        for (app, name), each in loader.disk_migrations.items()
    }


def edited(kept, now):
    """The migrations whose file is not what it was."""
    return sorted(name for name in kept.keys() & now.keys() if kept[name] != now[name])


def edits(names):
    """What to do about the migrations ``names``, whose files were edited."""
    ours = [name for name in names if name.startswith("sync_")]
    theirs = [name for name in names if not name.startswith("sync_")]
    found = []
    if ours:
        found.append(
            f"{', '.join(ours)}: edited. Servers that ran it keep its old form: take "
            "the edit back, and write a new migration."
        )
    if theirs:
        found.append(
            f"{', '.join(theirs)}: edited by the package's new version. Read what "
            "changed. If it changes a database, do not take that version: servers that "
            "ran the old form would keep it."
        )
    if names:
        found.append(f"If no edit changes a database: {COMMAND} {' '.join(names)}")
    return ["\n".join(found)] if found else []


def problems(kept, now, left):
    """What is wrong between the list ``kept``, the files ``now``, and the names that
    ``left`` Sync; each in words that say what to do."""
    gone = kept.keys() - now.keys() - left
    return [
        *(f"{name} is new: run {COMMAND}" for name in sorted(now.keys() - kept.keys())),
        *(f"{name} is gone: add it to dbcopy.LEFT" for name in sorted(gone)),
        *edits(edited(kept, now)),
        *(
            f"{name} is in dbcopy.LEFT, but Sync has it"
            for name in sorted(left & now.keys())
        ),
        *(
            f"{name} is in dbcopy.LEFT, but was never in Sync"
            for name in sorted(left - kept.keys() - now.keys())
        ),
    ]


def brought_up(kept, now, accepted):
    """The list with what is new in it, and the edits ``accepted`` by name; an edit that
    is not named, or a name that was not edited, is a ``ValueError``."""
    changed = set(edited(kept, now))
    if changed != set(accepted):
        wrong = ", ".join(sorted(changed ^ set(accepted)))
        raise ValueError(f"edited, or named and not edited: {wrong}")
    return dict(sorted({**kept, **now}.items()))


def main(arguments):
    """Bring the file up to date."""
    os.environ["DJANGO_SETTINGS_MODULE"] = "parishkit.sync.settings.test"
    import django

    django.setup()
    kept = json.loads(LIST.read_text()) if LIST.exists() else {}
    try:
        new = brought_up(kept, found(), arguments)
    except ValueError as error:
        print(f"{error}\n{__doc__}", file=sys.stderr)
        return 1
    LIST.write_text(json.dumps(new, indent=2) + "\n")
    print(f"{len(new) - len(kept)} added, {len(arguments)} accepted")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
