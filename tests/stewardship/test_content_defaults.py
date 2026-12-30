"""Approved default page and email text passes every real content validator."""

import hashlib
import re
from pathlib import Path
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import content_defaults
from parishkit.stewardship.accounts.content_defaults import (
    EMAILS,
    PAGES,
    default_data,
    default_initial,
    email_text,
)
from parishkit.stewardship.accounts.content_forms import ContentForm, sample_render
from parishkit.stewardship.accounts.content_schema import (
    EMAIL_SLOTS,
    PAGE_SLOTS,
    validate_content_records,
)
from parishkit.stewardship.jobs.digest_content import DigestTemplate
from parishkit.stewardship.jobs.family_mail_content import (
    FamilyMailTemplate,
    render_family_mail,
)
from parishkit.stewardship.jobs.outbox_validation import DeliveryIdentity
from parishkit.stewardship.mail_layout import email_document
from parishkit.stewardship.web.content import (
    PLACEHOLDER,
    prepare_content,
    sanitize_html,
    validate_admin_digest_content,
    validate_family_email,
    validate_receipt_content,
    validate_template,
)
from parishkit.stewardship.web.presentation import campaign_year

from .campaign_factory import campaign, financial

# The retired receipt closing note (#260) and the never-sent critical alert
# (#913) have no default.
LIVE_PAGE_SLOTS = PAGE_SLOTS - {"submission_confirmation"}
LIVE_EMAIL_SLOTS = EMAIL_SLOTS - {"critical_alert"}
SLOTS = [("page", slot) for slot in sorted(LIVE_PAGE_SLOTS)] + [
    ("email", slot) for slot in sorted(LIVE_EMAIL_SLOTS)
]
PARISH = {
    "name": "Sample Parish",
    "website": "https://parish.example.org/",
    "phone": "+12125551234",
    "email": "office@parish.example.org",
    "online_giving_url": "https://give.example.org/parish",
}
CAMPAIGN = campaign(
    modules=["census", "ministry", "financial"],
    ministry_duids=[1],
    financial=financial(),
    year_label=None,
)["values"]


def saved(kind, slot):
    """Save one default through the editor form exactly as a manual save does."""
    form = ContentForm(
        default_data(kind, slot) | {"base_digest": "a" * 64}, kind=kind, slot=slot
    )
    assert form.is_valid(), form.errors
    return form.values(campaign_id=str(uuid4()), slot=slot)


def test_every_slot_has_a_default():
    """No named slot is left without approved text."""
    assert set(PAGES) == LIVE_PAGE_SLOTS and set(EMAILS) == LIVE_EMAIL_SLOTS


@pytest.mark.parametrize("kind,slot", SLOTS)
def test_default_passes_every_content_validator(kind, slot):
    """Form, sanitizer, placeholder, credential, receipt and digest rules all pass."""
    value = saved(kind, slot)
    assert value["html"] == sanitize_html(value["html"])
    for part in (value["html"], value["text"]):
        validate_template(part)
    validate_content_records(
        {
            "sections": {
                "campaigns": [
                    {"id": value["campaign_id"], "values": {"content_versions": {}}}
                ],
                "content": [{"id": str(uuid4()), "values": value}],
            }
        }
    )
    if kind == "email":
        validate_template(value["subject"], subject=True)
    if slot in {"initial", "reminder"}:
        validate_family_email(value["subject"], value["html"], value["text"])
        FamilyMailTemplate(value["subject"], value["html"], value["text"])
    if slot == "confirmation":
        validate_receipt_content(value["subject"] or "", value["html"], value["text"])
    if slot in {"daily_digest", "weekly_digest"}:
        validate_admin_digest_content(value["subject"], value["html"], value["text"])
        DigestTemplate(value["subject"], value["html"], value["text"])


def test_every_saved_default_old_or_new_stays_as_it_is():
    """What a site saved from a default, today's or a retired one, holds no table
    and comes out of the sanitizer as it went in, so no improvement of it marks
    that text as changed (#4304)."""
    from parishkit.stewardship.accounts.content_defaults import (
        RETIRED_EMAILS,
        RETIRED_PAGES,
    )

    texts = [*PAGES.values(), *(email.html for email in EMAILS.values())]
    texts += [html for old in RETIRED_PAGES.values() for html in old]
    texts += [email.html for old in RETIRED_EMAILS.values() for email in old]
    assert len(texts) > len(SLOTS)
    for source in texts:
        assert "<table" not in source
        stored = prepare_content(source)
        assert prepare_content(stored.html) == stored


@pytest.mark.parametrize("kind,slot", SLOTS)
def test_default_renders_every_placeholder_with_sample_values(kind, slot):
    """The fictional preview fills every placeholder and keeps the HTML safe."""
    rendered = sample_render(saved(kind, slot), parish=PARISH, campaign=CAMPAIGN)
    for part in rendered.values():
        assert part is None or not PLACEHOLDER.search(part)
    # A form part's picture (#1063) is the program's own, never saved.
    saved_html = re.sub(r'<p><img src="/static/[^>]*></p>', "", rendered["html"])
    assert saved_html == sanitize_html(saved_html)
    assert "Sample Parish" in rendered["html"] or slot in {
        "census",
        "member_census",
        "ministry",
        # The sign-in help is one generic sentence (#206).
        "login_help",
        # A general reflection on caring for creation; it names no parish.
        "closing",
        # One instruction line; the page's Submit button names the parish.
        "review",
        # "the parish office", never "the <parish name> parish office" (#3089);
        # the page's header names the parish.
        "access_denied",
        # Short, under the page's Welcome heading (#3091); the header names
        # the parish and the campaign.
        "welcome",
        # The report emails' subjects name the parish (#720); their intros
        # do not repeat it.
        "daily_digest",
        "weekly_digest",
    }


