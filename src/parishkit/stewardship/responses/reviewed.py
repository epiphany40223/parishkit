"""The reviewed Family form (#1705): what a live form shows, recorded and read back.

A live Family form shows each item's **shown value** (review pipeline spec,
"Reviewed Family form"): the Family's own answer, the reviewer's value or
the current baseline, by the item's stage (``pipeline.shown_value``). When
the form is issued, its baseline records one **shown item** per census,
Ministry or pledge item in force (``shown_items``), and the submit judges
each item against the value the form showed, read back from the immutable
rows the entry names, never recomputed from the item's state at submit:

- a census entry names the ``ProposedChange`` and, for a reviewer's value,
  the ``ProposalReview`` that set it;
- a Ministry entry names the ``MinistryRequest`` and, for an Edit, the
  ``MinistryWorkflowRevision`` that carried another Ministry forward;
- the pledge entry names the Family's current live response and, for an
  edited pledge, the ``PledgeReview`` that recorded the reviewer's value.

No value is copied into an entry. ``shown_items`` builds the entries when
a form is issued and ``carry_over`` keeps an untouched item's earlier entry
when a refresh replaces an open form; the ``*_draw`` functions draw the
form from the entries, and the ``*_shown`` functions read a shown value
back for the submit's comparison, so the form and the submit read the same
value. A Testing form is drawn this way from its own rehearsal's items
(#3151).
"""

from dataclasses import replace
from typing import NamedTuple

from django.db.models import F

from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.pipeline import (
    Decision,
    Shown,
    Stage,
    Stream,
    census_placement,
    shown_value,
)

from .census import FAMILY_FIELDS, inferred_country, one_spaced
from .comparison import ValueKind, value_key
from .effective import (
    CLOSED_EXECUTIONS,
    answered_otherwise,
    effective_household,
)
from .home_address import (
    answer_key,
    counted_value,
    mailing_answers,
    only_country_differs,
)
from .member_census import MEMBER_FIELDS
from .member_requests import REQUEST_FIELDS
from .merge import EffectiveValue, KnownValue, MergeState
from .ministry_rule import Standing, stands_for
from .models import CensusAddition, ProposalReview, ProposedChange
from .taken_back import NO_REPORT, takes_report_back

CENSUS = Stream.CENSUS.value
MINISTRY = Stream.MINISTRY.value
FINANCIAL = Stream.FINANCIAL.value
# Executions that leave an item in history: it has no version in force.
HISTORY_EXECUTIONS = frozenset({"cancelled", "superseded"})
MINISTRY_HISTORY = frozenset({"cancelled", "superseded"})
# A Ministry request's state in ``ministry_rule``, by its stage.
STANDING_STATES = {
    Stage.TO_REVIEW: "open",
    Stage.TO_ENTER_BY_HAND: "accepted",
    Stage.ENTERED_BY_HAND: "entered",
    Stage.IGNORED: "ignored",
    Stage.CONFIRMED: "confirmed",
}
# Each census field's comparison kind, by (entity, field).
KINDS = {
    **{("family", field.name): field.kind for field in FAMILY_FIELDS},
    **{
        ("member", field.name): field.kind
        for field in (*MEMBER_FIELDS, *REQUEST_FIELDS)
    },
    ("proposed_member", "new_member"): ValueKind.MEMBER,
}
# The fields a census change the parish added (#1710) is drawn in on the
# reviewed form (#2008): a Member's ordinary fields and the Family's home
# address, every field census Add offers but a death date, which the form
# presents only inside a deceased request. Not the mailing address, which
# the form no longer shows (#3274): an addition of one made before stands by
# itself, whatever the Family submits.
PARISH_FIELDS = frozenset(
    {("member", field.name) for field in MEMBER_FIELDS} | {("family", "home_address")}
)
# A Member's fields of plain text, such as a name. The others have rules of
# their own: a phone, say, is compared by its digits.
TEXT_FIELDS = frozenset(
    field.name for field in MEMBER_FIELDS if field.kind is ValueKind.TEXT
)
# A census answer the response does not give (a field it does not present,
# a proposed Member it no longer lists), told apart from a known null.
ABSENT = object()


class SubmittedPage(NamedTuple):
    """What a Submit says of the items its own page showed, when the form is out of
    date and the Submit is put onto a fresh one (#3371).

    ``shown`` are the page's Ministry entries, by request id, and ``since`` the
    Family's response it was drawn after (its ``family_version``). ``choices`` are
    the Ministry choices it sends, by (entity, key), and ``removed`` the New
    Members it showed and no longer has.
    """

    shown: dict
    since: int
    choices: dict
    removed: frozenset


def census_key(entry):
    """A census entry's item identity: (entity, entity key, field)."""
    return (entry["entity"], entry["key"], entry["field"])


def entries_of(shown_items, stream):
    """The entries of one stream in a baseline's or response's ``shown_items``."""
    return [entry for entry in shown_items or () if entry["stream"] == stream]


def same(kind, left, right):
    """Whether two census values are the same by the field's canonical comparison."""
    return value_key(kind, left) == value_key(kind, right)


def census_answer(answers, entity, key, field):
    """A response's answer for one census item, or ``ABSENT`` when it gives none."""
    if entity == "family":
        return answers["family"].get(field, ABSENT)
    if entity == "proposed_member":
        return answers["proposed_members"].get(key, ABSENT)
    return (answers["members"].get(key) or {}).get(field, ABSENT)


# --- Census ----------------------------------------------------------------


