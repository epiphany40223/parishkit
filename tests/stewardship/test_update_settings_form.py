"""The Updates page's form (#3214): what it means for the saved settings, what its
review says, and what each refusal tells the Administrator to do."""

import dataclasses
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship import update_policy, update_status
from parishkit.stewardship.accounts import update_settings_change as change
from parishkit.stewardship.accounts import update_settings_form as forms
from parishkit.stewardship.accounts.admin_editing import error_response
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    UserFacingError,
    UserFacingStale,
    UserFacingUnavailable,
)

NOW = datetime(2054, 10, 2, 12, tzinfo=UTC)
SETTINGS = update_policy.Settings(
    check=True,
    install=True,
    cadence="daily",
    start="02:00",
    end="05:00",
    time_zone="America/New_York",
    deferral_days=2,
    campaign_hold=False,
)
WEEKLY = dataclasses.replace(SETTINGS, cadence="weekly", weekday="sunday")
MISSING = update_policy.Found(update_policy.MISSING, "missing")
KNOWN = update_status.Updates("known", checked=NOW, updated=NOW, done=True)
ACTOR = SimpleNamespace(identity="admin@example.org")
PACIFIC, KOLKATA = "America/Los_Angeles", "Asia/Kolkata"


@pytest.fixture(autouse=True)
def moment(monkeypatch):
    """Now, and a parish's zone without a database."""
    monkeypatch.setattr(forms.timezone, "now", lambda: NOW)
    monkeypatch.setattr(forms, "parish_zone", lambda: "America/Chicago")


def found(settings=SETTINGS):
    """The file with ``settings`` in it."""
    return update_policy.Found(update_policy.KNOWN, "mark", settings, NOW)


def shown(settings, zone, drawn=NOW):
    """What the browser of somebody in ``zone`` posts of an untouched form."""
    seen = forms.shown_in(settings, zone, drawn)
    data = {
        "check": "on",
        "install": "on",
        "cadence": seen.cadence,
        "start": seen.start,
        "end": seen.end,
        "deferral_days": str(seen.deferral_days),
        "zone": zone,
        "drawn": drawn.isoformat(),
        "reviewed": "mark",
    }
    if seen.weekday:
        data["weekday"] = str(update_policy.WEEKDAYS.index(seen.weekday))
    return data


def posted(data, saved=SETTINGS, base=None):
    """The form of ``data``, validated."""
    form = forms.UpdateSettingsForm(data, chosen=saved, base=base or saved)
    form.is_valid()
    return form


# --- hours in another time zone -------------------------------------------


@pytest.mark.parametrize("zone", ["America/New_York", PACIFIC, KOLKATA, "UTC"])
@pytest.mark.parametrize(
    "settings",
    [
        SETTINGS,
        WEEKLY,
        dataclasses.replace(WEEKLY, start="23:00", end="01:30"),
        dataclasses.replace(SETTINGS, start="04:00", end="04:00"),
        dataclasses.replace(WEEKLY, weekday="monday", start="00:30", end="02:00"),
    ],
)
def test_hours_left_as_shown_keep_the_stored_ones_exactly(settings, zone):
    """Whatever else is changed, and whichever zone the reader is in."""
    data = shown(settings, zone) | {"deferral_days": "5"}
    form = posted(data, saved=settings)
    assert not form.errors
    assert form.settings == dataclasses.replace(settings, deferral_days=5)


def test_another_zone_shows_other_hours_and_may_show_another_day():
    seen = forms.shown_in(WEEKLY, PACIFIC, NOW)
    assert (seen.weekday, seen.start, seen.end) == ("saturday", "23:00", "02:00")
    seen = forms.shown_in(SETTINGS, KOLKATA, NOW)
    assert (seen.weekday, seen.start, seen.end) == (None, "11:30", "14:30")


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ({"start": "10pm"}, {"start": "22:00", "end": "02:00", "weekday": "saturday"}),
        ({"end": "3:00"}, {"start": "23:00", "end": "03:00", "weekday": "saturday"}),
        ({"weekday": "4"}, {"start": "23:00", "end": "02:00", "weekday": "friday"}),
    ],
)
def test_changed_hours_are_saved_as_typed_with_the_readers_zone(changed, expected):
    form = posted(shown(WEEKLY, PACIFIC) | changed, saved=WEEKLY)
    assert form.settings == dataclasses.replace(WEEKLY, time_zone=PACIFIC, **expected)


def test_a_change_of_clocks_never_moves_what_is_shown():
    """In the reader's own zone the page shows the saved hours on every day of the
    year, also those that a change of clocks skips or repeats."""
    settings = dataclasses.replace(SETTINGS, start="02:30", end="03:30")
    weekly = dataclasses.replace(settings, cadence="weekly", weekday="sunday")
    for day in range(0, 366):
        at = NOW + timedelta(days=day)
        assert forms.shown_in(settings, "America/New_York", at) == settings, at
        assert forms.shown_in(weekly, "America/New_York", at) == weekly, at


