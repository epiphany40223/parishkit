"""Safe samples, plain-text generation and independent mail revision references."""

from html import unescape
from types import SimpleNamespace
from uuid import UUID

import pytest

from parishkit.stewardship.accounts.content_forms import (
    EMAIL_LABELS,
    HISTORY_EMAIL_LABELS,
    PAGE_LABELS,
    ContentForm,
    applicable_slots,
    family_access_message,
    introduction_left,
    page_slots,
    plain_text_left,
    revision_patch,
    sample_render,
)
from parishkit.stewardship.accounts.content_schema import EMAIL_SLOTS, PAGE_SLOTS

from .campaign_factory import campaign, financial, schedule
from .content_factory import content, content_document


def fields(**changes):
    """Ordinary HTML form payload, never a candidate patch supplied by a browser."""
    return {
        "base_digest": "a" * 64,
        "html": "<p>Hello {{ family_name }}</p>",
        "text": "",
        "generate_text": "on",
        **changes,
    }


def test_slots_and_module_visibility():
    """Every schema slot has a human name; disabled module fields are not offered."""
    assert set(PAGE_LABELS) == PAGE_SLOTS and set(HISTORY_EMAIL_LABELS) == EMAIL_SLOTS
    # The never-sent critical alert (#913) only labels history.
    assert set(EMAIL_LABELS) == EMAIL_SLOTS - {"critical_alert"}
    assert "retired" in str(HISTORY_EMAIL_LABELS["critical_alert"])
    assert ("email", "critical_alert") not in applicable_slots(campaign()["values"])
    slots = page_slots(campaign(additional_information=False)["values"])
    assert "census" in slots and "member_census" in slots
    assert not {"additional", "ministry", "financial"} & slots.keys()
    assert "census" not in page_slots(campaign(modules=["ministry"])["values"])
    # The retired receipt closing note (#260) only labels history.
    assert "submission_confirmation" not in slots
    assert "retired" in str(PAGE_LABELS["submission_confirmation"])


def test_the_thank_you_editor_says_what_the_page_already_shows():
    """The page draws its own heading (#3092), so its editor tells the
    Administrator not to repeat it, and that this text is the place to mention
    the confirmation email (#4165), of which the page says nothing. The note is
    not part of the page's name, which links use (#1063)."""

    def note(slot, kind="page"):
        """What stands above one text."""
        return ContentForm(kind=kind, slot=slot).note

    assert str(note("thank_you")) == (
        'The page already shows its "Thank you!" heading, so don\'t repeat it '
        "here. If you want to mention the confirmation email, do it in this text; "
        "some Families have no email address and get none."
    )
    assert note("welcome") is None and note("thank_you", "email") is None
    assert str(PAGE_LABELS["thank_you"]) == "Thank You page"
    assert str(PAGE_LABELS["closing"]) == "Closing page"


@pytest.mark.parametrize("generate", [False, True])
def test_content_sanitized_and_plain_text_independent(generate):
    """Sanitize before storage, with explicit generated or edited plaintext."""
    form = ContentForm(
        fields(
            generate_text="on" if generate else "",
            subject="Received",
            html='<p onclick="alert(1)">Hi</p><script>steal()</script>',
            text="" if generate else "Edited plain text",
        ),
        kind="email",
        slot="confirmation",
    )
    assert form.is_valid(), form.errors
    value = form.values(campaign_id="example", slot="confirmation")
    assert value["html"] == "<p>Hi</p>" and value["subject"] == "Received"
    assert value["text"] == ("Hi" if generate else "Edited plain text")


@pytest.mark.parametrize(
    "kind,changes",
    [
        ("page", {"html": "{{ unknown }}"}),
        ("email", {"subject": "Hi", "generate_text": "", "text": "{% unsafe %}"}),
        ("email", {"subject": "Bad\nsubject"}),
        ("email", {"subject": "{{ invalid }}"}),
        ("email", {"subject": ""}),
    ],
)
def test_invalid_template_form(kind, changes):
    """A safe typed field is not enough: placeholder/header rules still apply."""
    slot = "welcome" if kind == "page" else "confirmation"
    form = ContentForm(fields(**changes), kind=kind, slot=slot)
    assert not form.is_valid()
    assert "both body versions" not in str(form.errors)


