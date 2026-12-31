"""Named page/email revision editing with sample-only inert rendering."""

import re
from dataclasses import dataclass
from datetime import date
from html import escape
from uuid import UUID, uuid4

from django import forms
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.family_pages import (
    has_seen_text,
    own_pages,
    parts,
)
from parishkit.stewardship.web.admin_forms import AdminForm
from parishkit.stewardship.web.content import (
    FAMILY_CREDENTIAL_PLACEHOLDERS,
    FAMILY_SEND_EMAILS,
    FAMILY_SEND_PLACEHOLDERS,
    MAX_TEXT_BYTES,
    PLACEHOLDERS,
    SEND_ONLY_MESSAGE,
    family_email_problems,
    generated_text_matches,
    names_placeholder,
    prepare_content,
    removed_markup,
    render_template,
    validate_admin_digest_content,
    validate_receipt_content,
    validate_template,
    without_parts,
)
from parishkit.stewardship.web.field_rules import (
    FieldRule,
    RuleField,
    placeholder_text_pattern,
)
from parishkit.stewardship.web.presentation import campaign_year, number, parish_date
from parishkit.stewardship.web.presentation import phone as format_phone
from parishkit.stewardship.web.refusals import UserFacingError

from .content_defaults import default_data, drawn_values, retired_data
from .content_editor import editor_tools
from .content_refusals import part_problems, placeholder_problems, size_problem
from .form_parts import sample_with_parts

PAGE_LABELS = {
    "welcome": _("Family welcome"),
    "login_help": _("Family sign-in help"),
    "pre_start": _("Before the campaign"),
    "post_end": _("After the campaign"),
    "census": _("Family census introduction"),
    "member_census": _("Member census introduction"),
    "ministry": _("Ministry introduction"),
    "financial": _("Financial stewardship introduction"),
    "closing": _("Closing page"),
    "additional": _("Additional information prompt"),
    "review": _("Review and attestation introduction"),
    "thank_you": _("Thank You page"),
    "access_denied": _("Access-denied contact help"),
    # Retired (#260, see receipt_note): labels history only, never editable.
    "submission_confirmation": _("Confirmation email: closing note (retired)"),
}
# What an editor says above a page's text.
PAGE_NOTES = {
    # The page draws its heading itself (#3092), so a text that repeats it, as
    # the earlier default did, says it twice. It says nothing of the
    # confirmation email (#4165): only this text can.
    "thank_you": _(
        'The page already shows its "Thank you!" heading, so don\'t repeat it '
        "here. If you want to mention the confirmation email, do it in this text; "
        "some Families have no email address and get none."
    ),
}
EMAIL_LABELS = {
    "initial": _("Initial invitation"),
    "reminder": _("Reminder"),
    "confirmation": _("Confirmation email"),
    # The retired Daily and Weekly digest emails (#1786), whose saved
    # templates and history keep these names.
    "daily_digest": _("Daily report"),
    "weekly_digest": _("Weekly report"),
}
# The emails Pages and emails offers: report emails replaced the two digests
# (#1786), whose saved templates stay only for the saved copies that name them.
OFFERED_EMAIL_LABELS = {
    slot: label
    for slot, label in EMAIL_LABELS.items()
    if slot not in {"daily_digest", "weekly_digest"}
}
# Retired email slots (#913) label applied history only and are never offered
# for editing: operational alerts use fixed text (jobs/operational_content),
# so a "critical_alert" template was never sent.
HISTORY_EMAIL_LABELS = EMAIL_LABELS | {
    "critical_alert": _("Critical alert (retired)"),
}
LEGACY_PAGE_REFERENCES = frozenset(
    {
        "welcome",
        "census",
        "ministry",
        "financial",
        "closing",
        "additional",
        "review",
        "thank_you",
    }
)


def page_slots(campaign):
    """Expose enabled module introductions; retained disabled text stays inert.

    The retired receipt closing note is never offered (see receipt_note). The
    parish's own pages (#1063) come last, each by its title.
    """
    excluded = {
        slot
        for slot, module in (
            ("census", "census"),
            ("member_census", "census"),
            ("ministry", "ministry"),
            ("financial", "financial"),
        )
        if module not in campaign["modules"]
    }
    if not campaign["additional_information"]:
        excluded.add("additional")
    excluded.add("submission_confirmation")
    labels = {slot: name for slot, name in PAGE_LABELS.items() if slot not in excluded}
    return labels | own_pages(campaign)


def is_own_page(kind, slot):
    """Whether this is the text of one of the parish's own pages (#1063).

    Such a text has no default, and is there for as long as its page is.
    """
    return kind == "page" and slot is not None and slot not in PAGE_LABELS


def goes_without_text(kind, slot):
    """Whether this page is in the form only with a text: an own page, and Closing.

    So its editor never saves it empty; deleting the page takes its text along.
    """
    return is_own_page(kind, slot) or (kind, slot) == ("page", "closing")