def test_clocks_that_change_while_the_page_is_open_are_no_edit(monkeypatch):
    """Lord Howe Island's move by half an hour on October 4."""
    zone, later = "Australia/Lord_Howe", NOW + timedelta(days=4)
    data = shown(SETTINGS, zone)
    assert forms.shown_in(SETTINGS, zone, later).start != data["start"]
    monkeypatch.setattr(forms.timezone, "now", lambda: later)
    assert posted(data).settings == SETTINGS


@pytest.mark.parametrize(
    "text", ["", "today", "2054-10-02T00:00:00", "1999-01-01T00:00:00+00:00"]
)
def test_any_other_word_for_when_the_page_was_drawn_means_now(text):
    assert posted(shown(SETTINGS, KOLKATA) | {"drawn": text}).settings == SETTINGS


# --- what does not apply ---------------------------------------------------


def test_fields_that_do_not_apply_are_not_sent_and_keep_their_values():
    common = {"zone": PACIFIC, "drawn": NOW.isoformat(), "reviewed": "mark"}
    form = posted(common, saved=WEEKLY)
    assert form.settings == dataclasses.replace(WEEKLY, check=False)
    form = posted(common | {"check": "on"}, saved=WEEKLY)
    assert form.settings == dataclasses.replace(WEEKLY, install=False)


def test_no_longer_weekly_drops_the_day_and_keeps_the_hours():
    data = shown(WEEKLY, PACIFIC) | {"cadence": "daily"}
    del data["weekday"]
    assert posted(data, saved=WEEKLY).settings == SETTINGS


def test_turned_off_held_and_opened_again_nothing_is_lost():
    """What a switch greys comes back as it was, from the file."""
    before = dataclasses.replace(WEEKLY, deferral_days=9, campaign_hold=True)
    common = {"zone": PACIFIC, "drawn": NOW.isoformat(), "reviewed": "mark"}
    off = posted(common | {"check": "on"}, saved=before).settings
    assert off == dataclasses.replace(before, install=False)
    form, _ = forms.UpdateSettingsForm.drawn_from(found(off), off, NOW)
    assert form.initial["deferral_days"] == 9 and form.initial["campaign_hold"]
    again = shown(off, PACIFIC) | {"campaign_hold": "on"}
    assert posted(again, saved=off).settings == before


# --- nothing saved ---------------------------------------------------------


def test_a_form_without_saved_settings_starts_from_what_the_server_uses():
    form, hours = forms.UpdateSettingsForm.drawn_from(MISSING, SETTINGS, NOW)
    assert form.initial["start"] == "02:00" and hours == forms.moments(SETTINGS, NOW)
    # And whoever saves it, saves it for their own zone.
    form = forms.UpdateSettingsForm(
        shown(SETTINGS, PACIFIC), chosen=None, base=SETTINGS
    )
    assert form.is_valid()
    assert form.settings == forms.shown_in(SETTINGS, PACIFIC, NOW)


@pytest.mark.parametrize(
    ("source", "zone"),
    [("last good copy", "America/New_York"), ("file", "America/New_York")]
    + [("default", PACIFIC)],
)
def test_hours_somebody_chose_stay_when_the_file_is_damaged(rf, source, zone):
    """The server's own default is nobody's choice; an earlier save is."""
    in_use = update_status.InUse(source, SETTINGS, NOW)
    updates = KNOWN._replace(in_use=in_use)
    damaged = update_policy.Found(update_policy.DAMAGED, "mark")
    chosen = forms.chosen_settings(damaged, updates)
    data = shown(SETTINGS, PACIFIC) | {"deferral_days": "4"}
    form = posted(data, saved=chosen, base=SETTINGS)
    assert form.settings.time_zone == zone and form.settings.deferral_days == 4
    context = change.form_context(damaged, updates, SETTINGS, NOW, True)
    assert context["chosen_zone"] == (None if source == "default" else zone)


def test_without_a_server_to_ask_it_starts_from_the_usual_ones():
    form, hours = forms.UpdateSettingsForm.drawn_from(MISSING, None, NOW)
    assert hours is None and form.initial["zone"] == "America/Chicago"
    usual = dataclasses.replace(forms.USUAL, time_zone=PACIFIC)
    form = forms.UpdateSettingsForm(shown(usual, PACIFIC), chosen=None, base=None)
    assert form.is_valid() and form.settings == usual


# --- refused values --------------------------------------------------------