def edit_review(row):
    """The review row whose Edit set ``row``'s reviewer's value, or None.

    Every review row records the change's whole resulting review state, so
    the latest one on the change holds its current reviewer's value. A
    same-answer successor made before the reviewed form carried its
    predecessor's value without a review of its own, so the search walks
    back along the replaced changes. Only an edited change is searched; it
    is rare, and each step is one query.
    """
    current = row
    while current is not None:
        review = (
            ProposalReview.objects.filter(proposal=current)
            .order_by("-expected_version")
            .first()
        )
        if review is not None:
            matches = review.admin_value_set and review.admin_value == row.admin_value
            return review if matches else None
        current = ProposedChange.objects.filter(superseded_by=current).first()
    return None


def entered_members(family, keys):
    """The New Members among ``keys`` (local ids) whom Staff have entered in
    ParishSoft: their changes, by id."""
    from .effective import ENTERED_EXECUTIONS

    return {
        row.entity_key: row
        for row in ProposedChange.objects.filter(
            submission__family=family,
            entity_kind="proposed_member",
            entity_key__in=keys,
            execution__in=ENTERED_EXECUTIONS,
        ).order_by("submission__family_version")
    }


def _but_for_country(row, held, carried):
    """Whether ParishSoft's address ``held`` is the ``carried`` one of ``row``, a
    home address change, but for the country, which ParishSoft cannot hold (#3270).

    In another spelling too, as the refresh confirms it (#4361), when the form
    would ask for the country: a Family abroad would give it again, a change with
    nothing for Staff to enter. A US address asks for none, so the form shows how
    ParishSoft writes it.
    """
    if only_country_differs(held, carried):
        return True
    key = answer_key(KnownValue(row.baseline_available, row.baseline_value), carried)
    return (
        key(carried) is not None
        and key(held) == key(carried)
        and carried["country"] != ""
        and not inferred_country(held)
    )


def remembered_country(row, placement, source, last):
    """Which value a Confirmed or Ignored home address change still shows, or None.

    ParishSoft has no country, so its address alone would ask a Family abroad
    for it at every visit, and each answer would be a change with nothing for
    Staff to enter (#3270). While ``source``, ParishSoft's address, is the
    change's but for the country (``_but_for_country``), the form shows the
    change's: the reviewer's once Staff edited it, else the Family's. Any other
    address there is shown as it is. Not for a change that ``last``, the Family's
    latest census response, answered otherwise.

    An address that reads as a US one asks for nothing, so it stays United States
    when Staff ignored the change, or once a later response gave ParishSoft's own:
    the Family set an edited country back, which makes no change of its own.
    """
    if row.field != "home_address" or placement.stage not in (
        Stage.CONFIRMED,
        Stage.IGNORED,
    ):
        return None
    edited = placement.decision is Decision.ACCEPTED_EDITED
    carried = row.admin_value if edited else row.submitted_value
    if not _but_for_country(row, source.value, carried) or answered_otherwise(
        last, row
    ):
        return None
    if inferred_country(source.value) and (
        placement.stage is Stage.IGNORED
        or (
            row.submission_id != last.pk
            and same(
                ValueKind.ADDRESS,
                last.answers["family"]["home_address"],
                source.value,
            )
        )
    ):
        return None
    return Shown.REVIEWER if edited else Shown.FAMILY


def census_entries(inputs, prior, family=None, removed=frozenset()):
    """One shown item per census item in force for the Family's form.

    ``prior`` is the Family's latest live response. An item is a change of
    ``effective.proposal_index``'s selection that is not history; Confirmed
    and report-only changes record none (the form shows the plain baseline),
    but for a country only the change has (``remembered_country``, #3270).
    A refresh check places a final change, as the Census changes page does.
    An Ignored item shows the baseline where the form shows it as an answer
    (a Member's field, request or New Member, or the home address or email
    opt-out ParishSoft has, #3257, #3273), else the Family's own answer.
    So does a change that took an entered report back (#3292): the Member as
    ParishSoft has them, and no New Member.
    A change of an earlier response, open or entered, that the Family's last one
    answered otherwise records none: the last answer wins (#3295; "One open
    change for each field").
    With ``family`` (the ``FamilyCampaign``), a field with a standing change
    the parish added has one more entry (``parish_entries``). ``removed`` are the
    New Members a Submit takes off its page: one that Staff entered meanwhile has
    an entry, so that taking them back reaches Staff (#3292, #3371).
    """
    if prior is None or "census" not in inputs.modules:
        return []
    from .census_resolution import updates_on
    from .effective import census_submission, proposal_index
    from .refresh_checks import FINAL_EXECUTIONS, check_states

    # Only for the stage's sake: an accepted change shows the same value
    # whoever carries it into ParishSoft (``pipeline.shown_value``, #3713).
    updates = updates_on()
    last = census_submission(prior)
    sources = {
        (field.entity, str(field.identity), field.field): field.source
        for field in inputs.fields
    }
    # A New Member entered in ParishSoft is not shown: the next refresh lists
    # the Member itself (``AddedMemberLink``), so the form would show the person
    # twice; the Family's response leaves it out, as before the reviewed
    # form, and its refresh check judges it. Until that refresh the page for
    # adding people names the person (``on_the_way``, #3738).
    rows = [
        row
        for row in proposal_index(prior).values()
        if row.execution not in HISTORY_EXECUTIONS
        and not (
            row.entity_kind == "proposed_member"
            and row.execution in ("published", "resolved_external")
        )
    ]
    if removed:
        rows += entered_members(family, removed).values()
    final = [row for row in rows if row.execution in FINAL_EXECUTIONS]
    checks = check_states(
        proposals=[row.pk for row in final],
        versions={str(row.pk): row.version for row in final},
    )
    entries = []
    # Each field's change that is not Ignored, whatever its stage (a
    # Confirmed one records no shown item): a change the parish added is
    # not shown over one newer than it or still open (``parish_entries``).
    answered = {
        (row.entity_kind, row.entity_key, row.field): row
        for row in rows
        if row.decision != "ignored"
    }
    for row in rows:
        check = checks.get(str(row.pk))
        placement = census_placement(
            decision=row.decision,
            execution=row.execution,
            handling=row.handling,
            entity_kind=row.entity_kind,
            admin_value_set=row.admin_value_set,
            updates_on=updates,
            check=check.outcome if check else None,
        )
        if placement is None:
            continue
        source = sources.get(
            (row.entity_kind, row.entity_key, row.field), KnownValue(False)
        )
        showable = row.entity_kind == "proposed_member" or (
            row.entity_kind in {"member", "family"} and source.available
        )
        found = shown_value(Stream.CENSUS, placement, baseline_shown=showable)
        shown = remembered_country(row, placement, source, last) or (
            found and found.shown
        )
        if shown is None:
            continue
        decision = None
        if takes_report_back(row):
            shown = Shown.BASELINE
        if shown is Shown.REVIEWER:
            review = edit_review(row)
            # A reviewer's value with no review row behind it cannot be read
            # back; the form shows the Family's answer rather than guess, or
            # ParishSoft's value once that is Confirmed.
            if review is None and placement.stage is Stage.CONFIRMED:
                continue
            if review is None:
                shown = Shown.FAMILY
            else:
                decision = str(review.pk)
        if (
            shown is not Shown.BASELINE
            and row.submission_id != last.pk
            and answered_otherwise(last, row)
        ):
            continue
        entries.append(
            {
                "stream": CENSUS,
                "entity": row.entity_kind,
                "key": row.entity_key,
                "field": row.field,
                "item": str(row.pk),
                "version": row.version,
                "decision": decision,
                "shown": shown.value,
            }
        )
    if family is not None:
        entries.extend(parish_entries(inputs, family, answered))
    return entries