# Field-level messages for a part whose placeholders are refused (#563) where
# content_refusals.placeholder_problems can name no mistake (#3268), and for
# an email subject, whose format rule the browser checks too.
BOUNDED_MESSAGE = _(
    "A placeholder here isn't one this text can use. Check each one, such as "
    "{{ parish_name }}."
)
SUBJECT_MESSAGE = _(
    "Use only placeholders that exist, such as {{ parish_name }}, on one line."
)
# An email subject's placeholders, checked by the browser and the server
# alike (#1577): what validate_template(subject=True) admits. A subject's
# further rules for some emails (no Family code or link, a digest's public
# placeholders) stay the server's, said at the field after Preview.
SUBJECT_RULE = FieldRule(
    name="email_subject",
    pattern=placeholder_text_pattern(PLACEHOLDERS, "\x00\r\n"),
    message=SUBJECT_MESSAGE,
    code="invalid_subject",
    empty=_("Enter the email subject."),
)
PART_LABELS = {
    "subject": _("The email subject"),
    "html": _("The email text"),
    "text": _("The plain-text version"),
    "generated": _("The plain text made from the email text"),
}
# What a missing part of an invitation or reminder is, as the editor's Must
# include line names it.
ACCESS_LABELS = {
    "family_url": _("the Family's link"),
    "family_code": _("the Family's code"),
}
# A text that its page can't be without (#1063; goes_without_text).
OWN_TEXT = _("Add a text. Every Family has to open this page.")
OWN_TEXT_STAYS = _(
    "This page needs its text. To take the page away, delete it "
    "under Family form on Pages and emails."
)
# The box beside the plain text, named by the refusals that send a reader
# to it. One label wherever the form is drawn.
GENERATE_LABEL = _("Make the plain text from the email text")


def family_access_message(part, problem, names, *, generated):
    """One specific, fixable sentence for a broken invitation/reminder part.

    Names which version has which problem; when the generated plain text is
    the one missing a placeholder, says how to fix that (placeholders only in
    a link's address are kept as "label: URL", so usually the email text
    lacks it too; otherwise untick generation and edit the plain text).
    """
    label = PART_LABELS["generated" if part == "text" and generated else part]
    listed = " and ".join("{{ " + name + " }}" for name in names)
    if problem == "credential":
        return _(
            "%(part)s contains %(names)s. Access codes and links belong only in "
            "the email body; remove them from the subject."
        ) % {"part": label, "names": listed}
    if problem == "reserved":
        return _(
            "%(part)s contains a reserved system marker. Remove it and use a "
            "placeholder, such as {{ family_code }}, instead."
        ) % {"part": label}
    listed = " and ".join(f"{ACCESS_LABELS[name]} ({{{{ {name} }}}})" for name in names)
    if part == "text" and generated:
        return _(
            "%(part)s needs %(names)s. Add it to the email text, as words or as a "
            "link, or untick “%(generate)s” and add it to the plain text."
        ) % {"part": label, "names": listed, "generate": GENERATE_LABEL}
    # The field it is said at names the version.
    return _("This text needs %(names)s. Add it where the Family should see it.") % {
        "names": listed
    }


