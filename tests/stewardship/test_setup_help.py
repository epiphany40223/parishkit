"""Every visible wizard field explains itself, linked for assistive technology."""

import pytest
from django import forms
from django.utils.functional import Promise

from parishkit.stewardship.accounts import field_tips, setup_help
from parishkit.stewardship.accounts.campaign_forms import CampaignForm
from parishkit.stewardship.accounts.setup_branding_views import SetupLogoForm
from parishkit.stewardship.accounts.setup_credential_views import SetupCredentialForm
from parishkit.stewardship.accounts.setup_forms import FORMS
from parishkit.stewardship.responses import capabilities
from parishkit.stewardship.responses.capabilities import Handling

from .test_admin_help_topics import NEVER_CHANGES_PARISHSOFT


def visible(form):
    """Fields a person fills in; hidden identity/version fields need no help."""
    return {
        name: field
        for name, field in form.fields.items()
        if not isinstance(field.widget, forms.HiddenInput)
    }


def campaign_form():
    """The campaign form with the help Create the campaign and Campaign settings use."""
    form = CampaignForm()
    setup_help.apply(form, setup_help.ADMIN_CAMPAIGN, replace=True)
    return form


def full_help(field):
    """The field's complete help: its tip when it has one, else its visible help."""
    return str(getattr(field, "tip", field.help_text))


@pytest.mark.parametrize(
    "form",
    [
        *(form_type() for step, form_type in FORMS.items() if step != "branding"),
        SetupLogoForm(),
        campaign_form(),
        SetupCredentialForm("parishsoft"),
        SetupCredentialForm("google_workspace"),
        SetupCredentialForm("slack"),
    ],
    ids=lambda form: type(form).__name__,
)
def test_every_visible_setup_field_has_help_linked_by_aria(form):
    """Help renders under the control or in its tip, and the control points at it.

    Long help moves into a tip beside the label (field_tips.py); the control is
    then described by the tip's bubble too, so no explanation is lost to
    assistive technology.
    """
    fields = visible(form)
    assert fields
    for name, field in fields.items():
        assert full_help(field).strip(), name
        bound = form[name]
        described = [f"{bound.auto_id}_helptext"] if field.help_text else []
        if hasattr(field, "tip"):
            described.append(f"{bound.auto_id}_tip")
            assert len(str(field.help_text)) <= field_tips.LONG_HELP, name
        html = str(bound)
        assert f'aria-describedby="{" ".join(described)}"' in html, name
        # Whatever the control references is rendered in the field group.
        group = bound.as_field_group()
        assert all(f'id="{element}"' in group for element in described), name


def test_visible_hints_fit_on_one_line():
    """A hint that stays visible beside a tip must itself be short."""
    for name, hint in setup_help.HINTS.items():
        assert len(str(hint)) <= field_tips.LONG_HELP, name


def test_mail_and_testing_help_states_the_operational_facts():
    """The facts an administrator needs are present, not just field names."""
    mail = FORMS["mail"]()
    assert "https://mail.google.com/" in full_help(mail.fields["delegated_email"])
    # Every email goes through the Workspace SMTP relay (#2541).
    assert "SMTP relay" in full_help(mail.fields["delegated_email"])
    assert "Send mail as" in full_help(mail.fields["sender"])
    testing = full_help(FORMS["testing"]().fields["testing_recipient"])
    assert "real information" in testing
    workspace = full_help(SetupCredentialForm("google_workspace").fields["candidate"])
    assert "service_account" in workspace and "oauth2.googleapis.com" in workspace


