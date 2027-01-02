"""The table of what measure.sh found. ``report.py DIRECTORY``; needs Python
alone. A figure that wasn't measured is a dash, never a zero."""

import sys
from pathlib import Path

MIB = 1024 * 1024
NAMES = ("idle", "one", "two", "three", "greedy")


def megabytes(number: float) -> str:
    """Bytes in whole MB, or a dash."""
    return f"{number / MIB:.0f}" if number else "-"


def figures(text: str) -> dict:
    """One scenario's figures, in bytes."""
    found = {"all": 0, "anon": 0, "kills": 0, "left": 0, "gunicorn": 0, "portal": 0}
    together, steps, ended = {}, {}, False
    for line in text.splitlines():
        kind, *parts = line.split()
        if kind == "C":
            _, current, anon, kills, available = map(int, parts)
            found["all"] = max(found["all"], current)
            found["anon"] = max(found["anon"], anon)
            found["kills"] = max(found["kills"], kills)
            free = available * 1024
            found["left"] = min(found["left"] or free, free)
        elif kind == "P":
            second, what, pid, resident, peak = parts
            if what == "step":
                steps[pid] = max(steps.get(pid, 0), int(peak) * 1024)
                together[second] = together.get(second, 0) + 1
            else:
                found[what] = max(found[what], int(resident) * 1024)
        elif kind == "E":
            ended = True
    return found | {
        "step": max(steps.values(), default=0),
        "together": max(together.values(), default=0),
        "whole": ended,
    }


def main(place: Path) -> int:
    """Print the table, and say what is missing."""
    print((place / "about").read_text())
    print(
        "| | Container at most | of it, processes and /tmp | Portal | Largest step "
        "| Steps at once | Server's memory left | Killed |"
    )
    print("|---|---|---|---|---|---|---|---|")
    missing = []
    for name in NAMES:
        path = place / f"{name}.samples"
        if not path.exists():
            missing.append(name)
            continue
        got = figures(path.read_text())
        if not got["whole"]:
            missing.append(f"{name} (cut off)")
        portal = got["gunicorn"] + got["portal"]
        cells = [megabytes(got["all"]), megabytes(got["anon"]), megabytes(portal)]
        cells += [megabytes(got["step"]), str(got["together"] or "-")]
        cells += [megabytes(got["left"]), str(got["kills"] or "-")]
        print(f"| {name} | {' | '.join(cells)} |")
    print(
        "\nMB. The portal is gunicorn and its worker, by resident memory, which "
        "counts what they share twice."
    )
    for name in NAMES:
        path = place / f"{name}.steps"
        if path.exists():
            print(f"\n{name}:\n{path.read_text()}")
    if missing:
        print("NOT MEASURED:", ", ".join(missing))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