class ContentForm(AdminForm):
    """HTML is sanitized before preview; plaintext can be generated or edited."""

    base_digest = forms.CharField(widget=forms.HiddenInput(), max_length=64)
    subject = RuleField(SUBJECT_RULE, label=_("Email subject"), max_length=254)
    html = forms.CharField(
        label=_("HTML source"),
        required=False,
        max_length=MAX_TEXT_BYTES,
        strip=False,
        widget=forms.Textarea(attrs={"rows": 12}),
    )
    generate_text = forms.BooleanField(
        label=GENERATE_LABEL, required=False, initial=True
    )
    text = forms.CharField(
        label=_("Plain-text version"),
        required=False,
        max_length=MAX_TEXT_BYTES,
        strip=False,
        widget=forms.Textarea(attrs={"rows": 8}),
    )
    # Posted alone by the editor's Delete this email or Remove this page's text
    # (content-settings.html), which has a form of its own, never drawn here.
    clear = forms.BooleanField(widget=forms.HiddenInput(), required=False)
    # The family's labels end in no colon.
    label_end = ""

    @property
    def note(self):
        """What the page's own editor says above its text, if anything."""
        return PAGE_NOTES.get(self.slot) if self.kind == "page" else None

    def __init__(self, *args, kind, slot=None, banner=None, campaign=None, **kwargs):
        """Page content cannot carry a subject or masquerade as an email template.

        ``banner`` is whether this campaign email currently shows the campaign
        banner (#248); it is None where the choice does not apply (pages, Admin
        emails, and the setup wizard, which has no campaign artwork yet).
        ``campaign`` are the campaign's values, which say what form parts a page's
        text may place (#1063); without them it is as in a new campaign.
        """
        self.campaign = campaign or {}
        self.kind = kind
        self.slot = slot
        super().__init__(*args, label_suffix=self.label_end, **kwargs)
        if banner is not None:
            self.fields["show_banner"] = forms.BooleanField(
                label=_("Show the campaign banner at the top of this email"),
                help_text=_(
                    "Uses this campaign's banner image, if one is set under "
                    "Campaign images."
                ),
                required=False,
                initial=banner,
            )
        if kind == "page":
            del self.fields["subject"]
        # Emails carry HTML and plain-text alternatives. Pages are only
        # rendered as HTML, so their stored plain text is always generated
        # and the editor does not offer it.
        if kind != "email":
            del self.fields["generate_text"]
            del self.fields["text"]
        elif slot in {"initial", "reminder"}:
            self.fields["text"].help_text = _(
                "It must include {{ family_code }} and {{ family_url }} too."
            )
        # A removal is all its form asks for, so it needs no subject.
        if (
            self.is_bound
            and {"clear", "subject"} <= self.fields.keys()
            and self.fields["clear"].widget.value_from_datadict(
                self.data, self.files, self.add_prefix("clear")
            )
        ):
            self.fields["subject"].required = False

    @property
    def tools(self):
        """What the HTML content editor offers for this page or email (#3268)."""
        return editor_tools(
            self.kind, self.slot, self.campaign, self["html"].value() or ""
        )

    def summary_field(self, name):
        """How an error summary names a field and where its link leads.

        An HTML source error is about the text in the writing area, where it
        is shown (the source is folded away); anything else is its own
        field's.
        """
        if name != "html":
            return None
        label = _("Email text") if self.kind == "email" else _("Page text")
        return label, "content-editor-pane"

    def _problems(self, part, value, *, html=False):
        """What is wrong with one refused part's placeholders, named (#3268).

        General words when nothing can be named, so a refusal never goes
        unsaid.
        """
        known = self.tools.known
        general = SUBJECT_MESSAGE if part == "subject" else BOUNDED_MESSAGE
        return placeholder_problems(value, known, html=html) or [general]

    def _name_subject_problems(self):
        """The subject's format refusal, as what is wrong with it."""
        if not self.has_error("subject", "invalid_subject"):
            return
        value = self.fields["subject"].widget.value_from_datadict(
            self.data, self.files, self.add_prefix("subject")
        )
        problems = placeholder_problems(value or "", self.tools.known)
        if problems:
            del self._errors["subject"]
            for message in problems:
                self.add_error(
                    "subject", forms.ValidationError(message, code="invalid_subject")
                )

    def _part_field(self, part, generated):
        """The field a problem in one part of the content is shown at (#563).

        ``part`` is "subject", "html" or "text". Plain text generated from
        the HTML (``generated``, and always on a page, which has no plain-text
        field) is fixed in the HTML source, so its problems are shown there.
        """
        if part == "text" and (generated or "text" not in self.fields):
            return "html"
        return part

    def clean(self):
        """Validate sanitized output and substitutions before creating any request.

        Each problem is shown at the field it is about (#563): the subject,
        the HTML source or the plain text. Only rules about the whole email
        (a receipt's or a digest's required content) stay above the form.
        """
        values = super().clean()
        if "subject" in self.fields:
            self._name_subject_problems()
        needed = goes_without_text(self.kind, self.slot)
        if needed and values.get("clear"):
            self.add_error(
                None, forms.ValidationError(OWN_TEXT_STAYS, code="own_page_text")
            )
        if self.errors or values.get("clear"):
            return values
        # Slots without plain-text controls always generate it from the HTML.
        generate = values.get("generate_text", True)
        typed = values.get("text", "")
        try:
            prepared = prepare_content(values["html"])
        except ValueError:
            self.add_error(
                "html",
                forms.ValidationError(
                    size_problem(values["html"]), code="unbounded_content"
                ),
            )
            return values
        if not generate:
            try:
                prepared = prepare_content(values["html"], text=typed)
            except ValueError:
                self.add_error(
                    "text",
                    forms.ValidationError(
                        size_problem(typed), code="unbounded_content"
                    ),
                )
                return values
        # A page's form parts (#1063) are checked first, then left out: they are
        # no placeholders.
        html, text = prepared.html, prepared.text
        placed = parts(self.campaign)
        allowed = placed.get(self.slot, frozenset()) if self.kind == "page" else ()
        for message in part_problems(
            html, allowed, frozenset().union(*placed.values())
        ):
            self.add_error("html", forms.ValidationError(message, code="form_part"))
        if self.kind == "page" and not self.errors:
            html, text = without_parts(html, text, allowed)
        if needed and not self.errors and not has_seen_text(html):
            self.add_error("html", forms.ValidationError(OWN_TEXT, code="no_text"))
        versions = [("html", html), ("text", text)]
        if self.kind == "email":
            versions.append(("subject", values["subject"]))
        # Only an invitation or reminder has a send's facts (#3261). An email
        # with no slot is New scheduled email before its mail type is chosen,
        # which that page refuses itself.
        refused = (
            frozenset()
            if self.kind == "email" and self.slot in FAMILY_SEND_EMAILS | {None}
            else FAMILY_SEND_PLACEHOLDERS
        )
        # A receipt never carries a Family's code or link.
        private = (
            FAMILY_CREDENTIAL_PLACEHOLDERS
            if (self.kind, self.slot) == ("email", "confirmation")
            else frozenset()
        )
        for part, value in versions:
            try:
                names = validate_template(value, subject=part == "subject")
                if names & refused:
                    messages, code = [SEND_ONLY_MESSAGE], "send_only_placeholder"
                elif names & private:
                    messages = self._problems(part, value, html=part == "html")
                    code = "invalid_placeholders"
                else:
                    continue
            except ValueError:
                messages = self._problems(part, value, html=part == "html")
                code = "invalid_subject" if part == "subject" else "unbounded_content"
            # Generated text's problem is its email text's, said once.
            field = self._part_field(part, generate)
            if not self.has_error(field):
                for message in messages:
                    self.add_error(field, forms.ValidationError(message, code=code))
        if self.errors:
            self._missing_access(prepared.html)
            return values
        try:
            if (
                generate
                and typed.strip()
                # Browsers submit a textarea's line breaks as CRLF.
                and typed.replace("\r\n", "\n") != prepared.text
            ):
                # Never silently drop typed plain text in favour of generated.
                self.add_error(
                    "text",
                    forms.ValidationError(
                        _(
                            "This plain text differs from what the email text "
                            "makes, and “%(generate)s” is ticked. Untick it to "
                            "keep your plain text, or clear the plain text."
                        )
                        % {"generate": GENERATE_LABEL},
                        code="text_conflict",
                    ),
                )
                return values
            if (self.kind, self.slot) == ("email", "confirmation"):
                validate_receipt_content(
                    values.get("subject", ""), prepared.html, prepared.text
                )
            if self.kind == "email" and self.slot in {"daily_digest", "weekly_digest"}:
                validate_admin_digest_content(
                    values["subject"], prepared.html, prepared.text
                )
        except ValueError:
            self.add_error(
                None,
                forms.ValidationError(
                    _(
                        "This text contains a reserved system marker. Remove it and "
                        "use a placeholder instead."
                    ),
                    code="invalid_placeholders",
                ),
            )
            return values
        from .hosted_file_content import content_problems

        # A generated plain text names only the files its HTML names, so only
        # typed plain text can add a problem of its own.
        hosted = {"html": content_problems(prepared.html, "")}
        if not generate and "text" in self.fields:
            hosted["text"] = [
                message
                for message in content_problems("", prepared.text)
                if message not in hosted["html"]
            ]
        for part, messages in hosted.items():
            for message in messages:
                self.add_error(part, forms.ValidationError(message, code="hosted_file"))
        if self.errors:
            return values
        if self.kind == "email" and self.slot in {"initial", "reminder"}:
            problems = family_email_problems(
                values["subject"], prepared.html, prepared.text
            )
            for part, problem, names in problems:
                # Plain text made from the email text lacks what that lacks,
                # which is said once, where it is fixed.
                if generate and part == "text" and ("html", problem, names) in problems:
                    continue
                self.add_error(
                    self._part_field(part, generate),
                    forms.ValidationError(
                        family_access_message(part, problem, names, generated=generate),
                        code="family_access",
                    ),
                )
            if problems:
                return values
        values["prepared"] = prepared
        return values

    def _missing_access(self, html):
        """Say what an invitation or reminder still lacks beside its mistakes.

        family_email_problems cannot read a text with a placeholder that does
        not exist, so a missing code or link would wait for a second Preview.
        """
        missing = [
            name
            for name, _label in self.tools.needs
            if not names_placeholder(name, html)
        ]
        if missing and self.has_error("html"):
            self.add_error(
                "html",
                forms.ValidationError(
                    family_access_message("html", "missing", missing, generated=False),
                    code="family_access",
                ),
            )

    def values(self, *, campaign_id, slot):
        """Return one canonical revision payload, or explicit removal intent.

        A form without the removal control (a schedule's own email editor,
        ``schedule_email``) always returns a revision.
        """
        if self.cleaned_data.get("clear"):
            return None
        prepared = self.cleaned_data["prepared"]
        return {
            "campaign_id": str(campaign_id),
            "kind": self.kind,
            "slot": slot,
            "subject": self.cleaned_data.get("subject"),
            "html": prepared.html,
            "text": prepared.text,
        }


