"""The generic page extractor over fixed HTML (AUTO-R-005, 006, 016, 017).

The extractor is product-neutral: these fixtures use invented marker
names through ``Markup``, as any product's adapter would name its own.
"""

# ruff: noqa: E501 -- the fixture page keeps rendered HTML's long lines.

from parishkit.automation.extract import Markup, extract, parse, slug

MARKUP = Markup(
    form_id_field="action",
    menu_class="side-menu",
    unavailable_kind_attribute="data-unavailable",
    unavailable_class="greyed-action",
    prerequisite_attributes=frozenset({"data-hint"}),
    show_when_attribute="data-when",
    live_attributes=frozenset({"data-poll"}),
    confirm_attribute="data-confirm",
    notice_attribute="data-notice",
    notice_classes={"notice-error": "error"},
    outcome_attribute="data-outcome",
    outcome_reason_attribute="data-outcome-reason",
    column_attribute="data-col",
)

PAGE = """<!DOCTYPE html>
<html><head><title>Tab title</title></head><body>
<nav class="side-menu"><details open><summary>Menu</summary><ul>
<li><a href="/admin/">Home</a></li>
<li><details open><summary>Mail</summary><ul>
<li><a href="/admin/mail/queue/">Mail queue</a></li>
<li><a aria-disabled="true" aria-describedby="tip-sent">Sent mail</a>
<span id="tip-sent" role="tooltip">Not until the campaign starts.</span></li>
</ul></details></li></ul></details></nav>
<main id="main">
<h1>Pause and resume mail</h1>
<p role="status">Live delivery is <time datetime="2026-12-06T10:00:00Z">Sunday</time> paused.</p>
<section data-notice="warning">Check the sender first.</section>
<section class="notice notice-error"><h2>Please check</h2>
<ul><li><a href="#pause-reason">Enter a reason.</a></li></ul></section>
<p class="help" hidden role="status">Hidden hint</p>
<p data-outcome="saved" data-outcome-reason="paused">Paused.</p>
<div data-poll="/admin/mail/queue/status/"></div>
<p><a href="/admin/mail/sent/?state=held">Held mail</a>
<a href="https://example.org/help">Outside help</a> <a href="#main">Skip</a></p>
<table><caption>Live mail by type</caption>
<thead><tr><th data-col="kind">Type</th><th>Queued</th><th>Queued</th></tr></thead>
<tbody><tr><th>Receipt</th><td>3</td><td>4</td></tr>
<tr><th><a href="/admin/mail/sent/1">Reminder</a></th><td>1</td>
<td><form method="post" action="/admin/mail/resend/"><input type="hidden" name="csrfmiddlewaretoken" value="CSRF-TOKEN">
<input type="hidden" name="action" value="resend"><button type="submit">Resend</button></form></td></tr></tbody></table>
<form method="post" data-confirm="privileged"><input type="hidden" name="csrfmiddlewaretoken" value="CSRF-TOKEN">
<input type="hidden" name="action" value="preview_pause"><input type="hidden" name="version" value="7">
<div data-hint="Enter a reason to preview."><label for="pause-reason">Reason for pausing</label>
<textarea id="pause-reason" name="reason" required maxlength="1024" aria-describedby="pause-error">
Hold it</textarea><p id="pause-error" class="field-error">Too short.</p></div>
<label for="kind">Kind</label><select id="kind" name="kind"><option value="all">All</option><option value="some" selected>Some</option></select>
<fieldset><legend>Types</legend><label><input type="checkbox" name="types" value="receipt" checked> Receipts</label>
<label><input type="checkbox" name="types" value="report"> Reports</label></fieldset>
<fieldset><legend>Mode</legend><label><input type="radio" name="mode" value="now"> Now</label>
<label><input type="radio" name="mode" value="later" checked> Later</label></fieldset>
<div data-when="kind!=all"><label for="which">Which</label><input id="which" name="which" disabled></div>
<label for="key">Key</label><input id="key" type="password" name="key" value="SECRET-VALUE">
<button type="submit" name="go" value="preview">Preview pause</button>
<button type="submit" name="go" value="save" disabled data-unavailable="prerequisite" aria-describedby="nochange">Save</button>
<span id="nochange">No changes to save.</span>
</form>
<form id="bulk" method="post"><button type="submit" name="op" value="delete" aria-disabled="true" data-unavailable="server" aria-describedby="locked">Delete</button></form>
<span id="locked">Another administrator is editing this.</span>
<input type="checkbox" form="bulk" name="ids" value="a1" aria-label="Row a1">
<form method="get" action="/admin/mail/sent/"><label for="q">Search</label><input id="q" name="q" value="x">
<button type="submit" name="page" value="2">Next</button></form>
<p><span class="greyed-action"><a role="link" aria-disabled="true" aria-describedby="why">Preview resume</a></span></p>
<p id="why">Send a test email first.</p>
</main></body></html>
"""


