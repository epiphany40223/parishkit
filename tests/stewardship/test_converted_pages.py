"""The pages on the revamp's new bases (#2615; stewardship/ui spec).

A template that extends ``admin-page.html`` or ``family-base.html``, directly
or through another template, is a converted page: the ParishKit UI
conventions govern it. ``CONVERTED`` lists them, group by group, each group
in its own entry of ``CONVERTED_GROUPS`` in the order its pages converted.
The list only grows: add a page in the change that converts it, and never
remove one. It goes when every page is listed. No test sees an earlier
version of the list, so "only grows" is a review rule: a change that removes
a page is refused in review. The tests only hold the list to the pages that
are on a new base.

The groups that convert side by side (the steps of #2420) each have their
own entry here, ``CONVERTED_PARTS_GROUPS`` and a page sheet of their own
(``stewardship-*.css``, which ``CONVERTED_SHEETS`` finds by name), so their
branches merge without touching each other's lines. Comment lines keep the
entries apart, which is what keeps git from seeing two edits as one.

Only the bases may name the family layer and the new sheets. The Admin
base stands in the family's shared shell (#2627), links the family's sheets
and keeps the shell's markup contract. Every Admin page is on it: the
classic Admin base (admin-base.html) and its bridge to the shell went once
the last page converted (#3076), and no Admin template may extend it again.
The ungated base.html keeps only the halves of error.html and
availability.html outside the Admin and Family portals, and is the only
template or test fixture that links the classic sheet (ui-v1.css).
"""

import importlib.util
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.template import engines
from django.template.loader import render_to_string
from shared_ui.contract import Elements, contract_problems

import parishkit.ui
from parishkit.stewardship.settings import base as settings

from .test_button_guard import ALL_TEMPLATES, TEMPLATES
from .test_stewardship_accent import (
    DECLARED,
    FAMILY,
    FAMILY_SHEET,
    NAMES,
    STATIC,
    class_names,
    read,
)

SHELL = read(FAMILY_SHEET.parent / "shell.css")