def parish_entries(inputs, family, answered):
    """The shown items of a Family's standing census changes the parish added.

    One per field (#2008, review pipeline spec, "What the reviewed form
    shows"), naming the addition, for a field of ``PARISH_FIELDS`` the form
    presents: its open addition, else its newest Entered by hand one
    (``models.standing_additions``), which stands only while ParishSoft
    still has the value it had when the change was added (once that value
    changes, the form shows ParishSoft's). A field whose change in
    ``answered`` (each field's change that is not Ignored, whatever its
    stage) is newer than the addition, or still open, shows the Family's
    answer instead: the later one, or one reopened under an addition before
    census Back to review refused that
    (``census_resolution.covered_by_addition``), whose shown item an
    unchanged submit would otherwise lose. ``version`` and ``decision`` are
    null: an addition has no version a Family response keeps or replaces.
    """
    from .models import standing_additions

    sources = {
        (field.entity, str(field.identity), field.field): field
        for field in inputs.fields
        if (field.entity, field.field) in PARISH_FIELDS
    }
    standing = {}
    for addition in standing_additions(family):
        standing[(addition.entity_kind, addition.entity_key, addition.field)] = addition
    result = []
    for key, addition in standing.items():
        field = sources.get(key)
        change = answered.get(key)
        if field is None or (
            change is not None
            and (
                change.created_at > addition.created_at
                or change.execution not in CLOSED_EXECUTIONS
            )
        ):
            continue
        if not addition.is_open and not _unchanged_since(field, addition.baseline):
            continue
        result.append(
            {
                "stream": CENSUS,
                "entity": addition.entity_kind,
                "key": addition.entity_key,
                "field": addition.field,
                "item": str(addition.pk),
                "version": None,
                "decision": None,
                "shown": Shown.PARISH.value,
            }
        )
    return result


def _unchanged_since(field, recorded):
    """Whether ``field``'s ParishSoft value is still ``recorded``.

    ``recorded`` is ParishSoft's value of the field when a change was added
    to it (an addition's ``baseline``, ``{"available", "value"}``, or None
    where the source had no such field), compared by the field's canonical
    comparison; an unavailable value equals only an unavailable one.
    """
    before = KnownValue(
        bool(recorded and recorded["available"]),
        recorded["value"] if recorded else None,
    )
    now = field.source
    if not (before.available and now.available):
        return before.available == now.available
    return same(field.kind, before.value, now.value)


def census_rows(entries):
    """The changes and edit reviews the census ``entries`` name, by id text.

    An entry naming a change the parish added (``parish``) is left out:
    ``census_additions`` reads those.
    """
    entries = [entry for entry in entries if entry["shown"] != Shown.PARISH]
    rows = ProposedChange.objects.in_bulk([entry["item"] for entry in entries])
    reviews = ProposalReview.objects.in_bulk(
        [entry["decision"] for entry in entries if entry["decision"]]
    )
    return {str(key): row for key, row in rows.items()}, {
        str(key): review for key, review in reviews.items()
    }


def census_additions(entries, *, withdrawn=False):
    """The additions the ``parish`` census ``entries`` name, by id text.

    A withdrawn addition is left out: the form never draws one, and its
    entry is never left as shown (a form that shows one is stale,
    ``withdrawn_shown``). ``withdrawn`` keeps it, to draw an open form as its
    page did (#3371). One query, none when no entry names one.
    """
    ids = [entry["item"] for entry in entries if entry["shown"] == Shown.PARISH]
    if not ids:
        return {}
    rows = CensusAddition.objects.filter(pk__in=ids)
    if not withdrawn:
        rows = rows.exclude(resolutions__action="withdrawn")
    return {str(row.pk): row for row in rows}


