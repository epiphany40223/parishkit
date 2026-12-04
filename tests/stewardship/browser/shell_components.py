"""A test-only page on ``admin-page.html``, so the Admin shell can be checked (#2615).

No product page uses the new base yet, and nothing routes here: the page is a
template string of this file, drawn round the real menu. It shows what the
shell and Stewardship's own sheet draw: a Help control in its slot, section
navigation, and labelled review decisions from the shared ``{% button %}``
tag, beside family components. ``BARE_PATH`` is the base signed out.
"""

from types import SimpleNamespace
from uuid import UUID

from django.template import engines

from parishkit.stewardship.accounts import admin_context, admin_navigation
from parishkit.stewardship.accounts.policy import Principal

from .menu_components import CAMPAIGN

PATH = "/shell-page"
BARE_PATH = "/shell-page-signed-out"

PAGE = """{% extends 'stewardship/admin-page.html' %}{% load stewardship %}
{% block title %}Ministry requests{% endblock %}
{% block heading %}Ministry requests{% endblock %}
{% block data_line %}Stewardship 2055 · 12 to review{% endblock %}
{% block help_control %}
{% button type="button" variant="secondary" class="button-small" id="help" %}
Help{% endbutton %}
{% endblock %}
{% block content %}
<nav class="tabs section-nav" aria-label="Review sections">
  <a href="#one" aria-current="page">Requests</a><a href="#two">History</a>
</nav>
<div class="section-header section-header-help">
  <h2 id="requests">Requests to review</h2>
</div>
<div class="table-wrap" tabindex="0" role="region" aria-labelledby="requests">
  <table class="table">
    <thead><tr>
      <th scope="col">Member</th><th scope="col">Ministry</th>
      <th scope="col">Decide</th>
    </tr></thead>
    <tbody><tr>
      <th scope="row">Example, Pat</th><td>Lectors</td>
      <td class="actions-cell"><span class="decisions">
        {% button type="button" variant="secondary" class="button-small" %}Accept
        <span class="visually-hidden">Example, Pat</span>{% endbutton %}
        {% button type="button" variant="secondary" class="button-small" %}Edit
        <span class="visually-hidden">Example, Pat</span>{% endbutton %}
        {% button type="button" variant="link" class="button-small" %}Ignore
        <span class="visually-hidden">Example, Pat</span>{% endbutton %}
      </span></td>
    </tr></tbody>
  </table>
</div>
<div class="field">
  <label class="label" for="note">Note</label><input class="input" id="note">
</div>
<p class="actions">
  {% button type="button" id="save" %}Save{% endbutton %}
  {% button type="button" class="button-danger" %}Delete{% endbutton %}
  {% button type="button" enabled=no %}Not yet{% endbutton %}
  {% button href="#one" variant="secondary" %}A link{% endbutton %}
</p>
<p id="gone" class="field" hidden>Hidden</p>
{% endblock %}
"""
HELP = "/admin/help/"
ACCOUNT = {"name": "Morgan Lee", "role": "Administrator"}


def components(context, admin):
    """The test page signed in, with the real menu, and signed out."""
    actor = Principal(UUID(int=1), frozenset({"administrator"}))
    items = admin_context._navigation_items(
        actor, True, CAMPAIGN, SimpleNamespace(mode="testing"), parishsoft_data=True
    )
    match = SimpleNamespace(
        url_name="information_queue", namespace=admin_navigation.NAMESPACE, kwargs={}
    )
    sections, breadcrumbs = admin_navigation.build(match, items)
    admin_context.attach_counts(sections, {"information_queue": 3})
    chrome = admin | {
        "sections": sections,
        "breadcrumbs": breadcrumbs,
        "help_url": HELP,
        "account": ACCOUNT,
    }
    template = engines["django"].from_string(PAGE)
    bare = {name: value for name, value in context.items() if name != "admin_chrome"}
    return {
        PATH: ("text/html", template.render(context | {"admin_chrome": chrome})),
        BARE_PATH: ("text/html", template.render(bare)),
    }
