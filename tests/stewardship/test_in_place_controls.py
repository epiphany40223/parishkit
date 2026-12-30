"""Admin controls that act in place (#519): markup the shared mechanism in
ui-v1.js relies on, and the no-script landing every such control keeps."""

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.presence import PRESENCE_SORTING
from parishkit.stewardship.jobs.views import EVENT_SORTING, TASK_SORTING
from parishkit.stewardship.web.contracts import PageWindow
from parishkit.stewardship.web.tables import paginate, window_table

from .test_converted_pages import CONVERTED

TEMPLATES = (
    Path(__file__).parents[2]
    / "src/parishkit/stewardship/accounts/templates/stewardship"
)
NOW = datetime(2026, 9, 10, 12, tzinfo=UTC)
# An opening <a> or <form> tag that opts into the in-place mechanism.
IN_PLACE_TAG = re.compile(r"<(a|form)\b[^>]*\bdata-in-place\b(?!-)[^>]*>")
# The marker that makes an element a region the mechanism can swap.
REGION_MARK = re.compile(r"\bdata-(?:in-place|table)-region\b")


def names_region(text, fragment):
    """Whether ``text`` has an opening tag with ``id="fragment"`` that is
    marked as a region, whichever order the two attributes are written in."""
    tags = re.findall(rf'<[^>]*(?<![\w-])id="{re.escape(fragment)}"[^>]*>', text)
    return any(REGION_MARK.search(tag) for tag in tags)


def test_names_region_accepts_either_attribute_order():
    """The id and the region marker can come in either order, but must share
    one tag, and a plain element with that id is not a region."""
    assert names_region('<div id="t" data-table-region>', "t")
    assert names_region('<section data-in-place-region id="t">', "t")
    assert not names_region('<div id="t"></div><p data-in-place-region>', "t")
    assert not names_region('<div id="other" data-in-place-region>', "t")
    assert not names_region('<div data-id="t" data-in-place-region>', "t")


def test_current_query_keeps_filters_sort_size_and_page():
    """A Refresh link reloads the very page the reader is on."""
    table = paginate(list(range(130)), {"page": "2", "size": "25"}, carry=(("q", "x"),))
    assert table.current_query == "q=x&size=25&page=2"
    assert table.current_query == table.query(table.number)


def test_background_updates_itself_in_place():
    """Background work has no Refresh link (#1586): a hidden periodic
    re-read link names the table region as its fragment (ui-v1.js re-reads
    the address shown, so the filter, sort, size and page are kept), the
    work counts follow it, and a row has no Technical details (#2199)."""
    task = {
        "id": str(UUID(int=1)),
        "type": "source_refresh",
        "name": "Refresh",
        "state": "running",
        "heartbeat_at": NOW.isoformat(),
        "created_at": NOW.isoformat(),
        "progress": {"phase": "", "current": 0, "total": 0},
    }
    table = window_table(
        PageWindow(2, 25),
        [task],
        True,
        carry=[("state", "all")],
        total=(60, False),
        sorting=TASK_SORTING,
        sort="-created",
    )
    page = render_to_string(
        "stewardship/background.html",
        {
            "work": {
                "counts": {"active": 1, "queued": 0, "retry_wait": 0, "abandoned": 0}
            },
            "states": ("nonterminal", "all"),
            "selected_state": "all",
            "table": table,
        },
    )
    assert "Refresh current work" not in page
    link = re.search(r"<a [^>]*data-reread-every[^>]*>", page).group(0)
    assert link == (
        '<a hidden data-in-place data-in-place-quiet data-reread-every="30000" '
        'href="/admin/system/background/#table">'
    )
    assert '<p id="background-counts" data-table-sync>' in page
    assert "<details" not in page.split("<tbody>", 1)[1]


def test_presence_updates_itself_in_place():
    """Families on the form now has no Refresh list link (#1586): a hidden
    periodic re-read link names the table, and the count and time outside
    the table follow it."""
    table = window_table(
        PageWindow(1, 50),
        [],
        False,
        total=(0, False),
        sorting=PRESENCE_SORTING,
        sort="-heartbeat",
    )
    page = render_to_string(
        "stewardship/presence.html",
        {"presence": {"count": 0, "as_of": NOW}, "table": table},
    )
    assert "Refresh list" not in page
    link = re.search(r"<a [^>]*data-reread-every[^>]*>", page).group(0)
    assert link == (
        '<a hidden data-in-place data-in-place-quiet data-reread-every="30000" '
        'href="/admin/mail/presence/#table">'
    )
    assert '<p id="presence-count" data-table-sync>' in page
    assert '<p id="presence-as-of" data-table-sync>' in page


# Fragment templates whose in-place control acts on a region the page
# around them draws: the template's name, and the page templates'. The
# integration status line is also the passive status view live-status-v1.js
# reads, whose answer never holds the page's regions.
HOSTED = {
    "integration-summary.html": ("integration-settings.html",),
    # Off-site backups' settled access check (#519): its follow-up re-reads
    # the settings page's status line.
    "backup-status-lines.html": ("integration-settings.html",),
    # Refresh from ParishSoft shows the run it requested (#521).
    "background-task-status.html": ("background-task.html", "source-refresh.html"),
    # The roster tick (#528) on the request page; Ministry requests
    # marks through its review worklist (#1687).
    "roster-tick.html": ("ministry-followup.html",),
    # By Ministry's count links on Ministry requests apply their filters to
    # the review worklist's table region, which the shared component draws
    # (#1684).
    "ministry-counts.html": ("components/review-worklist.html",),
    # Past campaigns' review region (#1018): Apply sits inside it.
    "past-campaigns-review.html": ("past-campaigns.html",),
    # The held-email table by send (#757): the Restore review page draws it
    # in its default region, Held emails in its own (region_id).
    "held-email-groups.html": ("restore-review.html", "held-emails.html"),
    # A setup test page's live status region (#1354), whose follow-up re-reads
    # the panel each test page draws around it.
    "setup-test-status.html": ("setup-mail.html", "setup-notification.html"),
    # A binary choice (#1535): every page that draws the shared segmented
    # pair names the region its links refresh (region_id, required).
    "segmented-choice.html": tuple(
        path.name
        for path in sorted(TEMPLATES.glob("*.html"))
        if "components/segmented-choice.html" in path.read_text()
    ),
}


def test_every_in_place_control_names_its_region_as_a_fragment():
    """The fragment is required: without script (or when the fetch fails) the
    ordinary load must land on the region, not at the top, and the script
    finds the region by it. So every data-in-place link or form ends its href
    or action in a #fragment that names a region (data-in-place-region or
    data-table-region, literally or as {{ table.anchor }}) in the same
    template, or, for a fragment template listed in HOSTED, in the page
    template that draws it around the control. A hosted fragment template
    may name its region ``{{ region_id|default:'…' }}``: each include's
    region is then the region_id it passes (Refresh from ParishSoft's run,
    #521; the held-email groups, #757), else the default. Without a default
    (``{{ region_id }}``, a binary choice's segments, #1535) every include
    must pass one.
    The earlier data-region-link name is gone."""
    found = 0
    for path in sorted(TEMPLATES.rglob("*.html")):
        text = path.read_text()
        assert "data-region-link" not in text, path.name
        for tag in IN_PLACE_TAG.finditer(text):
            found += 1
            target = re.search(r'\b(?:href|action)="([^"]*)"', tag.group(0))
            assert target and "#" in target.group(1), (path.name, tag.group(0))
            fragment = target.group(1).split("#", 1)[1]
            hosts = (
                [(TEMPLATES / name).read_text() for name in HOSTED[path.name]]
                if (path.name in HOSTED)
                else [text]
            )
            named = re.fullmatch(
                r"\{\{ region_id(?:\|default:'([\w-]+)')? \}\}", fragment
            )
            for host in hosts:
                if named is None:
                    # A shared partial (Take a backup now's button) may hold a
                    # form whose region the page including it names.
                    assert names_region(host, fragment) or included_in_region(
                        path, fragment
                    ), (path.name, fragment)
                    continue
                assert path.name in HOSTED, path.name
                # Each include of the fragment names the region_id it
                # passes, or else the default. Either quote may delimit the
                # included name, and a shared component sits under
                # components/ (the held-email table, #757).
                includes = [
                    tag.group(0)
                    for tag in re.finditer(
                        r"\{% include (['\"])stewardship/(?:components/)?"
                        rf"{re.escape(path.name)}\1[^%]*%\}}",
                        host,
                    )
                ]
                assert includes, (path.name, "never included")
                for include in includes:
                    passed = re.search(r"\bregion_id=([\"'])([\w-]+)\1", include)
                    region = passed.group(2) if passed else named.group(1)
                    assert region, (path.name, include)
                    # A shared table's region is drawn with its anchor,
                    # "table" for a table with no prefix (the directory's
                    # and the roster's binary choices, #1535).
                    assert names_region(host, region) or (
                        region == "table" and names_region(host, "{{ table.anchor }}")
                    ), (path.name, region)
    assert found >= 8


