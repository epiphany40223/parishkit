"""The Logs and Audit pages' search box, turned into a safe FTS5 query.

People type words and "quoted phrases"; FTS5 has a query language of its
own (``AND``, ``OR``, ``NOT``, ``NEAR(…)``, ``col:``, ``^``, ``-``, ``+``),
which a person must never trip over by accident. So every term is quoted
for FTS5, which makes any operator plain text, with its own ``"`` doubled;
the terms are joined with ``AND``; and a word typed with a trailing ``*`` is
a prefix (``"memb"*``). The result is always passed as a bound parameter.

* Outside a phrase, whitespace, control characters and lone surrogates
  (which SQLite cannot be sent) separate words. A ``"`` that starts a word
  opens a phrase; inside a word it is part of the word (``O"Brien``).
* Inside a phrase, the next ``"`` closes it; control characters and lone
  surrogates become spaces. A phrase never closed is refused
  (``UNBALANCED``).
* A term with no letter or digit (``-``, ``^``, ``*``) matches nothing the
  index holds, so it is dropped; text with no term left is refused
  (``NOTHING``).

Logging spec, Search and export.
"""

import unicodedata

UNBALANCED = 'A quote is not closed. Add the closing " or remove the opening one.'
NOTHING = "Type a word or number to search for."
# What the person is told when SQLite still refuses a query (``query``
# logs the error itself).
FAILED = "Sync couldn't search for that. Try fewer or simpler words."


class SearchError(ValueError):
    """The search text cannot be searched for; ``str()`` is the message."""


def _clean(char: str) -> str:
    """``char``, or a space for a control character or a lone surrogate."""
    return " " if unicodedata.category(char) in ("Cc", "Cs") else char


def terms(text: str) -> list[tuple[str, bool]]:
    """Split ``text`` into (term, prefix) pairs, as described above.

    Raises ``SearchError(UNBALANCED)`` for a phrase that is never closed.
    Terms are returned as typed, including ones with nothing searchable.
    """
    found: list[tuple[str, bool]] = []
    text = "".join(_clean(char) for char in text)
    index = 0
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        if text[index] == '"':
            close = text.find('"', index + 1)
            if close < 0:
                raise SearchError(UNBALANCED)
            term, index = text[index + 1 : close], close + 1
            # A ``*`` right after the closing quote makes the phrase a prefix.
            prefix = text.startswith("*", index)
            index += prefix
            found.append((term, prefix))
            continue
        end = index
        while end < len(text) and not text[end].isspace():
            end += 1
        word, index = text[index:end], end
        stripped = word.rstrip("*")
        found.append((stripped, stripped != word))
    return found


def searchable(term: str) -> bool:
    """Whether ``term`` has a character FTS5's tokenizer indexes.

    SQLite's ``unicode61`` tokenizer keeps letters and numbers and splits on
    everything else, so a term without either can match nothing.
    """
    return any(char.isalnum() for char in term)


def to_match(text: str) -> str:
    """The FTS5 ``MATCH`` expression for the search text ``text``.

    Raises ``SearchError`` with the person's message for an unbalanced
    quote or text with nothing searchable.
    """
    quoted = [
        '"' + term.replace('"', '""') + '"' + ("*" if prefix else "")
        for term, prefix in terms(text)
        if searchable(term)
    ]
    if not quoted:
        raise SearchError(NOTHING)
    return " AND ".join(quoted)
