"""Typed draft fields; source choices and saved identities are server-owned.

This form deliberately has no lifecycle, credential, content-version, or task
fields. Rendering an old field never confers permission to change a locked
campaign. The owning view binds the complete candidate to current runtime state.
"""

import json
from copy import deepcopy
from datetime import date

from django import forms
from django.utils.translation import gettext_lazy as _

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.active_roles import (
    chosen,
    inactive_keys,
    posted_values,
    role_boxes,
)
from parishkit.stewardship.campaigns.configuration import (
    MINISTRY_INACTIVE_ROLES,
    MINISTRY_LEADER_ROLES,
    campaign_values,
    leader_role_key,
    ministry_role_key,
)
from parishkit.stewardship.campaigns.family_pages import holds_attend, questions
from parishkit.stewardship.campaigns.intervals import financial_period_end
from parishkit.stewardship.campaigns.leader_roles import canonical_roles
from parishkit.stewardship.web.admin_forms import AdminForm
from parishkit.stewardship.web.presentation import parish_date

from . import field_tips
from .share_forms import default_share_options
from .timezone_field import TimezoneField

# How to use a plain multi-select list, shown with every one of them.
MULTI_SELECT_HELP = _(
    "To choose several, hold Ctrl (Cmd on a Mac) while clicking; to choose a "
    "range, click the first item and hold Shift while clicking the last."
)
# The one line each multi-select list keeps visible; its tip has the rest.
MULTI_SELECT_HINTS = dict.fromkeys(
    ("ministry_duids", "fund_duids", "comparison_fund_duids"),
    _("Hold Ctrl (Cmd on a Mac) to choose several, or Shift for a range."),
)
# What the Ministry leader roles decide (#922), in plain words.
LEADER_ROLES_HELP = _(
    "A Ministry leader sees the reports and follow-up of each Ministry where "
    "they hold one of these ParishSoft Ministry roles, matched by an email "
    "address their ParishSoft Member record lists. To sign in, a leader also "
    "needs a user; import leaders on the Users page. Choose at least one "
    "role; changes take effect on their next page."
)
# The line under the leader roles' boxes (#3877): what their numbers count,
# said only while they have numbers, and what ticking a common role does.
LEADER_ROLES_PEOPLE = _(
    "The numbers are the people with each role in the latest ParishSoft data, "
    "in any Ministry."
)
LEADER_ROLES_WIDE = _("A role that ordinary members have makes all of them leaders.")
# What the active roles decide (#3369), in plain words.
ACTIVE_ROLES_HELP = _(
    "A Member is in a Ministry while ParishSoft lists them there with a role "
    "ticked here. With no ticked role, the Family form offers them that "
    "Ministry to join. Roles that are new in ParishSoft count until you untick "
    "them."
)
# Why a Ministry leader role's box is ticked and can't be unticked: a leader
# role always counts (Administrator, 2026-12-17, rather than a refusal).
LEADER_ROLES_COUNT = _("Ministry leader roles always count, so they stay ticked.")
# The module boxes, of which a campaign needs at least one.
MODULE_FIELDS = ("census", "ministry", "financial_enabled")
# The refusal of no module ticked (#3065): the form's own error, as no one
# box is wrong, with this code, said at the module group
# (CampaignForm.module_errors). Its words are the group's data-missing-hint
# too, so the page's live check (ui-v1.js sayRequireOne) and the server
# say the same thing in the same reserved line.
MODULES_REFUSED = "choose_one"
MODULES_MISSING = _(
    "Choose at least one of Census, Ministry and Financial stewardship."
)
# The settings that ask for a page of the Family form which may hold "cannot attend
# Mass" or a question of the parish's own, by the page's text, and the refusals to
# switch one off while it does (#1063).
PAGE_FIELDS = {
    "census": "census",
    "financial": "financial_enabled",
    "additional": "additional_information",
}
HOLDS_BOX = _(
    "“Cannot attend Mass” is on this page of the Family form. First choose another "
    "page for it, or switch it off, under Pages and emails, Family form."
)
HOLDS_QUESTION = _(
    "A question of your own is on this page of the Family form. First move it to "
    "another page, or delete it, under Pages and emails, Family form."
)
# The refusal of Ministry stewardship with no leader role ticked, also the
# roles group's data-missing-hint and reserved-line size (#3066).
ROLES_MISSING = _("Choose at least one role.")
# The refusal of Ministry stewardship with no Ministry chosen (#3787), also
# the list's data-missing-hint and Go live's problem.
MINISTRIES_MISSING = _("Choose at least one Ministry.")
# The financial fields Financial stewardship requires.
FINANCIAL_REQUIRED = (
    "financial_start",
    "financial_end",
    "comparison_start",
    "comparison_end",
    "fund_duids",
    "comparison_fund_duids",
)
# Each end date and the start it must follow (#563). The browser takes the
# start as the end's min (data-not-before, ui-v1.js) and the server puts an
# order or one-year refusal at the end field, not at the top of the page.
DATE_PAIRS = (
    ("start_date", "end_date"),
    ("financial_start", "financial_end"),
    ("comparison_start", "comparison_end"),
)


