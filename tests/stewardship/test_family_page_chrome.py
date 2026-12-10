"""The Family form's title, and no product footer on any page."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.responses import availability

FOOTER = "Stewardship and census"


def _service(monkeypatch, *, campaign_name, parish_name):
    """A stand-in configuration with an optional campaign and parish name."""
    campaign = (
        None
        if campaign_name is None
        else SimpleNamespace(active_configuration=SimpleNamespace(name=campaign_name))
    )
    parish = None if parish_name is None else SimpleNamespace(name=parish_name)
    monkeypatch.setattr(
        availability,
        "coherent_configuration",
        lambda store: SimpleNamespace(
            current_campaign=campaign,
            active_configuration=SimpleNamespace(parish=parish),
        ),
    )
    return SimpleNamespace(store=object())


@pytest.mark.parametrize(
    "campaign_name,parish_name,title",
    [
        ("Stewardship 2027", "St. Example", "Stewardship 2027"),
        ("", "St. Example", "St. Example"),
        (None, "St. Example", "St. Example"),
        (None, None, "Stewardship"),
    ],
)
def test_family_portal_title_prefers_campaign_then_parish(
    monkeypatch, campaign_name, parish_name, title
):
    """The generic "Family campaign" heading is gone (#220)."""
    service = _service(
        monkeypatch, campaign_name=campaign_name, parish_name=parish_name
    )
    assert availability.family_portal_title(service) == title


def test_family_form_shows_campaign_title_and_no_footer():
    """The form's header and <title> carry the campaign name; no product
    footer. Each page's own subject is its h1 (#2648), drawn by the script;
    without script the campaign name is the noscript notice's heading."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    html = render_to_string(
        "stewardship/family.html",
        {
            "portal_title": "Stewardship 2027",
            "server_now": now,
            "deadline": now + timedelta(hours=1),
            "absolute_deadline": now + timedelta(hours=4),
        },
    )
    assert '<span class="fam-campaign">Stewardship 2027</span>' in html
    assert '<noscript><h1 class="fam-subject">Stewardship 2027</h1>' in html
    assert "<title>Stewardship 2027" in html
    assert "Family campaign" not in html
    assert FOOTER not in html


@pytest.mark.parametrize(
    "template,context",
    [
        ("stewardship/family-login.html", {}),
        ("stewardship/family-unavailable.html", {}),
        ("stewardship/family-denied.html", {"retry_path": "/", "kind": "code"}),
    ],
)
def test_family_pages_have_no_product_footer(template, context):
    """Families see no "Stewardship and census" footer on any page."""
    assert FOOTER not in render_to_string(template, context)


def test_admin_denial_has_no_product_footer():
    """The footer is gone everywhere, including Admin sign-in denials (#244)."""
    html = render_to_string("stewardship/denied.html", {"retry_path": "/admin/login"})
    assert FOOTER not in html