def test_emails_are_html_with_link_preserving_plain_text():
    """Plain text writes each link target out, so the Family link survives."""
    for slot in EMAILS.keys() - {"daily_digest"}:
        value = saved("email", slot)
        assert value["html"].startswith("<p>") and value["text"]
    # The daily report's compiled opening line replaced its intro (#1532).
    daily = saved("email", "daily_digest")
    assert (daily["html"], daily["text"]) == ("", "")
    initial = saved("email", "initial")
    assert "Begin your household’s renewal: {{ family_url }}" in initial["text"]
    assert "{{ family_code }}" in initial["text"]
    assert email_text('<p><a href="https://example.org/">Go</a></p>') == (
        "Go: https://example.org/"
    )


def test_no_default_text_or_template_advises_turning_a_phone_sideways():
    """The Family form works in portrait, so orientation advice is obsolete."""
    templates = Path(content_defaults.__file__).parent / "templates"
    texts = [repr(PAGES), repr(EMAILS)] + [
        path.read_text() for path in templates.rglob("*.html")
    ]
    for text in texts:
        assert "landscape" not in text.lower() and "sideways" not in text.lower()


def test_receipt_links_to_online_giving_without_assuming_a_pledge():
    """The real receipt renderer fills the giving link; no pledge is assumed.

    A campaign without the Financial module has no pledge, and placeholders
    have no conditionals, so the default only invites online giving (#385).
    """
    rendered = sample_render(
        saved("email", "confirmation"), parish=PARISH, campaign=CAMPAIGN
    )
    assert 'href="https://give.example.org/parish"' in rendered["html"]
    assert "pledge" not in rendered["html"] and "pledge" not in rendered["text"]
    assert "please click here: https://give.example.org/parish" in rendered["text"]
    fallback = sample_render(
        saved("email", "confirmation"),
        parish={
            key: value for key, value in PARISH.items() if key != "online_giving_url"
        },
        campaign=CAMPAIGN,
    )
    assert 'href="https://parish.example.org/"' in fallback["html"]


def test_invitation_renders_through_the_family_mail_renderer():
    """The credential-redacting Family renderer accepts the default invitation."""
    value = saved("email", "initial")
    scope = uuid4()
    rendered = render_family_mail(
        identity=DeliveryIdentity(
            scope_id=scope,
            campaign_id=scope,
            family_id=uuid4(),
            semantic_key=uuid4(),
            mode="production",
            routing="production",
            purpose="initial",
            credential_namespace="production",
        ),
        configuration_id=uuid4(),
        template_id=uuid4(),
        template=FamilyMailTemplate(value["subject"], value["html"], value["text"]),
        values={
            "parish_name": "Sample Parish",
            "parish_phone": "+12125551234",
            "parish_email": "office@parish.example.org",
            "campaign_year": "2027",
            "campaign_end": "February 7, 2027",
            "financial_start": "January 1, 2027",
            "head_salutation": "Alex and Sam Sample",
            "generic_family_url": "https://parish.example.org/",
        },
        sender="parish@example.org",
        intended_recipients=("family@example.org",),
    )
    assert rendered.subject == "Sample Parish 2027 Stewardship Renewal"
    assert "office@parish.example.org" in rendered.text
    assert "Dear Alex and Sam Sample:" in rendered.text


@pytest.mark.parametrize("slot", ["initial", "reminder"])
def test_family_emails_greet_the_heads_by_the_current_placeholder_name(slot):
    """Defaults greet {{ head_salutation }}; the older name is a retired default.

    Content a parish saved from the earlier default, which greeted
    {{ family_member_names }}, still counts as the default (#471).
    """
    from parishkit.stewardship.accounts.content_defaults import (
        RETIRED_EMAILS,
        retired_data,
    )
    from parishkit.stewardship.accounts.content_forms import (
        _DefaultForm,
        default_values,
        matches_default,
    )

    assert "<p>Dear {{ head_salutation }}:</p>" in EMAILS[slot].html
    assert "family_member_names" not in EMAILS[slot].html
    # The second retired text is the one before #4071, with today's name.
    older, before_4071 = RETIRED_EMAILS[slot]
    assert "<p>Dear {{ family_member_names }}:</p>" in older.html
    assert older.html.replace("family_member_names", "head_salutation") == (
        before_4071.html
    )
    owner = str(uuid4())
    data = retired_data("email", slot)[0]
    form = _DefaultForm(data, kind="email", slot=slot)
    assert form.is_valid()
    retired = form.values(campaign_id=owner, slot=slot)
    assert retired != default_values("email", slot, campaign_id=owner)
    assert matches_default(retired)