def test_a_settled_send_is_said_once_on_each_page():
    """The shared outcome line takes focus on Held emails, whose send button
    is then unavailable, and is no live region there (#3117). On Restore
    review focus returns to "Check again…": the find's and the confirm's
    forms name the found or settled line, whose words the page's live region
    says, so the line itself has no role (UI-R-010, #3360)."""
    outcome = "stewardship/components/restore-review-outcome.html"
    step = {"settled": 12}
    held = render_to_string(outcome, {"step": step, "after_release": True})
    assert (
        '<p class="notice" data-pk-outcome="saved" data-restore-settled '
        'tabindex="-1" data-in-place-focus>' in held
    )
    assert "role=" not in held
    review = render_to_string(outcome, {"step": step})
    saved = 'data-pk-outcome="saved"'
    assert f'{saved} data-restore-settled id="restore-outcome">' in review
    listed = render_to_string(outcome, {"step": {"listed": 52}})
    assert f'{saved} data-restore-listed id="restore-outcome">' in listed
    # Nothing more found changed nothing, so pk-admin's outcome is none.
    assert saved not in render_to_string(outcome, {"step": {"listed": 0}})
    assert "role=" not in review + listed
    # Each page's include, and the forms that go with it.
    include = f'{{% include "{outcome}" with after_release=True %}}'
    assert include in (TEMPLATES / "held-emails.html").read_text()
    restore = (TEMPLATES / "restore-review.html").read_text()
    assert include not in restore
    find = restore[restore.index('data-in-place="restore-list"') :]
    assert find.index('data-in-place-message-from="restore-outcome"') < find.index(">")
    groups = (TEMPLATES / "components/held-email-groups.html").read_text()
    confirm = groups[groups.index('data-in-place="restore-group-confirm"') :]
    assert (
        "{% if after_release %}data-in-place-spoken{% else %}"
        "data-in-place-message=\"{% translate 'Held emails settled.' %}\" "
        'data-in-place-message-from="restore-outcome"{% endif %}' in confirm
    )


def test_held_emails_draws_the_outcome_with_no_send_listed():
    """A step refused once no send is left (its send gone) still draws its
    reason, which takes focus, rather than nothing (#3360). The browser test
    (test_held_emails.py) runs it; here, the include is outside the branch
    that lists the sends."""
    page = (TEMPLATES / "held-emails.html").read_text()
    region = page[page.index('id="held-emails"') : page.index("</section>")]
    include = (
        '{% include "stewardship/components/restore-review-outcome.html" '
        "with after_release=True %}"
    )
    assert region.count(include) == 1
    # Straight after the {% endif %} that closes {% if not held.groups %},
    # the region's last tag before its </section>.
    assert region.rstrip().endswith("{% endif %}" + include)


# Where a focus marker stands in a template: the HTML tag or {% button %}
# tag around it. A Django tag inside an HTML tag's attributes (an
# {% if %}) holds no ">" that ends the HTML tag.
FOCUS_MARKERS = re.compile(r"\bdata-in-place-(?:refusal-)?focus\b")
DJANGO_TAG = re.compile(r"\{%.*?%\}|\{\{.*?\}\}|\{#.*?#\}", re.S)
# Elements that take focus with no tabindex (an <a> only with an href).
FOCUSABLE = {"button", "input", "select", "textarea"}
# An href attribute itself, not data-href or another name ending in it.
HREF = re.compile(r"(?<![\w-])href=")
# What makes an element a live region.
LIVE_REGION = re.compile(r'(?<![\w-])(?:role="(?:status|alert|log)"|aria-live=)')


def blank_django_tags(text):
    """``text`` with each Django tag's text replaced by as many spaces, so a
    ">" inside one never ends an HTML tag and offsets stay the same."""
    return DJANGO_TAG.sub(lambda match: " " * len(match.group()), text)


def focus_marked_tags(text):
    """Each tag in template ``text`` that carries a focus marker, as
    ``(name, tag text up to the marker, the whole tag)``; comments are left
    out. Markers set in Python (a widget's attrs, such as Hosted files'
    file input) are not seen: a known limit of this scan."""
    text = re.sub(r"\{% comment %\}.*?\{% endcomment %\}", "", text, flags=re.S)
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    blank = blank_django_tags(text)
    found = []
    for marker in FOCUS_MARKERS.finditer(text):
        before = text[: marker.start()]
        html = max(before.rfind("<"), 0)
        django = before.rfind("{%")
        if django > html and "%}" not in before[django:]:
            # Inside a template tag: the shared {% button %} draws a <button>.
            name = re.match(r"\{%\s*(\w+)", before[django:]).group(1)
            end = text.index("%}", marker.end()) + 2
            found.append((name, before[django:], text[django:end]))
            continue
        opening = before[html:]
        name = re.match(r"<([a-zA-Z][\w-]*)", opening)
        assert name and ">" not in blank[html : marker.start()], opening[-200:]
        end = blank.index(">", marker.end()) + 1
        found.append((name.group(1).lower(), opening, text[html:end]))
    return found


def test_focus_marked_tags_reads_html_and_button_tags():
    """The scan finds the tag a marker sits in, past an {% if %} inside the
    tag, and the shared button tag."""
    assert focus_marked_tags('<h3 tabindex="-1" data-in-place-focus>x</h3>') == [
        ("h3", '<h3 tabindex="-1" ', '<h3 tabindex="-1" data-in-place-focus>')
    ]
    tags = focus_marked_tags(
        '<p{% if a %} id="n" tabindex="-1" data-in-place-focus{% endif %}'
        ' data-x="{{ b|default:\'>\' }}" role="status">'
        '{% button type="submit" data-in-place-focus %}Go{% endbutton %}'
        "{# data-in-place-focus #}"
    )
    assert [name for name, _, _ in tags] == ["p", "button"]
    # The whole tag runs past a ">" inside a Django tag to its own end.
    assert tags[0][2].endswith('role="status">')
    assert tags[1][2] == '{% button type="submit" data-in-place-focus %}'
    assert HREF.search('<a href="/x" ') and not HREF.search('<a data-href="/x" ')
    assert LIVE_REGION.search('<p role="status" ') and LIVE_REGION.search(
        '<p aria-live="polite" '
    )
    assert not LIVE_REGION.search('<p data-role="status" role="region" ')