def withdrawn_shown(shown_items):
    """Whether a form's ``shown_items`` name a change the parish added since withdrawn.

    Its submit is then put onto the current form (review pipeline spec,
    "Reviewed form concurrency"): the Family never sends, as if it were still
    the parish's, a value Staff took back while the form was open.
    """
    entries = entries_of(shown_items, CENSUS)
    named = {entry["item"] for entry in entries if entry["shown"] == Shown.PARISH}
    return bool(named) and named != set(census_additions(entries))


def parish_left_as_shown(entry, addition, answer):
    """Whether ``answer`` leaves a ``parish`` entry's added value as shown (rule 1).

    ``addition`` is the change the entry names (None when it is withdrawn).
    The answer then makes no Family change, and the addition and any earlier
    change of the field stay as they are; the submission check (frozen file
    0170) admits the same.
    """
    kind = KINDS[entry["entity"], entry["field"]]
    return (
        addition is not None
        and answer is not ABSENT
        and same(kind, answer, addition.value)
    )


def census_shown(entry, row, review, source):
    """The value a census entry showed, read back; ``ABSENT`` when it showed none.

    ``row`` is the change the entry names and ``review`` its edit review
    (or None); ``source`` is the field's baseline in the form's own
    snapshot. A New Member the form left out (Ignored) and a request the
    form did not show (an Ignored move or death: the Member as ParishSoft
    has them) are ``ABSENT``: the response gives no such answer.
    """
    shown = entry["shown"]
    if shown == Shown.FAMILY:
        return row.submitted_value
    if shown == Shown.REVIEWER:
        return review.admin_value
    if entry["entity"] == "proposed_member" or entry["field"] in {
        "moved_household",
        "deceased_status",
        "death_date",
    }:
        return ABSENT
    return source.value


def left_as_shown(entry, row, review, source, answer):
    """Whether a response's ``answer`` leaves a census entry's item as shown (rule 1).

    An item the form did not show (``census_shown`` ``ABSENT``) is left as
    shown by an absent answer, or, for a Member's move or death request
    shown as ParishSoft has the Member, by the baseline's own answer. But a
    death date the Family took back was drawn blank unless Staff ignored that
    (``census_draw``), so a date, even ParishSoft's, is a new answer (#3292).
    """
    shown = census_shown(entry, row, review, source)
    kind = KINDS[census_key(entry)[0], entry["field"]]
    if shown is ABSENT:
        return answer is ABSENT or (
            entry["entity"] == "member"
            and (row.decision == "ignored" or not takes_report_back(row))
            and source.available
            and same(kind, answer, source.value)
        )
    return answer is not ABSENT and same(kind, answer, shown)


def _country_settled(field, row, value):
    """Whether Staff have nothing left to do for ``row``, a home address change
    whose ``value`` ParishSoft holds but for the country (#3270): it is then
    drawn unmarked."""
    return (
        field.field == "home_address"
        and row.execution in CLOSED_EXECUTIONS
        and _but_for_country(row, field.source.value, value)
    )


def census_draw(field, entry, row, review):
    """The effective value a reviewed form draws for one census field.

    With no entry the form shows the plain baseline. The Family's own
    answer is drawn by the Effective-value merge, as before the reviewed
    form, so its change and conflict markers are today's (none when
    Ignored); a reviewer's value, and a change the parish added (``row`` is
    then the ``CensusAddition``), is marked changed when it differs from
    the baseline; a baseline is never marked. A death date the Family took back
    (#3292) is drawn blank, whatever ParishSoft has by now, unless Staff ignored
    that and the date stands.
    """
    from .merge import PriorChange, merge_value

    if entry is None:
        return merge_value(field.kind, field.source)
    if entry["shown"] == Shown.FAMILY:
        answer = row.submitted_value
        # The Family's own answer, merged without the row's reviewer's value:
        # the entry showed the Family's answer, so the form never draws an
        # Edit recorded since (``effective_field`` would, once entered).
        if row.baseline_available and same(field.kind, row.baseline_value, answer):
            # The Family took a value back to ParishSoft's (#2008, #3281). The
            # merge reads such an answer as unchanged, so once a refresh reads
            # the entered value it would draw that one over the Family's. An
            # Ignored one is never marked, as below.
            changed = row.decision != "ignored" and not (
                field.source.available and same(field.kind, field.source.value, answer)
            )
            return EffectiveValue(
                KnownValue(True, answer),
                MergeState.FAMILY_CHANGED if changed else MergeState.CURRENT,
                changed,
                False,
            )
        prior = PriorChange(
            KnownValue(row.baseline_available, row.baseline_value), answer
        )
        drawn = merge_value(field.kind, field.source, prior)
        if drawn.conflict and field.entity == "family":
            # A Family field conflicts only where Staff's row does (#3257,
            # #3273): not for an old value nobody knows, nor once ParishSoft
            # holds a home address as Staff type it.
            source = counted_value(
                field.field,
                field.source,
                prior.baseline,
                prior.submitted,
                mailing_answers([row.submission_id]).get(row.submission_id),
            )
            drawn = merge_value(field.kind, source, prior)
        if row.decision == "ignored" or _country_settled(field, row, answer):
            # An Ignored item shown as the Family's own answer (a field or a
            # country ParishSoft has no value for) is never marked.
            return EffectiveValue(drawn.value, MergeState.CURRENT, False, False)
        return drawn
    if entry["shown"] in (Shown.REVIEWER, Shown.PARISH):
        value = review.admin_value if entry["shown"] == Shown.REVIEWER else row.value
        changed = not (
            field.source.available and same(field.kind, value, field.source.value)
        ) and not (
            entry["shown"] == Shown.REVIEWER and _country_settled(field, row, value)
        )
        return EffectiveValue(
            KnownValue(True, value),
            MergeState.FAMILY_CHANGED if changed else MergeState.CURRENT,
            changed,
            False,
        )
    if row is not None and takes_report_back(row) and row.decision != "ignored":
        blank = KnownValue(True, NO_REPORT[field.entity, field.field])
        return EffectiveValue(blank, MergeState.CURRENT, False, False)
    return merge_value(field.kind, field.source)


