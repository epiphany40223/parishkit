"""A scoped browser projection: effective values only, never competing values."""

from zoneinfo import ZoneInfo

from parishkit.parishsoft import HEAD_MEMBER_TYPES
from parishkit.stewardship.accounts.branding_context import campaign_artwork
from parishkit.stewardship.campaigns.family_pages import (
    attend_page,
    boxes_off,
    has_text,
    own_pages,
    page_order,
    questions,
    usual_order,
)
from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.pipeline import Shown
from parishkit.stewardship.source.family_names import (
    family_display_name,
    name_placeholders,
)
from parishkit.stewardship.web.presentation import parish_date, parish_instant

from .card_answers import earlier_card_answers
from .census import (
    ADDRESS_LIMITS,
    FORM_FIELDS,
    HOUSEHOLD_FIELDS,
    address_complete,
    country_choices,
    form_address,
    us_region_choices,
    us_regions,
)
from .comparison import ValueKind
from .effective import (
    RESOLVED_EXECUTIONS,
    census_submission,
    effective_field,
    effective_fields,
    effective_household,
    proposal_index,
)
from .financial import household_pronoun
from .financial_presentation import financial_presentation
from .inputs import ADDITIONAL_MAX_LENGTH, MEMBER_FIELDS
from .member_census import browser_value
from .member_names import birth_year, shown_name, suffix_words, told_apart
from .member_requests import MAX_PROPOSED_MEMBERS
from .merge import KnownValue
from .ministry_requests import PEOPLE, last_answers, ministry_presentation
from .models import Submission
from .on_the_way import members_on_the_way
from .page_content import family_page_slots, public_substitutions, render_pages
from .questions import drawn_questions
from .reviewed import (
    CENSUS,
    FINANCIAL,
    MINISTRY,
    census_additions,
    census_fields,
    census_key,
    drawn_entries,
    entries_of,
    financial_draw,
    proposed_draw,
)


