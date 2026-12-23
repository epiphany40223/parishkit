"""Finish the campaign's rows (#527), for ``finish-campaign.html``."""

from django import template

from parishkit.stewardship.accounts import finish_campaign, review_work

register = template.Library()


@register.simple_tag(takes_context=True)
def finish_checklist(context):
    """Return ``finish_campaign.checklist`` for this render; see that function.

    A tag rather than a view value because the review counts and the emails
    that may not have arrived are read by the chrome's context processor, at
    render time (as Home's ``review_panels``).
    """
    review = review_work.with_counts(
        getattr(context, "request", None), context["review"]
    )
    return finish_campaign.checklist(
        context.get("admin_chrome") or {}, review, context["facts"]
    )