def drawn_entries(entries, additions):
    """Each census field's entry the reviewed form draws, by item identity.

    A field's ``parish`` entry wins over the change entry beside it (the
    Ignored change the addition was added in place of, or an older one),
    unless its addition was withdrawn (not in ``additions``, from
    ``census_additions``).
    """
    keyed = {}
    for entry in entries:
        key = census_key(entry)
        if entry["shown"] == Shown.PARISH:
            if entry["item"] in additions:
                keyed[key] = entry
        elif keyed.get(key, {}).get("shown") != Shown.PARISH:
            keyed[key] = entry
    return keyed


def census_fields(inputs, entries, additions=None):
    """The effective census fields a reviewed form draws, in ``inputs`` order.

    ``additions`` are ``census_additions(entries)`` when the caller already
    read them.
    """
    from .effective import EffectiveField

    if additions is None:
        additions = census_additions(entries)
    keyed = drawn_entries(entries, additions)
    rows, reviews = census_rows(entries)
    result = []
    for field in inputs.fields:
        entry = keyed.get((field.entity, str(field.identity), field.field))
        row = (
            (additions if entry["shown"] == Shown.PARISH else rows).get(entry["item"])
            if entry
            else None
        )
        review = reviews.get(entry["decision"] or "") if entry else None
        result.append(
            EffectiveField(
                field.entity,
                field.identity,
                field.field,
                census_draw(field, entry, row, review),
            )
        )
    return tuple(result)


# The curly apostrophes that phones type, as the one of the office's keyboards.
STRAIGHT = str.maketrans(
    dict.fromkeys("\N{LEFT SINGLE QUOTATION MARK}\N{RIGHT SINGLE QUOTATION MARK}", "'")
)


def searched(text):
    """``text`` as a list's search compares it: in one case, and with the two curly
    apostrophes straight, since they look alike (#4395). None is an empty text."""
    return (text or "").casefold().translate(STRAIGHT)


def _typed(text, *held):
    """``text`` in single spaces and with straight apostrophes (#4391).

    ``held`` are ParishSoft's values of the same field. If one has a curly
    apostrophe, those of ``text`` stay: the two look alike on the lists, so an
    entry that leaves ParishSoft's own sign in place must still be the answer.
    """
    text = one_spaced(text)
    if any(known and known != known.translate(STRAIGHT) for known in held):
        return text
    return text.translate(STRAIGHT)


def _tidied(values, names, *held):
    """``values`` with the text of each of ``names`` it has as ``_typed`` gives it.
    ``held`` are ParishSoft's values, by the same names; a missing one is None."""
    return values | {
        name: _typed(values[name], *(known.get(name) for known in held if known))
        for name in names
        if type(values.get(name)) is str
    }


def typed_single_spaced(answers, validated):
    """The validated census ``answers`` with single spaces in what the Family typed.

    On the lists that Staff type from, a second space can't be seen and a
    no-break one looks like any other. So Staff type one ordinary space, and a
    refresh called their right entry wrong (#3717). This covers a Member's
    ``TEXT_FIELDS``, a New Member's and the home address. Email addresses,
    phones, dates, choices, notes and additional information are left alone.
    A curly apostrophe, which looks like the office's straight one, becomes that
    one too (#4391), unless ParishSoft has a curly one in that field or part of
    the address (``_typed``): everything there is as the Family typed it.

    An answer left as the form drew it stays exactly as it is, whoever put the
    spaces there (ParishSoft, an earlier answer, Staff): tidied, it would be a
    change that nobody made. The home address and a New Member are each one
    answer. ``validated`` is the submit's ``BaselineValidation``.

    What is stored is therefore always an answer that the Family could have typed
    itself, so the database's checks, which read the stored answers, see nothing
    new. A Submit with nothing to tidy, nearly every one, makes no query.
    """
    home = answers["family"]["home_address"]
    # What ParishSoft has: its home address, and each Member's fields by DUID.
    held_home, held = None, {}
    for field in validated.current.fields:
        if (field.entity, field.field) == ("family", "home_address"):
            held_home = field.source.value
        elif field.entity == "member":
            held.setdefault(str(field.identity), {})[field.field] = field.source.value
    tidy = answers | {
        "family": answers["family"]
        | {"home_address": home and _tidied(home, home, held_home)},
        "members": {
            key: _tidied(values, TEXT_FIELDS, held.get(key))
            for key, values in answers["members"].items()
        },
        "proposed_members": {
            key: _tidied(values, TEXT_FIELDS)
            for key, values in answers["proposed_members"].items()
        },
    }
    if tidy == answers:
        return answers
    entries = entries_of(validated.baseline.shown_items, CENSUS)
    fields = {
        (field.entity, str(field.identity), field.field): field.effective.value.value
        for field in census_fields(validated.current, entries)
    }
    for (entity, key, name), drawn in fields.items():
        if (entity, name) == ("family", "home_address"):
            if same(ValueKind.ADDRESS, home, drawn):
                tidy["family"][name] = home
        elif entity == "member" and name in TEXT_FIELDS:
            sent = answers["members"].get(key, {})
            if name in sent and same(ValueKind.TEXT, sent[name], drawn):
                tidy["members"][key][name] = sent[name]
    for key, row in proposed_draw(entries):
        sent = answers["proposed_members"].get(key)
        if sent and same(ValueKind.MEMBER, sent, row.submitted_value):
            tidy["proposed_members"][key] = sent
    return tidy


