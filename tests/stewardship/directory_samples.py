"""The directory's link presets and a staff viewer for the directory tests."""

from types import SimpleNamespace
from uuid import UUID

from parishkit.stewardship.accounts.policy import Principal

# The directory's closed link presets for each list of Families (reports
# spec, "Response filters"), which the Response dashboard's Lists of
# Families panel linked to until #1537 removed it; saved links still open.
RESPONSE_LIST_PRESETS = {
    "submitted": {"response": "submitted", "responses": "yes", "sort": "submitted"},
    "started": {"response": "started", "responses": "yes"},
    "not-opened": {"response": "never-opened", "responses": "yes"},
    "more-than-once": {
        "response": "more-than-once",
        "responses": "yes",
        "sort": "submissions_desc",
    },
    "data-quality": {"check": "anything"},
}


def viewer(*roles):
    """A request whose admitted principal holds ``roles``."""
    return SimpleNamespace(principal=Principal(UUID(int=1), frozenset(roles)))


# The page's viewer for template tests that expect Family names to link.
STAFF = viewer("staff")