def form_presentation(
    form, *, as_drawn=False, answered=frozenset(), earlier_boxes=True
):
    """Materialize under the issuance lock and only from its exact retained inputs.

    Baseline references/digests, raw proposals, hidden current-source values and
    administrative edits are deliberately not serialized. The browser receives
    one opaque baseline reference and the complete authorized editable schema.
    ``as_drawn`` draws an open form as its page did, with a change the parish
    added that was withdrawn since, for its Submit's ``stale.rebased`` (#3371).
    ``answered`` are then the Members whose Ministries the Submit answers for.
    ``earlier_boxes`` is False for the form that Submit is put onto, which nobody
    sees: its "cannot participate" is what is stored for a person the page did not
    ask about, and an older Yes there would ask for leaves that nobody did (#3490).
    """
    require_work_order()
    baseline = form.baseline
    prior = (
        Submission.objects.get(pk=baseline.prior_submission_id)
        if baseline.prior_submission_id
        else None
    )
    census = "census" in form.inputs.modules
    census_prior = census_submission(prior) if census else None
    # A form drawn as the reviewed form (#1705) draws each item from
    # the shown items its baseline recorded; every other form keeps the
    # Effective-value merge of the Family's own answers.
    reviewed = baseline.shown_items if baseline.reviewed_view else None
    census_shown = entries_of(reviewed, CENSUS) if census else []
    # The census fields drawn with a change the parish added (#2008), which
    # the browser marks "Added by the parish".
    additions = census_additions(census_shown, withdrawn=as_drawn)
    added = frozenset(
        key
        for key, entry in drawn_entries(census_shown, additions).items()
        if entry["shown"] == Shown.PARISH
    )
    if census and reviewed is not None:
        values = census_fields(form.inputs, census_shown, additions)
    elif census:
        values = effective_fields(form.inputs, prior)
    else:
        values = tuple(effective_field(field) for field in form.inputs.fields)
    proposals = proposal_index(prior) if census else {}
    # The census items the reviewed form shows as carried forward, so an
    # entered move or death request is still presented in its state.
    carried = frozenset(
        census_key(entry) for entry in census_shown if entry["shown"] != "baseline"
    )
    family = {
        field.field: field.effective.value.value
        for field in values
        if field.entity == "family" and field.field not in HOUSEHOLD_FIELDS
    }
    indexed = {
        (field.identity, field.field): field.effective
        for field in values
        if field.entity == "member"
    }
    members, names = [], []
    relationships = {
        field.identity: field.effective.value.value
        for field in values
        if field.entity == "member_context" and field.field == "relationship"
    }
    context = {
        (field.identity, field.field): field.effective.value.value
        for field in values
        if field.entity == "member_context"
    }
    people = _people(form.inputs, indexed, context, census)
    apart = told_apart(people)
    # Heads of household first (#3259). Only the order shown: every answer is
    # keyed by the Member's DUID.
    for identifier in form.inputs.shown_duids:
        fields = []
        for definition in MEMBER_FIELDS if census else ():
            effective = indexed[identifier, definition.name]
            fields.append(
                {
                    "name": definition.name,
                    "label": definition.label,
                    "required": definition.required,
                    "max_length": definition.max_length,
                    "kind": definition.kind.value,
                    "choices": list(definition.choices),
                    "value": browser_value(
                        definition,
                        effective.value,
                        previous_unknown=bool(
                            definition.name == "birth_date"
                            and census_prior
                            and str(identifier) in census_prior.answers["members"]
                            and census_prior.answers["members"][str(identifier)].get(
                                "birth_date", ""
                            )
                            is None
                        ),
                    ),
                    "available": effective.value.available,
                    "changed": effective.changed,
                    "conflict": effective.conflict,
                    "added": ("member", str(identifier), definition.name) in added,
                }
            )
        first, last, *_ = people[identifier]
        # Separate names for the salutation, so the browser payload does not
        # grow. A listed Member whose source relationship is a head role is one
        # of the Family's active heads (the source's active_head_duids are its
        # head-role Members who are active, and only active Members are listed).
        names.append(
            {
                "first": first,
                "last": last,
                "head": relationships.get(identifier) in HEAD_MEMBER_TYPES,
            }
        )
        members.append(
            {
                "id": str(identifier),
                "fields": fields,
                "relationship": relationships.get(identifier),
                "display_name": shown_name(
                    people[identifier], apart.get(identifier, ())
                ),
                # The fields that ``display_name`` adds to tell namesakes
                # apart (#4180). A page whose names can be typed over writes
                # the name itself, from what those fields hold now.
                **(
                    {"told_apart": list(apart[identifier])}
                    if census and identifier in apart
                    else {}
                ),
                "request": _terminal_presentation(
                    identifier,
                    indexed,
                    proposals,
                    carried,
                    census_prior.answers["members"].get(str(identifier))
                    if census_prior
                    else None,
                )
                if census
                else None,
            }
        )
    campaign = CampaignConfiguration.objects.get(
        configuration_id=baseline.configuration_id,
        record_id=baseline.family.campaign_id,
    )
    if census and reviewed is not None:
        proposed = _proposed_rows(proposed_draw(census_shown))
    else:
        proposed = _proposed_presentation(prior) if census else []
    composition = (
        effective_household(form.inputs.member_duids, prior) if not census else None
    )
    unavailable = composition.terminal_members if composition else frozenset()
    if composition and as_drawn:
        # Without the census, a form has a Member reported moved or deceased
        # only while Staff's mark on the report stands (#3336), and no baseline
        # records the mark. Only the page knows whether it had them.
        unavailable = composition.reported_members - answered
    ministries = ministry_presentation(
        form.inputs.ministries,
        entries_of(reviewed, MINISTRY),
        terminal_members=frozenset(row["id"] for row in members if row["request"]),
        proposed_members=frozenset(row["id"] for row in proposed),
        unavailable_members=unavailable,
    )
    member_count = (
        sum(not member["request"] for member in members) + len(proposed)
        if census
        else composition.member_count
    )
    # The parish's design of the three "cannot" boxes (#1063). One that is off is
    # not asked, and an earlier Yes to it is passed over with all it caused.
    off = boxes_off(campaign.values)
    service = _service_presentation(
        ministries, prior, earlier=earlier_boxes, box="cannot_serve" not in off
    )
    content = _page_content(
        baseline, campaign, family, names, member_count, form.inputs.financial
    )
    attend = "welcome" if "cannot_attend" in off else attend_page(campaign.values)
    if attend == "closing" and "closing" not in content:
        # Closing's only words were placeholders without a value now, so the form has
        # no such page. The box must still be asked.
        attend = "welcome"
    # The parish's own questions, each with its page and the Family's last answer.
    asked = drawn_questions(
        questions(campaign.values), prior, closing="closing" in content
    )
    order = page_order(campaign.values)
    if attend != "welcome" or asked:
        # Review has the box's section, and each question's answer, where its page
        # stands, so the script needs the order, also the usual one.
        order = order or usual_order(campaign.values)
    own = [
        {"key": slot, "title": title}
        for slot, title in own_pages(campaign.values).items()
        if slot in content
    ]
    return {
        "baseline": str(baseline.pk),
        "testing": baseline.mode == "test",
        "parish_name": form.inputs.parish_name,
        "today": _now().astimezone(ZoneInfo(campaign.timezone)).date().isoformat(),
        "family": family,
        "modules": list(form.inputs.modules),
        "effective_member_count": member_count,
        "household": _household_presentation(values, added) if census else None,
        "members": members,
        "proposed_members": proposed,
        "ministries": ministries,
        "service": service,
        # What the Family answered on the cards last time (#3319, #3376).
        "card_answers": earlier_card_answers(
            census_prior,
            prior,
            members=frozenset(row["id"] for row in members if not row["request"]),
            drawn=indexed,
            household={
                field.field: field.effective.value.value
                for field in values
                if field.entity == "family" and field.field in HOUSEHOLD_FIELDS
            },
            ministries=ministries,
        ),
        "cannot_attend": bool(
            "cannot_attend" not in off and prior and prior.answers.get("cannot_attend")
        ),
        "financial": financial_presentation(
            form.inputs.financial,
            prior,
            parish_name=form.inputs.parish_name,
            shown=financial_draw(entries_of(reviewed, FINANCIAL), prior)
            if reviewed is not None
            else None,
            cannot_give="cannot_give" not in off,
        ),
        # A line for each person the parish entered whom the form does not list
        # yet (#3738), for the page for adding people.
        "on_the_way": members_on_the_way(prior, form.inputs.member_duids)
        if census
        else [],
        "max_proposed_members": MAX_PROPOSED_MEMBERS if census else 0,
        "new_member_fields": [
            {
                "name": field.name,
                "label": field.label,
                "required": field.required,
                "max_length": field.max_length,
                "kind": field.kind.value,
                "choices": list(field.choices),
                "value": "",
                "available": False,
                "changed": False,
                "conflict": False,
            }
            for field in MEMBER_FIELDS
            if census
        ],
        "additional_enabled": campaign.values["additional_information"],
        "additional_max_length": ADDITIONAL_MAX_LENGTH,
        "additional_information": prior.answers["additional_information"]
        if prior and campaign.values["additional_information"]
        else "",
        # The baseline's prior submission is already scoped to this session's
        # mode and, in Testing, its rehearsal epoch; the welcome page banner
        # tells a returning Family when they last submitted.
        "last_submitted_at": prior.submitted_at.isoformat() if prior else None,
        "last_submitted_display": parish_instant(prior.submitted_at, campaign.timezone)
        if prior
        else None,
        "content": content,
        # Optional campaign banner and page icons (#248); absent when unset.
        "images": campaign_artwork(campaign.values),
        # The parish's own page order (#1063); absent for the built-in one.
        **({"page_order": order} if order else {}),
        # The parish's own pages; absent without any.
        **({"own_pages": own} if own else {}),
        # The "cannot" boxes it switched off, and the page of "cannot attend", by
        # its text's slot; each absent unless the parish changed it.
        **({"boxes_off": sorted(off)} if off else {}),
        **({"attend_page": attend} if attend != "welcome" else {}),
        **({"questions": asked} if asked else {}),
    }