def test_every_focus_target_can_take_focus():
    """ui-v1.js moves focus to an element marked data-in-place-focus (after
    a success) or data-in-place-refusal-focus (a refusal's reason, #3119).
    Each is a control, or has tabindex="-1" in the very condition that marks
    it; otherwise focus() does nothing and focus falls to the page's body,
    as it did on a held-email preview's heading (#3360, UI-A-005). None is
    also a live region: focus reads it, so a role would say it a second
    time (UI-R-025)."""
    root = Path(__file__).parents[2] / "src/parishkit"
    checked = 0
    for path in sorted(root.rglob("templates/**/*.html")):
        for name, tag, whole in focus_marked_tags(path.read_text(encoding="utf-8")):
            checked += 1
            assert not LIVE_REGION.search(whole), (path.name, whole[-200:])
            if name in FOCUSABLE or (name == "a" and HREF.search(whole)):
                continue
            # The tabindex just before the marker, so one condition holds both.
            assert re.search(r'tabindex="-1"\s*$', tag), (path.name, name, tag[-160:])
    assert checked >= 20


def included_in_region(path, fragment):
    """Whether every template that includes ``path`` names ``fragment``.

    A shared partial (System health's Take a backup now button, ADM-13) can
    hold an in-place form whose region is defined by the page including it;
    at least one includer must name the region, and every includer must
    either name it or be a polled fragment that carries the partial only as
    a template[data-live-mirror] copy for that page: with every such
    <template> element removed, the includer no longer names the partial.
    An includer that is itself a partial counts as naming the region when
    it is, in turn, included in it (Accept this change once's button, inside
    its offer, inside #accept-change).
    """
    name = f"stewardship/{path.name}"
    includers = [
        (other, other.read_text())
        for other in TEMPLATES.rglob("*.html")
        if other != path and name in other.read_text()
    ]
    mirrors = re.compile(r"<template\b[^>]*\bdata-live-mirror=.*?</template>", re.S)

    def names(other, text):
        """The includer names the region, or sits inside one that does."""
        return names_region(text, fragment) or included_in_region(other, fragment)

    return any(names(other, text) for other, text in includers) and all(
        names(other, text) or name not in mirrors.sub("", text)
        for other, text in includers
    )


def region_body(text, region):
    """The template text inside the div region ``region``, up to the </div>
    that closes it, counting the divs nested inside it."""
    start = re.search(rf'<div id="{region}" data-in-place-region[^>]*>', text).end()
    depth = 1
    for tag in re.finditer(r"<(/?)div\b", text[start:]):
        depth += -1 if tag.group(1) else 1
        if depth == 0:
            return text[start : start + tag.start()]
    raise AssertionError(f"{region} is never closed")


def test_follow_up_saves_are_in_place():
    """Save follow-up on a Ministry follow-up request saves in place (#519
    PR 2): its form is a data-in-place POST whose action lands on the
    request's panel, which holds the form and its history, with a key to
    refocus the fresh Save button and the message the live region reads. It
    waits for its prerequisites before Save. (An information request has no
    form since it moved to the review worklist, #1685.)"""
    for name, region, key in (
        ("ministry-followup.html", "followup-item", "followup-save"),
    ):
        text = (TEMPLATES / name).read_text()
        form = re.search(r'<form [^>]*method="post"[^>]*_update[^>]*>', text).group(0)
        assert f'#{region}" ' in form, name
        assert f'data-in-place="{key}"' in form, name
        assert "data-in-place-message=\"{% translate 'Follow-up saved.' %}\"" in form
        assert "data-require-complete" in form, name
        assert names_region(text, region), name
        # The panel holds the form and the history below it.
        panel = region_body(text, region)
        assert form in panel and "history pages" in panel, name


def test_family_test_check_and_send_are_in_place():
    """Try this email as real Families acts in place (#519 PR 7c, #3227).

    The check (Add and Remove post the hidden list's form) is quiet and
    redraws only the chosen list, the count and Send's footer, so the Add a
    Family search, its results and focus stay. Send and Try more Families
    land on the step's region and redraw every region, since the step
    changes: Send's requested notice takes focus, which reads it, the only
    announcement (data-in-place-spoken, no role; #3117, #3360). The tests
    update by themselves; there is no Refresh link (#1586)."""
    text = (TEMPLATES / "campaign-mail-families.html").read_text()
    for region in (
        "family-test-review",
        "family-test-count",
        "family-test-chosen",
        "family-test-footer",
        "family-test-next",
    ):
        assert names_region(text, region), region
    step = region_body(text, "family-test-review")
    check = re.search(r'<form [^>]*data-in-place="family-test-check"[^>]*>', text)[0]
    assert 'action="{{ refresh_url }}#family-test-chosen"' in check
    assert "data-in-place-quiet" in check and "data-in-place-read" in check
    assert 'data-in-place-only="family-test-count family-test-footer"' in check
    assert check in region_body(text, "family-test-chosen")
    # The search sits outside every region a check redraws.
    search = text.index("data-find-family-pick=")
    assert text.index('id="family-test-count"') < search
    assert search < text.index('<div id="family-test-chosen"')
    send = re.search(r'<form [^>]*data-in-place="family-test-send"[^>]*>', text)[0]
    more = re.search(r'<form [^>]*data-in-place="family-test-more"[^>]*>', text)[0]
    for form in (send, more):
        assert 'action="{{ refresh_url }}#family-test-review"' in form
        assert "data-in-place-only" not in form
    assert send in region_body(text, "family-test-footer")
    assert more in region_body(text, "family-test-next")
    assert "data-in-place-spoken" in send and "data-in-place-message" not in send
    assert (
        '<div class="notice notice-info" id="family-test-sent" tabindex="-1" '
        "data-in-place-focus>" in step
    )
    assert "family-test-available" in step
    assert "Refresh status" not in text


def test_campaign_test_send_is_in_place_and_live():
    """A paused live campaign's Send sample test posts in place (#519): its form
    sits in the notices' region, with its reserved status line (UI-R-010), and
    lands on Sample tests sent, whose heading takes focus. The list is a live
    status region, pending while a test is on its way, whose settled copy carries
    a quiet follow-up that re-reads the form's region alone. The manual Refresh
    test results link is gone."""
    text = (TEMPLATES / "campaign-mail-sample.html").read_text()
    form = re.search(r'<form [^>]*data-in-place="campaign-test-send"[^>]*>', text)
    assert 'action="#campaign-tests"' in form.group(0)
    assert "data-in-place-message=\"{% translate 'Sample test requested.' %}\"" in (
        form.group(0)
    )
    send = region_body(text, "campaign-test-send")
    assert form.group(0) in send
    # The pending sentence is on the status line, never above Send (#3227).
    assert "campaign-test-pending" not in send
    assert '<p class="status-line" id="campaign-test-status">' in send
    results = region_body(text, "campaign-tests")
    assert 'tabindex="-1" data-in-place-focus>{% translate "Sample tests sent" %}' in (
        results
    )
    assert 'data-in-place-only=""' in followed(results)
    assert "Refresh test results" not in text


def followed(results, waiting="pending"):
    """Check that a list of tests follows itself, and return its follow-up link.
    ``waiting`` is what the list waits for."""
    status = re.search(r'<div [^>]*data-live-status="campaign-tests"[^>]*>', results)
    assert (
        f"{{% if {waiting} %}} data-live-pending data-live-running{{% endif %}}"
        in status.group(0)
    )
    assert '{% if page_url %} data-live-url="{{ page_url }}"{% endif %}' in (
        status.group(0)
    )
    follow = re.search(r"<a hidden data-live-follow[^>]*>", results).group(0)
    assert "data-in-place data-in-place-quiet data-in-place-only" in follow
    assert 'href="{{ page_url }}#campaign-test-send"' in follow
    return follow