class _DefaultForm(ContentForm):
    """Validate built-in defaults without a configuration digest to compare."""

    base_digest = None


def applicable_slots(campaign):
    """Every (kind, slot) a campaign's enabled modules can show or send, less the
    parish's own pages, which have no default."""
    return [
        (kind, slot)
        for kind, labels in (
            ("page", page_slots(campaign)),
            ("email", OFFERED_EMAIL_LABELS),
        )
        for slot in labels
        if not is_own_page(kind, slot)
    ]


def default_values(kind, slot, *, campaign_id):
    """One slot's default as the canonical revision a manual editor save produces.

    The default passes through the same ``ContentForm`` cleaning and
    ``values()`` path as text an Admin types, so it is sanitized and validated
    identically and can never bypass a content rule.
    """
    return _canonical(default_data(kind, slot), kind, slot, campaign_id)


def _canonical(data, kind, slot, campaign_id):
    """Built-in editor data as the canonical revision an editor save produces."""
    form = _DefaultForm(data, kind=kind, slot=slot)
    if not form.is_valid():
        # Unit tests validate every default; this is defensive only.
        raise ValueError("Default content failed validation.")
    return form.values(campaign_id=campaign_id, slot=slot)


def matches_default(values):
    """Whether saved canonical content is exactly its slot's unmodified default.

    Stored content is already sanitized canonical output, so comparing it to
    the default's canonical revision (same campaign owner) is exact; any
    edit, however small, counts as customized. Content saved from an earlier
    default of the slot (``retired_data``) still counts as the default, so
    improving a default does not make untouched content look customized. An own
    page's text has no default.
    """
    kind, slot = values["kind"], values["slot"]
    return not is_own_page(kind, slot) and any(
        values == _canonical(data, kind, slot, values["campaign_id"])
        for data in (default_data(kind, slot), *retired_data(kind, slot))
    )