# Every field the capability registry marks as written by ParishSoft's API,
# with the words the ParishSoft key help names it by (#3415). A field the
# registry adds to, or drops from, the API route fails the test below until
# this table and the help change with it.
API_FIELD_WORDS = {
    ("member", "first_name"): "names",
    ("member", "middle_name"): "names",
    ("member", "last_name"): "names",
    ("member", "nickname"): "names",
    ("member", "maiden_name"): "names",
    ("member", "birth_date"): "birth dates",
    ("member", "language"): "language",
    ("member", "email"): "email addresses",
    ("member", "home_phone"): "phone numbers",
    ("member", "mobile_phone"): "phone numbers",
    ("member", "work_phone"): "phone numbers",
}


def parishsoft_key_help():
    """The full help of the setup wizard's ParishSoft key field."""
    return full_help(SetupCredentialForm("parishsoft").fields["candidate"])


def test_parishsoft_key_help_says_the_key_also_writes():
    """The key's help names the census write and its switch (#3415).

    An IT person grants or judges the key on this text, so it must not say the
    system only reads ParishSoft while Update ParishSoft can write to it.
    """
    help_text = parishsoft_key_help()
    assert "write" in help_text and "Update ParishSoft" in help_text
    assert "parishsoft_publication" in help_text
    assert not NEVER_CHANGES_PARISHSOFT.search(help_text)


def test_the_key_help_names_every_field_parishsoft_writes():
    """The key help's field list follows the capability registry (#3415)."""
    written = {
        (entity, field)
        for entity, fields in capabilities._REGISTRY.items()
        for field, rule in fields.items()
        if rule.handling is Handling.API
    }
    assert written == set(API_FIELD_WORDS)
    help_text = parishsoft_key_help()
    assert [w for w in set(API_FIELD_WORDS.values()) if w not in help_text] == []


def test_no_setup_field_help_says_the_system_never_changes_parishsoft():
    """No setup_help text repeats the read-only claim (#3415).

    It reads the module's tables (nested ones too) and its standalone help
    strings, such as BACKUP_ENABLED_HINT and CREATION_TIMEZONE.
    """

    def strings(value):
        """Every help string in a table, reading nested tables too."""
        if isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        else:
            yield str(value)

    helps = {
        name: value
        for name, value in vars(setup_help).items()
        if name.isupper() and isinstance(value, (dict, str, Promise))
    }
    assert {"BACKUP_ENABLED_HINT", "CREATION_TIMEZONE_HINT", "CREDENTIALS"} <= set(
        helps
    )
    texts = [text for value in helps.values() for text in strings(value)]
    assert len(texts) > 40
    assert [text for text in texts if NEVER_CHANGES_PARISHSOFT.search(text)] == []


@pytest.mark.parametrize("target", ["parishsoft", "slack"])
def test_single_line_secrets_use_a_password_input_that_never_echoes(target):
    """API keys and bot tokens are one line; the value is never re-rendered."""
    form = SetupCredentialForm(target, {"candidate": "synthetic-secret"})
    html = str(form["candidate"])
    assert html.startswith('<span class="secret-field"><input')
    assert 'type="password"' in html
    assert 'autocomplete="off"' in html and 'spellcheck="false"' in html
    assert "maxlength=" in html and "required" in html
    assert "synthetic-secret" not in html
    kept = SetupCredentialForm(target, saved=True)
    assert "required" not in str(kept["candidate"])
    assert "encrypted" in full_help(kept.fields["candidate"])


def test_service_account_json_stays_a_write_only_text_area():
    """The multi-line Google key keeps its text area and never echoes."""
    form = SetupCredentialForm("google_workspace", {"candidate": '{"private": 1}'})
    html = str(form["candidate"])
    assert html.startswith("<textarea") and "private" not in html


def test_multi_select_help_says_how_to_choose_several():
    """The campaign help text keeps the shared multi-select instructions."""
    form = campaign_form()
    for name in ("ministry_duids", "fund_duids", "comparison_fund_duids"):
        # The how-to line stays visible; the full help is in the tip.
        text = str(form.fields[name].help_text)
        assert "Ctrl" in text and "Shift" in text, name
    assert "ParishSoft funds" in full_help(form.fields["fund_duids"])
