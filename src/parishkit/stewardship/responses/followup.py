"""Local additional-information effects owned by the final-submit transaction."""

from uuid import uuid4

from django.db.models import F

from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.storage import StorageInvariantError

from .models import AdditionalInformationItem
from .open_answers import same_answers


def derive_additional_information(submission, prior):
    """Replace/withdraw actionable text without creating work for repeated text.

    A Testing submission makes, replaces and withdraws its own rehearsal's
    request as a live one does a live one (#3151). A Testing submission from
    before migration 0238 made none: while the Family's rehearsal has none,
    its earlier text reads as none, so this submission makes the request
    (the submission's own guard checks the same).
    """
    require_work_order()
    items = AdditionalInformationItem.objects.filter(
        same_answers(submission, "submission__"),
        submission__family_id=submission.family_id,
    )
    text = submission.answers["additional_information"]
    previous_text = prior.answers["additional_information"] if prior else ""
    if submission.mode == "test" and previous_text and not items.exists():
        previous_text = ""
    if text == previous_text:
        return None
    current = list(
        items.select_for_update(of=("self",)).filter(disposition="current_actionable")[
            :2
        ]
    )
    if len(current) > 1:
        raise StorageInvariantError("The Family follow-up selection is inconsistent.")
    replacement_id = uuid4() if text else None
    for old in current:
        AdditionalInformationItem.objects.filter(pk=old.pk).update(
            disposition="superseded" if text else "withdrawn",
            replacement_id=replacement_id,
            version=F("version") + 1,
        )
    if text:
        return AdditionalInformationItem.objects.create(
            id=replacement_id,
            submission=submission,
            text=text,
            actor_id=submission.family_id,
        )
    return None
