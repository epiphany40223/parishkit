"""A Submit from a form that is out of date, put onto the current form (#3371).

The Administrator's rule (2026-12-18): the last page submitted wins. A form
that was open while something changed (another device's response, a ParishSoft
refresh, a Staff decision, the campaign's settings) is accepted, and no
question is asked:

- **What the Family answers** comes from the page as a whole, also where that
  page did not change it: the pledge, each person's Ministry choices and
  "cannot participate", "cannot attend", the parish's own questions, the additional
  information and how the cards were answered.
- **The parish's records** (each household field, each Member field, whether a
  Member moved or died, and the New Members) keep their newer value, unless the
  Family changed that very item on the page.

Staff's decision on an answer is not another answer. It stays where decisions
live, and stands while the Family's answer is the one decided on: the pledge's
own review compares the two, and ``reviewed.page_entry`` records what the page
showed for each Ministry request. What can't be answered any more goes, and the
Family is told so in one line each (``notes``), never silently.

"Changed on the page" is judged against the server's own record of that page
(the open form's baseline, drawn again by ``form_presentation``), never against
anything the browser says it showed. The result is validated as any Submit is.
"""

from copy import deepcopy
from dataclasses import dataclass

from .answers import InvalidAnswers
from .census import FORM_FIELDS
from .questions import answer_to

# An item that one of the forms, or the Submit, does not have.
ABSENT = object()
GROUPS = ("members", "proposed_members")
# What the Family is told. The page ends the lines with whom to call, once and with
# the parish's number (family-v1.js, drawLeftOut), so none says so itself (#4292).
NOT_IN_RESPONSE = "isn't in your response."
NOTE_GONE = (
    "{} is no longer listed in this household, so your changes for this person "
    "aren't in your response."
)
NOTE_REPORTED = (
    "Another form from your household says that {} {}, so your changes for this "
    "person aren't in your response."
)
MOVED, DIED = "has moved away", "has passed away"
NOTE_ENTERED = (
    "The parish has already added {} to its records, so your changes for this "
    "person aren't in your response."
)
NOTE_REMOVED = (
    "The parish has already added {} to its records, so taking this person off "
    "isn't in your response."
)
NOTE_DETAILS = (
    "This form no longer asks about your household's details, so your changes to "
    "them aren't in your response."
)
NOTE_JOIN = "{} is no longer offered, so it " + NOT_IN_RESPONSE
NOTE_LEAVE = (
    "{} is no longer on this form, so your request to stop it " + NOT_IN_RESPONSE
)
NOTE_BACK = (
    "{} is no longer on this form, so taking back your request about it "
    + NOT_IN_RESPONSE
)
# The campaign's setting of which roles count moved the person into or out of a
# Ministry (#3771). ParishSoft itself didn't, so the parish may not have done what
# the page asks, and a request it takes back stays with Staff.
SET_OUT = "{ministry} is no longer one of {person}'s ministries on this form, so "
SET_IN = "The parish already lists {person} in {ministry}, so "
NOTE_SET = {
    "leave": SET_OUT + "your request to stop it " + NOT_IN_RESPONSE,
    "join": SET_IN + "your request to join it " + NOT_IN_RESPONSE,
}
NOTE_SET_BACK = {
    action: why + "taking back your request about it " + NOT_IN_RESPONSE
    for action, why in (("leave", SET_OUT), ("join", SET_IN))
}
NOTE_MINISTRIES = (
    "This form no longer asks about ministries, so your ministry choices aren't "
    "in your response."
)
NOTE_PLEDGE = (
    "This form no longer asks about a pledge, so your answer about it "
    + NOT_IN_RESPONSE
)
NOTE_SHARE = "“{}” is no longer offered, so it " + NOT_IN_RESPONSE
NOTE_SHARE_TEXT = "“{}” no longer takes a note, so yours " + NOT_IN_RESPONSE
NOTE_SHARE_NEEDS = (
    "“{}” now needs a note, so it "
    + NOT_IN_RESPONSE
    + " To add it, open the form again."
)
NOTE_QUESTION = "This form no longer asks “{}”, so your answer to it " + NOT_IN_RESPONSE
NOTE_CHOICE = (
    "“{}” is no longer a choice for “{}”, so your answer to it " + NOT_IN_RESPONSE
)
NOTE_ADDITIONAL = (
    "This form no longer takes additional information, so your note " + NOT_IN_RESPONSE
)


