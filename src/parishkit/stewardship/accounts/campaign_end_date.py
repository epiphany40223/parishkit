"""Campaign settings' review of a live campaign's end date (#912).

A live campaign's settings are locked, but its end date may still move
(``campaigns.live_end_date``). Campaign settings leaves that field open, and
its one Review changes (#1119) reviews it in the shared review dialog. The
review is the Dates and mail schedules review of the same change
(``schedule_changes.build_preview``), built from the campaign's saved
schedules left as they are, so both pages validate the same candidate and
sign the same preview. A Ministry
leader role change made in the same Review joins that campaign update
(``extra``). When the new date would leave an invitation or Reminder outside
the campaign, the review is refused, naming that page's combined date-change
review, where each such mailing is rescheduled or removed in the same change.
"""

from django import forms
from django.core import signing
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.web.admin_forms import AdminForm
from parishkit.stewardship.web.presentation import parish_date
from parishkit.stewardship.web.refusals import Refusal, UserFacingStale

from .admin_editing import refuse_other_changes
from .schedule_changes import build_preview, preview_salt
from .schedule_forms import OUTSIDE_CAMPAIGN

# What the review says about Family access and Family-facing dates.
FAMILY_ACCESS = _(
    "Family codes and links already sent keep working until the new end date."
)
CAMPAIGN_END_TEXT = _(
    "Pages and emails that show the end date use the new date from now on; "
    "emails already sent keep the date they showed."
)
BLOCKING = _(
    "Email from an affected schedule is being sent now, or its result is "
    "unknown. Review again once it has finished."
)
# Saved mail the new date would strand, and where it is resolved.
STRANDED = _(
    "Some scheduled emails would no longer fit the campaign, such as "
    "invitations or Reminders after the new end date."
)
STRANDED_FIX = _(
    "Change the end date together with those mailings on Dates and mail "
    "schedules: reschedule or delete each one there."
)
STRANDED_LINK = _("Change the end date and its mailings")
# What the page says while the live check (#944) is out or cannot answer.
CHECKING = _("Checking the end date…")
CHECK_FAILED = _(
    "Couldn't check this end date. Check your connection, then change the "
    "date or reload the page."
)
SIGNED_OUT = _("Your sign-in has ended. Sign in again, then reload the page.")


class LiveEndDateForm(AdminForm):
    """The one date a live campaign may still change, against the applied digest."""

    end_date = forms.DateField(
        label=_("Campaign end date"),
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text=_(
            "The last day Families can respond. Choose a later day to extend "
            "the campaign or an earlier one to end it sooner."
        ),
    )
    base_digest = forms.RegexField(
        regex=r"^[0-9a-f]{64}$", max_length=64, widget=forms.HiddenInput
    )


def signed_for(token, campaign_id):
    """Whether ``token`` is a schedule preview signed for this campaign.

    Campaign settings confirms two kinds of review: a draft's settings and a
    live campaign's end date, which is signed as a schedule change. This
    only picks the salt; ``confirm_intent`` checks the token in full.
    """
    try:
        signing.loads(token, salt=preview_salt(campaign_id))
    except signing.BadSignature:
        return False
    return True