def _people(inputs, indexed, context, census):
    """Each listed Member's ``(first, last, suffix, birth year)``.

    With the census, the values the form draws. Without it, ParishSoft's name,
    and the last two only for Members who share a name (``inputs.alike``).
    """
    if census:
        return {
            key: (
                indexed[key, "first_name"].value.value or "",
                indexed[key, "last_name"].value.value or "",
                suffix_words(indexed[key, "suffix"].value.value),
                birth_year(indexed[key, "birth_date"].value.value),
            )
            for key in inputs.shown_duids
        }
    alike = {key: tuple(rest) for key, *rest in inputs.alike}
    return {
        key: (
            context.get((key, "first_name")) or "",
            context.get((key, "last_name")) or "",
            *alike.get(key, ("", "")),
        )
        for key in inputs.shown_duids
    }


def _service_presentation(ministries, prior, *, earlier=True, box=True):
    """ "Cannot participate" for each Member on the Ministry page: the Family's last
    answer, not only its latest response's (``last_answers``, #3491).

    Kept apart from the Ministry entries (whose shape is the Ministry answer)
    but keyed by the same identities. Stored talents (#970) are never shown.

    Without the ``box``, which the campaign switched off (#1063), nobody is checked.
    Whoever was then stopped every Ministry by that alone, so those stops are taken out
    of ``ministries``, as if the Family had unchecked the box: the form draws each as
    going on, and its Submit takes the Family's own requests back. (One that the
    parish added stays, as after unchecking.) They stay in the form's shown
    items, which that needs (``ministry_rule.judge``). An older Yes counts here too, for
    a stale Submit's form as well: it takes stops back and asks for none.
    """
    if ministries is None:
        return None
    people = {(kind, key) for group, kind in PEOPLE for key in ministries[group]}
    checked = {
        person
        for person, (unable, _) in last_answers(
            prior, people, earlier=earlier or not box
        ).items()
        if unable and person in people
    }
    if not box:
        for kind, key in checked:
            if kind == "member":
                ministries["members"][key]["leave"] = []
        checked = set()
    # A tab loaded before #970 runs the old family-v1.js, which reads this
    # list whenever it takes a refreshed form; it must stay an empty list
    # until no such tab can remain open.
    result = {"talent_options": []}
    for group, kind in PEOPLE:
        result[group] = {
            key: {"cannot_serve": (kind, key) in checked} for key in ministries[group]
        }
    return result