@dataclass(frozen=True)
class Rebased:
    """A stale Submit's answers for the current form, and what the Family is told."""

    answers: dict
    card_answers: dict | None
    notes: tuple[str, ...]


def _records(sent, page, now):
    """Each field of a record: the current value, unless the page changed it."""
    mine = {key: value for key, value in sent.items() if value != page.get(key, ABSENT)}
    return now | mine


def _request(answer):
    """A Member answer that says they moved or died, or None."""
    said = (answer.get("moved_household"), answer.get("deceased_status"))
    return answer if any(value is True for value in said) else None


def _fields(form, group):
    """Each person's drawn field values, by id."""
    return {
        person["id"]: {field["name"]: field["value"] for field in person["fields"]}
        for person in form[group]
    }


def _household(form):
    """The drawn household field values; none on a form without the census."""
    fields = (form["household"] or {"fields": ()})["fields"]
    return {field["name"]: field["value"] for field in fields}


def _chosen(entry):
    """One person's choices as a set of (action, Ministry)."""
    return {
        (action, duid)
        for action in ("join", "leave")
        for duid in entry.get(action) or ()
    }


def _people(form):
    """Each person's Ministry choices a form drew, by (group, id):
    ``(choices, "cannot participate", current Ministries)``."""
    return {
        (group, key): (
            _chosen(entry),
            bool(form["service"][group].get(key, {}).get("cannot_serve")),
            entry["current"],
        )
        for group in GROUPS
        for key, entry in (form["ministries"] or {}).get(group, {}).items()
    }


def _limited(payload, group, key):
    """Whether the page says this person cannot participate in any Ministry."""
    service = payload.get("service") or {}
    return service.get(group, {}).get(key, {}).get("cannot_serve") is True


def _asked(form):
    """The parish's own questions of a form, by their ID as an answer has it."""
    return {str(question["id"]): question for question in form.get("questions", ())}


def _choices(question):
    """The words of a question's choices, by their IDs."""
    return {choice["id"]: choice["words"] for choice in question["choices"]}


def _fits(question, value):
    """Whether the page's own control for this question can have sent ``value``. A
    text's length and characters are left to ``validate_answers``."""
    if question["kind"] == "choice":
        return type(value) is int and value in _choices(question)
    return type(value) is (bool if question["kind"] == "tick" else str)


def check_page(payload, form):
    """Refuse (``InvalidAnswers``) answers that the page ``form`` cannot have sent.

    Only what putting them onto another form relies on: their shape, and that they
    speak for the people and the Ministries the page showed. Every value is left to
    ``validate_answers``.
    """
    try:
        choices, known = payload["ministries"], set()
        if form["ministries"]:
            known = {option["id"] for option in form["ministries"]["options"]}
            asked = {
                key
                for key in form["ministries"]["members"]
                if not _request(payload["members"][key])
            }
            good = [
                set(choices["members"]) == asked,
                set(choices["proposed_members"]) == set(payload["proposed_members"]),
                *(
                    set(ids) <= known
                    for group in GROUPS
                    for entry in choices[group].values()
                    for ids in entry.values()
                ),
            ]
        else:
            good = [choices == {}]
        good += [
            set(payload["members"]) == {member["id"] for member in form["members"]},
            all(
                type(one) is dict for group in GROUPS for one in payload[group].values()
            ),
            type(payload["family"]) is dict,
            not form["financial"] or type(payload["financial"]["shares"]) is dict,
            all(
                type(one.get("cannot_serve", False)) is bool
                for group in (payload.get("service") or {}).values()
                for one in group.values()
            ),
        ]
        asked = _asked(form)
        good += [
            _fits(asked[key], value)
            for key, value in payload.get("questions", {}).items()
        ] + [bool(asked) or "questions" not in payload]
    except (KeyError, TypeError, AttributeError):
        good = [False]
    if not all(good):
        raise InvalidAnswers(
            {"form": "Reload the authorized form and review its fields."}
        )


