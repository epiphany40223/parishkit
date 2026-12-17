"""The rule for a Family's Ministry requests keeps every promise (#3307).

The quick search of ``ministry_submit_model``, which runs the product's own
``ministry_rule.judge``; its docstring says how to run the full one.
"""

from collections import Counter

import pytest

from parishkit.stewardship.responses import ministry_rule

from . import ministry_submit_model as model


@pytest.mark.parametrize("case", model.CASES, ids=[case[0] for case in model.CASES])
def test_each_case_of_the_issues(case):
    """The cases of #3307, #3310, #3312, #3315, #3316 and #3325, and of the reviews."""
    _, new_member, steps, left, shows = case
    world, broken = model.run_case(new_member, steps)
    assert not broken
    assert {(r.own[1], r.now[1], r.state) for r in world.requests} == left
    drawn = {choice[1] for r in world.requests if (choice := model.draw(world, r))}
    assert drawn == (shows or set())


@pytest.mark.parametrize(
    "new_member,tabs,depth", [(False, 1, 6), (True, 1, 8), (False, 2, 5), (True, 2, 6)]
)
def test_every_sequence_of_steps(new_member, tabs, depth):
    """Whatever the Family, Staff, a refresh or the campaign did before."""
    found = model.search(model.start(new_member, tabs), depth)
    assert found["submits"] > 10_000
    assert not found["faults"], found["first"]


@pytest.mark.parametrize("new_member,most", [(False, 2), (True, 3)])
def test_every_combination_of_requests(new_member, most):
    """Whatever requests a person has, reachable or not."""
    _, submits, faults = model.every_combination(new_member, most)
    assert submits > 100_000
    assert not faults


def test_a_checkbox_that_never_got_its_request_asks_now():
    """The database refused the Ministry part of the response that first checked
    "Cannot participate": left checked, it asks, and ends the join it contradicts."""
    join, leave = ("join", 9), ("leave", 9)
    request = ministry_rule.Standing(join, join, "open", False)
    options = {"new_member": False, "repeated": frozenset({leave})}
    out = ministry_rule.judge(True, {leave}, [(None, request)], **options)
    assert out == ({0}, {leave})
    # One that Staff ignored since was asked, and stays as they left it.
    ignored = ministry_rule.Standing(leave, leave, "ignored", False)
    out = ministry_rule.judge(True, {leave}, [(None, ignored)], **options)
    assert out == (set(), set())


# Faults in the rule, each of which the search must find.
MISTAKES = {
    "an unticked choice stays": lambda out, *_: (set(), out[1]),
    "nothing new is made": lambda out, *_: (out[0], set()),
    "everything is made": lambda out, _, answer, __: (out[0], set(answer or ())),
    "entered work is ended": lambda out, _, answer, requests: (
        out[0] | {i for i, (c, _) in enumerate(requests) if c and c not in answer}
        if answer is not None
        else out[0],
        out[1],
    ),
    "a form without the person ends theirs": lambda out, on_form, answer, requests: (
        {i for i, (_, r) in enumerate(requests) if r.state == "open"}
        if answer is None and not on_form
        else out[0],
        out[1],
    ),
}


@pytest.mark.parametrize("mistake", MISTAKES)
def test_the_search_finds_a_mistake_in_the_rule(mistake):
    """It judges a submit by what the Family saw and sent, never by the rule."""

    def rule(on_form, answer, requests, **options):
        """The product's rule with one thing wrong."""
        out = ministry_rule.judge(on_form, answer, requests, **options)
        return MISTAKES[mistake](out, on_form, answer, requests)

    faults = Counter()
    for new_member in (False, True):
        faults += model.search(model.start(new_member), 5, rule=rule)["faults"]
    assert faults


@pytest.mark.parametrize("settles", ["nothing", "everything"])
def test_the_search_finds_a_mistake_about_cannot_participate(settles):
    """The checkbox left checked asks again for what Staff ignored, or never asks
    for a Ministry ParishSoft lists since."""

    def rule(on_form, answer, requests, *, new_member, repeated):
        """The product's rule told the wrong thing about the checkbox."""
        wrong = frozenset() if settles == "nothing" else repeated
        withdraw, make = ministry_rule.judge(
            on_form, answer, requests, new_member=new_member, repeated=wrong
        )
        if settles == "everything" and isinstance(answer, model.Limited):
            make = set() if repeated else make
        return withdraw, make

    found = model.search(model.start(False, listed=(9,)), 5, rule=rule)
    assert found["faults"]
