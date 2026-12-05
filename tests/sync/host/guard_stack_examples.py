"""Examples that break the guard's stack, for ``test_guard.py``.

``test_guard.py`` runs these in a pytest run of their own, once for each
way of breaking it (``how``): an extra armed frame, the list replaced,
the list emptied. The first must fail at its teardown; the second, in
the same run, must find the stack as it was before the first: the
caller's frames and its own run's. pytest never collects this file
otherwise (its name does not start with ``test_``).
"""


def test_a_breaks_the_stack(the_guard, how):
    if how == "extra":
        the_guard._armed.append([])
    elif how == "replaced":
        the_guard._armed = []
    elif how == "emptied":
        the_guard._armed.clear()


def test_b_finds_it_whole(the_guard, the_stack, the_depth):
    assert the_guard._armed is the_stack
    assert len(the_stack) == the_depth + 1