@pytest.mark.parametrize("slot", ["initial", "reminder"])
@pytest.mark.parametrize("defect", ["html", "text", "code_subject", "link_subject"])
def test_family_access_contract_is_enforced_by_the_editor(slot, defect):
    """Invalid access alternatives never become signed previews or saved drafts."""
    payload = fields(
        subject="Invitation",
        html="<p>{{ family_code }} {{ family_url }}</p>",
        text="{{ family_code }} {{ family_url }}",
        generate_text="",
    )
    valid = ContentForm(payload, kind="email", slot=slot)
    assert valid.is_valid(), valid.errors
    if defect in {"html", "text"}:
        payload[defect] = "{{ family_code }}"
    else:
        payload["subject"] = (
            "{{ family_code }}" if defect == "code_subject" else "{{ family_url }}"
        )
    form = ContentForm(payload, kind="email", slot=slot)
    assert not form.is_valid()
    expected = {
        "html": "This text needs the Family's link ({{ family_url }}).",
        "text": "This text needs the Family's link ({{ family_url }}).",
        "code_subject": "The email subject contains {{ family_code }}.",
        "link_subject": "The email subject contains {{ family_url }}.",
    }[defect]
    assert expected in unescape(str(form.errors))
    # Each problem is shown at the field it is about (#563), never above.
    field = "subject" if defect.endswith("_subject") else defect
    assert {error.code for error in form.errors.as_data()[field]} == {"family_access"}
    assert "__all__" not in form.errors


@pytest.mark.parametrize("slot", ["initial", "reminder"])
def test_a_missing_link_is_said_once_where_it_is_fixed(slot):
    """Plain text made from the email text lacks what that lacks (#3268)."""
    form = ContentForm(
        fields(
            subject="Invitation",
            # A link without the Family link, so neither version has it.
            html="<p>{{ family_code }}</p>",
            text="",
            generate_text="on",
        ),
        kind="email",
        slot=slot,
    )
    assert not form.is_valid()
    assert form.errors == {
        "html": [
            "This text needs the Family's link ({{ family_url }}). Add it where the "
            "Family should see it."
        ]
    }


def test_generated_text_problem_names_the_generator_and_the_fix():
    """A placeholder lost only from generated text says how to fix it."""
    message = family_access_message("text", "missing", ["family_url"], generated=True)
    assert message.startswith(
        "The plain text made from the email text needs the Family's link"
    )
    assert "untick “Make the plain text from the email text”" in message


def test_checked_generation_refuses_typed_plain_text_instead_of_dropping_it():
    """Typed text that differs from the generated text is never silently lost."""
    data = fields(subject="Received", html="<p>Hello</p>", generate_text="on")
    receipt = {"kind": "email", "slot": "confirmation"}
    form = ContentForm(data | {"text": "My own words"}, **receipt)
    assert not form.is_valid()
    assert form.errors.as_data()["text"][0].code == "text_conflict"
    # Blank, or exactly the generated text (a read-only preview), is fine.
    for text in ("", "Hello", "A\r\n\r\nB"):
        if "A" in text:
            data = data | {"html": "<p>A</p><p>B</p>"}
        assert ContentForm(data | {"text": text}, **receipt).is_valid()
    # Unchecked, the typed text is kept.
    kept = ContentForm(data | {"generate_text": "", "text": "Mine"}, **receipt)
    assert kept.is_valid() and kept.cleaned_data["prepared"].text == "Mine"


def test_editors_open_with_generation_matching_the_saved_text():
    """Hand-written plain text opens unchecked, so no save discards it."""
    from parishkit.stewardship.accounts.content_forms import text_is_generated

    assert text_is_generated(None)
    assert text_is_generated({"html": "<p>Hi</p>", "text": "Hi"})
    assert not text_is_generated({"html": "<p>Hi</p>", "text": "Hello"})