def default_content(campaign_id, campaign):
    """Default content records for a brand-new campaign, plus its page references.

    Returns ``(records, content_versions)``: one new revision per applicable
    page and email slot, and the legacy page-reference mapping that selects
    the new page revisions, as a campaign's ``content_versions`` requires.
    """
    records = [
        {
            "id": str(uuid4()),
            "values": default_values(kind, slot, campaign_id=campaign_id),
        }
        for kind, slot in applicable_slots(campaign)
    ]
    versions = {
        row["values"]["slot"]: row["id"]
        for row in records
        if row["values"]["kind"] == "page"
        and row["values"]["slot"] in LEGACY_PAGE_REFERENCES
    }
    return records, versions


# Realistic but plainly fictional values for previews and setup email tests.
# Every link uses the reserved, never-resolving .invalid domain, so a sample
# can never send anyone to a real page. The code has a live code's format
# (eight letters without I, L or O) but is an obviously made-up sequence.
SAMPLE_ORIGIN = "https://stewardship.example.invalid"
SAMPLE_FAMILY = {
    "family_name": "Sample",
    # Two heads and one more Member, as the name placeholders distinguish them
    # (family_member_names is the older name of head_salutation; #471).
    "head_salutation": "Alex and Sam Sample",
    "family_member_names": "Alex and Sam Sample",
    "all_family_member_names": "Alex, Sam and Jordan Sample",
    "family_code": "ABCDEFGH",
    "family_url": SAMPLE_ORIGIN + "/access/sample-household-link",
    "generic_family_url": SAMPLE_ORIGIN + "/",
}
SAMPLE_PARISH = {
    "website": "https://parish.example.invalid/",
    "phone": "(202) 555-0100",
    "email": "office@parish.example.invalid",
}
# What each marked sample value is, as its <mark>'s title says on the page
# (#3227 D19): every value filled in for each Family, the Family sign-in
# address, and a parish contact detail that is a sample because the parish
# has not set it. The legend above the sample says the rest.
_EACH_NAME = _("Filled in with each Family's own names")
MARK_TITLES = {
    "family_name": _("Filled in with each Family's own name"),
    "head_salutation": _EACH_NAME,
    "family_member_names": _EACH_NAME,
    "all_family_member_names": _EACH_NAME,
    "family_code": _("Filled in with each Family's own code"),
    "family_url": _("Filled in with each Family's own link"),
    "generic_family_url": _("Your site's Family sign-in address"),
    "pronoun": _("“I” or “We”, by the size of each Family"),
    "parish": _("A made-up sample: this parish detail is not set"),
}
# The parish contact placeholders that fall back to SAMPLE_PARISH.
_PARISH_SAMPLES = frozenset(
    {"parish_website", "parish_phone", "parish_email", "online_giving_url"}
)
# Private-use characters that bracket a marked value while it is rendered
# and sanitized: one opener per title (U+E100 onwards), one shared closer.
# A template or configured value may hold one too (nh3 keeps them), so
# _marked_sample draws a sample that already holds one unmarked, and the
# patterns name only the openers in use, so no other private-use character
# is ever read as one (#3227 review). _apply_marks removes every one before
# anything is drawn.
_MARK_KEYS = tuple(MARK_TITLES)
_MARK_CLOSE = "\ue001"
_MARK_OPENERS = {key: chr(0xE100 + index) for index, key in enumerate(_MARK_KEYS)}
_OPENERS = f"\ue100-{chr(0xE0FF + len(_MARK_KEYS))}"
_MARK_OPEN = re.compile(f"[{_OPENERS}]")
_MARK_ANY = re.compile(f"[{_OPENERS}{_MARK_CLOSE}]")
_MARK_SPAN = re.compile(f"([{_OPENERS}])([^{_OPENERS}{_MARK_CLOSE}]*){_MARK_CLOSE}")
# A link's address, the only attribute whose value marks the link's text.
_HREF = re.compile(r'\shref="([^"]*)"')
# Which part of the legend each mark's value needs (content-sample.html):
# the sign-in address and the unset parish details have their own
# sentences; every other value is filled in for each Family.
_MARK_GROUPS = {"generic_family_url": "address", "parish": "parish"}
# One tag as nh3 writes it: attribute values double-quoted, never holding a
# raw quote, but possibly a ">" (as web.content's _IMAGE_TAG reads them).
_TAG = re.compile(r'<[^>"]*(?:"[^"]*"[^>"]*)*>')
_MARK_TAG = re.compile(r'<mark title="[^"]*">|</mark>')


def sample_generic_family_url():
    """The sample's ``{{ generic_family_url }}``: this site's sign-in address.

    The real address (``STEWARDSHIP_PUBLIC_ORIGIN``, as real mail fills it)
    when one is set, since it only opens the sign-in page, which needs a
    code; otherwise the reserved ``.invalid`` sample (#3227 D20).
    """
    from .hosted_files import public_origin

    return (public_origin() or SAMPLE_ORIGIN) + "/"


