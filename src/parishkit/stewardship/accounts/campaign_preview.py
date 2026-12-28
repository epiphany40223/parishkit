"""Human-readable campaign diffs never expose configuration UUIDs as UI labels."""

import logging
from time import monotonic

from django.db import DatabaseError
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from parishkit.stewardship.campaigns.active_roles import inactive_words
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.service_status import record_limit

from .ministries_without_leader import EFFECT_SECONDS, leader_role_effect

LABELS = {
    "name": _("Campaign name"),
    "year_label": _("Stewardship year label"),
    "timezone": _("Campaign time zone"),
    "start_date": _("Campaign start date"),
    "end_date": _("Campaign end date"),
    "modules": _("Enabled modules"),
    "ministry_duids": _("Included Ministries"),
    "financial": _("Commitment and comparison periods"),
    "share_options": _("Share options"),
    "content_versions": _("Included content blocks"),
    "additional_information": _("Collect additional information"),
    "ministry_leader_roles": _("Ministry leader roles"),
    "ministry_inactive_roles": _("Roles that count as active"),
}
MODULES = {
    "census": _("Census"),
    "ministry": _("Ministry stewardship"),
    "financial": _("Financial stewardship"),
}
SLOTS = {
    "welcome": _("Welcome"),
    "review": _("Review"),
    "thank_you": _("Thank you"),
    "closing": _("Closing page"),
    "additional": _("Additional information"),
    **MODULES,
}


def _choices(ids, choices):
    """Name each chosen Ministry or fund, never its DUID (#1123).

    A retained ID with no current choice stays visible as "Unavailable", so
    the review still counts it, without inventing a replacement name.
    """
    names = dict(choices)
    return ", ".join(str(names.get(str(key), _("Unavailable"))) for key in ids) or str(
        _("None")
    )


def display_value(key, value, *, ministries=(), funds=()):
    """Use exact civil dates and translated labels instead of Python repr output."""
    if key == "ministry_inactive_roles":
        return inactive_words(value)
    if value is None:
        return str(_("Not set"))
    if key == "modules":
        return ", ".join(str(MODULES[name]) for name in value)
    if key == "ministry_duids":
        return _choices(value, ministries)
    if key == "additional_information":
        return str(_("Yes") if value else _("No"))
    if key == "content_versions":
        return ", ".join(str(SLOTS[name]) for name in value) or str(_("None"))
    if key == "ministry_leader_roles":
        return ", ".join(value)
    if key == "share_options":
        return "; ".join(row["label"] for row in value) or str(_("None"))
    if key == "financial":
        return "\n".join(
            [
                _("Commitment period: %(start)s through %(end)s") % value,
                _("Pledge funds: %(funds)s")
                % {"funds": _choices(value["fund_duids"], funds)},
                _("Comparison: %(comparison_start)s through %(comparison_end)s")
                % value,
                _("Comparison funds: %(funds)s")
                % {"funds": _choices(value["comparison_fund_duids"], funds)},
            ]
        )
    return str(value)


# How many Ministries the saved line names in each list (#4054).
NAMED_MINISTRIES = 5


def ministries_words(removed, added):
    """What a saved change took out of the campaign's Ministries and put in.

    ``removed`` and ``added`` are display names; each list is named in name
    order, up to ``NAMED_MINISTRIES`` and then "and N more". What left comes
    first, since a slip there is the one nobody else sees. None when neither
    has any. Plain text: whoever draws it escapes it.
    """
    if not removed and not added:
        return None

    def named(names):
        """One list in words."""
        names = sorted((str(name) for name in names), key=str.casefold)
        shown = ", ".join(names[:NAMED_MINISTRIES])
        more = len(names) - NAMED_MINISTRIES
        if more > 0:
            return _("%(names)s and %(count)s more") % {"names": shown, "count": more}
        return shown or _("none")

    return _("Ministries removed: %(removed)s. Ministries added: %(added)s.") % {
        "removed": named(removed),
        "added": named(added),
    }


def describe_changes(before, after, *, ministries=(), funds=()):
    """The receiving template escapes labels and values; none are marked safe."""
    return [
        {
            "label": LABELS[key],
            "before": display_value(
                key, before.get(key), ministries=ministries, funds=funds
            ),
            "after": display_value(key, value, ministries=ministries, funds=funds),
        }
        for key, value in after.items()
        if before.get(key) != value
    ]


NO_LEADER_DATA = _(
    "No ParishSoft data has been loaded yet, so this review can't say who gains or "
    "loses Ministries."
)
NOT_COUNTED = _(
    "Who gains or loses Ministries couldn't be counted. You can still apply this "
    "change."
)
NOBODY_AFFECTED = _("Nobody gains or loses a Ministry by this change.")


def leader_effect(before, after):
    """What a change of the Ministry leader roles does, for its review (#3801).

    ``before`` and ``after`` are the campaign's values now and as reviewed.
    Returns ``words`` and ``as_of``: when the ParishSoft data they come from
    became current, or None without numbers. One query (``leader_role_effect``);
    it only reads, and names nobody. The numbers only inform, so a count that
    fails or takes too long never stops the review: it is logged, without values,
    and the words say so.
    """
    started = monotonic()
    try:
        effect = leader_role_effect(before, after)
    except DatabaseError as error:
        if not record_limit(
            error, monotonic() - started, statement_seconds=EFFECT_SECONDS
        ):
            emit_failure(
                error,
                event=Event.REPORT_SHAPING_FAILED,
                level=logging.WARNING,
                name_class=True,
            )
        return {"words": str(NOT_COUNTED), "as_of": None}
    if effect is None:
        return {"words": str(NO_LEADER_DATA), "as_of": None}
    return {"words": " ".join(_effect_sentences(effect)), "as_of": effect.as_of}


def _effect_sentences(effect):
    """Who loses Ministries, who gains them, then the Ministries with no leader.

    A number of people that is zero is left out, and so is the last sentence
    when the change has nothing to do with it or every Ministry has a leader.
    """
    sentences = []
    if effect.losing > effect.losing_all:
        sentences.append(
            ngettext(
                "%(count)s person will lose at least one Ministry.",
                "%(count)s people will lose at least one Ministry.",
                effect.losing,
            )
            % {"count": f"{effect.losing:,}"}
        )
        if effect.losing_all:
            sentences.append(
                _("%(count)s of them will no longer lead any.")
                % {"count": f"{effect.losing_all:,}"}
            )
    elif effect.losing:
        sentences.append(
            ngettext(
                "%(count)s person will no longer lead any Ministry.",
                "%(count)s people will no longer lead any Ministry.",
                effect.losing,
            )
            % {"count": f"{effect.losing:,}"}
        )
    if effect.gaining:
        sentences.append(
            ngettext(
                "%(count)s person will gain at least one Ministry.",
                "%(count)s people will gain at least one Ministry.",
                effect.gaining,
            )
            % {"count": f"{effect.gaining:,}"}
        )
    touched = bool(sentences)
    if not touched:
        sentences.append(str(NOBODY_AFFECTED))
    unled = (effect.unled_before, effect.unled_after)
    if any(unled) and (touched or unled[0] != unled[1]):
        sentences.append(
            _(
                "%(after)s of this campaign's Ministries will have no leader "
                "(now %(before)s)."
            )
            % {"after": f"{unled[1]:,}", "before": f"{unled[0]:,}"}
        )
    return sentences