def rebased(payload, shown, current, *, card_answers=None, entered=(), rosters=None):
    """``payload``, a stale form's Submit, put onto the current form.

    ``shown`` is the open form as its page drew it, which can have sent
    ``payload`` (``check_page``), and ``current`` the fresh form, both
    ``form_presentation``. ``entered`` are the New Members (local ids) Staff have
    already put into ParishSoft. ``rosters`` are each Member's Ministries (by id)
    in the current ParishSoft data by the roles that counted when the page was
    drawn, or None if the same roles count now.
    """
    result, notes = dict(payload), []
    details, choices = _edited(payload, shown)
    _census(result, payload, shown, current, details | choices, entered)
    if not current["household"]:
        home = payload["family"] != {
            key: value
            for key, value in _household(shown).items()
            if key in payload["family"]
        }
        people = payload["proposed_members"].keys() ^ _fields(shown, GROUPS[1]).keys()
        if home or people or details:
            notes.append(NOTE_DETAILS)
        # Only a Member's Ministries are still asked about.
        details, choices = set(), {one for one in choices if one[0] == "members"}
    edited = details | choices
    notes += _lost(result, payload, shown, current, edited, entered)
    differ = _ministries(result, payload, shown, current, notes, rosters or {})
    _financial(result, payload, shown, current, notes)
    _questions(result, payload, shown, current, notes)
    if not (shown["additional_enabled"] and current["additional_enabled"]):
        result["additional_information"] = current["additional_information"]
        if payload.get("additional_information"):
            notes.append(NOTE_ADDITIONAL)
    cards = _cards(card_answers, result, payload, differ)
    return Rebased(result, cards, tuple(dict.fromkeys(notes)))


def _edited(payload, shown):
    """The (group, id) of each person of the page whose details or household answer
    the Family changed there, and of each whose Ministry answers it changed."""
    requests = {member["id"]: member["request"] for member in shown["members"]}
    details = {
        (group, key)
        for group in GROUPS
        for key, drawn in _fields(shown, group).items()
        if key in payload[group] and payload[group][key] != (requests.get(key) or drawn)
    }
    choices = set()
    for (group, key), (drawn, limited, _roster) in _people(shown).items():
        sent = payload["ministries"][group].get(key)
        if sent is None:
            continue
        # A checked box says it all: its leaves are the page's.
        changed = limited != _limited(payload, group, key)
        if changed or (not limited and drawn != _chosen(sent)):
            choices.add((group, key))
    return details, choices


def _census(result, payload, shown, current, edited, entered):
    """The household, every current Member, and the New Members.

    A Member is their household answer, then each of their fields. One the page did
    not have is as the current form has them, and one no longer in the household
    goes. A New Member another device added stays, and one it removed goes, unless
    this page changed that person. So does one Staff have put into ParishSoft, who
    is never proposed again.
    """
    result["family"], result["proposed_members"] = {}, {}
    if not current["household"]:
        result["members"] = {member["id"]: {} for member in current["members"]}
        return
    result["family"] = _records(
        payload["family"], _household(shown), _household(current)
    )
    was, now = _fields(shown, "members"), _fields(current, "members")
    reports = {member["id"]: member["request"] for member in shown["members"]}
    result["members"] = {}
    for member in current["members"]:
        key = member["id"]
        sent, held = payload["members"].get(key, {}), now[key]
        if held.get("birth_date") == "":
            # ParishSoft has none. Only a page that shows that can ask for it.
            held["birth_date"] = "unknown"
        mine = _request(sent)
        # The Family's own household answer (or it took back the earlier one), else
        # what another device reported or took back.
        report = mine if mine != reports.get(key) else member["request"]
        result["members"][key] = report or _records(
            {} if mine else sent, was.get(key, {}), held
        )
    was, now = _fields(shown, "proposed_members"), _fields(current, "proposed_members")
    people = {key: one for key, one in now.items() if key not in was}
    for key, sent in payload["proposed_members"].items():
        if key in was and key in now:
            people[key] = _records(sent, was[key], now[key])
        elif key not in was or (
            ("proposed_members", key) in edited and key not in entered
        ):
            people[key] = sent
    result["proposed_members"] = people