class SourceChoices(forms.MultipleChoiceField):
    """Accept only distinct catalog IDs, with deterministic integer serialization."""

    def clean(self, value):
        """Reject repeated IDs rather than silently changing the submitted intent."""
        values = super().clean(value)
        if len(set(values)) != len(values):
            raise forms.ValidationError(
                _("Select each item only once."), code="repeated"
            )
        return sorted(int(item) for item in values)


class RoleBoxes(forms.CheckboxSelectMultiple):
    """Role boxes that carry their role's key, for the page's script.

    ``attr`` names the data attribute: a leader box's tells the page which
    role it makes count, an active box's which role it is (#3369). A box in
    ``locked`` (keys of the ticked leader roles) is drawn ticked and
    disabled, so it can't be unticked; ``data-led`` keeps what the reader
    left it at, which the page restores once its role no longer leads.
    """

    def __init__(self, attr, attrs=None):
        """Keep the attribute's name; no box is locked until the form says."""
        super().__init__(attrs)
        self.attr = attr
        self.locked = frozenset()

    def create_option(self, name, value, *args, **kwargs):
        """Add the role's key, and lock a leader role's box."""
        option = super().create_option(name, value, *args, **kwargs)
        key = ministry_role_key(value) or ""
        option["attrs"][self.attr] = key
        if key in self.locked:
            option["attrs"].update(checked=True, disabled=True, **{"data-led": "on"})
        return option


class LeaderRoleChoices(forms.MultipleChoiceField):
    """Ministry leader role names, ticked from the offered labels (#922)."""

    widget = RoleBoxes("data-leader-role")

    def __init__(self, **kwargs):
        """Every use has the same label and plain-language help."""
        super().__init__(
            label=_("Ministry leader roles"), help_text=LEADER_ROLES_HELP, **kwargs
        )

    def clean(self, value):
        """Refuse repeats, even in another case, and store the canonical order."""
        values = super().clean(value)
        if len({leader_role_key(name) for name in values}) != len(values):
            raise forms.ValidationError(
                _("Select each role only once."), code="repeated"
            )
        return canonical_roles(values)


class ActiveRoleChoices(forms.MultipleChoiceField):
    """The ParishSoft roles that count as active in a Ministry, ticked (#3369)."""

    widget = RoleBoxes("data-active-role")

    def __init__(self, **kwargs):
        """Every use has the same label and plain-language help."""
        super().__init__(
            label=_("Roles that count as active"),
            help_text=ACTIVE_ROLES_HELP,
            **kwargs,
        )

    def valid_value(self, value):
        """A role that left ParishSoft since the page was drawn harms nothing."""
        return True