def _terminal_presentation(
    identifier, indexed, proposals, carried=frozenset(), answered=None
):
    """Expose only effective terminal choices, not hidden source or Admin edits.

    An entered terminal request is no longer presented, except on a
    reviewed form, which shows it in its state until it is Confirmed
    (``carried``: the census items that form shows carried forward).
    ``answered`` is the Family's last census answer for the Member. A Member who
    was reported moved, then deceased, has both while the move is entered and
    not yet read by a refresh: the form shows the one the Family gave last
    (#3292).
    """
    for name in sorted(
        ("moved_household", "deceased_status"),
        key=lambda name: name not in (answered or {}),
    ):
        key = ("member", str(identifier), name)
        proposal = proposals.get(key)
        if (
            proposal is not None
            and proposal.execution in RESOLVED_EXECUTIONS
            and key not in carried
        ):
            continue
        effective = indexed[identifier, name]
        if effective.value.value is True:
            result = {name: True, "confirmed": True}
            if name == "deceased_status":
                result["death_date"] = (
                    indexed[identifier, "death_date"].value.value or ""
                )
            return result
    return None


def _proposed_presentation(prior):
    """Keep local identity stable on revisit while excluding resolved manual work."""
    return _proposed_rows(
        (key, row)
        for (entity, key, name), row in sorted(proposal_index(prior).items())
        if entity == "proposed_member"
        and name == "new_member"
        and row.execution not in RESOLVED_EXECUTIONS | {"cancelled", "superseded"}
        # Not one that says the Family took its New Member back (#3292).
        and row.submitted_value is not None
    )