def staff_single_spaced(field, value, drawn, held=()):
    """Staff's validated ``value`` of a census ``field``, with single spaces and
    straight apostrophes.

    ``typed_single_spaced`` for the worklist's Edit and Add, of the same fields.
    ``drawn`` is the stored value the dialog started with, or None for an Add,
    which starts blank. Left as drawn, the value is returned as it is: an Edit
    that changes nothing stays a plain Accept. A stored value passes validation
    unchanged, so the two are compared exactly. An address is one value, tidied
    whole; not a mailing address, which no form asks for and no refresh reads.
    ``held`` are the values that ParishSoft is known to have or have had: Staff
    who keep its spelling with an Edit may need its curly apostrophe (``_typed``).
    """
    if value == drawn:
        return value
    if field == "home_address":
        return _tidied(value, value, *held)
    return _typed(value, *held) if field in TEXT_FIELDS else value


def carried_mailing(validated, home):
    """The mailing answer a census response stores, which no form asks for (#3274).

    ``validated`` is the submit's ``BaselineValidation`` and ``home`` the
    response's home address. Every stored response must have a mailing
    address, and the database compares it with the changes in force as it
    does any other answer. So it is the value the form would have drawn, what
    a Family that left the field alone sent before: the earlier change the
    form's shown items name, in the Family's own words or, once Staff edited
    it, in theirs. That is rule 1 (left as shown), so the change keeps its
    stage and decision and no row is made. With no such change it is blank.

    The Family's previous *answer* would not do: it is not the value in force
    once Staff edited the change, and would replace their accepted one with
    a new change To review.

    "Same as home" stays only while the two addresses still match, as the
    database requires. A Family that moves keeps its earlier mailing change
    as it was, which Staff see beside the new home address.
    """
    from .effective import census_submission, effective_field, proposal_index

    (field,) = (
        field
        for field in validated.current.fields
        if (field.entity, field.field) == ("family", "mailing_address")
    )
    identity = (field.entity, str(field.identity), field.field)
    baseline, prior = validated.baseline, validated.prior_submission
    if baseline.reviewed_view:
        entries = [
            entry
            for entry in entries_of(baseline.shown_items, CENSUS)
            if census_key(entry) == identity
        ]
        (drawn,) = census_fields(replace(validated.current, fields=(field,)), entries)
    else:
        drawn = effective_field(field, proposal_index(prior).get(identity))
    mailing = drawn.effective.value.value
    earlier = census_submission(prior)
    return {
        "mailing_address": mailing,
        "mailing_same_as_home": bool(
            earlier is not None
            and earlier.answers["family"].get("mailing_same_as_home")
            and home is not None
            and same(field.kind, home, mailing)
        ),
    }


def proposed_draw(entries):
    """The New Members a reviewed form shows, with their carried-forward answers.

    A New Member shows until Staff mark it Entered by hand, which leaves it
    without an entry (``census_entries``); until a refresh lists the person,
    ``on_the_way`` names them. An Ignored one is left out (its absence from the
    submit is rule 1). A New Member takes no Edit, so its answer is the Family's.
    """
    shown = [
        entry
        for entry in entries
        if entry["entity"] == "proposed_member" and entry["shown"] != Shown.BASELINE
    ]
    rows, _ = census_rows(shown)
    return sorted(
        ((entry["key"], rows[entry["item"]]) for entry in shown),
        key=lambda pair: pair[0],
    )


# --- Ministry --------------------------------------------------------------


def _entered(request_ids):
    """The ids (text) of the requests whose latest roster tick says entered."""
    from django.db.models import OuterRef, Subquery

    from parishkit.stewardship.workflows.models import MinistryRosterEntry

    latest = MinistryRosterEntry.objects.filter(request_id=OuterRef("request_id"))
    return {
        str(request)
        for request, entered in MinistryRosterEntry.objects.filter(
            request_id__in=list(request_ids),
            sequence=Subquery(latest.order_by("-sequence").values("sequence")[:1]),
        ).values_list("request_id", "entered")
        if entered
    }


def edit_decision(request):
    """The id of the revision whose Edit gave ``request`` another Ministry, as an
    entry names it; None for one with no Edit. Its guard stores no Edit without one.
    """
    from parishkit.stewardship.workflows.models import MinistryWorkflowRevision

    ministry = request.reviewed_ministry_duid
    if ministry is None:
        return None
    edits = MinistryWorkflowRevision.objects.filter(
        request=request, reviewed_ministry_duid=ministry
    )
    return str(edits.latest("expected_version").pk)


def drawable(action, ministry, roster):
    """Whether a choice can be drawn: a join of a Ministry the Member is not in,
    or a leave of one they are in."""
    return (action == "join") != (ministry in roster)


def standing_requests(submission):
    """Every Ministry request of a Family that nobody has closed.

    As of ``submission``, in its campaign and answers (live, or one rehearsal's),
    oldest first: ``{(entity, key): [(request, placement)]}``. A newer request
    for the same Ministry doesn't hide an older one (#3325).

    A New Member's Confirmed request reads as Entered by hand here (#3714). The
    form leaves a Confirmed one out because it shows the Member's own Ministries
    from ParishSoft, and it has none of a New Member: with their mark undone they
    would be on it again without the choice, and the Family would ask twice.
    """
    require_work_order()
    if submission is None:
        return {}
    from parishkit.stewardship.workflows.models import MinistryRequest
    from parishkit.stewardship.workflows.review import placement

    from .refresh_checks import check_states

    rows = list(
        MinistryRequest.objects.filter(
            submission__family_id=submission.family_id,
            submission__campaign_id=submission.campaign_id,
            submission__mode=submission.mode,
            submission__rehearsal_epoch_id=submission.rehearsal_epoch_id,
            submission__family_version__lte=submission.family_version,
        )
        .exclude(state__in=MINISTRY_HISTORY)
        .annotate(family_version=F("submission__family_version"))
        .order_by("family_version", "ministry_duid")
    )
    entered = _entered(row.pk for row in rows)
    checks = check_states(
        requests=[row.pk for row in rows],
        versions={str(row.pk): row.version for row in rows},
    )
    found = {}
    for row in rows:
        check = checks.get(str(row.pk))
        stage = placement(
            state=row.state,
            outcome=row.outcome,
            source_resolved=row.resolution_source_id is not None,
            roster_entered=str(row.pk) in entered,
            reviewed=row.reviewed_ministry_duid is not None,
            added=row.parish_added,
            confirmed=row.entity_kind == "member"
            and bool(check and check.outcome == "confirmed"),
        )
        found.setdefault((row.entity_kind, row.entity_key), []).append((row, stage))
    return found