def test_a_testing_drafts_tests_settle_in_place():
    """Preview and test email's list of tests follows itself, for a leader who comes
    back from sending one (#4168). The settled re-read also redraws the go-live badge
    (#3227) and Campaign setup's stepper and action row, so the first accepted
    test shows Done for go-live and Continue (#1583)."""
    text = (TEMPLATES / "campaign-mail.html").read_text()
    # The go-live badge is a span region in the panel's header.
    badge = text[text.index('<span id="campaign-test-go-live" data-in-place-region>') :]
    assert "go-live-test-badge.html" in badge[: badge.index("</div>")]
    assert (
        'data-in-place-only="campaign-test-go-live campaign-stepper '
        'campaign-step-actions"'
        in followed(region_body(text, "campaign-tests"), "watched")
    )
    assert "Choose Families to try" in region_body(text, "campaign-test-send")
    assert "live-status-v1.js" in text
    # The Families page has the stepper too, whose step is then marked done.
    families = (TEMPLATES / "campaign-mail-families.html").read_text()
    follow = re.search(r"<a hidden data-live-follow[^>]*>", families).group(0)
    assert 'href="{{ refresh_url }}#family-test-next"' in follow
    assert "data-in-place-quiet" in follow
    assert 'data-in-place-only="campaign-stepper"' in follow


def test_backup_test_access_is_in_place():
    """Off-site backups' Test access posts in place (#519): only the backup
    page's settings form is data-in-place, naming the region at the top,
    where a refused one's error summary goes, and Test access is no Review
    (data-review-skip), while Save opens the review dialog (#750). The
    check's status line is under the form, with its room kept (#4219), and
    the settled check's follow-up re-reads it in place instead of reloading
    the page."""
    text = (TEMPLATES / "integration-settings.html").read_text()
    form = re.search(r'<form method="post"[^>]*id="integration-form"[^>]*>', text)
    assert (
        "{% if target == 'backup' %} action=\"{{ page_url }}#integration-offsite\" "
        'data-in-place="backup-test"'
    ) in form.group(0)
    assert 'data-review-open="integration-review"' in form.group(0)
    assert names_region(text, "integration-offsite")
    line = (
        '<div id="integration-status"{% if probe or workspace_configured and not '
        'drive_in_local %} class="backup-check"{% endif %} data-in-place-region>'
    )
    assert text.index('<div id="integration-offsite"') < form.start()
    assert form.end() < text.index(line) < text.index('id="integration-remove"')
    test = re.search(
        r'\{% button type="submit" name="action" value="test"[^%]*%\}', text
    ).group(0)
    assert "data-review-skip" in test
    save = re.search(
        r'\{% button type="submit" name="action" value="preview"[^%]*%\}', text
    )
    assert "data-in-place-native" not in save.group(0)
    lines = (TEMPLATES / "backup-status-lines.html").read_text()
    follow = re.search(r"<a hidden data-live-follow[^>]*>", lines).group(0)
    assert "data-in-place data-in-place-quiet" in follow
    assert 'href="{{ follow_url }}#integration-status"' in follow


# The history and report pagers (#519 PR 6): template, region, whether the
# pager pages only its own region (data-in-place-only), and its two keys.
PAGERS = (
    ("delivery.html", "delivery-history", False, ("page-previous", "page-next")),
    (
        "delivery.html",
        "delivery-evidence",
        False,
        ("evidence-previous", "evidence-next"),
    ),
    (
        "information.html",
        "information-history",
        True,
        ("history-newer", "history-older"),
    ),
    (
        "ministry-followup.html",
        "followup-history",
        True,
        ("history-newer", "history-older"),
    ),
    ("weekly-digest.html", "weekly-report-page", False, ("page-previous", "page-next")),
)


def test_history_pagers_act_in_place():
    """Each pager's two links land on their region, hand focus to each other
    when one is gone from the fresh page, and say what they did. A follow-up
    history sits inside its item's panel and pages only itself, so the Save
    form, which stays outside the history, keeps what the reader typed."""
    for name, region, only, keys in PAGERS:
        text = (TEMPLATES / name).read_text()
        assert names_region(text, region), name
        for key, other in (keys, keys[::-1]):
            link = re.search(rf'<a [^>]*data-in-place="{key}"[^>]*>', text).group(0)
            assert f'#{region}" ' in link, (name, key)
            assert f'data-in-place-fallback="{other}"' in link, (name, key)
            assert "data-in-place-message=" in link, (name, key)
            assert ("data-in-place-only" in link) == only, (name, key)
        if only:
            panel = (
                "information-item" if name == "information.html" else "followup-item"
            )
            body = region_body(text, panel)
            assert names_region(body, region), name
            assert "<form" not in region_body(text, region), name


def test_delivery_resolution_forms_stay_outside_the_history():
    """Paging a delivery's history never replaces a resolution form, so
    evidence the reader is typing survives it."""
    text = (TEMPLATES / "delivery.html").read_text()
    history = region_body(text, "delivery-history")
    assert "<form" not in history and "Attempt history" in history
    # The Admin evidence, below the forms (#1015), is a region of its own
    # that the same pagers refresh.
    evidence = region_body(text, "delivery-evidence")
    assert "<form" not in evidence and "Admin evidence and decisions" in evidence


def test_log_cross_links_filter_in_place():
    """System logs' related-entries, same-actor, same-subject (#536) and
    same-campaign (#519 PR 3) icons filter in place: each is a data-in-place POST
    that only reads (never a save), sets the filter form's visible fields
    from the answer, says what it showed, lands on the table, and has a
    button id unique to its entry so focus can return to it."""
    text = (TEMPLATES / "logs.html").read_text()
    forms = re.findall(
        r'<form method="post" action="\{% url \'admin:logs\' %\}#[^>]*>', text
    )
    assert len(forms) == 4
    for form in forms:
        assert '#{{ table.anchor }}"' in form
        for mark in ("data-in-place ", "data-in-place-read", "data-in-place-filters"):
            assert mark in form, (mark, form)
        assert "data-in-place-message=" in form
    # Each is a shared {% button %} icon (#1065), which takes its id as one
    # value, so the template builds the log-<icon>-<id> stem first.
    assert '{% with base="log-"|add:icon|add:"-"|add:row_id %}' in text
    for kind in ("related", "actor", "subject", "campaign"):
        assert f'{{% button type="submit" id=base|add:"-{kind}"' in text
    assert '<details id="log-identifier-filters"' in text


def test_acknowledgements_act_in_place():
    """The critical-problems banner and Home's security events acknowledge in
    place (#519 PR 4). Each region is drawn even when empty, so the answer
    after the last acknowledgement still carries it. The banner's server
    answers with Home from any page, so its form takes the banner from any
    page's answer (data-in-place-anywhere)."""
    banners = (TEMPLATES / "admin-banners.html").read_text()
    assert re.search(
        r'\{% if admin_chrome\.admin %\}<div id="critical-events" '
        r"data-in-place-region data-admin-chrome>"
        r"\{% if admin_chrome\.critical_count %\}",
        banners,
    )
    form = re.search(r"<form [^>]*critical_events_acknowledge[^>]*>", banners).group(0)
    assert '#critical-events" ' in form
    assert 'data-in-place="critical-acknowledge"' in form
    assert "data-in-place-anywhere" in form and "data-in-place-message=" in form
    # The region's content, both buttons and the general System health link
    # (kept unless every group links its tile, #2678) included, is all
    # inside the region the answer replaces, so either form of the notice
    # is swapped whole.
    region = banners.split('<div id="critical-events"', 1)[1]
    region = region.split("</div>{% endif %}")[0]
    assert region.count("<form ") == 2
    general = "{% if not admin_chrome.critical_tiled %}<p><a href="
    assert general + "\"{% url 'admin:system_health' %}\">" in region
    home = (TEMPLATES / "home.html").read_text()
    assert re.search(
        r'<div id="security-events" data-in-place-region>'
        r"\{% if dashboard\.security_events %\}",
        home,
    )
    form = re.search(r"<form [^>]*security_event_acknowledge[^>]*>", home).group(0)
    assert '#security-events" ' in form
    assert 'data-in-place="security-acknowledge-{{ event.id }}"' in form
    assert "data-in-place-anywhere" not in form


