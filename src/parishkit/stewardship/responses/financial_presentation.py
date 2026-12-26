"""Financial display exposes only scoped aggregates and the Family's own intent."""

from parishkit.stewardship.web.content import render_template
from parishkit.stewardship.web.presentation import parish_date, period_years

from .financial import (
    FREQUENCIES,
    MAX_PLEDGE_CENTS,
    SHARE_TEXT_LIMIT,
    household_pronoun,
)


def option_labels(option, definition, *, parish_name):
    """Pre-render inert wording variants; the browser never evaluates a template."""
    start, end = definition.upcoming.start, definition.upcoming.end
    substitutions = {
        "parish_name": parish_name,
        "campaign_year": definition.campaign_year,
        "financial_start": parish_date(start),
        "financial_end": parish_date(end),
        "financial_period": f"{parish_date(start)} – {parish_date(end)}",
    }
    return {
        key: render_template(
            option.label, substitutions | {"pronoun": household_pronoun(count)}
        )
        for key, count in (("none", 0), ("one", 1), ("many", 2))
    }


def financial_presentation(inputs, prior, *, parish_name, shown=None, cannot_give=True):
    """Keep unavailable source data distinct from blank new or prior pledge answers.

    ``shown`` is the pledge answer a reviewed form shows (#1705: an edited
    pledge's reviewer's amount and frequency), or None to show the Family's
    own last answer, as every other form does. ``cannot_give`` is whether the form
    has the "cannot contribute" box (#1063): without it an earlier Yes is passed
    over with its $0, so the Family is asked for a pledge. An amount that Staff
    entered since is a pledge, and is drawn.
    """
    if inputs is None:
        return None
    definition = inputs.definition
    previous = prior.answers.get("financial") if prior else None
    if previous is not None and shown is not None:
        previous = shown
    if not cannot_give and previous and previous.get("cannot_give"):
        previous = None
    # The form shows the share methods the campaign offers now (#3371): one an
    # earlier response chose that is no longer offered is left out, and so is
    # a note on a method that no longer takes one. Only Testing can change them:
    # a live campaign's share options are locked.
    offered = {option.id: option for option in definition.options}
    answers = {
        "annual_pledge": previous["annual_pledge"] if previous else "",
        "frequency": previous["frequency"] if previous else "",
        "shares": {
            key: note if offered[key].free_text else ""
            for key, note in (previous["shares"] if previous else {}).items()
            if key in offered
        },
        "cannot_give": bool(previous and previous.get("cannot_give")),
    }
    options = [
        {
            "id": option.id,
            "free_text": option.free_text,
            "labels": option_labels(option, definition, parish_name=parish_name),
        }
        for option in definition.options
    ]
    return {
        "upcoming": {
            "start": definition.upcoming.start.isoformat(),
            "end": definition.upcoming.end.isoformat(),
            "label": (
                f"{parish_date(definition.upcoming.start)} – "
                f"{parish_date(definition.upcoming.end)}"
            ),
        },
        "comparison": {
            "start": definition.comparison.start.isoformat(),
            "end": definition.comparison.end.isoformat(),
            "label": (
                f"{parish_date(definition.comparison.start)} – "
                f"{parish_date(definition.comparison.end)}"
            ),
            # "towards your 2026 pledge": the same rule as year_label (#1923).
            "years": period_years(
                definition.comparison.start, definition.comparison.end
            ),
        },
        "year_label": definition.year_label,
        "pledge": inputs.pledge.document() | {"display": inputs.pledge.family_display},
        "contributions": inputs.contributions.document()
        | {"display": inputs.contributions.family_display},
        "observed_at": inputs.observation.observed_at.isoformat()
        if inputs.observation
        else None,
        "through_date": inputs.observation.through_date.isoformat()
        if inputs.observation
        else None,
        "options": options,
        # A tab loaded before #3371 runs the family-v1.js of its day, which
        # reads this list; it stays empty until no such tab can remain open.
        "unavailable_options": [],
        "answers": answers,
        "previously_submitted": previous is not None,
        "max_pledge_cents": MAX_PLEDGE_CENTS,
        "share_text_limit": SHARE_TEXT_LIMIT,
        "frequencies": dict(FREQUENCIES),
    }
