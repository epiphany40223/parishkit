"""Which rows of a review list's file are Late (#4329).

A response submitted at or after the campaign's end is late (#2294): only
Staff's Open form can submit then. The page's chip compares each row with the
end that the Admin chrome read (``components/review-worklist.html``). A file
has no chrome, so it reads the end once here, for all its rows, and says the
page's words (``review_worklist.LATE``) in the row's Stage: a word beside the
Submitted time would make a spreadsheet's date text. A census change that the
parish added (``added``) answers nothing, so neither says it (#4343).
"""

from parishkit.stewardship.campaigns.models import Campaign


def is_late(submitted_at, ends_at):
    """Whether a response came at or after the campaign's end, as the page tells."""
    return bool(submitted_at and ends_at and submitted_at >= ends_at)


def mark_late(campaign_id, rows):
    """Set ``late`` on each row dict, in one read of the campaign's end, or in none
    without a row."""
    if not rows:
        return
    ends_at = Campaign.objects.values_list(
        "active_configuration__ends_at", flat=True
    ).get(pk=campaign_id)
    for row in rows:
        row["late"] = not row.get("added") and is_late(row["submitted_at"], ends_at)