def test_response_dashboard_choices_apply_in_place():
    """The Response dashboard (#1537) is one region holding every panel, the
    report options (its zone) and its one binary choice (#519 PR 5, #1535):
    Families counted lands on it (#2324; the site's mode replaced Responses
    shown), so every answer redraws the page's links with the view now
    shown, and its spinner shows while the read is under way. The daily
    table keeps its own region inside the chart panel, and no form opts out
    of the in-place filter path any more. No Apply button is left."""
    text = (TEMPLATES / "response-dashboard.html").read_text()
    region = re.search(r'<div id="response-dashboard"[^>]*>', text).group(0)
    assert names_region(text, "response-dashboard")
    assert "data-report-options" in region and "data-report-zone" in region
    choices = re.findall(
        r"\{% include \"stewardship/components/segmented-choice\.html\""
        r"[^%]*%\}",
        text,
    )
    assert len(choices) == 1
    assert all('region_id="response-dashboard"' in choice for choice in choices)
    keys = " ".join(choices)
    for key in ("scope-historical", "scope-current"):
        assert f'_key="{key}"' in keys, key
    assert "spinner=True" in keys and "mode-" not in text
    assert "Apply report options" not in text and '<select id="scope"' not in text
    chart = text.split('id="participation-chart"', 1)[1]
    assert "data-table-region" in chart.split('id="participation-export"', 1)[0]
    for path in TEMPLATES.rglob("*.html"):
        assert "data-filter-reload" not in path.read_text(), path.name


def test_live_status_pages_update_themselves_and_dismiss_in_place():
    """The live-status pages have no Refresh link (#1586): each region still
    wraps the page's live-status element, so an in-place answer (Send, a
    Retry) brings a fresh one live-status-v1.js watches. An integration's
    Dismiss acts in place (#519 PR 7a)."""
    for name, region in (
        ("mail-queue.html", "mail-queue"),
        ("campaign-mail-families.html", "family-tests"),
    ):
        text = (TEMPLATES / name).read_text()
        assert 'data-in-place="refresh"' not in text, name
        body = text.split(f'<div id="{region}" data-in-place-region>', 1)[1]
        # The live-status element is in the region or in the status template
        # it includes (the Mail queue's, which the polled fragment also draws).
        assert "data-live-status" in body or "-status.html" in body, name
    settings = (TEMPLATES / "integration-settings.html").read_text()
    assert '<div id="integration-status" data-in-place-region>' in settings
    summary = (TEMPLATES / "integration-summary.html").read_text()
    form = re.search(r"<form [^>]*dismiss_credential_result[^>]*>", summary).group(0)
    assert '#integration-status" ' in form and 'data-in-place="dismiss"' in form


def test_remaining_live_status_pages_update_themselves():
    """Background task, Change status and the report export page have no
    Refresh link (#1586); each region wraps the page's live-status element,
    so live-status-v1.js watches the one an in-place answer brings. The
    export page's Retry and Cancel no longer hand focus to a Refresh link.
    Its campaign-work notice is a region of its own, drawn even when
    empty, so it comes and goes with the buttons it explains."""
    for name, region in (
        ("background-task.html", "task-status"),
        ("configuration-request.html", "change-status"),
        ("report-export.html", "export-status"),
    ):
        text = (TEMPLATES / name).read_text()
        assert 'data-in-place="refresh"' not in text, name
        assert 'data-in-place-fallback="refresh"' not in text, name
        head = text.split(f'<div id="{region}" data-in-place-region>', 1)[1]
        head = head.split("</div>", 1)[0]
        # The region holds the live-status element itself, or only the
        # include that draws it.
        assert "data-live-status" in head or re.fullmatch(
            r"\{% include 'stewardship/[\w-]+-status\.html' %\}", head
        ), name
        if name.startswith("report-"):
            # The export page is converted (#2761): the lock is a family
            # warning notice.
            assert (
                '<div id="export-lock" data-in-place-region>{% if not mutable %}'
                '<p class="notice notice-warning" id="export-locked">'
            ) in text, name


def test_task_page_regions_survive_its_quiet_refresh():
    """The task page has no Refresh task link (#1586); when its task ends it
    re-reads its own address quietly (#869). The latest retry is a region.
    The page has no Technical details (#2199)."""
    events = [
        {
            "version": 1,
            "at": NOW.isoformat(),
            "action": "created",
            "state": "queued",
            "progress": {"phase": "", "current": 0, "total": 0},
            "phase_text": "",
        }
    ]
    history = window_table(
        PageWindow(2, 20),
        events,
        False,
        total=(30, False),
        sorting=EVENT_SORTING,
        sort="-version",
    )
    task = {
        "id": UUID(int=5),
        "name": "Refresh",
        "type": "source_refresh",
        "state": "running",
        "active": True,
        "attempt": 1,
        "retry_sequence": 0,
        "created_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(),
        "progress": {"phase": "", "current": 0, "total": 0},
    }
    page = render_to_string(
        "stewardship/background-task.html",
        {"task": task, "work": {"events": events}, "history": history},
    )
    assert "Refresh task" not in page and 'id="task-refresh"' not in page
    assert '<div id="task-latest" data-in-place-region>' in page
    assert "<details" not in page and "data-live-mirror" not in page


def test_change_status_never_follows_back_to_a_settings_page():
    """The in-place settings panel of #532 is retired (#1429): every editor
    reviews in the review dialog (#750), which follows Change status itself,
    so the status draws no follow-up back to the page."""
    text = (TEMPLATES / "configuration-request-status.html").read_text()
    assert "data-live-follow" not in text and "follow_url" not in text
    assert not (TEMPLATES / "settings-review.html").exists()


def test_review_button_hint_follows_it_and_keeps_its_space():
    """The hint sits right after Review changes, idle (hidden by visibility,
    so it keeps its space) until the page script shows it; a page can word
    it for its own form."""
    html = render_to_string("stewardship/components/review-changes-button.html", {})
    button, hint = re.fullmatch(
        r"\s*(<button\b[^>]*>.*?</button>)\s*(<span\b[^>]*>.*?</span>)\s*", html, re.S
    ).groups()
    assert 'type="submit"' in button and "Review changes" in button
    # Firefox would otherwise bring the script's disabled back on a reload.
    assert 'autocomplete="off"' in button
    # ui-v1.js names the hint after its form, so two forms never share an id.
    assert " id=" not in hint
    assert "data-unchanged-hint" in hint and "data-idle" in hint
    assert "Change a setting to review it." in hint
    worded = render_to_string(
        "stewardship/components/review-changes-button.html",
        {"hint": "Change an option to review it."},
    )
    assert "Change an option to review it." in worded
    assert "Change a setting" not in worded
    # The Admin pages' shared parts (the classic sheet's copy went, #3076).
    css = (
        TEMPLATES.parents[1] / "static/stewardship/stewardship-parts.css"
    ).read_text()
    assert ".unchanged-hint[data-idle] { visibility: hidden; }" in css


def test_a_keep_height_region_is_a_flow_root():
    """ui-v1.js's heldHeight (and live-status-v1.js's copy) measure a
    data-keep-height region's own box, so its children's margins must stay
    inside it (#736). The classic sheet did that until #3076; now the Admin
    pages' shared parts do, and drop the edge children's outer margins so
    the page draws as it did with the margins collapsing through."""
    css = (
        TEMPLATES.parents[1] / "static/stewardship/stewardship-parts.css"
    ).read_text()
    assert "[data-keep-height] { display: flow-root; }" in css
    assert "[data-keep-height] > :last-child { margin-bottom: 0; }" in css
    # Every page with such a region is on the Admin base, which links that
    # sheet (test_converted_pages.py).
    keepers = {
        path.relative_to(TEMPLATES).as_posix()
        for path in TEMPLATES.rglob("*.html")
        if "data-keep-height" in path.read_text()
    }
    assert keepers and keepers <= set(CONVERTED)


# A form's opening tag in a template, whose attributes may hold template
# tags and variables (a "%}" is not the tag's end).
FORM_TAG = r'<form id="settings-form"(?:[^>{]|\{[^}]*\})*>'


