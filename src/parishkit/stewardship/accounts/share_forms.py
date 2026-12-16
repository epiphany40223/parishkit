"""Bounded ordered share-option forms with campaign-owned immutable identities.

The page draws them as a table editor (#2995, ``share-fields.html`` and
``share-options-v1.js``); the fields it posts are a Django formset's.
"""

from uuid import uuid4

from django import forms
from django.forms import formset_factory
from django.forms.boundfield import BoundField
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.configuration import (
    SHORT_LABEL_LIMIT,
    short_label_key,
    validate_short_label,
)
from parishkit.stewardship.schema_primitives import text
from parishkit.stewardship.web.admin_forms import AdminForm, AdminFormSet
from parishkit.stewardship.web.content import SHARE_PLACEHOLDERS, validate_share_label
from parishkit.stewardship.web.field_rules import (
    SPACE,
    FieldRule,
    RuleField,
    char_class,
    placeholder_text_pattern,
    spans_of,
)

# A row's editable fields, which grey with its Delete box.
ROW_FIELDS = ("label", "short_label", "free_text", "ORDER")
# The fields a live campaign's structure lock keeps fixed: all but the short
# label (#1569).
STRUCTURE_FIELDS = ("label", "free_text", "ORDER", "DELETE")
# Why, on a locked campaign, the page's notice (which describes each locked
# field) and a refused change both say the same (#1569). "Locked" rather
# than "live": the mode is on for any current campaign whose settings cannot
# be edited, including a draft outside Testing mode.
SHORT_LABELS_ONLY = _("This campaign is locked, so only the short labels can change.")
# The ids of that notice and of the words under each column's heading, which
# describe the column's fields (share-fields.html).
LOCKED_NOTE = "share-locked-note"
COLUMN_NOTES = {
    "label": "share-full-note",
    "short_label": "share-short-note",
    "free_text": "share-details-note",
}
# The most options a list holds, and the longest full label.
OPTION_LIMIT = 100
LABEL_LIMIT = 1024

# The default options' (label, short label) pairs: the short label is what
# Admin tables and charts show (#1569); Families see the label.
DEFAULT_OPTIONS = (
    (
        "{{ pronoun }} will have my bank send a check (or this is already set up)",
        "Bank check",
    ),
    (
        "{{ pronoun }} will use {{ parish_name }}'s online giving. The parish may "
        "update my withdrawal or credit card charge for the stewardship period "
        "if needed.",
        "Online",
    ),
    (
        "{{ pronoun }} will start to use {{ parish_name }}'s electronic giving.",
        "New e-giving",
    ),
    ("A stock gift to {{ parish_name }}", "Stock gift"),
    ("An IRA distribution directly sent to {{ parish_name }}", "IRA"),
    ("Offertory envelopes (the parish will have these sent to you)", "Envelopes"),
    ("Other", "Other"),
)


# A label's characters and placeholders, checked by the browser and the
# server alike (#1577): what text() and validate_share_label admit, with no
# control character (C0, DEL or C1) anywhere, and the spaces around it that
# the field strips first (a tab among them).
_CONTROLS = "".join(map(chr, [*range(0x20), *range(0x7F, 0xA0)]))
SHARE_LABEL = FieldRule(
    name="share_label",
    pattern=(
        rf"[{SPACE}]*{placeholder_text_pattern(SHARE_PLACEHOLDERS, _CONTROLS)}"
        rf"[{SPACE}]*"
    ),
    # "The list above" is the page's Words that fill themselves in.
    message=_("Use plain text and the words from the list above, each in {{ }}."),
    code="invalid_label",
    empty=_("Enter a full label, or delete this option."),
    unknown=_("{{ %(word)s }} is not in the list of words above."),
    known=SHARE_PLACEHOLDERS,
)