def resolve(href):
    """A stand-in resolver: ``/admin/...`` paths are pages, the rest URLs."""
    if href == "":
        return {"page": "current", "args": {}, "query": {}}
    if href.startswith("/admin/"):
        path, _, query = href.partition("?")
        return {
            "page": path.strip("/").replace("/", "_") or "index",
            "args": {},
            "query": {"q": query} if query else {},
        }
    return {"url": href}


def page(**options):
    """Extract the fixture page."""
    return extract(PAGE, markup=MARKUP, resolve_link=resolve, **options)


def form(document, identifier):
    """The one form with this id."""
    [found] = [item for item in document["forms"] if item["id"] == identifier]
    return found


def test_title_notices_live_and_outcome_marker():
    """The h1 is the title; notices keep their level; hidden ones are skipped;
    a <time> gives its datetime; the outcome marker is read, not printed."""
    document = page()
    assert document["title"] == "Pause and resume mail"
    assert document["notices"] == [
        {"level": "info", "text": "Live delivery is 2026-12-06T10:00:00Z paused."},
        {"level": "warning", "text": "Check the sender first."},
        {"level": "error", "text": "Please check Enter a reason."},
    ]
    assert document["live"] is True
    assert document["outcome_marker"] == {
        "result": "saved",
        "reason": "paused",
        "message": "Paused.",
    }


def test_notice_classes_apply_in_their_order_of_precedence():
    """The class map's order is its precedence: a level class beats the base
    class beside it, whatever order the element lists its classes in, and
    a mapped class beats the element's role (AUTO-R-017)."""
    markup = Markup(
        notice_classes={"box-bad": "error", "box-fyi": "info", "box": "warning"}
    )
    document = extract(
        """<main><p class="box">Careful.</p>
<p class="box-bad box">Failed.</p><p class="box box-fyi">Saved.</p>
<p class="box" role="status">Waiting.</p><p class="boxed">Not a notice.</p></main>""",
        markup=markup,
        resolve_link=lambda href: {"url": href},
    )
    assert document["notices"] == [
        {"level": "warning", "text": "Careful."},
        {"level": "error", "text": "Failed."},
        {"level": "info", "text": "Saved."},
        {"level": "warning", "text": "Waiting."},
    ]


def test_links_resolve_to_pages_or_urls_and_skip_in_page_and_row_links():
    """Row links stay with their rows; fragment links are dropped."""
    links = page()["links"]
    assert {
        "text": "Held mail",
        "page": "admin_mail_sent",
        "args": {},
        "query": {"q": "state=held"},
    } in links
    assert {"text": "Outside help", "url": "https://example.org/help"} in links
    assert not any(link["text"] in {"Skip", "Reminder"} for link in links)


def test_tables_key_cells_by_column_marker_or_unique_slug():
    """Column ids come from the marker, else the heading, made unique."""
    [table] = page()["tables"]
    assert table["id"] == "live_mail_by_type"
    assert [column["id"] for column in table["columns"]] == [
        "kind",
        "queued",
        "queued_2",
    ]
    first, second = table["rows"]
    assert first["cells"] == {"kind": "Receipt", "queued": "3", "queued_2": "4"}
    assert second["links"][0]["page"] == "admin_mail_sent_1"
    [resend] = second["forms"]
    assert resend["id"] == "resend" and resend["hidden"] == {"action": "resend"}
    # A row's form is not repeated among the page's forms.
    assert "resend" not in [item["id"] for item in page()["forms"]]