def test_share_options_review_in_the_dialog():
    """Share options say "option", not "setting", in the hint after its
    Save button (#921); its form opens the shared review dialog
    (#750) from a region redrawn from the page's address once a change is
    applied, and the page draws no in-place review region."""
    text = (TEMPLATES / "share-settings.html").read_text()
    form = re.search(FORM_TAG, text).group(0)
    assert 'data-require-change="base_digest"' in form
    assert 'data-review-open="share-review"' in form
    # Inside the campaign wizard the form saves directly instead (#1404 PR 4).
    assert "{% if wizard.direct %}data-direct-save" in form
    assert "data-in-place" not in form
    assert 'data-refresh-url="{{ refresh_url }}"' in text
    assert "settings-review" not in text
    assert 'dialog_id="share-review"' in text and "review=True" in text
    # A compact review (#1356): the button says Save, the dialog asks the
    # question and its lines describe it.
    assert 'translate "Change an option to save it." as option_hint' in text
    assert (
        'review-changes-button.html\' with describedby="share-complete-hint" '
        "hint=option_hint label=save_label"
    ) in text
    assert 'translate "Save" as save_label' in text
    assert 'translate "Save the share options?" as review_title' in text
    assert 'describedby="share-review-summary" %}' in text


def test_the_workgroup_confirms_in_the_dialog():
    """No-reminders WorkGroup's form carries the action's own label, Save,
    and its hint (#1356); it opens the shared review dialog, described by
    its confirmation's sentence, from a region redrawn from the page's
    address once a change is applied, and the page draws no in-place review
    region."""
    text = (TEMPLATES / "reminder-workgroup.html").read_text()
    form = re.search(r'<form id="settings-form"[^>]*>', text).group(0)
    assert 'data-require-change="base_digest"' in form
    assert 'data-review-open="workgroup-review"' in form
    assert "data-in-place" not in form
    assert 'data-refresh-url="{{ refresh_url }}"' in text
    assert "settings-review" not in text
    assert 'dialog_id="workgroup-review"' in text and "review=True" in text
    assert 'describedby="workgroup-review-summary"' in text
    assert "with hint=name_hint label=save_label" in text
    button = render_to_string(
        "stewardship/components/review-changes-button.html", {"label": "Save"}
    )
    assert ">Save</button>" in button and "Review changes" not in button
    fragment = render_to_string(
        "stewardship/reminder-workgroup-review.html",
        {"review": {"clears": False, "preview": "signed"}},
    )
    assert 'data-review-done="No-reminders WorkGroup changed."' in fragment
    assert '<p id="workgroup-review-summary">From the next ParishSoft refresh' in (
        fragment
    )
    assert 'name="preview" value="signed" data-review-preview' in fragment
    assert "Current" not in fragment and "New WorkGroup" not in fragment
    cleared = render_to_string(
        "stewardship/reminder-workgroup-review.html",
        {"review": {"clears": True, "preview": "signed"}},
    )
    assert "gets the later Reminders again" in cleared
    # Correcting a wrong name makes up for no Reminder (#4372).
    assert "A Reminder already skipped is not sent later." in cleared


@pytest.mark.parametrize(
    ("found", "families", "said"),
    [
        (True, [1, 2], " It found 2 Families in it."),
        (True, [1], " It found 1 Family in it."),
        (True, [], " It found 0 Families in it."),
        # The Families are then those kept from the name before.
        (False, [1, 2], ""),
    ],
)
def test_the_workgroup_review_says_how_many_families_it_holds(found, families, said):
    """When the newest refresh knows, a wrong name shows before Apply (#4372)."""
    html = render_to_string(
        "stewardship/reminder-workgroup-review.html",
        {
            "review": {"clears": False, "after": "Staff", "preview": "signed"},
            "recorded": {"name": "Staff", "found": found, "family_duids": families},
        },
    )
    assert f"get no Reminder emails.{said}</p>" in html


@pytest.mark.parametrize(
    ("after", "recorded", "first", "second"),
    [
        ("Staff", {"name": "Staff"}, "The newest ParishSoft refresh already", None),
        ("Staff", {"name": "Other"}, "From the next ParishSoft refresh", "The change"),
        ("Staff", None, "From the next ParishSoft refresh", "The change"),
        (None, {"name": "Staff"}, "Every campaign Family", "Turning it off"),
        (None, None, "Every campaign Family", "Turning it off"),
    ],
)
def test_the_workgroup_review_says_one_time_only(after, recorded, first, second):
    """When the newest refresh already read the name, nothing says that the change
    waits for the next one (#3774). The first sentence describes the dialog."""
    review = {"clears": after is None, "after": after, "preview": "signed"}
    html = render_to_string(
        "stewardship/reminder-workgroup-review.html",
        {"review": review, "recorded": recorded},
    )
    said = re.findall(r"<p(?: id=\"workgroup-review-summary\")?>(.*?)</p>", html, re.S)
    assert html.count('<p id="workgroup-review-summary">' + first) == 1
    assert len(said) == (2 if second else 1)
    assert not second or said[1].startswith(second)
    assert second or "next ParishSoft refresh" not in html


def test_campaign_settings_reviews_in_the_dialog_once():
    """Campaign settings is one editor with one Review changes (#1119): its
    form opens the shared review dialog (#750), waits for a real change
    (#921), and draws no in-place review region or second form."""
    text = (TEMPLATES / "campaign-settings.html").read_text()
    forms = re.findall(FORM_TAG.replace(' id="settings-form"', r"\b"), text)
    assert len(forms) == 1
    assert 'data-review-open="campaign-review"' in forms[0]
    # Inside the campaign wizard the form saves directly instead (#1404 PR 4).
    assert "{% if wizard.direct %}data-direct-save" in forms[0]
    assert 'data-require-change="base_digest"' in forms[0]
    assert "data-in-place" not in forms[0]
    assert text.count("stewardship/components/review-changes-button.html") == 1
    assert 'dialog_id="campaign-review"' in text and "review=True" in text
    assert "(read-only)" not in text
    # Save is the action's own label (#1356), for a compact review and a
    # full one alike.
    assert 'translate "Save" as save_label' in text
    assert "hint=unchanged_hint label=save_label" in text
    assert 'translate "Change a setting to save it." as unchanged_hint' in text


def test_campaign_images_review_in_the_dialog():
    """Each Campaign images upload and removal opens the shared review dialog
    (#750) from the slots' region, which is redrawn from the page's address
    once a change is applied; the page draws no in-place review region, and
    the dialog's Review sends an upload multipart, as the form would.
    Inside the campaign wizard the upload form and the save form save
    directly instead (#1404 PR 4c), with no dialog."""
    text = (TEMPLATES / "artwork-settings.html").read_text()
    every = re.findall(r"<form\b[^>]*>", text)
    wizard = [form for form in every if "data-wizard-upload" in form]
    wizard += [form for form in every if "data-direct-save" in form]
    assert len(wizard) == 2 and all("data-review-open" not in form for form in wizard)
    assert 'data-review-outcome="artwork-outcome-{{ entry.slot }}"' in wizard[0]
    assert 'enctype="multipart/form-data"' in wizard[0]
    assert "data-direct-uploads" in wizard[1]
    forms = [form for form in every if form not in wizard]
    assert len(forms) == 2
    for form in forms:
        assert 'data-review-open="artwork-review"' in form
        assert "data-in-place" not in form
        # Each names its slot's own status line, drawn in the slot's pane,
        # so the status shows beside the control and the page never jumps.
        assert 'data-review-outcome="artwork-outcome-{{ entry.slot }}"' in form
    slot_end = text.index("</section>")
    assert text.rindex('outcome_id="artwork-outcome-"|add:entry.slot', 0, slot_end) > 0
    assert "outcome_id=" not in text[text.index("{% endfor %}") :]
    upload = next(form for form in forms if "artwork-upload-" in form)
    assert 'enctype="multipart/form-data"' in upload
    assert "data-require-complete" in upload
    # Remove this image is drawn only when the slot has an image, and an
    # empty slot is one line (#3425).
    current = text[text.index("{% if entry.asset %}<figure") :]
    current = current[: current.index("</p>{% endif %}</div>")]
    shown, empty = current.rsplit("{% else %}", 1)
    assert 'id="artwork-remove-{{ entry.slot }}"' in shown
    assert empty.startswith('<p class="artwork-empty">') and "<form" not in empty
    # The redraw after Apply moves nothing under the reader (UI-R-011).
    assert "data-hold-outcome" in text and "data-grow-only" in text
    assert 'data-refresh-url="{{ refresh_url }}"' in text
    assert "settings-review" not in text
    assert 'dialog_id="artwork-review"' in text and "review=True" in text
    script = (TEMPLATES.parents[1] / "static/stewardship/ui-v1.js").read_text()
    assert 'form.enctype === "multipart/form-data" ? data' in script
    assert "state.form.dataset.reviewOutcome || dialog.dataset.reviewOutcome" in script