def sample_render(
    value,
    *,
    parish,
    campaign,
    confirmation=False,
    receipt_block=None,
    banner="",
    mark=False,
    as_written=False,
):
    """Never look up a real Family or generate a live code/link for a sample preview.

    Parish and campaign values are the configured ones; parish contact fields
    that are not configured, and every Family value, are fictional samples;
    the sign-in address is this site's own once set (sample_generic_family_url).
    ``banner`` is the server-built campaign banner (#248, see sample_banner),
    placed first in the HTML exactly as the real Family render places it.

    ``mark`` is for a sample drawn on an Admin page only, never one that is
    sent (#3227 D19): each value filled in for each Family (and each parish
    contact detail that is only a sample) is wrapped in ``<mark title>`` in
    the HTML and the subject (``marked_subject``, HTML), and ``marked`` says
    whether any was. The plain text is never marked.

    ``as_written`` keeps a page's own words where ``drawn_values`` would draw
    today's default instead: an earlier version in Content history (#4402).
    """
    options = {
        "parish": parish,
        "campaign": campaign,
        "confirmation": confirmation,
        "receipt_block": receipt_block,
        "as_written": as_written,
    }
    result = _sample_render(value, **options)
    if result is not None and mark:
        result = _marked_sample(value, result, options)
    if result is not None and banner:
        result = result | {"html": banner + result["html"]}
    return result


def _marked_sample(value, plain, options):
    """``plain`` with its sample values marked, from a render with sentinels.

    The values are rendered and sanitized bracketed by private-use
    characters, which _apply_marks turns into ``<mark>`` in text and removes
    from attributes. The marked HTML must equal ``plain`` once its marks are
    removed, so marking can never change what the sample says or links to;
    if it would (or the bracketed render is refused), the sample is drawn
    unmarked instead. A sample that already holds a bracket character (a
    template or configured value can) is drawn unmarked without trying.

    ``marks`` names the legend's parts the marks need (``_mark_groups``):
    "family", "address" (or "sample_address" while the site's own address
    is not set) and "parish".
    """
    marked = {
        "html": plain["html"],
        "marked_subject": None,
        "marked": False,
        "marks": frozenset(),
    }
    if _MARK_ANY.search(plain["html"] + (plain.get("subject") or "")):
        return plain | marked
    try:
        bracketed = _sample_render(value, **options, brackets=True)
    except ValueError:
        bracketed = None
    if bracketed is not None:
        html = _apply_marks(bracketed["html"])
        if _MARK_TAG.sub("", html) == plain["html"]:
            marked["html"] = html
        subject = bracketed.get("subject")
        if subject is not None and plain.get("subject") is not None:
            subject = _apply_marks(escape(subject))
            if _MARK_TAG.sub("", subject) == escape(plain["subject"]):
                marked["marked_subject"] = subject
    marks = _mark_groups(marked["html"], marked["marked_subject"])
    if "address" in marks and sample_generic_family_url() == SAMPLE_ORIGIN + "/":
        marks = marks - {"address"} | {"sample_address"}
    return plain | marked | {"marked": bool(marks), "marks": marks}


def _mark_open(opener):
    """The ``<mark title>`` opening tag for the value bracketed by ``opener``."""
    key = _MARK_KEYS[ord(opener) - 0xE100]
    return f'<mark title="{escape(str(MARK_TITLES[key]), quote=True)}">'


def _mark_groups(*texts):
    """Which legend parts (``_MARK_GROUPS``) the marks in ``texts`` need.

    Read back from each mark's fixed title, so the legend names only what
    the page actually marks (#3227 review): a confirmation has no code or
    link, and a parish detail that is set is not marked.
    """
    groups = {
        _mark_open(opener): _MARK_GROUPS.get(key, "family")
        for key, opener in _MARK_OPENERS.items()
    }
    return frozenset(
        groups[tag]
        for text in texts
        if text
        for tag in re.findall(r'<mark title="[^"]*">', text)
    )


def _mark_text(text, *, strip=False):
    """Each bracketed value in ``text`` as a ``<mark>``, or unbracketed."""
    if strip:
        return _MARK_ANY.sub("", text)
    marked = _MARK_SPAN.sub(
        lambda match: f"{_mark_open(match[1])}{match[2]}</mark>", text
    )
    return _MARK_ANY.sub("", marked)


def _apply_marks(html):
    """Turn bracketed values in sanitized HTML into marks (#3227 D19).

    Text between tags gets a ``<mark title>`` per value. Inside a tag the
    brackets are only removed, since a mark cannot sit in an attribute; a
    link whose address (``href``, no other attribute) held a value has its
    whole text marked instead (titled by its address's value), and the
    values inside it are not marked again, since marks do not nest.
    """
    parts, position, link = [], 0, False
    for match in _TAG.finditer(html):
        parts.append(_mark_text(html[position : match.start()], strip=link))
        raw, position = match[0], match.end()
        tag = _MARK_ANY.sub("", raw)
        address = _HREF.search(raw) if raw.startswith("<a ") and not link else None
        opener = address and _MARK_OPEN.search(address[1])
        if opener:
            parts.append(tag + _mark_open(opener[0]))
            link = True
        elif tag == "</a>" and link:
            parts.append("</mark></a>")
            link = False
        else:
            parts.append(tag)
    parts.append(_mark_text(html[position:], strip=link))
    return "".join(parts)


def sample_banner(campaign, slot, *, show=None):
    """The campaign banner a sample of this Family email carries, or "".

    Matches the real render (family_mail_rendering, receipt_rendering): the
    current campaign's banner, unless the email hides it. ``show`` overrides
    the saved "Show the campaign banner" choice for an unsaved editor preview.
    The address uses this deployment's public origin; without an HTTPS origin
    there is no banner, as in real delivery.
    """
    from django.conf import settings

    from parishkit.stewardship.accounts.branding_context import (
        banner_for_email,
        campaign_artwork,
    )
    from parishkit.stewardship.campaigns.configuration import BANNER_EMAILS
    from parishkit.stewardship.web.content import email_banner

    if slot not in BANNER_EMAILS:
        return ""
    origin = getattr(settings, "STEWARDSHIP_PUBLIC_ORIGIN", "") or ""
    if show is None:
        image = banner_for_email(campaign, slot, origin=origin)
    else:
        image = (
            campaign_artwork(campaign, origin=origin).get("banner") if show else None
        )
    return email_banner(image, campaign["name"])