@pytest.mark.parametrize("slot", ["initial", "reminder"])
def test_generated_family_text_keeps_the_link_target(slot):
    """Generated plain text writes the link as "label: URL", keeping the link."""
    form = ContentForm(
        fields(
            subject="Invitation",
            html='<p>{{ family_code }}</p><a href="{{ family_url }}">Respond</a>',
            text="",
            generate_text="on",
        ),
        kind="email",
        slot=slot,
    )
    assert form.is_valid(), form.errors
    assert "Respond: {{ family_url }}" in form.cleaned_data["prepared"].text


def test_family_editor_accepts_explicit_text_with_anchor_link():
    """An author can repair extracted plaintext without changing safe linked HTML."""
    form = ContentForm(
        fields(
            subject="Invitation",
            generate_text="",
            html='<p>{{ family_code }}</p><a href="{{ family_url }}">Respond</a>',
            text="{{ family_code }} {{ family_url }}",
        ),
        kind="email",
        slot="initial",
    )
    assert form.is_valid(), form.errors


@pytest.mark.parametrize("private", ["family_code", "family_url"])
def test_receipt_editor_rejects_credentials(private):
    """The receipt email is credential-free."""
    form = ContentForm(
        fields(subject="Received", html="<p>{{ " + private + " }}</p>"),
        kind="email",
        slot="confirmation",
    )
    assert not form.is_valid()


def test_explicit_clear_and_safe_samples():
    """Clearing is explicit; samples never contain real Family identifiers."""
    form = ContentForm(fields(clear="on"), kind="page")
    assert (
        form.is_valid() and form.values(campaign_id="example", slot="welcome") is None
    )

    value = content(
        "example",
        kind="email",
        slot="initial",
        html="<p>{{ family_code }} {{ family_url }} {{ parish_name }}</p>",
    )["values"]
    rendered = sample_render(
        value,
        parish={"name": "<script>unsafe()</script>"},
        campaign=campaign()["values"],
    )
    assert "ABCDEFGH" in rendered["html"]
    assert "https://stewardship.example.invalid/access/" in rendered["html"]
    assert "<script>" not in rendered["html"] and "&lt;script&gt;" in rendered["html"]
    assert sample_render(None, parish={}, campaign={}) is None
    value["text"] = "{{ financial_period }}"
    assert (
        "January 1, 2055"
        in sample_render(
            value,
            parish={"name": "Example"},
            campaign=campaign(modules=["financial"], financial=financial())["values"],
        )["text"]
    )


@pytest.mark.parametrize("configured", [False, True])
def test_receipt_preview_includes_fixed_facts_and_optional_block(configured):
    """Removing a receipt template previews the built-in confirmation, not silence."""
    from parishkit.stewardship.web.content import SafeContent

    value = (
        content("example", kind="email", slot="confirmation")["values"]
        if configured
        else None
    )
    rendered = sample_render(
        value,
        parish={"name": "Example Parish"},
        campaign=campaign()["values"],
        confirmation=True,
        receipt_block=SafeContent("<p>Optional follow-up.</p>", "Optional follow-up."),
    )
    for body in (rendered["html"], rendered["text"]):
        assert "Family: Sample" in body and "Submitted:" in body
        assert "Questions:" not in body
        assert "Optional follow-up." in body
        assert "ABCDEFGH" not in body and "/access/" not in body


@pytest.mark.parametrize("sections", [{}, {"content": []}])
def test_receipt_preview_without_optional_content_section(sections):
    """A parish without authored blocks can still preview ordinary content edits."""
    from parishkit.stewardship.jobs.receipt_preview import confirmation_block
    from parishkit.stewardship.web.content import SafeContent

    assert confirmation_block({"sections": sections}, "example") == SafeContent("", "")


def test_revision_patch_only_updates_actual_consumers():
    """Separate reminders can retain different subjects and templates."""
    document = content_document()
    owner = document["sections"]["campaigns"][0]
    campaign_row = SimpleNamespace(
        pk=UUID(owner["id"]),
        active_configuration=SimpleNamespace(values=owner["values"]),
    )
    previous = content(owner["id"], kind="email", slot="reminder")
    first = schedule(owner["id"], kind="reminder", template_version=previous["id"])
    second = schedule(owner["id"], kind="reminder")
    document["sections"]["schedules"] = [first, second]
    value = previous["values"] | {"subject": "Changed"}
    patch, affected = revision_patch(document, campaign_row, previous, value)
    assert affected == [first]
    schedules = [row for row in patch if row["section"] == "schedules"]
    assert len(schedules) == 1 and schedules[0]["id"] == first["id"]
    assert schedules[0]["values"]["subject"] == "Changed"
    with pytest.raises(ValueError, match="can't be removed"):
        revision_patch(document, campaign_row, previous, None)
    assert revision_patch(document, campaign_row, previous, previous["values"]) == (
        [],
        [],
    )
    assert revision_patch(document, campaign_row, None, None) == ([], [])