def standing(row, placement):
    """A stored request and its stage, as ``ministry_rule.judge`` reads them."""
    return Standing(
        (row.action, row.ministry_duid),
        (row.action, row.current_ministry_duid),
        STANDING_STATES[placement.stage],
        row.parish_added,
    )


def ministry_people(inputs, prior, census):
    """The people whose Ministries a form shows, as (entity, key).

    ``census`` are the form's census entries. They name each Member it shows as
    moved or deceased, whose Ministries it leaves out, and each New Member it
    shows: one it doesn't name is not spoken for (#3315).
    """
    if "census" in inputs.modules:
        shown = [entry for entry in census if entry["shown"] != Shown.BASELINE]
        gone = {
            entry["key"]
            for entry in shown
            if entry["field"] in ("moved_household", "deceased_status")
        }
    else:
        shown = []
        gone = effective_household(inputs.member_duids, prior).terminal_members
    return {
        ("member", str(member))
        for member, _ in inputs.ministries.memberships
        if str(member) not in gone
    } | {
        (entry["entity"], entry["key"])
        for entry in shown
        if entry["entity"] == "proposed_member"
    }


def ministry_entries(inputs, prior, census, page=None):
    """One shown item for each Ministry request the Family's form draws.

    Each open or accepted request of a person the form has (``census`` are its
    census entries) shows the choice it stands for: the Family's, an Edit's or
    the parish's. One that the form cannot draw has no entry, so a submit leaves
    it alone: an Ignored or Confirmed one, one whose Ministry the campaign no
    longer offers, and one the roster makes impossible (a join of a Ministry the
    Member is in, a leave of one they are not in).

    With ``page``, the form is one that a stale Submit is put onto, and a person
    the Submit answers for has the entries of their own page (``page_entry``).
    """
    if prior is None or inputs.ministries is None:
        return []
    people = ministry_people(inputs, prior, census)
    offered = frozenset(option.duid for option in inputs.ministries.options)
    rosters = {str(member): duids for member, duids in inputs.ministries.memberships}
    result = []
    for person, requests in standing_requests(prior).items():
        answered = page is not None and person in page.choices
        if person not in people and not answered:
            continue
        for row, placement in requests:
            entry = {
                "stream": MINISTRY,
                "entity": row.entity_kind,
                "key": row.entity_key,
                "ministry": row.ministry_duid,
                "action": row.action,
                "item": str(row.pk),
                "version": row.version,
            }
            if answered:
                entry = page_entry(page, row, entry, placement)
                choice = entry and shown_choices([entry])[entry["item"]]
            elif choice := stands_for(standing(row, placement)):
                shown = shown_value(Stream.MINISTRY, placement).shown.value
                entry |= {"shown": shown, "decision": edit_decision(row)}
            if (
                choice
                and choice[1] in offered
                and drawable(*choice, rosters.get(row.entity_key, ()))
            ):
                result.append(entry)
    return result


def page_entry(page, row, entry, placement):
    """What a stale Submit's own ``page`` showed for the request ``row``, or None.

    So each choice is judged by its own request, as on a form that is not out of
    date: one the page showed and still sends stays as Staff decided it, and one
    it takes back goes, with an Edit of it. A request the Family made on another
    device since counts as shown with the Family's own choice: sent here too, it
    is the same wish, and otherwise the last page takes it back (one Staff have
    ignored stays so). One the parish added since the page was drawn, or one the
    page could not draw, was not on it, so the Submit says nothing of it.
    """
    if entry["item"] in page.shown:
        return page.shown[entry["item"]]
    ignored = placement.stage is Stage.IGNORED
    own = (row.action, row.ministry_duid)
    if (
        row.parish_added
        or row.family_version <= page.since
        or (ignored and own not in page.choices[row.entity_kind, row.entity_key])
    ):
        return None
    return entry | {"shown": Shown.FAMILY.value, "decision": None}


def shown_choices(entries):
    """The choice each Ministry entry showed, read back: ``{item: choice}``.

    The Family's request shows its own Ministry, an edited one the Ministry its
    Edit carried forward, and one the parish added its own. An entry of a form
    drawn before frozen file 0250 can name an Ignored request, which showed none.
    """
    from parishkit.stewardship.workflows.models import (
        MinistryRequest,
        MinistryWorkflowRevision,
    )

    rows = MinistryRequest.objects.in_bulk([entry["item"] for entry in entries])
    edits = MinistryWorkflowRevision.objects.in_bulk(
        [entry["decision"] for entry in entries if entry["decision"]]
    )
    ministries = {str(key): row.ministry_duid for key, row in rows.items()} | {
        str(edit.request_id): edit.reviewed_ministry_duid for edit in edits.values()
    }
    return {
        entry["item"]: None
        if entry["shown"] == Shown.BASELINE
        else (entry["action"], ministries[entry["item"]])
        for entry in entries
    }


