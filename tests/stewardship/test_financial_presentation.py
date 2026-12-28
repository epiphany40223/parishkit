"""Financial presentation contains only exact aggregates and scoped Family intent."""

from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.responses.financial_inputs import (
    financial_definition,
    financial_inputs,
    giving_observation,
)
from parishkit.stewardship.responses.financial_presentation import (
    financial_presentation,
    option_labels,
)
from parishkit.stewardship.responses.inputs import definition_digest
from parishkit.stewardship.web.content import SHARE_PLACEHOLDERS, validate_share_label

from .financial_factory import CAMPAIGN, configuration, cursor, record
from .test_financial_answers import CHECK, OPTIONS, OTHER


def definition():
    """Use genuine campaign validation and stable synthetic options."""
    values = configuration() | {"share_options": [asdict(row) for row in OPTIONS]}
    return financial_definition(values, campaign_id=CAMPAIGN)


@pytest.mark.parametrize("available", [False, True])
def test_first_and_repeat_financial_presentation_does_not_prefill_comparison(available):
    """A past pledge is read-only context, not an automatically renewed new pledge."""
    config = definition()
    inputs = financial_inputs(
        config,
        giving_observation(cursor(config), config) if available else None,
        family_duid=1,
        pledges=[record("1200.00")],
        contributions=[record("9.99")],
    )
    form = financial_presentation(inputs, None, parish_name="Sample Parish")
    assert form["answers"] == {
        "annual_pledge": "",
        "frequency": "",
        "shares": {},
        "cannot_give": False,
    }
    assert form["pledge"]["display"] == ("$1,200" if available else "Unavailable")
    assert form["observed_at"] == ("2026-10-15T04:00:00+00:00" if available else None)
    previous = {"annual_pledge": "0.00", "frequency": "", "shares": {OTHER: "Gift"}}
    form = financial_presentation(
        inputs,
        SimpleNamespace(answers={"financial": previous}),
        parish_name="Sample Parish",
    )
    # A response recorded before "cannot contribute" existed reads as False.
    assert form["answers"] == previous | {"cannot_give": False}
    assert form["previously_submitted"]
    form["answers"]["shares"].clear()
    assert previous["shares"] == {OTHER: "Gift"}
    assert financial_presentation(None, None, parish_name="Sample Parish") is None


@pytest.mark.parametrize(
    ("read", "ended"),
    [("2026-12-30", False), ("2026-12-31", False), ("2027-01-01", True)],
    ids=["day-before", "last-day", "day-after"],
)
def test_the_form_can_tell_an_ended_comparison_period(read, ended):
    """#4161: family-v1.js words the history as past when through_date sorts
    after the comparison period's end, so both are plain ISO dates; a gift
    dated after the period never counts, and a newer read alone never makes
    an open form stale."""
    config = definition()
    observation = giving_observation(cursor(config, read=read), config)
    inputs = financial_inputs(
        config,
        observation,
        family_duid=1,
        pledges=[],
        contributions=[
            record("500.00", effective_date="2026-12-30"),
            record("40.00", effective_date="2027-01-01"),
        ],
    )
    form = financial_presentation(inputs, None, parish_name="Sample Parish")
    assert form["through_date"] == read
    assert form["comparison"]["end"] == "2026-12-31"
    assert (form["through_date"] > form["comparison"]["end"]) is ended
    assert form["contributions"]["display"] == "$500"
    earlier = giving_observation(cursor(config), config)
    assert replace(inputs, observation=earlier).comparison() == inputs.comparison()


def test_pledge_years_come_from_the_periods_not_the_year_label():
    """Review's and the giving history's pledge years name their periods (#1923)."""
    values = configuration() | {"year_label": "2054"}
    values["financial"].update(
        comparison_start="2054-07-01", comparison_end="2055-06-30"
    )
    config = financial_definition(values, campaign_id=CAMPAIGN)
    money = financial_inputs(config, None, family_duid=1, pledges=[], contributions=[])
    form = financial_presentation(money, None, parish_name="Sample Parish")
    assert form["year_label"] == "2055"
    assert form["upcoming"]["start"] == "2055-01-01"
    assert form["comparison"]["years"] == "2054–2055"


@pytest.mark.parametrize(
    ("options", "shares"),
    [
        # A method no longer offered is left out of the form's answers.
        ([OPTIONS[0]], {CHECK: ""}),
        # A note on a method that no longer takes one is dropped.
        ([OPTIONS[0], replace(OPTIONS[1], free_text=False)], {CHECK: "", OTHER: ""}),
    ],
    ids=["removed", "no-longer-free-text"],
)
def test_the_form_starts_from_the_methods_offered_now(options, shares):
    """#3371: the form shows only what the campaign offers now; an earlier
    response's gone method or note is not drawn, so a Submit from it is valid."""
    values = configuration() | {"share_options": [asdict(row) for row in options]}
    config = financial_definition(values, campaign_id=CAMPAIGN)
    inputs = financial_inputs(config, None, family_duid=1, pledges=[], contributions=[])
    prior = SimpleNamespace(
        answers={
            "financial": {
                "annual_pledge": "10.00",
                "frequency": "annual",
                "shares": {CHECK: "", OTHER: "Gift"},
            }
        },
    )
    form = financial_presentation(inputs, prior, parish_name="Sample Parish")
    assert [row["id"] for row in form["options"]] == [row.id for row in options]
    assert form["unavailable_options"] == []
    assert form["answers"]["shares"] == shares