def test_parish_and_civil_date_placeholders_use_campaign_values():
    """Dates remain campaign civil dates rather than browser-shifted UTC instants."""
    owner = campaign(modules=["financial"], financial=financial())["values"]
    value = content(
        "example",
        text=(
            "{{ parish_website }} {{ parish_phone }} {{ campaign_start }} "
            "{{ campaign_end }} {{ campaign_timezone }} {{ campaign_year }} "
            "{{ financial_start }} {{ financial_end }}"
        ),
    )["values"]
    rendered = sample_render(
        value,
        parish={
            "name": "Example",
            "website": "https://example.org/",
            "phone": "+12125550100",
        },
        campaign=owner,
    )
    assert rendered["text"] == (
        "https://example.org/ +1 (212) 555-0100 October 1, 2054 October 31, 2054 "
        "America/New_York 2055 January 1, 2055 December 31, 2055"
    )


def test_every_placeholder_has_a_realistic_fictional_sample(monkeypatch):
    """Samples read like real mail, but no sample link or code can be live."""
    from parishkit.stewardship.accounts.cryptography import ALPHABET, canonical_code
    from parishkit.stewardship.reports import responded
    from parishkit.stewardship.web.content import PLACEHOLDERS

    # The one value that is a real total (#3261).
    monkeypatch.setattr(responded, "responded_now", lambda owner=None: 212)
    value = {
        "subject": None,
        "html": "".join(f"<p>{name}={{{{ {name} }}}}</p>" for name in PLACEHOLDERS),
        "text": "x",
    }
    rendered = sample_render(
        value,
        parish={"name": "Example Parish"},
        campaign=campaign(modules=["financial"], financial=financial())["values"],
    )["html"]
    samples = dict(
        part.split("=", 1) for part in rendered[3:-4].split("</p><p>") if "=" in part
    )
    assert samples.keys() == PLACEHOLDERS
    assert all(value.strip() for value in samples.values()), samples
    # The sample heads and one more Member, so a preview shows the difference
    # between the name placeholders; the older name equals head_salutation.
    assert samples["head_salutation"] == "Alex and Sam Sample"
    assert samples["family_member_names"] == samples["head_salutation"]
    assert samples["all_family_member_names"] == "Alex, Sam and Jordan Sample"
    assert samples["family_name"] == "Sample"
    code = samples["family_code"]
    assert canonical_code(code) == code and set(code) <= set(ALPHABET)
    for name in ("family_url", "generic_family_url", "parish_website"):
        assert ".example.invalid/" in samples[name]
    assert samples["parish_email"].endswith(".invalid")
    assert samples["online_giving_url"] == samples["parish_website"]


MARKED_EMAIL = (
    "<p>Dear {{ head_salutation }},</p>"
    '<p><a href="{{ family_url }}"><strong>Open your Family form</strong></a></p>'
    "<p>Go to {{ generic_family_url }} and enter <strong>{{ family_code }}</strong>."
    ' Write to <a href="mailto:{{ parish_email }}">{{ parish_email }}</a> or call'
    " {{ parish_phone }}. {{ parish_name }}</p>"
)


def marked_sample(**parish):
    """A marked sample of an email using Family and parish placeholders."""
    value = content(
        "example",
        kind="email",
        slot="initial",
        subject="For {{ family_name }} from {{ parish_name }}",
        html=MARKED_EMAIL,
        text="Hello {{ family_name }} {{ family_code }} {{ family_url }}",
    )["values"]
    options = {"parish": {"name": "St. Example"} | parish, "campaign": campaign()}
    options["campaign"] = options["campaign"]["values"]
    return sample_render(value, **options, mark=True), sample_render(value, **options)


