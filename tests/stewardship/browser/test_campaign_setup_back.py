"""The browser's Back after Check this file (#4465).

Create the campaign has one address, whether its form starts fresh or is filled in from
last year's file. Back loads the page again (it isn't the page cache), and the browser
then restores the fields of the form that was left. Without ``autocomplete="off"`` on
the filled in form, Chromium empties its dates, ticks and periods and WebKit its ticks,
under a panel that says the file filled them in. Firefox does neither. So each engine
is tested, also that a fresh form still gets back what was typed into it.
"""

import pytest

from .campaign_setup_upload_components import CREATE, CREATE_FROM, START

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
READ = """() => {
  const fields = document.getElementById('settings-form').elements;
  const get = (name) => fields.namedItem(name);
  return {
    start: get('start_date').value, name: get('name').value,
    modules: [get('ministry').checked, get('financial_enabled').checked],
    period: get('financial_start').value, sameLoad: window.sameLoad === true,
  };
}"""


@pytest.mark.parametrize("typed", [False, True])
@pytest.mark.parametrize("kept", [False, True])
def test_back_shows_what_the_server_filled_in(page, component_origin, typed, kept):
    """``kept`` is whether a file was checked meanwhile, at the page's one address."""
    fetch = page.context.request
    fresh = fetch.get(component_origin + START).text()
    # The same address for both, as on a site, since a browser compares it.
    filled = fetch.get(component_origin + CREATE_FROM).text()
    filled = filled.replace(f'action="{CREATE_FROM}"', f'action="{CREATE}"')
    drawn = [fresh]

    def answer(route):
        """The page of the moment, never stored, as the site sends it."""
        route.fulfill(
            body=drawn[-1],
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "Cache-Control": "no-store",
            },
        )

    page.route("**/the-campaign", answer)
    address = component_origin + "/the-campaign"
    page.goto(address)
    page.evaluate("window.sameLoad = true")
    page.locator("#campaign-start-file").check()
    if typed:
        page.locator("#settings-form [name=name]").fill("Typed name")
    page.goto(component_origin + START)
    if kept:
        drawn.append(filled)
    page.go_back()
    page.wait_for_load_state("load")
    assert page.url == address
    found = page.evaluate(READ)
    if kept:
        assert found == {
            "start": "2055-09-30",
            "name": "Synthetic stewardship",
            "modules": [True, True],
            "period": "2056-01-01",
            "sameLoad": False,
        }
    else:
        assert found["name"] == ("Typed name" if typed else "")