def test_parish_logos_review_in_the_dialog():
    """Parish logos' upload opens the shared review dialog (#750) from the
    form's region, which is redrawn from the page's address once a change
    is applied, as are the current logos; the page draws no in-place review
    region, and the upload is sent multipart and waits for a chosen file."""
    text = (TEMPLATES / "branding-settings.html").read_text()
    forms = re.findall(r"<form\b[^>]*>", text)
    assert len(forms) == 1
    assert 'data-review-open="branding-review"' in forms[0]
    assert "data-in-place" not in forms[0]
    assert 'enctype="multipart/form-data"' in forms[0]
    assert "data-require-complete" in forms[0]
    assert 'data-refresh-url="{{ refresh_url }}"' in text
    assert '<section id="branding-current" class="panel" data-in-place-region' in text
    assert "settings-review" not in text
    assert 'dialog_id="branding-review"' in text and "review=True" in text
    review = (TEMPLATES / "branding-review.html").read_text()
    assert "data-review-answer" in review and "data-review-preview" in review
    assert 'name="bundle"' in review


def test_parish_settings_review_in_the_dialog():
    """Parish settings' form opens the shared review dialog (#750) and
    waits for a real change (#921); it sits in a region redrawn from the
    page's address once a change is applied, the page draws no in-place
    review region, and the review fragment carries the signed preview."""
    text = (TEMPLATES / "parish-settings.html").read_text()
    forms = re.findall(r"<form\b[^>]*>", text)
    assert len(forms) == 1
    assert 'data-review-open="parish-review"' in forms[0]
    assert 'data-require-change="base_digest"' in forms[0]
    assert "data-in-place" not in forms[0] and "data-table-sync" not in forms[0]
    assert 'data-refresh-url="{{ refresh_url }}"' in text
    assert 'id="settings-review"' not in text and "live-status-v1.js" not in text
    assert 'dialog_id="parish-review"' in text and "review=True" in text
    review = (TEMPLATES / "parish-settings-review.html").read_text()
    assert "data-review-answer" in review and "data-review-preview" in review


def test_go_live_pages_have_no_refresh_link():
    """The Go live page's steps, Check, Prepare, Confirm Production and
    Production activation (#1585 slice 5), have no Refresh link: they update
    themselves (#1586). Production activation's Cancel go-live sits in its
    self-updating region, so a start that passed takes it away."""
    for name, region in (
        ("go-live-check.html", "go-live-check"),
        ("go-live-prepare.html", "go-live-prepare"),
        ("go-live-confirm.html", "go-live-confirm"),
        ("production-progress.html", "production-status"),
    ):
        text = (TEMPLATES / name).read_text()
        assert 'data-in-place="refresh"' not in text, name
        # Prepare's one "Refresh" control is Refresh and check again, a
        # command; the others have none.
        assert not re.search(r'<a [^>]*>{% translate "Refresh', text), name
        assert f'data-live-status="{region}"' in text, name
    production = (TEMPLATES / "production-progress.html").read_text()
    region = production.index('<div id="production-status" data-in-place-region')
    assert region < production.index('value="review_cancel"')
    assert 'id="production-withdrawal"' not in production
    # The step bar is drawn above the region, so the region's update when
    # preparation finishes never moves the page.
    assert production.index("go-live-steps.html") < region


def test_hosted_file_upload_is_in_place():
    """Upload posts its multipart body in place (#519 PR 7c): the form lands
    on the Upload panel, a region only its own answer replaces
    (data-in-place-own), so a sort, page or deletion redraw keeps a chosen
    file and a typed name. The fresh "Uploaded …" notice is read out."""
    text = (TEMPLATES / "hosted-files.html").read_text()
    assert names_region(text, "hosted-file-upload")
    region = re.search(r'<div id="hosted-file-upload" [^>]*>', text).group(0)
    assert "data-in-place-own" in region
    form = re.search(r'<form [^>]*data-in-place="hosted-file-upload"[^>]*>', text)
    tag = form.group(0)
    assert "action=\"{% url 'admin:hosted_file_upload' %}#hosted-file-upload\"" in tag
    assert 'enctype="multipart/form-data"' in tag
    assert 'data-in-place-message-from="hosted-file-uploaded"' in tag
    # Its view takes the token from the header alone (#4282).
    assert " data-csrf-header " in tag
    # The form sits inside the panel region, which closes right after it.
    assert text.index(region) < form.start()
    assert text[form.start() :].split("</form>", 1)[1].startswith("</div>")
    assert 'id="hosted-file-uploaded" data-table-sync' in text
    # The notice comes after the panel, so it never moves it (#4215).
    notice = text.index('<div id="hosted-file-uploaded"')
    assert notice > form.start()
    # The page's live region says its words, so it has no role (#3360).
    assert "role=" not in text[notice:].split("</div>", 1)[0]
    # The emptied form holds Upload, so the file field takes focus instead.
    from parishkit.stewardship.accounts.hosted_file_views import (
        UploadForm,
        upload,
    )
    from parishkit.stewardship.accounts.sessions import HEADER_TOKEN_ONLY

    assert getattr(upload, HEADER_TOKEN_ONLY) is True
    assert "data-in-place-focus" in UploadForm().fields["file"].widget.attrs


# Wording of a control that re-reads the page's own state.
REREAD_WORDING = re.compile(
    r"^(?:Refresh|Reload|Re-read|Check for updates|Check again|Check status|"
    r"Update now|Update status|Get latest)\b",
    re.IGNORECASE,
)
# Controls with that wording that are not page refreshes, with why.
NOT_PAGE_REFRESH = {
    # Actions that start a ParishSoft download.
    "Refresh from ParishSoft",
    "Refresh now",
    # A refusal page's way back to the item it refused (another page).
    "Reload this request",
    "Reload this item",
    # Asks the email provider again which held emails went out (an action).
    "Check again for emails that may have gone out",
    # The Family portal's closed-campaign page (not an Admin page).
    "Check again",
    # The Go live page's Prepare step begins a new go-live attempt (#1585).
    "Refresh and check again",
    # The name of the Prepare step's middle stage box, a label, not a control.
    "Refresh ParishSoft data",
}
# A control's opening and closing: a link, a button, the {% button %} tag,
# or an <input> (its label is its value).
CONTROL = re.compile(
    r"<(?P<tag>a|button)\b(?P<attrs>[^>]*)>(?P<inner>.*?)</(?P=tag)>"
    r"|\{%\s*button\b(?P<battrs>.*?)%\}(?P<binner>.*?)\{%\s*endbutton\s*%\}"
    r"|<input\b(?P<iattrs>(?:[^>{]|\{[{%].*?[%}]\})*)>",
    re.IGNORECASE | re.DOTALL,
)
# A translated literal, either quote, optionally saved "as" a variable.
TRANSLATE = re.compile(
    r"\{%\s*(?:translate|trans)\s+(?P<q>[\"'])(?P<text>.*?)(?P=q)"
    r"(?:\s+as\s+(?P<var>\w+))?[^%]*%\}",
    re.DOTALL,
)
# A blocktranslate's text, optionally saved "asvar".
BLOCK = re.compile(
    r"\{%\s*blocktrans(?:late)?\b(?P<args>[^%]*)%\}(?P<text>.*?)"
    r"\{%\s*endblocktrans(?:late)?\s*%\}",
    re.DOTALL,
)
# The source tree, for labels built in Python (button and link labels).
PACKAGE = TEMPLATES.parents[2]
PYTHON_LABEL = re.compile(
    r"(?:gettext(?:_lazy)?|pgettext(?:_lazy)?|_)\(\s*(?:[\"'][^\"']*[\"']\s*,\s*)?"
    r"(?P<q>[\"'])(?P<text>[^\"']+)(?P=q)"
    r"|[\"'](?:label|button|link_text|action_label)[\"']\s*:\s*(?P<q2>[\"'])"
    r"(?P<text2>[^\"']+)(?P=q2)"
)