@pytest.mark.parametrize(
    ("changed", "field", "code"),
    [
        ({"start": ""}, "start", "required"),
        ({"end": "25:00"}, "end", "invalid"),
        ({"end": "2:59"}, "end", "too_short"),
        ({"deferral_days": ""}, "deferral_days", "required"),
        ({"deferral_days": "31"}, "deferral_days", "max_value"),
        ({"cadence": ""}, "cadence", "required"),
        ({"cadence": "weekly"}, "weekday", "required"),
        ({"cadence": "yearly"}, "cadence", "invalid_choice"),
        ({"zone": ""}, "__all__", "unknown_zone"),
        ({"zone": "Mars/Base"}, "__all__", "unknown_zone"),
    ],
)
def test_a_value_that_can_not_be_saved_is_refused_at_its_field(changed, field, code):
    form = posted(shown(SETTINGS, "America/New_York") | changed)
    errors = form.errors.as_data()
    assert list(errors) == [field] and form.settings is None
    if code != "invalid":
        assert [error.code for error in errors[field]] == [code]


# --- the review ------------------------------------------------------------


def test_the_review_lists_each_change_in_the_words_of_system_logs():
    after = dataclasses.replace(WEEKLY, deferral_days=1, install=True)
    said = forms.review(SETTINGS, after)
    assert [
        (str(line["label"]), str(line["before"]), str(line["after"]))
        for line in said["changes"]
    ] == [
        ("How often", "once a day", "once a week, on Sunday"),
        ("Wait after a release is published", "2 days", "1 day"),
    ]
    assert said["warnings"] == []


def test_a_first_save_lists_every_setting_without_an_old_value():
    said = forms.review(None, SETTINGS)
    assert len(said["changes"]) == 6
    assert {line["before"] for line in said["changes"]} == {None}


@pytest.mark.parametrize(
    ("changes", "keys"),
    [
        ({}, []),
        ({"check": False, "campaign_hold": True}, ["off"]),
        ({"install": False, "deferral_days": 0}, ["by_hand"]),
        ({"campaign_hold": True, "deferral_days": 0}, ["held"]),
        ({"deferral_days": 0}, ["at_once"]),
        ({"start": "05:00", "end": "07:00"}, []),
        ({"start": "05:00", "end": "07:01"}, ["daytime"]),
        ({"start": "20:59", "end": "23:00"}, ["daytime"]),
        ({"start": "21:00", "end": "07:00"}, []),
        ({"start": "22:00", "end": "08:00"}, ["daytime"]),
        ({"start": "03:00", "end": "03:00"}, ["daytime"]),
    ],
)
def test_the_review_warns_of_what_a_change_brings(changes, keys):
    after = dataclasses.replace(SETTINGS, **changes)
    assert list(forms.warnings(after)) == keys
    assert forms.review(SETTINGS, after)["warnings"] == [
        forms.WARNINGS[key] for key in keys
    ]
    # What was so before is no news.
    later = dataclasses.replace(after, cadence="hourly")
    assert forms.review(after, later)["warnings"] == []


# --- the page's answers ----------------------------------------------------


def answered(rf, data, file=None, updates=KNOWN, ready=True, actor=ACTOR):
    """The page's answer to a POST of ``data``."""
    request = rf.post("/admin/system/updates/", data)
    file = file or found()
    base = file.settings
    return change.answer(request, None, actor, file, updates, base, ready)


def reviewed(rf, **changes):
    """The signed preview of a change, from the review's fragment."""
    data = shown(SETTINGS, "America/New_York") | {"action": "preview"} | changes
    response = answered(rf, data)
    text = response.content.decode()
    assert "data-review-answer" in text
    return text, text.split('name="preview" value="')[1].split('"')[0]


@pytest.fixture
def saves(monkeypatch):
    """The saves that reach ``update_settings.save``."""
    calls = []
    monkeypatch.setattr(change, "save", lambda *args, **values: calls.append(values))
    return calls


def test_what_was_reviewed_is_what_is_saved(rf, saves):
    text, preview = reviewed(rf, deferral_days="0")
    assert "Wait after a release is published" in text and "2 days" in text
    assert str(forms.WARNINGS["at_once"]) in text
    response = answered(rf, {"action": "confirm", "preview": preview})
    assert (response.status_code, response["Location"]) == (
        302,
        "/admin/system/updates/",
    )
    assert saves == [
        {
            "reviewed": "mark",
            "settings": dataclasses.replace(SETTINGS, deferral_days=0),
        }
    ]


def test_a_page_of_another_file_is_out_of_date_whatever_it_posts(rf, saves):
    data = shown(SETTINGS, "UTC") | {"action": "preview", "reviewed": "old"}
    with pytest.raises(UserFacingStale) as refused:
        answered(rf, data | {"end": "nonsense"})
    assert "Reload the page" in refused.value.refusal.fix
    assert refused.value.refusal.reason == "stale_page"