def test_sample_values_are_marked_in_text_only():
    """The page's sample marks each value filled in for each Family (#3227
    D19): <mark title> in text, never inside an attribute; a link whose
    address is a Family value has its text marked; a parish detail is
    marked only while it is a made-up sample. Without the marks it is
    exactly the unmarked sample, and the plain text is never marked."""
    import re

    marked, plain = marked_sample(phone="+12125550100")
    html = marked["html"]
    assert marked["marked"] is True
    assert '<mark title="Filled in with each Family&#x27;s own names">' in html
    assert ">Alex and Sam Sample</mark>" in html
    assert ">ABCDEFGH</mark>" in html
    # The Family link keeps its address; its text is marked inside it.
    assert re.search(
        r'<a href="https://stewardship\.example\.invalid/access/sample-household-'
        r'link" rel="noopener noreferrer"><mark title="Filled in with each '
        r'Family&#x27;s own link"><strong>Open your Family form</strong></mark></a>',
        html,
    )
    assert ">https://stewardship.example.invalid/</mark>" in html
    # The unset email is a sample, so marked; the set phone is not.
    assert ">office@parish.example.invalid</mark></a>" in html
    assert 'href="mailto:office@parish.example.invalid"' in html
    assert "<mark" not in html.split("call", 1)[1]
    # No private-use bracket survives anywhere, and no mark is in a tag.
    assert not re.search("[-]", html + marked["marked_subject"])
    assert not re.search(r"<[^>]*<mark", html)
    assert re.sub(r'<mark title="[^"]*">|</mark>', "", html) == plain["html"]
    assert marked["text"] == plain["text"] and "<mark" not in marked["text"]
    assert marked["subject"] == plain["subject"] == "For Sample from St. Example"
    assert marked["marked_subject"] == (
        'For <mark title="Filled in with each Family&#x27;s own name">Sample'
        "</mark> from St. Example"
    )
    # An unmarked sample (the one a test sends) has no marks at all.
    assert "marked" not in plain and "<mark" not in plain["html"]


def test_a_sample_without_family_values_is_not_marked():
    """A sample with nothing filled in for each Family has no marks, so the
    page draws no legend (content-sample.html)."""
    from django.template.loader import render_to_string

    value = content("example", kind="email", slot="initial", html="<p>Hi</p>")
    rendered = sample_render(
        value["values"],
        parish={"name": "St. Example"},
        campaign=campaign()["values"],
        mark=True,
    )
    assert rendered["marked"] is False and "<mark" not in rendered["html"]
    assert "content-sample-legend" not in render_to_string(
        "stewardship/content-sample.html", {"sample": rendered}
    )
    marked, _ = marked_sample()
    drawn = render_to_string("stewardship/content-sample.html", {"sample": marked})
    assert drawn.index("content-sample-legend") < drawn.index("<h3 ")
    assert "<mark>Highlighted</mark> text is filled in for each Family when" in drawn
    assert '<h3 class="content-sample-subject">For <mark title=' in drawn
    # A page that draws one legend for several samples leaves it out.
    assert "content-sample-legend" not in render_to_string(
        "stewardship/content-sample.html", {"sample": marked, "legend": False}
    )


def legend(sample):
    """The legend content-sample.html draws above ``sample``, or ""."""
    import re

    from django.template.loader import render_to_string

    drawn = render_to_string("stewardship/content-sample.html", {"sample": sample})
    found = re.search(r'<p class="help content-sample-legend">(.*?)</p>', drawn)
    return found[1] if found else ""


