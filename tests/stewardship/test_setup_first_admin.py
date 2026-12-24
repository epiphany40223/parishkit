"""What setup tells a site's first Administrator when it can't go on (#3778).

The start page while another sign-in holds setup, the two Google changes to
make a day ahead, the test email's failure, and the logo step.
"""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.setup_branding_views import SetupLogoForm
from parishkit.stewardship.accounts.setup_mail_views import FIX as MAIL_FIX
from parishkit.stewardship.accounts.setup_mail_views import failure
from parishkit.stewardship.accounts.setup_notification_views import FIX as SLACK_FIX
from parishkit.stewardship.accounts.setup_staging import SetupElsewhere, _whole_minute

ELSEWHERE = SetupElsewhere(
    used_at=datetime(2026, 9, 12, 14, 5, tzinfo=UTC),
    ends_at=datetime(2026, 9, 12, 15, 5, tzinfo=UTC),
)


def start_page(**context):
    """The start page before this sign-in has an attempt."""
    return render_to_string("stewardship/setup.html", {"draft": None, **context})


def start_button(html):
    """Start setup's opening tag."""
    (tag,) = re.findall(r"<button[^>]*>(?=Start setup)", html)
    return tag


def test_the_start_page_says_setup_is_in_progress_in_another_sign_in():
    """It gives when that sign-in was last used and from when setup can start,
    in the browser's time, and Start setup waits with a reason (UI-R-013)."""
    html = start_page(elsewhere=ELSEWHERE)
    notice = html[html.index("data-setup-elsewhere") : html.index("<h2>")]
    assert "Setup is in progress in another sign-in." in notice
    used, ends = re.findall(r'<time datetime="([^"]+)" data-local-instant>', notice)
    assert "14:05" in used and "15:05" in ends
    assert "was last used on" in notice.split(used)[0]
    assert "you can start a new setup from" in notice.split(ends)[0]
    assert "This page updates itself." in notice
    assert "finishing" not in notice
    button = start_button(html)
    # Focusable, so its reason can be reached, and it can't submit.
    assert 'aria-disabled="true"' in button and 'type="button"' in button
    assert " disabled" not in button
    assert 'aria-describedby="setup-elsewhere-reason"' in button
    assert 'id="setup-elsewhere-reason"' in html


def test_a_finishing_setup_elsewhere_may_finish_by_itself():
    """Its sign-in looks unused while the keys are installed, so the page says
    it can finish by itself, and gives the time only if it doesn't finish."""
    html = start_page(elsewhere=replace(ELSEWHERE, finishing=True))
    notice = html[html.index("data-setup-elsewhere") : html.index("<h2>")]
    assert "Setup is finishing in another sign-in." in notice
    assert "It can finish by itself in a few minutes." in notice
    used, ends = re.findall(r'<time datetime="([^"]+)" data-local-instant>', notice)
    assert "14:05" in used and "15:05" in ends
    assert "If it doesn't finish" in notice.split(ends)[0]
    assert "in progress" not in notice and "isn't used again" not in notice
    assert 'aria-disabled="true"' in start_button(html)


def test_the_other_attempt_is_described_by_its_times_and_whether_it_finishes():
    """No person, attempt or saved setting reaches the start page."""
    fields = set(SetupElsewhere.__dataclass_fields__)
    assert fields == {"used_at", "ends_at", "finishing"}


def test_the_time_shown_is_never_before_start_setup_works():
    """The page draws no seconds, so a part of a minute rounds up."""
    exact = datetime(2026, 9, 12, 15, 5, tzinfo=UTC)
    assert _whole_minute(exact) == exact
    for part in (timedelta(microseconds=1), timedelta(seconds=42)):
        assert _whole_minute(exact + part) == exact + timedelta(minutes=1)


def test_the_start_page_follows_another_sign_ins_setup_by_itself():
    """While one holds setup the page re-reads its region passively, and an
    answer without one has the same region and no further reads (UI-R-012)."""
    region = 'id="setup-overview" data-in-place-region'
    for elsewhere in (ELSEWHERE, replace(ELSEWHERE, finishing=True)):
        html = start_page(elsewhere=elsewhere)
        assert region in html
        (link,) = re.findall(r"<a [^>]*data-reread-every[^>]*>", html)
        assert "hidden" in link and 'href="/admin/setup#setup-overview"' in link
    html = start_page(elsewhere=None)
    assert region in html and "data-reread-every" not in html


def test_start_setup_is_available_when_no_other_sign_in_holds_setup():
    """Nothing about another sign-in is drawn, and Start setup works."""
    html = start_page(elsewhere=None)
    assert "another sign-in" not in html
    button = start_button(html)
    assert "disabled" not in button and 'type="submit"' in button


def test_the_start_page_names_the_two_google_changes_first():
    """Both can take a day, longer than one setup lasts, so they come before
    the list of what to have ready."""
    html = start_page()
    ahead = html[
        html.index("At least a day before you start") : html.index(
            "Have these ready before you start"
        )
    ]
    assert ahead.count("<li>") == 2
    assert "Domain-wide delegation" in ahead and "SMTP relay service" in ahead
    assert "up to 24 hours" in ahead and "super admin" in ahead


def test_the_start_page_says_to_keep_the_key_file_until_setup_has_finished():
    """Starting again asks for the key, and Google keeps no copy of it."""
    assert "Keep the key's file until setup has finished" in start_page()


def test_a_failed_test_email_says_starting_again_tomorrow_is_fine():
    """Only the email test's failure can wait on Google; Slack's can't."""

    def notice(fix):
        """The notice of a test that was not sent."""
        failed = failure([{"current": True, "state": "not_sent"}], *fix)
        draft = SimpleNamespace(status=SimpleNamespace(version=1))
        return render_to_string(
            "stewardship/setup-test-failed.html", {"failure": failed, "draft": draft}
        )

    assert "start a new setup tomorrow" in notice(MAIL_FIX)
    assert "tomorrow" not in notice(SLACK_FIX)


def test_the_logo_step_says_which_picture_will_do_until_one_is_saved():
    """A logo stays required, so the step says what to do without one, with the
    limits the upload enforces."""

    def step(assets):
        """The Parish logos step with these saved assets."""
        form = SetupLogoForm(saved=bool(assets))
        assert form.fields["logo"].required is not bool(assets)
        return render_to_string(
            "stewardship/setup-branding.html", {"form": form, "assets": assets}
        )

    words = "No logo at hand? Another still picture will do for now"
    assert words in step([])
    assert "at least 256 pixels, up to 16 megapixels and 5 MB" in step([])
    assert words not in step([object()])
