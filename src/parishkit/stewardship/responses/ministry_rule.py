"""Which Ministry requests one Family submit ends, and which it makes: the rule.

Pure, and for one person at a time (review pipeline spec, "Ministry requests at a
submit"). ``ministry_requests`` applies it. The database protects the rows (the
request guard, frozen file 0250) and never judges the Family's answers again, so
a difference of judgement cannot refuse a response.
``tests/stewardship/ministry_submit_model.py`` searches every state a person's
requests can reach with this very function.

A *choice* is ``("join", 9)`` or ``("leave", 9)``. A request *stands for* a
choice: the Family's own, or the one a reviewer's Edit gave it; an Ignored or
Confirmed request stands for none.
"""

from typing import NamedTuple


class Standing(NamedTuple):
    """One of a person's requests that nobody has closed, as ``judge`` reads it.

    ``own`` is the choice it was first made for and ``now`` the one it carries
    (an Edit's). ``state`` is open, accepted, entered, ignored or confirmed.
    """

    own: tuple
    now: tuple
    state: str
    parish: bool


def stands_for(request):
    """The choice a request stands for now, or None."""
    return None if request.state in ("ignored", "confirmed") else request.now


def fixed(request):
    """Whether only Staff or a refresh may end it: the parish added it, or it is
    Entered in ParishSoft or Confirmed."""
    return request.parish or request.state in ("entered", "confirmed")


def opposite(choice):
    """Leaving what one joins, and the other way round."""
    return ({"join": "leave", "leave": "join"}[choice[0]], choice[1])


def decided_away(request, choice):
    """Whether Staff ignored a request first made for ``choice``, or edited it into
    another one."""
    return (
        request.own == choice
        and request.state != "confirmed"
        and stands_for(request) != choice
    )


def judge(on_form, answer, requests, *, new_member, repeated=frozenset()):
    """What one submit does about one person: ``(withdraw, make)``.

    ``on_form`` is whether the form showed the person's Ministries. ``answer``
    is the set of choices the Family sent for them, or None if it sent none: it
    removed the New Member, or said that the Member moved or died. ``requests``
    are ``(shown, request)`` pairs, ``shown`` being the choice this form showed
    for the request, or None. ``repeated`` are the choices of ``answer`` that
    "Cannot participate" gives by itself, checked before and still: the previous
    response gave them too. Returns the positions of the requests to end and the
    choices that need a new request.
    """
    if answer is None:
        if not on_form:
            # The form said nothing of them, and so the answer doesn't either.
            return set(), set()
        ends = ("open", "accepted") if new_member else ("open",)
        return {
            i for i, (_, r) in enumerate(requests) if r.state in ends and not fixed(r)
        }, set()
    shown = {choice for choice, _ in requests if choice} if on_form else set()
    # A choice no request was ever made for is asked now: the database refused the
    # Ministry part of the response that first gave it.
    repeated = {c for c in repeated if any(c in (r.own, r.now) for _, r in requests)}
    ticked, unticked = answer - shown - repeated, shown - answer
    withdraw = {
        i
        for i, (choice, r) in enumerate(requests)
        if not fixed(r)
        and (
            (on_form and choice in unticked)
            or (stands_for(r) and opposite(stands_for(r)) in ticked)
        )
    }
    left = [pair for i, pair in enumerate(requests) if i not in withdraw]
    # Each choice sent needs a request: one that stands for it, or one the form
    # showed as it, which stays as Staff left it. But one request never answers
    # for two choices: not if Staff's change since made it stand for one that
    # was ticked just now. Nor does a checked "Cannot participate" that the Family
    # left alone ask again for what Staff ignored or edited since.
    make = {
        c
        for c in answer
        if not any(
            stands_for(r) == c
            or (choice == c and stands_for(r) not in ticked)
            or (c in repeated and decided_away(r, c))
            for choice, r in left
        )
    }
    # Asking again for what Staff ignored replaces the Ignored request.
    withdraw |= {
        i
        for i, (choice, r) in enumerate(requests)
        if r.state == "ignored" and not fixed(r) and not choice and r.own in make
    }
    return withdraw, make
