"""The Families counted populations' words, untranslated (#2324).

They are spelled only here; ``reports.participation.SCOPE_LABELS``
translates them for every page, caption and export. This module imports
nothing (pk-admin's ``export exact create`` built its ``--help`` text from
these words before Django's settings were configured, until #2780 retired
it).
"""


def gettext_noop(message):
    """Mark ``message`` for translation and return it as is.

    Django's own ``gettext_noop`` reads its settings, which this module
    does not need; this one has the same name, so message extraction
    still finds the words.
    """
    return message


SCOPE_WORDS = {
    "historical": gettext_noop("Including Families that left"),
    "current": gettext_noop("In this campaign today"),
}
