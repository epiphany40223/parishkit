"""What a Submit put onto a newer form left out (``stale.rebased``, #3371).

``Rebased.notes`` says, in one line each, which of the page's answers a rebase
could not keep. The Submit reply carries them (``notes``) only when there is at
least one, since the Thank You page has no recap of the response (#3627), so a
reply alone cannot tell "put onto a newer form, nothing left out" from "not out
of date". The tests that need that difference read the notes here, from the
real Submit's own call.
"""

from contextlib import contextmanager
from unittest import mock

from parishkit.stewardship.responses import submission


@contextmanager
def rebase_notes():
    """Collect the notes of each rebase the Submits inside it make.

    Yields a list that gets one list of lines per Submit put onto a newer
    form, in order; a Submit that was not out of date adds nothing, so an
    empty list says that no rebase happened. The real ``rebased`` still does
    the work: this only reads its result.
    """
    seen = []
    real = submission.rebased

    def spy(*args, **kwargs):
        """The real rebase, whose notes are kept for the test."""
        result = real(*args, **kwargs)
        seen.append(list(result.notes))
        return result

    with mock.patch.object(submission, "rebased", spy):
        yield seen