def test_a_form_describes_every_field_and_never_its_secrets():
    """Fields, choices, values, limits, errors, conditions; no CSRF or secret."""
    pause = form(page(), "preview_pause")
    assert pause["method"] == "post" and pause["confirm"] == "privileged"
    assert pause["target"] == {"page": "current", "args": {}, "query": {}}
    assert pause["hidden"] == {"action": "preview_pause", "version": "7"}
    fields = {field["name"]: field for field in pause["fields"]}
    reason = fields["reason"]
    assert reason["label"] == "Reason for pausing"
    assert reason["type"] == "textarea" and reason["required"]
    assert reason["value"] == "Hold it" and reason["limits"] == {"max_length": 1024}
    assert reason["errors"] == ["Too short.", "Enter a reason."]
    assert fields["kind"]["value"] == "some"
    assert fields["kind"]["choices"] == [
        {"value": "all", "label": "All"},
        {"value": "some", "label": "Some"},
    ]
    assert fields["types"]["label"] == "Types" and fields["types"]["multiple"]
    assert fields["types"]["value"] == ["receipt"]
    assert [choice["value"] for choice in fields["types"]["choices"]] == [
        "receipt",
        "report",
    ]
    assert fields["mode"]["value"] == "later" and fields["mode"]["label"] == "Mode"
    assert fields["which"]["disabled"]
    assert fields["which"]["depends_on"] == {"field": "kind", "values": ["some"]}
    assert fields["key"]["secret"] and fields["key"]["value"] is None
    text = repr(page())
    assert "CSRF-TOKEN" not in text and "SECRET-VALUE" not in text


def test_submitters_and_the_two_kinds_of_unavailability():
    """A client prerequisite never blocks; server unavailability does."""
    pause = form(page(), "preview_pause")
    assert pause["available"] is True and pause["action_label"] == "Preview pause"
    assert pause["submitters"] == [
        {
            "name": "go",
            "value": "preview",
            "label": "Preview pause",
            "available": True,
            "reason": None,
        },
        {
            "name": "go",
            "value": "save",
            "label": "Save",
            "available": True,
            "reason": None,
        },
    ]
    assert pause["prerequisites"] == [
        "Enter a reason to preview.",
        "No changes to save.",
    ]
    bulk = form(page(), "bulk")
    assert bulk["available"] is False
    assert bulk["reason"] == "Another administrator is editing this."
    # A control attached with the form attribute is one of the form's fields.
    assert [field["name"] for field in bulk["fields"]] == ["ids"]
    assert bulk["fields"][0]["label"] == "Row a1"


def test_get_forms_and_actions_shown_unavailable_without_a_form():
    """A navigation form is a GET form; a greyed action is an unavailable form."""
    document = page()
    [search] = [item for item in document["forms"] if item["method"] == "get"]
    assert search["target"]["page"] == "admin_mail_sent"
    assert search["submitters"][0] == {
        "name": "page",
        "value": "2",
        "label": "Next",
        "available": True,
        "reason": None,
    }
    greyed = form(document, "preview_resume")
    assert (
        greyed["available"] is False and greyed["reason"] == "Send a test email first."
    )
    assert greyed["fields"] == [] and greyed["hidden"] == {}


def test_the_menu_has_its_groups_and_unavailable_entries():
    """Only the home page asks for the menu."""
    assert "menu" not in page()
    menu = page(menu=True)["menu"]
    assert menu[0]["label"] == "" and menu[0]["entries"][0]["text"] == "Home"
    mail = next(group for group in menu if group["label"] == "Mail")
    assert mail["entries"][0]["page"] == "admin_mail_queue"
    assert mail["entries"][1] == {
        "text": "Sent mail",
        "available": False,
        "reason": "Not until the campaign starts.",
    }


HEADED_MENU = """<aside><nav class="side-menu">
<ul><li><a href="/admin/">Home</a></li></ul>
<div class="menu-group"><h2 id="g-mail">Mail</h2><ul aria-labelledby="g-mail">
<li><a href="/admin/mail/queue/">Mail queue <span aria-hidden="true">3</span></a></li>
<li><a role="link" aria-disabled="true" aria-describedby="why-sent"><span>Sent mail</span>
<span id="why-sent">Not until the campaign starts.</span></a></li>
</ul></div></nav></aside><main><h1>Home</h1></main>"""