def test_the_legend_says_only_what_the_sample_marks(settings):
    """Each legend sentence matches a kind of mark the sample holds (#3227
    D19 review): Family values, the sign-in address (this site's own, or a
    made-up one while it is not set) and unset parish contact details, so
    no sentence is untrue for what is shown."""
    from parishkit.stewardship.accounts.content_forms import sample_render

    options = {"parish": {"name": "St. Example"}, "campaign": campaign()["values"]}

    def drawn(html, **parish):
        """The legend over a marked email whose body is ``html``."""
        value = content("x", kind="email", slot="initial", html=html)["values"]
        return legend(
            sample_render(
                value, **options | {"parish": options["parish"] | parish}, mark=True
            )
        )

    # Only an unset parish detail: no Family sentence.
    words = drawn("<p>{{ parish_phone }}</p>")
    assert "filled in for each Family" not in words and "sign-in" not in words
    assert "parish contact details are made-up samples until you set them" in words
    assert 'href="/admin/parish/settings/"' in words
    # A set parish detail is not marked, so no legend at all.
    assert drawn("<p>{{ parish_phone }}</p>", phone="+12125550100") == ""
    # The sign-in address: a made-up one until this site's address is set.
    assert "is a made-up sample" in drawn("<p>{{ generic_family_url }}</p>")
    settings.STEWARDSHIP_PUBLIC_ORIGIN = "https://stewardship.parish.example"
    words = drawn("<p>{{ generic_family_url }}</p>")
    assert "is your site's own, the same for every Family" in words
    assert "made-up" not in words and "for each Family when" not in words
    # A Family value: filled in for each Family, nothing about addresses.
    words = drawn("<p>{{ family_name }}</p>")
    assert "filled in for each Family when the email is sent" in words
    assert "sign-in" not in words and "parish" not in words


def test_a_confirmation_legend_names_no_code_or_link():
    """A confirmation has no Family code or link, so its legend never
    promises them (#3227 D19 review)."""
    from parishkit.stewardship.accounts.content_forms import sample_render

    rendered = sample_render(
        None,
        parish={"name": "St. Example", "phone": "+12125550100", "email": "a@b.org"}
        | {"website": "https://parish.example/"},
        campaign=campaign()["values"],
        confirmation=True,
        mark=True,
    )
    words = legend(rendered)
    assert rendered["marks"] <= {"family"}
    assert "code" not in words and "link" not in words


@pytest.mark.parametrize("where", ["body", "subject", "parish name"])
# The first and last opener in use, one past them, the last private-use
# character the old pattern read as an opener, and the closer alone.
@pytest.mark.parametrize("character", ["", "", "", "", ""])
def test_a_private_use_character_in_the_content_draws_it_unmarked(where, character):
    """A template or configured value holding the marks' private-use
    characters (nh3 keeps them) never fails the page: the sample is drawn
    unmarked, exactly as before marks (#3227 review A, P2-1: an opener out
    of range, then the closer, raised IndexError)."""
    from parishkit.stewardship.accounts.content_forms import sample_render

    odd = f"{character}x"
    value = content(
        "x",
        kind="email",
        slot="initial",
        subject=(odd if where == "subject" else "Hi")
        + " {{ family_name }} {{ parish_name }}",
        html=f"<p>{odd if where == 'body' else ''} {{{{ family_name }}}}</p>"
        "<p>{{ parish_name }}</p>",
    )["values"]
    options = {
        "parish": {"name": odd if where == "parish name" else "St. X"},
        "campaign": campaign()["values"],
    }
    plain = sample_render(value, **options)
    marked = sample_render(value, **options, mark=True)
    assert odd in plain["html"] + plain["subject"]
    assert marked["html"] == plain["html"]
    assert marked["marked"] is False and marked["marked_subject"] is None


def test_a_private_use_character_no_mark_uses_is_plain_text():
    """A private-use character outside the openers in use is only text:
    the sample is still marked, and the character kept (#3227 review A)."""
    from parishkit.stewardship.accounts.content_forms import sample_render

    value = content(
        "x", kind="email", slot="initial", html="<p> {{ family_name }}</p>"
    )["values"]
    marked = sample_render(
        value, parish={"name": "St. X"}, campaign=campaign()["values"], mark=True
    )
    assert marked["marked"] is True
    assert marked["html"].startswith('<p> <mark title="')


def test_only_a_links_address_marks_its_text():
    """A Family value in another attribute (a title) does not mark the
    link's text; values inside a fixed link keep their own marks (#3227
    review A, P3-1)."""
    from parishkit.stewardship.accounts.content_forms import sample_render

    value = content(
        "x",
        kind="email",
        slot="initial",
        html='<p><a href="https://x.example/" title="{{ family_name }}">z '
        "{{ family_code }}</a></p>",
    )["values"]
    html = sample_render(
        value,
        parish={"name": "St. X"},
        campaign=campaign()["values"],
        mark=True,
    )["html"]
    assert '">z <mark title="Filled in with each Family&#x27;s own code">' in html
    assert "own name" not in html


