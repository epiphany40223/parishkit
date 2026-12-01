"""A status line's markup as Sync's templates draw it, in its one shape
(Sync UI spec, "Status lines"): its outcome part, the polite live region,
then its reason part, not live, inside the line."""


def part(line, which, text=""):
    """The rendered markup of ``line``'s ``which`` part ("outcome" or
    "reason") holding ``text``."""
    live = ' role="status"' if which == "outcome" else ""
    return f'<span id="{line}-{which}" data-line-part="{which}"{live}>{text}</span>'


def parts(line, outcome="", reason=""):
    """Both parts of ``line``, as its template draws them."""
    return (
        f'<span class="status-words">{part(line, "outcome", outcome)}'
        f"{part(line, 'reason', reason)}</span>"
    )