def _name(person):
    """A drawn person's name, or an empty text. A Member's is the one the page
    had, which tells namesakes apart (#4180); a New Member has only fields."""
    drawn = {field["name"]: field["value"] for field in person["fields"]}
    name = " ".join(
        str(drawn[part]).strip()
        for part in ("first_name", "last_name")
        if drawn.get(part)
    )
    return person.get("display_name") or name


def _lost(result, payload, shown, current, edited, entered):
    """A line for each person whose changes on the page could not be kept: gone
    from the household, reported moved or deceased elsewhere, or (on a form without
    the census) left out of the Ministry page for such a report. And one for a New
    Member taken off the page, when Staff have entered them and ParishSoft has them
    by now; before that, taking them off reaches Staff (``census_entries``)."""
    asked = (current["ministries"] or {}).get("members")
    here = _fields(current, "proposed_members")
    for group in GROUPS:
        for person in shown[group]:
            key, kept = person["id"], result[group].get(person["id"])
            name = _name(person) or "This person"
            if key not in payload[group]:
                if key in entered and key not in here and current["household"]:
                    yield NOTE_REMOVED.format(name)
            elif (group, key) not in edited:
                continue
            elif kept is None:
                yield (NOTE_ENTERED if key in entered else NOTE_GONE).format(name)
            elif report := _request(kept):
                if not _request(payload[group][key]):
                    said = MOVED if report.get("moved_household") else DIED
                    yield NOTE_REPORTED.format(name, said)
            elif group == "members" and asked is not None and key not in asked:
                yield NOTE_REPORTED.format(name, "has moved or passed away")


def _ministries(result, payload, shown, current, notes, rosters):
    """Each person's Ministry choices and "cannot participate", as the page sent them.

    The people are those the answers now have. Returns the id of each Member
    whose Ministries are not what the page showed and sent, for ``_cards``.
    """
    page, now, differ = _people(shown), _people(current), set()
    if not current["ministries"]:
        result["ministries"], result["service"] = {}, {}
        if any(
            _limited(payload, group, key) or _chosen(entry)
            for group, people in payload["ministries"].items()
            for key, entry in people.items()
        ):
            notes.append(NOTE_MINISTRIES)
        return differ
    names = {
        option["id"]: option["name"]
        for form in (shown, current)
        for option in (form["ministries"] or {"options": ()})["options"]
    }
    offered = {option["id"] for option in current["ministries"]["options"]}
    called = {person["id"]: _name(person) for person in shown["members"]}
    chosen, limits = {group: {} for group in GROUPS}, {group: {} for group in GROUPS}
    for person in [(group, key) for group in GROUPS for key in result[group]]:
        group, key = person
        if group == "members" and person not in now or _request(result[group][key]):
            continue
        drawn, unable, roster = now.get(person, (set(), False, ()))
        sent = payload["ministries"].get(group, {}).get(key)
        if sent is None:
            choices = drawn  # the page did not ask about this person
        else:
            unable, choices = _limited(payload, group, key), _chosen(sent)
            before, checked, was = page.get(person, (set(), False, ()))
            notes += _no_longer_offered(
                choices, before, offered, names, unable=unable, checked=checked
            )
            listed = set(rosters.get(key, roster))
            notes += _set_otherwise(
                choices,
                before,
                {"join": set(roster) - listed, "leave": listed - set(roster)},
                names,
                called.get(key) or "this person",
                unable=unable,
                checked=checked,
            )
        # A Ministry ParishSoft now lists the person in needs no join, and one it
        # no longer does no stop: the parish has done it. Where only the setting of
        # which roles count did (#3771), a new choice has its line above. The
        # validation sorts them.
        join = {d for action, d in choices if action == "join"} & offered
        # "Cannot participate" joins none, as the page sends it. The current form
        # can still draw a join under it, such as a request the parish added, for
        # somebody this page did not have (a Member ParishSoft lists again).
        entry = {"join": [] if unable else list(join - set(roster))}
        if group == "members":
            leave = {d for action, d in choices if action == "leave"} & set(roster)
            entry["leave"] = list(roster if unable else leave)
            if (
                sent is None
                or _chosen(sent) != _chosen(entry)
                or set(roster) != set(was)
            ):
                differ.add(key)
        chosen[group][key], limits[group][key] = entry, {"cannot_serve": unable}
    result["ministries"], result["service"] = chosen, limits
    return differ