# --- Financial -------------------------------------------------------------


def financial_entries(family, prior):
    """The pledge's one shown item: the Family's current pledge answer, live
    or in its Testing rehearsal (#3151).

    The pledge is one item per Family that stays the Family's answer after
    Confirmed, so it always has an entry while the Family's latest such
    response answers the financial questions. Its stage is the pledge
    selection's (``reports.pledge_review``); an edited pledge shows the
    reviewer's amount, frequency and share methods (#2177) from the
    decision in force.
    """
    if prior is None or "financial" not in prior.answers:
        return []
    from parishkit.stewardship.reports.pledge_review import (
        placement,
        read_items,
        version_of,
    )
    from parishkit.stewardship.reports.response_metrics import ResponseScope

    epoch = prior.rehearsal_epoch_id
    scope = ResponseScope(
        prior.campaign_id, "testing" if epoch else "production", epoch
    )
    item = read_items(prior.campaign_id, family.pk, scope=scope).get(prior.pk)
    if item is None:
        return []
    found = shown_value(Stream.FINANCIAL, placement(item))
    review = item.review if item.in_force else None
    shown = found.shown
    if shown is Shown.REVIEWER and (
        review is None or review.reviewed_annual_pledge is None
    ):
        shown = Shown.FAMILY
    return [
        {
            "stream": FINANCIAL,
            "item": str(item.submission_id),
            "version": version_of(item),
            "decision": str(review.pk) if review else None,
            "shown": shown.value,
        }
    ]


def pledge_shown(entry, answer, review):
    """The pledge answer a pledge entry showed, read back.

    ``answer`` is the financial answer of the response the entry names (the
    Family's own) and ``review`` the decision row it names. An edited pledge
    shows the reviewer's amount and frequency, the reviewer's share methods
    when the Edit changed them (#2177) else the Family's own, and the
    Family's own Cannot contribute answer; an edited zero pledge hides and
    clears the frequency and share methods as the Family form does for a
    zero pledge, and an edited pledge above zero is not Cannot contribute.
    The pledge stage selection compares a later response with the same
    value in SQL (0302's ``stewardship_pledge_review_states_v2``).
    """
    if entry["shown"] != Shown.REVIEWER:
        return dict(answer)
    from parishkit.stewardship.reports.money import MoneyAmount

    amount = MoneyAmount(int(review.reviewed_annual_pledge * 100))
    positive = amount.cents > 0
    shares = (
        answer["shares"] if review.reviewed_shares is None else review.reviewed_shares
    )
    return {
        "annual_pledge": amount.canonical,
        "frequency": (review.reviewed_frequency or "") if positive else "",
        "shares": dict(shares) if positive else {},
        "cannot_give": False if positive else bool(answer.get("cannot_give")),
    }


def financial_draw(entries, prior):
    """The pledge answers a reviewed form draws, or None to draw the Family's own."""
    if not entries or prior is None or "financial" not in prior.answers:
        return None
    from parishkit.stewardship.reports.pledge_models import PledgeReview

    entry = entries[0]
    review = (
        PledgeReview.objects.get(pk=entry["decision"])
        if entry["shown"] == Shown.REVIEWER
        else None
    )
    return pledge_shown(entry, prior.answers["financial"], review)


# --- Recording and carrying over -------------------------------------------


def shown_items(inputs, prior, family, carry=list, page=None):
    """Every shown item a reviewed form records, in a stable order.

    ``carry`` gives the census and pledge entries that a form replacing an open
    one records (``carry_over``), and ``page`` is what the Submit put onto it says
    (``SubmittedPage``). The census ones come first: they say whom the form has.
    """
    removed = page.removed if page else frozenset()
    census = carry(census_entries(inputs, prior, family, removed))
    ministries = ministry_entries(inputs, prior, census, page)
    pledge = carry(financial_entries(family, prior))
    return sorted([*census, *ministries, *pledge], key=identity)


def identity(entry):
    """An entry's stream and item identity, as a sortable tuple of text."""
    if entry["stream"] == CENSUS:
        parts = census_key(entry)
    elif entry["stream"] == MINISTRY:
        parts = (entry["entity"], entry["key"], entry["ministry"], entry["action"])
    else:
        parts = ()
    return (entry["stream"], *map(str, parts))


def _relevant(stream_entry, inputs):
    """The baseline inputs one entry's shown value depends on, comparable."""
    stream = stream_entry["stream"]
    if stream == CENSUS:
        key = census_key(stream_entry)
        for field in inputs.fields:
            if (field.entity, str(field.identity), field.field) == key:
                return field.comparison()
        return None
    return inputs.financial.comparison() if inputs.financial is not None else None


def carry_over(earlier, fresh, earlier_inputs, inputs):
    """The shown items of a form that replaces an open one, when it is submitted.

    The Submit is put onto this one (``stale.rebased``, #3371), so an item
    whose relevant baseline inputs did not change keeps the earlier form's
    entry: the value the Family saw stays the shown value, even if a
    decision was recorded meanwhile, and rule 1 then keeps that newer
    decision. An item whose inputs changed (its baseline value, the pledge's
    inputs) takes its fresh entry, as do items new to the form. A Ministry
    request has a rule of its own (``page_entry``). ``earlier`` is the replaced
    baseline's entries and ``earlier_inputs`` its inputs.
    """
    kept = {(identity(entry), entry["item"]): entry for entry in earlier or ()}
    result = []
    for entry in fresh:
        old = kept.get((identity(entry), entry["item"]))
        if old is not None and _relevant(old, earlier_inputs) == _relevant(
            entry, inputs
        ):
            result.append(old)
        else:
            result.append(entry)
    return result