def test_nothing_to_change_is_no_review(rf):
    # Nor when a person wrote the file, with a zone's old name or a spare day.
    by_hand = dataclasses.replace(SETTINGS, time_zone="US/Eastern", weekday="friday")
    for settings in (SETTINGS, by_hand):
        data = shown(settings, PACIFIC) | {"action": "preview"}
        data.pop("weekday", None)
        with pytest.raises(UserFacingError):
            answered(rf, data, found(settings))


@pytest.mark.parametrize("reason", sorted(change.REFUSALS))
def test_each_reason_a_save_is_refused_for_says_what_to_do(rf, monkeypatch, reason):
    def refuse(*args, **values):
        """A server that refuses the save."""
        raise update_policy.CannotSave("internal words", reason)

    monkeypatch.setattr(change, "save", refuse)
    _text, preview = reviewed(rf, deferral_days="3")
    with pytest.raises((UserFacingUnavailable, change.SaveUnderWay)) as refused:
        answered(rf, {"action": "confirm", "preview": preview})
    said = refused.value.refusal
    # Only another save under way is cleared by waiting (UI-R-025).
    status = 503 if reason == update_policy.BUSY else 409
    assert error_response(refused.value).status_code == status
    assert said.message == change.REFUSALS[reason][0] and said.fix
    assert "internal words" not in str(said.as_dict())


def test_every_reason_has_its_own_words():
    named = {
        update_policy.BUSY,
        update_policy.NOT_READY,
        update_policy.FULL,
        update_policy.TOO_LARGE,
        update_policy.NEWER_FORMAT,
        update_policy.REFUSED,
    }
    assert set(change.REFUSALS) == named
    assert len({str(message) for message, _fix in change.REFUSALS.values()}) == 6


def test_a_file_changed_between_review_and_apply_is_refused(rf, monkeypatch):
    def refuse(*args, **values):
        """Another save came first."""
        raise StaleRecordError("changed")

    monkeypatch.setattr(change, "save", refuse)
    _text, preview = reviewed(rf, deferral_days="3")
    with pytest.raises(UserFacingStale):
        answered(rf, {"action": "confirm", "preview": preview})


def test_a_review_is_its_own_administrators(rf, saves):
    _text, preview = reviewed(rf, deferral_days="3")
    other = SimpleNamespace(identity="other@example.org")
    with pytest.raises(PermissionError):
        answered(rf, {"action": "confirm", "preview": preview}, actor=other)
    assert saves == []


NEWER = update_policy.Found(update_policy.NEWER, "mark")
UNTRUSTED = update_policy.Found(update_policy.DAMAGED, update_policy.DAMAGED)
NO_FORM = [
    (found(), KNOWN, False, change.NOT_READY),
    (UNTRUSTED, KNOWN, False, change.FOLDER),
    (NEWER, KNOWN, True, change.NEWER),
    (found(), update_status.Updates("missing"), True, ""),
]


@pytest.mark.parametrize(("file", "updates", "ready", "why"), NO_FORM)
def test_where_nothing_can_be_saved_there_is_no_form(rf, file, updates, ready, why):
    assert change.form_context(file, updates, None, NOW, ready) == {
        "form": None,
        "no_form": why,
    }
    data = shown(SETTINGS, "UTC") | {"action": "preview"}
    with pytest.raises(UserFacingUnavailable):
        answered(rf, data, file, updates, ready)


def test_the_form_opens_with_the_saved_settings_and_their_moments():
    context = change.form_context(found(WEEKLY), KNOWN, WEEKLY, NOW, True) | {
        "saved": True
    }
    html = render_to_string("stewardship/updates-form.html", context)
    assert 'data-require-change="reviewed"' in html
    assert 'data-schedule-local="2054-10-04T06:00:00' in html
    assert 'data-schedule-local="2054-10-04T09:00:00' in html
    assert 'data-link-zone="America/New_York"' in html
    # The command line posts the form as it is drawn: in the saved zone.
    assert context["form"].initial["zone"] == "America/New_York"
    assert context["form"].initial["weekday"] == "6"


@pytest.mark.parametrize(
    ("file", "words"),
    [
        (MISSING, "No settings are saved."),
        (update_policy.Found(update_policy.DAMAGED, "mark"), "saving replaces"),
    ],
)
def test_the_form_says_what_a_save_does_without_usable_settings(file, words):
    context = change.form_context(file, KNOWN, None, NOW, True)
    context["never_saved"] = file is MISSING
    assert words in render_to_string("stewardship/updates-form.html", context)


def test_a_refused_form_keeps_what_was_typed(rf):
    data = shown(SETTINGS, PACIFIC) | {"action": "preview", "end": "25 o'clock"}
    form = answered(rf, data)
    context = change.form_context(found(), KNOWN, SETTINGS, NOW, True, form) | {
        "saved": True
    }
    html = render_to_string("stewardship/updates-form.html", context)
    assert "data-schedule-local" not in html and "25 o&#x27;clock" in html