def _no_longer_offered(choices, before, offered, names, *, unable, checked):
    """A line for each Ministry no longer on the form that a person's answer is
    about: one it asks to join or to stop, or a request it takes back.

    A checked "Cannot participate" says which Ministries to stop by itself, so only
    checking it now asks for that, and unchecking it takes back the stops asked for
    before (#3777).
    """
    if not (unable and checked):
        for action, duid in sorted(choices - before):
            if duid not in offered:
                yield (NOTE_JOIN if action == "join" else NOTE_LEAVE).format(
                    names[duid]
                )
    for _action, duid in _taken_back(choices, before, unable=unable, checked=checked):
        if duid not in offered:
            yield NOTE_BACK.format(names[duid])


def _taken_back(choices, before, *, unable, checked):
    """The requests the page drew that it takes back, in order.

    Checking "Cannot participate" is an answer of its own. Unchecking it takes back
    the stops only: the page hides a join drawn under it (one the parish added, say).
    """
    if unable:
        return []
    return sorted(
        (action, duid)
        for action, duid in before - choices
        if action == "leave" or not checked
    )


def _set_otherwise(choices, before, moved, names, person, *, unable, checked):
    """A line for each Ministry that the setting of which roles count, and not
    ParishSoft, moved the person into or out of, if the page newly asks to join or
    to stop it, or takes such a request back (#3771).

    ``moved`` are those Ministries by the action that the form no longer draws for
    them. A choice the page drew as made already had its request then, and so gets
    no line. Nor, as in ``_no_longer_offered``, do the stops of a "Cannot
    participate" that was checked before, though one can have no request yet, if
    the person was put in that Ministry since.
    """
    if not (unable and checked):
        for action, duid in sorted(choices - before):
            if duid in moved[action]:
                yield NOTE_SET[action].format(ministry=names[duid], person=person)
    for action, duid in _taken_back(choices, before, unable=unable, checked=checked):
        if duid in moved[action]:
            yield NOTE_SET_BACK[action].format(ministry=names[duid], person=person)


def _financial(result, payload, shown, current, notes):
    """The pledge, as the page sent it: amount, frequency, ways to give, "cannot
    contribute". Never Staff's figure, which is in their decision."""
    asked, form = shown["financial"], current["financial"]
    sent = result.pop("financial", None)
    if form is None:
        if sent and (sent.get("cannot_give") or sent.get("annual_pledge")):
            notes.append(NOTE_PLEDGE)
        return
    if not asked:
        result["financial"] = form["answers"]
        return
    offered = {option["id"]: option for option in form["options"]}
    count = {0: "none", 1: "one"}.get(shown["effective_member_count"], "many")
    labels = {option["id"]: option["labels"][count] for option in asked["options"]}
    # The ways to give whose note the page had no field for.
    unasked = {option["id"] for option in asked["options"] if not option["free_text"]}
    kept = {}
    for key, text in sent["shares"].items():
        if key not in offered and key in labels:
            notes.append(NOTE_SHARE.format(labels[key]))
            continue
        if key in unasked and offered[key]["free_text"]:
            # Without its note it is no answer: neither the database nor Staff's
            # Edit of the pledge takes it (#3501).
            notes.append(NOTE_SHARE_NEEDS.format(labels[key]))
            continue
        if text and key in labels and not offered[key]["free_text"]:
            notes.append(NOTE_SHARE_TEXT.format(labels[key]))
            text = ""
        kept[key] = text
    result["financial"] = sent | {"shares": kept}