@pytest.mark.parametrize(
    "slot,now,before,shown",
    [
        # "the parish office", not "the <parish name> parish office". What it
        # draws is the text before #4383 (REDRAWN_AS), not today's.
        (
            "access_denied",
            "contact the parish office at",
            "contact the {{ parish_name }} parish office",
            "Sample Parish parish office",
        ),
        # The sign-in page's fixed line says where the code is; the
        # instructions no longer say it a third time.
        (
            "login_help",
            "Enter your Family code to open your household’s form.",
            "Enter the Family code from your invitation email",
            "from your invitation email",
        ),
    ],
)
def test_sign_in_and_denial_defaults_redraw_their_untouched_earlier_text(
    monkeypatch, slot, now, before, shown
):
    """The sign-in and access-denied defaults changed in #3089. A copy saved
    untouched from the earlier default still counts as default and, as the
    Ministry text does (#2998), is drawn as the default that replaced it, on the Family
    pages (render_pages) and in Admin samples; an edited copy keeps its
    words, and the stored copy is never rewritten."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import hosted_file_content, hosted_files
    from parishkit.stewardship.accounts.content_defaults import (
        PAGES,
        drawn_values,
        retired_data,
    )
    from parishkit.stewardship.accounts.content_forms import (
        _DefaultForm,
        default_values,
        matches_default,
    )
    from parishkit.stewardship.responses import page_content

    assert now in PAGES[slot] and before not in PAGES[slot]
    data, *later = retired_data("page", slot)
    assert before in data["html"]
    form = _DefaultForm(data, kind="page", slot=slot)
    assert form.is_valid()
    owner = str(uuid4())
    old = form.values(campaign_id=owner, slot=slot)
    current = default_values("page", slot, campaign_id=owner)
    if later:
        (replaced,) = later
        form = _DefaultForm(replaced, kind="page", slot=slot)
        assert form.is_valid()
        current = form.values(campaign_id=owner, slot=slot)
    edited = old | {"html": old["html"].replace("<p>", "<p>Please. ", 1)}
    assert matches_default(old) and not matches_default(edited)
    assert drawn_values(old) == current
    assert drawn_values(edited) == edited

    rows = [SimpleNamespace(slot=slot, html=old["html"], text=old["text"])]
    fake = SimpleNamespace(objects=SimpleNamespace(filter=lambda *a, **k: rows))
    monkeypatch.setattr(page_content, "ContentVersion", fake)
    monkeypatch.setattr(hosted_file_content, "links_for", lambda *a, **k: {})
    monkeypatch.setattr(hosted_files, "public_origin", lambda: "")
    family = SimpleNamespace(record_id=owner, values={"content_versions": {}})
    fill = {
        "parish_name": "Sample Parish",
        "parish_phone": "555-0100",
        "parish_email": "office@example.org",
    }
    drawn = page_content.render_pages(1, family, {slot}, fill)[slot]
    assert now in drawn and shown not in drawn
    rows[0] = SimpleNamespace(slot=slot, html=edited["html"], text="")
    kept = page_content.render_pages(1, family, {slot}, fill)[slot]
    assert "Please." in kept and shown in kept
    sample = sample_render(old, parish=PARISH, campaign=CAMPAIGN)
    assert now in sample["html"] and shown not in sample["html"]


@pytest.mark.parametrize(
    "slot,digest,shown",
    [
        (
            "pre_start",
            "9fb0629ca300e0256c9c01456a80a477e19e0ba848f5b7515a2e0af345d8a453",
            "Your household will receive an email invitation",
        ),
        (
            "access_denied",
            "a81163ec37eb83c09247d649c254b44e8691792cd8ff240477784de3a96bdf97",
            "exactly as it appears in your invitation email, or use",
        ),
    ],
)
def test_a_running_site_keeps_its_texts_that_name_only_an_email(
    monkeypatch, slot, digest, shown
):
    """#4383: a Family without email gets a letter, so today's defaults don't
    promise an email. A copy saved from the earlier default keeps its words, on
    the Family pages (render_pages) and in Admin samples, and still reads as
    Default text, though the access-denied slot is redrawn."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import hosted_file_content, hosted_files
    from parishkit.stewardship.accounts.content_defaults import (
        drawn_values,
        retired_data,
    )
    from parishkit.stewardship.accounts.content_forms import (
        _DefaultForm,
        default_values,
        matches_default,
    )
    from parishkit.stewardship.responses import page_content

    # Frozen: exactly the text shipped before #4383.
    data = retired_data("page", slot)[-1]
    assert hashlib.sha256(data["html"].encode()).hexdigest() == digest
    form = _DefaultForm(data, kind="page", slot=slot)
    assert form.is_valid()
    owner = str(uuid4())
    old = form.values(campaign_id=owner, slot=slot)
    current = default_values("page", slot, campaign_id=owner)
    assert matches_default(old) and old != current
    assert drawn_values(old) == old and drawn_values(current) == current
    assert shown not in current["html"] and "invitation" in current["html"]

    rows = [SimpleNamespace(slot=slot, html=old["html"], text=old["text"])]
    fake = SimpleNamespace(objects=SimpleNamespace(filter=lambda *a, **k: rows))
    monkeypatch.setattr(page_content, "ContentVersion", fake)
    monkeypatch.setattr(hosted_file_content, "links_for", lambda *a, **k: {})
    monkeypatch.setattr(hosted_files, "public_origin", lambda: "")
    family = SimpleNamespace(record_id=owner, values={"content_versions": {}})
    fill = {
        "parish_name": "Sample Parish",
        "parish_phone": "555-0100",
        "parish_email": "office@example.org",
        "campaign_year": "2055",
        "campaign_start": "January 5, 2055",
    }
    assert shown in page_content.render_pages(1, family, {slot}, fill)[slot]
    assert shown in sample_render(old, parish=PARISH, campaign=CAMPAIGN)["html"]


def test_welcome_and_financial_defaults_are_short_and_repeat_nothing():
    """#3091: the defaults are shorter; the Welcome text has no heading of
    its own (the page's Welcome heading is shown), and the Financial text
    names no commitment period (the pledge panel's sentence does)."""
    from parishkit.stewardship.web.content import prepare_content

    welcome, financial_text = PAGES["welcome"], PAGES["financial"]
    assert "<h" not in welcome and "Welcome" not in welcome
    (earlier,) = content_defaults.RETIRED_PAGES["financial"]
    assert "{{ financial_start }} through {{ financial_end }}" in earlier
    for name in ("financial_start", "financial_end", "financial_period"):
        assert name not in financial_text
    words = {
        slot: len(prepare_content(PAGES[slot]).text.split())
        for slot in ("welcome", "financial")
    }
    assert words["welcome"] <= 100 and words["financial"] <= 160, words