def counts_now(*values):
    """Whether a sample of any of these texts shows the count now (#3261).

    Its page then says so (``content-sample-count.html``), since every other
    sample value is made up or the campaign's own. A value may be None.
    """
    return any(
        names_placeholder(
            "families_responded", value["subject"], value["html"], value["text"]
        )
        for value in values
        if value is not None
    )


def sample_responded(value):
    """``{{ families_responded }}`` in a sample: the count now (#3261).

    The one sample value read from the campaign's Families, because it is a
    total that names nobody. It is read only for an email that uses it, so
    any other sample costs no query. A saved or reviewed text names its
    campaign, as text; any other is the current campaign's.
    """
    if not counts_now(value):
        return "0"
    from parishkit.stewardship.reports.responded import responded_now

    owner = value.get("campaign_id")
    return number(responded_now(None if owner is None else UUID(str(owner))))


def _sample_render(
    value,
    *,
    parish,
    campaign,
    confirmation=False,
    receipt_block=None,
    brackets=False,
    as_written=False,
):
    """The fictional sample itself, before any campaign banner.

    A page that is exactly an earlier default whose old text no longer fits
    the Family form draws today's default, as Families see it (#2998,
    ``drawn_values``): every Admin preview, review and history sample, but
    for one asked for ``as_written``. ``brackets`` wraps each value
    _marked_sample marks in its private-use brackets.
    """
    value = value if as_written else drawn_values(value)
    confirmation = confirmation or (
        value is not None and value.get("slot") == "confirmation"
    )
    if value is None and not confirmation:
        return None
    substitutions = {
        "parish_name": parish["name"],
        "parish_website": parish.get("website") or SAMPLE_PARISH["website"],
        "parish_phone": format_phone(parish.get("phone") or SAMPLE_PARISH["phone"]),
        "parish_email": parish.get("email") or SAMPLE_PARISH["email"],
        "online_giving_url": parish.get("online_giving_url")
        or parish.get("website")
        or SAMPLE_PARISH["website"],
        "campaign_name": campaign["name"],
        "campaign_start": parish_date(date.fromisoformat(campaign["start_date"])),
        "campaign_end": parish_date(date.fromisoformat(campaign["end_date"])),
        "campaign_timezone": campaign["timezone"],
        "campaign_year": campaign_year(campaign),
        "financial_start": parish_date(
            date.fromisoformat(campaign["financial"]["start"])
        )
        if campaign["financial"]
        else "",
        "financial_end": parish_date(date.fromisoformat(campaign["financial"]["end"]))
        if campaign["financial"]
        else "",
        **SAMPLE_FAMILY,
        "generic_family_url": sample_generic_family_url(),
        "pronoun": "We",
        "financial_period": (
            parish_date(date.fromisoformat(campaign["financial"]["start"]))
            + " – "
            + parish_date(date.fromisoformat(campaign["financial"]["end"]))
            if campaign["financial"]
            else "Sample commitment period"
        ),
        "families_responded": sample_responded(value),
    }
    assert set(substitutions) == PLACEHOLDERS
    if brackets:
        # The parish contact details the parish has not set are samples too;
        # online giving falls back to the website first.
        unset = {
            name
            for name, key in (
                ("parish_website", "website"),
                ("parish_phone", "phone"),
                ("parish_email", "email"),
            )
            if not parish.get(key)
        }
        if not parish.get("online_giving_url") and not parish.get("website"):
            unset.add("online_giving_url")
        for name in substitutions:
            key = "parish" if name in _PARISH_SAMPLES else name
            if key in _MARK_OPENERS and (key != "parish" or name in unset):
                substitutions[name] = (
                    _MARK_OPENERS[key] + substitutions[name] + _MARK_CLOSE
                )
    from .hosted_file_content import links_for
    from .hosted_files import public_origin

    files = links_for(
        public_origin(),
        *(
            part
            for content in (value, receipt_block)
            if content is not None
            for part in (
                (content["html"], content["text"])
                if isinstance(content, dict)
                else (content.html, content.text)
            )
        ),
    )
    if confirmation:
        from parishkit.stewardship.jobs.receipt_preview import sample_receipt

        return sample_receipt(
            value,
            substitutions=substitutions,
            campaign=campaign,
            block=receipt_block,
            files=files,
        )
    # Cleaned as the send cleans it (#385), so preview and send match even
    # for content the sanitizer would now change. A page's form parts (#1063) are
    # drawn as pictures, and left out of its plain text, which no Family sees.
    html, text = prepare_content(value["html"]).html, value["text"]

    def finished(piece):
        """One piece of the text, filled in."""
        return render_template(piece, substitutions, html=True, files=files)

    if value.get("kind") == "page":
        _html, text = without_parts(html, text)
        html = sample_with_parts(value["slot"], html, finished, campaign)
    else:
        html = finished(html)
    return {
        "html": html,
        "text": render_template(text, substitutions, files=files),
        "subject": render_template(value["subject"], substitutions, subject=True)
        if value["subject"] is not None
        else None,
    }