def _questions(result, payload, shown, current, notes):
    """The answers to the parish's own questions, as the page sent them (#1063).

    One that the page asked and left unanswered has no answer, whatever another device
    said. One that the page didn't have is as the current form draws it. An answer goes
    with its question or its choice, with a line. If that leaves a mandatory question
    without one, the validation refuses, and ``as_sent`` says why the page can't help.
    """
    page, now = _asked(shown), _asked(current)
    sent = result.pop("questions", None) or {}
    for key, value in sent.items():
        if key not in now and _answers(page[key], value):
            notes.append(NOTE_QUESTION.format(page[key]["words"]))
    if not now:
        return
    kept = {}
    for key, question in now.items():
        if key not in page:
            if "answer" in question:
                kept[key] = question["answer"]
        elif key in sent:
            value = sent[key]
            if question["kind"] == "choice" and value not in _choices(question):
                words = _choices(page[key])[value], page[key]["words"]
                notes.append(NOTE_CHOICE.format(*words))
            else:
                kept[key] = value
    result["questions"] = kept


def _answers(question, value):
    """Whether the page's ``value`` says anything: not an unticked box or spaces."""
    try:
        return answer_to(question, value) is not None
    except ValueError:
        return True


def _cards(card_answers, result, payload, differ):
    """How the page answered the cards that the answers still have (#3319).

    "All correct" over facts that are not the ones the page showed confirmed
    other facts, so it is left out and the next form asks again. A card answer
    changes no other answer, and one may be missing (``card_answers``). The
    household's card (#3376) follows the same rule as a Member's.
    """
    if type(card_answers) is not dict:
        return card_answers
    members = result["members"]
    other = {
        "members": {
            key
            for key, values in members.items()
            if payload["members"].get(key) != values
        },
        "ministries": differ,
    }
    cards = {
        "members": {key for key, values in members.items() if "first_name" in values},
        "ministries": set(result["ministries"].get("members", ())),
    }
    kept = {
        group: {
            key: value
            for key, value in answers.items()
            if key in cards[group] and not (value == "ok" and key in other[group])
        }
        if group in cards and type(answers) is dict
        else answers
        for group, answers in card_answers.items()
    }
    home = result["family"]
    if not home or (
        kept.get("household") == "ok"
        and any(
            payload["family"].get(field.name) != home[field.name]
            for field in FORM_FIELDS
        )
    ):
        kept.pop("household", None)
    return kept


def _record(path):
    """The keys of the record or answer an error's ``path`` names: an address's is
    the whole address."""
    keys = path.split(".")
    return keys[:2] if keys[0] == "family" else keys


def _at(keys, value):
    """What ``value``, some answers, has under ``keys``."""
    for key in keys:
        value = value.get(key, ABSENT) if type(value) is dict else ABSENT
    return value


def as_sent(path, payload, answers, shown):
    """Whether the value an error's ``path`` names is the one the page sent.

    If so the page can show the error at its own field. If not, the value came
    from the current form, which the page does not have. Nor can the page
    (``shown``) have sent a way to give when it offered none (#3503), nor an answer to
    a question of the parish's own that it did not ask, or that it let the Family leave
    unanswered (#1063).
    """
    if path.startswith("questions."):
        key = path.removeprefix("questions.")
        question = _asked(shown).get(key)
        if question is None:
            return False
        sent = payload.get("questions", {})
        if key not in sent or not _answers(question, sent[key]):
            return question["mandatory"]
    if path == "financial.shares" and not (shown["financial"] or {}).get("options"):
        return False
    return _at(_record(path), payload) == _at(_record(path), answers)


def with_page_values(paths, payload, answers):
    """``answers`` with the page's own value for each record in ``paths``.

    ``paths`` are the errors of records the Family left alone, whose newer
    ParishSoft value no response can hold: a part of an address, or no last name
    for a Member the page had. What the page showed is kept instead, as a change
    that Staff review, so a record nobody touched does not refuse a Submit. One the
    page did not have stays as it is, and so does an email address, which a response
    can hold as ParishSoft has it (``answers.validate_answers``, ``held``).
    """
    answers = deepcopy(answers)
    for path in paths:
        *owner, field = _record(path)
        value = _at((*owner, field), payload)
        census = owner[:1] in (["family"], ["members"]) and field != "email"
        if census and value is not ABSENT:
            _at(owner, answers)[field] = value
    return answers