def _proposed_rows(pairs):
    """The browser shape of each (local key, New Member change) pair, in order."""
    return [
        {
            "id": key,
            "relationship": "Proposed household member",
            "fields": [
                {
                    "name": field.name,
                    "label": field.label,
                    "required": field.required,
                    "max_length": field.max_length,
                    "kind": field.kind.value,
                    "choices": list(field.choices),
                    "value": browser_value(
                        field,
                        KnownValue(True, row.submitted_value[field.name]),
                        previous_unknown=field.name == "birth_date",
                    ),
                    "available": True,
                    "changed": True,
                    "conflict": False,
                }
                for field in MEMBER_FIELDS
            ],
        }
        for key, row in pairs
    ]


def _household_presentation(values, added=frozenset()):
    """Expose effective household values once, without raw competing source data.

    ``added`` are the census fields drawn with a change the parish added
    (#2008); a Family address among them is marked ``added``. An address
    the form would refuse as drawn (ParishSoft's is missing a part, or its
    country cannot be told, #3257) is marked ``incomplete``, so the page
    asks the Family to complete it.
    """
    indexed = {
        field.field: field.effective for field in values if field.entity == "family"
    }
    fields = []
    for definition in FORM_FIELDS:
        effective = indexed[definition.name]
        value = effective.value.value
        if address := definition.kind is ValueKind.ADDRESS:
            value = form_address(value)
        fields.append(
            {
                "name": definition.name,
                "label": definition.label,
                "kind": definition.kind.value,
                "value": value,
                "incomplete": address and not address_complete(value),
                "available": effective.value.available,
                "changed": effective.changed,
                "conflict": effective.conflict,
                "added": any(
                    entity == "family" and field == definition.name
                    for entity, _key, field in added
                ),
            }
        )
    return {
        "fields": fields,
        "address_limits": dict(ADDRESS_LIMITS),
        "countries": country_choices(),
        "us_regions": sorted(us_regions()),
        "us_region_choices": us_region_choices(),
    }


def _page_content(baseline, campaign, family, names, member_count, financial):
    """Render selected immutable blocks through the existing inert sanitizer.

    Email-only credential substitutions are empty in the authenticated flow;
    rendering a page must never mint or decrypt a link/code. All Family names
    come from the effective projection, not a second, competing source read;
    ``names`` holds each listed Member's first and last name, in page order,
    and whether the Member is a head of household. The name placeholders are
    built by the rule the Family email uses, so both name the same people.
    """
    substitutions = public_substitutions(baseline.configuration.parish, campaign)
    substitutions.update(
        name_placeholders(
            family_display_name(family),
            [name for name in names if name["head"]],
            names,
        ),
        family_url="/family/",
        pronoun=household_pronoun(member_count),
    )
    if financial is not None:
        period = financial.definition.upcoming
        start, end = parish_date(period.start), parish_date(period.end)
        substitutions.update(
            financial_start=start,
            financial_end=end,
            financial_period=f"{start} – {end}",
        )
    slots = family_page_slots(campaign.values)
    pages = render_pages(baseline.configuration_id, campaign, slots, substitutions)
    # An Admin takes the optional Closing page out by deleting it, which removes
    # its text (#1063); markup with no visible text must not add an empty page.
    # A text that places a form part comes in pieces, of which every second is a name.
    closing = pages.get("closing", "")
    if not has_text(closing if type(closing) is str else "".join(closing[::2])):
        pages.pop("closing", None)
    return pages