def end_review(service, actor, state, campaign, form, live_at, *, extra=None):
    """Review the posted end date; return the review or why it is refused.

    ``state`` is ``campaign_views._state``'s and ``live_at`` the instant
    ``schedule_reads.live_end_at`` found the change open at. ``extra`` maps
    other live-editable campaign values changed in the same Review (the
    Ministry role lists, #1119) to their new values; they join the one
    campaign update, and the review describes them after the end date.
    Returns ``{"review": ...}`` with the signed preview, or
    ``{"refusal": ...}`` (with a ``link`` when mail must be resolved first),
    or ``{}`` when the form itself is invalid.
    """
    from parishkit.stewardship.admin_changes import form_data

    from .campaign_preview import describe_changes
    from .campaign_views import _with_leader_roles
    from .content_views import _records
    from .schedule_forms import Schedules, ScheduleWindow
    from .schedule_reads import campaign_schedules

    configuration = state[0]
    digest = configuration.active_configuration.digest
    if not form.is_valid():
        return {}
    refuse_other_changes(form.cleaned_data["base_digest"], configuration)
    end_date = form.cleaned_data["end_date"].isoformat()
    previous = campaign.active_configuration.values
    saved = campaign_schedules(configuration, campaign.pk)
    # The schedules exactly as saved, as the Dates and mail schedules page
    # would post them with only the end date changed.
    data, _rows = form_data(
        {"window": {"end_date": end_date}, "schedules": []},
        saved,
        previous,
        editable=False,
        base_digest=digest,
        end_only=True,
    )
    window = ScheduleWindow(
        data, prefix="window", previous=previous, editable=False, live_at=live_at
    )
    schedules = Schedules(
        data,
        prefix="schedules",
        templates=_records(configuration, campaign.pk),
        campaign_id=campaign.pk,
        campaign=previous,
        previous=saved,
    )
    context = build_preview(
        service,
        actor,
        state,
        campaign,
        window,
        schedules,
        base_digest=digest,
        salt=preview_salt(campaign.pk),
        campaign_values=extra,
    )
    if context is None:
        if stranded(schedules):
            # The date itself is fine, but saved mail no longer fits: an
            # invitation or Reminder after a shortened end. Each one is
            # resolved in the combined review, which applies them with the
            # date (the schedule forms' own errors say which).
            url = (
                reverse("admin:schedule_settings")
                + "?"
                + urlencode({"end_date": end_date})
            )
            return {
                "refusal": Refusal(STRANDED, fix=STRANDED_FIX),
                "link": {"url": url, "label": STRANDED_LINK},
            }
        # Any other problem, with the date or a saved schedule, in its own
        # words (the window's, then each schedule's).
        return {"refusal": Refusal(" ".join(form_messages(window, schedules)))}
    if context["blocking"]:
        return {"refusal": Refusal(BLOCKING)}
    replanned = [
        {
            "label": change["label"],
            "before": _("As scheduled"),
            "after": _("Re-planned for the new dates"),
        }
        for change in context["changes"]
    ]
    return {
        "review": {
            "changes": [
                {
                    "label": _("Campaign end date"),
                    "before": parish_date(form.initial["end_date"]),
                    "after": parish_date(form.cleaned_data["end_date"]),
                },
                *replanned,
                *describe_changes(_with_leader_roles(previous), extra or {}),
            ],
            # An earlier end is final once it has passed, so that comes first (#4366).
            "notes": [
                *([context["closes"]] if context["closes"] else []),
                FAMILY_ACCESS,
                CAMPAIGN_END_TEXT,
            ],
            # The ids of the schedules re-planned, for the command line (#463).
            "replanned": [change["id"] for change in context["changes"]],
            # Report emails owed one for send times already passed (#3776).
            "past": context["past"],
            "preview": context["preview"],
        }
    }


def stranded(schedules):
    """Whether a saved mailing is refused only for falling outside the campaign."""
    return any(
        form.has_error("date", code=OUTSIDE_CAMPAIGN) for form in schedules.forms
    )


def form_messages(window, schedules):
    """Every error of the bound window and schedule forms, in their own words."""
    return [
        str(item)
        for errors in (
            *window.errors.values(),
            schedules.non_form_errors(),
            *(errors for form in schedules.forms for errors in form.errors.values()),
        )
        for item in errors
    ]


# The live check's words for a page out of date, short because its line has little
# room; Save stays unavailable meanwhile, so these are the only ones shown.
END_STALE = _(
    "This page changed in another tab or session. Copy what you typed, then "
    "reload the page."
)
# The live check's answer once the end date can no longer change at all.
END_LOCKED = _(
    "The end date can't change now: the campaign closed or background work "
    "started. Reload this page."
)


def end_check(service, actor, state, campaign, form, live_at):
    """What keeps a typed end date from being reviewed, for the live check (#944).

    Campaign settings checks the end date as it is typed, through a no-save
    request (``campaign_views.campaign_end_date_check``), so Review changes
    stays unavailable while the date cannot be reviewed. The answer is the
    Review's own (``end_review``) with nothing recorded: ``{}`` when Review
    may go ahead, else ``{"message": ..., "link": ...}``, the words shown at
    the field and, for mail stranded outside the new window, the link to the
    combined review (whose words then stand in for the refusal's fix).
    """
    try:
        region = end_review(service, actor, state, campaign, form, live_at)
    except UserFacingStale as error:
        stale = error.reason == "stale_page"
        region = {"refusal": Refusal(END_STALE) if stale else error.refusal}
    if "review" in region:
        return {}
    refusal, link = region.get("refusal"), region.get("link")
    if refusal is None:
        # The form itself refused the date (empty or unreadable).
        texts = [item for errors in form.errors.values() for item in errors]
    else:
        texts = [refusal.message] if link else [refusal.message, refusal.fix]
    return {"message": " ".join(str(text) for text in texts if text), "link": link}


def longest_answer():
    """The longest words the end date's reserved line may show (#1119).

    The line keeps room for these, sized by an invisible copy of them
    (``.field-error-size``), so no answer of the live check, nor a refused
    Review's error, ever needs more room than the line has and moves the
    settings below it: stranded mail with its link, a page out of date, a
    check that cannot answer, or an end date that can no longer change.
    """
    return max(
        (
            f"{STRANDED} {STRANDED_LINK}",
            f"{STRANDED} {STRANDED_FIX}",
            str(END_STALE),
            str(CHECK_FAILED),
            str(SIGNED_OUT),
            str(END_LOCKED),
        ),
        key=len,
    )