# A short label's characters (#1569), checked by the browser and the server
# alike: what validate_short_label admits, plain visible text with no brace
# and no control character, and the spaces around it that the field strips
# first. Its length is the field's maxlength.
SHORT_LABEL_RULE = FieldRule(
    name="share_short_label",
    pattern=(
        rf"[{SPACE}]*{char_class(spans_of('{}' + _CONTROLS), negated=True)}*"
        rf"[{SPACE}]*"
    ),
    message=_("Use plain text without placeholders or braces."),
    code="invalid_short_label",
)
# Said at every option whose short label another kept option also has: by
# the server on Save, and by the page as the Admin types (ui-v1.js
# data-distinct, which compares the values as short_label_key does).
DUPLICATE_SHORT_LABEL = _("Another option already has this short label.")


def default_share_options():
    """Create fresh option IDs, not shared identities between successive campaigns."""
    return [
        {
            "id": str(uuid4()),
            "label": label,
            "free_text": label == "Other",
            "short_label": short,
        }
        for label, short in DEFAULT_OPTIONS
    ]


def too_long(limit):
    """What a label of more than ``limit`` characters says, here and, as the
    Admin types, on the page (ui-v1.js data-limit-message)."""
    return format_lazy(_("Use at most {limit} characters."), limit=limit)


class DescribedField(BoundField):
    """A bound field that the words its form field names (``notes``, element
    ids) describe, besides its own help and errors."""

    @property
    def aria_describedby(self):
        """Django's descriptions after the named ones."""
        named = getattr(self.field, "notes", ())
        return " ".join(filter(None, [*named, super().aria_describedby])) or None


class ShareOptionForm(AdminForm):
    """Identity is retained only from this campaign; order/deletion are explicit.

    ``saved``, ``removed`` and ``number`` (its row in the saved order, from
    1) are set by the formset, for the template.
    """

    saved = False
    removed = False
    number = 1

    # A saved option's identity: the change gate counts it (ui-v1.js formState).
    id = forms.UUIDField(
        required=False, widget=forms.HiddenInput(attrs={"data-change-setting": True})
    )
    # One line of text in a box that wraps and grows (share-options-v1.js).
    label = RuleField(
        SHARE_LABEL,
        label=_("Full label"),
        max_length=LABEL_LIMIT,
        error_messages={
            "required": SHARE_LABEL.empty,
            "max_length": too_long(LABEL_LIMIT),
        },
        widget=forms.Textarea(
            attrs={
                "class": "textarea",
                "rows": "1",
                "data-limit-message": too_long(LABEL_LIMIT),
            }
        ),
    )
    # Optional (#1569); blank means Admin screens show the full label.
    short_label = RuleField(
        SHORT_LABEL_RULE,
        label=_("Short label"),
        max_length=SHORT_LABEL_LIMIT,
        required=False,
        error_messages={"max_length": too_long(SHORT_LABEL_LIMIT)},
        # Every row's short label is one group: no two kept options share
        # one, checked as the Admin types (UX conventions "Field errors and
        # live checks"); the server's check below stays the authority.
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "data-distinct": "short-label",
                "data-distinct-message": DUPLICATE_SHORT_LABEL,
                "data-limit-message": too_long(SHORT_LABEL_LIMIT),
            }
        ),
    )
    free_text = forms.BooleanField(label=_("Asks for details"), required=False)

    def __init__(self, *args, **kwargs):
        """Describe each field by its column, and reserve its error line."""
        super().__init__(*args, **kwargs)
        for name, note in COLUMN_NOTES.items():
            self.fields[name].bound_field_class = DescribedField
            self.fields[name].notes = (note,)
        # Each reserved line (share-error.html) keeps the height of the
        # tallest message the page says there, so one wrapping on a narrow
        # screen moves nothing below it.
        self.fields["label"].error_sizes = (
            SHARE_LABEL.message,
            SHARE_LABEL.unknown % {"word": "financial_period"},
        )
        self.fields["short_label"].error_sizes = (
            SHORT_LABEL_RULE.message,
            DUPLICATE_SHORT_LABEL,
        )

    @property
    def spare(self):
        """Whether this is a new option with nothing in it yet: the page
        keeps its row hidden until Add an option shows it."""
        return not self.saved and not (self.is_bound and self.has_changed())

    @property
    def option_name(self):
        """What the row's Position and Delete call the option: its short
        label, or the start of its full one (share-options-v1.js's name)."""
        short = str(self["short_label"].value() or "").strip()
        full = str(self["label"].value() or "").strip()
        return short or full[:30].strip() or _("new option")

    def clean_label(self):
        """Share labels admit only non-private Parish/pronoun substitutions.

        The field's rule (SHARE_LABEL) has refused what these refuse, in
        the same words; they stay the authority.
        """
        value = self.cleaned_data["label"]
        try:
            text(value, LABEL_LIMIT)
            validate_share_label(value)
        except ValueError:
            raise forms.ValidationError(
                SHARE_LABEL.refusal(value), code=SHARE_LABEL.code
            ) from None
        return value

    def clean_short_label(self):
        """A short label is plain visible text: no placeholders (#1569).

        The field's rule (SHORT_LABEL_RULE) has refused what this refuses,
        in the same words; it stays the authority.
        """
        value = self.cleaned_data["short_label"]
        try:
            if value:
                validate_short_label(value)
        except ValueError:
            raise forms.ValidationError(
                SHORT_LABEL_RULE.message, code=SHORT_LABEL_RULE.code
            ) from None
        return value


