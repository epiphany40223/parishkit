"""The Family form on the Family base (#2648, F2 of #2582; stewardship/ui spec).

``family.html`` is on ``family-base.html`` with the form's own sheet and
scripts, and no Admin code: the Family session timers moved out of
``ui-v1.js`` into ``family-session-v1.js``, and the "i" toggletips are the
shared ParishKit one (#2610). The browser checks are in the Family form's
browser tests (``browser/test_family_pages.py`` and the others).
"""

import re
from datetime import UTC, datetime, timedelta

from django.template.loader import render_to_string

from .test_family_shell import FORM_SCRIPTS
from .test_stewardship_accent import STATIC, read

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CONTEXT = {
    "portal_title": "Stewardship 2027",
    "server_now": NOW,
    "deadline": NOW + timedelta(hours=1),
    "absolute_deadline": NOW + timedelta(hours=4),
    "date_format": "iso",
    "parish_branding": {"name": "Saint Example Parish"},
}


def page(**context):
    """The Family form's page as the server renders it."""
    return render_to_string("stewardship/family.html", CONTEXT | context)


def test_the_form_loads_the_family_layer_and_its_own_sheet_and_scripts():
    """UI-S-001: links and scripts in order, no inline code, no Admin code."""
    html = page()
    assert re.findall(r'<link rel="stylesheet" href="([^"]+)">', html) == [
        "/static/parishkit/parishkit.css",
        "/static/parishkit/fallback-light.css",
        "/static/parishkit/comfortable.css",
        "/static/stewardship/stewardship-accent.css",
        "/static/stewardship/stewardship-family.css",
        "/static/parishkit/toggletip.css",
        "/static/stewardship/stewardship-family-form.css",
    ]
    assert re.findall(r'<script src="([^"]+)" defer></script>', html) == [
        "/static/" + name for name in FORM_SCRIPTS
    ]
    assert html.count("<script") == len(FORM_SCRIPTS) and "<style" not in html
    assert not re.search(r"\s(style|on\w+)=", html)
    assert "ui-v1" not in html and "admin-gate" not in html


def test_the_header_names_the_parish_and_then_the_campaign():
    """One header row: the parish, the campaign beneath (#2648)."""
    html = page()
    assert '<body class="fam fam-page fam-form" data-date-format="iso">' in html
    assert (
        "Saint Example Parish"
        '<span class="fam-campaign">Stewardship 2027</span></p>' in html
    )
    assert 'data-icons="/static/parishkit/icons.svg"' in html


def test_the_testing_banner_and_session_notices_are_family_notices():
    """Each notice has its icon, beside words that carry its meaning."""
    html = page(testing=True)
    for notice in (
        'class="notice notice-warning family-testing" role="status"',
        'id="browser-unsupported" class="notice notice-danger" role="alert" hidden',
        'id="session-warning" class="notice notice-warning" role="status"',
        'id="session-expired" class="notice notice-danger" role="alert" hidden',
    ):
        assert notice in html, notice
    assert html.count('<svg class="icon icon-lg" aria-hidden="true">') == 5


def test_the_family_session_moved_out_of_the_admin_script():
    """F1(a): Family pages load no ui-v1.js, so its Family-only parts went
    with them: the session timers to family-session-v1.js, and the
    script-built toggletip in favour of the shared one."""
    admin = read(STATIC / "ui-v1.js")
    session = read(STATIC / "family-session-v1.js")
    form = read(STATIC / "family-v1.js")
    for name in ("data-family-session", "/family/presence", "/family/keepalive"):
        assert name not in admin and name in session, name
    assert "StewardshipToggletip" not in admin + form
    assert "data-tip-toggle" in form


def test_the_form_asks_in_a_dialog_not_window_confirm():
    """The Stewardship UI spec drops window.confirm on converted pages."""
    form = read(STATIC / "family-v1.js")
    assert not re.search(r"window\.confirm\(", form) and "showModal()" in form