class CampaignForm(AdminForm):
    """Complete structural fields, validated against the same canonical YAML rules."""

    # For campaign-fields.html, which draws the module group's refusal and
    # gives it as the group's data-missing-hint, and the roles' words.
    MODULES_MISSING = MODULES_MISSING
    ROLES_MISSING = ROLES_MISSING
    LEADER_ROLES_COUNT = LEADER_ROLES_COUNT
    # The error summary links the module group's refusal, a form-level
    # error, to the group's first box (admin_editing.summary_errors).
    summary_targets = {MODULES_REFUSED: MODULE_FIELDS[0]}

    name = forms.CharField(label=_("Campaign name"), max_length=254)
    year_label = forms.CharField(
        label=_("Stewardship year label"), max_length=64, required=False
    )
    timezone = TimezoneField(label=_("Campaign time zone"))
    start_date = forms.DateField(
        label=_("Campaign start date"), widget=forms.DateInput(attrs={"type": "date"})
    )
    end_date = forms.DateField(
        label=_("Campaign end date"), widget=forms.DateInput(attrs={"type": "date"})
    )
    census = forms.BooleanField(label=_("Census"), required=False)
    ministry = forms.BooleanField(label=_("Ministry stewardship"), required=False)
    financial_enabled = forms.BooleanField(
        label=_("Financial stewardship"), required=False
    )
    ministry_duids = SourceChoices(
        label=_("Included Ministries"), required=False, help_text=MULTI_SELECT_HELP
    )
    financial_start = forms.DateField(
        label=_("Commitment period start"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    financial_end = forms.DateField(
        label=_("Commitment period end"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    comparison_start = forms.DateField(
        label=_("Comparison financial period start"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    comparison_end = forms.DateField(
        label=_("Comparison financial period end"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    fund_duids = SourceChoices(
        label=_("Pledge funds"),
        required=False,
        help_text=MULTI_SELECT_HELP,
    )
    comparison_fund_duids = SourceChoices(
        label=_("Comparison financial period funds"),
        required=False,
        help_text=MULTI_SELECT_HELP,
    )
    additional_information = forms.BooleanField(
        label=_("Collect additional information"), required=False
    )
    base_digest = forms.RegexField(
        regex=r"^[0-9a-f]{64}$", max_length=64, widget=forms.HiddenInput
    )

    def __init__(
        self, *args, ministries=(), funds=(), previous=None, whole=True, **kwargs
    ):
        """Do not trust posted source labels or let fields replace saved content.

        ``whole`` False skips the date order and the whole campaign's rules:
        a live campaign's Campaign settings (#1119) changes only its end
        date and leader roles, and its end date is judged by its own review
        (``campaign_end_date.end_review``), in that review's own words.
        """
        super().__init__(*args, **kwargs)
        self.whole = whole
        self.previous = deepcopy(previous or {})
        self.share_options = deepcopy(self.previous.get("share_options", []))
        if "financial" not in self.previous.get("modules", []):
            self.share_options = default_share_options()
        self.fields["ministry_duids"].choices = ministries
        for name in ("fund_duids", "comparison_fund_duids"):
            self.fields[name].choices = funds
        # Entering a period start fills an empty end (ui-v1.js); the server
        # still checks that each period spans exactly one year.
        for start, end in (
            ("financial_start", "financial_end"),
            ("comparison_start", "comparison_end"),
        ):
            self.fields[start].widget.attrs["data-fills-end"] = self.add_prefix(end)
        # clean() requires these while Financial stewardship is ticked; the
        # page's complete gate (ui-v1.js) makes them required in the browser
        # then too, so Review waits for them instead of being refused (#563).
        financial_on = f"{self.add_prefix('financial_enabled')}=on"
        for name in FINANCIAL_REQUIRED:
            self.fields[name].widget.attrs["data-required-when"] = financial_on
        # Ministry stewardship needs a Ministry (#3787), which clean() and
        # the page's complete gate both ask for. Create the campaign (no
        # saved values) may leave the list for later: Go live refuses it. A
        # live campaign already without one keeps its other settings open.
        self.needs_ministries = bool(
            self.previous and (whole or self.previous.get("ministry_duids"))
        )
        if self.needs_ministries:
            attrs = self.fields["ministry_duids"].widget.attrs
            attrs["data-missing-hint"] = MINISTRIES_MISSING
            if whole:
                attrs["data-required-when"] = f"{self.add_prefix('ministry')}=on"
            else:
                # Live, the locked Ministry box is disabled, which the gate's
                # rule reads as off; the list always applies.
                attrs["required"] = True
        # One help line under each field (#2130): longer help, such as the
        # multi-select how-to and the leader roles', opens from its "i".
        # A view's setup_help.apply may replace the help and shorten again.
        field_tips.shorten(self, MULTI_SELECT_HINTS)
        if whole:
            self._mark_date_order()

    def _mark_date_order(self):
        """Let the browser hold an end date before its start (#563).

        Each end names its start by element id (data-not-before), so the page
        script makes the start its min and the complete gate holds Review with
        the end's hint until the order is right; a financial period's end
        (data-one-year) must be exactly one year after its start, so that day
        is its min and max (#1577). A financial end left empty keeps the
        financial fieldset's own hint (data-empty-hint). The server still
        checks the order and the one-year span (_date_errors). The commitment
        period may start before, during or after the campaign (#3256), so
        its start has no bound. A live campaign's end date (``whole`` False)
        has its own live check instead.
        """
        hints = {
            "end_date": _("Choose a campaign end date after its start date."),
            "financial_end": _(
                "Choose a commitment period end one year after its start."
            ),
            "comparison_end": _(
                "Choose a comparison financial period end one year after its start."
            ),
        }
        for start, end in DATE_PAIRS:
            attrs = self.fields[end].widget.attrs
            # The id the start is drawn with (BoundField.auto_id), worked out
            # without binding it: a BoundField made now would be cached
            # before field_tips swaps in its tip-aware class.
            attrs["data-not-before"] = self.auto_id % self.add_prefix(start)
            attrs["data-missing-hint"] = hints[end]
            if end != "end_date":
                attrs["data-empty-hint"] = _(
                    "Fill in the commitment and comparison periods and their funds."
                )
                # Exactly the day before the start's first anniversary, as
                # _date_errors requires (#1577): the page script makes that
                # day the end's min and max.
                attrs["data-one-year"] = True

    def _date_errors(self, data):
        """Put a date order or one-year refusal at the end field it is about.

        The rules are campaign_values' own: a campaign ends strictly after it
        starts, and each financial period ends the day before its start's
        first anniversary (financial_period_end). Returns whether any was
        found, so clean() can skip the whole-campaign check's generic
        message for a problem already shown at its field.
        """
        found = False
        if data["end_date"] <= data["start_date"]:
            self.add_error(
                "end_date",
                forms.ValidationError(
                    _("The campaign end date must be after its start date."),
                    code="end_before_start",
                ),
            )
            found = True
        if data["financial_enabled"]:
            for start, end in DATE_PAIRS[1:]:
                try:
                    expected = financial_period_end(data[start])
                except (ValueError, OverflowError):
                    self.add_error(
                        start,
                        forms.ValidationError(
                            _("Choose an earlier start date."), code="out_of_range"
                        ),
                    )
                    found = True
                    continue
                if data[end] != expected:
                    self.add_error(
                        end,
                        forms.ValidationError(
                            _(
                                "A period spans exactly one year: with this "
                                "start, it ends on %(date)s."
                            )
                            % {"date": parish_date(expected)},
                            code="financial_period_length",
                        ),
                    )
                    found = True
        return found

    def clean(self):
        """Reject module-dependent stray data and require complete financial periods."""
        data = super().clean()
        if self.errors:
            return data
        if not any(data[name] for name in MODULE_FIELDS):
            # Said at the module group (#3065): every box is marked, so the
            # group is outlined and the first tick clears every mark and
            # the group's line together (ui-v1.js clearFieldError).
            for name in MODULE_FIELDS:
                self.fields[name].widget.attrs["aria-invalid"] = "true"
            raise forms.ValidationError(MODULES_MISSING, code=MODULES_REFUSED)
        for slot, name in PAGE_FIELDS.items():
            if holds_attend(self.previous, slot) and not data[name]:
                self.add_error(name, forms.ValidationError(HOLDS_BOX, code="holds_box"))
                return data
            asked = any(one["page"] == slot for one in questions(self.previous or {}))
            if asked and not data[name]:
                self.add_error(
                    name, forms.ValidationError(HOLDS_QUESTION, code="holds_question")
                )
                return data
        if not data["ministry"] and data["ministry_duids"]:
            self.add_error(
                "ministry_duids",
                forms.ValidationError(
                    _("Enable Ministry stewardship to select Ministries."),
                    code="module_disabled",
                ),
            )
        if data["ministry"] and not data["ministry_duids"] and self.needs_ministries:
            self.add_error(
                "ministry_duids",
                forms.ValidationError(MINISTRIES_MISSING, code="choose_one"),
            )
        if not data["financial_enabled"]:
            if any(data[name] for name in FINANCIAL_REQUIRED):
                raise forms.ValidationError(
                    _("Financial settings require Financial stewardship."),
                    code="module_disabled",
                )
        else:
            for name in FINANCIAL_REQUIRED:
                if not data[name]:
                    self.add_error(
                        name,
                        forms.ValidationError(
                            _("Required for financial stewardship."), code="required"
                        ),
                    )
        if not self.errors and self.whole and not self._date_errors(data):
            try:
                campaign_values(self.values())
            except (ConfigError, ValueError):
                raise forms.ValidationError(
                    _(
                        "Check the campaign dates and settings. The end date must "
                        "follow the start date, and each period must span exactly "
                        "one year."
                    ),
                    code="invalid_campaign",
                ) from None
        return data

    def values(self):
        """Build canonical values, retaining applicable saved optional slots."""
        data = self.cleaned_data
        modules = sorted(
            name
            for name, field in (
                ("census", "census"),
                ("ministry", "ministry"),
                ("financial", "financial_enabled"),
            )
            if data[field]
        )
        financial = None
        if data["financial_enabled"]:
            financial = {
                "start": data["financial_start"].isoformat(),
                "end": data["financial_end"].isoformat(),
                "comparison_start": data["comparison_start"].isoformat(),
                "comparison_end": data["comparison_end"].isoformat(),
                "fund_duids": data["fund_duids"],
                "comparison_fund_duids": data["comparison_fund_duids"],
                # The retired overlap confirmation (#2293), which nothing
                # reads (#3256): a saved answer is kept, so saving changes
                # nothing else, and a new period stores false. The key
                # stays, as configuration requires.
                "overlap_confirmed": bool(
                    (self.previous.get("financial") or {}).get("overlap_confirmed")
                ),
            }
        allowed_slots = {"welcome", "closing", "review", "thank_you", *modules}
        if data["additional_information"]:
            allowed_slots.add("additional")
        return {
            "name": data["name"],
            "year_label": data["year_label"] or None,
            "timezone": data["timezone"],
            "start_date": data["start_date"].isoformat(),
            "end_date": data["end_date"].isoformat(),
            "modules": modules,
            "ministry_duids": data["ministry_duids"],
            "financial": financial,
            "share_options": deepcopy(self.share_options) if financial else [],
            "content_versions": {
                key: value
                for key, value in self.previous.get("content_versions", {}).items()
                if key in allowed_slots
            },
            "additional_information": data["additional_information"],
        }

    @property
    def general_fields(self):
        """The campaign's name, time zone and dates, shown first."""
        return [
            self[name]
            for name in ("name", "year_label", "timezone", "start_date", "end_date")
        ]

    @property
    def module_fields(self):
        """The module boxes, kept outside the conditionally hidden groups.

        The template groups them so the page can require at least one, as
        clean() does.
        """
        return [self[name] for name in MODULE_FIELDS]

    def _own_errors(self, modules):
        """The form's own errors that are (``modules`` True) or are not the
        module group's refusal, as an error list the template draws."""
        return self.error_class(
            [
                error
                for error in self.non_field_errors().as_data()
                if (error.code == MODULES_REFUSED) == modules
            ],
            error_class="nonfield",
            renderer=self.renderer,
        )

    @property
    def module_errors(self):
        """The module group's refusal, drawn in the group's line (#3065)."""
        return self._own_errors(True)

    @property
    def top_errors(self):
        """The form's other own errors, drawn at the top of the form."""
        return self._own_errors(False)

    @property
    def financial_fields(self):
        """Expose a stable field order in the module's accessible fieldset."""
        return [
            self[name]
            for name in (
                "financial_start",
                "financial_end",
                "fund_duids",
                "comparison_start",
                "comparison_end",
                "comparison_fund_duids",
            )
        ]


def initial_fields(values, *, digest):
    """Map an applied record to form fields, without importing any runtime state."""
    result = {
        name: values[name]
        for name in (
            "name",
            "year_label",
            "timezone",
            "start_date",
            "end_date",
            "ministry_duids",
            "additional_information",
        )
    }
    result.update(
        base_digest=digest,
        census="census" in values["modules"],
        ministry="ministry" in values["modules"],
        financial_enabled="financial" in values["modules"],
    )
    if values["financial"]:
        financial = deepcopy(values["financial"])
        financial["financial_start"] = financial.pop("start")
        financial["financial_end"] = financial.pop("end")
        # Stored, but no longer a field (#2293).
        financial.pop("overlap_confirmed", None)
        result.update(financial)
    return result


def suggest_periods(form, today):
    """Suggest a new campaign's periods: a calendar year, and the one before.

    A campaign that starts in January to March pledges for that same year,
    any other for the next one (#4171; data spec, "Commitment period").
    ``today``, a date, stands in for the start date while the form has none:
    data-suggested is that January 1. Once the start date is filled in, the
    page script (ui-v1.js, suggestedStart) works the year out from it by the
    same rule, less data-suggested-back years. They are only offered: the
    script fills each empty start when Financial stewardship is first ticked
    on a new campaign, and its end follows (data-fills-end), so a campaign
    without Financial stewardship posts no period and any date can be
    changed (#3256).
    """
    year = today.year if today.month <= 3 else today.year + 1
    for name, back in (("financial_start", 0), ("comparison_start", 1)):
        form.fields[name].widget.attrs |= {
            "data-suggested": date(year - back, 1, 1).isoformat(),
            "data-suggested-by": form.auto_id % form.add_prefix("start_date"),
            "data-suggested-back": back,
        }
    return form


class CampaignSettingsForm(CampaignForm):
    """Campaign settings' draft form: the shared fields plus the Ministry roles.

    Which roles lead (#922), and which count as active in a Ministry (#3369).

    The leader roles sit with the Ministry selections and matter only while
    Ministry stewardship is on. ``leader_roles`` is the campaign's effective
    list now (its saved value or the default), so leaving the default ticked
    never writes the key. Create the campaign uses this one too, starting on
    the default list (#1404 PR 3).

    ``roster_roles`` are the roles in the latest ParishSoft data
    (``active_roles.roster_roles``). The page names the boxes it drew in
    ``ministry_roles_offered``, hidden, since what is saved is the unticked
    ones: a role that came with a refresh since is not one of them.

    ``ministries_offered``, hidden too, says the page drew its Ministry list
    open, since a list with nothing chosen is not sent: the view then sees
    that every Ministry was removed (#3806). A post without it is read as
    before.
    """

    ministry_leader_roles = LeaderRoleChoices(required=False)
    ministry_active_roles = ActiveRoleChoices(required=False)
    ministry_roles_offered = forms.CharField(required=False, widget=forms.HiddenInput)
    ministries_offered = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(
        self,
        *args,
        leader_choices=(),
        leader_roles=(),
        roster_roles=(),
        suggested=None,
        **kwargs,
    ):
        """Offer server-built role choices beside the effective lists.

        ``suggested`` are a new campaign's two role lists as last year's starting
        file has them (#527), in a campaign's own form. They only say how the boxes
        start: what is saved is still compared with the defaults.
        """
        super().__init__(*args, **kwargs)
        suggested = suggested or {}
        self.fields["ministry_leader_roles"].choices = leader_choices
        self.leader_roles = canonical_roles(leader_roles)
        self.first_leaders = suggested.get(MINISTRY_LEADER_ROLES, self.leader_roles)
        self.leader_roles_note = (
            f"{LEADER_ROLES_PEOPLE} {LEADER_ROLES_WIDE}"
            if roster_roles
            else LEADER_ROLES_WIDE
        )
        self.role_boxes = role_boxes(self.previous | suggested, roster_roles)
        self.fields["ministry_active_roles"].choices = [
            (box.value, box.label) for box in self.role_boxes
        ]
        self.initial["ministry_active_roles"] = [
            box.value for box in self.role_boxes if box.counts
        ]
        self.initial["ministry_roles_offered"] = json.dumps(
            [box.value for box in self.role_boxes]
        )
        self.initial["ministries_offered"] = "on"
        self.fields["ministry_active_roles"].widget.locked = self.leading()

    def leading(self):
        """The keys of the leader roles as the reader left them.

        A posted page's ticked leader roles, while it can change them, else
        the campaign's own. Their boxes under Roles that count as active are
        locked ticked, and they always count, whatever those boxes sent.
        """
        field = self.fields["ministry_leader_roles"]
        names = self.first_leaders
        if self.is_bound and not field.disabled:
            names = (
                field.widget.value_from_datadict(
                    self.data, self.files, self.add_prefix("ministry_leader_roles")
                )
                or ()
            )
        return frozenset(leader_role_key(name) for name in names if type(name) is str)

    def clean(self):
        """Ministry stewardship needs a leader role, and a role that counts:
        a ticked one, or a leader role's, which always counts."""
        data = super().clean()
        if not data.get("ministry"):
            return data
        offered = posted_values(data.get("ministry_roles_offered"))
        led = self.leading() & {ministry_role_key(value) for value in offered}
        for name, asked in (
            ("ministry_leader_roles", True),
            ("ministry_active_roles", bool(offered) and not led),
        ):
            if asked and not self.has_error(name) and not data.get(name):
                self.add_error(
                    name, forms.ValidationError(ROLES_MISSING, code="choose_one")
                )
        return data

    def inactive_roles(self):
        """The roles that don't count, as this form leaves them: never a
        leader role, whose box is locked ticked and so isn't sent."""
        if self.fields["ministry_active_roles"].disabled:
            return list(self.previous.get(MINISTRY_INACTIVE_ROLES) or ())
        leading = self.leading()
        return [
            name
            for name in chosen(
                self.role_boxes,
                posted_values(self.cleaned_data.get("ministry_roles_offered")),
                self.cleaned_data.get("ministry_active_roles") or (),
            )
            if ministry_role_key(name) not in leading
        ]

    def values(self):
        """Add each role list only when it differs from what is in effect.

        A saved value is kept as it is while Ministry stewardship is off or
        nothing is ticked (which clean() refuses), so validation never sees an
        empty list of leaders. An empty list of inactive roles replaces a
        saved one; a campaign that never had one gets no key.
        """
        values = super().values()
        roles = self.cleaned_data.get("ministry_leader_roles") or []
        if "ministry" in values["modules"] and roles and roles != self.leader_roles:
            values[MINISTRY_LEADER_ROLES] = roles
        elif MINISTRY_LEADER_ROLES in self.previous:
            values[MINISTRY_LEADER_ROLES] = deepcopy(
                self.previous[MINISTRY_LEADER_ROLES]
            )
        inactive = self.inactive_roles()
        if "ministry" in values["modules"] and {
            ministry_role_key(name) for name in inactive
        } != inactive_keys(self.previous):
            values[MINISTRY_INACTIVE_ROLES] = inactive
        elif MINISTRY_INACTIVE_ROLES in self.previous:
            values[MINISTRY_INACTIVE_ROLES] = deepcopy(
                self.previous[MINISTRY_INACTIVE_ROLES]
            )
        return values