def test_a_menu_of_headed_groups_reads_like_one_of_disclosures():
    """The shared shell's sidebar draws each group as a heading over a list,
    with an unavailable entry's reason in view inside the entry: the groups
    are named by their headings, and the reason is not part of the text."""
    markup = Markup(menu_class="side-menu", menu_group_class="menu-group")
    menu = extract(HEADED_MENU, markup=markup, resolve_link=resolve, menu=True)["menu"]
    assert [group["label"] for group in menu] == ["", "Mail"]
    assert menu[0]["entries"][0]["text"] == "Home"
    mail = menu[1]["entries"]
    assert mail[0]["page"] == "admin_mail_queue" and mail[0]["text"] == "Mail queue"
    assert mail[1] == {
        "text": "Sent mail",
        "available": False,
        "reason": "Not until the campaign starts.",
    }
    # Without the group class the same menu is one loose list.
    plain = extract(HEADED_MENU, markup=MARKUP, resolve_link=resolve, menu=True)
    assert [len(group["entries"]) for group in plain["menu"]] == [3]


def test_the_pages_chrome_inside_main_is_not_read():
    """The shared shell puts its page foot (the site footer) inside main; its
    links and forms are the site's, so a product names its class and they are
    left out, while the same markup without that class is read."""
    html = """<main><h1>Mail queue</h1><p><a href="/admin/mail/sent/">Sent mail</a></p>
<div class="foot"><footer><a href="/about/">About this site</a>
<form method="post"><button type="submit">Feedback</button></form></footer></div></main>"""
    markup = Markup(chrome_class="foot")
    document = extract(html, markup=markup, resolve_link=resolve)
    assert [link.get("page") for link in document["links"]] == ["admin_mail_sent"]
    assert document["forms"] == []
    plain = extract(html, markup=Markup(), resolve_link=resolve)
    assert len(plain["links"]) == 2 and len(plain["forms"]) == 1


def test_the_parser_closes_implied_elements_and_ignores_stray_end_tags():
    """List items, cells and paragraphs end as an HTML parser ends them."""
    root = parse("<ul><li>one<li>two</ul></span><p>a<div>b</div>")
    items = [node for node in root.iter() if node.tag == "li"]
    assert [item.text() for item in items] == ["one", "two"]
    [paragraph] = [node for node in root.iter() if node.tag == "p"]
    assert paragraph.text() == "a"
    assert slug("Live mail, by type!") == "live_mail_by_type"


EDGES = """<main>
<form method="post"><input type="hidden" name="action" value="save">
<input type="hidden" name="tag" value="a"><input type="hidden" name="tag" value="b">
<input type="hidden" name="gone" value="x" disabled>
<template><input type="hidden" name="follow_on" value="import"></template>
<fieldset><legend>Mode</legend>
<label><input type="radio" name="mode" value="now" disabled> Now</label>
<label><input type="radio" name="mode" value="later" checked> Later</label></fieldset>
<label for="size">Size</label><select id="size" name="size">
<option value="" disabled>Choose</option><option value="small">Small</option></select>
<button type="submit">Save</button></form>
<form method="post" id="rest"><input type="hidden" name="action" value="rest">
<button type="button" aria-disabled="true" aria-describedby="rest-why">Send to the rest</button></form>
<p id="rest-why">Wait until the send finishes.</p>
<form method="post" id="upd"><input type="hidden" name="action" value="upd">
<label for="mode2">Mode</label><select id="mode2" name="mode2"><option value="a">A</option><option value="b">B</option></select>
<div data-when="mode2=a,b"><label for="extra">Extra</label><input id="extra" name="extra"></div>
<button type="submit" disabled data-unavailable="temporary" aria-describedby="upd-why">Save</button></form>
<p id="upd-why">An update is in progress.</p>
<table><thead><tr><th><form method="post"><input type="hidden" name="action" value="sort">
<button type="submit" name="sort" value="name">Name</button></form></th></tr></thead>
<tbody><tr><td>Ann</td></tr></tbody></table>
</main>"""