def test_a_bracketed_render_that_changes_the_sample_is_drawn_unmarked(monkeypatch):
    """Marking may never change what the sample says or links to: if the
    marked copy, without its marks, differs from the unmarked one, the page
    draws the unmarked sample, with no legend."""
    from parishkit.stewardship.accounts import content_forms

    monkeypatch.setattr(content_forms, "_apply_marks", lambda html: html + "x")
    marked, plain = marked_sample()
    assert marked["html"] == plain["html"] and marked["marked"] is False
    assert marked["marked_subject"] is None


def test_the_sample_sign_in_address_is_this_sites(settings):
    """``{{ generic_family_url }}`` is this site's sign-in address when the
    public origin is set, as real mail fills it, else the .invalid sample
    (#3227 D20); the Family link and code stay samples."""
    value = content(
        "example",
        kind="email",
        slot="initial",
        html="<p>{{ generic_family_url }} {{ family_url }} {{ family_code }}</p>",
    )["values"]
    options = {"parish": {"name": "St. Example"}, "campaign": campaign()["values"]}
    assert (
        "https://stewardship.example.invalid/ "
        in sample_render(value, **options)["html"]
    )
    settings.STEWARDSHIP_PUBLIC_ORIGIN = "https://stewardship.parish.example"
    html = sample_render(value, **options)["html"]
    assert html.startswith("<p>https://stewardship.parish.example/ ")
    assert "https://stewardship.example.invalid/access/sample-household-link" in html
    marked = sample_render(value, **options, mark=True)["html"]
    assert ">https://stewardship.parish.example/</mark>" in marked


@pytest.mark.parametrize("slot", ["welcome", "financial", "thank_you", None])
def test_page_slots_never_sent_as_email_always_generate_plain_text(slot):
    """Web-only page slots offer no plain-text controls and ignore posted text."""
    form = ContentForm(
        fields(html="<p>Hello</p>", generate_text="", text="Ignored"),
        kind="page",
        slot=slot,
    )
    assert "text" not in form.fields and "generate_text" not in form.fields
    assert form.is_valid(), form.errors
    assert form.values(campaign_id="example", slot=slot or "welcome")["text"] == "Hello"


@pytest.mark.parametrize("slot", sorted(EMAIL_SLOTS))
def test_delivered_plain_text_keeps_its_controls(slot):
    """Every email keeps the plain-text editor."""
    form = ContentForm(kind="email", slot=slot)
    assert "text" in form.fields and "generate_text" in form.fields


def test_editor_template_hides_plain_text_for_web_only_pages():
    """The shared editor fields render the plain-text panel only when delivered."""
    from django.template.loader import render_to_string

    def render(**kwargs):
        return render_to_string(
            "stewardship/content-fields.html", {"form": ContentForm(**kwargs)}
        )

    assert "data-plain-text" not in render(kind="page", slot="welcome")
    assert "data-plain-text" in render(kind="email", slot="confirmation")


@pytest.mark.parametrize(
    ("kind", "changes", "field"),
    [
        ("page", {"html": "<p>{{ unknown_name }}</p>"}, "html"),
        ("email", {"subject": "Hello {{ unknown_name }}"}, "subject"),
        ("email", {"html": "<p>{{ unknown_name }}</p>"}, "html"),
        (
            "email",
            {"generate_text": "", "text": "Hello {{ unknown_name }}"},
            "text",
        ),
    ],
)
def test_placeholder_problems_are_shown_at_their_field(kind, changes, field):
    """An unknown placeholder is a field error, never one above the form (#563)."""
    payload = fields(**({"subject": "Hello"} | changes))
    form = ContentForm(payload, kind=kind, slot="welcome" if kind == "page" else None)
    assert not form.is_valid()
    assert list(form.errors) == [field]
    assert "{{ unknown_name }}" in str(form.errors[field])


