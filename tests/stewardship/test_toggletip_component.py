"""The toggletip template component: the shared toggletip's markup (#2728).

Its behaviour is the shared parishkit/toggletip.js (UI-R-005), checked in the
browser by tests/shared_ui/toggletip.py; these check that what Stewardship
draws keeps that script's markup contract, escaped.
"""

from django.template.loader import render_to_string
from shared_ui.toggletip import contract_problems

from parishkit.stewardship.web.buttons import OWN_LOOKS


def render(**context):
    """Render the component with the given include variables."""
    return render_to_string("stewardship/components/toggletip.html", context)


def test_toggletip_renders_the_shared_markup():
    """The button controls a hidden note and is described by its label."""
    html = render(tip_id="sender-tip", tip_label_id="sender-label", tip_text="Shown.")
    assert '<button type="button" class="tip-toggle" data-tip-toggle' in html
    assert 'aria-expanded="false" aria-controls="sender-tip"' in html
    # A generic name, so the button never matches its field's label text.
    assert 'aria-label="More information"' in html
    assert 'aria-describedby="sender-label"' in html
    assert '<span class="tip-note" id="sender-tip" hidden>Shown.</span>' in html
    # The family's info icon, as on the Family form (#2804), never a letter.
    assert (
        '><svg class="icon" aria-hidden="true">'
        '<use href="/static/parishkit/icons.svg#i-info"/></svg></button>' in html
    )
    # The usage comment never reaches the page.
    assert "label-row" not in html
    labelled = f'<label id="sender-label" for="sender">Sender</label>{html}'
    assert contract_problems(labelled) == []


def test_toggletip_escapes_its_text_and_omits_a_missing_label():
    """Help text is data, never markup; no label id means no description."""
    html = render(tip_id="t", tip_text="<script>x</script>")
    assert "<script>" not in html
    assert "&lt;script&gt;x&lt;/script&gt;" in html
    assert "aria-describedby" not in html
    assert contract_problems(html) == []


def test_the_zone_note_form_keeps_the_contract():
    """The zone note as a tip (#1562) is the same markup inside a hidden span."""
    html = render(tip_id="zone-tip", tip_text="Zone:", tip_zone_note=True)
    assert contract_problems(html) == []


def test_an_edited_chips_tip_is_described_by_the_chips_word():
    """The Edited chip's tip (#2267) sits beside the chip, not a label, so
    the chip's spoken word describes its button: the label, never the note
    (UI-R-005, #2728)."""
    html = render_to_string(
        "stewardship/components/edited-chip.html",
        {"spoken": "Edited on Pledges", "tip": "The answer.", "tip_id": "e-1"},
    )
    assert (
        '<span class="visually-hidden" id="e-1-label">Edited on Pledges</span>' in html
    )
    assert html.count("aria-describedby") == 1
    assert 'aria-controls="e-1" aria-label="More information"' in html
    assert 'aria-describedby="e-1-label"' in html
    assert contract_problems(html) == []
    # Without a tip, nothing needs the id.
    plain = render_to_string("stewardship/components/edited-chip.html")
    assert " id=" not in plain


def test_a_review_tables_show_all_keeps_the_contract():
    """Show all (#2124) is the shared toggletip drawn as a link: its own look,
    so the {% button %} tag adds no family button class to it."""
    html = render_to_string(
        "stewardship/components/clamped-value.html",
        {"value": "A long value", "long": True, "tip_id": "v-tip"},
    )
    assert 'class="link-button tip-toggle cell-more-button" data-tip-toggle' in html
    assert '<span class="tip-note cell-more-bubble" id="v-tip" hidden>' in html
    assert contract_problems(html) == []
    assert "tip-toggle" in OWN_LOOKS