NEW_BASES = {"admin-page.html", "family-base.html"}
ADMIN_BASES = {"admin-page.html", "admin-shell.html"}
# The shell's parts that the Admin base includes: the sidebar and the
# page-wide notices (#2663), and the shared help panel and the page's Help
# control (#3196), drawn with the family's icons.
SHELL_PARTS = {
    "admin-shell.html",
    "admin-notices.html",
    "admin-status.html",
    "admin-banners.html",
    "critical-live.html",
    "go-live-banner.html",
    "help-panel.html",
    "help-control.html",
}
# The converted pages, by the group that converts them (#2420).
CONVERTED_GROUPS = {
    # F1: the Family and public pages that work without JavaScript (#2633).
    "family": (
        "family-login.html",
        "family-denied.html",
        "family-unavailable.html",
        "family-maintenance.html",
        "family-assist-refused.html",
        # The Family error pages (#3083).
        "family-error.html",
        "hosted-file-unavailable.html",
        "public-about.html",
        "public-privacy.html",
        "public-terms.html",
        # F2: the Family form (#2648).
        "family.html",
    ),
    # A10: the Admin pages drawn without the menu (#3076): sign-in, its
    # refusals, and Open form's hand-off and refusal; and the Admin error
    # and availability pages, without the menu while no one is signed in.
    "sign-in": (
        "login.html",
        "local-sign-in.html",
        "denied.html",
        "open-form-handoff.html",
        "open-form-refused.html",
        # Part 2: the Admin halves of the error and availability pages,
        # whose Family halves stay on base.html.
        "error.html",
        "availability.html",
    ),
    # A2a: My review work and Review one at a time (#2756).
    "leader": (
        "my-review-work.html",
        "review-wizard-start.html",
        "review-wizard-page.html",
    ),
    # A3: the review worklists (#2767, #2768): Ministry requests, a Ministry
    # leader's Review in bulk (A3a); Staff's other four (A3b).
    "worklists": (
        "ministry-requests.html",
        "census-changes.html",
        "pledges-to-enter.html",
        "information.html",
        "limitations-report.html",
        # Their four refusal pages, with the last Parish data pages (#3072,
        # A6 slice 4).
        "census-changes-error.html",
        "pledges-error.html",
        "limitations-report-error.html",
        "information-error.html",
    ),
    # A4: Home (#2757).
    "home": ("home.html",),
    # A8: the System pages; slice 1, Backup encryption key and Restore
    # review (#3074).
    "system": (
        "backup-key.html",
        "restore-review.html",
        # Slice 2, System health (#3074).
        "system-health.html",
        # Updates, new on this base (#3214).
        "updates.html",
        # Slice 3, System logs and its error page (#3074).
        "logs.html",
        "logs-error.html",
        # Slice 4, Background work, a task, and the export cleanup's and
        # the delivery commands' error pages (#3074).
        "background.html",
        "background-task.html",
        "export-cleanup-error.html",
        "delivery-error.html",
        # Slice 5, Integrations, an integration's settings and Change
        # status (#3074).
        "integrations.html",
        "integration-settings.html",
        "configuration-request.html",
    ),
    # A5: the Reports pages (#2759, #2760, #2761).
    "reports": (
        "response-dashboard.html",
        "report-empty.html",
        "campaign-comparison.html",
        "campaign-comparison-error.html",
        "financial-report.html",
        "financial-report-error.html",
        "directory.html",
        "directory-error.html",
        "timeline.html",
        "report-export.html",
        "report-export-error.html",
        "report-export-gone.html",
        # A6 slice 4 (#3072): Past campaigns, a Parish data page whose
        # files Campaign comparison reads.
        "past-campaigns.html",
        # Memberships to renew, new on the new look (#3361).
        "memberships-to-renew.html",
        "memberships-to-renew-error.html",
        # Answers to your questions, new on the new look (#1063).
        "question-answers.html",
        "question-answers-error.html",
    ),
    # A9: the initial setup wizard; slice 1, Finishing setup, the one page
    # with no step bar (#3075).
    "setup": (
        "setup-cancel.html",
        # Slice 2: the pages that draw the step bar, together (#3075).
        "setup.html",
        "setup-step.html",
        "setup-source.html",
        "setup-mail.html",
        "setup-notification.html",
        "setup-credential.html",
        "setup-branding.html",
        "setup-confirmation.html",
        "setup-unavailable.html",
    ),
    # A5m: the Mail pages (#2766, #2770).
    "mail": (
        "delivery-control.html",
        "mail-queue.html",
        "family-email-sends.html",
        "family-portal-maintenance.html",
        "presence.html",
        "deliveries.html",
        "delivery.html",
        "delivery-refusals.html",
        "delivery-refusal.html",
        "held-emails.html",
        # A5m part 3: Report emails (#2771).
        "report-emails.html",
        "report-email-copy.html",
        "report-email-copy-item.html",
        # Its second slice: New and Edit report email, and the saved daily
        # and weekly report pages from before the report emails (#2771).
        "report-email-entry.html",
        "daily-digest.html",
        "weekly-digest.html",
    ),
    # A5c: the Campaign setup pages; part 1, Campaign settings and Create
    # the campaign (#2776).
    "campaign": (
        "campaign-settings.html",
        "campaign-create.html",
        # Last year's starting file for it, built on the converted base (#527).
        "campaign-setup-check.html",
        "campaign-setup-later.html",
        # Part 2, Dates and mail schedules (#2772).
        "schedule-settings.html",
        "schedule-entry.html",
        "schedule-reconcile.html",
        "schedule-calendar.html",
        # Part 3, Pages and emails (#2773).
        "content-catalog.html",
        "content-settings.html",
        "own-page-add.html",
        "content-history.html",
        "campaign-mail.html",
        "campaign-mail-families.html",
        # Part 4, Share options, Campaign images and the No-reminders
        # WorkGroup (#2774).
        "share-settings.html",
        "artwork-settings.html",
        "reminder-workgroup.html",
        # Part 5, Go live, Testing responses and Production activation
        # (#2775).
        "go-live-check.html",
        "go-live-prepare.html",
        "go-live-confirm.html",
        "go-live-families.html",
        "production-progress.html",
        # Finish the campaign, built on the converted base (#527).
        "finish-campaign.html",
    ),
    # A7: the Users pages; part 1, Users, New and Edit user, and a user's
    # Timeline; part 2, Signed-in sessions, Automation access and its
    # approval page (#3073).
    "users": (
        "users.html",
        "user-entry.html",
        "user-timeline.html",
        "signed-in-sessions.html",
        "automation-access.html",
        "automation-approval.html",
    ),
    # H2: the help centre and its topics, converted from the start (#2614).
    "help": (
        "help-centre.html",
        "help-topic.html",
    ),
    # Parish data: Refresh from ParishSoft, which the Campaign setup wizard
    # visits as its Load step (#3071).
    "parish": (
        "source-refresh.html",
        # A6 slice 1, the ParishSoft pages: Update ParishSoft, and Families
        # the form cannot open with its refusal (#3072).
        "update-parishsoft.html",
        "source-form.html",
        "source-form-error.html",
        # A6 slice 2, Ministries with its three tab panels, which only it
        # draws (#3072).
        "ministries.html",
        # A6 slice 3, a Ministry request's own page and its refusal page,
        # and Data to fix in ParishSoft (#3072).
        "ministry-followup.html",
        "ministry-followup-error.html",
        "data-to-fix.html",
    ),
    # The rest of Parish data, side by side with its other slices: Hosted
    # files and Change placeholder name, Parish settings and Parish logos
    # (#3072).
    "parish-settings": (
        "hosted-files.html",
        "hosted-file-rename.html",
        "parish-settings.html",
        "branding-settings.html",
    ),
}
CONVERTED = tuple(page for pages in CONVERTED_GROUPS.values() for page in pages)
# Partials that converted pages alone draw, so they may use the family's
# markup and icons, by the same groups (#2759, #2766). A partial classic pages
# draw too keeps its classic markup instead (stewardship-parts.css).
CONVERTED_PARTS_GROUPS = {
    # F1: none; the Family base draws its own parts (#2633).
    "family": set(),
    # A10: none (#3076).
    "sign-in": set(),
    # A2a.
    "leader": set(),
    # A3: the shared Testing answers notice and the review worklist whose
    # table region opens with it (#3151).
    "worklists": {
        "components/testing-answers.html",
        "components/review-worklist.html",
        # That ParishSoft's new data is refused, on the lists that wait for a
        # refresh (#4463).
        "components/refused-refresh.html",
        # Ministry requests' Leaders cell, whose No leader has the family's
        # minus (#4239).
        "leader-status.html",
    },
    # A4.
    "home": set(),
    # A8. Slice 1: Backup encryption key's computer choice and code boxes,
    # which only it draws (#3074).
    "system": {
        "components/copy-command.html",
        "components/key-computer.html",
        # Slice 2: System health's notices and what draws them (#3074).
        "system-health-status.html",
        # Updates' status, which the open page polls (#3214).
        "updates-status.html",
        # Its settings form and that form's review (#3214).
        "updates-form.html",
        "updates-review.html",
        "system-health-tile.html",
        "system-health-tile-problems.html",
        "system-health-tile-problem.html",
        "system-health-accept.html",
        "system-health-clear-halt.html",
        "system-health-backup-review.html",
        "system-health-panel-backups.html",
        "system-health-panel-mail.html",
        "system-health-panel-resave.html",
        "system-health-panel-source.html",
        "system-health-panel-source-form.html",
        "parishsoft-unlisted-giving.html",
        "parishsoft-doubled-memberships.html",
        # Slice 4: a Background task's state as a badge (#3074).
        "components/task-state-badge.html",
        # A report email's and an integration's state as a badge, and the
        # report sends' parts that draw it (#3419).
        "components/state-badge.html",
        "components/report-result.html",
        "components/report-send.html",
        "components/report-sends.html",
        # A task's status region, drawn only by Background task, Refresh
        # from ParishSoft and Update ParishSoft, and the fragment their
        # polls read: its notices are the family's (#3100).
        "background-task-status.html",
        # Slice 5: an integration's status lines, Off-site backups' setup
        # help, and the refresh schedule's editor and outlook, which only
        # its settings page draws, with the fragments its reads redraw
        # them from (#3074).
        "integration-summary.html",
        "integration-status.html",
        "backup-offsite-line.html",
        "backup-status-lines.html",
        "backup-status.html",
        "backup-settings-help.html",
        "refresh-schedule-editor.html",
        "refresh-schedule-outlook.html",
        "refresh-schedule-summary.html",
        "refresh-schedule-check.html",
    },
    # A5.
    "reports": {
        "report-figures-status.html",
        "campaign-comparison-bands.html",
    },
    # A9, slice 1: the status region the page polls, and a step's words.
    "setup": {
        "setup-finishing-status.html",
        "setup-finishing-step.html",
        "setup-finishing-failure.html",
        "setup-finishing-failure-step.html",
        # Slice 2: the step bar, the action rows, and the parts only those
        # pages draw, with the test pages' status region their polls redraw
        # (#3075).
        "setup-wizard.html",
        "setup-navigation.html",
        "setup-test-actions.html",
        "setup-test-failed.html",
        "setup-test-status.html",
        "setup-source-status.html",
        "setup-backup.html",
        "setup-slack-off.html",
    },
    # A5m.
    "mail": {
        "family-send-progress.html",
        "family-send-preparation.html",
        "mail-queue-stop.html",
        "mail-queue-rest.html",
        "mail-queue-status.html",
        "delivery-answer.html",
        "delivery-wait.html",
        "delivery-holds.html",
        # A row of the report email editor's Blocks list (#3279).
        "report-email-block.html",
    },
    # A5c. Part 4's share options fields (#2774, a table since #2995); part
    # 5's Go live step bar and the review answers its pages' dialogs alone
    # draw (#2775).
    "campaign": {
        # The two choices that Create the campaign starts with, and the names of one
        # kind in last year's starting file (#527).
        "campaign-setup-choice.html",
        "campaign-setup-fields.html",
        "campaign-setup-names.html",
        "campaign-setup-start.html",
        # The email editors' fields, and the invitation's advice on
        # families_responded that they draw (#3261).
        "content-fields.html",
        "schedule-email.html",
        "components/html-content-editor.html",
        "components/image-dialog.html",
        "components/link-dialog.html",
        "components/send-count-notice.html",
        "share-fields.html",
        "share-row.html",
        "share-error.html",
        "share-preview.html",
        "go-live-steps.html",
        "planned-invitation.html",
        # Check's public web address result and its lists to re-save, which
        # System health draws too, with each row's state as Pages and emails
        # draws it (#3416).
        "go-live-origin-result.html",
        "resave-list.html",
        "resave-state.html",
        "go-live-start-review.html",
        "go-live-confirm-review.html",
        "production-cancel-review.html",
        # Preview and test email's test states as badges (#3227), its tests and
        # go-live badge, which Try this email as real Families shares, and a
        # paused live campaign's sample test (#4168).
        "components/mail-test-badge.html",
        "components/mail-test-item.html",
        "components/go-live-test-badge.html",
        "campaign-mail-sample.html",
        # Pages and emails' three tabs, one text's line and one state (#1063).
        "page-order-list.html",
        "page-order-boxes.html",
        "page-order-review.html",
        "page-questions.html",
        "page-question-row.html",
        "page-question-samples.html",
        "page-questions-refused.html",
        "content-outside.html",
        "content-emails.html",
        "text-state.html",
        "page-text.html",
        "own-page-rename.html",
        "own-page-refused.html",
    },
    # A7: Automation access's notices region (part 2); the leader reviews
    # are answers the dialog draws, not includes (#3073). The Users page's
    # three tab panels, which only it draws (#3146).
    "users": {
        "automation-notices.html",
        "users-users.html",
        "users-leaders.html",
        "users-emails.html",
    },
    # H2: none.
    "help": set(),
    # Parish data: the Load step's status region, drawn only by Refresh
    # from ParishSoft and the polled fragments that redraw it (#3071).
    "parish": {
        "campaign-load-status.html",
        # A6 slice 2: the shared tabs, drawn by converted pages alone once
        # Ministries converted, so ui-v1.css no longer draws them (#3072).
        "components/tabs.html",
        # A6 slice 3: a Ministry request's Entered by hand toggle and its
        # undo's note, which only its own page draws, and Data to fix's
        # counts region, with the fragment its poll reads (#3072).
        "roster-tick.html",
        "components/roster-clear-note.html",
        "data-to-fix-status.html",
    },
    # Their review answers keep their classic markup, which
    # stewardship-parts.css draws (#3072).
    "parish-settings": set(),
}
CONVERTED_PARTS = set().union(*CONVERTED_PARTS_GROUPS.values())
# Converted parts no template includes: review answers a view renders into a
# converted page's review dialog, each with that page, whose dialog is
# named after the part (#2775).
VIEW_DRAWN_PARTS = {
    # Updates' review of a change of its settings (#3214).
    "updates-review.html": "updates-form.html",
    "go-live-start-review.html": "go-live-check.html",
    "go-live-confirm-review.html": "go-live-confirm.html",
    "production-cancel-review.html": "production-progress.html",
    "page-order-review.html": "page-order-list.html",
}
# Converted parts a view draws alone, as the fresh copy of a region its page
# reads in place (a live status line, the refresh schedule's live check),
# each with that page, whose view module names it (#3074).
FRAGMENTS = {
    "integration-status.html": "integration-settings.html",
    "backup-status.html": "integration-settings.html",
    "refresh-schedule-check.html": "integration-settings.html",
    # Data to fix in ParishSoft's counts region (#3072).
    "data-to-fix-status.html": "data-to-fix.html",
    # Rename's form, refused (#1063).
    "own-page-refused.html": "content-catalog.html",
    # The tab's Save, refused for a question's words.
    "page-questions-refused.html": "content-catalog.html",
}
# The parts Python names, so no template does: an action's answer, and a
# System health tile's panel (system_health.Tile.panel, by the tile's key),
# which system-health-tile.html and system-health-status.html include.
NAMED_IN_PYTHON = re.compile(r"system-health-(backup-review|panel-[a-z-]+)\.html")
# Partials that draw a family notice with its icon and were drawn on
# classic pages too, by the classic bridge, until the last page converted
# (#3076): an Admin error page's refusal, and a ParishSoft refresh's
# failed, late and held notices (#3100); and the partials, dialogs and review
# answers whose error and warning notices got their icon in #3780.
NOTICE_PARTS = {
    "components/refusal-notice.html",
    "full-refresh-status.html",
    "campaign-stepper.html",
    "components/confirm-dialog.html",
    "components/digest-funnel.html",
    "components/errors.html",
    "components/part-status.html",
    "content-review.html",
    "ministry-catalog-notice.html",
    "parishsoft-organizations.html",
    "report-email-preview.html",
    "resume-change-notice.html",
    "resume-lost-notice.html",
    "review-earlier-change.html",
    "schedule-changes.html",
    "schedule-review.html",
    "user-leader-emails.html",
    "user-leader-import.html",
    "user-review.html",
}
# The templates that may name the family's icons (parishkit/icons.svg): the
# shell's parts, the converted pages, the partials only they draw, the
# notice partials and the toggletip, whose button draws the family's info
# icon (#2804).
ICON_USERS = (
    SHELL_PARTS
    | set(CONVERTED)
    | CONVERTED_PARTS
    | NOTICE_PARTS
    | {"components/toggletip.html"}
)
# The Admin base's own Stewardship sheets.
BASE_SHEETS = {"stewardship-accent.css", "stewardship-admin.css"}
# The sheets only converted pages load (#2756): every other stewardship-*.css,
# by name. stewardship-parts.css draws the shared partials in the family look
# and only admin-page.html links it; a group's page sheet is linked from its
# pages' head blocks (or, for a part of the base, from admin-page.html). No
# classic page loads them, so they may name classic classes.
CONVERTED_SHEETS = {
    path.name for path in STATIC.glob("stewardship-*.css")
} - BASE_SHEETS
# Converted parts that are a page's tab panels, which its view names for
# components/tabs.html to draw, each with that page (#3146).
TAB_PANELS = {
    f"users-{key}.html": "users.html" for key in ("users", "leaders", "emails")
} | {
    f"{name}.html": "content-catalog.html"
    for name in ("page-order-list", "content-outside", "content-emails")
}
# The one colour construct such a sheet may hold: the dark scheme's plate
# behind an uploaded image, light-dark() with a transparent light half, and
# the @supports test whose block gives its light value (#2754, UI-B-001;
# test_family_shell.py holds stewardship-family.css to that shape).
IMAGE_PLATE = re.compile(
    r"light-dark\(transparent, var\(--[\w-]+\)\)"
    r"|@supports not \(color: light-dark\(#000, #fff\)\)"
)