def test_an_html_source_error_is_shown_at_the_visual_editor_too():
    """The HTML source is folded away while the visual editor is in use, so
    its error is shown, linked and marked at the editor as well (#563)."""
    from django.template.loader import render_to_string

    form = ContentForm(
        fields(html="<p>{{ unknown_name }}</p>"), kind="page", slot="welcome"
    )
    assert not form.is_valid()
    page = render_to_string("stewardship/content-fields.html", {"form": form})
    editor = page[page.index('class="panel content-editor') :]
    editor = editor[: editor.index(">")]
    assert 'aria-describedby="visual-content-error content-editor-status"' in editor
    assert 'aria-invalid="true"' in editor
    error = page[page.index('id="visual-content-error"') :]
    assert "{{ unknown_name }}" in error[: error.index("</ul>")]
    valid = ContentForm(fields(), kind="page", slot="welcome")
    assert valid.is_valid()
    shown = render_to_string("stewardship/content-fields.html", {"form": valid})
    assert "visual-content-error" not in shown


def test_a_removal_posts_nothing_but_itself():
    """Delete this email has a form of its own (#3268): it needs no subject,
    while an edit still does, and the fields form never draws the control."""
    removal = ContentForm({"base_digest": "a" * 64, "clear": "on"}, kind="email")
    assert removal.is_valid(), removal.errors
    assert removal.values(campaign_id=UUID(int=1), slot="initial") is None
    edit = ContentForm(fields(), kind="email")
    assert not edit.is_valid() and list(edit.errors) == ["subject"]
    from django.template.loader import render_to_string

    drawn = render_to_string("stewardship/content-fields.html", {"form": edit})
    assert 'name="clear"' not in drawn


def email_values(html, text):
    """An email's saved values, as far as its plain text goes."""
    return {"kind": "email", "html": html, "text": text}


@pytest.mark.parametrize(
    ("html", "text", "left"),
    [
        ("<p>Come on Sunday</p>", "By hand\n\nCome", True),
        ("<p>Come on Sunday</p>", "By hand\r\n\r\nCome", True),
        ("<p>Come on Sunday</p>", "By hand\n\nCome on Sunday", False),
        ("<p>Come on Sunday</p>", "Come on Sunday", False),
        ("<p><strong>Come</strong></p>", "By hand\n\nCome", False),
        ("<p>Come</p>", "By hand\n\nCome", False),
    ],
    ids=["left", "crlf", "changed too", "made again", "only bold", "only subject"],
)
def test_a_hand_written_plain_text_left_behind_is_noticed(html, text, left):
    """Only when the email's words changed and its own plain text did not
    (#4400)."""
    before = email_values("<p>Come</p>", "By hand\n\nCome")
    assert plain_text_left(before, email_values(html, text)) is left


def test_only_a_changed_email_with_its_own_plain_text_is_said():
    """Not a plain text made from the email text, a new or removed email, or a
    page. One made before and no longer made is by hand from then on."""
    before, after = email_values("<p>A</p>", "A"), email_values("<p>B</p>", "B")
    assert not plain_text_left(before, after)
    assert plain_text_left(before, after | {"text": "A"})
    assert not plain_text_left(None, after | {"text": "A"})
    assert not plain_text_left(before, None)
    assert not plain_text_left(before, after | {"text": "A", "kind": "page"})


def test_a_report_emails_introduction_is_compared_the_same_way():
    """Only one whose plain text somebody wrote (#4406): not a new report, a new
    or blank one, or one made from the text."""

    def report(html, text):
        """A report's saved values, as far as its Introduction goes."""
        return {"kind": "report", "intro_html": html, "intro_text": text}

    before, after = report("<p>A</p>", "By hand"), report("<p>B</p>", "By hand")
    assert introduction_left(before, after)
    assert introduction_left(before, report("", "By hand"))
    assert not introduction_left(before, before)
    assert not introduction_left(before, report("<p>B</p>", "By hand too"))
    assert not introduction_left(before, report("<p>B</p>", "B"))
    assert not introduction_left(before, report("", ""))
    assert not introduction_left(report("", ""), report("<p>B</p>", ""))
    assert not introduction_left(None, after)