@pytest.mark.parametrize("placeholder", sorted(SHARE_PLACEHOLDERS))
def test_share_labels_admit_documented_financial_substitutions(placeholder):
    """Both YAML and the inert presenter support the same finite placeholder set."""
    label = "{{ " + placeholder + " }}"
    assert validate_share_label(label) == label
    values = configuration() | {
        "share_options": [{"id": CHECK, "label": label, "free_text": False}]
    }
    campaign_values(values)
    config = financial_definition(values, campaign_id=CAMPAIGN)
    labels = option_labels(config.options[0], config, parish_name="Sample Parish")
    assert all(labels.values()) and all("{{" not in value for value in labels.values())
    if placeholder == "pronoun":
        assert labels == {"none": "This household", "one": "I", "many": "We"}


@pytest.mark.parametrize(
    "label",
    ["{{ family_code }}", "{{ family_url }}", "{{ unknown }}", "{% include x %}"],
)
def test_yaml_share_labels_cannot_bypass_editor_template_validation(label):
    """Configuration publication cannot enable a private or executable placeholder."""
    values = configuration() | {
        "share_options": [{"id": CHECK, "label": label, "free_text": False}]
    }
    with pytest.raises(ConfigError):
        campaign_values(values)


@pytest.mark.parametrize(
    "change", ["year", "period", "option", "content", "limit", "frequency"]
)
def test_financial_definition_changes_invalidate_the_form(change, monkeypatch):
    """Displayed instructions and validation rules participate in stale admission."""
    from parishkit.stewardship.responses import inputs

    values = configuration()
    before = definition_digest(values)
    if change == "year":
        values["year_label"] = "Fiscal giving year"
    elif change == "period":
        values["financial"]["fund_duids"] = [5]
    elif change == "option":
        values["share_options"] = [asdict(OPTIONS[0])]
    elif change == "content":
        values["content_versions"]["financial"] = CHECK
    elif change == "limit":
        monkeypatch.setattr(inputs, "SHARE_TEXT_LIMIT", 1900)
    else:
        monkeypatch.setattr(inputs, "FREQUENCIES", {"annual": 1})
    assert definition_digest(values) != before


def test_unrelated_financial_definition_settings_do_not_invalidate():
    """Mail scheduling and disabled census content do not change a financial form."""
    values = configuration()
    before = definition_digest(values)
    values["email_schedule"] = "later"
    values["content_versions"]["census"] = CHECK
    assert definition_digest(values) == before
    # A short label is Admin-only wording (#1569): setting or changing one
    # never makes an open Family form stale.
    values["share_options"] = [asdict(OPTIONS[0])]
    before = definition_digest(values)
    values["share_options"][0]["short_label"] = "Check"
    assert definition_digest(values) == before
    values["share_options"][0]["short_label"] = "By check"
    assert definition_digest(values) == before


@pytest.mark.parametrize("label", [None, "Custom campaign year"])
def test_campaign_year_matches_admin_preview_pages_and_share_labels(monkeypatch, label):
    """One campaign year everywhere: the label, else the upcoming pledge year."""
    from parishkit.stewardship.accounts.content_forms import sample_render
    from parishkit.stewardship.responses import page_content, presentation

    text = "{{ campaign_year }}: {{ financial_period }}"
    values = configuration() | {
        "year_label": label,
        "share_options": [{"id": CHECK, "label": text, "free_text": False}],
        "content_versions": {"financial": OTHER},
    }
    config = financial_definition(values, campaign_id=CAMPAIGN)
    money = financial_inputs(config, None, family_duid=1, pledges=[], contributions=[])
    parish = {
        "name": "Sample Parish",
        "website": "https://example.org/",
        "phone": "+12025550100",
    }
    html = "<p>" + text + "</p>"
    preview = sample_render(
        {"html": html, "text": text, "subject": None}, parish=parish, campaign=values
    )
    monkeypatch.setattr(page_content, "reply_to", lambda configuration_id: "")
    monkeypatch.setattr(
        page_content.ContentVersion.objects,
        "filter",
        lambda *args, **kwargs: [
            SimpleNamespace(slot="financial", html=html, text=text)
        ],
    )
    page = presentation._page_content(
        SimpleNamespace(
            configuration=SimpleNamespace(
                parish=SimpleNamespace(
                    **parish,
                    configuration_id=CHECK,
                    online_giving_url=None,
                    date_format=None,
                )
            ),
            configuration_id=CHECK,
        ),
        SimpleNamespace(values=values, timezone=values["timezone"], record_id=CAMPAIGN),
        {},
        [],
        0,
        money,
    )
    assert page["financial"] == preview["html"]
    labels = option_labels(config.options[0], config, parish_name=parish["name"])
    assert set(labels.values()) == {preview["text"]}
    assert preview["text"].startswith((label or "2055") + ": January 1, 2055")


def test_the_family_definition_leaves_out_the_short_label():
    """A short label (#1569) never reaches the Family form's options; any
    other unexpected key still makes the definition unavailable."""
    from parishkit.stewardship.responses.financial_inputs import InvalidFinancialSource

    values = configuration() | {
        "share_options": [asdict(OPTIONS[0]) | {"short_label": "Check"}]
    }
    assert financial_definition(values, campaign_id=CAMPAIGN).options == (OPTIONS[0],)
    values["share_options"][0]["note"] = "x"
    with pytest.raises(InvalidFinancialSource):
        financial_definition(values, campaign_id=CAMPAIGN)