# The family's template partials (parishkit.ui's templates/parishkit/),
# which any page may draw: the irreversible caution (UI-R-024, #3050).
FAMILY_PARTIALS = {"parishkit/irreversible-caution.html"}

COMMENT = re.compile(r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}|{#.*?#}", re.S)
EXTENDS = re.compile(r"{%\s*extends\s+(.+?)\s*%}")


def source(name):
    """A portal template's text without its comments."""
    return COMMENT.sub("", (TEMPLATES / name).read_text(encoding="utf-8"))


def parents():
    """Each portal template's parents, named relative to the templates.

    A template may choose its parent as it renders ({% extends admin|yesno:
    "…" %}); every template its tag names is then a parent.
    """
    found = {}
    for name in ALL_TEMPLATES:
        match = EXTENDS.search(source(name))
        if match:
            found[name] = set(re.findall(r"stewardship/([\w./-]+\.html)", match[1]))
            assert found[name], f"{name}: name the base it extends, not {match[1]}"
    return found


def on_new_base(tree):
    """The templates whose chain of parents reaches a new base."""

    def reaches(name):
        """Whether any of ``name``'s parents is, or reaches, a new base."""
        return any(
            parent in NEW_BASES or reaches(parent) for parent in tree.get(name, ())
        )

    return {name for name in tree if reaches(name)}


def test_the_list_holds_exactly_the_pages_on_a_new_base():
    """A conversion must be listed, and a listed page can never go back."""
    assert set(CONVERTED) == on_new_base(parents())
    assert set(CONVERTED) <= set(ALL_TEMPLATES)


def test_the_scan_follows_a_chain_of_bases():
    """A page is converted however many templates stand between."""
    tree = {
        "a.html": {"admin-page.html"},
        "b.html": {"base.html", "a.html"},
        "c.html": {"base.html"},
    }
    assert on_new_base(tree) == {"a.html", "b.html"}
    real = parents()
    # A template that picks its parent as it renders names both.
    assert "admin-base.html" not in real
    assert real["error.html"] == {"admin-page.html", "base.html"}
    assert len(real) > 80


# The classic Admin base, retired with the last classic Admin page (#3076).
CLASSIC_ADMIN_BASE = "admin-base.html"
# A template string's {% extends %} tag, in a portal template or a test
# fixture, and the stewardship/ templates it names.
EXTENDS_ANYWHERE = re.compile(r"{%\s*extends\s+[^%]*%}")
# A link to the classic sheet, as a template ({% static %}) or a fixture's
# raw HTML (href=) spells it.
LINKS_CLASSIC_SHEET = re.compile(r"""(?:{%\s*static\s+|href=)['"]?[\w./-]*ui-v1\.css""")
TESTS = Path(__file__).parent
PACKAGE = Path(parishkit.ui.__file__).parents[1]


def test_no_admin_template_extends_the_classic_base():
    """Every Admin page is on the family look (#3076): the classic Admin
    base is gone, no portal template or test fixture extends it, and the
    classic base.html stays only for the halves of the error and
    availability pages drawn outside both portals. Only base.html names
    the classic sheet, in any template or fixture: a page that linked it
    from its head block would draw the sheet's unlayered rules over the
    family layer."""
    assert not (TEMPLATES / CLASSIC_ADMIN_BASE).exists()
    real = parents()
    assert [name for name, bases in real.items() if CLASSIC_ADMIN_BASE in bases] == []
    classic = {name for name, bases in real.items() if "base.html" in bases}
    assert classic == {"error.html", "availability.html"}
    for name in classic:
        # The Admin half is the family's Admin base.
        assert real[name] == {"admin-page.html", "base.html"}
    # Fixtures render template strings of their own; the scan reaches them
    # (the notice components' page extends the Admin base).
    tags = {
        path.relative_to(TESTS).as_posix(): EXTENDS_ANYWHERE.findall(path.read_text())
        for path in TESTS.rglob("*.py")
    }
    assert any(
        "stewardship/admin-page.html" in tag
        for tag in tags["browser/notice_components.py"]
    )
    assert [
        path
        for path, found in tags.items()
        if any("stewardship/" + CLASSIC_ADMIN_BASE in tag for tag in found)
    ] == []
    # Only the /errors fixture (the error summary on base.html) extends the
    # ungated base; the gate test names the shared pair error.html uses.
    on_base = {
        path: [tag for tag in found if "stewardship/base.html" in tag]
        for path, found in tags.items()
    }
    assert {path: len(found) for path, found in on_base.items() if found} == {
        "browser/conftest.py": 1,
        "test_admin_javascript_gate.py": 1,
    }
    # Only base.html names the classic sheet: no other template in any
    # package (comments aside), and no fixture links it.
    templates = {
        path.relative_to(PACKAGE).as_posix(): COMMENT.sub("", path.read_text())
        for path in PACKAGE.rglob("templates/**/*.html")
    }
    assert len(templates) > 100
    assert [path for path, text in templates.items() if "ui-v1.css" in text] == [
        "stewardship/accounts/templates/stewardship/base.html"
    ]
    assert LINKS_CLASSIC_SHEET.search(source("base.html"))
    assert [
        path.relative_to(TESTS).as_posix()
        for path in TESTS.rglob("*.py")
        if LINKS_CLASSIC_SHEET.search(path.read_text())
    ] == []


@pytest.mark.parametrize("name", ALL_TEMPLATES)
def test_only_a_new_base_loads_the_family_layer_and_its_sheets(name):
    """No classic page gains a stylesheet, and none loads the retired
    classic bridge (#3076); only the Admin base loads the shell. Only the
    converted base links the shared partials' sheet (#2756); a converted
    page may link a page sheet of its own (CONVERTED_SHEETS) and, with the
    partials only it draws, name the family's icons (as #2633's Family
    pages do) and the shared toggletip (#2648) or drag to reorder (#2995)."""
    text = source(name)
    assert "classic-bridge" not in text
    # A family partial is markup, not a sheet: any page may draw it.
    for partial in FAMILY_PARTIALS:
        text = text.replace(f'{{% include "{partial}"', "{% include")
    if name in CONVERTED:
        for shared in (
            "icons.svg",
            "toggletip.css",
            "toggletip.js",
            # Drag to reorder (#2995, UI-R-019), where a page has such a list.
            "reorder.css",
            "reorder.js",
        ):
            text = text.replace("{% static 'parishkit/" + shared + "' %}", "")
    if name in {"share-settings.html", "content-catalog.html"}:
        # What Families will see, and the review of the parish's own questions
        # (#1063), draw a part of a Family page at the Family pages' size
        # (UI-V-004, #2995).
        text = text.replace("{% static 'parishkit/comfortable.css' %}", "")
    if name == "admin-shell.html":
        # The sidebar loads the shared menu groups' script (UI-R-008, #2685).
        text = text.replace("{% static 'parishkit/nav-groups.js' %}", "")
    # The shared shell (#2627) is loaded by the Admin bases alone, and
    # Stewardship's own copy of its drawer is gone.
    assert "admin-shell.js" not in text
    if name not in ADMIN_BASES:
        assert "parishkit/shell." not in text
        assert "admin-shell.html" not in text
    if name not in NEW_BASES:
        page_sheets = sorted(CONVERTED_SHEETS - {"stewardship-parts.css"})
        for asset in (
            "parishkit/",
            "stewardship-accent",
            "stewardship-admin",
            "stewardship-parts",
            *(sheet.removesuffix(".css") for sheet in page_sheets),
        ):
            # These name only the family's icons (parishkit/icons.svg).
            if name in ICON_USERS and asset.startswith("parishkit"):
                continue
            # A converted page links its own page sheet, never the base's.
            if name in CONVERTED and f"{asset}.css" in page_sheets:
                continue
            assert asset not in text, asset
    if name in ICON_USERS:
        assert set(re.findall(r"parishkit/[\w./-]+", text)) <= {"parishkit/icons.svg"}


def test_only_converted_pages_draw_the_converted_parts():
    """A partial on the family's markup (CONVERTED_PARTS) is drawn by
    converted pages and such partials alone, so no classic page draws it
    without the family's sheets. The shell's parts are not among them: every
    classic page draws those too. A review answer a view renders
    (VIEW_DRAWN_PARTS) is drawn by the converted page whose dialog it fills,
    a tab's panel (TAB_PANELS) by the page that draws the tabs, and a
    fragment (FRAGMENTS) by the page whose regions it redraws."""
    assert VIEW_DRAWN_PARTS.keys() | TAB_PANELS.keys() <= CONVERTED_PARTS
    assert FRAGMENTS.keys() <= CONVERTED_PARTS
    views = "".join(
        path.read_text(encoding="utf-8") for path in TEMPLATES.parents[1].glob("*.py")
    )
    for part in sorted(CONVERTED_PARTS):
        users = {
            name for name in ALL_TEMPLATES if f"stewardship/{part}" in source(name)
        }
        if part in TAB_PANELS:
            page = TAB_PANELS[part]
            assert "stewardship/components/tabs.html" in source(page), (part, page)
            users.add(page)
        if part in VIEW_DRAWN_PARTS:
            page = VIEW_DRAWN_PARTS[part]
            dialog = part.removesuffix(".html")
            assert f'dialog_id="{dialog}"' in source(page), (part, page)
            users.add(page)
        if part in FRAGMENTS:
            assert f'"stewardship/{part}"' in views, part
            users.add(FRAGMENTS[part])
        assert users or NAMED_IN_PYTHON.fullmatch(part), part
        assert users <= set(CONVERTED) | CONVERTED_PARTS, (part, users)


def test_the_groups_list_each_page_once():
    """A page or part belongs to one group, once."""
    assert len(CONVERTED) == len(set(CONVERTED))
    parts = [part for group in CONVERTED_PARTS_GROUPS.values() for part in group]
    assert len(parts) == len(set(parts))
    assert not CONVERTED_PARTS & set(CONVERTED)
    assert CONVERTED_GROUPS.keys() == CONVERTED_PARTS_GROUPS.keys()


def test_a_family_page_loads_what_it_did():
    """base.html, now only the non-Admin error and availability pages'
    (the Family form moved to family-base.html, #2648), loads the classic
    sheet and scripts and no Admin gate."""
    links = re.findall(r"{% static '([^']+)' %}", source("base.html"))
    assert links == [
        "stewardship/ui-v1.css",
        "stewardship/date-format-v1.js",
        "stewardship/ui-v1.js",
    ]


def test_the_shared_app_is_installed_for_its_static_files_only():
    """No model or URL comes with it, and its static files are all under its
    own parishkit/ namespace, as are its templates: the family's partials
    alone (FAMILY_PARTIALS), no page."""
    assert settings.INSTALLED_APPS.count("parishkit.ui") == 1
    app = Path(parishkit.ui.__file__).parent
    templates = app / "templates"
    # Every file but dot files (a stray .DS_Store), as below.
    found = {
        path.relative_to(templates).as_posix()
        for path in templates.rglob("*")
        if path.is_file()
        and not any(part.startswith(".") for part in path.relative_to(templates).parts)
    }
    assert found == FAMILY_PARTIALS
    for module in ("models", "urls", "views"):
        assert importlib.util.find_spec(f"parishkit.ui.{module}") is None, module
    # collect-static ignores dot files (a stray .DS_Store), and so does this.
    found = [p.name for p in (app / "static").iterdir() if not p.name.startswith(".")]
    assert found == ["parishkit"]


PAGE = (
    "{% extends 'stewardship/admin-page.html' %}"
    "{% block heading %}Test page{% endblock %}{% block content %}Body{% endblock %}"
)


def test_the_base_links_the_family_layer_before_the_products():
    """Links, never imports or inline code, and no classic sheet; the shared
    shell's sheet after the family layer and before Stewardship's (the UI
    conventions' "The shell"); the two head scripts run before the first
    paint and the rest, the shell's drawer included, wait."""
    html = engines["django"].from_string(PAGE).render({})
    assert re.findall(r'<link rel="stylesheet" href="([^"]+)">', html) == [
        "/static/parishkit/parishkit.css",
        "/static/parishkit/fallback-light.css",
        "/static/parishkit/shell.css",
        "/static/parishkit/nav-groups.css",
        "/static/parishkit/toggletip.css",
        "/static/parishkit/pinned-actions.css",
        "/static/stewardship/stewardship-accent.css",
        "/static/stewardship/stewardship-admin.css",
        "/static/stewardship/stewardship-parts.css",
    ]
    scripts = re.findall(
        r'<script src="([^"]+)"(?: data-icons="[^"]+")?( defer)?></script>', html
    )
    assert [src for src, defer in scripts if not defer] == [
        "/static/parishkit/theme.js",
        "/static/stewardship/admin-gate-v1.js",
    ]
    assert ("/static/parishkit/shell.js", " defer") in scripts
    # The shared toggletip (#2728), as ui-v1.js no longer has one.
    assert ("/static/parishkit/toggletip.js", " defer") in scripts
    # The pinned row actions (UI-R-033, #3277).
    assert ("/static/parishkit/pinned-actions.js", " defer") in scripts
    # The tab row's end-fade mark (#3423).
    assert ("/static/parishkit/tabs.js", " defer") in scripts
    # ui-v1.js names the family's icons for its in-place refusals (#3186).
    assert (
        '<script src="/static/stewardship/ui-v1.js"'
        ' data-icons="/static/parishkit/icons.svg" defer></script>'
    ) in html
    assert html.index("admin-gate-v1.js") < html.index("parishkit.css")
    assert html.count("<script") == len(scripts)
    assert "<style" not in html and not re.search(r"\s(style|on\w+)=", html)
    # The gate script alone sets data-theme; the server never does.
    assert "data-theme" not in html and "ui-v1.css" not in html


def test_signed_out_the_base_draws_no_sidebar():
    """Without the Admin chrome there is one column and the JavaScript panel."""
    html = engines["django"].from_string(PAGE).render({})
    assert 'class="shell shell-bare"' in html and 'id="sidebar"' not in html
    assert "The Admin portal needs JavaScript." in html


def test_the_shell_draws_each_kind_of_entry():
    """Counts in words, the reason of an unavailable entry in view, and no
    Help or account until the chrome gives them."""
    items = [
        {"name": "a", "label": "Here", "url": "/a", "current": "page"},
        {
            "name": "b",
            "label": "Counted",
            "url": "/b",
            "count": 1200,
            "count_words": "To review",
        },
        {"name": "c", "label": "Not yet", "reason": "Load the data first."},
    ]
    chrome = {
        "home_url": "/admin/",
        "sections": [{"key": "one", "label": "One", "items": items}],
    }
    html = render_to_string("stewardship/admin-shell.html", {"admin_chrome": chrome})
    assert '<a href="/a" aria-current="page">Here</a>' in html
    assert '<span class="visually-hidden">(To review: 1,200)</span>' in html
    assert (
        '<a role="link" aria-disabled="true" tabindex="0" '
        'aria-describedby="nav-reason-c">' in html
    )
    assert 'id="nav-reason-c">Load the data first.</span>' in html
    assert "nav-foot" not in html and 'class="account-name"' not in html
    assert html.count('name="pk-appearance"') == 3 and "data-nav-toggle" in html
    more = chrome | {
        "help_url": "/admin/help/",
        "account": {"name": "morgan", "initial": "M", "role": "Administrator"},
    }
    html = render_to_string("stewardship/admin-shell.html", {"admin_chrome": more})
    assert '<a href="/admin/help/">Help</a>' in html
    assert '<span class="account-name">morgan</span>' in html
    # The avatar shows the initial _account works out (#2678), as given.
    assert '<span class="avatar" aria-hidden="true">M</span>' in html


def test_the_page_keeps_the_shared_shells_markup_contract():
    """The hooks the shared shell.js reads (UI conventions, "The shell";
    #2627): one data-shell; the skip link, .pk-skip-link, before it and
    leading to main; one menu button whose aria-controls names the sidebar.
    No element keeps Stewardship's old skip-link class."""
    now = datetime(2054, 10, 1, tzinfo=UTC)
    chrome = {"home_url": "/admin/", "sections": []} | dict.fromkeys(
        ("server_now", "idle_deadline", "absolute_deadline"), now
    )
    html = engines["django"].from_string(PAGE).render({"admin_chrome": chrome})
    # The shared checker (one copy for every product; tests/shared_ui).
    assert contract_problems(html) == []
    # Stewardship's own: one skip link, to main; the menu button names the
    # sidebar; no element keeps the old .skip or classic .skip-link class.
    elements = Elements(html).found
    skips = [attrs for _, attrs in elements if "data-skip-link" in attrs]
    assert [attrs["href"] for attrs in skips] == ["#main"]
    (toggle,) = [attrs for _, attrs in elements if "data-nav-toggle" in attrs]
    assert toggle["aria-controls"] == "sidebar"
    classes = {name for _, attrs in elements for name in attrs.get("class", "").split()}
    assert not classes & {"skip", "skip-link"}


@pytest.mark.parametrize("sheet", sorted(CONVERTED_SHEETS))
def test_a_converted_pages_sheet_reads_only_family_tokens(sheet):
    """UI-B-001 and the product layer contract: no colour, no fallback, no
    light-dark() needing one, and no token of its own; only the family's,
    the shell's and the accent's tokens (#2756). The image plate (#2754)
    is the one light-dark() allowed."""
    css = IMAGE_PLATE.sub("", read(STATIC / sheet))
    assert DECLARED.findall(css) == []
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", css)
    assert not re.findall(r"var\(--[\w-]+\s*,", css)
    assert "light-dark(" not in css
    known = {name for name, _ in DECLARED.findall(FAMILY)} | set(NAMES)
    known |= {name for name, _ in DECLARED.findall(SHELL)}
    assert set(re.findall(r"var\(--([\w-]+)\)", css)) <= known


def test_the_converted_pages_sheets_reach_no_shell_part():
    """They draw the page column's partials, never the shell's own parts
    (UI-R-007): no rule names the sidebar, the top bar, the navigation or
    the page-wide notices."""
    for sheet in sorted(CONVERTED_SHEETS):
        names = class_names(read(STATIC / sheet))
        assert not names & {"sidebar", "topbar", "nav", "shell", "page-notices"}


def test_a_converted_page_keeps_its_breadcrumbs_as_the_familys():
    """The way back a classic page showed (UI-R-002) stays on a converted
    one, as the family's .breadcrumb above the heading (#2756)."""
    now = datetime(2054, 10, 1, tzinfo=UTC)
    trail = [{"label": "Home", "url": "/admin/"}, {"label": "Here", "url": None}]
    chrome = {"home_url": "/admin/", "sections": [], "breadcrumbs": trail}
    chrome |= dict.fromkeys(("server_now", "idle_deadline", "absolute_deadline"), now)
    html = engines["django"].from_string(PAGE).render({"admin_chrome": chrome})
    assert '<nav class="breadcrumb" aria-label="Breadcrumb">' in html
    assert html.index('class="breadcrumb"') < html.index("<h1>Test page</h1>")


def test_the_converted_base_draws_the_campaign_setup_stepper():
    """A converted Campaign setup step keeps its stepper (#2776): the base
    includes the stepper under the breadcrumbs and its action row after the
    content, and links the stepper's family sheet only while the stepper
    shows."""
    base = source("admin-page.html")
    crumbs = base.index("stewardship/admin-breadcrumbs.html")
    stepper = base.index("stewardship/campaign-stepper.html")
    content = base.index("{% block content %}")
    actions = base.index("stewardship/campaign-step-actions.html")
    assert crumbs < stepper < base.index('<div class="page-header') < content < actions
    assert (
        '{% if admin_chrome.campaign_wizard %}<link rel="stylesheet" '
        "href=\"{% static 'stewardship/stewardship-stepper.css' %}\">{% endif %}"
    ) in base