def revision_patch(document, campaign, previous, values):
    """Replace one revision and reconcile every referencing page or mail schedule.

    Distinct reminder schedules may select different email revisions. Replacing
    a shared revision updates exactly its consumers, never every template of
    that kind. Removing a referenced email is refused until schedules change.
    """
    patch, affected = [], []
    if previous and previous["values"] == values:
        return patch, affected
    if previous is None and values is None:
        return patch, affected
    reference = str(uuid4()) if values is not None else None
    if previous:
        patch.append(
            {"operation": "remove", "section": "content", "id": previous["id"]}
        )
    if values is not None:
        patch.append(
            {
                "operation": "add",
                "section": "content",
                "id": reference,
                "values": values,
            }
        )
    selected = values or previous["values"]
    if selected["kind"] == "page" and selected["slot"] in LEGACY_PAGE_REFERENCES:
        mapping = dict(campaign.active_configuration.values["content_versions"])
        if reference:
            mapping[selected["slot"]] = reference
        else:
            mapping.pop(selected["slot"], None)
        patch.append(
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(campaign.pk),
                "values": {"content_versions": mapping},
            }
        )
    if previous:
        for schedule in document["sections"].get("schedules", []):
            # A report email (#1786) sends no email template.
            if schedule["values"].get("template_version") != previous["id"]:
                continue
            if values is None:
                raise UserFacingError(
                    _("This email is used by a mail schedule, so it can't be removed."),
                    fix=_(
                        "Choose another email for that schedule, or remove the "
                        "schedule, under Dates and mail schedules first. Editing "
                        "the text (for example, resetting it to the default) "
                        "keeps the schedule."
                    ),
                    link=reverse("admin:schedule_settings"),
                    link_label=_("Go to Dates and mail schedules"),
                )
            affected.append(schedule)
            patch.append(
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": schedule["id"],
                    "values": {
                        "template_version": reference,
                        "subject": values["subject"],
                    },
                }
            )
    return patch, affected


def text_is_generated(values):
    """Whether saved content's plain text is exactly what its HTML generates.

    Editors open such content with GENERATE_LABEL's box checked;
    hand-written plain text opens with it unchecked, so a save never replaces
    it without the Admin choosing to.
    """
    return values is None or generated_text_matches(values["html"], values["text"])


# What the saved message adds when plain_text_left does (#4400). Short, since that
# message is one line that is cut off, and ends with the time (#4469).
PLAIN_TEXT_LEFT = _("The plain text didn't change.")


def plain_text_left(before, after):
    """Whether a save changed an email's text but not its hand-written plain text.

    ``before`` and ``after`` are the email's saved values, None for none. The
    text changed when the plain text made from it would: bold alone, or an
    empty line deleted, leaves nothing to write again.
    """
    if not before or not after or after["kind"] != "email":
        return False
    # A form sent without the page's script ends its lines with CRLF.
    old, new = (row["text"].replace("\r\n", "\n") for row in (before, after))
    return (
        old == new
        and not generated_text_matches(after["html"], new)
        and prepare_content(before["html"]).text != prepare_content(after["html"]).text
    )


def introduction_left(before, after):
    """``plain_text_left`` for a report email's Introduction (#4406).

    ``before`` and ``after`` are the report's saved values, None for none. A
    blank plain text was never written, so nothing is said of it.
    """

    def email(values):
        """The Introduction as an email's values, None without a plain text."""
        if not values or not values["intro_text"].strip():
            return None
        html, text = values["intro_html"], values["intro_text"]
        return {"kind": "email", "html": html, "text": text}

    return plain_text_left(email(before), email(after))


@dataclass(frozen=True)
class StaleMarkup:
    """How today's sanitizer changes a saved revision's HTML (#832).

    ``removed`` is the plain-words list of removed markup (empty when cleaning
    only rewrites structure, such as ``<b>`` to ``<strong>``). ``lost`` names
    the placeholders that appear only inside removed markup, so Families never
    see them. ``blocked`` says sending refuses the cleaned form: an invitation
    or reminder that lost its Family code or link.
    """

    removed: tuple
    lost: tuple
    blocked: bool


def _placeholders(values, html):
    """The placeholders in saved content's HTML; a page's form parts are none."""
    return validate_template(
        without_parts(html)[0] if values.get("kind") == "page" else html
    )


def stale_markup(values):
    """The StaleMarkup of saved content, or None when its HTML is already clean.

    Rendering re-sanitizes retained HTML (#385), so a revision saved before a
    sanitizer change still sends the cleaned form, but its stored text no
    longer matches what Families receive. A placeholder that survived only in
    removed markup is lost; for an invitation or reminder a lost code or link
    means the send is refused until the Admin puts it back.
    """
    if values is None:
        return None
    html = values["html"]
    clean = prepare_content(html).html
    if clean == html:
        return None
    lost = _placeholders(values, html) - _placeholders(values, clean)
    family = (values.get("kind"), values.get("slot")) in {
        ("email", "initial"),
        ("email", "reminder"),
    }
    return StaleMarkup(
        removed=tuple(removed_markup(html)),
        lost=tuple(f"{{{{ {name} }}}}" for name in sorted(lost)),
        blocked=family and bool(lost & FAMILY_CREDENTIAL_PLACEHOLDERS),
    )
