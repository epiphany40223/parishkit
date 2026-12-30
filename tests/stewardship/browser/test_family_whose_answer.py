"""Whose answer the Family form asks for, once the page is scrolled (#4303).

A Member's name stands at the top of their page only. After Edit on Review, a
Ministry ticked far down the list and a stop on another page, the first name is
on a phone's screen all the same.
"""

from copy import deepcopy

import pytest

from .test_family_ministry import ministry_form
from .test_family_page_order import opened
from .test_family_response import expect, member_field, review

both_engines = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)
# A phone's width and height and the page's text size.
phones = pytest.mark.parametrize(
    "phone", [(360, 740, 16), (320, 640, 16), (390, 844, 32)], ids=str
)
# Whether words of ``element`` that hold ``name`` lie in the window, above the
# button row, and are not cut before the name's end.
IN_SIGHT = """(element, name) => {
  const bar = document.querySelector(".family-dock").getBoundingClientRect().top;
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const text = walker.currentNode, from = text.data.indexOf(name);
    if (from < 0 || text.parentElement.closest(".visually-hidden, [hidden]")) continue;
    const range = document.createRange();
    range.setStart(text, from);
    range.setEnd(text, from + name.length);
    const words = range.getBoundingClientRect();
    const box = text.parentElement.getBoundingClientRect();
    if (words.width && words.top >= 0 && words.bottom <= bar + 1
        && words.right <= Math.min(innerWidth, box.right + 1)) return true;
  }
  return false;
}"""


def in_sight(locator, name):
    """Whether ``name`` can be read on the screen, somewhere in ``locator``."""
    return locator.evaluate(IN_SIGHT, name)


def household():
    """Alex, Benedict and Clare, and sixty Ministries to join; Alex is in one."""
    form = ministry_form()
    form["ministries"]["options"] = [
        {"id": 4, "name": "Choir"},
        *({"id": 100 + n, "name": f"Ministry {n:02}"} for n in range(60)),
    ]
    [alex] = form["members"]
    for key, name in (("4", "Benedict"), ("5", "Clare")):
        form["members"].append(deepcopy(alex) | {"id": key})
        first = {"members": form["members"][-1:]}
        member_field(first, "first_name")["value"] = name
        form["ministries"]["members"][key] = {"current": [], "join": [], "leave": []}
    return form


def on_phone(page, origin, phone, form=None, submit=None):
    """Open the form on ``phone``; the page errors seen from then on."""
    width, height, text = phone
    page.set_viewport_size({"width": width, "height": height})
    errors = opened(page, origin, form or household(), submit)
    page.evaluate("s => { document.documentElement.style.fontSize = s; }", f"{text}px")
    return errors


# ----- Edit on Review -----


@both_engines
@phones
def test_edit_opens_a_member_at_the_name(page, component_origin, phone):
    """As Next opens the page; the browser's Back returns to Review."""
    errors = on_phone(page, component_origin, phone)
    assert review(page)
    page.get_by_role("button", name="Edit Benedict Sample").click()
    name = page.get_by_role("heading", name="Benedict Sample", level=1)
    expect(name).to_be_focused()
    assert page.evaluate("window.scrollY") == 0
    assert in_sight(name, "Benedict")
    expect(page.locator("#member-4-card-ok")).to_be_checked()
    page.go_back()
    expect(page.get_by_role("heading", name="Review and submit")).to_be_focused()
    assert not errors