class ShareOptionsBase(AdminFormSet):
    """The management form bounds work, but never controls authoritative identities."""

    def __init__(self, *args, previous=(), short_only=False, **kwargs):
        """Saved IDs are known server-side; requests cannot import foreign options.

        ``short_only`` is a locked campaign's form (#1569): every saved row
        keeps its label, details choice, position and Delete box, which are
        disabled and described by the page's notice, which says why (Django
        then uses the saved values, whatever is posted), and there is no
        blank row, so only the short labels can change.
        """
        self.previous = list(previous)
        self.short_only = short_only
        if short_only:
            self.extra = 0
        super().__init__(*args, initial=self.previous, **kwargs)

    def add_fields(self, form, index):
        """Give a row its Position menu and its Delete box.

        The Delete box is hidden: the row's Delete and Undo button ticks it
        (``share-options-v1.js``). A row marked for deletion keeps only its
        identity and that box: its other fields no longer apply, so the page
        script disables them (``data-enabled-when``, greyed and not sent)
        rather than hiding them, which would move the rows below (#563). A
        redrawn form (a refusal) shows a deleted row's saved values,
        disabled, since its own were not sent; Undo gives them back.
        """
        super().add_fields(form, index)
        form.number = index + 1
        form.saved = index < len(self.previous)
        self._add_position(form)
        delete = form.add_prefix("DELETE")
        form.fields["DELETE"].widget.attrs.update(
            {
                "hidden": True,
                "aria-label": _("Delete option %(number)s") % {"number": form.number},
            }
        )
        if self.short_only:
            for name in STRUCTURE_FIELDS:
                field = form.fields[name]
                field.disabled = True
                field.bound_field_class = DescribedField
                field.notes = (LOCKED_NOTE, *getattr(field, "notes", ()))
            return
        for name in ROW_FIELDS:
            form.fields[name].widget.attrs["data-enabled-when"] = f"{delete}!=on"
        if form.is_bound and form.fields["DELETE"].widget.value_from_datadict(
            form.data, form.files, delete
        ):
            form.removed = True
            for name in ROW_FIELDS:
                form.fields[name].disabled = True

    def _add_position(self, form):
        """Draw the row's order as a menu of the positions it can take.

        The page renumbers the menus as rows move, come and go
        (``share-options-v1.js``); these choices are what the page starts
        from, and what the admin CLI offers, so they count the new row too.
        A new row starts with no position, so a blank one is never sent with
        an order number, which Django would take for an option without a
        label. The server still reads any whole number.
        """
        choices = [(str(n), str(n)) for n in range(1, self.total_form_count() + 1)]
        if not form.saved:
            choices.insert(0, ("", str(form.number)))
        field = form.fields["ORDER"]
        field.label = _("Position")
        field.widget = forms.Select(choices=choices, attrs={"class": "select"})
        if form.saved:
            # The change gate compares the menu with this, since the page
            # rewrites its choices (ui-v1.js controlValue).
            field.widget.attrs["data-saved-value"] = str(form.number)
        posted = form.is_bound and field.widget.value_from_datadict(
            form.data, form.files, form.add_prefix("ORDER")
        )
        if posted and posted not in dict(choices):
            field.widget.choices.append((posted, posted))

    def clean(self):
        """Reject replayed IDs, foreign IDs and forged initial-management counts."""
        if any(self.errors):
            return
        management = self.management_form.cleaned_data
        if management.get("INITIAL_FORMS") != len(self.previous) or (
            # A live campaign's form has no blank row to add an option in.
            self.short_only and management.get("TOTAL_FORMS") != len(self.previous)
        ):
            raise forms.ValidationError(
                _("Reload the share options before saving."), code="reload"
            )
        allowed = {row["id"] for row in self.previous}
        seen = set()
        for form in self.forms:
            identifier = form.cleaned_data.get("id")
            if identifier is None:
                continue
            identifier = str(identifier)
            if identifier not in allowed or identifier in seen:
                raise forms.ValidationError(
                    _("Share option identities have changed. Reload before saving."),
                    code="identity_changed",
                )
            seen.add(identifier)
        # Deleted rows retain original identities: omitting a saved row is not
        # an explicit deletion or a way to manufacture replacement identities.
        if seen != allowed:
            raise forms.ValidationError(
                _("Every saved option must be retained or explicitly deleted."),
                code="missing_rows",
            )
        self._unique_short_labels()

    def _unique_short_labels(self):
        """Refuse a short label another kept option already uses (#1569).

        Compared ignoring case and surrounding spaces (``short_label_key``),
        as a reader would. Every option sharing the label is marked, as the
        page's live check marks them, so the one just typed in is marked
        whichever row it is. Deleted rows do not count, since their labels go
        with them (the page disables their fields).
        """
        kept = [form for form in self.forms if not self._should_delete_form(form)]
        keys = [
            short_label_key(form.cleaned_data.get("short_label") or "") for form in kept
        ]
        for form, key in zip(kept, keys, strict=True):
            if key and keys.count(key) > 1:
                form.add_error(
                    "short_label",
                    forms.ValidationError(
                        DUPLICATE_SHORT_LABEL, code="duplicate_short_label"
                    ),
                )

    def values(self):
        """Django orders surviving rows; unchanged saved IDs remain stable."""
        if not self.is_valid():
            raise ValueError("Valid share options are required.")
        # The short label is stored only when set (#1569), so an option
        # without one keeps the shape every earlier configuration has.
        return [
            {
                "id": str(form.cleaned_data.get("id") or uuid4()),
                "label": form.cleaned_data["label"],
                "free_text": form.cleaned_data["free_text"],
            }
            | (
                {"short_label": form.cleaned_data["short_label"]}
                if form.cleaned_data["short_label"]
                else {}
            )
            for form in self.ordered_forms
        ]


ShareOptions = formset_factory(
    ShareOptionForm,
    formset=ShareOptionsBase,
    extra=1,
    can_order=True,
    can_delete=True,
    max_num=OPTION_LIMIT,
    validate_max=True,
    absolute_max=OPTION_LIMIT + 1,
)


def share_action(parameters):
    """Admit only bounded formset fields; duplicate scalars are never last-wins."""
    from .admin_editing import form_action

    fields = {
        "base_digest",
        "options-TOTAL_FORMS",
        "options-INITIAL_FORMS",
        "options-MIN_NUM_FORMS",
        "options-MAX_NUM_FORMS",
    }
    total = parameters.get("options-TOTAL_FORMS", "")
    # A direct save (#1404 PR 4) posts the same rows as a Review.
    rows = parameters.get("action") in {"preview", "save"}
    if rows and (
        not total.isascii()
        or not total.isdecimal()
        or len(total) > 3
        or str(int(total)) != total
        or int(total) > 101
    ):
        raise ValueError("Invalid share option count.")
    fields.update(
        f"options-{index}-{name}"
        for index in range(int(total) if rows else 0)
        for name in ("id", *ROW_FIELDS, "DELETE")
    )
    return form_action(parameters, preview_fields=fields, direct=True)