def control_labels(text):
    """Every visible control's label in a template source ``text``: the
    translated literals inside it (either quote, translate or
    blocktranslate), a variable a translate ... as saved, the plain text,
    and an input's value. A hidden link (the periodic re-read's own, a live
    status's follow link) is not a visible control."""
    saved = {m["var"]: m["text"] for m in TRANSLATE.finditer(text) if m["var"]}
    for m in BLOCK.finditer(text):
        var = re.search(r"\basvar\s+(\w+)", m["args"])
        if var:
            saved[var.group(1)] = m["text"]
    labels = []
    for m in CONTROL.finditer(text):
        attrs = m["attrs"] or m["battrs"] or m["iattrs"] or ""
        if re.search(r"(?<![\w-])hidden(?![\w-])", attrs):
            continue
        if m["iattrs"] is not None:
            value = re.search(r"\bvalue=(?P<q>[\"'])(?P<v>.*?)(?P=q)", attrs, re.DOTALL)
            inner = value["v"] if value else ""
        else:
            inner = m["inner"] if m["inner"] is not None else m["binner"]
        labels += [t["text"] for t in TRANSLATE.finditer(inner) if not t["var"]]
        labels += [b["text"] for b in BLOCK.finditer(inner)]
        labels += [
            saved[v] for v in re.findall(r"\{\{\s*(\w+)\s*\}\}", inner) if v in saved
        ]
        plain = re.sub(r"\{[%{#].*?[%}#]\}|<[^>]*>", " ", inner, flags=re.DOTALL)
        labels.append(plain)
    return {" ".join(label.split()) for label in labels} - {""}


def test_control_labels_reads_every_way_a_label_is_written():
    """The guard below sees a label however a template writes it."""
    source = (
        "<a href='x'>{% translate 'Refresh A' %}</a>"
        '<button>{% trans "Refresh B" %}</button>'
        "{% button type='submit' %}{% blocktranslate %}Refresh C{% endblocktranslate %}"
        "{% endbutton %}"
        '{% translate "Refresh D" as label %}<a href="y">{{ label }}</a>'
        '<input type="submit" value="{% translate \'Refresh E\' %}">'
        "<a href='z'>Check for updates</a>"
        '<a hidden href="w">{% translate "Refresh hidden" %}</a>'
        '<a href="v">{% translate "Refresh F" %}</a> <a href="u">'
        '{% translate "Refresh G" %}</a>'
    )
    labels = {label for label in control_labels(source) if REREAD_WORDING.match(label)}
    assert labels == {
        "Refresh A",
        "Refresh B",
        "Refresh C",
        "Refresh D",
        "Refresh E",
        "Check for updates",
        "Refresh F",
        "Refresh G",
    }


def test_no_manual_page_refresh_controls():
    """Admin pages update themselves (UX conventions, "Pages that update
    themselves", #1586): no template draws a visible link, button or input,
    and no Python code builds a label, with wording that re-reads the page's
    own state ("Refresh…", "Check for updates", …); the go-live pages'
    were the last, removed by #1585. The controls in NOT_PAGE_REFRESH are
    not page refreshes. Every occurrence in a file counts."""
    found = {}
    for path in sorted(TEMPLATES.rglob("*.html")):
        for label in control_labels(path.read_text()):
            if REREAD_WORDING.match(label) and label not in NOT_PAGE_REFRESH:
                found.setdefault(path.name, set()).add(label)
    assert found == {}
    built = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        if "migrations" in path.parts or "tests" in path.parts:
            continue
        for m in PYTHON_LABEL.finditer(path.read_text()):
            label = m["text"] or m["text2"]
            # A message (a sentence ending in a stop) is not a control label.
            sentence = label.rstrip().endswith((".", "?", "!"))
            exempt = sentence or label in NOT_PAGE_REFRESH
            if REREAD_WORDING.match(label) and not exempt:
                built.setdefault(path.name, set()).add(label)
    assert built == {}
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text()
        assert "data-live-restart" not in text, path.name
        assert "data-live-refresh-label" not in text, path.name
        # The periodic re-read's own link, and a figures status's follow-up
        # link, are never visible controls.
        for tag in re.findall(r"<a\b[^>]*\bdata-reread(?:-every)?\b[^>]*>", text):
            assert re.search(r"(?<![\w-])hidden(?![\w-])", tag), path.name


# Text telling the reader to reload the page by hand to see background work
# progress (#1586 slice 3): a page that waits on work follows it instead.
REFRESH_THIS_PAGE = re.compile(r"refresh\s+this\s+page", re.IGNORECASE)


def test_no_refresh_this_page_instructions():
    """No page tells the reader to "refresh this page" to check on work in
    progress (UX conventions, "Pages that update themselves", #1586): no
    template, Python message or script says it (the go-live pages' last
    one went with #1585)."""
    scripts = sorted((TEMPLATES.parents[1] / "static/stewardship").glob("*.js"))
    modules = [
        path
        for path in sorted(PACKAGE.rglob("*.py"))
        if not {"migrations", "tests"} & set(path.parts)
    ]
    pages = sorted(TEMPLATES.rglob("*.html"))
    found = {
        path.name
        for path in (*pages, *modules, *scripts)
        if REFRESH_THIS_PAGE.search(path.read_text())
    }
    assert found == set()


def test_no_reload_then_instructions():
    """No page tells the reader to reload once background work finishes
    (UX conventions, "Pages that update themselves": controls that
    background work holds, #1619): Campaign settings and Home follow the
    hold instead. A refusal's fix ("Reload this page to start again.") is
    not a wait, so it is not checked here."""
    pattern = re.compile(r"reload\s+this\s+page\s+then", re.IGNORECASE)
    found = {
        path.name
        for path in (*TEMPLATES.rglob("*.html"), *PACKAGE.rglob("*.py"))
        if pattern.search(path.read_text())
    }
    assert found == set()


@pytest.mark.parametrize(
    ("constant", "sentence"),
    [
        (
            "UPDATES_REFUSED",
            "Couldn't check for updates. Reload the page or sign in again.",
        ),
        ("UPDATES_RETRYING", "Couldn't check for updates — retrying."),
    ],
)
def test_failed_updates_say_the_same_in_both_scripts(constant, sentence):
    """A refused automatic read (the sign-in ended) and a failed one that
    will be retried each say one sentence on every page, whether a status
    region or a periodic re-read failed (UX conventions, "Pages that update
    themselves", #1586, #1647)."""
    scripts = TEMPLATES.parents[1] / "static/stewardship"
    said = {
        re.search(rf'const {constant} = "([^"]+)";', (scripts / name).read_text())[1]
        for name in ("ui-v1.js", "live-status-v1.js")
    }
    assert said == {sentence}