@pytest.mark.parametrize(
    "slot,index,now,before,shown",
    [
        (
            "welcome",
            0,
            "How do we choose to use it?",
            "Welcome to {{ parish_name }}'s",
            "Welcome to Sample Parish's",
        ),
        (
            "welcome",
            1,
            "How do we choose to use it?",
            "Welcome to {{ parish_name }}’s",
            "Welcome to Sample Parish’s",
        ),
        (
            "financial",
            0,
            "from your IRA directly to the parish",
            "the commitment you make here covers",
            "covers January 1, 2055 through December 31, 2055",
        ),
    ],
)
def test_a_running_site_keeps_its_earlier_welcome_and_financial_text(
    monkeypatch, slot, index, now, before, shown
):
    """A copy saved from an earlier Welcome or Financial default keeps its
    own words even if it was never edited (#3091, Administrator), on the
    Family pages (render_pages) and in Admin samples, unlike the pages in
    REDRAWN_PAGES; it still reads as Default text. Only a campaign that
    starts from today's default shows the shorter text."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import hosted_file_content, hosted_files
    from parishkit.stewardship.accounts.content_defaults import (
        drawn_values,
        retired_data,
    )
    from parishkit.stewardship.accounts.content_forms import (
        _DefaultForm,
        default_values,
        matches_default,
    )
    from parishkit.stewardship.responses import page_content

    data = retired_data("page", slot)[index]
    assert before in data["html"] and before not in PAGES[slot]
    assert now in PAGES[slot] and now not in data["html"]
    form = _DefaultForm(data, kind="page", slot=slot)
    assert form.is_valid()
    owner = str(uuid4())
    old = form.values(campaign_id=owner, slot=slot)
    current = default_values("page", slot, campaign_id=owner)
    edited = old | {"html": old["html"].replace("<p>", "<p>Please. ", 1)}
    assert matches_default(old) and not matches_default(edited)
    for values in (old, edited, current):
        assert drawn_values(values) == values

    rows = []
    fake = SimpleNamespace(objects=SimpleNamespace(filter=lambda *a, **k: rows))
    monkeypatch.setattr(page_content, "ContentVersion", fake)
    monkeypatch.setattr(hosted_file_content, "links_for", lambda *a, **k: {})
    monkeypatch.setattr(hosted_files, "public_origin", lambda: "")
    family = SimpleNamespace(record_id=owner, values={"content_versions": {}})
    fill = {
        "parish_name": "Sample Parish",
        "campaign_year": "2055",
        "financial_start": "January 1, 2055",
        "financial_end": "December 31, 2055",
    }

    def family_page(values):
        """The page a Family sees for one stored copy."""
        rows[:] = [SimpleNamespace(slot=slot, html=values["html"], text=values["text"])]
        return page_content.render_pages(1, family, {slot}, fill)[slot]

    assert shown in family_page(old) and now not in family_page(old)
    assert shown in family_page(edited) and "Please." in family_page(edited)
    assert now in family_page(current) and shown not in family_page(current)
    sample = sample_render(old, parish=PARISH, campaign=CAMPAIGN)
    assert before.split("{{")[0] in sample["html"] and now not in sample["html"]


def test_ministry_instructions_match_the_family_form_controls():
    """The default names the Ministry card's exact answers from family-v1.js.

    The Ministry choices sit behind the card's Change details (#2998), so
    the text names the card's two answers, word for word, and not the
    choices behind them; and, for a person in no Ministry, the two answers
    of the card that asks whether to join one (#3090). It still opens with
    the earlier defaults' first sentence (Administrator, 2026-12-18).
    """
    from pathlib import Path

    import parishkit.stewardship.accounts as accounts

    script = (
        Path(accounts.__file__).parent / "static/stewardship/family-v1.js"
    ).read_text()
    # A card's answers unless it names others, as it does for a Member in no
    # Ministry (#3090).
    assert 'answers: words = ["All correct", "Change details"]' in script
    assert 'JOIN = "Join a ministry"' in script
    assert 'answers: ["Not now", JOIN]' in script
    assert PAGES["ministry"].startswith(
        "<p>Every talent is a gift from God. Check each person’s ministries"
    )
    for label in ("All correct", "Change details", "Join a ministry", "Not now"):
        assert f"<strong>{label}</strong>" in PAGES["ministry"]
    for hidden in (
        "Continue in this ministry",
        "Stop participating in this ministry",
        "join more ministries",
        # The "Current ministries" heading is no longer shown (#292).
        "Current ministries",
    ):
        assert hidden not in PAGES["ministry"]


@pytest.mark.parametrize("kind,slot", SLOTS)
def test_initial_values_start_an_unsaved_editor(kind, slot):
    """Every default starts with generated plain text (links as "label: URL")."""
    initial = default_initial(kind, slot)
    assert initial["html"] == default_data(kind, slot)["html"]
    assert initial["generate_text"] is True
    assert ("subject" in initial) is (kind == "email")


def test_default_content_selects_new_page_revisions_for_a_new_campaign():
    """Every applicable slot gets a default; legacy page references select them."""
    from parishkit.stewardship.accounts.content_forms import (
        applicable_slots,
        default_content,
        matches_default,
    )

    owner = str(uuid4())
    values = campaign(additional_information=False)["values"]
    records, versions = default_content(owner, values)
    assert [
        (row["values"]["kind"], row["values"]["slot"]) for row in records
    ] == applicable_slots(values)
    # Ten pages and three emails: report emails replaced the digests' (#1786).
    assert len(records) == 10 + 3
    assert all(matches_default(row["values"]) for row in records)
    assert versions == {
        row["values"]["slot"]: row["id"]
        for row in records
        if row["values"]["slot"]
        in {"welcome", "census", "closing", "review", "thank_you"}
        and row["values"]["kind"] == "page"
    }
    validate_content_records(
        {
            "sections": {
                "campaigns": [
                    {"id": owner, "values": values | {"content_versions": versions}}
                ],
                "content": records,
            }
        }
    )
    edited = records[0]["values"] | {"html": "<p>Mine</p>", "text": "Mine"}
    assert not matches_default(edited)


@pytest.mark.parametrize("financial_module", [False, True])
def test_invitation_reads_correctly_with_or_without_a_financial_period(
    financial_module,
):
    """No sentence depends on a placeholder that can be empty (no "as of .")."""
    values = (
        campaign(modules=["financial"], financial=financial())
        if financial_module
        else campaign()
    )["values"]
    for slot in ("initial", "reminder"):
        rendered = sample_render(saved("email", slot), parish=PARISH, campaign=values)
        for part in (rendered["html"], rendered["text"]):
            assert " ." not in part and " as of" not in part
    rendered = sample_render(saved("email", "initial"), parish=PARISH, campaign=values)
    year = campaign_year(values)
    assert f"The commitment you make is for {year}." in rendered["text"]


def test_the_earlier_daily_report_intro_is_a_retired_default():
    """Untouched content from "Here is yesterday’s report." still shows as default.

    The compiled report now opens with that sentence (#1532), so the
    delivered email leaves the untouched intro out (``default_daily_intro``)
    while an edited one is kept.
    """
    from parishkit.stewardship.accounts.content_defaults import retired_data
    from parishkit.stewardship.accounts.content_forms import (
        _DefaultForm,
        matches_default,
    )
    from parishkit.stewardship.jobs.digest_content import default_daily_intro

    owner = str(uuid4())
    data = retired_data("email", "daily_digest")[0]
    assert data["html"] == "<p>Here is yesterday’s report.</p>"
    form = _DefaultForm(data, kind="email", slot="daily_digest")
    assert form.is_valid()
    old = form.values(campaign_id=owner, slot="daily_digest")
    assert matches_default(old)
    assert default_daily_intro(old["html"], old["text"])
    assert default_daily_intro("", "")
    assert not default_daily_intro("<p>Here is yesterday’s report!</p>", old["text"])
    assert not default_daily_intro(old["html"], "Edited plain text.")


def test_content_saved_from_a_retired_default_still_matches_the_default():
    """Improving a default must not make a parish's untouched content "Custom"."""
    from parishkit.stewardship.accounts.content_defaults import (
        RETIRED_EMAILS,
        retired_data,
    )
    from parishkit.stewardship.accounts.content_forms import (
        _DefaultForm,
        default_values,
        matches_default,
    )

    owner = str(uuid4())
    assert "pledge" in RETIRED_EMAILS["confirmation"][0].html
    data = retired_data("email", "confirmation")[0]
    form = _DefaultForm(data, kind="email", slot="confirmation")
    assert form.is_valid()
    retired = form.values(campaign_id=owner, slot="confirmation")
    current = default_values("email", "confirmation", campaign_id=owner)
    assert retired != current
    assert matches_default(retired) and matches_default(current)
    assert not matches_default(retired | {"subject": "Edited"})
    # A page saved from the earlier Welcome heading (straight apostrophe,
    # before #385), or from the Welcome and Financial texts before #3091,
    # still counts as the default too.
    earlier = [
        (slot, data)
        for slot in ("welcome", "financial")
        for data in retired_data("page", slot)
    ]
    assert len(earlier) == 3
    for slot, page_data in earlier:
        page_form = _DefaultForm(page_data, kind="page", slot=slot)
        assert page_form.is_valid()
        old_page = page_form.values(campaign_id=owner, slot=slot)
        assert old_page != default_values("page", slot, campaign_id=owner)
        assert matches_default(old_page)
    # So do the Ministry texts from before the Ministry card (#2998) and
    # before #3090.
    ministry_data = retired_data("page", "ministry")
    assert len(ministry_data) == 2
    for data in ministry_data:
        ministry_form = _DefaultForm(data, kind="page", slot="ministry")
        assert ministry_form.is_valid()
        old_ministry = ministry_form.values(campaign_id=owner, slot="ministry")
        assert old_ministry != default_values("page", "ministry", campaign_id=owner)
        assert matches_default(old_ministry)
    assert retired_data("page", "post_end") == []


def _old_ministry(owner, index=0):
    """The Ministry page as a campaign stored it: created before #2998
    (``index`` 0), or before #3090 (1)."""
    from parishkit.stewardship.accounts.content_defaults import retired_data
    from parishkit.stewardship.accounts.content_forms import _DefaultForm

    data = retired_data("page", "ministry")[index]
    form = _DefaultForm(data, kind="page", slot="ministry")
    assert form.is_valid()
    return form.values(campaign_id=owner, slot="ministry")


def test_an_untouched_earlier_ministry_text_draws_as_the_card_default(monkeypatch):
    """A stored copy of the pre-card Ministry default draws the card's (#2998).

    Each campaign stores its own copy of every default page, so a campaign
    created before the Ministry card holds text naming controls that are
    now behind Change details. Drawn on the Family form, in Admin samples
    and in the editor, that copy is the default that replaced it, as before
    #3090: a running site keeps the text it shows, so today's default
    reaches only campaigns created afterwards. It is never rewritten, it
    still reads as Default text, and an edited copy keeps its words.
    """
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import (
        content_views,
        hosted_file_content,
        hosted_files,
    )
    from parishkit.stewardship.accounts.content_defaults import drawn_values
    from parishkit.stewardship.accounts.content_forms import (
        default_values,
        matches_default,
    )
    from parishkit.stewardship.responses import page_content

    owner = str(uuid4())
    old = _old_ministry(owner)
    current = _old_ministry(owner, 1)
    today = default_values("page", "ministry", campaign_id=owner)
    edited = old | {
        "html": old["html"].replace("Every talent", "Each talent"),
        "text": old["text"].replace("Every talent", "Each talent"),
    }
    assert drawn_values(old) == current != today
    assert drawn_values(edited) == edited and drawn_values(current) == current
    assert drawn_values(today) == today
    # Only REDRAWN_PAGES are redrawn; the Welcome page's earlier defaults
    # (#3091) and emails draw as stored.
    for data in content_defaults.retired_data("page", "welcome"):
        welcome = {"kind": "page", "slot": "welcome"} | data
        assert drawn_values(welcome) == welcome
    email = saved("email", "initial")
    assert drawn_values(email) == email
    # The Admin list still says Default text, and the edited copy Edited.
    assert content_views._content_state({"values": old}) == "default"
    assert content_views._content_state({"values": edited}) == "edited"

    # The Family form (render_pages), from stored rows; no database.
    rows = [
        SimpleNamespace(slot=slot, html=values["html"], text=values["text"])
        for slot, values in (("ministry", old), ("welcome", edited))
    ]
    fake = SimpleNamespace(objects=SimpleNamespace(filter=lambda *a, **k: rows))
    monkeypatch.setattr(page_content, "ContentVersion", fake)
    monkeypatch.setattr(hosted_file_content, "links_for", lambda *a, **k: {})
    monkeypatch.setattr(hosted_files, "public_origin", lambda: "")
    family = SimpleNamespace(record_id=owner, values={"content_versions": {}})
    pages = page_content.render_pages(1, family, {"ministry", "welcome"}, {})
    assert "<strong>Change details</strong>" in pages["ministry"]
    assert "Continue in this ministry" not in pages["ministry"]
    assert "<strong>Not now</strong>" not in pages["ministry"]
    # An edited copy, of any page, keeps its own words.
    assert "Each talent" in pages["welcome"]
    rows[0] = SimpleNamespace(slot="ministry", html=edited["html"], text="")
    edited_page = page_content.render_pages(1, family, {"ministry"}, {})["ministry"]
    assert "Each talent" in edited_page and "Continue in this ministry" in edited_page

    # Every Admin sample (Pages and emails preview, the content review and
    # history) draws through sample_render.
    sample = sample_render(old, parish=PARISH, campaign=CAMPAIGN)
    assert "<strong>All correct</strong>" in sample["html"]
    assert "Continue in this ministry" not in sample["html"] + sample["text"]
    sample = sample_render(edited, parish=PARISH, campaign=CAMPAIGN)
    assert "Continue in this ministry" in sample["html"]

    # The editor opens on the drawn text too, so an Admin edits the text
    # Families see; the stored record it replaces is untouched.
    monkeypatch.setattr(
        content_views, "_records", lambda *a: [{"id": "r", "values": old}]
    )
    monkeypatch.setattr(
        content_views, "page_slots", lambda *a: {"ministry": "Ministry"}
    )
    campaign_row = SimpleNamespace(
        pk=owner, active_configuration=SimpleNamespace(values={})
    )
    label, previous, note, shown = content_views.editor_content(
        None, campaign_row, "page", "ministry"
    )
    assert (label, note) == ("Ministry", None)
    assert previous["values"] == old and shown == current
    assert matches_default(previous["values"])


def test_a_running_site_keeps_its_earlier_ministry_text(monkeypatch):
    """A copy saved from the Ministry default before #3090 keeps its own
    words even if it was never edited (Administrator, 2026-12-17), on the
    Family page (render_pages) and in Admin samples, though its slot is
    redrawn; it still reads as Default text. Only a campaign that starts
    from today's default names Join a ministry and Not now."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import hosted_file_content, hosted_files
    from parishkit.stewardship.accounts.content_defaults import drawn_values
    from parishkit.stewardship.accounts.content_forms import (
        default_values,
        matches_default,
    )
    from parishkit.stewardship.responses import page_content

    # Frozen: exactly the text shipped before #3090.
    (old_html,) = [
        data["html"]
        for data in content_defaults.retired_data("page", "ministry")
        if "<strong>All correct</strong>. To stop one" in data["html"]
    ]
    assert hashlib.sha256(old_html.encode()).hexdigest() == (
        "eacb403045ccf1f700ca6d9d1aa8f0764e4ea87cf0b6dc15de9af9ba5c280ada"
    )
    owner = str(uuid4())
    old = _old_ministry(owner, 1)
    current = default_values("page", "ministry", campaign_id=owner)
    assert old["html"] == old_html
    assert matches_default(old) and old != current
    assert drawn_values(old) == old and drawn_values(current) == current

    rows = [SimpleNamespace(slot="ministry", html=old["html"], text=old["text"])]
    fake = SimpleNamespace(objects=SimpleNamespace(filter=lambda *a, **k: rows))
    monkeypatch.setattr(page_content, "ContentVersion", fake)
    monkeypatch.setattr(hosted_file_content, "links_for", lambda *a, **k: {})
    monkeypatch.setattr(hosted_files, "public_origin", lambda: "")
    family = SimpleNamespace(record_id=owner, values={"content_versions": {}})
    drawn = page_content.render_pages(1, family, {"ministry"}, {})["ministry"]
    sample = sample_render(old, parish=PARISH, campaign=CAMPAIGN)
    for html in (drawn, sample["html"]):
        # Both texts open "Every talent is a gift from God."; the earlier
        # one's second sentence is its own.
        assert "Every talent is a gift from God. If this person’s" in html
        assert "Check each person’s" not in html
        assert "<strong>Not now</strong>" not in html


def _email_values(slot, html, subject):
    """An email as a campaign stored it when ``html`` was its default."""
    from parishkit.stewardship.accounts.content_forms import _DefaultForm

    data = {"subject": subject, "html": html, "generate_text": "on", "text": ""}
    form = _DefaultForm(data, kind="email", slot=slot)
    assert form.is_valid(), form.errors
    return form.values(campaign_id=str(uuid4()), slot=slot)


# Words that only the texts before #4071 have, and only those after it.
BEFORE_4071 = {
    "initial": ("If the link above doesn’t work",),
    "reminder": ("If the link above doesn’t work",),
    "confirmation": ("If anything needs to change, please contact",),
}
SINCE_4071 = {
    "initial": (
        "Please complete your household’s renewal by",
        "If the button above doesn’t work",
        "please don’t forward this email",
    ),
    "reminder": ("If the button above doesn’t work", "please don’t forward this email"),
    "confirmation": (
        "To change an answer, open the link",
        "Your latest answers count.",
    ),
}


def test_the_retired_family_emails_are_frozen():
    """Each is exactly the subject, HTML and plain text that was shipped.

    A stored copy counts as Default text only while it equals one of these, and
    the retired texts share parts with today's, so a change to such a part must
    fail here (#4071). The digests were taken from the release before it."""
    from parishkit.stewardship.accounts.content_defaults import RETIRED_EMAILS

    found = {
        slot: [
            hashlib.sha256(
                "\n".join((one.subject, one.html, email_text(one.html))).encode()
            ).hexdigest()
            for one in RETIRED_EMAILS[slot]
        ]
        for slot in ("initial", "reminder", "confirmation")
    }
    assert found == {
        "initial": [
            "16e83f479c13351893303720667df55516a8079ba087fbcd3d32e92df2feb6e2",
            "45e434dceba17ae602f29416f721a8957dc9f1972ad843bb716b66e497c6e71f",
        ],
        "reminder": [
            "f611fbbe278833102c99a17c4720ee06c5905fea18e2609254111befbe57a3eb",
            "a9ea319bbf9b3e9399d17174a79bbeb6e14a18b0a23dab56d058c4db5dda16e1",
        ],
        "confirmation": [
            "c1cc2359ae67a019a649583f497bbf024f1cb230be1996c6ff49ad0b4d9a41df",
            "ce7b6f8909bc1854c0af11e104f235ae8355074a797c3d51285a21fdbeae00d8",
        ],
    }


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("slot", ["initial", "reminder", "confirmation"])
def test_a_running_site_keeps_its_earlier_emails(monkeypatch, slot, index, edited):
    """A campaign's stored invitation, reminder and confirmation keep every word
    when the defaults change (#4071, Administrator), edited or not: in samples,
    in the editor and, for the first two, in the mail that is rendered from the
    stored copy. An untouched copy still reads as Default text."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import content_views
    from parishkit.stewardship.accounts.content_defaults import (
        RETIRED_EMAILS,
        drawn_values,
    )
    from parishkit.stewardship.accounts.content_forms import matches_default

    email = RETIRED_EMAILS[slot][index]
    html = email.html.replace("In gratitude", "With thanks") if edited else email.html
    if edited and slot == "confirmation":
        html = html.replace("Peace in Christ", "With thanks")
    old = _email_values(slot, html, email.subject)
    assert drawn_values(old) == old
    assert matches_default(old) is not edited
    state = "edited" if edited else "default"
    assert content_views._content_state({"values": old}) == state

    # The editor opens on the stored words, and saving them as shown is no change.
    record = {"id": str(uuid4()), "values": old}
    monkeypatch.setattr(content_views, "_records", lambda *a: [record])
    row = SimpleNamespace(
        pk=old["campaign_id"], active_configuration=SimpleNamespace(values={})
    )
    revision = None if slot == "confirmation" else record["id"]
    _label, previous, _note, shown = content_views.editor_content(
        None, row, "email", slot, revision
    )
    assert previous is record and shown == old
    form = ContentForm(
        {
            "subject": shown["subject"],
            "html": shown["html"],
            "generate_text": "on",
            "text": "",
            "base_digest": "a" * 64,
        },
        kind="email",
        slot=slot,
    )
    assert form.is_valid(), form.errors
    assert form.values(campaign_id=old["campaign_id"], slot=slot) == old

    sample = sample_render(old, parish=PARISH, campaign=CAMPAIGN)
    parts = [(sample["html"], sample["text"])]
    if slot != "confirmation":
        template = FamilyMailTemplate(old["subject"], old["html"], old["text"])
        assert (template.html, template.text) == (old["html"], old["text"])
        parts.append((template.html, template.text))
    for part in (one for pair in parts for one in pair):
        assert all(words in part for words in BEFORE_4071[slot])
        assert not any(words in part for words in SINCE_4071[slot])
        assert ("With thanks" in part) is edited


def test_a_new_campaign_starts_with_the_clearer_emails():
    """The approved words of #4071, in the HTML and in the plain text."""
    from parishkit.stewardship.accounts.content_forms import default_content

    values = campaign()["values"]
    records, _versions = default_content(str(uuid4()), values)
    emails = {
        row["values"]["slot"]: row["values"]
        for row in records
        if row["values"]["kind"] == "email"
    }
    assert emails.keys() == SINCE_4071.keys()
    for slot, email in emails.items():
        for part in (email["html"], email["text"]):
            assert all(words in part for words in SINCE_4071[slot])
            assert not any(words in part for words in BEFORE_4071[slot])
    end = "{{ campaign_end }}"
    contact = "{{ parish_phone }} or email {{ parish_email }}"
    assert emails["confirmation"]["text"].endswith(
        "To change an answer, open the link in your invitation email again by "
        f"{end} and submit again. Your latest answers count. If you need help, "
        f"contact the parish office at {contact}."
    )
    for slot in ("initial", "reminder"):
        # The sign-in address is a link, and the plain text gives it once.
        address = "{{ generic_family_url }}"
        assert f'<a href="{address}"' in emails[slot]["html"]
        assert emails[slot]["text"].count(address) == 1


def test_the_invitation_opens_with_what_is_asked_by_when_and_the_button():
    """The first words are what an inbox shows after the subject, and the button
    comes before the letter, which is all still there (#4071)."""
    from parishkit.stewardship.accounts.content_defaults import RETIRED_EMAILS

    email = saved("email", "initial")
    assert email["text"].startswith(
        "Dear {{ head_salutation }}:\n\n"
        "Please complete your household’s renewal by {{ campaign_end }}.\n\n"
        "Begin your household’s renewal: {{ family_url }}\n\n"
        "If the button above doesn’t work"
    )
    code = email["html"].index("{{ family_code }}")
    private = email["html"].index("please don’t forward this email")
    letter = email["html"].index("<p>Stewardship is acknowledging God")
    assert code < private < letter
    # Every paragraph of the letter stayed, in its order.
    before = RETIRED_EMAILS["initial"][-1].html
    old_letter = before[
        before.index("<p>Stewardship is acknowledging") : before.index(
            "<p><strong><a href"
        )
    ]
    assert old_letter in EMAILS["initial"].html


@pytest.mark.parametrize("slot", ["initial", "reminder"])
def test_family_default_call_to_action_draws_as_one_button(slot):
    """The default invitation and reminder link renders as the email button (#732).

    The button rule matches the sanitizer's exact form of the default's bold
    link, so a change to that markup must not silently drop the button.
    """
    rendered = sample_render(saved("email", slot), parish=PARISH, campaign=CAMPAIGN)
    page = email_document(rendered["html"], family=True)
    assert page.count("border-collapse:separate") == 1
    assert "renewal</a></td></tr></tbody></table>" in page


def test_confirmation_default_has_no_email_button():
    """The receipt's links are inline, so it draws no button."""
    rendered = sample_render(
        saved("email", "confirmation"), parish=PARISH, campaign=CAMPAIGN
    )
    assert "border-collapse:separate" not in email_document(
        rendered["html"], family=True
    )


def test_thank_you_default_repeats_no_heading_and_promises_no_email():
    """The Thank You page draws its own "Thank you!" heading and success notice
    (#3092), so the default text repeats neither. Nor does it promise the
    confirmation email, which not every Family gets (#4165)."""
    html = content_defaults.PAGES["thank_you"]
    for repeated in ("<h", "close this page", "email", "spam"):
        assert repeated not in html
    assert "Thank you for taking the time" in html


def test_a_running_site_keeps_its_earlier_thank_you_text(monkeypatch):
    """A copy saved from the earlier Thank You default keeps its own words
    even if it was never edited (#3092, Administrator), on the Family page
    (render_pages) and in Admin samples, unlike the pages in REDRAWN_PAGES;
    it still reads as Default text. Only a campaign that starts from today's
    default shows the shorter text."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import hosted_file_content, hosted_files
    from parishkit.stewardship.accounts.content_defaults import (
        drawn_values,
        retired_data,
    )
    from parishkit.stewardship.accounts.content_forms import (
        _DefaultForm,
        default_values,
        matches_default,
    )
    from parishkit.stewardship.responses import page_content

    # Frozen: exactly the text shipped before #3092.
    (data,) = retired_data("page", "thank_you")
    assert hashlib.sha256(data["html"].encode()).hexdigest() == (
        "fa0c7dd40bb7496b369f9e9a34d52f16e46d8b5c44baf6178d33bdcf7aa470cb"
    )
    form = _DefaultForm(data, kind="page", slot="thank_you")
    assert form.is_valid()
    owner = str(uuid4())
    old = form.values(campaign_id=owner, slot="thank_you")
    current = default_values("page", "thank_you", campaign_id=owner)
    assert matches_default(old) and old != current
    assert drawn_values(old) == old and drawn_values(current) == current

    rows = [SimpleNamespace(slot="thank_you", html=old["html"], text=old["text"])]
    fake = SimpleNamespace(objects=SimpleNamespace(filter=lambda *a, **k: rows))
    monkeypatch.setattr(page_content, "ContentVersion", fake)
    monkeypatch.setattr(hosted_file_content, "links_for", lambda *a, **k: {})
    monkeypatch.setattr(hosted_files, "public_origin", lambda: "")
    family = SimpleNamespace(record_id=owner, values={"content_versions": {}})
    fill = {"parish_name": "Sample Parish"}
    drawn = page_content.render_pages(1, family, {"thank_you"}, fill)["thank_you"]
    sample = sample_render(old, parish=PARISH, campaign=CAMPAIGN)
    for html in (drawn, sample["html"]):
        assert "<h2>Thank You!</h2>" in html and "You may now close this page" in html
        assert "you will receive an email" in html