def test_inert_templates_groups_hidden_lists_and_stand_in_buttons():
    """Template content is never submitted; a disabled radio is one choice;
    repeated hidden names keep every value; a disabled plain button stands
    for an unavailable action; a header row's sort form is the page's."""
    document = extract(EDGES, markup=MARKUP, resolve_link=resolve)
    save = form(document, "save")
    assert save["hidden"] == {"action": "save", "tag": ["a", "b"]}
    fields = {field["name"]: field for field in save["fields"]}
    assert "disabled" not in fields["mode"] and fields["mode"]["value"] == "later"
    assert fields["mode"]["choices"][0] == {
        "value": "now",
        "label": "Now",
        "disabled": True,
    }
    assert fields["size"]["value"] == "small"
    rest = form(document, "rest")
    assert rest["available"] is False
    assert rest["reason"] == "Wait until the send finishes."
    assert form(document, "sort")["submitters"][0]["value"] == "name"


def test_temporary_unavailability_and_listed_condition_values():
    """``temporary`` marks an update in progress; a condition lists values."""
    document = extract(EDGES, markup=MARKUP, resolve_link=resolve)
    update = form(document, "upd")
    assert update["available"] is False and update["temporary"] is True
    assert update["reason"] == "An update is in progress."
    [_, extra] = update["fields"]
    assert extra["depends_on"] == {"field": "mode2", "values": ["a", "b"]}


def test_an_error_summary_marker_limits_field_errors_to_the_summary():
    """With the marker set, only the marked error notice's links give field
    errors; without it, every error notice's links do."""
    from dataclasses import replace

    html = """<main>
<section class="notice-error" data-summary><a href="#a">A is required.</a></section>
<p class="notice-error">Not saved. <a href="#b">B is linked elsewhere.</a></p>
<form method="post" id="f"><input id="a" name="a"><input id="b" name="b">
<button type="submit">Save</button></form></main>"""

    def field_errors(markup):
        """Each field's errors on the page, by field name."""
        [found] = extract(html, markup=markup, resolve_link=resolve)["forms"]
        return {item["name"]: item.get("errors") or [] for item in found["fields"]}

    marked = replace(MARKUP, error_summary_attribute="data-summary")
    assert field_errors(marked) == {"a": ["A is required."], "b": []}
    assert field_errors(MARKUP) == {
        "a": ["A is required."],
        "b": ["B is linked elsewhere."],
    }


def test_outputs_are_values_to_read_never_fields_and_listed_once():
    """An ``<output>`` is a value the page shows to read or copy (a backup
    key's challenge): listed by name, label and text, once for each name and
    value however often the page shows it, and never part of a form."""
    html = """<main><h1>Prove the key</h1>
<div hidden><pre><code id="c1"><output name="challenge">QUJD+/==</output></code></pre></div>
<pre><code id="c2"><output name="challenge">QUJD+/==</output></code></pre>
<label for="total">Total</label><output id="total" name="total">12</output>
<form method="post" id="proof"><output name="echo" form="proof">7</output>
<label for="code">Code</label><input id="code" name="code">
<button type="submit">Check</button></form></main>"""
    document = extract(html, markup=MARKUP, resolve_link=resolve)
    assert document["outputs"] == [
        {"name": "challenge", "label": None, "value": "QUJD+/=="},
        {"name": "total", "label": "Total", "value": "12"},
        {"name": "echo", "label": None, "value": "7"},
    ]
    [proof] = document["forms"]
    assert [item["name"] for item in proof["fields"]] == ["code"]
    assert "echo" not in proof["hidden"]
    # A page that shows none has no outputs member.
    assert "outputs" not in page()


def test_a_confirmation_dialog_marks_the_form_it_confirms():
    """A dialog naming a form (the adapter's confirm-form marker) gives it
    the dialog's confirm kind; a form's own mark wins, and a dialog with no
    kind (one that removes nothing) marks nothing (#2779)."""
    markup = Markup(confirm_form_attribute="data-for")
    document = extract(
        """<main><form id="rows" method="post" action="/rows/delete/"></form>
<form id="own" method="post" action="/own/" data-pk-confirm="privileged"></form>
<form id="plain" method="post" action="/plain/"></form>
<dialog data-for="rows" data-pk-confirm="destructive"></dialog>
<dialog data-for="own" data-pk-confirm="destructive"></dialog>
<dialog data-for="plain"></dialog></main>""",
        markup=markup,
        resolve_link=lambda href: {"url": href},
    )
    marks = {form["id"]: form["confirm"] for form in document["forms"]}
    assert marks == {"rows": "destructive", "own": "privileged", "plain": None}
