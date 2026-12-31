# Stewardship reports and exports

Reports use an explicitly selected campaign and make their data-as-of source
snapshot/time explicit. The selector is per user/request and never written to
the global current-campaign pointer. It lists every retained campaign for
which that user has report scope. The default is the current pointer when
authorized/reportable, otherwise the most recent authorized retained campaign.
Exports persist their campaign, so creating a successor cannot silently change
a historical report. Admin inherits every report permission. Staff sees all
reports below except logs and
[Update ParishSoft](#update-parishsoft); what shows each Family's pledge or
Family code, and the Campaign Family directory's downloads, also needs the
[Family pledges designation](../spec.md#family-pledges-designation).
Ministry leaders see only Ministry reports and
campaigns/rows for the Ministries they lead (see
[Ministry leaders](../data/spec.md#ministry-leaders)).

The campaign selector and the default to the most recent retained campaign are
superseded for the Admin portal by the [navigation
decisions](../admin-portal/spec.md#navigation-decisions) 10, 15 and 19:
reports show the current campaign, with no selector link and no line naming
the campaign (#1125). Exports keep their own identifiers.

The comparison of the current campaign with past campaigns, and the archive
workbook it imports, are specified in
[campaign history and comparison](../campaign-history/spec.md).

## Shared report behavior

Every report has a title, purpose/help text, active filters, source/data-as-of
metadata, accessible empty/error state, and role-aware column set. Tables are
server-paginated, sortable only by allowlisted fields, searchable, and
filterable. URLs may contain only non-identifying enumerated filters, sort
keys and page cursors, never a campaign identifier (Administrator decision,
2026-10-10; see the [addresses
rule](../ui-conventions/spec.md#addresses-and-legacy-urls)). Free-text search
and any filter containing a Family/Member name, DUID, address, email, phone,
code, census value, financial value, or other identifying text use a
CSRF-protected POST body and never a URL or query string. Proxy/application
access logs omit request bodies.

Pagination cursors must obey the same non-identifying URL rule: no cursor may
expose names, DUIDs, contact details, financial values, or other row values.
Use a bounded numeric offset or an opaque server-side reference scoped to the
requester's authorized report/filter state. Encoding or signing a plaintext
sort key does not make it non-identifying. Cursor reuse never bypasses the
normal report authorization and filter-scope checks.

Every interactive report response containing Family PII, Family codes,
financial data, or census data sends `Cache-Control: no-store`, including
details and partial responses.

Exports represent the complete filtered result, not merely the current page,
unless the user explicitly selects rows. The export buttons name each format,
with no scope or row count beside them (the page's own count line gives it)
and no sensitive-data banner (the
[downloaded files](../ui-conventions/spec.md#downloaded-files) rule). The UI never
asks for a time zone: the file uses the browser's zone and names it, except
where the page lets the reader view times in UTC (the
[time zones](../ui-conventions/spec.md#downloaded-files) rule,
[#1679](https://github.com/epiphany40223/parishkit/issues/1679)). Each export
is audited with report, filters, requester, campaign, source snapshot, and row
count, but not a duplicate of every exported value.

While other campaign work holds changes (a restore review, a cleanup or a
go-live step), every new export and any report action that would change or
create campaign-owned records is refused, and the page says why; disabling
controls is not the authorization boundary. A restore review refuses report
views and downloads too. During a cleanup or a go-live step, read-only report
views and downloads of finished exports continue, except that an export of
Testing answers can no longer be downloaded once its rehearsal has ended. The
[campaign read guards](../data/spec.md#campaign-read-guards) protect them for
their entire response lifetime. All data loading, deferred queries and file
streaming use the guard; a check performed only when the view starts is
insufficient. The same check still reads the retired campaign purge's work
gate, which nothing holds
([One campaign per installation](../spec.md#one-campaign-per-installation)),
until [#145](https://github.com/epiphany40223/parishkit/issues/145) is done.

A PDF drawn on request has no row limit of its own; it has a deadline
([#3977](https://github.com/epiphany40223/parishkit/issues/3977)), 15 seconds before its
read guard's and counted from the guard's start, so reading counts too
(`web/pdf_deadline.py`). Drawing checks it before each page. It also ends at once when,
after ten pages and five seconds of drawing, the pages left plainly can't be drawn in the
time left. The download is then refused: "This list is too long for a PDF. Choose XLSX or
CSV, or narrow the filters.", with the way back to the report, and its audit entry's
outcome is `denied`. A web process draws one PDF at a time: a PDF that lost its time
waiting for another gets the usual "please retry" page (503) instead. A PDF drawn by the
background worker has no such deadline. Ministry requests' PDF keeps its own
[row limit](#ministry-change-summary) as well, and Census changes' has the same one
(`EXPORT_PDF_LIMIT`, 1,000 changes;
[#4464](https://github.com/epiphany40223/parishkit/issues/4464)): while its filters
select more, Export PDF is unavailable from the start and the line below the buttons says
"Export PDF is limited to 1,000 changes: choose CSV or XLSX, or narrow the filters.",
both redrawn with each applied view. One asked for anyway, from a stale page, is refused
in the words above, before any page is drawn.

Downloads of stored export files also use the deployment-wide bounded
admission and dedicated pool defined by
[campaign read guards](../data/spec.md#campaign-read-guards), which also
defines how a small download rendered on request in memory is read.
When capacity is busy, show the retryable response without discarding the
generated export; a retry performs fresh authorization and admission checks.
A background export whose render reaches its read guard's deadline stops the
general worker (the guard's hard stop, logged first as a `read_guard`
timeout entry), and recovery retries it like any abandoned export, up to five
attempts; after a first such stop the retry waits the longest delay (10
minutes), so one slow spell does not fail it. After a second such stop it
fails instead
([#386](https://github.com/epiphany40223/parishkit/issues/386)): a render
that overran once may have met a slow moment, but one that overruns twice
would only stop the worker again. Recovery counts those entries through
`stewardship_read_guard_kills_v1`, a narrow definer function, since the
worker cannot read the log's context; a stop whose entry did not land counts
only toward the five attempts.
Admin recovery of expired-file housekeeping is a separate operational workflow
defined by [export cleanup recovery](../background-processing/spec.md#export-cleanup-recovery),
not a permission granted by ordinary report access.

CSV is UTF-8 with CRLF-compatible output. Every CSV download starts with UTF-8's
byte-order mark, once, before anything else (`web/exports.py`, `csv_writer`): without
it Excel on Windows garbles accented names when the file is opened by double-click. A
program reads the file as `utf-8-sig`. A stored export made earlier stays as it is
([#4067](https://github.com/epiphany40223/parishkit/issues/4067)). A CSV is exactly the report's
table: one header row, then one row per record, with the same columns as the
XLSX table and the PDF
([#966](https://github.com/epiphany40223/parishkit/issues/966)). Report
details (parish, campaign, capture and request times, filters, counts and
notes) are in the XLSX "Report information" sheet and the PDF's header,
footer and report card, never repeated as CSV columns or rows; the CSV's
timestamps carry their UTC offset. A System logs file that stops at its entry limit
[says so in its name](../admin-portal/spec.md#logs). A report whose page has the Families
counted choice is the exception: its CSV opens with the file's
[header block](#file-design), then a blank row, then the table. Cells beginning with
formula-significant characters are neutralized, except canonical money
amounts (below). XLSX uses freeze panes,
filters, meaningful widths, types, repeated print headings, and no macros.
XLSX dates and times are
[native dates](../ui-conventions/spec.md#date-format), except
[System logs'](../ui-conventions/spec.md#downloaded-files), and a column is wide enough for
every number and date in it, which Excel would otherwise show as `####`
([#4067](https://github.com/epiphany40223/parishkit/issues/4067)). The text of
a table is whole too, or its cell says so ([texts in a table](#file-design)).
XLSX money is a number cell with the dollar format `"$"#,##0.00`, so staff can
sum it, and a negative amount shows as `-$50.00`. Each value is built exactly
from whole cents and stored as a spreadsheet number (an IEEE double), which is
accurate to the cent when opened in a spreadsheet. Unavailable money stays the word "Unavailable" and
an absent amount stays blank, never zero; for an amount beyond Excel's 15
significant digits the file's text stays exact (Excel rounds on open). CSV
money is the
canonical amount: a plain signed decimal with two places, such as `1234.50`
or `-50.00`, with no dollar sign, thousands separator or formula-guard
apostrophe, so spreadsheets and scripts read it as a number; unavailable
money stays the word and an absent amount stays blank (#388 L5). The
[Pledges](#pledges) list's CSV is a recorded exception: its amounts are the page's
text, such as `$1,200.00`
([#4067](https://github.com/epiphany40223/parishkit/issues/4067)). PDF money
is the page's text, such as `$1,234.50`. PDF
uses parish branding, report-request/data-as-of time, page numbers, repeated
table headings, and legible landscape layout where needed. The participation
chart's PDF is the exception for the request and as-of time: it carries them
in the file's metadata, not on the page (see
[Participation graph](#participation-graph)).
In every output format, including CSV, the report-request timestamp is
immutable across render retries; output labels must not describe it as the
wall-clock time of a later rendering attempt.

### File design

Every Admin portal PDF and XLSX shares one look (#926), in the portal's
colors (`web/design_tokens.py`), in the parish's
[palette](../ui/spec.md#accent-and-identity): dark text on white or light
tints, so files print cleanly in grayscale, and color never the only signal.

PDF pages share one frame (`reports/pdf_design.py`): the parish and
campaign above the report title, and the capture time with its display time
zone on the right. Directory PDFs add
short count and filter lines under the title. The footer holds the privacy line, any Testing-mode note and "Page N
of M". ([A Ministry leader's downloads](#a-ministry-leaders-downloads)
leave out the privacy line and the display time zone's name.) Text is set in proportional DejaVu Sans with a DejaVu Serif title,
fonts matplotlib already bundles. Wrapping measures the fonts' glyph widths
and never drops a character of a value it draws, and characters the fonts
cannot draw become visible escapes. A tab becomes spaces and Unicode's own line and
paragraph separators (U+2028, U+2029) a line break, neither a code
([#4365](https://github.com/epiphany40223/parishkit/issues/4365)); XLSX and CSV
keep them. A word, and a value read as one (an amount, a
DUID, a telephone number with its extension, a date, a time, an email address),
moves whole to the next line; it breaks only where it is wider than a whole
line ([#4042](https://github.com/epiphany40223/parishkit/issues/4042)): staff
type from these files, and half an amount reads as another amount. Inside the
frame, the Family-code directory is a zebra-striped table whose heading row
repeats on every page, with each phone number and each head's emails on its own
line; Memberships to renew, Answers to your questions and Ministry
requests' [List for typing](#list-for-typing) are the same table. A table's
column is at least as wide as its longest word or value
(`pdf_design.Table.fitted`); where the page can't hold them all, a column whose
need is over a third of the page gets that third, and if that isn't enough the
widest columns give way. A Family-code file that doesn't fit so (such as one with
response dates and long email addresses) prints a record card for each Family
instead. The postal mail merge is a grid of address cards. The [participation export](#participation-graph)'s
PDF, titled with the population scope, holds the Response dashboard's
sections in page order, each page naming its population (the
[header block](#file-design) line below) and its section under the title: the
Summary table, one page with the chart in the frame's body, then the daily
table; like its picture it states no request or capture time. The
[Campaign comparison](../campaign-history/spec.md#downloads-and-sharing)
PDF is a summary (headline tiles, then full-width day-by-day charts that
flow onto following pages) followed by its table, whose type is set
smaller (`pdf_design.Table` scale) so its fifteen columns of figures fit. The
[Timeline export](#timeline-export)'s PDF is an infographic sheet
(`reports/timeline_pdf.py`): under the title, every page names the Family
in a heading of its own, larger than the detail lines (#1841), then a line
with its DUID, envelope number and any
[mode detail](#timeline-export). Page one shows one card per Summary line
in the page's order and words, the Family code's card set apart in the
warning tint with a short sensitive-data notice (or the page's words when no
code is shown), and one tile per kind of line (sign-ins and form opens,
emails, emails not sent, form progress, submissions) with its marker and
count. The timeline follows, oldest first, under the page's column headings
When, What happened and Details: lines are grouped under day headings, and
each shows its time, a marker on a vertical spine (a different shape per
kind, never color alone), its words in bold and its detail. Later pages
repeat the column headings, and a page that starts mid-day repeats that
day's heading marked "(continued)". A line taller than a page, such as one with
a long note, goes on over the next pages, where its words are marked
"(continued)" and it has no second time or marker
([#4340](https://github.com/epiphany40223/parishkit/issues/4340)).

A field/value report (additional information, Limitations, Ministry requests,
Pledges, Census changes, financial, Family test names) prints one card per record. Which columns each format
carries follows the
[downloaded files rule](../ui-conventions/spec.md#downloaded-files): every
format the same columns, with internal references left out; a card shows
every column of its CSV and XLSX row. So that a page is easy to scan:

- The first card, "About this report", shows counts and amounts as large
  tiles, then the remaining details. It leaves out what the page frame
  already states (parish, campaign, capture time, privacy and Testing-mode
  lines, and the [part of the list](#file-design) that the
  file holds). Financial stewardship's and a Ministry's own list, which have no
  Stage, give their filters and sort as words, in the XLSX too ("Search: none ·
  Sort: newest"), a search as "yes", never its text.
  The note on escaped characters appears only when the file contains one. A PDF
  without this card (Pledges, Census changes, Limitations, Memberships to renew,
  Answers to your questions, Ministry requests' List for typing, the Family-code
  directory and the mail merge) has it under the title of each page (`pdf_design.escape_note`,
  [#4340](https://github.com/epiphany40223/parishkit/issues/4340)).
  Here, and in every PDF and XLSX that has the note, it shows the codes as the
  file prints them, with one backslash.
- Each record card is titled "Name (DUID N)" ("Name (New Member)" for a
  Member added on the form), with its disposition, state or status in a
  chip on the right. The name is the Member's on Ministry requests, in a Ministry
  leader's file too, and the Family's on every other report that has one. A title
  is never empty: a record whose name is blank is titled by its DUID, or by the
  next name it has.
- A card's fields keep the columns' order, except where a report's own section
  gives another ([Pledges](#pledges), Census changes,
  [Ministry requests](../admin-portal/spec.md#follow-up-workflows)).
- The report card leaves out the digest-resolution note and the display
  and date-filter time zones (the page frame names the display time zone).
- Blank fields are left out.
- A workflow revision (a row with a Changed at time) nests under its item, headed by when and by whom it
  changed, without the item fields its row repeats; a row that continues a record (long financial share wording)
  joins that record's card.
- Two neighboring fields that each fit on one line share a line.
- A card that fits the space left on a page is never split; it moves to the
  next page. Only a card taller than a whole page splits, between lines, and
  each later piece repeats its title's first line marked "(continued)". A
  title too tall to leave room for a body line on a page is cut with an
  ellipsis.

XLSX tables share one style (`reports/xlsx_design.py`): a bold heading
row, white on the accent and as tall as its most-wrapped heading, Arial text,
a frozen heading row (and the identifying first column on Family-keyed sheets that start
with it: the Family-code directory, financial detail, additional
information, census changes and limitations; the postal mail
merge starts with the DUID and freezes only its
heading row), filters, light zebra banding as a
display rule, widths fitted to the content within limits with every text
wrapped (below), and a landscape print setup that fits one page wide, repeats the
heading row and numbers the pages. The printed footer of every sheet also says
when the file was made, in the parish's date format and
[time zone](../ui-conventions/spec.md#downloaded-files): "Downloaded February
10, 2027 at 3:04 PM EST", or "Requested …" for a report whose details give its
request time, so a printed table says how old it is without its "Report
information" sheet ([#4239](https://github.com/epiphany40223/parishkit/issues/4239)). Label/value blocks ("Report information"
sheets and a sheet's title rows) use one tinted label style; title-row values
span the width of the table below them. Every "Report information" sheet of a
report with times names their display time zone, which an Excel date can't hold,
but a [Ministry leader's](#a-ministry-leaders-downloads). A sheet about one subject (the
[Timeline export](#timeline-export)'s Family) opens with title rows: the
same label/value style above its table, a blank row, then the table, whose
heading row stays the frozen and printed one, so a printed or forwarded
sheet still says whom it is about (#1841). Styling never changes a cell's
value or type, but for the line on a long text (below). Every report workbook's document properties (Excel's File > Info) name its report as its
PDF's page title does and "ParishKit Stewardship" as its author. Its
creation time is a queued report's request time, or the download time of
Pledges, Limitations and Census changes, as its PDF's is, so a retried rendering
states the same time; System logs, which has no PDF, also states its
download time. The
[past-campaign archive workbook](../campaign-history/spec.md#archive-workbook-format) is not a
report download and is not covered.

**Texts in a table** ([#4340](https://github.com/epiphany40223/parishkit/issues/4340)).
Staff type from a sheet or its printout, so the next cell never hides the end of a
text. Every text cell of an XLSX table wraps, and its line breaks show as lines. A
column's width comes from all its rows, and counts a capital or another wide letter
for more than a small one, up to 60 (70 for Submitted text, Staff notes and Notes).
Data rows carry no height of their own: Excel and LibreOffice fit them when they open
the file, and a fixed height would stay in place when somebody sorts the rows, and cut
the text that moves there. Excel's tallest row shows about 31 lines. A text that needs
more makes its column wider where that helps, up to 120, so that the sheet still
prints. If that isn't enough, the cell begins with a line of its own: "The end of this
long text may not show here. Read all of it in the PDF or the CSV." The site makes no
PDF of a very long list, so the line names both
([#4343](https://github.com/epiphany40223/parishkit/issues/4343)); for System logs and
Ministry leaders, which have no PDF, it names the CSV alone. The whole text follows it. The lines are counted
generously, so that line may now and then stand on a text that just fits. It is the
only thing a file adds to a value, and a cell too full to hold both (Excel allows
32,767 characters) goes without it. *Rejected:* the rest of a text in a row of its
own, which breaks sorting, filtering and counting.

**Which part of a list a file holds** ([#4277](https://github.com/epiphany40223/parishkit/issues/4277)).
Ministry requests, Census changes, Pledges and Additional information say it on every PDF page, under the title,
and on the XLSX's "Report information" sheet, as Filters: "Stage: To enter by hand.
Ministry: Choir." So whoever shares the work out, or types from a pile of pages, can
tell one list from another. Only the Stage and, on Ministry requests, the Ministry are
named, the Ministry by its name. A search text never is, because it may name a Family.
With a search or another filter on, the line adds "A search or another filter shortens
this list too.", so a part is never taken for the whole. The CSV is the table alone,
and a [Ministry leader's file](#a-ministry-leaders-downloads) leaves the line out. One
function words it (`reports/file_filters.py`). Additional information's file of To
review or of Ignored holds both, so its line names both, and History's holds every
request: "Stage: Every stage and History."
([#4447](https://github.com/epiphany40223/parishkit/issues/4447)).

**The dates to type** ([#4334](https://github.com/epiphany40223/parishkit/issues/4334)).
Every entry that Staff type from Ministry requests or Pledges takes its dates from
the campaign's [commitment period](../data/spec.md#commitment-period), so both files
name it: "Commitment period: January 1, 2027 – December 31, 2027", in the parish's
date format, as a row of the XLSX's "Report information" sheet and on every PDF
page, on the line under the title, after the filters. It has no line of its own
there, which would move the page breaks; only a line too long for the page's width, with a
long Ministry name, takes a second one. Ministry requests'
[List for typing](#list-for-typing) names it in the same words after "ParishSoft
data as of", a line that always has room for it. The period is the one of the configuration
in force when the file is made; a campaign without one has no such row or words. The
CSV is the table alone, and a
[Ministry leader's file](#a-ministry-leaders-downloads) leaves it out, because a leader
enters nothing in ParishSoft. One module words it (`reports/file_commitment.py`).

A report whose page has the
[Families counted](../ui-conventions/spec.md#population-of-report-figures)
choice (the Response dashboard's participation export and Financial
stewardship) names the population it counts in the header block of every
file, in the choice's words, from the population its request captured,
never re-read when the file is rendered (the Administrator's pk-local check
R59 on [#2324](https://github.com/epiphany40223/parishkit/issues/2324)):

- **PDF:** on every page, the first line under the title reads "Families
  counted: In this campaign today" (or "Including Families that left"),
  below the title's capture-time line where the report has one.
- **CSV and XLSX:** the CSV, and each XLSX table sheet, opens with three
  label/value rows: Report (the report's title), Families counted (the
  population) and Source as of (the
  [start of the refresh](../operations/spec.md#parishsoft-data-age-and-connection)
  that read the source data, as on every page, in the display time
  zone; ISO 8601 with its offset in the CSV). The daily table's Source as of
  column says the same for each day's own data. A blank row follows, then the
  table, whose heading row stays the frozen and printed one, as on a sheet
  with title rows.

Each file's report details keep their own population row as well (Financial
stewardship's Families counted, the participation export's Population row
and column). Campaign comparison and the Response lists count one fixed
population and their pages have no Families counted line, so their files
add none.

Charts follow the [chart conventions](../ui-conventions/spec.md#charts).

### Chart engine

Every Admin chart from the [response funnel](#response-funnel) on is one
Vega-Lite specification, built by a pure function of the report's query
result (`reports/chart_specs.py`) together with a plain-language summary and
a table of its exact values. The same JSON is drawn two ways, so the portal
and the emails cannot disagree (the
[participation graph](#participation-graph) predates the engine: only its
[Response dashboard](#response-dashboard) chart is drawn by it, and its files
and email image keep their own renderer):

- **In the browser**, `chart-v1.js` reads the specification embedded in the
  page and draws it as SVG with the vendored Vega runtime, within the
  [Content Security Policy](../architecture/spec.md#web-security-and-privacy):
  Vega runs in its interpreter mode (no `eval`), nothing injects a stylesheet
  (the tooltip's is served as a static file), there is no actions menu, and
  no asset comes from a third party; the runtime's data loader refuses every
  load, since a specification carries its data inline. A chart follows its
  panel's width and is measured again whenever the panel changes width after
  it was drawn; charts in a region refreshed in place are drawn again, keeping
  their space until they are; a chart in a closed disclosure is drawn when
  the disclosure opens, since its panel has no width before then
  ([#1161](https://github.com/epiphany40223/parishkit/issues/1161)). On an
  Admin page a chart is drawn in the page's
  [colour scheme](../ui-conventions/spec.md#colour-scheme), and drawn again
  in place when it changes. A
  [converted page](../ui/spec.md#which-pages-this-governs) declares none of
  the classic tokens a specification's portal colours name, so there the
  chart draws each in the family token that took its place (its paper,
  text, borders and accent), read in the page's scheme and in light for
  printing ([#2759](https://github.com/epiphany40223/parishkit/issues/2759)). The
  Vega, Vega-Lite
  and vega-embed bundles are vendored under the static files, each pinned by
  SHA-256 with its version and source URL, with the license notices of
  everything they bundle (`reports/chart_assets.py`). vl-convert reports the
  same Vega and vega-embed releases and the same Vega-Lite minor version (no
  interface reports its patch release; the locked build embeds the vendored
  6.4.1), so the two renderers run the same code. A browser test on the component
  asserts that both charts render, take a pointer, open their table and
  follow a resize with zero policy violations or script errors.
- **On the server**, vl-convert-python renders the same specification to PNG
  (at twice its CSS size, for the report emails' `cid:` images) and SVG, without
  Node or a browser, and reports the image's CSS width and height. These are
  the engine's two formats; a report page offers neither as a download
  ([charts](../ui-conventions/spec.md#charts)). A report email's
  [participation charts block](../report-emails/spec.md#participation-charts-block)
  is the participation graph's renderer. The
  [Compared with past campaigns](../campaign-history/spec.md#digest-section)
  block's two charts are drawn by this renderer at the email's width (the
  axes and legend inside it) under the timeout name `digest_chart`, and
  retained as PNGs with the report's snapshot so a retry sends the same bytes. Each is
  an inline `cid:` image in the email's related part, never a `data:` URI,
  which Gmail does not show. A chart the renderer cannot draw fails the
  compile, which is retried; on the last attempt the report is compiled
  without any of these server-drawn charts and sent anyway, since its tables
  and text part carry every number they draw. That send keeps its comparison
  block without charts, and its saved page draws none
  either, while one ERROR `task_failed` entry (no incident) names the chart and the
  attempt. The participation chart, which the worker draws itself, is left out
  the same way, with a line in its place
  ([#3731](https://github.com/epiphany40223/parishkit/issues/3731)), and its
  entry's failure word is `digest_activity_chart`, which named the Response
  activity chart until #1370 removed it. A report email is never left unsent
  for a chart, and one chart's failure does not take out the other block's.
  Rendering happens only in workers and
  [export tasks](../background-processing/spec.md#exports-and-graph-rendering),
  never on a page view, and always in a short-lived helper process isolated
  like the mail helpers (no environment, no error text back): the worker
  kills it at its time limit and refuses an oversized specification or
  image. A kill leaves a `helper_timed_out`
  [durable timeout entry](../operations/spec.md#observability-and-health)
  naming the caller's timeout name (each caller adds its own to the
  reviewed list) and the helper `chart_render_worker`.

Each chart is accessible in every rendering. On a page the chart is a figure
whose view has the chart's name and is described by its summary, and is
followed by the collapsed exact-values table, a region named by the table's
caption. A chart that draws its values in the chart itself leaves that table
out ([#1266](https://github.com/epiphany40223/parishkit/issues/1266)) and does
not show its summary, which stays its view's description and shows only if
the chart cannot be drawn
([caption rule](../ui-conventions/spec.md#charts)); so does a chart that the
page's own table of the same values directly follows (the
[participation graph](#participation-graph)'s daily table). Its feature spec
says so (Campaign comparison's
[pledge bands](../campaign-history/spec.md#page-layout) are one): each bar, or
each band of a stacked bar, shows its figures (its count or dollars, and its
share where the chart gives one) on or after the mark or in its axis label, a
band too narrow for its label having them in the chart's legend instead, and
its tooltip and accessible
name carry the same figures. A pointer shows exact values in tooltips, and so
does a tap (`chart-v1.js` replays a tap on a chart as a pointer move, which is
what Vega's tooltips follow; a tap elsewhere closes the tooltip); the
view takes keyboard focus so a keyboard or screen-reader user hears its name
and summary, and gets the exact values from the table, or without one from
the marks' names, not the tooltips. A chart on a date, time or campaign-day
axis marks the inspected x value with the
[hover guide line](../ui-conventions/spec.md#charts) (`chart_specs.hover_guide`).
Series are told apart by dash pattern as
well as color. A layer with nothing to draw (no activity yet,
or no send to mark) is hidden from assistive technology rather than announced
as an unnamed graphic, and an activity chart with no activity still draws
its axes on explicit scales (its sends' span, or the last day by hour or
week by day, and a Families axis labelled only 0) rather than from empty
data, which Vega warns about on every draw
([#1327](https://github.com/epiphany40223/parishkit/issues/1327)); its
Families axis labels whole numbers only, never one twice. In an email the
PNG carries the summary as its alt text. Times on
an axis are the campaign's wall clock whatever time zone draws the chart, and
the axis names the campaign's zone.

## Population and calculation rules

"Active" means current promoted ParishSoft eligibility: the Families that currently match the campaign's [Families rule](../data/spec.md#campaign-families), which pages call campaign Families ([wording](../ui-conventions/spec.md#campaign-families-wording); #1393).
Every report page counts its headline figures from one population, the
historical cohort or the current campaign Families, chosen or stated as
[population of report figures](../ui-conventions/spec.md#population-of-report-figures)
sets out ([#2324](https://github.com/epiphany40223/parishkit/issues/2324)).
Historical event views retain a submission made while the Family was eligible.

A Family participates on the campaign-local date, resolved with the Campaign's
immutable timezone snapshot, of its first live submission version. Repeat
submissions never increase or move that count. Testing
submissions are excluded everywhere except the Admin views of a site in
Testing mode, where the site's mode decides which responses are shown
([answers that count now](#answers-that-count-now)).

The population scope (`scope`) is `historical` or `current`, labelled as the
shared rule says. **Current** is the pages' default (the Administrator,
2026-10-31, [#2324](https://github.com/epiphany40223/parishkit/issues/2324));
a report email's fact blocks count it too, except its Compared with past
campaigns block, which stays historical as Campaign comparison does
([daily email report parity](#daily-email-report-parity)). Its Response
funnel block is not a fact block, but counts the same Families
([#3731](https://github.com/epiphany40223/parishkit/issues/3731)). **Historical**: each
point of the
participation graph uses the ever-eligible cohort through the end of that
local day and response versions as of that instant. A Family enters the
cohort on its first Portal-eligible instant in the campaign and never leaves
the historical cohort, even if it later leaves the campaign. **Current**
applies today's Portal-eligible Family set consistently to every historical
point. The [campaign statistics](#campaign-statistics) follow the same scope,
counting the whole cohort or today's campaign Families, each with its
[value in force](#values-in-force-on-financial-stewardship). Monetary values
never derive from rounded installment displays.

Historical scope includes every Family first eligible on or before each day,
so neither its denominator nor cumulative participant count can shrink and
its percentage cannot exceed 100%. Current scope excludes Families that left
the campaign at every point.
The statistics cards have no inactive subtotal; the
[Response dashboard](#response-dashboard) ignores the retired `inactive`
query parameter so old bookmarks still load. Report email
parameters record whichever single population scope applies, so report
email parity never combines the controls.

Eligible email follows active `get_family_heads()` Members with at least one
syntactically valid normalized address. Publish privacy flags do not suppress
operational Family campaign email eligibility. **Email deliverability** further
requires at least one such address not currently suppressed after permanent
provider refusal. Statistics name these as separate populations; the
no-deliverable-email report complements the deliverable count and explains
invalid, absent, and suppressed head email without showing credential/link data.

### Answers that count now

The Administrator's rule (2026-12-12,
[#3151](https://github.com/epiphany40223/parishkit/issues/3151)): in
Testing mode most of the system works, so that staff can test it fully;
only effects seen outside it are held back (nothing is written to
ParishSoft, and campaign mail goes to the Testing recipient). It replaced
"Testing responses are for Administrators only"
([#477](https://github.com/epiphany40223/parishkit/issues/477), kept on
2026-10-31) and "the Timeline shows Production records only" (#1570).

One rule chooses whose answers a page reads: **the answers that count
now**. While the site is in Testing mode and the campaign has an active
rehearsal, they are that rehearsal's Testing answers (mode `test` and that
rehearsal epoch); in every other case they are the live answers (mode
`live`, no epoch). The rule is defined once (`response_metrics.counted_scope`,
read by `response_dashboard.counted_now`), and every page that follows it
reads through that one scope, chosen once per page, so a page, count or
file never mixes Testing and live answers. Financial stewardship, By Ministry,
Ministry requests with their contact details, Limitations and Additional
information each have one SQL selection, which takes the answers to read; the
captures of their live exports and the
[Ministry leader emails](../admin-portal/spec.md#email-ministry-leaders)'
counts read through it too (frozen migration 0276 dropped the live-only ones,
[#3903](https://github.com/epiphany40223/parishkit/issues/3903)).
Everyone who may open the page
sees them; no page has a Testing or Production control of its own
([#2324](https://github.com/epiphany40223/parishkit/issues/2324)). A page
that shows Testing answers says so. Go-live deletes the Testing
submissions, census changes and Ministry requests
([Production-transition cleanup](../background-processing/spec.md#production-transition-cleanup)).

A page updated in place after it is drawn keeps its scope too. It names
the answers it was drawn with (an opaque name of the mode and rehearsal,
`web/drawn_answers.py`), and each in-place read sends that name back: a
tab panel fetched when first chosen, a periodic re-read, a row action's
redraw and a review region's check. Once the answers that count are
others (go-live ended the rehearsal, or a rehearsal started), the read is
refused with 410 before anything is read or audited, rather than drawn
beside the page's earlier records. A fetched tab panel, a redraw or a
table's filter, sort or page choice then loads the page again, in the
current scope (a filter chosen is applied by that load); a periodic
re-read or a review check stops and asks for a reload, leaving the page
as it was drawn. A page that redraws all of its answers together (the response
dashboard, the directory) carries its Testing notice inside the region
it redraws instead.

These follow the rule today: the [response dashboard](#response-dashboard),
the [Campaign Family directory](#response-filters), the Family hub
([Timeline](#timeline)), Home's Responses tiles
([Home page](../admin-portal/spec.md#home-page)), and the
review worklists ([Census changes](#pending-census-changes), Ministry
requests with each request's follow-up page, [Pledges](#pledges),
[Limitations](#limitations) and [Additional
information](#additional-information) with each request's page), whose
items are reviewed as live ones are
([Testing answers on a worklist](../review-pipeline/spec.md#testing-answers-on-a-worklist)),
Review one at a time, the lists' menu badges and My review work,
[Financial stewardship](#financial-stewardship-detail), and each page's
export ([Testing answers in an export](#testing-answers-in-an-export)).
Report emails follow it too, with their Preview, tests and saved copies
([Testing figures](../report-emails/spec.md#testing-figures)), as do the
counts in [Ministry leader
emails](../admin-portal/spec.md#email-ministry-leaders) and their review.
The campaign comparison always reads
live answers only: it compares this campaign with finished ones.

The shared **Testing answers notice** (`components/testing-answers.html`)
is one warning notice: "Testing answers: everything on this page comes
from the campaign's current Testing rehearsal, and going live deletes it,
with every decision made on it. Nothing is written to ParishSoft." It sits
above the hub's tabs, at the top of a worklist's table region, above an
Information request and a Ministry request on its own page, above Review one
at a time's start panel and each of its pages, and at the top of Financial
stewardship, as page-load state.

**Rejected:** writing Testing answers as live ones (go-live could no
longer tell which to delete), and a Testing/Production switch on each
page (the site's mode already decides, and a reader could be looking at
the wrong one).

### Testing answers in an export

In Testing mode every page's export works, for the people and with the
columns of the Production one, and holds the answers the page shows: the
current rehearsal's and no others
([#3151](https://github.com/epiphany40223/parishkit/issues/3151)). These are
the four review lists' downloads, those of
[Answers to your questions](#answers-to-your-questions) and
[Memberships to renew](#memberships-to-renew), Ministry requests' with a Ministry leader's
Step 1 (which keep the
[published contact details only](#ministry-change-summary) rule), and the
queued exports of Financial stewardship, Additional information, the
[Timeline](#timeline-export), the [response dashboard](#response-dashboard)
and the [Campaign Family directory](#response-filters).

A file of Testing answers is never taken for a real one:

- **Its name** has `-testing`, before the time stamp of a download read on
  request (`stewardship-pledges-testing-….csv`), or after the report's name
  in a queued one (`financial-testing.xlsx`).
- **The file** has the detail **Testing mode**, "Testing answers: this file
  was made from a Testing rehearsal. Going live deletes these answers, so
  never use them as real ones." In the CSV it is the first row, before a
  blank row and the table; a CSV that opens with header rows (Financial
  stewardship's and the response dashboard's Report, Families counted and
  Source as of) has it as their last one. It is also a row on the XLSX's
  Report information sheet (and above the table of a queued report's sheet)
  and a line in the footer of every PDF page. The directory's files keep
  their own detail
  ([Testing responses](#response-filters)).
- **Its audit entries** record `report_mode` `testing`. A Production file,
  its name and its audit entries are as they were; only the directory's
  record `production`.

An export never holds other answers than its page. The page sends the name
of the answers it was drawn with, as its in-place reads do
([answers that count now](#answers-that-count-now)), and an export from a
page drawn with others is refused (409): "The answers shown on this page
changed (Testing or Production), so nothing was exported. Reload the page."

A queued export records its rehearsal in its request's and its capture's
parameters: `mode` `testing` and the rehearsal `epoch` (the Timeline's
`rehearsal_epoch_id`). A Production request has no such keys. SQL reads the
rehearsal's answers into the capture, or checks what the web supplies, and
admits only the campaign's active rehearsal (frozen migration 0237).
Additional information's Testing requests are read in Python as the list
reads them: the rehearsal's stored requests, with their decisions and
history, as a live export's capture reads the live ones, and the texts sent
before frozen migration 0238, which made no stored request. So the web
supplies them, and SQL checks that each is a stored request of that
rehearsal, or such a text of a Family with no stored request in it. The status page
shows **Mode: Testing rehearsal**. Once the rehearsal no longer counts, the
status page, Download and Retry are refused (409): "The Testing rehearsal
this export was made from has ended, so it can no longer be downloaded. Open
the report and export it again." Go-live deletes the request, its capture
and its file
([Testing records deleted at go-live](../data/spec.md#testing-records-deleted-at-go-live)).

The [Campaign comparison](../campaign-history/spec.md#downloads-and-sharing)
and the [campaign archive](../campaign-history/spec.md#archive-export) hold
live answers only, in either mode.

## Participation graph

**Access:** Admin and Staff.

The x-axis is every campaign-local date from campaign start through the lesser
of the campaign's [report end](#responses-entered-after-the-campaign-closes)
and today, using the Campaign's immutable timezone snapshot. The report end
is the end date unless Staff entered a response after the campaign closed.
The graph is stacked panels on that one shared date axis, top to bottom, each
named by its own title (so there is no legend):

- **First submissions that day:** bars of Families making their first live
  submission that day;
- **Cumulative participating Families:** a line of cumulative Families that
  have submitted under the selected population scope; and
- **Effective annual pledges,** when financial is enabled: a line of the
  effective annual pledge total at each day end, its ticks in short dollars
  ("$250K", "$1.6M").

By Administrator decision
([#720](https://github.com/epiphany40223/parishkit/issues/720), question 7)
there is no second y-axis. Two independently scaled axes made any two growing
totals draw almost the same curve, and a shared Families axis dwarfed the
daily bars under the running total. Every panel's axis is linear and starts at
zero. It is scaled to that panel's own values, with a top at the largest value
plus about 10% headroom, and its ticks step by round 1, 2 or 5 multiples. No
axis stretches to the eligible Family total, which would flatten the bars and
line; the eligible total is not drawn (the table's participation column still
states it per day). The date labels appear once, under the last panel: at even
steps and always the last day, without a regular one so close to it that the
two would overlap ([#4087](https://github.com/epiphany40223/parishkit/issues/4087)).

The chart image draws no source snapshot, request time or other provenance
text. By Administrator decision
([#575](https://github.com/epiphany40223/parishkit/issues/575)) the file
carries that provenance as metadata instead: the PNG's `Description` text
chunk and the PDF's Info `Subject`, both holding the same "Source as of … Requested
… (time zone)" text, without the internal source generation or submission
cutoff numbers ([#966](https://github.com/epiphany40223/parishkit/issues/966)).
The XLSX export keeps it in its "Report information" sheet. The "Source as
of" and "Requested" times use the zone the page was drawn in (the
browser's), which the file names
([time zones](../ui-conventions/spec.md#downloaded-files)).

The participation export (the Response dashboard's export) carries all the data on the
[Response dashboard](#response-dashboard)
([#1557](https://github.com/epiphany40223/parishkit/issues/1557)), in two
sections in page order, each with the same columns in every format:

- **Summary**: Group, Figure, Value, Share compared with Invited and Note.
  The Population group holds Families, Active Members and, with giving
  enabled, Annual pledges, Last year's pledges (all Families) and Not
  attached to a current Family
  ([#2922](https://github.com/epiphany40223/parishkit/issues/2922)), whose
  Note is its breakdown in the tile's words ("Anonymous: $1,200.00; Not in
  ParishSoft: $300.50"), then
  Data as of, the moment these were counted; the Families by stage group
  holds one row per [funnel stage](#funnel-stages) with its count. Both
  groups count the export's population scope, the one its Daily
  participation section names. A stage's share compared with Invited is given once an invitation
  has been delivered, except for Invited itself; Note is the tile's note
  (Link followed's "By link or Family code, mail scanners too") or, for an unknown figure, the
  reason the page gives for it.
- **Daily participation**: one row per campaign date, in this order:
  Campaign date, Population, First submissions, Families that have
  responded, Families in population, Cumulative participation, Source as
  of, and Cumulative annual pledges (USD) when financial is enabled.

The formats lay the sections out as every multi-section download does
([downloaded files](../ui-conventions/spec.md#downloaded-files)): the XLSX
sheets are Summary, Daily participation and "Report information", and the
PDF puts the chart between the two tables ([file design](#file-design)). An unavailable value is blank in
the CSV and the word "Unavailable" in the XLSX and PDF, never zero. No
format carries the campaign or fact-generation UUIDs, source generation
numbers or the submission cutoff
([#966](https://github.com/epiphany40223/parishkit/issues/966)). The PNG
chart alone, which only the retired `export create` offered, is gone with
it (Administrator, 2026-12-07; [#2780](https://github.com/epiphany40223/parishkit/issues/2780)); a PNG export requested before then still renders as before.

The Summary is frozen when the export is requested: the request's own
transaction reads the statistics and the funnel as the page does (the
[campaign statistics](#campaign-statistics) and the Production
[response funnel](#response-funnel) at that instant, in the population
scope of the chart being exported) and stores them in the
request's immutable capture, `stewardship_participation_export_snapshot`
(frozen migration 0142), so a response or ParishSoft update after the
request never changes the file, and a retried rendering writes the same
figures. Its guard admits two Population rows, or with giving four (a
request made before #2922) or five (forward migration 0224, which widened
0142's check for the Not attached to a current Family row). The page offers no export while the statistics cannot be read; a
request made just as they became unreadable still captures the funnel, with
every Population figure unknown and the page's reason, never zero.
The database admits a capture only for a new participation
request in the same transaction, from the web, by its requester, and
requires one on every participation request. A request stored without one
(made before that migration, or handed over by the latest-data export that
[#3902](https://github.com/epiphany40223/parishkit/issues/3902) removed)
gives a file with the Daily participation section only. The
capture is cleared when its export ends, like every export's
([point-in-time exports](../operations/spec.md#point-in-time-exports)).
A report email states a plain as-of line instead
([shared email layout](../report-emails/spec.md#shared-email-layout)),
and its chart PNG keeps the metadata. The PNG and PDF exports and the report
email draw this plot with matplotlib; the PDF sets it in the shared
report page frame ([file design](#file-design)), while the export and email
PNGs keep their own titles and layout. Each process draws one matplotlib file
at a time, because matplotlib's style settings are process-global; only
workers and export tasks draw one.

The [Response dashboard](#response-dashboard) draws the same design in the
browser with the [chart engine](#chart-engine)
([#720](https://github.com/epiphany40223/parishkit/issues/720)): the same
panels, titles, colors, zero-based axes and round ticks, each campaign date one
band of the shared date axis, and as many date labels under the last panel as
fit without overlapping, in the parish's compact date style as the exports'
ticks are. The page's daily table directly follows the chart and is its exact
values, so the chart adds no exact-values table of its own and does not show
its summary, which would only repeat that table. The table's caption names
its population in the Families counted choice's words ("Including Families
that left — exact daily values"), as do the chart's title and the exports'
Population column. The table opens newest
first, five rows per page
([#1534](https://github.com/epiphany40223/parishkit/issues/1534),
[#1537](https://github.com/epiphany40223/parishkit/issues/1537)): `date_desc`
is the default sort, so an address without `sort` opens newest first, and a
saved link with `sort=date_asc` still opens oldest first; the exports keep
their dates ascending. Its rows-per-page choices are 5, 25, 50, 100, 250 and
All ([Admin tables](../ui-conventions/spec.md#admin-tables)). The default
sort and size are left out of the page's links. Its marks and axes are hidden
from assistive technology, since their automatic names would read raw values
(ISO dates, unrounded dollars) unlike the table's. There is no
page image, so a page view draws nothing on the server.

For **Historical**, the source cutoff is the last promoted source
generation at or before the resolved end instant of that local day, selected
from permanent manifest generation/promotion metadata even if that snapshot's
membership was later compacted. The cohort comes from durable `FamilyCampaign`
first-eligibility provenance: it includes a
Family only when its immutable first Portal-eligible generation is at or before
that source cutoff and its first-eligibility timestamp is at or before the day
boundary. It does not reconstruct a union from retained intermediate snapshot
memberships. For each Family, response values come from its latest live
submission version committed at or before that instant, rather than from
whichever version is effective today. The numerator includes cohort Families
whose first live submission was accepted while eligible on or before that
instant. If no source generation exists by that boundary, the point is
unavailable rather than inferred from a later snapshot. A Family remains in the
historical cohort after leaving the campaign. For **Current**, every
point is recomputed using the current Portal-eligible Family set; a currently
ineligible Family is excluded from every series.

### Participation fact materialization

The graph is served from immutable, versioned `CampaignDailyFactSet` and
`CampaignDailyFact` records defined by the
[data specification](../data/spec.md#campaign-daily-report-facts), not from a
separate
per-day live aggregation on each request. The materializer calls the same
calculation library used for validation and creates a complete fact set for an
exact campaign, scope, promoted-source generation cutoff, effective-submission
cutoff, and campaign-timezone version. Historical scope reads immutable first-
eligibility provenance through that generation; current scope reads the exact
cutoff snapshot population. It atomically publishes that generation only
after every expected date validates; UI, accessible table, PNG/PDF, and
report email consumers never combine rows from different input generations.

A successful source promotion, live submission, qualifying eligibility change,
or approved rebuild request transactionally creates an idempotent rebuild hint.
Hints advance one durable rebuild-demand row per campaign/population scope;
they are not separate requests for every intermediate submission cutoff. The
first pending event starts a debounce window. Each new event advances the
requested source/submission watermarks and sets the due instant to the earlier
of five seconds after the latest event or 30 seconds after the first pending
event. With a healthy available worker, ordinary builds become eligible at that
instant; queue outages or an existing build can delay actual execution and are
reported through queue lag and the report's **Updating** state.

At claim time, the worker atomically freezes the latest requested inputs into
an immutable fact-set key and consumes that pending window. Only one ordinary
build runs per campaign/scope. Events during it accumulate in one new pending
window, retaining their original first-event deadline, so completion schedules
at most one follow-up build without losing newer demand. Duplicate delivery of
a hint does not advance watermarks or reset timers. Failed/interrupted work
retains its frozen inputs and is recoverable without clearing newer demand.

Once the claim step holds the deployment-wide work-order lock, it waits at
most five seconds for any one row lock, since the worker's lease renewal
waits behind it
([#3061](https://github.com/epiphany40223/parishkit/issues/3061)). When the
step cannot proceed (a lock wait reached that limit, or the window cannot be
claimed now, such as while another live builder holds the exact
generation; a generation whose exact owner holds no live lease is taken
over instead, as described below for exact requests), the attempt rolls
back and gives its claim back at once with a retry, instead of waiting out
its lease. A stopped lock wait retries after
30 seconds, then 1, 2 and 4 minutes. A window that cannot be claimed
retries a lease (60 seconds) later than that, so its attempts stay as far
apart as when each sat out its lease, and a competing build has as long to
finish. Each attempt is logged after its retry is set, with the outcome it
really got: a stopped lock wait is a timeout entry (what, limit, elapsed,
outcome). If the give-back is refused (another root has frozen the window,
the campaign is no longer admitted, or the lease was lost), the attempt
ends through lease expiry as before, and its entry says failed. Once the
inputs are frozen the worker renews its lease before it calculates. A build
has five attempts, counting both these retries and lost leases; when the
last one fails, the run fails for good with a CRITICAL `task_failed` entry
(failure `report_facts`), which opens the Background task failed incident
and its alert, so an Administrator learns that the totals stopped
updating. As with a failed fact verification, a later update that succeeds
does not resolve the incident; [six hours without another
failure](../background-processing/spec.md#how-an-incident-ends) do.

The worker rebuilds only affected dates where that is provably equivalent and
otherwise rebuilds the complete small campaign series. Historical-scope changes
normally affect the current campaign-local date and later dates; a new current-
population source snapshot can affect every displayed date. Exact-input
uniqueness still deduplicates builds after inputs are frozen. Failed or
interrupted generations remain unpublished and retryable. Publishing an older
pinned or recovered generation never moves the interactive pointer backward.

Exports pin their inputs when requested; report emails pin theirs when the
occurrence first records its report inputs, using its stored as-of boundary
(the end of its report day, or its capture instant;
[as of](../report-emails/spec.md#as-of)). These requests
never chase later submissions, including on retry. An export needs a
generation that is ready. A report email reuses an existing ready or building
generation with the same key, or builds it at once, without the ordinary
debounce and without consuming any interactive demand. Pinning protects the
required input records before the build starts.

An exact request (a report email's preparation) keeps a
generation it is building only while a run of its task holds a live lease,
measured by the database's clock. When an ordinary build's claim step finds
the generation it needs building under such a request that holds no live
lease (it is waiting out a retry, is queued again, or stopped without
finishing), the ordinary build takes the generation over and finishes it,
instead of giving its claim back until the request returns
([#3064](https://github.com/epiphany40223/parishkit/issues/3064)). It never
takes a generation from a request with a live lease, nor from any other
kind of owner. A request that returns while the ordinary build owns its
generation waits while that build's task is unfinished, whether or not it
holds a live lease, and then reuses the ready generation, so the two never
pass it back and forth. A report email's wait uses its retry attempts. A
former owner's process that outlived its lease can write no more rows:
every chunk rechecks the live lease. The database's fact guards refuse a
takeover outside this rule; if they ever refuse one the claim step decided
on, the attempt gives its claim back as for a window that cannot be
claimed, and its log entry names the refusal.

This ties the request to the ordinary build. If that build fails for good
after taking the generation over (it raises its own Background task failed
incident), the generation stays unfinished under it: a waiting export then
fails too, and a report email uses up its attempts and that send fails.
Retrying the ordinary build does not retry them; each needs its own retry
once the build is retried.

If the exact current input generation is not ready, the interactive report shows
the last complete generation only together with a conspicuous, non-blocking
**Updating** notice saying that the chart may not yet include the newest data;
it never labels stale facts current. By Administrator decision
([#575](https://github.com/epiphany40223/parishkit/issues/575)), the
Response dashboard's chart block shows no "data as of", campaign time zone or
technical-details header, and no instruction line above the chart; the
chart's as-of values are in the chart file's metadata and in its exports, and
the x-axis label names the campaign time zone. While the page is open it
follows the queued generation and shows it by itself once it is ready
([pages that update themselves](../ui-conventions/spec.md#pages-that-update-themselves),
[#1586](https://github.com/epiphany40223/parishkit/issues/1586)), so the user
never refreshes the page to check. That read records the dashboard's views
like any other (`response_dashboard_viewed` and `participation_viewed`),
each marked `automatic: true` in its audit context so it reads as an
automatic refresh, not as the reader opening the page. A pinned export or
report email waits/retries for its exact generation and fails visibly rather than
substituting a different cutoff.
Recalculation from the pinned source/submission inputs and the generation's
own pledge Edits must reproduce every stored fact, and a verification job
detects drift.

Superseded, unpinned calculated generations are automatically compacted under
[derived fact retention](../data/spec.md#derived-fact-retention). Current,
pinned, building/recoverable, and actively consumed generations stay protected.
Report selection, pinning, rendering, and drift verification use that policy's
atomic reference/read guards; no consumer assumes an unpinned old generation
will remain available indefinitely.

The UI defaults to the current scope and offers the shared, clearly
labelled Families counted choice. Changing scope updates every series
together, and every other figure on the page with it. On the Response
dashboard, pointing at or tapping anywhere in a date's column, in any panel, shows
that date's tooltip, and a faint guide line crosses every panel at that date
([hover guide line](../ui-conventions/spec.md#charts)). The tooltip has the
local date as its heading, then "First submissions",
"Families that have responded" (out of the scoped population, with
percentage) and, when financial is enabled, "Effective annual pledges", with no
explanatory text. A keyboard or screen-reader user gets every date's figures
from the daily table ([chart engine](#chart-engine)). So does a report email's
[saved copy](../report-emails/spec.md#saved-copies). The saved page of a
retired Daily digest shows its retained chart image instead: pointing at or tapping a date, or
choosing it with the date slider, draws the guide line over the image at that
date and shows a short tooltip: the local date as a
small heading, then "Families" (cumulative count), "New today" (daily count)
and, when financial is enabled, "Pledges", aligned on the colon. On a narrow
screen that tooltip sits under the chart in reserved space, so the slider does
not move; the screen-reader live text and the slider's value text keep the
fuller form: scope, local date, daily count, cumulative count out of the scoped
population with percentage, and exact pledge. Either tooltip's pledge is whole
dollars (halves round up, such as $760,410); everything else keeps exact
cents. Report URLs, pinned report email inputs, equivalent data
tables, PNG/PDF output, and structured downloads record the scope and exactly
match the displayed values.
On the Response dashboard the scope is the page's one
[Families counted](../ui-conventions/spec.md#population-of-report-figures)
choice, at the top of the page, which sets every figure on it
([#2324](https://github.com/epiphany40223/parishkit/issues/2324); see
[Response dashboard](#response-dashboard)).

#### Pledge values in the participation facts

The participation facts count each Family's pledge
[value in force](#values-in-force-on-financial-stewardship), so the
dashboard's Effective annual pledges line and daily table, the
[campaign comparisons](../campaign-history/spec.md#comparison-report) and the
[campaign archive export](../campaign-history/spec.md#archive-export) agree
with Financial stewardship on every day
(the Administrator's decision of 2026-10-26 on
[#2202](https://github.com/epiphany40223/parishkit/issues/2202)). A reviewer's Edit in force
counts on every day from the response it reviewed onward: each of that
Family's live versions from the reviewed one on carries the Edit's annual
pledge, so making an Edit changes the figures of the days before it was
made, and undoing it (Back to review) or a newer, different pledge answer
from the Family puts the Family's own answers back on those days.

A generation records two more inputs (frozen migration 0185):

- its **pledge-review watermark**, the number of pledge review rows of the
  campaign's Families when its inputs were taken. Review rows are never
  changed or removed, so it only grows, and every review action advances
  it. It is part of the generation's exact-input key beside the submission
  watermark, so an Edit, an undo or any other review makes the current
  inputs differ and a new generation is built, like a new response, so the
  dashboard shows Updating for a moment after each review action, Accept
  and Ignore included. The
  scheduler's reconciliation records it in the rebuild demand; a Family's
  response keeps the demand's watermark, so the Family portal reads nothing
  more. An export, a report email and the campaign archive export take the
  current watermark when they pin their inputs, as they take the current
  submission watermark.
- its **pledge Edits**: each Family's Edit in force when the generation is
  allocated, found with the same selection as Financial stewardship (frozen
  migration 0184's), with the response it reviewed and the Edit's annual
  pledge and frequency. The database writes them on the generation itself
  when the generation is created, and they never change, so verification
  recalculates exactly what was built however later reviews change. They
  hold at least the reviews its watermark counts: a review made between a
  request and its build is in them too, and its own, higher watermark makes
  the next generation. The database refuses a watermark ahead of the
  campaign's, and an Edit in force it cannot trace to the reviewer's Edit.

Published generations stay immutable: a newer generation supersedes them
and the older ones are compacted like any superseded generation. Archives
already imported, and exports and report email captures already made, keep
what they recorded. Generations built before 0185 record watermark zero and
no Edits, the inputs they were built from. After the upgrade, a campaign
with any pledge review has a higher watermark, so the scheduler's first
reconciliation builds one new generation per population scope with the
Edits in force, and the dashboard shows Updating until it is ready.

#### Responses entered after the campaign closes

Staff and Administrators can enter or replace a Family's response after the
campaign closes ([Open form after the campaign
closes](#open-form-after-the-campaign-closes),
[#2294](https://github.com/epiphany40223/parishkit/issues/2294)). Every
report total counts such a late response, and a pledge it changes, on the
campaign-local date Staff entered it, never moved back to the end date, so
figures already emailed never change
([#2298](https://github.com/epiphany40223/parishkit/issues/2298)):

- **Report end.** A campaign's report end is the later of its end date and
  the campaign-local date of its newest live response, counted under the
  submission watermark in question. It is the end date until a response is
  entered after the close, and then that response's day. A fact
  generation's dates run from the start date through its `through_date`,
  which the database no longer caps at the end date (frozen migration
  0192), and the current inputs take the lesser of the report end and today
  as their `through_date`. So a closed campaign's daily series runs through
  the day of its newest late response, not on to today, and the close
  itself builds nothing new. Because the report end is counted under a
  generation's or a send's own watermark, a later late response never
  changes what an earlier generation or send covers.
- **Charts.** When the series runs past the end date, the Response
  dashboard's chart, the participation PNG and PDF and a report email's
  chart draw a dashed "Campaign closed" line between the end date and the
  next day, labelled on the top panel over a paper-coloured halo (so the
  label keeps 4.5:1 over a bar), so the late days are visible but
  distinct. The chart's description adds "The campaign closed at the end
  of {end date}; the dates after it hold responses Staff entered after the
  campaign closed." The daily table and the exports list the late days
  like any other.
- **Report emails.** A send's report day is held at the report end counted
  under its own submission watermark, rather than at the end date
  ([as of](../report-emails/spec.md#as-of)), so a send after a late
  response reports that response's day, and its Campaign totals,
  Participation charts and Day by day table include it. A saved copy
  recomputes the same report day from the send's recorded watermark, so a
  send already made keeps its figures.
- **Home.** Home's Campaign Families responded tile reads each Family's
  first response, late ones included, so it agrees with the reports after
  the close as it does before. Its rule is the one definition an invitation's
  or reminder's [`families_responded`](../data/spec.md#content-and-email-templates) shares
  (`reports/responded.py`).
- **Campaign archive.** The archive export's cutoff is capped at the report
  end rather than the end date, so the file covers the same dates as the
  reports; how the file marks its late submissions is in
  [what the export reads](../campaign-history/spec.md#what-the-export-reads).
- **Comparison with past campaigns.** The comparison day stays at the end
  date, so every year is still compared like for like
  ([alignment by campaign day](../campaign-history/spec.md#alignment-by-campaign-day)).
  When responses were entered after the close, the page adds a late entries
  line under its heading: how many Families first responded after the
  campaign closed and, with giving enabled, how much the effective annual
  pledge total has changed since the end date. Its
  [XLSX and PDF](../campaign-history/spec.md#downloads-and-sharing) say how
  many Families; a report email's comparison section is unchanged.

## Campaign statistics

**Access:** Admin and Staff.

The statistics are counted over one population
([population and calculation rules](#population-and-calculation-rules)):
the historical cohort (every Family ever eligible in the campaign) or the
current campaign Families. One capture holds the inputs of both, so a page
can show either without another read. Cards show, for that population:

- its Families and their active Members (a Family no longer in the
  ParishSoft data has no Members to count, so under the historical scope
  only the Members of the Families still in that data are counted);
- its Families with eligible email, out of its Families, and percentage;
- its Families with deliverable email, out of its Families, and percentage;
- its Families with a first live response, out of its Families, and
  percentage;
- its annual pledge total, when enabled, with each Family's
  [value in force](#values-in-force-on-financial-stewardship); and
- "Last year's pledges (all Families)": every Family-linked ParishSoft pledge
  record in the mapped comparison funds and period (pledges that no current
  Family holds are never added in: they get a line of their own,
  [giving attached to no current Family](../data/spec.md#giving-attached-to-no-current-family)),
  across all Families in the source
  snapshot whatever their status, when available. Every record counts; there
  is no de-duplication. It is the only comparison figure: there is no
  per-population comparison subtotal, and only this one aggregate is captured,
  never any Family's own pledges; and
- beside it, "Not attached to a current Family"
  ([#2922](https://github.com/epiphany40223/parishkit/issues/2922)): the
  ParishSoft pledges in the same comparison funds and period that no
  current Family holds
  ([giving attached to no current Family](../data/spec.md#giving-attached-to-no-current-family)),
  never added into Last year's pledges and the same under either
  population. Its detail breaks it down: "Anonymous: $X" (a pledge naming
  no Family or Member) and
  "[Not in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft):
  $Y" (the stored `unlisted` reason: a pledge naming a Family or Member
  that ParishSoft's lists no longer include).
  The capture carries these records whole (they hold no Family key or
  DUID) with the snapshot's own count of its `unattributed` collection,
  and the read model's `summarize` (`reports/unattributed_giving.py`)
  totals them over the comparison period. It is unavailable whenever Last
  year's pledges are, with their reason, and otherwise when the snapshot
  does not hold every such record it promised: one promoted before
  migration 0223 holds none, so a campaign whose figures stay pinned to such
  a snapshot (an archived campaign's retained one) shows it unavailable for
  good. A malformed record, or a total or detail beyond the money bound
  ($999,999,999.99), makes this line alone unavailable.

Giving cards include mapped funds/period and source as-of. Missing/incomplete
source is never shown as zero: it reads Unavailable, or, in a tile, "—".

On the [Response dashboard](#response-dashboard) the cards are the first row
of its Summary panel's [stat tiles](../ui-conventions/spec.md#stat-tiles)
([#720](https://github.com/epiphany40223/parishkit/issues/720),
[#1537](https://github.com/epiphany40223/parishkit/issues/1537)), in the
page's [Families counted](../ui-conventions/spec.md#population-of-report-figures)
population ([#2324](https://github.com/epiphany40223/parishkit/issues/2324)):
Families, Active Members and, with giving enabled, Annual pledges,
Last year's pledges (all Families) and Not attached to a current Family,
whose two detail lines are its breakdown, in USD with cents like the tiles
beside it; five tiles follow the
[balanced lines](../ui-conventions/spec.md#stat-tiles) rule. The page's
help topic (`response-dashboard`; its About panel until
[#3196](https://github.com/epiphany40223/parishkit/issues/3196)) says what
the line adds up, what each detail line covers (Not in
ParishSoft: pledges naming a Family or Member that ParishSoft's lists no
longer include) and that it is never added into last year's pledges. The
Active Members tile's note says
whose Members it counts: under Including Families that left, the Members of
the Families still in the ParishSoft data; under In this campaign today,
the Members of the campaign Families. Both scopes have the note, so the
tile keeps one height when the choice changes
([no layout shift](../ui-conventions/spec.md#no-layout-shift)). The responded, eligible email and
deliverable email counts are not on the page: the Summary's
[Families by stage](#funnel-stages) row shows the responses, so the
"Responses and email reach" chart that drew those three counts was removed
as redundant (Administrator, 2026-10-18), and the retired `report
participation` that still reported them is gone (Administrator, 2026-12-07; [#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Without an observation every tile reads "—", with a
toggletip saying no ParishSoft data has been loaded yet. A pledge total that
cannot be added up reads "—" the same way, with the reason for its cause:
no giving definition for the campaign, an answer whose amount is not known
(annual pledges), or a snapshot that does not hold every pledge for
last year's period (last year's pledges, and the line beside them), or,
for that line alone, every such pledge not attached to a current Family.
No reason promises that a later refresh will fix it. Under the tiles one line, "Data as of" the
moment the statistics were counted, shows that time in the browser's own
zone, with no "UTC" label
([browser-local times](../ui-conventions/spec.md#dates-and-times),
[#1537](https://github.com/epiphany40223/parishkit/issues/1537)); the panel
shows no other time, no pledge periods or funds, and no technical details
(source generation, submission cutoff).
Choosing the other Families counted redraws the tiles and the chart in
place, keeping the chart's space until it is drawn.

## Response funnel

**Access:** Admin and Staff (`CAMPAIGN_REPORT`).

The response funnel counts distinct Families per campaign and mode at an
explicit **as-of** cutoff. Production is the default and reads live responses
and Production mail; a Testing funnel is one rehearsal epoch's responses and
that rehearsal's mail. Every count comes from a durable timestamp that no
later event can change, so the same campaign, mode and as-of instant give the
same numbers for as long as the evidence is retained (Production-transition
cleanup removes a rehearsal's records, and the campaign purge the campaign's),
as [daily email report parity](#daily-email-report-parity) requires. A cutoff
of "now" can miss rows committing at that moment; a report meant to be
reproduced uses a cutoff in the past, as report emails as of the end of the previous day do. Mail
evidence is bounded by the as-of instant alone, across every Production cycle
of the campaign, so a withdrawal and re-activation after the cutoff cannot
change an earlier reading; in Testing it is the rehearsal epoch's: that
epoch's messages, and the occurrences and skips that fell within the epoch's
lifetime. The funnel never reads Family session rows, which the
[session policy](../architecture/spec.md#identity-and-session-security)
deletes, and reports no value that later activity rewrites, such as the
furthest form step reached or a Family's current eligibility; those belong to
live views. The query returns one row per Family of the campaign with each
instant as it stood at the cutoff, so the totals, the series below and the
lists of Families behind any count all come from the same rows. It is the
installed SQL function `stewardship_family_response_v1` (migration 0050,
[#933](https://github.com/epiphany40223/parishkit/issues/933)), which the
dashboard, report emails and the
[directory's Response filter](#response-filters) all read, so their counts
cannot drift apart. The
[Response dashboard](#response-dashboard) shows its stages as stat tiles
(no funnel chart is drawn anywhere, neither on the page nor in report
emails; the daily report dropped its chart in
[#1370](https://github.com/epiphany40223/parishkit/issues/1370)),
and the
directory's [Response filters](#response-filters) list the Families behind
the counts; the
[Timeline](#timeline) shows what happened with one Family; and
a report email's
[response funnel block](../report-emails/spec.md#response-funnel-block)
states the funnel at the report's as-of moment (the end of its report day,
or its capture instant).

The Response dashboard is a live view, so it counts only the rows of its
[Families counted](../ui-conventions/spec.md#population-of-report-figures)
population ([#2324](https://github.com/epiphany40223/parishkit/issues/2324)):
under Including Families that left, the Families ever eligible in the
campaign (the historical cohort, so a Family record that never matched
the Families rule is left out); under In this campaign today, today's
campaign Families. Both sets come from the same statistics capture as
the page's other tiles, and the filter is a pure function of the rows, so
every stage and the Population tiles count the same Families. The rows
themselves are unchanged, so the directory still reads every row.

A report email's funnel has no such choice: it counts today's campaign
Families, as the ParishSoft snapshot recorded with the send selects them
([response funnel block](../report-emails/spec.md#response-funnel-block),
[#3731](https://github.com/epiphany40223/parishkit/issues/3731)). That
snapshot never changes, so the funnel still gives the same numbers later. The
saved pages of the retired daily and weekly digests keep counting every Family
record, as those emails did.

### Funnel stages

A Family counts once in a stage when, by the as-of instant:

- **Invited:** an `initial`
  [outbox message](../data/spec.md#job-outbox-and-audit-records) to it
  in the mode was delivered (its finished instant).
- **Link followed:** the
  [Family engagement record](../data/spec.md#family-engagement)'s
  `first_link_at`, the first sign-in by link or by Family code (what it
  includes is defined there). Wherever this stage is shown it is labelled "By
  link or Family code, mail scanners too" (`LINK_FOLLOWED_NOTE`).
- **Form opened:** the engagement record's `first_form_at`, which the
  backfill filled from live form baselines, or its `first_progress_at` or the
  first submission if either is earlier or the record has no form open.
- **Progressed past the first step:** the engagement record's
  `first_progress_at`, or the first submission if that is earlier or the
  record has none.
- **Submitted:** its first [Submission](../data/spec.md#submission) in the
  mode was submitted.

A submission is made from the form and passes every step of it, so a Family
that submitted had opened the form and progressed past the first step, even
when the engagement record does not say so: progress was not recorded before
the record's release (1.2.0), so Families that submitted earlier have none,
and a form open can go unrecorded. Progress is made on the form too (a
presence heartbeat can record it without a form open), so it implies Form
opened. Form opened, Progressed and Submitted are therefore nested, each at
most the one before it. Link followed stays as
recorded: a Family can sign in by typing its code instead of following its
link, so a submission says nothing about the link.

Each stage's share ("Compared with invited") is of the Invited count and can
exceed 100%: the stages are not all nested, so a Family can follow its link
or submit without a delivered invitation.

Three figures are reported beside the funnel, not as stages of it:

- **Skipped: already responded:** Families whose planned invitation was later
  skipped because they had already responded (the occurrence reason
  `family_responded`), dated by the immutable occurrence transition. A Family
  that responded before any invitation was planned has no occurrence to skip
  and is not counted here.
- **Submitted without a delivered invitation:** Families that had submitted
  with no delivered invitation by the as-of instant, whether their invitation
  was skipped or never planned.
- **Submitted more than once:** Families with more than one submission in the
  mode by the as-of instant.

Stages are not all nested: a Family may submit without a delivered invitation,
and a Family whose planned invitation was skipped because it had responded is
counted as submitted and as skipped rather than as invited.

### Response activity over time

The activity series buckets the same first instants, link followed, form
opened (as the funnel counts it, so including the first submission) and
submitted, by campaign-local hour or day, using the Campaign's
immutable timezone snapshot as the [participation graph](#participation-graph)
does; a repeated autumn hour is two buckets. Over every bucket each series
sums to its funnel total. The chart draws each quiet bucket between the first
and the last busy one as zero, so a line never suggests activity across a
silent hour or day; its exact-values table lists only the busy buckets. Send
markers name each invitation and reminder send
of the mode that had planned an email by the as-of instant (a *send* as the
[Family email history](../admin-portal/spec.md#family-email-sends) page defines
and names it: one revision of one Family schedule in one mode and Production
cycle, each keyed by its own occurrences' cycle) with its scheduled time and
how many of its emails were delivered by then, with the first and last
delivery instants. A marker's key, scheduled time and counts are
reproducible; its display name ("Reminder 2") follows the schedules as they
stand when the report is read, as on the sends page, so adding, removing or
moving a reminder later can rename an earlier reading's markers. In Testing, a
marker counts occurrences planned during the rehearsal epoch; after a go-live
is cancelled mid-cleanup, a new epoch can reuse the previous epoch's Testing
occurrences, so its emails count as invited without appearing in a marker. Interactive and emailed renderings of the series use this
one result. No Admin page draws it since
[#1537](https://github.com/epiphany40223/parishkit/issues/1537), which
retired the activity chart; the retired `report responses`, which reported
its buckets and send markers, is gone (Administrator, 2026-12-07; [#2780](https://github.com/epiphany40223/parishkit/issues/2780)).

### Response dashboard

**Access:** Admin and Staff (`CAMPAIGN_REPORT`), Testing responses
included ([answers that count now](#answers-that-count-now)).

`/admin/reports/responses/` is the campaign's one response report
([#1537](https://github.com/epiphany40223/parishkit/issues/1537), which
merged Participation into it; `/admin/reports/participation/` is gone, with
no redirect, per [#864](https://github.com/epiphany40223/parishkit/issues/864)).
Data comes first; the explanation is the page's help topic
(`response-dashboard`), which the heading's Help control opens
([page help](../ui-conventions/spec.md#page-help); its About this page
panel until [#3196](https://github.com/epiphany40223/parishkit/issues/3196)),
and the page sends `Cache-Control: no-store`. Top to bottom:

1. The heading. The other campaign reports are in the menu, so the page
   does not repeat them in a line of links
   ([navigation rule 11](../ui-conventions/spec.md#navigation-rules),
   [#2143](https://github.com/epiphany40223/parishkit/issues/2143)).
2. **Families counted**, Including Families that left | In this campaign
   today, the shared
   [population choice](../ui-conventions/spec.md#population-of-report-figures)
   ([#2324](https://github.com/epiphany40223/parishkit/issues/2324)). It
   sets every figure below: the Population and Families by stage tiles,
   the daily chart, its table and the export. While the page re-reads
   after a choice, the [working spinner](../ui-conventions/spec.md#working-spinner)
   shows beside it. It is drawn only where it can apply: not while the
   statistics are unavailable (below).
3. **Summary**: one panel of
   [stat tiles](../ui-conventions/spec.md#stat-tiles) in two rows
   (Administrator, 2026-10-18,
   [#1537](https://github.com/epiphany40223/parishkit/issues/1537)), ending
   with one "Data as of" line.
   - **Population**: Families, Active Members,
     Annual pledges, Last year's pledges (all Families) and Not attached to
     a current Family, the last three with giving enabled
     ([campaign statistics](#campaign-statistics)). "Data as of" is the
     moment these were counted.
   - **Families by stage**: Invited, Link followed, Form opened, Progressed
     past the first step and Submitted, a tile per
     [funnel stage](#funnel-stages) with its count, its share compared with
     Invited and a share bar drawing that share
     ([#720](https://github.com/epiphany40223/parishkit/issues/720)), counted
     at the database's current instant over the chosen population
     ([response funnel](#response-funnel)); Link followed's tile says it
     counts a sign-in by link or Family code, mail scanners too. Invited's own bar is full, as the
     reference the others are read against, and a share past 100% (a Family
     can follow its link without a delivered invitation) fills its bar.
     Until an invitation has been delivered the tiles leave out their shares
     and bars and the panel says so in one sentence. The three figures
     reported beside the funnel are not shown.

   The page draws no funnel chart and no "Responses and email reach" chart:
   the Families by stage tiles give the funnel's counts and shares and draw
   its bars, and the responses that chart drew are the Submitted tile, so
   both were removed as redundant. The emailed reports have drawn no
   funnel chart since
   [#1370](https://github.com/epiphany40223/parishkit/issues/1370), so no
   funnel chart remains anywhere; the Administrator can ask for one back.
4. **Daily participation**: the daily chart and its table, in the chosen
   population ([participation graph](#participation-graph)). Before the
   chart has a day, the panel says "No campaign dates to show yet. The daily
   table starts on the Campaign start date and gains a row each day."
   ([empty tables](../ui-conventions/spec.md#empty-tables-and-lists),
   [#1828](https://github.com/epiphany40223/parishkit/issues/1828)).
5. **Export**: the export buttons **Export XLSX**, **Export CSV** and
   **Export PDF**, with no sentence on what they export
   ([export actions](../ui-conventions/spec.md#downloaded-files)), which
   export all the data on the page
   ([#1557](https://github.com/epiphany40223/parishkit/issues/1557)): the
   Summary (every Population and Families by stage tile, with its
   share and note, and the Data as of time) and every daily row of the chart
   shown ([participation graph](#participation-graph);
   [file design](#file-design)). While no complete chart has
   been calculated, or other campaign work holds new exports, the buttons are
   shown unavailable with the sentence that says why
   ([prerequisite gates](../ui-conventions/spec.md#prerequisite-gates)). The
   page no longer offers the latest-data export, and no command requests one
   (Administrator, 2026-12-07; [#2780](https://github.com/epiphany40223/parishkit/issues/2780));
   the export itself, with its records, is gone too
   ([#3902](https://github.com/epiphany40223/parishkit/issues/3902)).

The page shows counts only, never a Family's name or identifier; the
directory's [Response filters](#response-filters) list the Families behind
each count. The Lists of Families panel and the activity chart that the
earlier Response dashboard showed are gone
([#1537](https://github.com/epiphany40223/parishkit/issues/1537)).

The URL carries only closed choices and the browser's zone. Which
responses are shown follows the site's mode, never the page
([#2324](https://github.com/epiphany40223/parishkit/issues/2324), which
removed the page's Responses shown choice): in Production mode the page
reads live responses and Production mail; in Testing mode, while the
campaign has an active rehearsal, it reads that rehearsal epoch and is
labelled as Testing, for every reader, Staff included: the
[answers that count now](#answers-that-count-now) (the Administrator,
2026-12-12, which replaced
[#477](https://github.com/epiphany40223/parishkit/issues/477)'s
Administrators only). Testing mode with no rehearsal to read shows the live
responses, as Production mode does, and as the directory's
[Testing responses](#response-filters) do. Every part of the page follows
the rehearsal, the statistics, the daily chart and the export included
([#3151](https://github.com/epiphany40223/parishkit/issues/3151)), and
counts an edited Testing pledge at the Reviewer's value, as Financial
stewardship does
([values in force](#values-in-force-on-financial-stewardship),
[#3173](https://github.com/epiphany40223/parishkit/issues/3173)). The
pledges of last year are real ParishSoft figures in either mode. No
calculation is stored for a rehearsal: the daily chart is calculated each
time the page is read, by the calculation a Production one has
(`reports/testing_dashboard.py`), so it is never behind the Summary and the
page has no Updating notice; its days start at the rehearsal's first answer
when a draft took one before the campaign's start, as a
[report email's](../report-emails/spec.md#testing-figures) do. The export
counts the rehearsal again when it is requested and keeps its Summary and
its days in its own capture. While ParishSoft data is missing, the page says
the figures can't be read right now and to reload it, since nothing prepares
them in the background. If
the rehearsal ends while the page is being read, the page says there is
nothing to show; its next view shows the live responses. A
`mode` parameter, which links made before this change carry (Testing
report emails among them), is refused (400) like any unknown parameter,
as on the [Timeline](#timeline), with no alias
([#864](https://github.com/epiphany40223/parishkit/issues/864)).
`scope` is the Families counted choice (`current`, the default, or
`historical`); `page`, `sort` and `size` are the daily table's; `timezone` is
the browser's ([participation graph](#participation-graph)). The removed
activity chart's `grain` is still accepted, and ignored, so old bookmarks
load. Every choice is an
[in-place control](../ui-conventions/spec.md#in-place-controls): no reload,
the reader's scroll position and focus on the chosen link kept, the charts
drawn again, and the address replaced (so Back does not step through the
choices). The Admin portal
[requires JavaScript](../ui-conventions/spec.md#javascript-requirement), so
there is no no-script form.

Each view reads the funnel, the statistics and the daily chart's figures
once, all inside the report's one
[campaign read guard](../data/spec.md#campaign-read-guards) with its role
recheck. When the statistics or the daily facts cannot be read from their
inputs, the Production page still shows the Summary's Families by stage
row, with no Families counted choice, and in the choice's place one fixed
line naming the Families it counts: when only the daily facts cannot be
read, the statistics still give the populations, so the row counts the
address's `scope` ("Families counted: In this campaign today"); when the
statistics cannot be read, it counts every Family of the campaign and the
line says so ("Families counted: every Family of the campaign, until the
population statistics can be read."), so a `scope` is never silently
ignored. Instead of the other rows and panels, one line says they are unavailable right
now, with no zero assumed, and that they appear by themselves; a database or
guard failure still answers the report's unavailable page. The line never
tells the reader to reload the page
([pages that update themselves](../ui-conventions/spec.md#pages-that-update-themselves),
[#1586](https://github.com/epiphany40223/parishkit/issues/1586)): the
page's figures status stays beside it and keeps watching, through the same
passive, unaudited status read as the **Updating** notice, at a fixed
60-second pace and with no Updating notice of its own (its address carries
`retry=1`, the only value `retry` takes, and only for the dashboard; any
other is refused with 400). Once a generation other than the newest one
when the page was drawn is ready (any ready one, when there was none), the
page re-reads itself once, as it does for newer figures. So when only the
ParishSoft data is missing ("They appear here by themselves after the
first ParishSoft update completes"), the page waits for the generation that
update builds; when the daily facts could not be read (a busy generation is
already passed over for the next candidate, so what is left seldom clears
by itself), the page waits for a different generation too, rather than
re-reading itself, and recording an automatic view, about once a minute
while nothing has changed. A view records `response_dashboard_viewed` with
its outcome, and `participation_viewed`, started and
then succeeded or failed (failed, too, when its panels were unavailable);
neither copies a reported value. The browser draws the charts; a
page view never renders an image on the server.

### Response lists

The five response list pages (`/admin/reports/responses/<list>/` and their
`csv/` downloads: Families that submitted, started but did not submit,
invited but never opened, submitted more than once, and ParishSoft data to
check) were removed
([#933](https://github.com/epiphany40223/parishkit/issues/933)). The
[Campaign Family directory's Response filters](#response-filters)
are the only way to list those Families, in Production and Testing, with
Family codes, contact details and the queued
CSV, XLSX and PDF export (the Response dashboard's Lists of Families links
into them were removed with that panel,
[#1537](https://github.com/epiphany40223/parishkit/issues/1537)). Per the Administrator's rule against legacy
addresses ([#864](https://github.com/epiphany40223/parishkit/issues/864)),
the old addresses are not redirected or aliased: they are 404.

The `submitted` and `more-than-once` lists' **Entered by Staff** column (how
many of a Family's submissions Staff entered through
[Open form](#open-form)) is intentionally dropped with them: the
directory marks a Family "(entered by Staff)" only when Staff entered its
current response, and the Family's [Timeline](#timeline) shows each response Staff entered.

Their audit event types (`response_<list>_list_viewed` and
`response_<list>_list_exported`) and closed context values (`report_mode`,
`report_filter` with the lists' Show keys, `search_used`, `snapshot_id` and
the `report_sort` column tokens,
[#556](https://github.com/epiphany40223/parishkit/issues/556),
[#851](https://github.com/epiphany40223/parishkit/issues/851)) stay in the
audit vocabulary and in System logs' wording, so earlier entries still
validate and read; nothing records them now.

### Timeline

**Access:** Administrators and Staff see the full timeline
(`CAMPAIGN_REPORT`; the Administrator's decision of 2026-10-19 on
[#1774](https://github.com/epiphany40223/parishkit/issues/1774), which
replaced Staff's summary-only view, the decision of 2026-10-04 on
[#523](https://github.com/epiphany40223/parishkit/issues/523)). Both
may [export](#timeline-export) it
([#1799](https://github.com/epiphany40223/parishkit/issues/1799)). Ministry
leaders have no access.

`/admin/reports/families/<family>/` (**Timeline**) answers "what happened
with this Family?" and "did you get my response?" for one Family of the
current campaign. It replaced the Family timeline page
([#1570](https://github.com/epiphany40223/parishkit/issues/1570)) at the same
address, so nothing is redirected or aliased
([#864](https://github.com/epiphany40223/parishkit/issues/864)); the name
"Family timeline" is retired from the page, its navigation and its help.
People's own timelines (Administrators, Staff and Ministry leaders) are
each user's [Timeline](../admin-portal/spec.md#user-timeline) under Users,
which shares this page's table and filter rules; a user who is also a
ParishSoft Family member sees that Family's summary and lines there too,
and this page names the Family's users for Administrators
([Family part](../admin-portal/spec.md#user-timeline-family-part),
[#1867](https://github.com/epiphany40223/parishkit/issues/1867)).

`<family>` is the Family's campaign record id, an opaque random identifier
like a Mail message's; the Family's name, DUID, envelope number and code never
enter the URL. The page is the Family's
[information hub](../admin-portal/spec.md#family-information-hub): a header
strip, then tabs, the first of which (Timeline) holds everything described
here. The heading is the Family's name, but the browser title is "Timeline"
alone, so browser history does not keep the name. Every
Admin table that names a Family links the name to this page through one
shared helper (the `{% family_link %}` template tag), drawn only for roles
that may open the page (the shared rule is in
[Family and Member names](../ui-conventions/spec.md#family-and-member-names)):
the [Campaign Family directory](#campaign-family-directory)
(each row), the header's Find a Family box (each match; see
[Admin navigation](../admin-portal/spec.md#admin-navigation)), the
[Financial stewardship](#financial-stewardship-detail) Family table, Census
changes, Update ParishSoft's newest check, Ministry requests, both
Limitations tables, Families on the form now, the Additional information
request page's heading, each Weekly report item, Refused addresses and each
Refused address page, and Families the form cannot open. The
names stay unlinked where the page must not open a Timeline: the Additional
information queue (each name is already the link to its request, and the
request page links the Timeline), Go-live's Testing responses and the
chosen-Family test send (Testing only), and the examples of a refused
ParishSoft load. Sent mail's Recipient links a Production Family email's
Family here; every other Recipient stays the button that lists everything
that recipient was sent, in place
([#1562](https://github.com/epiphany40223/parishkit/issues/1562); see
[Sent mail](../admin-portal/spec.md#sent-mail) for which), and the Mail
message page follows
[#1563](https://github.com/epiphany40223/parishkit/issues/1563). Its breadcrumb
parent is the Campaign Family directory. The page reads the
Family's records at the database's current instant (**Counted at**).

Data comes first: the heading with the Family's name (the directory's
surname-and-heads name from the latest ParishSoft data; "Timeline" alone when
that data no longer has the Family, whose line then starts with the shared
[Not in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
badge), a line with its DUID, its envelope number, its Registration date when
ParishSoft has one
([#3306](https://github.com/epiphany40223/parishkit/issues/3306)) (and the hub's
[Last portal action](../admin-portal/spec.md#hub-header-strip), for both
roles), with no link to the directory (the Admin menu has it), a line with
the campaign's name and Counted at, then, in the Timeline tab, a summary that both roles see:

- **Submitted:** Yes, with the first submission's time and, after more than
  one, how many and the latest, noting any that Staff entered for the Family
  through [Open form](#open-form); or "Not yet".
- **Last email:** the last email sent to the Family (Invitation, Reminder N,
  Submission receipt or a chosen-Family test email), planned last among those
  not cancelled (a cancelled email was never sent), with its time and outcome
  in plain words: Delivered (the mail service accepted it, which does not
  prove it reached the inbox), Failed (also for an
  [email that failed before it was sent](../admin-portal/spec.md#emails-that-failed-before-they-were-sent)),
  Not sure it arrived, or Still sending.
  No email content is shown. Sent mail, its state filter and the Mail
  message page name each email's state in the same words, from one shared
  table, adding where a Still sending email is (queued, waiting to retry, or
  being handed to the mail service) and Not sent (cancelled). The Admin
  status bar, the pause and resume pages, the Mail queue's Family send
  panel, Family email history and the test-email results use the same
  words.
- **Family code**, for users who may see Family codes (`FAMILY_CODES`:
  Administrators, and Staff with the
  [Family pledges designation](../spec.md#family-pledges-designation); the
  code is neither decrypted nor shown otherwise), as the directory shows it,
  with **Open form** (described below), as the directory has. A Staff
  member without the designation reads one line in their place, "Family
  code and Open form": "Offered only to people designated to see individual
  Family pledges. An Administrator gives this on Users, with the box “Can
  see individual Family pledges”."
  ([#4046](https://github.com/epiphany40223/parishkit/issues/4046)); it
  says nothing about the Family. Unlike the
  directory, which explains Open form in its page help, the page says
  nothing more about it (the Administrator's choice on #590; the directory's
  banner moved to its About panel in #2143, and the panel's words to the
  `family-directory` help topic in #3196). Open form is a
  disabled button with its reason beside it when the
  Family has no code for the campaign, when the campaign is not the current
  one, or when ParishSoft no longer lists the Family as active and
  registered (#1331), and while the campaign itself refuses it
  ([when Open form is unavailable](#open-form), #3142), the refusals Open
  form's hand-off makes.
- **Test email**, for Administrators while the campaign is a Testing draft:
  [Send to the Testing recipient](#send-to-the-testing-recipient).

While the Family is in the campaign's No-reminders WorkGroup, both roles see
"Reminders skipped: in ParishSoft WorkGroup" with its name: the WorkGroup
whose Families are skipped now, which is the previous one while a rename
waits for a refresh (#1305); while the named WorkGroup is missing in
ParishSoft and the earlier set is kept, it is the configured name.
Both roles also see whether campaign email can reach the Family (or why
not), the furthest form step reached and when the Family was last seen on the
form (live values of the
[Family engagement record](../data/spec.md#family-engagement)), **People in
this Family who are users** when there are any (each linking the user's
[Timeline](../admin-portal/spec.md#user-timeline-family-part); never their
Admin activity, which stays on that Administrator-only page), and the
timeline table described next.

**Records shown.** The page shows the
[answers that count now](#answers-that-count-now)
([#3151](https://github.com/epiphany40223/parishkit/issues/3151), which
replaced #1570's Production records only): while the site is in Testing
mode and the campaign has an active rehearsal, every tab (the summary and
timeline, the Family and Member tabs, Financial stewardship and
Additional) reads that rehearsal's records, for Staff as for
Administrators; otherwise Production records. The scope is chosen once per
page view and passed to every read, and the page's in-place reads keep it
([answers that count now](#answers-that-count-now)), so a page never
mixes the two. There
is no Production or Testing control, and a `mode` in the address is
refused as an invalid filter (400). While it shows Testing records, a
warning notice above the tabs says "Testing answers: everything on this
page comes from the campaign's current Testing rehearsal, and going live
deletes it, with every decision made on it. Nothing is written to
ParishSoft." The tabs' rows offer their
[row actions](../admin-portal/spec.md#testing-answers-in-the-hub). Go-live
deletes the rehearsal's records, after which the page shows nothing of
them. The [export](#timeline-export) holds the records the page shows.
Emails,
submissions, form opens and the engagement record carry their mode (and a
Testing one its rehearsal epoch). A
sign-in is the durable `family_login` audit event, which
carries no mode, so it is shown only when the system was in the page's
mode at that instant (from the runtime mode transitions, and for Testing
within the rehearsal's lifetime); a sign-out or session end
belongs to the Family session its sign-in started, so it is shown exactly
when that sign-in is. The empty states are true in either mode: a Family
with no response in the mode shown "has not submitted" its answers yet.

**Timeline table.** A [shared Admin table](../ui-conventions/spec.md#admin-tables)
with one row per line and the columns When, What happened and Details. It
is newest first (the Administrator's decision on #590); When is its one sort
heading, which reverses the order in place. Rows at the same instant are
listed in the order the Family took them in, reversed with the rest newest
first, so each line still reads as happening when it did in both
directions. A Family has few lines, so the table
shows them all, with no paging or row navigator. When is as wide as its
longest one-line date and time (in the browser's time zone) and its
padding, no wider ([#2251](https://github.com/epiphany40223/parishkit/issues/2251)),
leaving the rest of the width to What happened and Details. What happened keeps a
minimum width, so its heading and the words its lines start with
(Submissions, Reminder, Invitation) never wrap mid-label at 1280 px; on a
phone the table's own box scrolls sideways, as a focusable named region,
and the page does not
([#2197](https://github.com/epiphany40223/parishkit/issues/2197)). Its
lines are:

- each Family email with its outcome (including Not sent (cancelled)),
  linked to its Mail message page for Administrators (Staff cannot open
  that page, so their lines are not linked);
- the invitation skipped because the Family had already responded (the
  [funnel's](#funnel-stages) skip), which stands in for that invitation's
  cancelled email, so the one planned email is listed once; likewise each
  reminder not sent because the Family is in the campaign's
  [No-reminders WorkGroup](../background-processing/spec.md#family-invitations-and-reminders)
  (#861);
- each sign-in, labelled as possibly a mail scanner checking the link,
  except one Staff started through [Open form](#open-form), which reads
  "Staff opened the form" and never names who
  ([#795](https://github.com/epiphany40223/parishkit/issues/795));
- each **Signed out** (the Family chose Sign out, or its form
  [signed out by itself](../parishioner-portal/spec.md#form-state-and-navigation)
  at the idle limit because a keepalive had no answer, `family_logout`) and
  **Session ended** (the system ended the Family's form session, for
  example after a submission or when the mode or the campaign changed,
  `family_session_ended`); a session that otherwise timed out records
  neither. A new sign-in in the same browser ends the earlier session in
  the same transaction, so that end has the sign-in's instant: it reads
  **Earlier session ended** (replaced by a new sign-in) and is listed as
  happening just before that sign-in in both sort directions (below it
  newest first, above it oldest first), so it never reads as the new
  session ending;
- each form open, getting past the first step and the furthest step
  reached;
- each submission, noting when Staff entered it for the Family and when no
  receipt was sent because the Family had no email address;
- each census change and Ministry join or leave the submission asked for
  ([Timeline request lines](#timeline-request-lines));
- each review action Staff, Administrators and Ministry leaders took on the
  Family's answers ([Timeline review lines](#timeline-review-lines)).

Staff see every line, as Administrators do (#1774), except that pledge lines
need the [Family pledges designation](../spec.md#family-pledges-designation).
The page keeps one reduced view for a role that holds `CAMPAIGN_REPORT` without being Staff or
an Administrator (no such role exists today): it reads only the sign-ins,
session ends and engagement record behind the
[Last portal action](../admin-portal/spec.md#hub-header-strip), and keeps
only the lines that can be it, so no other line reaches that page.

**Filters.** One compact filter bar above the table (it wraps on a phone)
narrows the lines; it is an
[in-place control](../ui-conventions/spec.md#in-place-controls) of the
page's one table region, and the Summary is not filtered. Its choices are
closed values in the address (`kind`, `start`, `end` and the browser's
`zone`), so a reload or bookmark keeps them, and the When sort keeps them
too:

- **Kind:** All (the default), Family form activity (form opens, progress
  and submissions), Emails (every email line and the not-sent lines),
  Sign-ins and sign-outs (sign-ins, Staff opened the form, Signed out,
  Session ended and Earlier session ended), Census and Ministry requests
  (the [request lines](#timeline-request-lines), `kind=requests`), or
  Reviews (the [review lines](#timeline-review-lines)). All includes the
  request lines
  ([#2023](https://github.com/epiphany40223/parishkit/issues/2023)): there
  is about one per item the Family asked for, as the review lines are, so
  they do not drown the rest the way a user's Pages viewed would. A user's
  timeline adds
  Admin actions and Role changes; a Family's shows only the kinds it can have
  ([conditional fields](../ui-conventions/spec.md#conditional-fields)).
- **From** and **Through:** whole days in the browser's time zone, as on
  System logs, placed as UTC bounds on the server (so a daylight-saving day
  is 23 or 25 hours); either may be blank. A From after Through, or a day
  without the browser's zone, is refused (400).

With every line filtered out, the table says so and names the way back
(choose All and clear the days). Every time is shown in the browser's time
zone.

**The table updates itself.** The Timeline table is a
[list that others add to](../ui-conventions/spec.md#pages-that-update-themselves)
([#2197](https://github.com/epiphany40223/parishkit/issues/2197)): every 60
seconds a decision on a pledge, an email sent or a sign-in joins it without
a reload. The part it waits for is the Timeline panel (its filter bar and
table). A read that brings a line also brings the summary fields a
submission changes, Submitted, Last email, Furthest step reached and Last
seen, so after a paper form entered from this page in another tab, Submitted
no longer says Not yet
([#4447](https://github.com/epiphany40223/parishkit/issues/4447)). While
filters leave the new line out they wait, like the table. A field that grows by a
line would move Open form under the pointer, so the read also waits while the
pointer is over the summary; focus there doesn't hold it, because it stays on Open
form after its click. The rest of the summary is drawn when the page or tab is
opened.

**Audit and reads.** Each view admits the report read, reads the Family
under the campaign read guard with the role recheck (a Family of another
campaign is refused like a missing one), decrypts the code under the
credential key-set lock as the directory does, sends `Cache-Control:
no-store` and records one `family_timeline_viewed` audit event ("Someone
opened a Family's timeline") whose subject is the Family's opaque campaign
record id, with the campaign and the outcome and no name, DUID, code,
filter or shown value, as a Mail message view names its message. A Family
that is not found in the campaign (an unknown id, or another campaign's
Family) is refused without an audit row, as a Mail message that is not found
is, so no row pairs a campaign with a Family that is not in it. Recording
which Family was viewed lets a later review see who looked at whom, and a
view left unrecorded could never be filled in; the Administrator confirmed
it on 2026-10-05 ([#477](https://github.com/epiphany40223/parishkit/issues/477)).
The table's own re-read (above) is automatic: it never extends the
sign-in, and it sends a digest of the lines the table drew, so an answer
with the same lines is empty and records nothing, while one with changed
lines records the view with `automatic: true` in its context, as a
report's automatic re-read does (#1620, #2197).
The subject is a soft reference with no foreign key, like other report
access audit (see
[audit records](../data/spec.md#job-outbox-and-audit-records)). The
reads are a handful of small statements and none runs per row: the emails,
form opens and submissions through their Family indexes, the skips through
the campaign's invitation schedules, and the sign-ins, sign-outs and session
ends in one read through the audit's event-type and time index, which scans
the campaign's Family session events rather than one Family's. The
[review lines](#timeline-review-lines) add one statement, which also
reads the [request lines](#timeline-request-lines), plus two for the
Ministry names when there is a Ministry line, only while the Timeline tab is
chosen. The filters narrow the lines in memory, so they add no statement.

#### Timeline review lines

The timeline lists each review action taken on the Family's answers through
the stream pages and the [review pipeline](../review-pipeline/spec.md)
([#1774](https://github.com/epiphany40223/parishkit/issues/1774)), one line
per stored decision, with the Kind **Reviews**. The lines come from each
stream's own stored decision history, the records the review pages already
keep, never from the audit log, whose context deliberately names no item or
value. Nothing new is stored or audited: the page's one
`family_timeline_viewed` event covers them.

Each line's **What happened** is the action in the pipeline's words: a
decision reads as its
[pipeline vocabulary](../review-pipeline/spec.md#pipeline-vocabulary) word
(Accepted, Accepted (edited) or Ignored), undoing one reads **Back to
review**, and the other steps read **Added by the parish**, **Withdrawn**
(a census change the parish added, taken back), **Entered by hand**,
**Entered by hand cleared**, **Handled**, **Handled cleared**, **Edited**,
**Edit cleared** or,
for a step that changes no decision or stage (a note, a contact attempt or a
move to Contacting), **Follow-up updated**. A census, Ministry or
Additional information line is worded from the item's state before and
after the step, so the words never depend on what the row is called in
storage. A pledge or Limitations row records the step's own decision, so
its line reads as that decision; a Limitations Back to review of a
Handled answer, which records Accepted again (To handle), reads **Back to
review**, as a fresh Accept after the Family changed its answer reads
**Accepted** (#2071). A census change that a resubmission carried
over with its decision and Reviewer's value (the same answer, neither
resolved nor cancelled, under the rule before the reviewed form) starts from
what it carried, so its first step reads as what the reviewer did. A
reviewed-form response carries no decision, so its new change starts from
none, even with the same answer as the change it replaced (#2028). **Details** names the item and who acted:

- a census change: the field and whom it is about ("Email address for Smith, Anne",
  "Home address for the Family"), the Member named as the Family answered,
  else as ParishSoft has them. A change that took back a
  [report about a Member](../review-pipeline/spec.md#reports-taken-back-after-they-were-entered)
  says so on every line ("Deceased (taken back by the Family) for Smith, Anne",
  "New Member (removed by the Family): Smith, Anne"), since the report's own
  lines have the same steps;
- a Ministry request: Join or Leave, the Ministry and the Member, and a
  decided request's outcome in Ministry requests' words;
- Additional information: "Additional information";
- a pledge: "Pledge", and on an **Accepted (edited)** line the Reviewer's
  value as [Pledges](#pledges) shows it ("Pledge; Reviewer's value:
  $1,300.00, Quarterly"), with the reviewer's share methods when the Edit
  changed them, each with any Other text, on the page by its short label
  where one is set ([short labels in tables](../ui-conventions/spec.md#short-labels-in-tables),
  [#2198](https://github.com/epiphany40223/parishkit/issues/2198)) and in the
  PDF by its full label ("Pledge;
  Reviewer's value: $1,300.00, Quarterly; share methods: Online giving",
  [#2177](https://github.com/epiphany40223/parishkit/issues/2177)). Where the
  Family's answer that the Edit was made on differs, it follows, as Pledges words
  it: "(Family's answer: $12,000.00, Monthly)", with its share methods when the
  Edit replaced or cleared them. Once the Family sends the form again with the
  reviewer's values left in it, no page but this line has that answer
  ([#4374](https://github.com/epiphany40223/parishkit/issues/4374));
- a Limitations answer: the answer in [Limitations](#limitations)' words
  and whom it is about ("Cannot participate in any Ministries for Smith,
  Anne", "Cannot attend Mass or prayer services for the Family");
- then "by" and the acting user's address ("Former portal user" when the
  user record is gone, as Ministry requests says). A line never shows a
  value the Family gave or a reviewer typed (the Member tabs show them),
  except a pledge Edit's Reviewer's value and the Family's answer it replaced,
  which only a reader of Pledges sees (below), and the value that a census
  change's **Edit cleared** line removed ("Mobile phone for Smith, Anne;
  Reviewer's value removed: (202) 555-0123"), which only a reader of Census
  changes sees and no other page has
  ([#4376](https://github.com/epiphany40223/parishkit/issues/4376)). It shows no
  note, since notes can hold personal detail, except on a Back to review line
  (below);
- on a **Back to review** line, then "note:" and the note the step was
  recorded with, when it has one
  ([#1893](https://github.com/epiphany40223/parishkit/issues/1893)). The
  note is shown only to a reader who may open that stream's work page,
  where the same note is already on the item's row: Census changes for a
  census line, Ministry requests (for the request's Ministry) for a
  Ministry line, Additional information for an Additional information
  line, Pledges for a pledge line and Limitations for a Limitations line.
  A reader who may not sees the line without it. The Administrator
  chose this on 2026-10-21 ("If staff can see the changes in
  Census/Ministry work pages, it's ok for them to see the changes
  (including back to review) in the timeline, too"); it is an exception
  for Back to review, whose note is the reason for the undo, and every
  other line keeps showing no note.

In this release the lines cover the decisions stored today:

- Added by the parish
  ([#2023](https://github.com/epiphany40223/parishkit/issues/2023)): a
  Ministry request Staff added (Add on Ministry requests) reads **Added by
  the parish** for the step that added it, not Accepted, and its later
  steps read as any request's. A census change Staff added (Add on Census
  changes, `stewardship_census_addition`) reads **Added by the parish**,
  and each later step (`stewardship_census_addition_resolution`) reads
  **Entered by hand**, **Back to review** (the worklist's Not entered yet,
  whose note follows the Back to review rule above, for readers of Census
  changes) or **Withdrawn**; a Withdraw of an entered addition, which
  stores a reopening and the withdrawal together, is one Withdrawn line.
  Its Details name the field and whom it is about, as a census line's do,
  then who acted. An addition belongs to the Family, not to a response, so
  its Member is named as the Family's latest response answered, else as
  ParishSoft has them;

- census: each Administrator review (Accept, Ignore, Back to review, Edit,
  Clear edit and Use the Family's value anyway,
  `stewardship_proposal_review`) and each Staff or Administrator resolution
  (Entered by hand, Ignore and Back to review,
  `stewardship_proposal_resolution`);
- Ministry: each follow-up edit (`stewardship_ministry_revision`), by Staff,
  an Administrator or a Ministry leader, and each Entered in ParishSoft tick
  set or cleared (`stewardship_ministry_roster_entry`); a tick that Back to
  review's undo clears
  ([#1840](https://github.com/epiphany40223/parishkit/issues/1840)) is part
  of that one Back to review line, not a line of its own;
- Additional information: each follow-up edit
  (`stewardship_information_revision`);
- pledges: each Accept, Edit, Ignore, Back to review and Entered by hand
  (`stewardship_pledge_review`), including a Cannot contribute financially
  answer, which is decided on Pledges and reads "Pledge" too;
- Limitations: each Accept, Ignore, Back to review and Handled
  (`stewardship_limitation_review`).

Those are every stream's stored decisions, Staff's Add included (above).
Two kinds of step are not Timeline lines: Update ParishSoft's writes
([#1758](https://github.com/epiphany40223/parishkit/pull/1758)) and the
refresh checks (Confirmed, Entered incorrectly, Not seen in ParishSoft,
attributed to the system,
[#1741](https://github.com/epiphany40223/parishkit/pull/1741)); Census
changes and the other review pages show them. Adding them would read
their own records the same way. Lines are read from the Family's responses
among the records the page shows (**Records shown**, above), so in Testing
they are the current rehearsal's decisions and otherwise Production's, never
both, and only while the Timeline tab is chosen; the
[timeline export](#timeline-export) always includes them.

Administrators and Staff see the same review lines, except pledge lines, and
the same Back to review notes, since Staff review every stream. A pledge line
is listed only for a reader who may open [Pledges](#pledges): an
Administrator, or Staff with the
[Family pledges designation](../spec.md#family-pledges-designation)
(#2071, #3018). Ministry
leaders cannot open the page; if a leader view is ever added, a leader would see only decisions on requests for the
Ministries they lead, as Ministry requests scopes them, and never a census,
financial, Limitations or Additional information line.

A Back to review line made by the retired `followup
information-update` command (#2780) shows the item's Staff notes as that
command saved them (the whole edited text), since that command stored the
notes along with the revision.

#### Timeline request lines

The timeline lists what each of the Family's responses asked the parish to
change, so Staff answering "what did this Family do?" see it beside the
sign-ins, submissions and emails, without opening Census changes or
Ministry requests
([#2023](https://github.com/epiphany40223/parishkit/issues/2023)). The
lines have the Kind **Census and Ministry requests** and come from the
records the review pages already keep (the response's census changes,
`stewardship_proposed_change`, and Ministry requests,
`stewardship_ministry_request`); nothing new is stored or audited. Each is
at its response's submission time, listed just after that response's
**Submitted a response** line:

- **Asked for a census change**, with Details naming the field and whom it
  is about as a census [review line](#timeline-review-lines) does ("Email
  address for Smith, Anne", "Home address for the Family", "New Member:
  Smith, Anne"). An answer that
  [took back an entered value](../review-pipeline/spec.md#taken-back-after-it-was-entered)
  says so after that, without the value;
- **Asked for a Ministry change**, with Details naming Join or Leave, the
  Ministry and the Member ("Join Altar Servers for Smith, Anne").

A line never shows the value the Family gave (the Member tabs show it). A
response that only repeats an item still open from the Family's earlier
response lists no line for it: a census change carried over with the same
answer (the rule the review lines' carried decision uses) and a Ministry
request that replaced the same join or leave still in progress. A reviewed
form's request chosen again over a decided one (an Ignored join ticked
again, or the Family's own Ministry over an Edit into another) is asked
again, so it is listed. A response's request lines share its instant and
keep a steady order among themselves, in either direction of When: the
Family's first, then each Member's in
[household order](../ui-conventions/spec.md#order-of-a-familys-members), by
field. So a
Family that submits again with the same answers is not listed twice. A
request or change Staff added has no such line: it is the **Added by the
parish** review line. The review steps on each item stay review lines, so
a request line's status and outcome are read from those.

The lines are read with the review lines, from the same responses, in the
same statement and only while the Timeline
tab is chosen; the [timeline export](#timeline-export) always includes
them. Administrators and Staff see them, as they see the review lines; the
reduced view keeps none, and Ministry leaders still cannot open the page
(if a leader view is ever added, the review lines' leader rule applies).

#### Open form

**Open form** lets Staff fill in the form for a Family over the phone
([#529](https://github.com/epiphany40223/parishkit/issues/529)). It is a
CSRF-protected POST, from the [timeline](#timeline) or the directory, for
users who may see Family codes (Administrators, and Staff with the
[Family pledges designation](../spec.md#family-pledges-designation)); it is refused, with one plain page, unless the Family is in the current
campaign with a code, may use the Family form, and the campaign admits Open
form now ([below](#open-form-after-the-campaign-closes)). The page names the
reason only to a user who may open forms; otherwise it gives none. A
signed-in Admin's refusal is audited as a
denied `family_form_opened` (the Admin and the Family asked for, no reason).
The POST carries the address of the page it was clicked on as `next`, and
Back from the new tab returns there: only the Campaign Family
directory or this
Family's own timeline is accepted; anything else, including another host or
an address over 1,024 characters,
falls back to the timeline, so `next` is never an open redirect. The
directory's address carries only the filters and sort a link to it may carry
(Campaign mail can reach, the mailing columns, Response and its columns,
ParishSoft data to check), so those survive
([#4354](https://github.com/epiphany40223/parishkit/issues/4354)). The page
number and every other filter don't. While a name search or an exact Family
code is applied, it is the plain directory: neither ever enters an address
or the tab's history, and the other filters alone would be a different
list. The server drops a query that the directory would refuse in a link
(another field, or an unknown, blank or repeated value), so Back then opens
the plain directory. Open form stores a
single-use hand-off in Valkey for one minute, keyed by the SHA-256 of a fresh
256-bit secret and bound to the signed-in Admin and their session, records a
`family_form_opened` audit event (the Admin, the Family's opaque record id,
the campaign; never the code or the secret), and opens a new tab that posts
the secret straight to the Family form. The secret and the code never appear
in a URL, log or audit. The Family form takes the hand-off with one atomic
read-and-delete, so it cannot be replayed to start a session later, checks
that the Admin's session is still live and that the Admin may still see
Family codes, and then signs the tab in as the Family through the ordinary
code sign-in, recording `family_assisted_login` (the Admin and the new
Family session). Every refusal shows the same page, and a used or expired
hand-off counts against the browser's address like a wrong code. A response
submitted in that session records the Admin in its `entered_by_id` (frozen
migration 0065). The Admin's session is checked only when the hand-off is
redeemed: if it ends later (the Admin signs out, or it times out) while the
Family tab is open, the Family session continues until its own timeout, like
any Family session, and a response submitted in it is still marked as
entered by Staff. The Admin's access, by contrast, is checked again on every
request of the Family session Open form started
([#3036](https://github.com/epiphany40223/parishkit/issues/3036)), as it
stands at that request. Once the user who opened it can no longer use Open
form (demoted below Staff, Staff without the
[Family pledges designation](../spec.md#family-pledges-designation), or
removed or disabled), whatever change took the access away, every later
request of that Family session is refused as an ended Family session's is,
so nothing more can be submitted in it. Access is judged at each request,
not when it changes: a loss undone before the session's next request (a
designation removed by mistake and given back, say) ends nothing. The tab
shows the "Your session has ended" screen, in its
[words for Staff](../parishioner-portal/spec.md#form-state-and-navigation),
at its first refused request: its presence beat (within 30 seconds while the
tab is visible), a
keepalive, a form load or Submit. The end is recorded (the session revoked,
and "Session ended" on the Timeline) by the first refused Family page load,
presence beat or keepalive. A refused form load or Submit records nothing,
as for any ended session, but the tab keeps sending presence beats, so the
next one records it. If the tab is closed, or stays hidden until the
session would have timed out, no "Session ended" is recorded; the session is
refused all the same. The check is the assisted sign-in's own SQL
(`stewardship_export_authorized_v1` and `stewardship_pledges_authorized_v1`
for the session's `assisted_by_id`; a database test keeps the two alike),
two small indexed lookups in the active users list, so it needs no session
index and no schema change. Only a session Open form started is checked: a
Family's own sessions, codes and links are never touched by it. Pages and
lists say only "Entered by Staff", never who: who opened the form is in the
System logs. The receipt email is the ordinary one. No Family code or link is
created, replaced or cancelled, so emailed codes and links keep working.
The Family-side refusal page names no reason ("This Open form request did
not work. Choose Open form again in the Admin portal."), so it never
misleads; the Timeline's disabled Open form, with its reason, is where a
lasting reason shows. Under those words are two full-width buttons:
**Return to Campaign Family directory**, the primary, where Open form is
([#4403](https://github.com/epiphany40223/parishkit/issues/4403)), then
**Return to the Admin portal**, to the Admin portal's Home
([#3096](https://github.com/epiphany40223/parishkit/issues/3096)). When the
hand-off's own answer is a refusal for too many attempts (429) or for
sign-in being unavailable (503), it shows the Family portal's "Sign-in
temporarily unavailable" page, but with those same two buttons in place of
"Try signing in again", and without the parish's sign-in help for Families
([#3114](https://github.com/epiphany40223/parishkit/issues/3114)). When
Family maintenance is on or the access gate's configuration check fails,
the gate answers first and Staff get the ordinary Family page. Only
Staff ever post a hand-off, so no Family sees it; a Family's own code and
link keep their own pages. Staff's other ways out of the session lead back
too: **Cancel and sign out** goes to the
[Campaign Family directory](#campaign-family-directory) (in a tab whose
session has ended, or that another Family's Open form has since replaced, it
ends nothing and shows the ended screen, whose buttons go to the directory and
to the Admin portal's Home, per
[Availability and entry](../parishioner-portal/spec.md#availability-and-entry)),
and the thank-you
page leads to the directory or to Home
([Review and submission](../parishioner-portal/spec.md#review-and-submission)).

The form in a session Open form started looks like the Family's own, so a
notice at the top marks it: "Opened by parish staff with Open form.
Responses submitted here are marked as entered by Staff."
([#3096](https://github.com/epiphany40223/parishkit/issues/3096)). It
follows the [Testing banner](../parishioner-portal/spec.md#testing-mode)'s
rules: an icon beside its words, never colour alone, on every step, Review,
the thank-you page and the form's status screens. It sits directly under the
Testing banner when both show, in the region they share, heard once by a screen reader as the
[Testing mode](../parishioner-portal/spec.md#testing-mode) section says
([#3115](https://github.com/epiphany40223/parishkit/issues/3115)). The
server draws it, and the ended screen's words for Staff, when the
page is served, from the session's own record of who opened it
(`assisted_by_id`), never from anything the browser sends. Both are display
only: they decide nothing about who may open, see or submit the form. A
Family's own page is served without them, not with them hidden, so it never
holds a link to the Admin portal.

The notice first says whose form it is
([#4352](https://github.com/epiphany40223/parishkit/issues/4352)), because
the form itself shows only a surname, which two Families can share: the
Family's name as [Campaign Family directory](#campaign-family-directory)
gives it, never translated, then "Envelope number *number*", or "Family DUID
*number*" for a Family without an envelope number (0 counts as none). While
the ParishSoft data gives no name, it shows the number alone. When the Family
has already submitted, the notice is a warning instead of information, and
ends "This Family already submitted on *date and time*, online." or
"…, entered by Staff.", then "If you are entering an older paper form, ask
the Family first." That is the Family's latest response when the page was
served, in Testing the current rehearsal's, with its time in the browser's
zone. Nothing is refused or asked at Submit: the last Submit still counts
(#3371). After an accepted Submit that last paragraph goes, since a newer
response counts then, and the notice is information again. If any of this
can't be read, the failure is logged and the form opens with the "Opened by
parish staff" words alone. The page is never stored, so a tab restored later
is drawn again for the session its browser has then, and a tab left open
keeps its own Family's name while its form can no longer be submitted. A
Family's own page holds none of this, and nothing is read for it.

A browser has one Family session, so a second Open form ends the first. When
that would lose answers, Open form asks first
([#4353](https://github.com/epiphany40223/parishkit/issues/4353)), wherever it
is offered: the directory, a Family's Timeline and a user's Timeline. The
shared [confirmation
dialog](../ui-conventions/spec.md#row-actions-and-confirmation), "Open this
form?", says "A form that isn't finished is open in another tab. Opening
this one ends it, and answers not yet submitted there are lost.", with **Open
this form** and **Cancel**, which has the focus. It is asked only while a form that Open
form opened, in another tab of the same browser, would itself warn before
being left: typed and not submitted, or a Submit without an answer yet. The
Admin page asks the tabs when it is shown or focused and when the pointer or
the focus reaches the button, not at the click, so that the click (or the
dialog's button) opens the new tab itself and no pop-up blocker stops it. The
button opens the form of the Family whose Open form was clicked, even if the
page redrew, filtered away or replaced that row while the question was open.
A tab that doesn't answer within 0.3 seconds, because it is closed or the
browser put it to sleep, counts as none, and the form opens as before; so does
a browser without `BroadcastChannel`. A form that Open form opens says so to
the other tabs, and one there with answers not submitted then checks its own
session once, although hidden, with a presence beat, which renews nothing. If
it is refused, that form ends as after any refused beat, so that a form already
ended isn't asked about; if not, it goes on answering. Nothing is stored, and
only the words "ask", "unsent", "opened" and "sent" pass between the tabs,
never an answer or a name. A Family's own form never answers.

Open form also works in Testing mode for the current draft
campaign while the portal admits Testing sign-ins, which is before the
campaign's start too
([Testing use of real credentials](../architecture/spec.md#testing-use-of-real-credentials)):
it signs in with the
Family's real code into a Testing session of the current rehearsal, so its
response is a Testing response, its receipt goes to the Testing recipient,
and go-live deletes it with the other Testing data.

Where Open form would be refused, the page says so before the click
([#3142](https://github.com/epiphany40223/parishkit/issues/3142)). One server
rule (`assisted_entry.refusal`) decides for the Timeline, a user's Timeline,
the directory and the Open form POST, which refuses for the same reasons
before it stores a hand-off. For the campaign it reads the admission the
hand-off itself applies (`lifecycle.staff_entry_admitted`) and names why it
says no (`lifecycle.staff_entry_refusal`), so the pages and the hand-off
agree on the campaign's dates and state. In Testing mode, a campaign those
admit also needs its current rehearsal, which the hand-off's sign-in is bound
to and the scheduler makes, normally within minutes of a new draft or a
deploy ([real credential lifecycle](../architecture/spec.md#real-credential-lifecycle)).
The rule reads it from the campaign's credential state, once per page: the
directory's [Testing notice](#campaign-family-directory) uses the same read
([#3154](https://github.com/epiphany40223/parishkit/issues/3154)). From Start
go-live until Confirm Production, Stop or Cancel, the same read finds the
go-live gate closed: the scheduler makes no rehearsal then, so the rule gives
"Not available for this campaign now.", never the wait's words
([#3170](https://github.com/epiphany40223/parishkit/issues/3170)). The
reasons, each shown in these words:

| When | Words |
| --- | --- |
| The Family has no code | Not available: this Family has no code for this campaign. |
| Another campaign | Not available: this is not the current campaign. |
| The Family left the campaign | Not available: in the latest ParishSoft data this Family is no longer in this campaign, so it can't use the Family form. |
| Before the start date, in Production | Not available until the campaign starts on (date). |
| A Testing draft whose end has passed | Not available: this Testing campaign's dates have passed. |
| A Testing draft with no rehearsal yet | Not available: this campaign's Testing rehearsal has not started yet. The scheduler makes it within a few minutes when the campaign's dates haven't passed and the parish data from ParishSoft is up to date. |
| An archived campaign | Not available: this campaign is archived. |
| A restore review | Not available while a restore review is under way. |
| A Testing draft during go-live, or any other refusal of the campaign | Not available for this campaign now. |

A Family's own reason comes before the campaign's, since the start date does
not cure it. The date is the campaign's start date, a
[calendar date](../ui-conventions/spec.md#dates-and-times) that is never
shifted. The [directory](#campaign-family-directory) shows only the
campaign's reason. Only users who may use Open form see any of this. The
Admin-side refusal page gives everyone else "This Family's form cannot be
opened now." in the reason's place, as it does when the reason is not known (a
Family it cannot find, or a service that is down). Either way it ends "Close
this tab and reload the Admin portal.", never advice to try again: a reloaded
page offers Open form only if the campaign's dates and state, and in Testing
its rehearsal, allow it. A refusal that comes from none of these is not
foretold: the Family-side page makes it, with no reason. One case is known:
Start go-live between Open form's click and the new tab's sign-in. Once
go-live has started, the pages foretell it.

##### Open form after the campaign closes

Staff and Administrators can always use Open form to submit or resubmit a
Family's response for the current campaign, before or after the campaign
closes, with no cutoff date
([#2294](https://github.com/epiphany40223/parishkit/issues/2294),
Administrator decision 2026-10-27). Families themselves stay closed out after
the end, exactly as before ([after the campaign
ends](../parishioner-portal/spec.md#after-the-campaign-ends)): only the
session Open form's hand-off creates gets past the close, never a Family's
own code, link or session.

- **Bound to the hand-off.** Redeeming the hand-off signs in through its own
  SQL function, `stewardship_family_assisted_login_v1` (frozen migration
  0188), not the Family's `stewardship_family_login_v1`. It takes the
  Family's code (never a link) and the Admin portal session named in the
  hand-off, requires that session to be live and its user a current
  Administrator, or a Staff member with the
  [Family pledges designation](../spec.md#family-pledges-designation)
  (frozen migration 0228), and records that user on the new Family
  session (`stewardship_family_session.assisted_by_id`). Only that function
  writes the column, and the session's guard keeps it immutable. That
  user's access is then checked again on every request of the session, as
  [above](#open-form). The Family's own sign-in is unchanged and still
  refuses after the end.
- **What is admitted.** That session's admission
  (`lifecycle.staff_entry_admitted`) is the Family portal's, plus the
  current Production campaign once it has started and while it is
  `scheduled`, `active` or `closed`, whether or not the close has been
  processed yet. A Testing draft past its end, a Production campaign not yet
  started and an `archived`
  (or later) campaign stay refused; an installation runs one campaign and
  has no archive flow, so in practice the campaign stays closed. The form,
  submit and receipt guards admit the closed campaign for that session only.
- **Kept through the close.** Processing the close revokes every Family's own
  session, as before, but not a session Open form started
  (`stewardship_token_campaign_effects_v1`, frozen migration 0188), so Staff
  entering a response at the moment of the close keep their unsaved work and
  can still submit it. The session's ordinary 60-minute idle and 4-hour
  limits still apply.
- **Everything else is unchanged.** The hand-off stays single-use, one
  minute, bound to the Admin's browser and session, audited, and
  CSRF/origin-checked as above; the response records `entered_by_id`, gets
  the ordinary receipt email, and flows into the
  [review pipeline](../review-pipeline/spec.md#submitted-stage) like any
  other. Scheduled Family mail stays off after close. The Timeline and the
  directory keep offering Open form after close; it shows unavailable, with
  its reason, only where it genuinely cannot be used
  ([above](#open-form)).
- **Late.** A response submitted at or after the campaign's end is late.
  Its Timeline line's detail adds "Late: after the campaign closed", and
  every [review worklist](../review-pipeline/spec.md#review-worklist) row
  from it carries a **Late** chip beside its Submitted time (the shared
  `status-badge`, read as "Late: after the campaign closed"), as Financial
  stewardship's date carries its Staff chip. The files of the lists with a
  Submitted column (Census changes, Limitations, Pledges, Additional
  information and, since [#4386](https://github.com/epiphany40223/parishkit/issues/4386), Ministry
  requests) say the same words last in the row's Stage, not beside the time,
  which stays a date in the XLSX; a Pledges PDF card, whose Stage is a chip,
  says them after its Submitted time
  ([#4329](https://github.com/epiphany40223/parishkit/issues/4329)). Ministry
  requests' List for typing has no such column, and doesn't say it. A
  [census change that the parish added](#census-add) after the end
  is no response, so neither the page nor a file marks it Late
  ([#4343](https://github.com/epiphany40223/parishkit/issues/4343)). The Timeline's and the
  directory's help topics (`timeline`, `family-directory`; their About
  panels until #3196) say that Open form works after close and that such a
  response is marked Late.
- **In report totals.** A late response, and a pledge it changes, count in
  every report total on the day Staff entered it, as
  [responses entered after the campaign closes](#responses-entered-after-the-campaign-closes)
  says.
- **A campaign with no response before its end.** The campaign records the
  time of its first live response once, and only for a response inside the
  campaign's dates. So if no Family at all responded before the end, the
  first late response cannot be recorded: Open form signs in, but the
  database refuses the submission (the campaign control guard,
  `stewardship_control_guard_v1`), the request fails with a server error,
  and nothing is saved. This is a known limit, not a plain refusal yet. A
  campaign with even one response before its end, as every real campaign
  has, is not affected.

#### Send to the Testing recipient

**Send to the Testing recipient** sends one Family's real invitation to that
address, so an Administrator can open its link and walk through the
form as that Family ([#3235](https://github.com/epiphany40223/parishkit/issues/3235)). It is
[Try this email as real Families](../admin-portal/spec.md#production-transition)'
send for one Family and the invitation the schedule sends: the same signed
review, eligibility, tests in progress, tickets, worker and delivery, with
no send, message or database rule of its own. What that section says of a
test holds for this one: it goes only to the Testing recipient, needs no
acknowledgement, keeps the Family's code and link as they are, and, once
delivered, counts for go-live ([#4168](https://github.com/epiphany40223/parishkit/issues/4168)),
which the dialog says.

- **Where.** In each directory row's **Contact details**, last, as **Test
  email**, so the row keeps its height, its columns and its one button; and
  in the Timeline tab's summary, after Family code. A user's Timeline
  leaves it out. While it is offered, the directory's notice that codes work
  in Testing tells an Administrator where it is.
- **Who and when.** Only an Administrator, as for the send itself, whether or
  not they may see Family codes. It is drawn only while the current campaign
  is a draft in Testing mode whose schedule sends an invitation; otherwise it
  is absent.
- **Unavailable.** While it can't be used for now the button is greyed but
  focusable, with its reason under it
  ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)), in the
  words that page uses: no rehearsal yet, go-live in progress, Family links
  not made, campaign work in progress, or "Can't be sent: …" with the
  Family's own reason.
- **The dialog.** The button opens the
  [review dialog](../ui-conventions/spec.md#review-dialog), "Send this
  Family's invitation to the Testing recipient?". Its first line, on its own,
  is "Nothing goes to the Family."; then it names the Family and the address
  the email goes to, and says that the Family code in it is real and keeps
  working after go-live.
  Its accept button is **Send 1 test email**. The server checks everything
  again for the dialog: a reason the page did not know yet, or ten tests
  already on their way ("Ten Family tests are on their way, the most at
  once. Try again when one finishes."), shows there with Send unavailable.
- **The result** is "Test email requested at (time). Look in the Testing
  recipient's inbox." on the reserved line under the button, which takes
  focus ([after Apply](../ui-conventions/spec.md#review-dialog)). The page is
  not read again, so the directory keeps its filters, page and place
  ([UI-R-010](../../ui-conventions/spec.md#controls-and-saving)). Should the
  directory's table be redrawn while the dialog is open, the result shows on
  a reserved line above the table instead, and after Cancel focus goes to
  the table.
- **Send checks again**, under the work lock and in the database's own ticket
  guard. A page or dialog left open across go-live therefore sends nothing:
  once go-live has started the review is out of date (409), and in Production
  it is refused (403), even one already sent. A review sent twice makes one
  test. A review that is out of date for any reason says "This review is out
  of date, so nothing was sent. Close this, then choose Send to the Testing
  recipient again.", never to reload, which would lose the directory's
  filters.

Both posts go to `/admin/reports/families/link-email/` (`family_link_email`),
which names the Family by its opaque record id in the POST body only.

#### Timeline export

The full view offers **Export this timeline** (the shared [export
buttons](../ui-conventions/spec.md#downloaded-files) for XLSX, CSV and PDF,
in the browser's time zone), the shared export lifecycle's `family_timeline`
kind (ADM-11 PR 8g, frozen migration 0063, unchanged by #1570).
Administrators and Staff may use it: Staff see the full timeline since #1774,
and frozen migration 0144 (#1799) opened the export's capture
trigger, request guard and request authorization to a current Staff member
as well. Its form posts to `reports/families/<family>/exports/`; a Ministry
leader, who cannot open the page, is refused there and by the capture's SQL.
Regenerating or downloading another requester's timeline export stays
Administrator-only, as for every shared export. The file holds no links, so
Staff's email lines are as unlinked there as on their page. The form carries
the format, the browser's time zone and a one-time request key, and nothing
else; the export is of the records the page shows (the capture's `mode`),
the current rehearsal's in Testing
([Testing answers in an export](#testing-answers-in-an-export)). The file holds every line of the timeline,
whatever the page's Kind and day filters show, and keeps the title "Family
timeline", since it is always about one Family. The file can hold the
Family's live code, so creating it is audited like the Campaign Family
directory's exports. The request captures what the page shows,
through the page's own reads, inside the campaign's export lock: the
Family's name, DUID, envelope number, email reach and the Reminder WorkGroup
holding it now (the page's Reminders line), the mode, the page's Summary
(submitted and when, the last email, the furthest step and the last time the
Family was seen) and every timeline line with its time, words and detail,
into an immutable `stewardship_timeline_export_snapshot`. A Back to review
line's detail carries its note exactly as the requester's page shows it
([review lines](#timeline-review-lines)), decided for the requester when the
capture is taken, so a file never holds a note its requester could not
read on that stream's work page. The file follows
its page
([Downloaded files](../ui-conventions/spec.md#downloaded-files)): its table
is the page's Timeline table, When, What happened and Details, with the lines
oldest first; the Family's identity line and the Summary panel are its report
information, with the page's words in the page's order (Family, Family DUID,
Envelope number, the mode, Counted at, Submitted, Last email, Family code,
Reminders, Campaign email can reach this Family, Furthest step reached, Last
seen). The Submitted detail ends as the page's line does, with "Entered by Staff" or
how many of the responses Staff entered
([#4329](https://github.com/epiphany40223/parishkit/issues/4329)), counted
from the captured lines, so a retried file says the same.
The file leaves out the identity line's Registration date
([#3306](https://github.com/epiphany40223/parishkit/issues/3306)). The mode
detail is there only for a Testing capture; a Production file states no mode, as the directory exports (#1841). The report
information also names the campaign, from the request's configuration, so
the PDF's frame shows it above the title as every Admin PDF does. The XLSX's
Timeline sheet opens with [title rows](#file-design): Family, Family code,
Campaign, any mode and Counted at, in the report information's words and
time zone, then the table. For a Family the data no longer has, Family is blank and a
ParishSoft status detail right after it reads
[Not in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft),
which the PDF's Family heading and the XLSX's Family title row show in
place of the name, as the
page's heading shows its badge. As for every shared export, the CSV is the
table alone; the XLSX's Report information sheet and the PDF's summary cards
carry the rest, including the code. The PDF is an infographic sheet
([File design](#file-design)); its Sign-ins and form opens kind counts the
sign-out and session-end lines too, its Requests kind (the page's Census
and Ministry requests) counts the
[request lines](#timeline-request-lines), and its Reviews kind counts the
[review lines](#timeline-review-lines). The page builds its timeline in
Python,
so the web supplies that document; the capture trigger admits it only from
the web login, for a current Administrator or Staff member (a Testing
capture too, of the campaign's active rehearsal only, since migration 0237),
an admitted campaign, the active configuration and a Family of that campaign
(with its DUID), with the document's keys and value types checked and its
size bounded, and sets the event count itself. The bound is 1 MiB of JSON
since migration 0144 (it was 128 KiB): the review lines (#1774) made a busy
Family's file longer, and 1 MiB holds several thousand lines, far beyond
any Family's timeline. A document over it is refused like any malformed
capture, with no message of its own: the bound was raised rather than
given a "too many lines" error (#1799). The Family code is never
captured: the worker decrypts it into the file, under the key-set lock,
only when the requester may see Family codes and held the
[Family pledges designation](../spec.md#family-pledges-designation) under
the configuration the export was requested under. Such a file, which can
also hold pledge lines, then needs the designation for its download too, in
the service and in SQL (`stewardship_export_request_authorized_v1`,
migration 0228, #3018): a requester who loses the designation can no
longer download it. The status page, download, Retry, Cancel and the short
download window are the shared
[point-in-time](../operations/spec.md#point-in-time-exports) lifecycle's.
The request records `export_requested` with its line count, and the download
`export_downloaded`, never a name, code or line of text.

## Additional information

**Access:** Admin and Staff; both may record its review decisions.

The page is the Additional information stream's
[review worklist](../review-pipeline/spec.md#review-worklist)
([#1685](https://github.com/epiphany40223/parishkit/issues/1685)), at the
same address. Its stages, words and per-role actions are the
[review pipeline](../review-pipeline/spec.md#additional-information-stream)'s;
this section adds only what is particular to the stream. While the site is
in Testing mode, the rows are the current rehearsal's requests, reviewed
as live ones are
([Testing answers on a worklist](../review-pipeline/spec.md#testing-answers-on-a-worklist)),
through the same selection, `stewardship_information_report_v3` (frozen
migration 0238).
One row per `AdditionalInformationItem` shows, in the Admin table
[column order](../admin-portal/spec.md#table-column-order): Family (surname,
then heads, as on the
[Campaign Family directory](#campaign-family-directory);
the name opens the Family's Timeline), Family DUID, the Family's answer (its
text, shortened, as a link to the request's own page, which shows it in
full), Stage, Submitted, Last decision (who, when, the note) and the row's
actions. There is no Baseline (the parish holds nothing for this text before
the Family writes it) and no Reviewer's value (the stream has no Edit).

The filters are always open: **Stage** first, To review by default, each
choice with its count, then a search (Family name, DUID, the text and Staff
notes). There is no submitted-date filter: the four review worklists offer
the same kinds of filter, and the Administrator judged a submitted date
range not useful (2026-10-20,
[#1888](https://github.com/epiphany40223/parishkit/issues/1888)). History,
a Stage choice of its own after the stages, lists requests a later answer from the Family replaced
(superseded) or cleared (withdrawn); Every stage counts the current
requests only. The installed SQL selection searches the shown name (surname,
then heads), as the directory does, and the Family surname, which that name
leaves out when no head shares it, so either surname finds the Family
([#2320](https://github.com/epiphany40223/parishkit/issues/2320)); the table
sorts by Family (surname, then that name), Family DUID and Submitted
([#960](https://github.com/epiphany40223/parishkit/issues/960)). A Family
the data no longer has has no name: the page shows the
[ParishSoft status](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
badge in its place, and marks a Family no longer in this campaign beside
its name (#1216), by the same test as Financial stewardship and the
Response dashboard: whether it still matches the campaign's Families
rule, which for a campaign on the legacy rule is ParishSoft's active flag
and registration at the parish (schema migration 0197,
[#2335](https://github.com/epiphany40223/parishkit/issues/2335)).
No chart or summary sits above the table: the counts are the Stage choices'.
The search and filters travel in POST bodies; the one address a link may
carry is a Stage alone (`?stage=<value>`, a
[My review work](../review-pipeline/spec.md#role-views) card's,
[#1818](https://github.com/epiphany40223/parishkit/issues/1818)), and any
other query string, or a Stage the filter does not offer, is refused with
the page's plain-language filter error (a 400). The removed date filter's
`start`, `end` and `zone`, in a query string or a POST body (a page drawn
before #1888), are ignored, never refused. The page's address carries
its Stage the same way (To review is the plain address), so a reload after
an in-place answer draws the same Stage.

Staff and Administrators decide each request as the pipeline's
[role-specific actions](../review-pipeline/spec.md#role-specific-actions)
allow: on a To review request, **Accept** (the parish will follow it up: To
handle) or **Ignore** (nothing to follow up); on a To handle request,
**Handled** once the follow-up is done, or **Back to review**; on an
Ignored request, Back to review, with an optional note
([#1889](https://github.com/epiphany40223/parishkit/issues/1889)); on a
Handled request, Back to review, which needs a note saying why and returns
it to To handle, clearing its completion (who and when) and keeping the history
([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage)).
Each decision takes an optional note, which becomes the request's
Staff notes (the export's and the search's); a decision with no note keeps
the notes as they were. The bulk bar records
Accept, Ignore, Back to review or Handled on every ticked row, all or none.
There is no Add (the stream records what the Family wrote) and no
assignment ([follow-up workflows](../admin-portal/spec.md#follow-up-workflows)).
A Family that writes different text again creates a new request, To review,
and the earlier one goes to History with its decision, as before
([Follow-up records](../data/spec.md#follow-up-records)); the same text
again creates nothing, so the request keeps its stage.

The stages replace the former "Follow-up needed" and "Follow-up completed"
choices, which each request still stores
([existing state to stage](../review-pipeline/spec.md#existing-state-to-stage)):
To handle is "needed, not completed" and Handled is "completed". Each
decision is one immutable Staff revision with its decision, note, actor and
time, paired with the `information_updated` audit event, which names only
the versions. A request whose latest revision was saved before schema
migration 0126 with follow-up not needed reads as Ignored, since a Staff
member chose that; a request no Staff member has saved is To review.

Each request's own page shows the submitted text in full, its disposition and
replacement link, whether a weekly digest already reported it (a report email,
which replaced the weekly digest in #1786, records no such mark), its Stage,
the Family's **Contact details**
([#1595](https://github.com/epiphany40223/parishkit/issues/1595)) and the
request's history, each entry worded by its decision (Accepted, Ignored,
Back to review, Handled; an entry saved before migration 0126 by its
follow-up choices). Decisions are made on the worklist, not on this page;
its link back opens the worklist. The Contact details are so Staff
can reply without looking the Family up in ParishSoft: the Family record's
email addresses and phones, then those of each active head of household
(the heads the page's Family name lists), each under its own name. Other
Members, such as children and inactive heads, are deliberately not listed:
the heads are who Staff reply to. The details come
from the same ParishSoft data the page names the Family from. The values are
operational contact, as Administrators and Staff see it on Ministry requests
([Ministry change summary](#ministry-change-summary)): ParishSoft's publish
flags do not hide them. Source text that is not a valid address is shown
with "not a valid address; fix in ParishSoft", as the
[directory](#campaign-family-directory) shows it, and a detail
with no value reads "None recorded". A Family the data no longer has shows
no details and says so. If the data is replaced while the page is read,
the section says the details appear by themselves once the newer ParishSoft
data can be read, and the page
[brings them in by itself](../ui-conventions/spec.md#pages-that-update-themselves)
([#1863](https://github.com/epiphany40223/parishkit/issues/1863)): the
notice is a status region that reads the passive status
`/admin/reports/information/contacts/status/?shown=<generation>`
(`information_contacts_status`), which admits the same readers as the page,
never extends the sign-in, records no audit event, and says only whether a
ParishSoft data generation other than the page's own (`shown`) is now in
use, never a contact value. Once one is, the page re-reads its own address
once, in place and marked automatic, which records one
`information_viewed` view with `automatic: true` and reads the details from
the newer data. Who sees the section is exactly who may
open the page, Administrators and Staff (`ADDITIONAL_FOLLOWUP`), checked
again by the contact read itself; Ministry leaders still cannot open the
page. The worklist and report emails never have the details. The request page and
[the files that people call from](#phones-and-emails-in-the-files-for-calling)
do, and the page's `information_viewed` access audit, or the file's own,
covers them; no audit records contact values. The section reads the snapshot's Family, head Member and contact
rows directly, as the directory's Family head emails do, so it needed no
schema change.

The export pane below the table queues the complete export, which includes
complete text and a workflow history option, and names each Family as the
page does, from the snapshot its capture was read from; a Family without a
surname is "Name not recorded in ParishSoft", as the selection names it.
It takes the worklist's view: the search and the sort, and the
Stage as the stored follow-up choices it stands for (To handle: needed, not
completed; Handled: completed; History: every request, current or not).
To review and Ignored are both "not needed, not completed" there, so either
exports both, and the pane says so. Each row therefore says its own **Stage**,
in the page's word, and its **Last decision** (the address of who made it) and
**Last decision at**, as [Pledges](#pledges)' file does
([#4321](https://github.com/epiphany40223/parishkit/issues/4321)). They are the
request's latest Staff revision when the file was asked for, which the selection
returns since frozen migration 0300 and the capture keeps: the worker that draws
the file may not read who decided. Stage comes right after Disposition, since
an ignored request is a current one too. A file drawn from an earlier capture
leaves both decision columns blank, and its Stage is "To review or Ignored" where
it can't tell them apart. The file lists the requests in the page's order for
the chosen sort, by the names it shows, whatever order the capture has them in. The exports have a
ParishSoft status column right after Family (#1216). The name form is
chosen once for the whole file, in the same database read as the names: if
compaction has begun on that snapshot by the time the file is rendered,
every row keeps the captured surname instead, so one file never mixes the
two forms. The file's "Family names" report detail says which form it uses
("Surname, then heads of household", or "Surname only" with the reason). A
late render (a retry) can therefore differ from an earlier render of the same
capture only in that name form. A file captured before frozen migration 0246
keeps its heads in Member DUID order; one
captured since has them in
[household order](../ui-conventions/spec.md#order-of-a-familys-members)
(#3300). Both hold for Financial stewardship's files too.
The CSV, XLSX and PDF share one set of columns and carry no internal
references: no row type or row version column (the Administrator, 2026-10-09,
and decision B1 on
[#966](https://github.com/epiphany40223/parishkit/issues/966)). An item's
row leaves Changed to, Changed at and Changed by blank; its "Earlier workflow"
revisions fill them, leaving both decision columns blank, and the PDF nests
them under the item. **Changed to** is the revision's decision in the words of the
request's page (Accepted, Ignored, Handled, Back to review), and blank for one
saved before migration 0126 or captured before 0300. Earlier workflow
rows are listed directly under their item and repeat its Family name, Family
DUID, phones and emails, Submitted time, disposition, Stage (the item's now, not of that time) and
submitted text, which keep them with the item even after the sheet is sorted or
filtered. A superseded item's
"Replaced by request submitted" value is the Submitted time of the later
request that replaced it, which finds that request's row, or "Not in this
export" when the export's filters left that request out. The weekly
digest's columns (Previously reported, Correction resolved) and its "Digest
resolution" report detail left with the digest
([#2102](https://github.com/epiphany40223/parishkit/issues/2102)); the
Timeline and the request's history keep the record, and the request page
no longer names the digest's correction workflow.

The selection itself keeps its submitted-date filters (from, through), for
the exports that captured them; no page or command takes them since the
retired `export information` and `report information` (Administrator, 2026-12-07; [#2780](https://github.com/epiphany40223/parishkit/issues/2780)). They are
whole days in the given zone, as the
[Logs screen's date filters](../admin-portal/spec.md#logs) are in the
browser's, and a date without a known zone is refused, never read in another
zone. An export captures the filters with their zone, blank when there are no
dates, and a retry draws the file from that capture. A capture made before
schema migration 0064 has no zone and keeps the campaign-zone days it was made
with; a new one without a zone is refused (frozen migration 0276). The export
pane posts no dates; a pane drawn before #1888 still posts its empty ones,
which are dropped unread. A file whose capture has no dates names no date range:
it has no Submitted from, Submitted through or "Campaign date-filter time zone"
line; a dated capture has them, each day with its zone.

Every decision is checked against the request's version the row showed; a
request someone else changed first is left as it is and the notice says so
([Concurrency](../review-pipeline/spec.md#concurrency)). This report is also
the source for report emails'
[open additional information requests block](../report-emails/spec.md#open-additional-information-requests-block).

### Phones and emails in the files for calling

The files of Additional information and Limitations, in every format, have the
columns **Phones** and **Emails** right after Family DUID
([#4386](https://github.com/epiphany40223/parishkit/issues/4386); Administrator
decision, 2026-12-30), so that people can call from the list without opening
each Family's page for its number. The values are
those of the request page's Contact details, a line for each with whose it is:
"Pat Example (Mobile): +1 (555) 555-0100", "Family record: home@example.org".
As there, ParishSoft's publish flags hide nothing, and an address that is not
valid says so. A Family without a value, or one that ParishSoft no longer has,
has empty cells, and its PDF card no such line. An earlier workflow row repeats
them; its part of the PDF card does not.

They come from the ParishSoft data that the file's rows were read from. If that
data was compacted before the file was made, as an Additional information file
made long after its capture can find, they come from the current data, and that
file's report details say so: "Phones and emails as of", with the time the
refresh started, as the [directory](#campaign-family-directory) says of its head
emails. A Family that left ParishSoft in between reads "(Not in ParishSoft)"
there, since its row was read while ParishSoft had it. The capture doesn't store them, so no schema change was needed. Without
any ParishSoft data the file fails: empty cells would read as Families that have
no phone.

The files' readers don't change. Only Administrators and Staff may download
either, the same people who may open the request page; a Ministry leader can
get neither. Postal addresses were considered and left out: calling doesn't need
them, and the directory has them.

## Campaign Family directory

**Access:** Admin and Staff. The Family code column, the Exact Family code
filter, the Testing-mode code note, [Open form](#open-form) and the
downloads (both files hold each Family's code) are for Administrators and
Staff with the [Family pledges designation](../spec.md#family-pledges-designation). A Staff member without it sees the rest of the page,
with one line where the download row would be: "Downloads hold Family
codes, so they are offered only to people designated to see individual
Family pledges." A request that carries an Exact Family code, or asks for
a download, gets the designation's role refusal.

One **Campaign Family directory** page serves both Family-code
lookup and postal outreach; they were separate pages until
[#202](https://github.com/epiphany40223/parishkit/issues/202). The page lists
the campaign's Families: those that match the campaign's [Families rule](../data/spec.md#campaign-families)
(portal-eligible). Families the rule does not select
are left out by design, and the page's name says so ("Campaign Family directory", [wording](../ui-conventions/spec.md#campaign-families-wording))
([#870](https://github.com/epiphany40223/parishkit/issues/870)). The page
shows no population summary or separate code-privacy line above its filters;
the page's help topic (`family-directory`, with `families-and-codes`)
covers code privacy. The directory is a lookup and
mailing list, not a population report, so it has no Families counted choice;
instead its count line names its set in the choice's words, as a
one-population page's fixed line does
([population of report figures](../ui-conventions/spec.md#population-of-report-figures),
[#2324](https://github.com/epiphany40223/parishkit/issues/2324)): "Matching
Families: 1,219. Families counted: In this campaign today." for the Response
choices Any, Not submitted and No invitation delivered, and "Families
counted: Including Families that left." for every other Response choice,
whose list matches a Response dashboard tile and so also lists Families
that left the campaign ([Response filters](#response-filters)). The line
sits under the Filters panel and follows each in-place Apply, so a change in
its length never moves a control. Each row has the Family's name,
Family DUID (in its own column, headed "Family DUID"), envelope number,
manual code, current email eligibility/deliverability, and whether the Family
has a current live response (Responded, noting when that response is one
Staff entered through [Open form](#open-form)). While the campaign refuses
Open form ([the reasons](#open-form)), the page says why once, under the
count line ("Open form: Not available until the campaign starts on (date)."),
and each row keeps its Open form button in the same place, unavailable but
focusable, described by that sentence and showing it in the shared
[unavailable-control tip](../ui-conventions/spec.md#row-actions-and-confirmation);
both follow each in-place Apply, sort and page. The columns follow the shared order,
most relevant column first
([#932](https://github.com/epiphany40223/parishkit/issues/932)). The
directory is a Family table, so Family (the row header) leads, then Family
DUID, Envelope number and Family code (which therefore never moves), then any
Submissions and What to check, then any
[response dates](#response-filters), and then the directory's own columns.
Family, Family DUID, Envelope number, Campaign email deliverable and
Responded sort, each both ways, through the shared
[sortable headings](../ui-conventions/spec.md#admin-tables)
([#2996](https://github.com/epiphany40223/parishkit/issues/2996) added the
last three). Envelope number sorts as a number (0 is a number), and a Family
without one is last in either direction. Campaign email deliverable sorts by
state: No first, grouped by reason in the Email availability filter's order
(No active Family head, No head email address, No valid head email address,
All eligible addresses permanently refused), then No longer in this campaign
(or Not in ParishSoft), then Yes. Responded sorts No before Yes; a response
Staff entered is a Yes like any other. Each descending order is its
ascending one reversed, and Families equal in the chosen column keep the
default order below. These orders are part of the installed selection
(migration 0227), so they page and export like the others, and the audit
entry records them as `directory_sort`. An export lists its Families in
the page's order even when its file leaves the sorted column out: the
code-list export has no Campaign email deliverable or Responded column, and
the postal mail merge has none of the three columns #2996 made sortable. A
Testing view has no Responded column, so a Responded sort falls back to
Family there, as a hidden [response column](#response-filters)'s does. The
name is the Family's
surname followed by its heads of household, so same-surname Families can be
told apart: "Smith, Anna and John" (three or more heads read "A, B and C"); a
head whose surname differs from the Family's is shown in full ("Smith, Anna and
John Jones"); without heads it is just the surname. Under the name, muted, is the
first street line of the address that Contact details shows, so two Families of
one name are told apart beside their codes
([#4378](https://github.com/epiphany40223/parishkit/issues/4378)); a Family
without one has no such line, and no file has it. The default order is
surname, then that whole name, then DUID. Search follows
[one rule](#finding-a-family). A Member match changes nothing in the row: it
shows the same Family name, heads and columns as any other match, and never
the matched Member. Searching by a Member's name can still confirm that some
Family has an active Member by that name, even one the directory does not list
(for example, with no phone); Staff with report access accept this. Exact
canonicalized-code search uses a separate CSRF-protected POST body and never places the candidate in a URL or
query string. Apply waits until the Exact Family code is a whole
eight-letter code or blank; a malformed code that reaches the server is
refused at that field
([field errors](../ui-conventions/spec.md#field-errors-and-live-checks),
[#1332](https://github.com/epiphany40223/parishkit/issues/1332)): the page
is drawn again (400) with the filters sent in the form, the message in the
filters' hint row and in the summary, and the Families, export and links
for no filters (keeping the sort and the mailing-columns choice). Its access
audit ends denied. The code
is directly visible to Administrators and to Staff with the
[Family pledges designation](../spec.md#family-pledges-designation), and left
out for other Staff; there is no per-row reveal action,
reauthentication ceremony, distinct-Family reveal budget, or Valkey dependency.
The server rechecks the report role and campaign scope on each request and uses
`Cache-Control: no-store` for interactive responses.

An empty table says why, by the Filters panel's own count
([empty tables](../ui-conventions/spec.md#empty-tables-and-lists),
[#1828](https://github.com/epiphany40223/parishkit/issues/1828)). With
Include mailing columns and no other filter, nothing is wrong: "No campaign
Family needs a postal invitation: each one has a Family head email that
campaign mail can reach, or no usable mailing address. Turn off Include
mailing columns to list every Family." With any other filter: "No Families
match these filters. Select Clear filters to list every campaign Family.";
with a search it also says, before its last sentence, "Check the spelling, or
search for only the surname, the street or a whole phone number. A Family that isn't
found may not be in this campaign." With none: "No campaign Families in the
ParishSoft data yet. Families are listed here once a ParishSoft refresh loads
them; an Administrator starts one from Refresh from ParishSoft." Include response columns adds columns
and lists the same Families, so it does not count as a filter here, though
the panel's summary counts it.

In Testing mode the page says "These codes work now, in Testing, and keep
working after go-live. Answers entered in Testing are deleted at go-live, so
don't give codes to Families before go-live.", because a real Family's code
opens a Testing session
([Testing use of real credentials](../architecture/spec.md#testing-use-of-real-credentials));
its exports download in place
from that page ([downloads happen in place](../ui-conventions/spec.md#downloads-happen-in-place)),
and an export status page opened directly says the same.
For Administrators the notice links "Try the Family form as a chosen Family",
the chosen-Family test send they alone may open; Staff get no link and are told
to ask an Administrator for a test invitation
([#591](https://github.com/epiphany40223/parishkit/issues/591)).
While the campaign refuses [Open form](#open-form), no
code opens the form either, so the directory's notice keeps only the warning
not to give out codes, and leaves out the test invitation and the link
([#3142](https://github.com/epiphany40223/parishkit/issues/3142)). An export
status page asks Open form's rule too, so its notice says what the
directory's does, for a draft past its end or during go-live as well
([#3170](https://github.com/epiphany40223/parishkit/issues/3170)). Until the
campaign has its Testing rehearsal, which every new Testing draft waits for
([Open form](#open-form)), it starts with the chosen-Family test page's words
instead: "This campaign's Testing rehearsal has not started yet, so these
codes don't work yet.", then that warning; Open form's reason under the count
line says what the rehearsal waits for, and an export status page, which has
no such line, says it in the notice ("The scheduler makes it within a few
minutes when the campaign's dates haven't passed and the parish data from
ParishSoft is up to date.")
([#3154](https://github.com/epiphany40223/parishkit/issues/3154)).

The manual code is intentionally a low-sensitivity, campaign-bound access
mechanism. Admin and Staff already hold broader parish-data access, and the code
is unusable while closed but may become usable again if that same campaign is
formally reopened; it never carries into a successor campaign. This
classification does not make it public: report access and exports remain
authenticated, codes are excluded from logs, and the public Family login
retains its guessing protections.

Filters include how campaign mail can reach a Family: by deliverable email, by
postal mail only (no deliverable email but a usable mailing address: a street
line and a city, plus a state or postal code), or neither. A one-click
"Can't be reached by email or mail" preset opens the page filtered to
neither. It, the mailing-columns preset (`?mailing=yes`) and the
[response presets](#response-filters) (`response`, `responses`, `check` and
`sort`) are the only values accepted in a link, since none carries a private
value; search text and exact codes stay in the POST body. The page
with mailing columns (which never lists those Families) and the Admin home
page show how many active Families across the campaign no campaign mail can
reach, linking to that list.

The old postal-outreach page and export addresses
(`reports/<campaign>/postal/` and its `export`) are retired with no redirect
(#758, #864): they are Admin-only, and the mail merge is the directory
export with mailing columns on.

Each row's **Contact details** list the active heads (the ones the Family
name lists) with their email addresses from the same ParishSoft data
([#604](https://github.com/epiphany40223/parishkit/issues/604)). An address
several heads share, compared case-insensitively after trimming, is shown once
with all of them ("Anna Example and Ben Example — family@example.org"); a head
with an address of their own is listed separately, and a head without one
reads "No email on file". Entries follow the heads' order, which is
[household order](../ui-conventions/spec.md#order-of-a-familys-members), then
each head's addresses in order. A valid address is selectable text with a
`mailto:` link; source text that is not a valid address is shown, marked "not
a valid address; fix in ParishSoft", and is not linked. The exports carry the
same list in a Family head emails column.

When no head has a usable address (none is valid, or the mail service
permanently refused them all), a last line shows an address that stands on
the ParishSoft Family record
([#4473](https://github.com/epiphany40223/parishkit/issues/4473)): "Family
record — home@example.org (not used for campaign email: add it to a head's
record in ParishSoft only if it is that head's)". Campaign mail never goes to
it, because nobody knows whose it is and the mail carries the Family code; the
line lets Staff find out, and is there for a Family without an active head too.
The address is not linked, one that is not valid is marked as a head's is, and
one that a head's record has as well is not repeated. It is read in the same
read as the heads' emails. The Family-code file has it at the end of the same
Family head emails cell; the postal mail merge does not have it.

For an Administrator while the campaign is a Testing draft, Contact details
end with [Send to the Testing recipient](#send-to-the-testing-recipient).
Neither these emails nor the heads' appear in URLs (query
strings or paths), logs or audit records. If the page's ParishSoft data is compacted while the page
is being read, that request fails (the next one reads the new data) rather
than show a head as having no email.

Without [mailing columns](#mailing-columns), CSV, XLSX, and PDF exports are
one header row plus one row per Family, with the page's columns in the
page's order: Family (the same surname-and-heads name as the page),
ParishSoft status, Family DUID, Envelope number, Family code, any
Submissions, What to check and response dates (see
[Response filters](#response-filters)), Entered by Staff, and Family head
emails. Entered by Staff
([#4326](https://github.com/epiphany40223/parishkit/issues/4326)) is the
mark the page draws beside Responded: Yes or No for a Family with a live
response, blank for any other. It is in every such file, with or without
the response columns, as the mark is on the page, except where the page
has no Responded column ([Testing responses](#response-filters)). The
capture doesn't hold it: it is read when the file is made, from the
Family's latest response up to the capture, so a retried file says the
same.
The list filtered to Families no campaign mail can reach
adds Phone numbers for follow-up calls, before Family head emails. In the
[shared words](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft),
ParishSoft status, the page's badge in a column of its own, reads
"No longer in this campaign" for a Family that has left the campaign (its
name stays in Family) and "Not in ParishSoft" for one the data no longer
has (Family is blank); it is blank for every other Family. The PDF is the
[shared design](#file-design)'s table, or its record cards when the columns
don't fit the landscape page; times use the parish's
compact date format and counts are grouped, as on the page. Family
head emails reads like the Contact details: "Anna Example and Ben Example:
family@example.org; Cara Example: (no email)", with invalid source text
followed by "(not a valid address; fix in ParishSoft)". The emails are not
part of the export's captured selection; they are read when the file is
rendered, from the captured ParishSoft data while it is still kept.
ParishSoft data is refreshed often (every 15 minutes under the default
[refresh schedule](../background-processing/spec.md#refresh-schedule)) and
superseded data is soon compacted, so a render that comes later (a retry)
reads the same heads' emails from the current ParishSoft data instead,
and the file's report details add "Head emails as of" the start of that
data's refresh. CSV files carry no report details, so that note appears only in XLSX
and PDF files. A head the current data no longer has as a Member at all
reads "(Not in ParishSoft)" rather than "(no email)". A retried file
therefore has the same Families, names,
codes and other columns as the capture, but its head emails may be newer. Only
when no ParishSoft data is available at all does the render fail, with its
own failure kind (`directory_head_emails_unavailable`) in the logs; the
export is retried like any failed render. Report details (parish, campaign, capture time, display time zone, "Head emails as of"
when it applies, Families in the file, filters applied and the privacy line "Sensitive: Family codes.
Authorized recipients only.") are in the PDF header and footer and the XLSX
"Report information" sheet, never in columns. The page names neither the
file's count nor its columns beside the export buttons
([export actions](../ui-conventions/spec.md#downloaded-files)). Every
file's times use the browser's zone
([time zones](../ui-conventions/spec.md#downloaded-files)). The
export's capture keeps only the private contact columns its file
renders (#388 L6): the address for the mailing-columns file, phones for the
list filtered to Families no campaign mail can reach, and the envelope number
for the Family-code file only (#933). The rest are stored empty. Exports use
the standard asynchronous, short-lived, requester-authorized export
pipeline, including its explicitly accepted plaintext storage and owner-only
permissions under the
[point-in-time export rule](../operations/spec.md#point-in-time-exports).
Queuing an export needs no recent sign-in
([#1547](https://github.com/epiphany40223/parishkit/issues/1547)), although
the file holds every listed Family's code. Interactive report execution and exports are audited at
report, campaign, actor, filter, and row-count granularity without copying
codes into the audit payload. Exact-code-search audit records omit the raw filter and store
only a keyed fingerprint when correlation is operationally necessary.

### Finding a Family

One rule finds a Family by what a caller says
([#4045](https://github.com/epiphany40223/parishkit/issues/4045)): in the
directory's Search, its exports, the menu's Find a Family and Add a Family on
Try this email as real Families. It is part of the directory's SQL selection,
so the four can't differ.

- **Every typed word must be found**, in any order, anywhere in a word: in the
  Family's name as shown, any active Member's first name, nickname, last name
  ([#664](https://github.com/epiphany40223/parishkit/issues/664)), middle name,
  maiden name and suffix
  ([#4379](https://github.com/epiphany40223/parishkit/issues/4379), frozen
  migration 0303), and the primary address. A single letter must start a word
  ("J Smith"), and is looked for in a middle name, maiden name or suffix only
  beside two other words ("Mary J Smith"), since many middle names are one letter.
- **A name of several words may be typed as one**: a word of five letters or more
  also matches the start of a name written without its spaces and hyphens, from
  any of its words on ("Delacruz" and "Vandyke" for de la Cruz and Van Dyke), or of
  a first name with its middle name ("Maryann"). Only names are compared so, never
  an address, email or number.
- **Words around a name are left out** beside other words: and, the, family, Mr,
  Mrs, Ms, Dr, DUID and envelope. When only such words are typed, the last must be
  found, so a Family named Family or The is found. "Dr" stays a street as the last
  word or after a number ("45 Oak Dr"). After "The", a plural also matches the
  whole last name ("The Smiths"), but no first name: "The Williams family" doesn't
  list each William.
- **Spelling is compared without** capitals, accents, apostrophes, full stops and
  extra spaces; ß is ss, ø is o. Other marks, such as a hyphen, are spaces.
- **Street words** match their short forms (Street and St, North and N, Saint and
  St), but only beside a word of the address: "Mary Lane" doesn't list each Mary
  on some "Ln".
- **DUID and envelope number**: a number typed alone, or after a word that is left
  out ("Envelope 4120"), matches a part of them;
  beside other words it must be the whole number.
- **Telephone**: a run of seven or more digits, written in any way, matches the
  end of a number that Contact details shows (the Family's and its active
  Members'), without its extension; a number stored without area code matches the
  end of the one typed. A shorter number never matches a telephone. Another
  number must not stand directly beside it: "4120 555-0123" reads as one number.
- **Email**: a word with "@" matches a part of an address that Contact details
  shows (the active Family heads') of a Family in this campaign, not of one that
  left it.
- What was typed as one run is enough by itself, so no search finds less than
  the plain search before it did.

Everybody who may open the directory sees these numbers and addresses there, and
Find a Family needs the same capability, so a match tells nobody anything new.
Middle and maiden names are census fields, which the same people see on Census
changes. As for any [Member match](#campaign-family-directory), no result says
which name matched. A similar spelling is never guessed at: it would put wrong
Families first while somebody waits on the phone. Marks alone find nothing. The
search text stays out of addresses, logs and the audit. The review lists, Sent
mail and the Financial stewardship, Additional information and Ministry pages
keep their own plain search of a name or DUID: they narrow a list, and the way
to a caller's Family is Find a Family. The search of Census changes also takes a
curly apostrophe for a straight one, in the name and in what is typed (#4395); the
other lists compare the two exactly, since they search in the database (Additional
information's older Testing requests too, to keep one rule).

### Response filters

The directory folds in the former [response lists](#response-lists)
([#933](https://github.com/epiphany40223/parishkit/issues/933)) and is now
the only page that lists the Families behind the response counts. Its
**Response** filter is a closed choice: Any (the default); Submitted;
Submitted more than once; Not submitted; Started, not submitted; Started, got
past the first step; Opened the form only; Invited, never opened; Invited,
link followed but never opened; Invited, link not followed; and No invitation
delivered. It replaces the earlier Campaign response filter (Responded / Not
yet responded); Not submitted is the old Not yet responded list in one step.
Each choice
except Any reads the [funnel](#response-funnel)'s per-Family rows at the
moment of the request, shown as **Counted at** beside the matching count, and
chooses Families by the rules the lists used, from the same
[funnel stages](#funnel-stages):

| Response | Families listed | The list it reproduces |
| --- | --- | --- |
| Submitted | a submission | `submitted` |
| Submitted more than once | more than one submission | `more-than-once` |
| Started, not submitted | form opened, nothing submitted | `started` |
| Started, got past the first step | as Started, and got past the first step | `started`, got past the first step |
| Opened the form only | as Started, and not past the first step | `started`, opened the form only |
| Invited, never opened | a delivered invitation, form never opened | `not-opened` |
| Invited, link followed but never opened | as Invited, never opened, with the link followed | `not-opened`, link followed |
| Invited, link not followed | as Invited, never opened, without the link followed | `not-opened`, link not followed |
| Not submitted | active Families with nothing submitted | none (the old Not yet responded) |
| No invitation delivered | active Families with a campaign record, no delivered invitation and the form never opened | none (new) |

No invitation delivered is a response status only: no invitation email was
delivered to the Family. It is not a postal list. Who gets a postal invitation
is the Administrator's rule in [mailing columns](#mailing-columns)
([#951](https://github.com/epiphany40223/parishkit/issues/951)), and neither
Response choice applies that rule. Not submitted includes active Families with
no campaign record (no Family code for this campaign and nothing delivered or
submitted), as the old Not yet responded did. No invitation delivered leaves
them out: with no Family code, no invitation could be sent, and the funnel
and the dashboard count only campaign Families. Its earlier inclusion was for
a postal use that no longer applies. For the active Families with a campaign
record, Started, not submitted; Invited, never opened; and No invitation
delivered split Not submitted with no overlap: a Family that opened the form
without a delivered invitation (from a test or a resent link, say) counts as
started, not as uninvited. An active Family with no campaign record is in Not
submitted only.

Population: with Response Any, Not submitted or No invitation delivered the
rows are active Families only, and the page header reads "Campaign
Families from ParishSoft data as of *time*". Under every other choice the
header reads "Families from ParishSoft data as of *time*" and the rows are
every campaign Family the funnel selects, so the matching count equals the
[dashboard](#response-dashboard)'s figure. A Family that has left the
campaign is then listed too, marked with the shared **No longer in this
campaign** badge beside its name. Its
name and envelope number come from the current data when that data still has
the Family; otherwise the name cell holds only the **Not in ParishSoft**
badge
([Members and Families no longer in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)).
Campaign mail reaches it neither way: its email availability reads the same
words as its name cell ("No longer in this campaign" or "Not in
ParishSoft"), it
counts as reachable by neither email nor postal mail, and the postal mail
merge leaves it out when mailing columns are on, since that list covers only
the Families postal mail is for
([#951](https://github.com/epiphany40223/parishkit/issues/951)). Its code is still shown when the campaign has one,
but without an Open form link. The active and unreachable totals still count
active Families only.

**ParishSoft data to check** is a second closed filter: Any (the default),
Anything to check, Blank mailing name, or Envelope number 0. It selects
active Families whose current ParishSoft record has a missing or blank
mailing name (whitespace only counts as blank) or an envelope number of
exactly 0, the launch-day problems the `data-quality` list showed. When it is
applied, a **What to check** column names the problems. "Active" here is the
directory's own rule: registered and active (`portal_eligible`) in the
current ParishSoft data. The `data-quality` list instead took the campaign
Families whose campaign record was marked active at the last refresh, so the
two can differ slightly: the directory also checks an active Family with no
campaign record, and follows a change in ParishSoft before the campaign's
records are refreshed.

An **Include response columns** checkbox, off by default (explained in its
toggletip, with no help line under it, like
[Include mailing columns](#mailing-columns)), adds the columns
the chosen Response's list showed: Any shows Invitation delivered, Form
opened, First submitted and Submissions; Submitted shows First submitted and
Submissions; Submitted more than once shows First submitted, Last submitted
and Submissions; the Started choices show Form opened and Got past the first
step; the Invited choices show Invitation delivered and Link followed; Not
submitted shows Invitation delivered, Form opened and Got past the first
step; No invitation delivered shows Link followed and Form opened.
Submissions follows Family code, and the dates follow Submissions and
What to check, in the order the stages happen: Family
leads this table, and dates lead only event or log tables
([#932](https://github.com/epiphany40223/parishkit/issues/932)). Times are shown in the browser's time
zone; a stage not reached reads "Not yet" (Link followed reads "No"). The
checkbox never changes which Families are listed,
and the Family-code export gets the same columns; the mail-merge file keeps
its fixed columns. Turning the response columns on, choosing a Response or
sorting by a response column reads the funnel; otherwise the directory does
not.

Each response column sorts both ways (newest or largest first on the first
click, Families that have not reached the stage last, then by name). These
orders are part of the installed selection, so they page and export like
the Family and Family DUID orders, which also sort both ways (#932). A
response column orders the rows only while it is
shown: when Include response columns is off, or the chosen Response does not
show that column, the order falls back to Family (by name), for the page, the
export and the audit entry alike.

The directory opens from closed link presets in the URL, one per list of
Families, which the Response dashboard's **Lists of Families** panel linked
to until [#1537](https://github.com/epiphany40223/parishkit/issues/1537)
removed it; saved links keep opening the same lists. The four funnel lists'
links turn on Include response columns,
so the page shows that list's response columns in its default order; the
ParishSoft data to check link shows the What to check column instead:

| List | Link presets |
| --- | --- |
| `submitted` | `?response=submitted&responses=yes&sort=submitted` (First submitted, earliest first) |
| `started` | `?response=started&responses=yes` |
| `not-opened` | `?response=never-opened&responses=yes` |
| `more-than-once` | `?response=more-than-once&responses=yes&sort=submissions_desc` (most submissions first) |
| `data-quality` | `?check=anything` |

The four funnel lists' links list exactly the Families the dashboard's
stage tiles count.
The ParishSoft data to check link lists the directory's own population, so
it can also include an active Family with no campaign record, which the old
`data-quality` list left out (see
[ParishSoft data to check](#response-filters) above); this is intended.

**Testing responses.** Whose responses the directory reads follows the
site's mode, never a choice on the page
([#2324](https://github.com/epiphany40223/parishkit/issues/2324), which
removed the Administrators' Responses shown switch, as on the
[response dashboard](#response-dashboard)): it reads the
[answers that count now](#answers-that-count-now). In Testing mode, while
the campaign has an active rehearsal, the page reads that rehearsal for
every reader, Staff included (#3151, which replaced Administrators only);
otherwise (Production mode, or Testing mode with no rehearsal to read) it
reads the live responses. The view admits its mode again inside the read
guard, so a page whose site left Testing (or whose rehearsal ended) while
it was being read is refused rather than shown: the directory answers its
409 "That Testing rehearsal is no longer active" page and the response
dashboard its report-unavailable page, never an access refusal, and a
reload draws Production. (A load during go-live meets this, since the
guard waits for go-live's campaign lock.) A `mode` in a link or a
form posted to the page is refused (400) like any unknown field, and the
page's own links and forms never send one there; its export form still
names the mode and the rehearsal it showed (below). Testing rehearsal reads the campaign's active rehearsal
epoch for the Response choice, the response columns, their sort orders and
Counted at; everything else (the population, Family codes, contact details,
email availability, reach and data checks) is the same in both modes. A
result never mixes modes: the **Responded** column, which reads live
responses, is left out in Testing rehearsal, and a visible notice says the
response choices use the rehearsal only. A Testing page's export form carries
the rehearsal epoch the page read, and the export's selection pins that
epoch: if it is no longer the campaign's active rehearsal when the export
is queued, the export is refused (409) and nothing is made, so the file
never holds a later rehearsal than the page showed; a page drawn without a
rehearsal exports live responses. A Testing export needs no role of its
own, since it is the page's view: anyone the directory's exports admit
(they need Family codes, so the Family pledges designation, #3018) queues,
downloads and retries it as a Production one (#3151; Administrators only
before). Its
columns are the Production file's without Entered by Staff, which marks a
live response. Its XLSX and PDF report
details add **Responses shown: Testing rehearsal**; a CSV has no report
details, so the downloaded file's name says it instead
(`family_directory-testing.csv`, `postal_outreach-testing.csv`, and the same
for XLSX and PDF). Each directory view's audit entry and every directory export's
lifecycle audit entry record `report_mode` (`production` or `testing`; an
export captured before the switch is Production). A Production selection's
parameters keep their earlier shape, without a mode, so a request key bound
before the switch still matches its repeat.

Each value must be in its filter's closed vocabulary, as in the form; an
unknown value, a repeated parameter or any other parameter is refused (400).
A valid `sort` whose column the link does not show (a response column without
`responses=yes`, or one the chosen Response does not show) is not refused:
the page opens (200) in Family name order, as the form does. The presets only
open the page: the next filter change, sort or page is the usual private
POST to the page's address without a query string. After each in-place
answer the address bar shows the view's own address (the page's
`data-page-address`, as on [System logs](#system-logs)): the page with the
closed link presets now applied when no search text or exact code is, and
the bare page otherwise, never with a page number. So Reload, or Back from
another page, never brings back the preset the page was opened with; a
search is cleared.

The selection is `stewardship_directory_report_v2` (migration 0050). It reads
the funnel through `stewardship_family_response_v1`, so the directory and the
dashboard share one definition. It looks each Family's heads up by their key,
so a read of the whole directory, as an export makes, does not read every
Member again for every head
([#4243](https://github.com/epiphany40223/parishkit/issues/4243), frozen
migration 0298). The selection also takes an optional mode and
rehearsal epoch, which the Testing responses above use to read one rehearsal's
funnel. An export's captured parameters keep the Response,
data check and response columns choices, and its report details add
**Responses counted at** and name each applied choice. Each view is audited
with the closed values `directory_response`, `directory_data_check`,
`directory_response_columns`, `directory_sort` and `report_mode` (older entries' `yes` and
`no` Response values still read correctly), never a name or search text.
The selection itself still accepts v1's `yes` and `no` Response values, read
as Submitted and Not submitted for active Families only, so the previous
release's application can still queue directory exports if it is ever
restored after migration 0050.

### Mailing columns

An **Include mailing columns** checkbox, off by default, lists the Families
postal invitations are for, adds Addressee and Mailing address columns to the
table and makes the export a postal mail merge. By Administrator decision
([#951](https://github.com/epiphany40223/parishkit/issues/951)), postal
delivery of invitations is only for active parishioner Families where no head
of household has a deliverable email address: a valid address that has not
been permanently refused (or whose refusal was resolved), the rule the
invitation sender uses. So with mailing columns on, Campaign mail can reach
is always "By postal mail only" (no deliverable email and a usable mailing
address), whatever reach was chosen. Only active parishioner Families have
that reach, so a campaign Family no longer active in ParishSoft, which some
[Response](#response-filters) choices list, is left out. While the box is
ticked, the Campaign mail can reach select stays in place but shows "By
postal mail only", disabled (the page script's `data-locked-when`,
re-applied on `pageshow`; #563, #736). The filter bar shows no help line
under either field, since a line there makes that field taller than the
others and misaligns the bottom-aligned row (Administrator, pk-local batch
5, 2026-10-10): the box's and the select's toggletips and the page's help
topic (its About panel until #3196) say what the box does and why the
select is set. The rule is
applied when the rows are selected, never to the page's own filters: the
page still sends and keeps the reach the reader chose, which comes back when
the box is unticked (Any by default), and the server applies the rule to
every request whatever the page sends. The audit records the reach applied,
and an export's captured filters hold reach `mail`; its status page returns
to the directory with mailing columns on and no reach preset. The other
filters still narrow the list. Families with
neither a deliverable email nor a usable mailing address cannot be mailed
and stay on the "Can't be reached by email or mail" list. Families without
deliverable email are the complement of the deliverable-email statistics
card, not of the syntactic eligible-email card. The Addressee column names
the Family as the mail-merge file does. Mailing columns show Administrators
and Staff nothing that the Campaign Family directory's contact details do not
already show them, and Ministry leaders are denied either way. Viewing with
mailing columns is audited as postal outreach, and its export is a
`postal_outreach` export request. An export captured before #951 keeps its
own filters, including a reach other than "By postal mail only", for the rest
of its [download window](../operations/spec.md#point-in-time-exports).

**The address is always the Home address**
([#4043](https://github.com/epiphany40223/parishkit/issues/4043)), since
[no ParishSoft read returns another](../review-pipeline/spec.md#family-addresses):
a Family that gets its post elsewhere is listed with its Home address, and one
with only a separate mailing address counts as having none. One wording
(`ADDRESS_NOTE`) tells staff to look for such Families in ParishSoft before
letters go out. It is in the box's toggletip, in the Campaign Family directory
and Families and codes help topics, and in the postal file's report details,
the PDF's header included. A CSV has no report details.

A row, with its contact details open, shows Family DUID, envelope number where
present, Family/head names, head email addresses, Family and active Member
phone numbers, the known primary address, why campaign mail cannot reach the
Family (the Campaign email deliverable column) and, only for a reader who may
see Family codes, the campaign's Family code.

The export is a mail merge for envelope labels and cover letters: one header
row plus one row per Family, with the columns ParishSoft DUID, Family,
Addressee, Family heads, Address line 1–3 (empty optional lines omitted), City,
State, ZIP (with its +4 extension when present), Family code and Family head
emails (as in the [Campaign Family directory](#campaign-family-directory) export). Addressee and
Family heads join the active heads' names naturally ("Aaron and Isabelle
Williams" when they share a surname, "Aaron Williams and Isabelle Smith"
otherwise); Addressee falls back to the Family name. For a Family with no name
at all in ParishSoft, Addressee is "Family", as email greets it ("Dear Family:"),
never the Family column's "Name not recorded in ParishSoft"
([#4077](https://github.com/epiphany40223/parishkit/issues/4077)); the file's
report details count such rows when there are any. The file has exactly the
rows the filters list on the page. In a file captured before #951, a Family
without a usable mailing address keeps its row: its Addressee, Address line
1–3, City, State and ZIP are blank (never a partial address), and the file's
report details count those rows. Existing columns keep their names and order (Family head
emails was added at the end), so existing mail-merge templates keep working.
The PDF lays the same content out as address blocks (a block without an
address says "No usable mailing address"), leaving out the head emails,
with the report details in its header and footer. It
never includes the opaque email-link token.

## Ministry change summary

**Access:** Admin/Staff for all selected campaign Ministries; leaders for the
campaign Ministries they lead in ParishSoft only.

The database enforces this scope, not only the application. The Ministry
requests page (its By Ministry counts and its
[follow-up](../admin-portal/spec.md#follow-up-workflows) queue), the
Member contact details on each follow-up request and in its export read
through the report and follow-up selections. These take the signed-in
user and derive the scope from that user's current roles and the Ministries
they lead in ParishSoft with `stewardship_ministry_scope_v1`, as export
captures do (since migration 0042, #922, the led Ministries come only from
ParishSoft roles, not from assignments). A user with no current
scope reads nothing. The application's own view of the user's roles and
Ministries is a pre-check and a cross-check. If the database's scope is wider,
the page is refused. If it is narrower, the narrower scope applies
([#389](https://github.com/epiphany40223/parishkit/issues/389) L3). A user the
application treats as Admin or Staff but the database gives no scope is refused
rather than shown an empty report. A leader's My review work count and the
follow-up menu count read through the same function and cross-check, so neither
shows more than the queue would.

**One page** ([#1133](https://github.com/epiphany40223/parishkit/issues/1133)
step 2b, Administrator approval 2026-10-14). The Ministry requests summary and
the Ministry follow-up queue are one page and one menu entry, **Ministry
requests**, at `/admin/reports/ministries/`. It is built on the
[follow-up queue](../admin-portal/spec.md#follow-up-workflows), because
recording happens per request. The queue's old address,
`/admin/reports/ministries/follow-up/` (and its slashless form), answers 404
with no redirect
([legacy URLs](../ui-conventions/spec.md#addresses-and-legacy-urls)). The
request pages, the bulk outcome, Export these requests and Roster changes to
enter keep their addresses under `follow-up/`. The separate summary page is
retired, along with its Ministry-name search, its paging and sort, its per-row
Follow-up progress column and bars, and its "Follow up these requests" link.
Its totals and its follow-up packet move to the one page (both were
removed later, #1676 and
[#2394](#follow-up-packet-removed)). Rejected: keeping
two pages with links only (step 1 did that, and two pages still listed the
same requests), making the summary the base, and a separate leader portal
(rejected in #533). The host `report ministry` command is retired with no
replacement (Administrator, 2026-12-07; #2780).

**The review worklist** ([#1684](https://github.com/epiphany40223/parishkit/issues/1684)).
Ministry requests is the Ministry stream's
[review worklist](../review-pipeline/spec.md#review-worklist): the shared
component, its words and its selected-state icons, at the same address. It
replaces the queue table, its Status and Outcome filters and its bulk
outcomes; the request pages, the remembered view and
Export these requests stay. From the top, the page shows:

1. The heading, whose line holds the Help control of a
   [converted page](../ui/spec.md#which-pages-this-governs)
   ([#2767](https://github.com/epiphany40223/parishkit/issues/2767)),
   opening the `ministry-requests` help topic, and for Staff and
   Administrators the data line, "Names come from ParishSoft data as of"
   its date. The topic replaced the page's About this page
   ([#3196](https://github.com/epiphany40223/parishkit/issues/3196)); its
   sections for Staff and Administrators are kept from
   [a leader](#a-ministry-leaders-view).
   (Roster
   changes to enter, once linked here, is this page's To enter by hand
   Stage since R39;
   [roster entry](../admin-portal/spec.md#roster-entry-on-ministry-requests).)
2. **By Ministry**, a compact table described below, for Staff and
   Administrators only ([a leader's view](#a-ministry-leaders-view)
   has none). It stays above the
   worklist's filters, not between them and the table: its counts apply
   filters in place and the table's height changes with them, so anything
   below the table would move under the pointer
   ([no layout shift](../ui-conventions/spec.md#no-layout-shift)). It is a
   closed disclosure, the first thing under the page header, so the
   worklist's first rows start on a laptop's first screen
   ([#1653](https://github.com/epiphany40223/parishkit/issues/1653)).
   Opened, the counts show below its control and move only what follows
   them ([no layout shift](../ui-conventions/spec.md#no-layout-shift)). Each
   browser remembers it open
   ([disclosures](../ui-conventions/spec.md#disclosures)). The notice shown
   while other campaign work locks edits follows By Ministry.
3. The worklist: its reserved notice line, then its filters, always open:
   **Stage** first, then Search Member or Ministry name, Ministry and
   Request, and for Staff and Administrators **Members**, whose second
   choice lists the requests for
   [Members no longer in ParishSoft](../admin-portal/spec.md#follow-up-workflows)
   (#1217) in place of the old Status choice; then the selection bar, the
   table and **Export these requests**, as
   [follow-up workflows](../admin-portal/spec.md#follow-up-workflows)
   describes.

No totals and no chart sit above the table
([#1676](https://github.com/epiphany40223/parishkit/issues/1676), folded
into #1684): a review worklist has no summary tiles or charts
([review worklist](../review-pipeline/spec.md#review-worklist)). The Join
requests and Leave requests tiles and the "Follow-up progress" chart
(#720, #1133) are removed with their chart code; how many requests are at
each stage is in the Stage filter's choices, and how many each Ministry has
is in By Ministry. Rejected: the two stat tiles with resolved counts
that #1676 first proposed, since the worklist would remove them again.

**By Ministry** has the columns Ministry, Join requests, Leave requests and
To review (and, for Staff and Administrators, Leaders, described below),
with one row for every Ministry in the reader's scope. It does
not follow the filters, because it is the way to choose one Ministry. The
Ministry name is the row header and shows no Ministry DUID
([#1123](https://github.com/epiphany40223/parishkit/issues/1123)). Its
counts are the summary selection's current counts: join requests and leave
requests of any status, and requests of either kind still to review. Counts use
the live requests now: each one that
[stands](../review-pipeline/spec.md#ministry-requests-at-a-submit) and is not
[set aside](../review-pipeline/spec.md#requests-of-an-ignored-new-member), also where the
Family has asked for something newer, and the newest for each Member and Ministry
([#3325](https://github.com/epiphany40223/parishkit/issues/3325)). Requests for
[Members no longer in ParishSoft](../admin-portal/spec.md#follow-up-workflows)
are left out for everyone (#1217). For Staff and Administrators, Join
requests and Leave requests also count the roster rows their Every stage
list holds: accepted requests with
[roster entry](../admin-portal/spec.md#roster-entry-on-ministry-requests)
for a Member no longer in ParishSoft. Each count then equals the list it opens
([#2331](https://github.com/epiphany40223/parishkit/issues/2331)).

Each count that is not zero applies that Ministry and request type to the
worklist below in place, when the reader may follow up that Ministry. It does
not reload the page or jump to the top, and the filters then show what it
applied. A join count sets Request to Join, and a leave count sets it to
Leave; both set Stage to Every stage. A To review count sets Request to
Join or leave and Stage to To review. Each count also clears the search. A count is also an
ordinary link carrying only the worklist's closed link filters
(`?ministry=<DUID>&kind=join&stage=all` and the like; see
[follow-up workflows](../admin-portal/spec.md#follow-up-workflows)), so
opening it in a new tab shows the same view. A zero count is plain
text, and each link's accessible name names its Ministry ("3 join
requests for Choir"), as [count links](../ui-conventions/spec.md#admin-tables) ask.

A reader whose scope holds one Ministry sees a single line instead of a
table. A long list scrolls inside a bounded box. By Ministry is redrawn with
every in-place refresh, so the change a decision makes shows in its counts.

**Leaders** ([#1594](https://github.com/epiphany40223/parishkit/issues/1594)).
Staff and Administrators see one more column, Leaders, after To review, so
they can tell which Ministries' requests nobody but Staff will work. A
Ministry leader never sees it, on the page or from the command line. Each
cell is one short status, shown as a
[status indicator](../ui-conventions/spec.md#status-indicators) (a word, an
icon and a colour). No leader is a fact that a parish may plan, as Home's count
of those Ministries is, so it has the neutral badge's colours and a minus sign;
the Warning is for the two states where somebody can act
([#4239](https://github.com/epiphany40223/parishkit/issues/4239)):

| Leaders cell | Meaning | State |
| --- | --- | --- |
| No leader | ParishSoft lists nobody who leads this Ministry with a valid email address, under the [leaders definition](../data/spec.md#ministry-leaders): no active Member holds one of the campaign's Ministry leader roles on its roster, or none of them has a valid email address. | Neutral |
| No user yet | It has leaders, but none of their addresses is an Admin portal user yet, so none of them can sign in. An Administrator can import them on Users ([ParishSoft Ministry leaders without a user](../admin-portal/spec.md#parishsoft-ministry-leaders-without-a-user)). | Warning |
| Not signed in yet | At least one leader's address is a user, but none of those users has signed in successfully, or none can now (a disabled Google identity counts as a user but not as signed in). | Warning |
| 1 signed in, 2 signed in, … | How many of its leaders' users have signed in successfully at least once. | Working |

Staff learn from this column whether a single-leader Ministry's leader has
signed in; #1594 accepts that, since counts are enough to act on. A leader
counts once per email address; an address that several leader
Members list is one leader. A user counts when its role is Ministry leader,
Staff or Administrator, the roles that give a leader's Ministries; a sign-in
counts when it opened a session, as the Users page's Last successful sign-in
does, from a Google identity that is not disabled. A Ministry marked
"Removed from this campaign" or "Not in ParishSoft" has no leaders, since
the leaders definition leaves it out, so it reads No leader. A reader whose
scope holds one Ministry gets the same words after the counts on its single
line. The cells are never links and name nobody: no leader's name, Member
or address appears, because the Users page that lists them is
Administrator-only (Administrator decision on #952); counts are enough to
act. The page help explains each word in plain language.

The Ministry requests page reads the column once per rendering, which
includes every in-place refresh, before its guarded read-only response
starts, through the SECURITY DEFINER function
`stewardship_ministry_leader_coverage_v1` (migration 0169). Like the
Users page's leaders read, it answers only the caller's live Admin session (one begun after the
latest Admin-access recovery) whose user is Staff or an Administrator now,
and it records its own `ministry_leader_coverage_viewed` audit event for
each read, with the number of Ministries answered and never an address. It
takes no argument but the session and the correlation, so it answers no
question about a chosen address or Ministry. It returns, for each Ministry
with at least one leader, three counts only: leaders, those that are users,
and those users that have signed in. A Ministry it does not list has no
leader. If the read is refused, the page is refused, as for any other
failed access check; if the read fails, the page shows the usual
"temporarily unavailable" answer. The column changes only with a ParishSoft
refresh, a users change or a first sign-in, and each read is an audited
view, so the page does not re-read it on a timer (automatic re-reads are
passive and never audited,
[#1586](https://github.com/epiphany40223/parishkit/issues/1586)); the
Leaders column is excluded from any such timer re-read and shows the
current values on each page view and in-place refresh. Its cells
are ordinary table text, so the column keeps the table's row height
([no layout shift](../ui-conventions/spec.md#no-layout-shift)).

Rejected: listing the leaders' names and addresses to Staff (the Users page
is Administrator-only by decision; counts are enough to act); a separate
"Ministries with no active leader" filter (the column already sorts the
eye, and By Ministry is short; it can be added later); and reading the
coverage inside the guarded response (that read-only transaction cannot
record the audit event).

"Not in ParishSoft" and "Removed from this campaign" are the
Administrator's concern and change nothing a leader does with a request, so
only Admin/Staff see them: each Ministry's notes in By Ministry and the page
help about them
([#1135](https://github.com/epiphany40223/parishkit/issues/1135)).
Until #2330 they read "Not in ParishSoft data" and "No longer in this campaign"
([campaign Families wording](../ui-conventions/spec.md#campaign-families-wording)).
There is no Ministry activity filter (Active, Inactive) any more
([#1267](https://github.com/epiphany40223/parishkit/issues/1267)): the
export refuses an `activity` field
from anyone, and they always send the neutral `any` that the installed
selection and the export capture still take. The queue likewise explains its
"Removed" badge only to Admin/Staff. A leader never meets one, since a
leader leads only the Ministries the campaign asks about (#922).

The page reads its rows and export through the follow-up selection with its
cross-check. For Staff and Administrators, By Ministry reads the Ministry
report selection with its own cross-check, so a reader needs both scopes,
which the same roles hold; a leader's page skips that read
([a leader's view](#a-ministry-leaders-view)). A request review's Edit
carried into another Ministry
([follow-up workflows](../admin-portal/spec.md#follow-up-workflows)) belongs
to that Ministry alone, its Ministry in force, the way Pledges and
Financial stewardship read the Edit in force (Administrator decision,
2026-11-01, on
[#2331](https://github.com/epiphany40223/parishkit/issues/2331#issuecomment-6559704860)). By
Ministry counts it once, under that Ministry; the worklist's Ministry filter
finds it only there; and only that Ministry's leaders have it in their
scope, so a leader of only the Family's Ministry no longer sees it. Each
count link therefore lists exactly what it counts, and the column sums
equal the badge. Frozen migration 0198 made this change; before it, #1684's
migration and #1718 counted and listed an edited request under both
Ministries.
The Leaders column added migration 0169 (above). The page's view audit is
the queue's `ministry_followup_viewed`; it no longer records
`ministry_report_viewed`, which only the retired host `report ministry`
recorded (Administrator, 2026-12-07; [#2780](https://github.com/epiphany40223/parishkit/issues/2780)); older events keep their description.

One Ministry's join or leave list, which only the retired host `export
ministry` wrote (Administrator, 2026-12-07; [#2780](https://github.com/epiphany40223/parishkit/issues/2780)) and which an export requested before then still
renders, follows the Admin table
[column order](../admin-portal/spec.md#table-column-order), leading with the
Member: a list's Member DUID has its
own column next to the Member's name, and a Member added on the form, who has
no ParishSoft DUID yet, shows "New Member" there, followed by the note that
the Member was added on the form; the proposed Member's reference is not
shown ([no Technical details panes](../ui-conventions/spec.md#no-technical-details-panes)).
The row header is just the name. By Ministry names each
Ministry and shows no Ministry DUID. The Member DUID column sorts in the
installed selection's order
([#960](https://github.com/epiphany40223/parishkit/issues/960)), with a
Member added on the form last in either direction. The CSV, XLSX and PDF of a list carry the same
columns as each other, with no internal references
([#966](https://github.com/epiphany40223/parishkit/issues/966)), in the
page's order: Member, Member DUID, Contact status, Outcome, the contact details or
current role, and Submitted last. The page's combined cells are split into
their parts with the page's own words ("Contact status and outcome" is Contact
status and Outcome; "Contact and demographics" is Gender, Age, Email, Phones and Known
primary Family address), as the
[downloaded files](../ui-conventions/spec.md#downloaded-files) convention
allows. A list is always one Ministry's, so its
Ministry name heads the file in its report information, as it heads the
page's list, rather than repeat on every row
([#932](https://github.com/epiphany40223/parishkit/issues/932)); the
Ministry DUID is left out
([#1123](https://github.com/epiphany40223/parishkit/issues/1123)). A Member
added on the form reads "New Member" in the Member DUID column, and the
proposed Member's reference is left out. When two
Members added on the form share a name, they read "New Member 1", "New
Member 2" and so on in form order, so their rows stay distinct in every
format. Form order is the order the Family form lists those Members once
saved: ascending proposed Member reference, whatever the list's sort, with
every request of one Member sharing its label.

The Members joining and Members leaving lists that once opened from each
Ministry's counts, with their **Contact details** controls and their CSV,
XLSX and PDF exports, were retired (Administrator decision, 2026-10-12,
[#1157](https://github.com/epiphany40223/parishkit/issues/1157), the first
slice of #1133 step 2). Members can share a name, and a list of names did not
say which Member a request meant; the request does. Each request's
[follow-up page](../admin-portal/spec.md#follow-up-workflows) now shows its
Member's contact details, and the follow-up queue's **Export these requests**
downloads the queue's filtered set with them (as CSV or XLSX at any size, and
as a PDF of at most 1,000 requests, a limit set by the time a PDF takes to
render; see
[follow-up workflows](../admin-portal/spec.md#follow-up-workflows)). The lists' addresses
(`/admin/reports/ministries/joining/`, `/leaving/` and the export form's
`/admin/reports/ministries/exports/`) answer 404, with no redirect
([legacy URLs](../ui-conventions/spec.md#addresses-and-legacy-urls)). Export
files made from the lists before then stay downloadable for the rest of
their [download window](../operations/spec.md#point-in-time-exports). The
host `export ministry` command, which wrote one Ministry's join or leave
list, is retired with no replacement (Administrator, 2026-12-07; #2780).

Neither list nor its export shows a resolved request's **Entered in
ParishSoft** tick; it is read and set on
Ministry requests at its To enter by hand Stage
([roster entry](../admin-portal/spec.md#roster-entry-on-ministry-requests)).
Ministry leaders never see the tick anywhere
([follow-up workflows](../admin-portal/spec.md#follow-up-workflows)).
The contact details are read through the installed selections (no schema
change for #1157; frozen migration 0119 changed their leader rule for
[#1591](https://github.com/epiphany40223/parishkit/issues/1591), below):
`stewardship_ministry_report_v6`, read for one Ministry and
request kind with every version, gives a join request's gender (a
ParishSoft code read as its census word, as the
[Family form](../parishioner-portal/spec.md#existing-member-census) reads
it), age as of the report date, email, phones and known primary Family
address, and a leave request's current role in the Ministry;
`stewardship_ministry_packet_v2`, the projection of the
[removed follow-up packet](#follow-up-packet-removed), gives a leave
request's email and phones, its scope derived
in SQL from the signed-in user as an export capture derives it. An earlier
version of a request takes its Member's current values. Ministry requests'
[Member cell](../admin-portal/spec.md#follow-up-workflows) and Review one at
a time's Ministry pages show only email and phones, so they read the packet
projection alone, once for every request shown, joins and leaves alike
([#2398](https://github.com/epiphany40223/parishkit/issues/2398)): it applies
the same rule to both, and a per-Ministry report read would cost one query
per Ministry and kind on the page. Both selections look each request's Member
and answer up a fixed number of times, however many Ministries are read
([#3947](https://github.com/epiphany40223/parishkit/issues/3947), frozen
migration 0273), and the report finds each leaving Member's current role by an
index on the Member key inside the stored roster entry, not by reading the
roster ([#4424](https://github.com/epiphany40223/parishkit/issues/4424), frozen
migration 0304). A Member the Family
added on the form is not in ParishSoft yet, so the details are what the
Family entered, and the page says so; in a file such a Member reads "New
Member", and two such Members with one name read "New Member 1", "New
Member 2" and so on in form order (ascending proposed Member reference), so
their rows stay distinct in every format. A request whose Ministry the report
cannot read (one removed from the campaign whose requests were all withdrawn)
shows no details and says so.

A request is read under its current Ministry: the one review's Edit carried
forward ([follow-up workflows](../admin-portal/spec.md#follow-up-workflows)),
whose leaders decide it from then on, else the Family's. The Ministry report
selection, the packet projection and the follow-up selection list, count and scope an
edited request, with its details, under that Ministry only, so its leaders
see the Member's details and a leader of only the Family's Ministry does not
see the request at all
([#1718](https://github.com/epiphany40223/parishkit/issues/1718), frozen
migration 0140;
[#2331](https://github.com/epiphany40223/parishkit/issues/2331), frozen
migration 0198). An earlier version of the request, from before the Edit
and shown with the history option, stays under the Family's Ministry, which
was its Ministry in force, but is not consent there (the rule below): its
leaders see only published values on it. An edited request no longer keeps
the Family's Ministry listed: a Ministry the campaign no longer asks about
stays in By Ministry only while a current request
is in force there. Nothing else changes: each selection still reads only
the reader's SQL-derived scope, and the rule below applies to the current
Ministry's leaders.

Leader phone and email values honor ParishSoft publish flags and show "Not
published" rather than leaking a value, with one exception (Administrator
decision, 2026-10-17, "show own contacts" on
[#1591](https://github.com/epiphany40223/parishkit/issues/1591)): asking to
join or leave a Ministry is consent to be contacted about it, so on a
Member's standing request that Ministry's leaders (the leaders of its
current Ministry, above) see the requesting
Member's own email and phones even when ParishSoft does not publish them.
A request [stands](../review-pipeline/spec.md#ministry-requests-at-a-submit) while
it is neither withdrawn (cancelled) nor replaced; another version shown with the
history option follows one that stands under the same current Ministry.
For a Member the Family added on the form, the values are the ones the
Family entered with the request. A Member whose latest live answer in the
campaign marks them as unable to participate in any ministries (the form's
physical-limitations checkbox, recorded as `cannot_serve` in the response's
`service` answers; their leaves show as "Leave (cannot participate)") shares
nothing unpublished with any Ministry's leaders on any
of their requests, current or in history, in any state (Administrator
decision, 2026-10-18, on
[#1591](https://github.com/epiphany40223/parishkit/issues/1591), applied per
Member). This holds whatever the roster shows: a cannot-participate
response adds leaves only for the Ministries the Member is on, so an earlier
join that was declined or resolved, a leave a ParishSoft refresh confirmed,
and a request to a Ministry the form no longer offers follow the publish
flags too. A Member's answer is the one in the Family's latest live
response that answers the question for that Member (lists them in its
`service` answers with a true-or-false checkbox value; any other entry is
not an answer). Only a later live response that answers it for the
Member without the checkbox lets their standing requests share again; a
response that leaves the Member out, such as one reporting them moved out
or deceased, does not, and a Member never answered is not withheld. A
No stored for a Member whose Ministries the submitted page did not ask about,
because it did not show them or showed them as moved or deceased (named under
`not_asked` in the response's [card answers](../data/spec.md#last-submit-wins)),
is nobody's answer, so the earlier one stays the Member's answer
([#3490](https://github.com/epiphany40223/parishkit/issues/3490), frozen
migration 0257). A
Member the Family added on the form and the ParishSoft Member a refresh
later linked them to
([added Member links](../data/spec.md#proposed-changes),
[#1670](https://github.com/epiphany40223/parishkit/issues/1670)) are one
person: a checked box as either key's current answer withholds the
requests under both, so a later cannot-participate answer for the
ParishSoft Member also covers the earlier added-Member requests. The link
only adds a checked box: each key's requests share again only once neither
key's current answer is checked, so a link the evidence got wrong can only
hide more, never share more. An added Member with no link is answered by
the form's own entry for that person. Both selections read the same answer,
so the request page and Export these requests agree.
Every other Member's standing requests share as above. Nothing else
widens: a Member with no standing request to the Ministry (so every other
Member of the Family), a withdrawn request and other Ministries' requests
keep the publish flags, and
a leader still reads only the Ministries they lead. The rule is enforced in
the SQL selections themselves, so the request page and
Export these requests agree in every format. Admin/Staff may see
operational source contact. Mailing address/demographics are visible to a
Ministry's leaders as
explicitly authorized for this workflow. Birth date itself is not shown when
age suffices.

**A Testing request is no one's consent**
([#3151](https://github.com/epiphany40223/parishkit/issues/3151), decided
2026-12-12, for the Administrator to confirm): while
Ministry requests lists a Testing rehearsal's requests
([Testing answers on a worklist](../review-pipeline/spec.md#testing-answers-on-a-worklist)),
a Ministry leader sees on them only the contact details the Member
publishes in ParishSoft, never the unpublished ones a live request shares,
because staff may enter Testing answers for a real Family that consented to
nothing. That covers the list, the request's page and every other contact
read of a Testing request. Unpublished email and phones read "Not
published"; a primary address ParishSoft does not publish, which a live
join request shows its leaders (above), reads "Unavailable"; a Member the
Family added has no ParishSoft publish flags, so their email and phones
read "Not published" too. Gender, age and a leave's current Ministry role
(only roles that [count as active](../data/spec.md#active-ministry-roles))
show as on a live request. A leader's page says so once where the details
are, under the list's Testing answers notice and in the request's Contact
details: "Contact details the Member hasn't published aren't shown in
Testing." Staff and Administrators see what they see in Production. The
rule is in the selections themselves (`stewardship_ministry_report_v5`
and `stewardship_ministry_packet_v2`, frozen migration 0233).
**Rejected:** sharing them as on a live request, which would show leaders
real Members' unpublished details because a tester ticked a box.

The per-Ministry counts have no export
([#1126](https://github.com/epiphany40223/parishkit/issues/1126)): they hold
no parishioner data, and the page already shows them. The page's download
is Export these requests. A request for a summary
export is refused as an invalid selection; an existing summary file stays
downloadable for the rest of its
[download window](../operations/spec.md#point-in-time-exports). The page shows
the ParishSoft data date but not the data load number, an internal counter.
Every leader view/export is audited with
Ministry scope: a follow-up request page's view records its request's
`ministry_duid`, and **Export these requests** records the sorted Ministry
DUIDs in its file (`ministry_duids`) and whether its contacts were
operational or publish-restricted (`ministry_operational`), as described in
[follow-up workflows](../admin-portal/spec.md#follow-up-workflows).
An export audit event retains the sorted Ministry DUID set actually included
after filtering, plus whether the captured contact projection was operational
or publish-restricted. This result scope is distinct from the potentially wider
authorization scope used for lifecycle checks. A named detail section retains
its Ministry even with no matching Members. One event per action is sufficient; per-Ministry audit fan-out is not
required. These non-sensitive identifiers survive campaign-detail purge with
the audit event and contain no names, contacts, filters or Member values.
The [Admin log owner](../admin-portal/spec.md#logs) includes this set when
filtering audit events by Ministry; it must not depend on retained export rows.
This representation does not change current-policy checks or report columns.

### A Ministry leader's view

A Ministry leader, often an occasional user, sees the same page with two
differences (Administrator decision, 2026-11-08,
[#2395](https://github.com/epiphany40223/parishkit/issues/2395)):

- **A short page help.** The leader reads only the `ministry-requests`
  topic's sections for leaders and for every role, about what a leader
  does here, in place of the long help Staff read (an About this page
  until [#3196](https://github.com/epiphany40223/parishkit/issues/3196)): the
  page lists requests to join or leave the Ministries they lead; a row's
  Accept, Edit or Ignore decides one, and Accept or Ignore can decide
  several ticked rows at once; a filled button sends its request back to
  review, and a greyed one says why it cannot; each Member's email and
  phone numbers are under their name, and Not published means the Member
  hasn't agreed to share it ([#2398](https://github.com/epiphany40223/parishkit/issues/2398));
  each request's own page, opened from its Ministry link, records contact;
  and Review one at a time does the same one request at a time. It leaves out every rule
  a leader cannot act on, and the page leaves out the ParishSoft data date
  ([page help](../ui-conventions/spec.md#page-help)).
- **No By Ministry.** The page neither draws By Ministry nor reads its
  counts, so the worklist follows the page header. The Stage filter and
  the table are unchanged.

Staff and Administrators keep the full help and By Ministry. Rejected:
shortening the help for everyone now, since Staff use its detail.

### A Ministry leader's downloads

A Ministry leader's download of Ministry requests (Export these requests on
Review in bulk, and My review work's download of every request) holds only
what a leader needs (Administrator decision, 2026-11-09,
[#2406](https://github.com/epiphany40223/parishkit/issues/2406)). Its rows
and columns are the ones
[follow-up workflows](../admin-portal/spec.md#follow-up-workflows) lists,
but its report details leave out the display time zone, the age reference
date, the matching results count, the filters, the commitment period, the privacy line,
the contacts and addresses notes and the note on escaped characters
(Text representation). What remains is the report, parish, campaign,
ParishSoft data time and request time, with Request history when the file
holds earlier versions. So the XLSX's Report information sheet holds only
those, and the PDF draws no count tile, no privacy line in its footer and
no display time zone name beside its request time. Its times keep the
zone's abbreviation (such as CDT), the CSV's times keep their offset, and
the XLSX's times are unlabeled. The CSV holds no report details for
anyone ([file design](#file-design)), so a leader's CSV is the same as
before. The list of details is one constant,
`ministry_followup_exports.LEADER_LEAVES_OUT`, applied to the leader's
document, not a check in each writer.

**Every stage.** My review work's download
([#2405](https://github.com/epiphany40223/parishkit/issues/2405)) is the
same export with the Stage filter set to Every stage (`stage=all`): every
request of the Ministries the leader leads, whatever its stage, except
History's earlier versions, which Every stage leaves out on the page too.
It reads through the same scoped selection as Review in bulk, so a leader
gets nothing the page would not show. Each row carries the request's Stage
(To review, Accepted, Ignored, Confirmed) and its Decision, the columns
every reader's file already had (an undecided request's Decision:
[follow-up workflows](../admin-portal/spec.md#follow-up-workflows)).

Staff and Administrators' files are unchanged: they keep every detail to
audit a file. A reader who is also Staff or an Administrator gets their
full file, whatever Ministries they lead. Rejected: leaving the details out
for every role.

### List for typing

After the campaign, some people type the accepted requests into ParishSoft from
paper. Export these requests has one more PDF for them, **Export list for typing
(PDF)** (Administrator decision, 2026-12-29,
[#4306](https://github.com/epiphany40223/parishkit/issues/4306)): a table of only what
typing needs (`reports/ministry_typing_list.py`), drawn as Memberships to renew's PDF is
([file design](#file-design)). It has the page's applied filters, its address, form and
audit record, whose count and Ministries are those of the requests listed.

**Which requests.** Of those the filters select, the ones for which the other files
name a Ministry to enter
([follow-up workflows](../admin-portal/spec.md#follow-up-workflows)); one function
decides both (`ministry_worklist.ministry_to_enter`):

- **At To enter by hand:** its decision is Accepted, Accepted (edited) or Added by the
  parish, and nobody has marked it as entered. Its Member may no longer be in
  ParishSoft. One that ParishSoft already holds is not listed, except a New Member's:
  the page can't tell that of them.
- **At Entered by hand, with the flag Not seen in ParishSoft:** it may have to be typed
  again.

Every other one is left out: at To review, Ignored, Confirmed or History, at Entered by
hand without the flag, or already in ParishSoft. If the filters select any of those,
the head of every page says how many aren't listed because there is nothing to type for
them.

**Columns.** Done (a square to tick), Member, Member DUID, Family, Family DUID, Ministry
to enter (an Edit's, else the Family's), Request (Join or Leave) and Current role (a
leave's; a join has none). It has no contact detail, note or reason for leaving.

A row also says what would make typing it unread a mistake:

- **Under the Member:** their ParishSoft status, when ParishSoft no longer lists them.
- **Under a New Member** (numbered where two have one name): how far the person is in
  Census changes. The words are "not accepted in Census changes yet", "not marked
  entered yet", "entered, DUID unknown" or "entered in ParishSoft". The last has the
  person's DUID in the Member DUID column, which is otherwise empty, to write in. The
  DUID is the one a refresh checks their requests by (`ministry_typing_list.PEOPLE`):
  the one typed at the mark in force, else the one a refresh linked. This takes one
  query, for the list alone, on the web login's own read rights.
- **Under the Ministry:** "Removed from this campaign". Its DUID follows its name where
  two Ministries share the name, or ParishSoft no longer gives one.
- **Under the request:** "Family unticked", "Family chose to continue" or "Family removed
  this New Member" with its date; "Typed before. Not seen in ParishSoft."; and "See the
  other line for this Member." where one Member has two for one Ministry.

**Order and head.** By the name of the Ministry to enter, then by Member, whatever the
page's sort: whoever types opens one Ministry after the other. Under the title, every
page says how many requests there are to type, the filters
[in words](#file-design), what was left out, "ParishSoft data as of", and on that same
line the [commitment period](#file-design), if the campaign has one: the dates to type.
The download time is on the right.

**Who gets it.** Staff and Administrators. A Ministry leader is not offered it, and a
post of it is refused (403): only Staff type into ParishSoft, a leader's page never says
what waits for that ([#1160](https://github.com/epiphany40223/parishkit/issues/1160)),
and a leader's files leave the Family blank. Staff who also lead a Ministry get it.

**When it is unavailable.** While the filters select requests but none to type, its
button alone is unavailable, and a line below the row says so. The PDF's limit of
requests counts only those listed, so the list can work while Export PDF doesn't. A
post of it without the page's Stage is refused (400).

Rejected: changing the other PDF, which has the notes and history that a decision
needs; a spreadsheet, which prints too small and can be made from the CSV; and marking
requests as entered from the paper, since the next refresh confirms them.

### Ministry request outcome labels

A Ministry request's outcome reads the same everywhere it shows: the
follow-up queue, the request page and its history, the queue's Export these
requests and the retired join and leave lists' stored files
([#1132](https://github.com/epiphany40223/parishkit/issues/1132)). The
labels, by stored outcome: an unresolved request has none; `joined` is
`Joined the Ministry`; `leave_confirmed` is `Left the Ministry`; `declined`
is `Declined / no longer interested` on a join request and `Stayed in the
Ministry` on a leave request; `no_response` is `No response`; `duplicate` is
`Duplicate request`; and `other` is `Other` with its notes/reference.

The stored code is the same for both kinds, so a leave request someone resolved
as `declined` before the labels changed reads `Stayed in the Ministry`: the
Member did not leave. The follow-up queue's Outcome filter covers both
kinds, so there `declined` reads `Declined / stayed`. Nobody records
`duplicate` any more (the system never creates duplicates, since a Family's
resubmission replaces its request), so neither the request form nor the
Outcome filter offers it; a request already resolved that way keeps its label
([#1131](https://github.com/epiphany40223/parishkit/issues/1131)).

## Follow-up packet removed

The multi-Ministry Follow-up packet was removed from the Admin portal for
every role (Administrator decision, 2026-11-08,
[#2394](https://github.com/epiphany40223/parishkit/issues/2394)). It was a
printable PDF, XLSX or CSV working sheet: for each chosen Ministry, its
chairs and one row per latest join or leave request, with recorded contact
dates and outcome and blank cells to complete by hand. Ministry leaders
work from the [Ministry requests](#ministry-change-summary) worklist and
its Export these requests, Review one at a time, and each request's own
page. The form at the foot of Ministry requests, its address and the
command line's `export ministry-packet` are gone, with no redirect.
Rejected: hiding it from Ministry leaders only; code nobody uses still
costs maintenance and test time.

Packet files made before the removal stay downloadable for the rest of
their [download window](../operations/spec.md#point-in-time-exports). A
packet export still queued or running at the upgrade cannot finish: the
worker no longer renders a packet capture, so each attempt ends in an
error, and the export is retried with backoff up to five attempts and then
marked failed, with errors logged, as a summary capture is (#1126). The
deploy therefore checks first that no packet export is queued or running.
A new packet request is rejected when it is made. Past System log entries of
`admin_cmd_export_ministry_packet` keep their description. The packet's
projection stays: the request page and
Export these requests read a leave request's email and phones from it
([Ministry change summary](#ministry-change-summary)). The Ministry export
capture (`stewardship_ministry_export_capture_v2`) refuses a `packet`
action, and a `ministries` selection on any action, as invalid parameters
since frozen migration 0217
([#2399](https://github.com/epiphany40223/parishkit/issues/2399); a
forward migration, per the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy)),
so it accepts only one Ministry's join or leave list, and the campaign-wide
summary that nothing has sent since
[#1126](https://github.com/epiphany40223/parishkit/issues/1126). Since frozen
migration 0276 it also refuses filters without a zone. Packet captures and
export requests made before 0217 are ordinary export history.

## Pending census changes

**Access:** Admin and Staff; never Ministry leaders. Staff and
Administrators review every census change and record what was entered by
hand; only an Administrator starts an update run (while updating is on)
([role-specific actions](../review-pipeline/spec.md#role-specific-actions)).

The page is **Census changes** under Review work
([#528](https://github.com/epiphany40223/parishkit/issues/528)): the
census stream's [review worklist](../review-pipeline/spec.md#review-worklist)
([#1683](https://github.com/epiphany40223/parishkit/issues/1683)), listing
every census change Families reported, from review to the moment it reaches
ParishSoft, by hand or by
[publication](../data/spec.md#review-and-publication). It reads the existing
[proposed-change rows](../data/spec.md#proposed-changes) (one per atomic
Family request) and the handling registry there that classifies each field,
and derives each row's stage from its stored decision and execution
([existing state to stage](../review-pipeline/spec.md#existing-state-to-stage));
it stores no stage of its own. It reads the
[answers that count now](#answers-that-count-now): the live responses'
changes and the parish's additions, or, while the site is in Testing mode,
the current rehearsal's, reviewed as live ones are
([Testing answers on a worklist](../review-pipeline/spec.md#testing-answers-on-a-worklist),
[#3151](https://github.com/epiphany40223/parishkit/issues/3151)).
Pledges, share methods and Ministry rosters are not census
changes; the
[data workflow](../data/spec.md#review-and-publication) says where they go.
The page's shared parts (the Stage filter, the row icons and their selected
state, the bulk bar, the dialogs and their notes) are the review worklist's;
this section says only what is particular to census changes. Its words are
the [pipeline vocabulary](../review-pipeline/spec.md#pipeline-vocabulary):
*Approve* and *To do* are no longer used on the page.

### Census change rows

One row per change. The columns follow the shared
[column order](../ui-conventions/spec.md#table-column-order): Family (the row
header: surname, then heads, as on the
[Campaign Family directory](#campaign-family-directory);
the search, sort and downloads use the same name, and a Family the data no
longer has shows the
[Not in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
badge), with its Family DUID on the line under it, then:

- **Who**: the Member, "New Member" with the proposed Member's name, or the
  Family for its household fields (home and mailing address, email opt-out).
- **Member DUID**, on the line under Who: the Member's ParishSoft DUID, "New Member"
  for a Member added on the form, and blank for a household change. Rows
  without a DUID follow the Members on the first click.
- **What changed**: the field's plain label (Mobile phone, Home address,
  No longer in this household, Deceased, New Member, and so on).
- **How it reaches ParishSoft**, in the downloads only (the table leaves
  it out so it stays narrow, and the filter of that name still narrows
  the rows; Administrator, 2026-10-19): *Automatic* for a field the
  [handling registry](../data/spec.md#proposed-changes) marks API-writable,
  *By hand* for every other row, and for every row while
  [updating is switched off](#updating-switched-off). A Family address, a
  death date, a gender, and any answer that removes a recorded value are
  *By hand*, because ParishSoft's API cannot carry them (see the
  [handling registry](../data/spec.md#proposed-changes) and the
  [data workflow](../data/spec.md#review-and-publication)). A deceased Member
  has two rows, *Deceased* and *Death date*: Staff enter them in ParishSoft
  together and mark both entered.
- the worklist's shared columns: **Baseline** (ParishSoft's value when the
  Family answered; blank where no verified ParishSoft read exists for the
  field, today the mailing address, or ParishSoft has no value; a home
  address with no country, since ParishSoft gives none), **Family's answer**,
  **Reviewer's value** (an Edit's value), **ParishSoft now** (on rows whose
  value is in question, such as a Conflict), **Stage** (with the decision
  behind it, an earlier decision a Conflict holds but that is not in force, a
  failed update, and the note on a value the Family
  [took back after it was entered](../review-pipeline/spec.md#taken-back-after-it-was-entered),
  or a [report](../review-pipeline/spec.md#reports-taken-back-after-they-were-entered)), **Submitted**
  and **Last decision** (who, when and the note of the latest review or
  mark), then the row's action icons, sharing cells as the
  [review work tables](../ui-conventions/spec.md#review-work-tables) do.
  Values appear in full (a long one under Show all): Staff need them
  to type into ParishSoft, and every view and download is audited. Several
  email addresses are separated by ";", as they must be in ParishSoft
  ([#3717](https://github.com/epiphany40223/parishkit/issues/3717)). The
  Baseline and ParishSoft now, here, on the Family's page and in the
  downloads, keep a comma that ParishSoft has between two addresses, which
  makes them one that is not valid
  ([#4364](https://github.com/epiphany40223/parishkit/issues/4364)). The
  stored value joins valid addresses with a comma too, so the ParishSoft
  contact record says which it is. Where that record is gone, it shows
  ";". A refresh still takes such a value for the answer, but a row that is not
  entered yet, or is ignored, then shows ParishSoft now instead of saying that
  ParishSoft holds the value or matches the answer. An
  address names its country, as
  [on the Family form](../parishioner-portal/spec.md#family-census). A blank
  Family's answer means the Family removed the value: remove it in
  ParishSoft, or Ignore the row to keep it. A birth date the Family gave as
  Unknown shows *Unknown*, also among a New Member's details, which leave out
  whatever else the Family left blank.

Family, Family DUID, Who, Member DUID, What changed and How it reaches
ParishSoft sort the table; Stage is chosen with the Stage filter.

A *Conflict* means ParishSoft changed after the Family answered: ParishSoft
now differs from the Baseline. It never resolves by silent last-write-wins:
the reviewer decides again against ParishSoft's current value
([below](#automatic-census-review)).

### Census change filters and downloads

The filters sit above the table, always open, as on every
[worklist](../ui-conventions/spec.md#admin-tables): **Stage** first, with
each stage's count (To review and Conflict together by default, the
stages the menu's badge and Home count, as the
[Review worklist](../review-pipeline/spec.md#review-worklist) records; then
To review, Conflict, Ready to update,
Updating, To enter by hand, Entered by hand, Updated in ParishSoft,
Confirmed, Entered incorrectly, Not seen in ParishSoft (offered only while a
change has it), Ignored, History for superseded and cancelled rows, and Every
stage, which counts everything but History), then a Family name, Member name or DUID search, how the change reaches ParishSoft (Automatic and by hand, Automatic
only, By hand only) and kind of change (contact details, moved, deceased,
new Member). Each Stage count counts the changes the other filters keep, so
it is the number of rows choosing that Stage lists, as on the other review
worklists; under the default filters it is every change's
([#2331](https://github.com/epiphany40223/parishkit/issues/2331)). There is
no submitted-date filter, as on
[Additional information](#additional-information) (#1888). The page has no
summary: the counts are the Stage filter's. Sorting, paging and filters act
[in place](../ui-conventions/spec.md#in-place-controls), and the address
bar then shows the view's own address with its Stage, closed filters and
table choices, so a reload draws the same view; the name search stays in
POST bodies, so a reload clears only it, and a link carrying a search is
refused (R38). The removed Submitted from and Through filter's `start`,
`end` and `zone`, in a link or a form (a page drawn before #1888), are
ignored, never refused; the retired `report census` and `export census`,
which kept them, are gone (Administrator, 2026-12-07; [#2780](https://github.com/epiphany40223/parishkit/issues/2780)).

The filtered list downloads, from the pane below the table, as CSV, XLSX or
PDF, in the table's [order](../ui-conventions/spec.md#default-row-order),
the changes the parish added among their Family's, every format with the page's values
([downloaded files](../ui-conventions/spec.md#downloaded-files)), audited with
a count like the other report downloads. The PDF has a
[record card](#file-design) for each change, titled by its Family, its times in
the parish's date format; the CSV gives them in ISO 8601 and the XLSX as native
dates. A card gives, in this
order: Who and Member DUID, What changed, ParishSoft now and Baseline, Family's
answer and Reviewer's value, Stage and How it reaches ParishSoft, Submitted and the
latest decision, then the ParishSoft statuses.
After its table sheet the XLSX has a "Report information" sheet stating what
the PDF's page frame states: parish, campaign, "ParishSoft data as of" with
the time of the data that ParishSoft now comes from
([#4239](https://github.com/epiphany40223/parishkit/issues/4239)), download time
and zone, the number of changes and the privacy line
([#926](https://github.com/epiphany40223/parishkit/issues/926)), and, as the PDF
does under its title,
[which part of the list](#file-design) the file holds.
The files' columns are: Family, ParishSoft status (the page's
[Not in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
badge in a column of its own, with Family blank, for a Family the data no
longer has; blank otherwise), Family DUID, Who, Member's ParishSoft status
(the Who cell's badge, for a change whose Member is no longer an active,
living Member of its Family; blank otherwise,
[#1752](https://github.com/epiphany40223/parishkit/issues/1752)), Member
DUID worded as on the page (the DUID, "New Member", or blank for a
household change), What
changed, ParishSoft now (blank where ParishSoft's value is not known, also for a
Member or Family [no longer there](../review-pipeline/spec.md#baseline-refresh-re-evaluation)
(rule 4), and on a value the Family
[took back after it was entered](../review-pipeline/spec.md#taken-back-after-it-was-entered),
or a [report](../review-pipeline/spec.md#reports-taken-back-after-they-were-entered),
until a refresh has read ParishSoft since), Baseline ("(blank)" where the page says
so), Family's answer, Reviewer's value,
How it reaches ParishSoft, Stage (the page's stage word, with "Not seen in
ParishSoft" where the page has that flag, then every line that the page has under
the stage, in its words and order), Submitted, then Recorded by,
Recorded at and Note, the latest review or mark, or the Family's answer that
reopened the change
([#932](https://github.com/epiphany40223/parishkit/issues/932),
[#528](https://github.com/epiphany40223/parishkit/issues/528),
[#4322](https://github.com/epiphany40223/parishkit/issues/4322)). Until
[#1683](https://github.com/epiphany40223/parishkit/issues/1683) the Stage and
Reviewer's value columns were Status (with the words *To do*, *Published*
and so on) and Edited value; a spreadsheet that reads them by heading needs
updating. The page's Actions column has no file column.

A blank Family's answer is written "(blank)", as on the page
([#4277](https://github.com/epiphany40223/parishkit/issues/4277)): an empty cell, or a
card without the line, reads as nothing to do. Where someone has to type the change
(To enter by hand, Entered incorrectly, or Not seen in ParishSoft) and no Reviewer's
value stands in for the answer, it says "(blank): remove it in ParishSoft" if
ParishSoft has a value, or, where its value now isn't known, had one before the
answer or was given one that the Family then took back. Where nobody could ever read
the value, it says "(blank): remove any value in ParishSoft". A value the Family never
had stays at "(blank)". A birth date that the Family doesn't know follows the same rule
with "Unknown" in place of "(blank)", since nobody can type that word into a date. A
change the parish added has no Family's answer, so its cell stays empty.

The downloads move to
the shared export component with
[#1687](https://github.com/epiphany40223/parishkit/issues/1687).

The page and its downloads are enough for Staff to apply every change by hand
if publication is not ready.

### Manual census resolution

A By hand change is reviewed like any other
([decision 2](../review-pipeline/spec.md#decisions)): **Accept** moves it
from *To review* to *To enter by hand*, and **Entered by hand** (a check in
a box) records that someone typed it into ParishSoft (execution
*resolved_external*). Entered by hand is offered only once the change is
accepted: on a *To review* or *Conflict* By hand row it is neither shown nor
admitted, so Staff working through a list Accept (in bulk if they like) and
then mark Entered by hand (in bulk too). Until [#1890](https://github.com/epiphany40223/parishkit/issues/1890) Entered by hand
on a To review row accepted and marked it in one step; such changes keep
their history and are shown Accepted. Before #1683 these rows were *To do*
and went straight to Entered in ParishSoft or Ignore; the page's About
panel said that they are now To review, until its help topic replaced it
and left that dated note out
([#3196](https://github.com/epiphany40223/parishkit/issues/3196)). A To
review, Ready or To enter by hand row whose
value ParishSoft already holds says "ParishSoft already holds this value."
under its stage and keeps its stage
([rule 1](../review-pipeline/spec.md#baseline-refresh-re-evaluation)). A
mistaken mark is undone by Back to review, with a required note, which
returns the change to the stage before the mark, To enter by hand with its
decision kept (one accepted and marked in one step stays Accepted), as every
terminal outcome is
([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage),
[#1840](https://github.com/epiphany40223/parishkit/issues/1840)); a later different Family answer creates a new row (the same answer
again keeps the entered change,
[resubmission](../review-pipeline/spec.md#resubmission-before-the-reviewed-form)).
Its dialog says to check ParishSoft first. Who, when and the note are kept as
history.

Before #528 the web role could change a proposal only after a later Family
response, to *superseded*, *cancelled* or *resolved_upstream*, so marking
shipped with forward migration 0060, following the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy).
Each mark is one immutable resolution row (who, when, the note), which the
database pairs with the proposal's result and a `census_change_updated`
audit event naming only the versions. The web role may set
*resolved_external* only with such a row, and the row's own guard checks the
actor, the campaign, the proposal's version and its starting state again (a
By hand change, pending and accepted since #1890; before it, pending or in
conflict, not ignored). The page records
Ignore and Back to review as reviews (below); the resolution row's
*ignored* and *reopened* actions were the retired `census resolve`'s
(#2780), and nothing records them now.

Since Family addresses are not yet written by publication (see the
[data workflow](../data/spec.md#review-and-publication)), an address
entered in ParishSoft stays *To enter by hand* until it is marked.

On a New Member row, Entered by hand (from the row's own icon) asks for
the **ParishSoft Member DUID** of the Member Staff added, optional, with its
help line, "The new Member's DUID in ParishSoft. Leave it blank if you do
not have it.", and its tip, "The next refresh confirms the entry when
ParishSoft lists this Member in the Family. You can add the DUID later." A
value that is not a whole
number, that is a Member the Family already listed, or that another New
Member of the Family is entered as, is refused with its reason in the
dialog. The row then says "ParishSoft Member DUID N." under its
stage. The bulk bar asks for none. While such a row is Entered by hand and
not Confirmed, it also offers **Correct the ParishSoft Member DUID** (**Add
the ParishSoft Member DUID** when the mark names none; a pencil, after the
selected Entered by hand icon, which stays selected and where focus
returns) to Staff and Administrators. Its
dialog says "Record the DUID of the Member you added. Check the Member in
ParishSoft first: the next refresh checks the entry again." and asks for
the **ParishSoft Member DUID**,
required, filled in with the DUID the mark names (blank when it names none),
with its help: "The DUID ParishSoft gave the Member you added. The next
refresh checks the entry again with this DUID." Recording it marks the row
Entered by hand again with that DUID; a DUID the
[rules](../review-pipeline/spec.md#refresh-checks) refuse (the same DUID as
now among them) is refused at the field, with "Correct the Member DUID, then
record it again." The notice says "… had its ParishSoft Member DUID
corrected." (or "added."). What the refresh does with it, for the row and for the
person's Ministry requests, is the
review pipeline's
[refresh checks](../review-pipeline/spec.md#refresh-checks); so is an
Updated in ParishSoft row a later refresh puts back in Conflict, To review
again, which says "ParishSoft no longer holds the update." under its stage.

### Automatic census review

Every census change is reviewed on the worklist by Staff or an Administrator
([decision 1](../review-pipeline/spec.md#decisions)), with the row's icons
or the bulk bar, each decision with an optional note, acting
[in place](../ui-conventions/spec.md#in-place-controls):

- **Accept** (a check mark): decision *approved*. An Automatic change
  becomes *Ready to update*, waiting for an Administrator's update run
  ([Update ParishSoft](#update-parishsoft)); a By hand change, or any
  change while [updating is switched off](#updating-switched-off),
  becomes *To enter by hand*. On a *Conflict*, Accept is decided against
  ParishSoft's current value: it is today's "use the Family's value anyway"
  ([#528](https://github.com/epiphany40223/parishkit/issues/528), ADM-09.03).
  The review records ParishSoft's current value, and the ParishSoft
  snapshot it came from, as the *accepted base*, and the change becomes
  *pending*. Publication then merges against the accepted base instead of
  the Family's baseline ([data workflow](../data/spec.md#review-and-publication)),
  so it writes the Family's answer (or the reviewer's value) only while
  ParishSoft still has the value the reviewer saw. The Family's baseline is
  never changed. Accept on a Conflict whose ParishSoft value is unknown (a
  change ParishSoft could not be read for) is not offered; it waits for a
  refresh.
- **Edit** (a pencil): Accept with a value, the reviewer's value that is
  carried forward instead of the Family's answer, shown as *Accepted
  (edited)* ([#528](https://github.com/epiphany40223/parishkit/issues/528),
  ADM-09.04). The Family's answer is never changed and stays in its column
  beside it. It is offered for every field a value can be typed for: a
  Member's names, prefix, suffix, birth date, gender, marital status,
  email, phones, language and death date, and a Family's home and mailing
  address. Moved, deceased, the email opt-out and a New Member are Accept
  or Ignore only. The editor starts with the value carried forward now (the
  reviewer's value, else the Family's answer): a date field no later than
  the campaign's today for a birth or death date (and, once changed, not
  before 1900, [as on the Family form](../parishioner-portal/spec.md#common-validation)),
  the census choices for Gender and Marital status, an address's own parts checked as the Family form
  checks them, and otherwise text no longer than the field takes (for an
  Automatic change, no longer than ParishSoft's request schema takes:
  First name 30 characters, Email address 150, a phone 25). The value is
  read as the Family form reads its own answer (a phone must be a whole
  number, email addresses are checked and joined, a required name cannot
  be blank), and an Automatic change's must fit ParishSoft's request schema
  as publication will send it; Gender is held to its census choices only,
  since its ParishSoft encoding is not settled yet. A value the server
  refuses is answered with the reason at the field in the dialog, and the
  field is marked in error until it is edited
  ([field errors](../ui-conventions/spec.md#field-errors-and-live-checks));
  nothing is recorded. A blank value is refused: Ignore leaves ParishSoft as
  it is. A value equal to the Family's answer is a plain Accept, so
  Reviewer's value never repeats it. On a Conflict, Edit accepts against
  ParishSoft's current value as Accept does. Edit is per change only, never
  part of bulk review.
- **Ignore** (an eye struck through): decision *ignored*, leaving ParishSoft
  as it is.
- **Back to review** (choosing the pressed Accept or Ignore again,
  [decision toggles](../ui-conventions/spec.md#decision-toggles); the bulk bar's own button): decision *unreviewed*, on an
  accepted change not yet in its update or entered, or on an ignored one,
  with an optional note either way
  ([#1889](https://github.com/epiphany40223/parishkit/issues/1889)). Back to review
  on a change accepted over a Conflict puts it back to *Conflict*, and the
  accepted base no longer counts, so no later Accept can publish over
  ParishSoft's value without deciding the Conflict again. A reviewer's
  value is kept (a later Accept keeps it too) until the next Edit, with one
  exception: undoing an accepted Edit, alone or in bulk, removes it where the
  Family's answer is blank or Unknown, since Edit can't take that answer and no
  Accept could reach it
  ([#4376](https://github.com/epiphany40223/parishkit/issues/4376)). The removal
  is a second review row under the same user and note, and the
  [Timeline](#timeline-review-lines) names the value removed. The undo's dialog
  then adds "This removes the Reviewer's value.", and the bulk Back to review's,
  while such a change is ticked, "A ticked change whose Family's answer is blank or
  Unknown loses its Reviewer's value." The value is removed even when the Family
  has since seen it on its form and left it there (decided 2026-12-30): a
  reviewer's value left as shown is no answer of the Family's own, so what the
  Family asked for is still the removal. So on a To
  review or Conflict change that has one, Accept's dialog adds "This accepts the
  Reviewer's value. To accept the Family's answer, choose Edit and enter it."
  Where that answer is blank or Unknown, the second sentence is "To accept the
  Family's answer, undo this Accept and choose Accept again.": such a change
  still has a value when a refresh, an undone Ignore or an undo from before #4376
  left it there. While a change with one is ticked, the bulk bar's adds "A ticked
  change that has a Reviewer's value is accepted with that value, not with the
  Family's answer."
  ([#4374](https://github.com/epiphany40223/parishkit/issues/4374)). Accept on a
  pledge in Conflict takes the Family's answer, so Pledges says no such thing.

The address editor (Edit's, and [Add](#census-add)'s for a Family address)
asks for the parts in the Family form's order, Country first ([Family
census](../parishioner-portal/spec.md#family-census), #1785): Country,
Street, "Street, second line (optional)", City, State, and ZIP code. Country
starts as the address's own, or United States for a blank address. For the
United States, State is the Family form's drop-down of the regions the
server accepts ("Kentucky (KY)", submitting the code) and the postal field
is labelled "ZIP code"; for any other country, State is free text labelled
"State, province or region" and the postal field "Postal code". Changing
Country swaps the State control in place, at the same position, and each
State control keeps its value while the other shows, so switching back
restores it; only the shown one is sent. A US region the list does not offer
(parish records take any text) is kept, shown and selected, so the server
refuses it at State ("Choose a state from the list.") rather than it being
silently dropped. As before, the ZIP code's format is checked by the server
only, which refuses it at the field. Unlike the Family form, typed region
text does not carry over to the drop-down on switching to United States: a
reviewer corrects one address at a time and picks the state. The server
checks the parts with the Family form's own address rules and messages.

Each is offered only while the change's stage allows it
([individual actions](../review-pipeline/spec.md#individual-actions)): never
while it is *queued* for publication (Updating) or once it has a final
outcome. Each review changes the proposal's version, so a publication plan
that included it no longer matches and must be confirmed again with the
review in view. If a refresh brings a new ParishSoft value first, the
accepted base no longer counts either: an open change's approval goes back
to *To review* and the change is compared with the Family's baseline again
(a change already queued for publication keeps its approval, and its
publication then meets a conflict). A new value that is the change itself
keeps the approval and the change's stage (Ready to update or To enter by
hand): nothing is left to write, and the row says ParishSoft already holds
it ([rule 1](../review-pipeline/spec.md#baseline-refresh-re-evaluation),
[#1890](https://github.com/epiphany40223/parishkit/issues/1890)). A Family's later same answer does not
carry the accepted base either
([resubmission](../review-pipeline/spec.md#resubmission-before-the-reviewed-form)):
the change comes back as a *Conflict* that shows the earlier Accepted as
held, not in force, with the history line "Reopened: the Family answered
again, so the earlier Accept over ParishSoft's changed value no longer
counts".

**Bulk.** Accept, Ignore, Back to review and Entered by hand sit in the bulk
bar ([bulk actions](../review-pipeline/spec.md#bulk-actions)). Every row
with a bulk-eligible action has a box, By hand rows included, and a button
is available only while every ticked row offers it. The dialog names the
exact count ("Accept 3 changes?") and takes one optional note, recorded on
each change (required only while a ticked change is at a terminal stage,
[undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage)).
The selection covers the rows on the page shown, at most 100. A page
showing more rows offers no boxes and says to show fewer. Each change is
recorded exactly as its own icon would record it (its own review or
resolution row, version and audit event), all or none, in one work
transaction with the chosen changes locked in primary-key order, each
against the version its row showed. A change someone else updated first
leaves every chosen change as it is, and the notice names it. Each change's
request key is derived from one key per drawn page, so a repeated post
records nothing more. Bulk review adds no audit action of its own.

While other campaign work holds the campaign (a restore review, or a
cleanup, purge or go-live step), the page offers no row or bulk actions and
says why; the list and its downloads still read. The command line
records the same reviews and marks through the page
([generic interface](../admin-automation/spec.md#generic-interface)).

Each review is one immutable review row (who, when, the note and the
resulting decision and edit fields), added by forward migration 0096 under
the [post-launch schema policy](../operations/spec.md#post-launch-schema-policy).
The database pairs it with the proposal's result at the next version and a
`census_change_updated` audit event naming only the versions. The web role
may change a proposal's decision only with such a row, and the row's own
guard checks again that the actor may review, the campaign admits changes,
the version is current, the change is open, and the decision or the edit
changes. Migrations 0107 and 0108 added the edit and the accepted base.
Forward migration 0128 (provisional number,
[#1683](https://github.com/epiphany40223/parishkit/issues/1683)) widens the
guard for the pipeline: a current Staff member or Administrator; any census
change the worklist lists, By hand ones included; a decision and an edit
together when the decision is Accept (Edit is Accept with a value), also
with an accepted base on a Conflict; and, until forward migration 0158
(provisional number, [#1889](https://github.com/epiphany40223/parishkit/issues/1889))
dropped it, a required note to send an ignored change back to review. An edit's value must have its field's shape (a phone
record for a phone, an address of its six parts with a street line for an
address, text otherwise, at most 1,024 bytes), must not be blank and must
differ from the Family's answer, as the census compares values; moved,
deceased, the email opt-out and a New Member take no edit. Clearing needs an
edit to be set. The value's full rules stay in the service, except for an
address: forward migration 0130 (provisional number,
[#1719](https://github.com/epiphany40223/parishkit/issues/1719)) holds an
edited Family address to the same SQL address rules as the Family's own
answer (a known country; for a US address a state or territory and a ZIP or
ZIP+4; a city; each part's length; normalized single-line text), so no
writer can store an address the Family form would refuse.

### Census Add

**Add**, in the selection bar, records a census change no Family answer
asked for ([Reviewed stage](../review-pipeline/spec.md#reviewed-stage),
[#1710](https://github.com/epiphany40223/parishkit/issues/1710)). Staff and
Administrators see it; it is gone while other campaign work holds the
campaign, as every action is. Its dialog asks, in order, what changed (a
Member field Edit takes a value for, or the Family's home address), the
Family DUID, the Member DUID for a Member field, and the new
value in the editor Edit draws for that field; only the controls the chosen
field needs are shown. It may name the Family's ignored change it is added
in place of, and takes the optional note. A mailing address is not offered,
as no form asks for one
([#3274](https://github.com/epiphany40223/parishkit/issues/3274)); one added
before keeps its row and its steps.

The server checks it as the [Edit](#automatic-census-review) checks a value,
by the handling registry's handling for the field (a Family address by the
Family form's address rules), and also that the Family responded in this
campaign, that the current ParishSoft data lists the Member as current in
that Family, that the field has no open change already (an open addition,
or the Family's own change not ignored, which is decided with its own icons:
an Edit corrects the Family's value), and that a change it is added in place
of is that Family's ignored one. A refusal is shown in the dialog at the
field it concerns, with its own code (`add_field`, `add_family`,
`add_no_response`, `add_member`, `add_not_in_parishsoft`, `add_value`,
`add_exists`, `add_in_place_of`); nothing is recorded. The same request key
again with the same Add records nothing more, and with any other Family,
field, value or replaced change is refused.

An added change is a row of the worklist like any other: Who, What changed,
the Reviewer's value (the added value) and no Family's answer, Submitted
when it was added, and Last decision its creator, time and note. Its stage
is *To enter by hand*, with *Added by the parish* under it and its Accept
drawn selected, and *How it reaches ParishSoft* is *By hand*: nothing
writes an addition to ParishSoft, whatever the handling registry says of its
field. Its actions are named for what they do, not Back to review, which
would read as if it had been in review
([#2041](https://github.com/epiphany40223/parishkit/issues/2041)). While To
enter by hand it offers **Entered by hand** and **Withdraw** (dialog
"Withdraw the added Nickname for David Taylor? The Family will no longer
see it."): it moves to *History*, and the field may be added again. Once
Entered by hand it offers **Not entered yet** (its pressed Entered by hand
chosen again), which undoes the mark with a
required note, as on every terminal stage
([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage)),
so the added change is *To enter by hand* again, at its next version, and
**Withdraw**, which undoes the mark and withdraws it in one action, with the
same required note (its two steps, `reopened` then `withdrawn`, each with
its own audit event). Its row draws Accept (selected, Added by the parish), Withdraw and Entered
by hand in both states, Entered by hand pressed once entered: choosing it
again is Not entered yet
([decision toggles](../ui-conventions/spec.md#decision-toggles)).
Every step stays in its history. Entered by hand, Not entered yet (the
bulk bar's Back to review, whose dialog says so while the
page lists an entered addition) and Withdraw are in the bulk bar too,
together with the Family's own changes, all or none; the bulk bar offers
Withdraw only while the page lists a change the parish added, and a ticked
Entered by hand one makes its note required. Each ignored change it replaced shows "Added in its
place:" with the field and value of every addition made for it under its
stage, and the added change says it was added in place of an ignored change.

The field never has two open changes by the worklist's own decisions: while
an addition of the field is open, or Entered by hand and added after the
Family's change was made, an ignored change of the same field, or one
whose terminal step Back to review would undo, offers no Back to review,
and one posted anyway is refused (`reopen_added`; withdraw the addition
first, with Withdraw);
the check runs under the work order. The Entered by hand case keeps the
Family's reviewed form from drawing the addition over an older change
reopened under it, whose own answer would then be lost
([#2008](https://github.com/epiphany40223/parishkit/issues/2008); [What the reviewed form shows](../review-pipeline/spec.md#what-the-reviewed-form-shows)). Likewise an
entered addition's Not entered yet or Withdraw is refused while the field
has another open change, another open addition or the Family's own change
that is not ignored (`reopen_open_change`; decide or withdraw that one
first), in SQL too: the frozen guard (0147) lets an entered addition be
withdrawn only through `reopened`, which it refuses then, so no schema
change is made for it (a forward migration letting `entered` be followed
by `withdrawn` could lift it later, #2041). A later Family response may still ask for the
same field again; the open addition then says the Family has an open change
of this field too, and accepting the Family's change (Accept or Edit, one by
one, or in bulk) withdraws the open addition in
the same action, all or none, so the field never has two values waiting to
be entered (#2041). Its dialog says so in a paragraph of its own under
its body, in the error notice's look, so it is not missed ("This also
withdraws the parish's added Nickname (Dave)."; the bulk Accept's dialog in
general words while the page lists such a change). The withdrawal is the addition's own
`withdrawn` step under the reviewer's name, with the note "Withdrawn: the
Family's own change of this field was accepted.", and its own audit
event. Ignoring the Family's change leaves the addition standing. An
Entered by hand addition is left as it is (it waits for nothing; the
Family's newer change is the one its form shows). Its Baseline is ParishSoft's value of the field when it
was added (blank where it cannot be read, as for a mailing address),
which the database records with the snapshot it came from. No refresh checks
an addition: a marked one stays at Entered by hand, never Confirmed,
Entered incorrectly or Not seen in ParishSoft
([#3714](https://github.com/epiphany40223/parishkit/issues/3714) holds what
a full check needs). So that Staff can compare by eye, ParishSoft now is
filled from the current data, on the page until the addition is withdrawn
and in the downloads, blank where the value cannot be read or the Family
turned the addition down after it was entered; an open addition
whose value ParishSoft has says that ParishSoft already holds it. The
downloads include additions.

An addition is not a proposed change: proposals belong to the Family submit
path. The Family's reviewed form draws a standing addition in its field,
editable, marked "Added by the parish", and a Family that submits that
value unchanged makes no change of its own
([What the reviewed form shows](../review-pipeline/spec.md#what-the-reviewed-form-shows),
[#2008](https://github.com/epiphany40223/parishkit/issues/2008); forward
migration 0170 lets the submission check admit it), which the dialog says:
"The Family will see this value on its form, marked Added by the parish,
the next time it signs in." Forward migration 0129 (provisional number) adds two
migration-owned tables, each INSERT only: the addition (who, when, the note,
the Family, the Member or Family, the field, the value and the change it
replaced) and its one later step (Entered by hand or withdrawn, at most one
per addition). Their guards check the actor and campaign again and,
for an addition, the rules above, the value's shape as 0128 checks an
edit's, and record the baseline themselves. Each row is paired with a
`census_change_updated` audit event naming only its id and version.

### Update ParishSoft

**Access:** Administrator only. Staff and Ministry leaders never see the
page or its link, and its addresses deny them.

**Update ParishSoft** ([#528](https://github.com/epiphany40223/parishkit/issues/528),
ADM-09; renamed from Publish to ParishSoft, and given its confirmation and
run, by [#1688](https://github.com/epiphany40223/parishkit/issues/1688)) is
the page that writes the review pipeline's *Ready to update* census changes
into ParishSoft: the pipeline's
[automatic update](../review-pipeline/spec.md#automatic-update). It drives
the publication pipeline the
[data workflow](../data/spec.md#review-and-publication) defines (preflight,
plan, confirmation, fenced writes, read-after-write, final refresh) and the
[background tasks](../background-processing/spec.md#parishsoft-publication)
that run it, unchanged; this section says only what the Administrator sees
and does. It is at `/admin/reports/census/update-parishsoft/`, reached from
an **Update ParishSoft** link above the Census changes table, and is not a
menu entry: its breadcrumb is Home › Review work › Census changes
› Update ParishSoft. The page's earlier address
(`/admin/reports/census/publication/`) is gone, with no redirect
([addresses and legacy URLs](../ui-conventions/spec.md#addresses-and-legacy-urls)).

The page uses the [pipeline vocabulary](../review-pipeline/spec.md#pipeline-vocabulary):
Accept, never Approve, and Update, never Publish. Only the words changed:
the reason codes below, the audit event types, the task types and the
`parishsoft_publication` setting keep their names, as stored values do
([data integrity](../review-pipeline/spec.md#data-integrity)).

What can be written is narrow. ParishSoft's v2 API writes only contact
fields. The update writes only the Member changes the
[handling registry](../data/spec.md#proposed-changes) marks API-writable
(names, birth date, language, email and phones; gender is by hand while
[#1616](https://github.com/epiphany40223/parishkit/issues/1616) is open),
and never one that removes a value, which the API cannot do. Family
addresses stay by hand
([Family addresses](../review-pipeline/spec.md#family-addresses)), and
every other census change (deceased with its date, moved, new Members and
the rest), as well as Ministry rosters, pledges and share methods, is
entered by hand from Census changes or its own page. An update never
changes a Family's code or link, and never sends mail.

#### Updating switched off

The update ships **off**, and this page stays inert until the
Administrator turns it on. While the deployment's `parishsoft_publication`
setting is off:

- Census changes shows **Update ParishSoft** unavailable, with its reason
  in a reserved line beside it ([prerequisite
  gates](../ui-conventions/spec.md#prerequisite-gates)): "Updating
  ParishSoft is switched off, so accepted changes are entered by hand."
- The page itself, opened by its address, says the same in its page help and
  offers no button. Nothing is queued, read or written, and every post to
  it is refused (`publication_off`).
- Staff enter the API-writable changes too
  ([#3713](https://github.com/epiphany40223/parishkit/issues/3713)). Accepted,
  they are *To enter by hand*, take Entered by hand one by one or in bulk, and
  a refresh checks them, exactly as every By hand change. The stage is worked
  out from the setting whenever a change is read and nothing is stored, so the
  counts, Stage choices, Family page, wizard and downloads all follow it. The
  Status filter does not: an undecided one is still *To review*. An undone
  *Updated in ParishSoft* change returns to *To enter by hand*.

Turning the setting on moves the changes nobody marked to *Ready to update*.
A marked one stays marked and is never planned, and a mark made after an
update was confirmed stops that update's write for its Member. While the
setting is on, an API-writable change takes no first mark; one marked earlier
that is now *Entered incorrectly* may be marked again. The service checks
this, because the database cannot know the setting.

Known limit: a change an earlier run left *failed* or *queued* cannot be
marked, so if updating is switched off it waits at *Ready to update* or
*Updating*. Staff can still finish it by typing its value into ParishSoft: the
next refresh that reads it there moves a *failed* one to *To enter by hand*,
where it takes the mark, and a *queued* one to *Confirmed*.

Turning the update on is the Administrator's decision, made outside the
page, and it needs two things first, in this order, as the
[publication guide](../../../guides/stewardship-member-requests.md#parishsoft-publication)
says:

1. **The contact read is confirmed.** The publication gateway's read
   refuses with `read_unconfirmed` until a reviewed change replaces it.
   That change needs human evidence first: an operator runs the human-run
   `pk-stewardship smoke --target parishsoft_contact ... --send` round trip
   against one chosen test Member and pastes its `confirmed: true` line on
   [#528](https://github.com/epiphany40223/parishkit/issues/528), as the
   [Member contact round trip](../../../guides/stewardship-smoke-tools.md#recording-the-result)
   says. No pull request replaces `read_unconfirmed` without that comment,
   and CI never runs the tool.
2. **The Administrator switches it on**, on both the web and worker
   services, after the Administrator's local check of this page and a
   supervised update of the Test Family (the turn-on sequence recorded
   on #528 on 2026-10-17). No pull request, agent or default turns it on.

If the switch is on while the read is still unconfirmed, a check fails as a
whole in the background and plans nothing; the check's status region says
"ParishSoft's contact details cannot be checked yet, so nothing was
planned" (the preflight task's `census_publication_read_unconfirmed`
failure; see [Update refusals and errors](#update-refusals-and-errors)).

In Testing mode the page works up to the check and stops there: it shows
the plan with the line "Testing mode: ParishSoft was checked, and nothing is
written or marked", and offers no Update button
([data workflow](../data/spec.md#review-and-publication)).

#### Checking ParishSoft

The page opens with what is waiting: the number of *Ready to update*
changes (accepted Automatic Member changes not yet written, including one
whose earlier update failed), for how many Members, with a link back to
Census changes to review more. They are exactly the changes the pipeline
places at Ready to update
([existing state to stage](../review-pipeline/spec.md#existing-state-to-stage)),
except one whose Member the current ParishSoft data no longer lists, active
and living, in the change's Family: [rule 4](../review-pipeline/spec.md#refresh-checks)
keeps such a change open but the check never plans it, so it is counted
apart, in a line of its own ("2 Ready to update changes are for Members no
longer in their Family in ParishSoft, so they are not checked."), and
Census changes shows each with its
[ParishSoft status badge](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft).
An accepted change in *Conflict* is not Ready to update and is not counted,
but the check still considers it, so its Member is held back (below).

**Check ParishSoft** is available while at least one change the check would
plan is Ready to update, no update run is queued or running, and no update
stopped before finishing its Members; otherwise its reserved line says why
("No changes are Ready to update. Accept changes on Census changes first.",
"An update is running. Wait for it to finish." or "An update stopped
before it finished. Run again, under the newest check, must finish it
first."). A
newer check would otherwise strand the stopped plan: its Run again would be
refused as superseded, and the newer plan's confirmation refused while the
stopped plan's writes may still be queued. These gates are the page's, which `pk-admin post` reaches as drawn
([#1755](https://github.com/epiphany40223/parishkit/issues/1755), #2780): the
preflight service itself does not refuse a check during a run. It acts
[in place](../ui-conventions/spec.md#in-place-controls), as Refresh now does
on [Refresh from ParishSoft](../admin-portal/spec.md#manual-parishsoft-refresh):
it queues the preflight task with a request key drawn with the page, so a
repeated click returns the same check, and the region below the button
shows the check's live status through the task's passive status read, with
a link to its Background task page. The check reads every affected Member
from ParishSoft without the cache and without the source lease, so it can
run beside a refresh. When it ends, the page redraws in place with the plan.

The page shows the current campaign's newest plan, whoever made it, with
"Checked by (sign-in address) at (time)" in browser-local time. Older
plans are not listed; their history is in [System
logs](#system-logs) and Background work. The plan table is a shared [Admin
table](../ui-conventions/spec.md#admin-tables), grouped by Family and then
Member (in [household order](../ui-conventions/spec.md#order-of-a-familys-members)),
with sorting and paging in place, and the Census changes columns
that apply, in the same order: Family, Family DUID, Who, Member DUID, What
changed, **ParishSoft at the check**, **Will write**, and **Outcome**:

- **Will be written**: ParishSoft still held the value the change was
  compared with (the Family's baseline, or the accepted base after an
  Accept over a Conflict), so ParishSoft at the check shows that value and
  Will write shows the reviewer's value, else the Family's answer.
- **ParishSoft already holds it** (worded "Already in ParishSoft" until
  [#2102](https://github.com/epiphany40223/parishkit/issues/2102), a
  retired [review pipeline term](../review-pipeline/spec.md#pipeline-vocabulary)):
  ParishSoft already holds the value to write,
  so ParishSoft at the check and Will write both show that value (the
  reviewer's value, else the Family's answer). Nothing is written, and the
  change is marked *Updated in ParishSoft* (`published`) at the check
  (Production mode only); the run's final refresh, or the next one,
  confirms it ([#1890](https://github.com/epiphany40223/parishkit/issues/1890); before, it was marked `resolved_upstream`,
  *Confirmed* at once). Back to review on
  Census changes undoes the mark, with a required note, and returns the
  change to Ready to update
  ([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage)).
  Nothing in ParishSoft changes, so the next run finds that ParishSoft
  already holds it again.
- **Conflict**: ParishSoft changed since the Family answered. Nothing for
  this Member is written until the change is decided again on Census
  changes (Accept against ParishSoft's value once the next refresh shows
  it, or Ignore).
- **Cannot check**: ParishSoft could not be read for this Member. Nothing
  for this Member is written; check again later.
- **Held back**: a change that would be written, on a Member that has a
  Conflict or Cannot check, says so, since a Member gets all of its changes
  or none of them.

The plan holds no values (only ids, versions, outcomes and payload hashes;
see the data workflow), so the page reads the values from the changes
themselves. For a Conflict or Cannot check row it therefore shows no
ParishSoft value: "Changed since the Family answered" or "Could not be
read"; the new value appears on Census changes after the next refresh.
Values are shown in full, as on Census changes, and each view is audited
with its count. Changes the plan leaves at ParishSoft's value (not
accepted, or By hand) are not rows; a line under the table counts them ("4
other changes for these Members are not accepted and stay as they are in
ParishSoft"). The page has no download: Census changes' files carry every
value.

Above the table a summary line counts the plan: "12 changes for 5 Members
will be written. 2 Members are held back. 3 changes were already in
ParishSoft." These are the counts the confirmation binds.

#### Confirming and running

**Update 12 changes** (the count is the plan's), below the summary line,
opens the shared [review dialog](../ui-conventions/spec.md#review-dialog) as
a confirmation, since the table already shows every value. Its title asks
"Write 12 changes for 5 Members to ParishSoft?", and its sentence says:
"Each Member's contact record in ParishSoft is read again, and only these
changes are written; nothing else changes. 2 Members are held back." The
caution "This cannot be undone from here." follows in the family's
irreversible caution
([UI-R-024](../../ui-conventions/spec.md#buttons-and-status)), and the
dialog's description includes both. It offers **Apply** and **Cancel**.
Apply posts the plan and the counts shown, and the server confirms the plan
and queues its run in one transaction (`confirm_and_publish`), re-checking
every rule the data workflow lists: Production mode, the switch on, the
plan less than an hour old, every planned change at the version the plan
recorded, the counts equal to the plan's, and no change being written by
another unfinished plan. A repeated Apply returns the same run.

The button is unavailable, with its reason in its reserved line, when the
plan writes nothing, in Testing mode, while a run is queued or running,
while a Check ParishSoft is queued or running (its plan will be the
newest), while other campaign work holds the campaign, once the plan is
confirmed (its run's status shows instead), and once the plan is an hour old ("This
check is more than an hour old. Check ParishSoft again."); the page script
re-checks the age on `pageshow`. A newer plan made in another tab or by
another Administrator makes Apply refuse the older one
(`publication_plan_superseded`), so the Administrator always confirms the
newest check they have seen. No SQL guard or service checks this: the
page's view checks it in Python, through one shared helper
([#1755](https://github.com/epiphany40223/parishkit/issues/1755)), before
calling `confirm_and_publish`, so the command line, which runs that view,
refuses an older plan the same way (a confirmation repeated with a key that
already confirmed the plan returns that confirmation).

Once the run is queued the dialog closes and the page redraws in place: the
plan's region shows the run's live status below the summary line
("Updating ParishSoft: 3 of 5 Members done"), polled through the task's
passive read, with a link to its Background task page. Census changes shows
a change as *Updating* only while the worker is writing its Member: the
worker queues a Member's changes when it reaches that Member under the
source lease, so changes of Members not yet reached still show *Ready to
update*. Leaving the page does not stop the run. When the run ends the page
redraws in place, and the Outcome column gives each written change's
result. A run that completes leaves no Member unfinished: the worker closes
every Member it did not update as `invalidated`, and the page derives the
two "not written" outcomes from the Member's recorded attempts:

- **Updated in ParishSoft**: written, and read back from ParishSoft as
  planned (`published`). Once a refresh shows the value, the change is
  *Confirmed* on Census changes, and this Outcome says Confirmed too.
- **Not written: changed since the check**: `invalidated` with no failed
  attempt. ParishSoft or the change moved after the check (or the Member
  left the Family), so nothing was written; the change is *Ready to update*
  again (`pending`), or back in review if its decision changed, and the next
  check plans it afresh.
- **Failed**: `invalidated` after at least one `failed` attempt. The write
  did not complete, with the last attempt's plain reason ("ParishSoft did
  not answer", "ParishSoft refused the change", "The details read back
  differently"); the change is *Ready to update* again (`failed`, shown with
  its failure). Run again cannot retry it, because the plan has finished
  with that Member: a new **Check ParishSoft** plans it again.
- **Not finished**: a run that ended without completing has not finished
  this Member yet; Run again offers it.

**Run again** appears in the Update button's place only when the run's task
failed (refused partway, or stopped after its recovery limit once crashed
runs were retried) and the plan still has a Member with no final outcome;
it is unavailable, with its reason, in Testing mode and while other
campaign work holds the campaign. It retries that plan's own run
(`rerun_publication`, which retries only a failed task), which reads
each Member again before writing and never repeats a write that landed. It
asks first in the shared review dialog as a confirmation ("Try the 2
Members this run did not finish?"), without a new sign-in, since the plan
was confirmed already and the data workflow bounds its execution window.
Once that window (a day) has passed, a run writes nothing more and only
reads back and closes the Members it did not finish, and the dialog says
so instead.
After a run that completed, the page offers Check ParishSoft instead. The
plan's region never offers Update and Run again together.

When a run that wrote at least one Member ends, completed or refused
partway, the worker requests one full
ParishSoft refresh, so ParishSoft now on Census changes catches up, and that
refresh's [checks](../review-pipeline/spec.md#refresh-checks) move each
written change from *Updated in ParishSoft* to *Confirmed*. While that
refresh is unfinished the page says "ParishSoft is being refreshed so
Census changes shows the new values", with a link to Refresh from
ParishSoft. The written changes are already final; the refresh only updates
the copy of ParishSoft's data and confirms them. It is recorded as a manual
refresh attributed to the Administrator who confirmed the plan, carrying
the run's correlation id, and the worker records
`census_publication_refresh_requested` with it, whose System logs
description says the refresh followed an update, so nobody mistakes it for
a click on Refresh now. If the request fails (no promoted data, other
campaign work holding refreshes, the configured organization missing), the
run's outcome stands, a WARNING is logged, and the next scheduled refresh
catches up. A refresh is asked for only while one is owed (a Member was
updated after the plan's last final refresh), so a run that crashed after
its writes but before asking is retried by recovery for it, writing
nothing again, and a run that updated nobody new asks for nothing.

#### Update refusals and errors

Every refusal is plain language with a stable reason code, shown where its
control is: Check ParishSoft's in its reserved status line, Apply's and Run
again's inside the dialog, below its buttons
([review dialog](../ui-conventions/spec.md#review-dialog)). Each is logged
by the shared hook ([Admin input
refusals](../operations/spec.md#admin-input-refusals)), never with a value.

| Code | When | The page says |
| --- | --- | --- |
| `publication_off` | The switch is off | Updating ParishSoft is switched off. |
| `publication_testing` | Testing mode, at Apply or Run again | Testing mode: nothing is written to ParishSoft. |
| `publication_nothing_approved` | No change the check would plan is Ready to update | No changes are Ready to update. |
| `publication_running` | A run is queued or running | An update is running. Wait for it to finish. |
| `publication_nothing_to_write` | Update on a plan that writes nothing | This check found nothing to write. Check ParishSoft again. |
| `publication_campaign_held` | Other campaign work holds the campaign | Updating waits until (the work) finishes. |
| `publication_plan_expired` | The plan is an hour old | This check is more than an hour old. Check ParishSoft again. |
| `publication_plan_changed` | A planned change or the counts changed since the check | Something changed since the check. Check ParishSoft again. |
| `publication_plan_superseded` | A newer plan exists | A newer check exists. Review it first. |
| `publication_overlap` | A change is still being written by another plan | Some of these changes are still being written. Wait for that update to finish. |
| `publication_finished` | Run again with nothing unfinished | Every Member in this check is finished. |
| `publication_stopped` | Check ParishSoft while an update stopped before finishing | An update stopped before it finished. Run again, under the newest check, must finish it first. |
| `publication_checking` | Update while a Check ParishSoft is queued or running | ParishSoft is being checked again. Wait for that check to finish. |

A database error at Apply that is not one of the confirmation guard's
refusals (a lost connection, a timeout) is not shown as "Something
changed": it is answered as the outage it is, and logged. The guard's own
refusal of a held campaign or an hour-old plan is told apart from a change
by checking the plan again, and a service refusing what the page's checks
passed a moment before (another Administrator's Run again) is answered
with the reason the page would now draw.

A check or run that fails in the background is not a refusal: the page shows
the task's failure in its status region, as a refresh's does, and the
background rules decide whether it retries. A check whose contact read is
still unconfirmed is one: its preflight task fails permanently with
`census_publication_read_unconfirmed`, and the status region says
"ParishSoft's contact details cannot be checked yet, so nothing was
planned." A ParishSoft organization that is not the configured one stops
the check with a CRITICAL, as for a refresh.

#### Update audit and logs

The page adds no new state and only one audit action: viewing the page
records `census_publication_viewed` with the number of rows shown, as
viewing Census changes does. Everything else is recorded by the services the
page calls, each event naming ids, versions and counts, never names or
values: `census_publication_preflight_requested` (who asked and when),
`census_publication_planned` (the plan's counts),
`census_publication_confirmed` (the Administrator and the counts confirmed),
`census_publication_recorded` (each Member's attempt and outcome, whose plan
rows name the fields written), `census_publication_rerun_requested`,
`census_publication_refresh_requested` (the final refresh, above), and the
refusals `census_publication_switched_off`,
`census_publication_read_unconfirmed` and `census_publication_refused`. A
change the publication check finds ParishSoft already holding, and so marks
Updated in ParishSoft with nothing written, is recorded by the plan's field
rows and its version, not by an event of its own. Their System logs
descriptions use the pipeline's words (updating ParishSoft, never
publishing). The [activity groups](../admin-portal/spec.md#activity-groups)
of System logs put these types in **ParishSoft refreshes and updates**; the
page view stays ungrouped with the other page views.

The structured log has the background tasks' usual lines (start, progress,
outcome) with ids, counts and sanitized failure words only. Every timeout
kill logs what was stopped, its limit and the time elapsed, and an
ambiguous write after a crash is CRITICAL
([critical errors](../background-processing/spec.md#critical-errors-and-notification)).

On the command line the same steps are the page's forms, through the
[generic interface](../admin-automation/spec.md#generic-interface)
([#1755](https://github.com/epiphany40223/parishkit/issues/1755)).

#### Update page delivery

Built in slices, each its own pull request; the
[ADM-09 work package](../../../plans/stewardship/admin-portal.md#adm-09-census-review-and-parishsoft-publication-ui)
lists them. Only the first needed schema: forward migration 0112 lets a
Production-mode check mark already-matching changes (*Updated in
ParishSoft* now, *Already in ParishSoft* then), as the [data workflow](../data/spec.md#review-and-publication)
says, following the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy).
The page's read and check came next, then its confirmation and run, the
final refresh and the activity group, with the rename
([#1688](https://github.com/epiphany40223/parishkit/issues/1688)); none of
them changed the schema. The command line came last
([#1755](https://github.com/epiphany40223/parishkit/issues/1755)), with no
schema change either. Every slice
ships with the update switched off.

## Financial stewardship detail

**Access:** Admin and Staff only. The Family table and its export are for
Administrators and Staff with the [Family pledges designation](../spec.md#family-pledges-designation)
([#3018](https://github.com/epiphany40223/parishkit/issues/3018)). A Staff
member without it sees the page's heading, Families counted choice and
summary of the whole population (its tiles and charts), and, in place of the
Filters panel, the Matching Families line, the table and the export row, one
information notice: "Individual Family pledges are shown only to people
designated to see them. Ask an Administrator." It is a notice, not a
refusal, since nothing is wrong. The page then takes no filter and no page:
a request that carries one gets the designation's role refusal, since the
summary of a narrowed set (one Family's name, say) would be that Family's
pledge.

This required report closes the operational path for report/export-only
pledges. One row per currently effective Family response among the
[answers that count now](#answers-that-count-now): the live ones, or, while
the site is in Testing mode, each Family's latest answer in the current
rehearsal, the summary, charts, filters and table alike, under the shared
Testing answers notice, and in its export
([Testing answers in an export](#testing-answers-in-an-export),
[#3151](https://github.com/epiphany40223/parishkit/issues/3151)). A
Testing pledge's Edit in force counts at the Reviewer's value, as a live
one's does. The ParishSoft comparison is the same ParishSoft data in both. One
selection, `stewardship_financial_report_v2` (frozen migration 0234), takes
the answers to read, live or Testing, and serves this page,
[Pledges](#pledges) and the Family hub's Financial tab. Every export
format (CSV, XLSX, PDF) has, in the Admin table
[column order](../admin-portal/spec.md#table-column-order), the
Family name first (surname, then heads, as on the
[Campaign Family directory](#campaign-family-directory);
search matches that name and the Family surname, which that name leaves out
when no head shares it (#2320), and the Family sort orders by surname, then
that name), Family DUID in its own sortable column
([#960](https://github.com/epiphany40223/parishkit/issues/960)), Annual
pledge, Frequency, Approximate installment, Share methods (selected
share-option labels with any Other text; the page uses each option's
[short label](../admin-portal/spec.md#campaign-configuration) where one is
set, the exports always the full label), the ParishSoft comparison pledge
and contribution aggregates, Submitted (the time the Family last
updated its response, per
[responses and submissions](../ui-conventions/spec.md#responses-and-submissions)), First response (when it first responded),
Entered by Staff (described below) and, as the last column, Edited on
Pledges (the [values in force](#values-in-force-on-financial-stewardship), since
[#2196](https://github.com/epiphany40223/parishkit/issues/2196)), in
exactly this order (the Administrator's decisions B1 and E1, #932), and no
format carries internal references (Family version or response reference).

The page shows the same pledges in fewer, narrower columns, so rows stay
short at laptop width
([#1544](https://github.com/epiphany40223/parishkit/issues/1544), following
the [table fit](../ui-conventions/spec.md#table-fit-and-row-height) rules,
with the Administrator's three width decisions of 2026-10-17):
Family, Family DUID (still its own sortable column, as the
[column order](../ui-conventions/spec.md#table-column-order) requires),
Annual pledge, Installment (a compact "$103/mo", with /wk, /qtr or /yr
for the other frequencies and the unit spoken in full to a screen reader;
the frequency alone, or why there is none, when there is no installment),
Share methods, ParishSoft, and Submitted. Money on the page is in
whole dollars, rounded half away from zero; a screen reader hears the exact
amount, and the exports and the summary keep the cents. Share methods shows
every chosen method as its own chip, in order, each named by its short label
(or its full label when it has none; a short label's full label is its
tooltip and accessible name, [short labels in tables](../ui-conventions/spec.md#short-labels-in-tables),
[#1569](https://github.com/epiphany40223/parishkit/issues/1569)); a method
with Other text has an "i" toggletip beside its chip with the full label and
that text ("Other: stock gift"). The chips may wrap onto a second line inside
the cell, which makes that row taller; most Families choose one method. The
ParishSoft column stacks the comparison pledge total ("Pledged")
with the contribution total ("Contributed") under it in one cell, each named
for a screen reader; its heading carries the comparison years and names
Pledged and Contributed in that order, each with its period toggletip.
Neither ParishSoft total is sortable: like frequency and share methods, the
projection cannot order them without a schema change. Submitted is the
compact date alone, in the browser's time zone, with a "Staff" chip when
Staff entered the current response. The page has no First response column
(its date filter stays) and no Entered by Staff column; the exports keep
both. No other cell wraps (the ParishSoft cell has one line per total): a table
still wider than the space beside the Admin menu scrolls in its own box,
and money and DUIDs are right-aligned. The page marks a Family the data no longer has, or marks
inactive, with the shared
[ParishSoft status](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
badge in or beside its Family cell, and the exports split it into a
ParishSoft status column right after Family, blank for a current Family
(#1216). The page's ParishSoft heading carries the
comparison period's years, as the Family form words them ("ParishSoft
(2026)", or "(2026–2027)" for a period spanning two years), and its Pledged
and Contributed lines each have a toggletip naming the period's dates. The
comparison period is the
campaign's configured comparison financial period, usually the giving year
before the upcoming stewardship year that Families pledge for; the pledge
total counts ParishSoft pledges dated in it, and the contribution total gifts
dated in it up to the latest giving data read. The page names the period,
then "Giving data read through *date*.", as the Family hub does, since that
date may lie after the period's end
([#4161](https://github.com/epiphany40223/parishkit/issues/4161)). Every
export format (CSV, XLSX, PDF) heads those two aggregates "ParishSoft
pledged" and "ParishSoft contributed" with the same years ("ParishSoft
pledged (2026)"), and says "ParishSoft" rather than "Source" in the export
metadata that describes them, so a downloaded file names its figures as the
page does. The exports also name each Family as the page does, from the
snapshot their capture was read from, choosing the name form once per file
as the [Additional information](#additional-information) exports do.
Entered by Staff says Yes when Staff entered the Family's current response
through [Open form](#open-form) (#529), and No when the Family
submitted it, so an earlier response Staff entered and the Family later
replaced shows No; it names no Staff member, and the page's help says so.
On the page the same marker is the Submitted cell's Staff chip.
A file captured before frozen migration 0066 added the marker to
the projection leaves the column blank, never No (#794).

The page's figures count the Families that the shared **Families counted**
choice names, at the top of the page under its heading, with the Response
dashboard's labels, default and `scope` parameter
([population of report figures](../ui-conventions/spec.md#population-of-report-figures),
[#2324](https://github.com/epiphany40223/parishkit/issues/2324)). The
summary, the table, Matching Families and every export follow it. The
selection's own Family status filter (`active`) carries it: the historical
population is every responding Family (`active` "any"), and the current one
the Families that are still campaign Families (`active` "active"), by the
same test as the Family's
[badge](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
and the Response dashboard's campaign Families: whether the Family still
matches the campaign's [Families rule](../data/spec.md#campaign-families)
(its `portal_eligible`). For a campaign on the legacy rule that is
ParishSoft's active flag and registration at the parish, so a Family that
moved its registration to another parish is no longer in this campaign
even while ParishSoft lists it as active; schema migration 0197 made the
selection read that, where it had read the active flag alone
([#2335](https://github.com/epiphany40223/parishkit/issues/2335)). Its
badge and the No longer in this campaign refinement below read the same
test, as do [Pledges](#pledges) and the Family hub's Financial tab, which
read this selection. Each export names its population in its
[header block](#file-design) and in a Families counted metadata row, both
read from the filters it captured, so a file captured before #2324 names its
population too.

Filters include Family status, a refinement of Including Families that left
only, so it is shown only while that population is chosen
([conditional fields](../ui-conventions/spec.md#conditional-fields)): Every
Family counted (the default), No longer in this campaign, or Status
unavailable (a Family the current ParishSoft data no longer has), so Staff
can still list the Families that left. Its former Any status and In this
campaign choices are the two populations now. The other filters are
first/latest submission dates, pledge range,
zero/nonzero/cannot contribute, frequency, and share method (its choices,
like the "Share methods chosen" bars below, name each method by its short
label where one is set, else its full label). The first and
latest response dates (From, Through) are whole days in the viewer's browser
time zone: the form sends the browser's zone with the dates, and a date
without a known zone is refused, never read in another zone
(schema migration 0110). Filters without a zone, from a release before 0110
or a retained export capture, keep their campaign-zone days. The summary of
the matching pledges comes first, as visuals
([#720](https://github.com/epiphany40223/parishkit/issues/720)): tiles for
Families responded (Campaign comparison's words, #2324), which a filter
other than the population names Matching Families (the table line's words,
short enough for one line at 320 pixels so the tiles never move), so that
label never shows another page's figure with a smaller value
([same label, same value](../ui-conventions/spec.md#population-of-report-figures)),
the annual total and the number of Families that cannot
contribute financially (such a Family's frequency reads "Cannot contribute"),
then two [chart engine](#chart-engine) bar charts, "Pledges by frequency"
(each frequency and No frequency; a Family that cannot contribute is only in
its own tile, as the help says) and "Share methods chosen" (each offered
method in its configured order, even one nobody chose, retired methods
together as Unavailable share method, then No share method chosen), so a
filter changes an offered method's bar length, never whether it shows. Each
bar is labelled after its end with its count and its share of the matching
Families, "4 (50%)", and its tooltip and accessible name carry the same
figures, so the charts have no exact-values table
([chart engine](#chart-engine),
[#1266](https://github.com/epiphany40223/parishkit/issues/1266)); a Family can
choose more than one share method, so those shares can add up past 100%. The
summary follows the applied filters in place, and its charts keep their space
until they are drawn again. Exports are CSV, XLSX, and PDF, queued as an
[Campaign Family directory](#campaign-family-directory) export is. No
Ministry leader receives aggregate or Family financial detail.

The page checks its date and pledge filters before Apply (a date, each
range's order, an amount's form). A request that reaches the server with one
broken is refused at that field
([field errors](../ui-conventions/spec.md#field-errors-and-live-checks),
[#1332](https://github.com/epiphany40223/parishkit/issues/1332)): a range out
of order at its Through date or At most, with both ends marked. Its access
audit ends denied.

A reload keeps the view's closed choices
([reload on a POST report](../ui-conventions/spec.md#pages-that-update-themselves),
[#1586](https://github.com/epiphany40223/parishkit/issues/1586)): after each
in-place answer it accepts, the address bar shows the page with Families
counted (`scope`), Family status, Pledge amount, Frequency, Share method (a share option's identity, or none),
the sort and the rows per page, each only when it differs from the default,
and the page's GET draws that view. The search, the response dates and the
pledge range stay in the POST body, so a reload clears them and shows the
first page. A GET with any other parameter, a repeated one or a value
the filter's form does not take is refused (400), as a POST's would be: a
Share method is checked for an option identity's form, so one no longer
offered matches no Family. A POST with a query string is refused too. So
is an old link's Family status (`active=active`, `active=any` or a
refinement without `scope=historical`): its view's population is not the
shared default's, so it is never read as either population
([no legacy URLs](../ui-conventions/spec.md#addresses-and-legacy-urls)),
and neither is the current population with a refinement, which the page
never sends. The Family hub's Financial tab and [Pledges](#pledges), which
read the same selection, are lookups and worklists rather than population
reports, so they read every responding Family, as before.

This report stays the financial stream's statistics page. Reviewing each
pledge and entering it in ParishSoft is on [Pledges](#pledges).

### Values in force on Financial stewardship

Every row, filter, sort, summary tile and chart of this report, and every
one of its CSV, XLSX and PDF files, uses each Family's pledge values in
force ([#2196](https://github.com/epiphany40223/parishkit/issues/2196), the
Administrator's decision of 2026-10-25): the annual pledge, frequency and
share methods of a reviewer's Edit on [Pledges](#pledges) (an Administrator
or Staff member's Accepted (edited) decision) while that Edit is in force,
else the Family's own answer. Before #2196 the report always showed the
Family's own answer. Only an Edit in force counts, as on Pledges
([Financial stream](../review-pipeline/spec.md#financial-stream)): an Edit
undone by Back to review, or set aside by a newer, different pledge answer
from the Family, no longer does; an Edit carried through Entered by hand,
Confirmed or Entered incorrectly still does. Accept and Ignore change
nothing here. An edited pledge reads as the
[reviewed Family form](../review-pipeline/spec.md#what-the-reviewed-form-shows)
shows it: the reviewer's frequency, the reviewer's share methods when the
Edit changed them and the Family's own otherwise; an edited zero pledge has
no frequency and no share methods and keeps the Family's Cannot contribute
answer. A reviewer's share method is worded by the campaign's current
settings, which the editor offered it from. The selection (frozen migration
0182) finds the Edit in force with the same SQL that places Pledges' stages,
so the two pages never disagree; the Family's response dates, Entered by
Staff and the ParishSoft totals do not change with an Edit.

The page marks an edited pledge the way Submitted marks a Staff
entry ([table fit](../ui-conventions/spec.md#table-fit-and-row-height)): an
"Edited" chip at the end of the Installment cell, a text cell, so the
right-aligned amounts stay in line. A screen reader hears it as "Edited on
Pledges", and an "i" toggletip beside it gives the Family's own answer as
Pledges' Family's answer column words it ("The Family's answer: $1,000.00,
Monthly; Online."). That answer is the Family's current response, as on
Pledges, so after a reviewed Family form sent the edited pledge back as
shown it is that pledge. The exports split the marker into their last
column, Edited on Pledges, Yes or No; a file captured before 0182 leaves it
blank, never No. The Family's answer and the Reviewer's value side by side,
column by column, are on Pledges and its downloads, so this report adds no
columns for them.

Readers of the same selection that show the Family's answer put it back in
place of the values in force, with the Reviewer's value beside it as
before: [Pledges](#pledges) and its downloads, the
Cannot contribute rows of [Limitations](#limitations) (an answer the
Family gave, so an Edit above zero leaves it listed there), and the
[Family hub's Financial tab](../admin-portal/spec.md#family-and-member-tabs),
which reads it narrowed to the Family but with no value filter.

The other pledge totals use the values in force too, so they agree with
this report ([#2202](https://github.com/epiphany40223/parishkit/issues/2202),
the Administrator's decision of 2026-10-25): the
[Response dashboard](#response-dashboard) and its participation figures, the
[campaign comparisons](../campaign-history/spec.md#comparison-report) and
the [campaign archive export](../campaign-history/spec.md#archive-export).
Archives already imported, and exports and captures already made, keep what
they recorded, so no past campaign changes afterwards.

The [campaign statistics](#campaign-statistics) (the dashboard's Current
annual pledges tile and the Summary of its export) count each Family's latest response with the annual pledge
in force: the Edit's amount while an Edit is in force on that response,
found with the same selection as above, else the Family's own answer.
Frozen migration 0184 reads it for them through a narrow definer that
returns only each Edit's response and amount, so the general worker, which
also counts these statistics, still reads no answers or pledge reviews.
The day-by-day figures (the dashboard's Effective annual pledges line and
daily table, the comparisons' day figures and the archive export, which is
checked against them) read the values in force through the participation
facts, from the response each Edit reviewed onward
([pledge values in the participation facts](#pledge-values-in-the-participation-facts)).

In Testing mode the same figures count the current rehearsal's Edits in
force, as Financial stewardship does, so the two show the same totals for a
rehearsal ([#3173](https://github.com/epiphany40223/parishkit/issues/3173)):
the dashboard's statistics and daily chart, its export, and a Testing
[report email's figures](../report-emails/spec.md#testing-figures). A
rehearsal's figures are calculated when they are read, never stored, so
frozen migration 0239 adds an answers-scoped twin (a mode and a rehearsal)
of each narrow definer above: `stewardship_pledge_edits_in_force_v2` for the
statistics and `stewardship_fact_pledge_edits_v2` for the day-by-day
figures, which finds each Edit's response among that rehearsal's decisions
only. Each keeps its original's login check, except that the day-by-day
twin also admits the web login, which draws the Testing chart and a
report email's Preview. Production calls the originals, unchanged, and
neither scope's Edits are counted in the other's figures.

### Pledges

**Access:** Administrators, and Staff with the [Family pledges designation](../spec.md#family-pledges-designation); no Ministry leader sees
it. For anyone else the menu entry and its count are left out, and a direct
address gets the designation's role refusal.

**Pledges** (`/admin/reports/financial/pledges/`,
[#1686](https://github.com/epiphany40223/parishkit/issues/1686)) is the
financial stream's [review worklist](../review-pipeline/spec.md#review-worklist)
and its [manual handling report](../review-pipeline/spec.md#manual-handling-reports)
in one page, a menu entry of its own in Review work after Ministry requests.
It was "Pledges to enter" until the Administrator renamed it (R39 finding 3,
2026-10-19); its address is unchanged. The stream's
stages, decisions and resubmission rule are the
[Financial stream](../review-pipeline/spec.md#financial-stream)'s; this
section is the page.

- **Heading.** The heading with its Help control, which opens the
  `pledges` help topic ([page help](../ui-conventions/spec.md#page-help);
  the page's About panel went in
  [#3196](https://github.com/epiphany40223/parishkit/issues/3196)), as on
  every page. [Financial stewardship](#financial-stewardship-detail) is in
  the menu, so the page does not repeat it in a link beside the heading, which #1950
  added ([navigation rule 11](../ui-conventions/spec.md#navigation-rules),
  [#2143](https://github.com/epiphany40223/parishkit/issues/2143)).
- **Address.** The page's address carries its Stage alone (To review is
  the plain address; [#1820](https://github.com/epiphany40223/parishkit/issues/1820)),
  as [Additional information's](#additional-information) does, so a reload
  after an in-place Stage change draws the Stage on screen. The search stays
  private POST state.

- **Testing.** While the site is in Testing mode, the rows are the current
  rehearsal's pledges, reviewed as live ones are
  ([Testing answers on a worklist](../review-pipeline/spec.md#testing-answers-on-a-worklist)).
- **Rows.** One row per Family whose current live response answers the
  financial questions: the rows of
  [Financial stewardship detail](#financial-stewardship-detail) with no
  filter, each with the Family's own answer (that report shows the
  [values in force](#values-in-force-on-financial-stewardship) instead).
- **Filters**, always open: **Stage** first, To review by default, then
  Conflict, To enter by hand, Entered by hand, Entered incorrectly, Confirmed,
  Ignored, Not seen in ParishSoft (only while some pledge has the flag,
  counted beside the stage it is a flag of), "Confirmed, amount changed
  since" (a flag too, below) and Every stage, each with its
  count; then the Family name or Family DUID search of Financial stewardship
  detail. The refresh places Conflict, Confirmed and Entered incorrectly and
  sets the flag
  ([pledge confirmation](../review-pipeline/spec.md#financial-stream),
  [#1704](https://github.com/epiphany40223/parishkit/issues/1704),
  [#1747](https://github.com/epiphany40223/parishkit/issues/1747)).
- **Columns**, in the shared order: Family (the Family-name link), Family DUID,
  Family's answer (the annual pledge as "$2,400.00 a year", then its
  frequency with what each payment is, "Monthly ($200.00 each)", worded and
  rounded as the [hub's Financial tab](../admin-portal/spec.md#hub-financial-tab)
  words it, since an amount beside "Monthly" alone read as each month's
  ([#4460](https://github.com/epiphany40223/parishkit/issues/4460)); Annual
  and a zero pledge name no payment; or "Cannot
  contribute"; then the share methods chosen, each by its short label where
  one is set: [short labels in tables](../ui-conventions/spec.md#short-labels-in-tables),
  [#2198](https://github.com/epiphany40223/parishkit/issues/2198)), Reviewer's value (an Edit's
  annual pledge and frequency, worded alike, then, under them as the Family's answer has
  them, its share methods when the Edit changed them, named alike,
  [#2177](https://github.com/epiphany40223/parishkit/issues/2177)), Stage,
  Submitted (the Family's latest
  response), Last decision and Actions. There is no Baseline column: A is
  ParishSoft's amount when the Family answered, $0.00 when unrecorded
  (#1704, #1753). **ParishSoft now**, after
  Reviewer's value, is ParishSoft's upcoming-year amount the latest refresh
  found, shown on a Conflict, Entered incorrectly or Not seen in ParishSoft
  row, as on every worklist; a page with no such row has no such column.
  Where nothing counts it says "Nothing on the campaign's funds and dates", as
  the files do, and never $0.00
  ([#4459](https://github.com/epiphany40223/parishkit/issues/4459)): a pledge
  typed on another fund or with another year's dates is in ParishSoft all the
  same, and must be corrected, not typed again.
  It is also shown on a Confirmed row while ParishSoft holds another amount
  than the one it was Confirmed at
  ([a Confirmed pledge that changed](../review-pipeline/spec.md#financial-stream),
  [#4459](https://github.com/epiphany40223/parishkit/issues/4459)). Such a
  row says under its stage "The amount in ParishSoft changed after this was
  Confirmed. If nobody meant to change it, correct it there.", with no
  warning look, because the office may have changed it on purpose. Its Stage
  choice is offered while some row has it, and at zero while it is the one
  chosen, since [Finish the campaign](../admin-portal/spec.md#finish-the-campaign)
  links it. When ParishSoft's amounts can't be read, the list is drawn
  without them.
  The Actions cell holds its four
  [decision toggles](../ui-conventions/spec.md#decision-toggles) two to a
  line: on one line they took the room the Family's answer needs, which
  then wrapped onto one more line and pushed the first row below a laptop's
  first screen (#2131).
- **Row and bulk actions** are the role table's for the stream: a To review or
  Conflict row offers Accept, Edit and Ignore (a Conflict's earlier decision
  reads "Earlier: Accepted, not in force." under its stage, and the decision
  taken on it records ParishSoft's amount as the pledge's new baseline; a
  decision posted from a page drawn before any later refresh check of that
  pledge, such as a Conflict found or ParishSoft's amount moving under one,
  is refused as someone else's change and the page is redrawn); an Ignored
  row Back to review, with an optional note
  ([#1889](https://github.com/epiphany40223/parishkit/issues/1889)); a To
  enter by hand row Entered by hand and Back to review; an Entered
  by hand, Entered incorrectly or Confirmed row Back to review, with a
  required note, which returns it to the stage before its mark, To enter by
  hand
  ([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage));
  Entered by hand again is not offered on Entered incorrectly
  ([#1737](https://github.com/epiphany40223/parishkit/issues/1737) built it
  for census only): once ParishSoft is corrected, the next refresh confirms
  the pledge. Entered by hand is never offered on a To review or Conflict
  row. A To review or To enter by hand row whose amount ParishSoft already
  holds keeps its stage and says "ParishSoft already holds this amount.
  Check the frequency." under it, since only the amount is compared; the
  second sentence only when the pledge to enter has a frequency
  ([#4030](https://github.com/epiphany40223/parishkit/issues/4030)). It
  says "Nothing to enter: ParishSoft has nothing on the campaign's funds and
  dates." instead when both the
  amount to enter and ParishSoft are $0.00 (such as a Family that cannot
  contribute); the words
  stay through Accept or an Edit to the same amount, from the pledge's
  latest check, until the next refresh checks the decided pledge; it is
  Accepted, then Entered by hand, then Confirmed by the next refresh
  ([#1890](https://github.com/epiphany40223/parishkit/issues/1890); before,
  a To review one was Confirmed with no decision, saying "Already in
  ParishSoft."; a pledge's stage is derived from its checks, so such a
  pledge from before reads To review now, with these words). An
  Ignored row whose amount ParishSoft holds says "ParishSoft now holds the
  Family's amount." under its stage (#4030). A row whose Family is
  [no longer in ParishSoft](../review-pipeline/spec.md#baseline-refresh-re-evaluation)
  (rule 4) has none of these words and no ParishSoft now
  ([#4429](https://github.com/epiphany40223/parishkit/issues/4429)). The bulk bar offers Accept, Ignore, Back
  to review and Entered by hand, so the Administrator's flow ("a handful of
  manual edits ... and then bulk approve all the financial pledges") is a few
  Edits, then select all and Accept, then Stage To enter by hand, export, type
  the pledges into ParishSoft, select all and Entered by hand.
- **Edit** opens the row's own dialog with the annual pledge (the Family form's
  format and limit: dollars and cents, under $1,000,000,000), the frequency
  (Weekly, Monthly, Quarterly, Annual, or No frequency for a zero pledge; a
  pledge above zero needs one) and the share methods, filled from the value
  carried forward (the reviewer's, else the Family's), and the optional note.
  The share methods are the campaign's current choices as the Family form
  offers them, each a checkbox by its full label, with a details box for a
  method that takes text, shown while it is ticked; they are shown only
  while a frequency is chosen (a pledge above zero has one; for a zero pledge
  choose No frequency, and any share methods are dropped), and a pledge
  above zero needs at least one when any is offered, as on the Family form
  ([conditional fields](../ui-conventions/spec.md#conditional-fields)). A
  method in force that the campaign no longer offers is listed ticked, with
  "(no longer offered)", and can be unticked but not chosen again; kept
  ticked, it counts as the one share method chosen. Save
  records Accepted (edited), the Family's answer stays beside it, and the
  pledge to enter is the reviewer's value
  ([share methods on an Edit](../review-pipeline/spec.md#financial-stream),
  [#2177](https://github.com/epiphany40223/parishkit/issues/2177)). A value
  the server refuses is shown at its field
  ([field errors](../ui-conventions/spec.md#field-errors-and-live-checks)).
  Cannot contribute is not edited here: Staff change it through
  [Open form](#open-form), as before.
- **Download.** The shared export buttons below the table download the applied
  Stage and search as CSV, XLSX or PDF, in the table's
  [order](../ui-conventions/spec.md#default-row-order) and the browser's
  time zone, rendered on request as Roster changes to enter's are, with the page's columns and its
  combined cells split
  ([downloaded files](../ui-conventions/spec.md#downloaded-files)): Family,
  ParishSoft status, Family DUID, Annual pledge, Frequency, Share methods,
  Reviewer's annual pledge, Reviewer's frequency, Reviewer's share methods
  (blank unless the Edit changed them), Annual pledge to enter, Frequency to
  enter, Share methods to enter, ParishSoft annual pledge, Stage, Decision,
  Entered by, Entered at, Submitted, Last decision, Last decision at and
  Note (#2177 added the two share-method columns). Money keeps
  its cents. In the XLSX the four amounts are number cells, blank where there is no
  amount; a Family that cannot contribute has those words in Annual pledge, and
  ParishSoft annual pledge has the page's words where nothing counts (#4459). Its
  "Report information" sheet states what the PDF's page frame does,
  [which part of the list](#file-design) the file holds
  included, with the time zone of its times
  ([#4067](https://github.com/epiphany40223/parishkit/issues/4067)). The three
  "to enter" columns are filled only for To enter by hand, Entered by hand, Entered incorrectly and Confirmed rows; at the other stages
  nothing is to be entered. ParishSoft annual pledge is the latest refresh
  check's amount, or for a pledge Confirmed at the Family's submit the
  amount ParishSoft held then (#1753), or the amount there now for a
  Confirmed pledge that changed since, whose Stage then adds the page's words
  (#4459); blank before any and for a Family no
  longer in ParishSoft (#4429); a flagged row's
  Stage reads "Entered by
  hand, Not seen in ParishSoft", and one that the Family changed since adds the page's
  "The Family changed its pledge after the last decision."
  ([#4322](https://github.com/epiphany40223/parishkit/issues/4322)). When any earlier
  answer had been marked Entered by hand, even if that mark was undone, the page and
  the files say instead "The Family changed its pledge after it was marked Entered.
  If the old pledge is in ParishSoft, correct that one; don't add a second.", at To
  review, Conflict and To enter by hand, so until the pledge is marked again
  ([#4358](https://github.com/epiphany40223/parishkit/issues/4358)); on a PDF card,
  whose chip has no room for it, that stands at Decision. The PDF has a [record card](#file-design) for
  each pledge, titled by its Family with its Stage in the chip. The card opens
  with what Staff type, together: Annual pledge to enter and Frequency to enter,
  then Share methods to enter and ParishSoft annual pledge. A pledge with nothing
  to enter says so in the amount's place, with its Stage ("None yet: To review",
  "None yet: Conflict", "None: Ignored"), where the CSV and XLSX keep a blank
  cell. The page's words about an amount ParishSoft already holds, or that
  changed after the pledge was Confirmed (above), follow
  that amount in ParishSoft annual pledge, on the card alone. The Family's answer, the reviewer's and the decisions follow, each
  starting a line, under the heading "The Family's answer and its review", so
  the Family's amount is never read as the one to enter
  ([#4042](https://github.com/epiphany40223/parishkit/issues/4042)).
- **Audit.** Each decision is one immutable history row (frozen migration
  0127, provisional number) with a `pledge_review_updated` event that names
  only versions; viewing and downloading the page are audited as a count only
  (`pledges_to_enter_viewed`, `pledges_to_enter_exported`).

Pledges are never written to ParishSoft (pledges are read-only in its API), so
the stream has no Ready to update stage.

## Limitations

**Access:** Admin and Staff only; both may record its review decisions.

Every campaign offers it
([#3895](https://github.com/epiphany40223/parishkit/issues/3895)),
because every Family form asks whether the Family cannot attend Mass, whatever
else the campaign asks about, unless the parish
[switched that box off](../family-page-designer/spec.md#switches-for-the-three-boxes).
The page then stays too: answers from before the switch are still on it. Where the campaign doesn't ask about Ministries,
the page, its counts and its downloads leave the Members out: no Member's row or
column, no "Cannot participate in Ministries" under Show, and only the Families
table in each file. What this section says about Members is for a campaign that
asks about Ministries.

The page is at `/admin/reports/limitations/`. It was "Talents and
limitations" until the Family form stopped asking for talents
([#970](https://github.com/epiphany40223/parishkit/issues/970)); the old
address is gone, with no redirect.

The page is the cannot-participate stream's
[review worklist](../review-pipeline/spec.md#review-worklist)
([#1685](https://github.com/epiphany40223/parishkit/issues/1685)), at the
same address; its stages, words and per-role actions are the
[review pipeline](../review-pipeline/spec.md#cannot-participate-stream)'s.
One table lists a row for each Member who cannot participate in any Ministries and
a row for each Family that cannot attend Mass or prayer services (see
[Family portal](../parishioner-portal/spec.md#cannot-participate-in-ministries)),
from the Families' live responses (**Which answer counts**, below). Its columns
follow the
[column order](../admin-portal/spec.md#table-column-order): Family (the row
header, named as the
[Campaign Family directory](#campaign-family-directory)
names it, surname then heads, the name opening the Family's Timeline),
Family DUID, Member, Member DUID (blank for a Family's row and for a
proposed Member, who has no DUID yet), the Family's answer ("Cannot
participate in any Ministries" or "Cannot attend Mass or prayer
services"), Stage, Submitted (the response's time), Last decision and the
row's actions. There is no Baseline (ParishSoft holds none of these
answers) and no Reviewer's value (no Edit). While the site is in Testing
mode the table lists the current rehearsal's answers instead, reviewed as
live ones are
([Testing answers on a worklist](../review-pipeline/spec.md#testing-answers-on-a-worklist),
[#3151](https://github.com/epiphany40223/parishkit/issues/3151)), through
the same selection, `stewardship_limitations_report_v3` (frozen migration
0234), with its Cannot contribute rows from Pledges'
Testing rows.

A Family's **Cannot contribute financially** answer (the `cannot_give` flag
on its $0 pledge) is listed here too, as a Family row whose answer reads
"Cannot contribute financially" (R39 finding 11, the Administrator,
2026-10-19), so every limitation a Family gave is on one page. It is not a
Limitations item: it is decided once, on [Pledges](#pledges), so its Stage
is its Pledges stage, its Last decision is Pledges' last decision, it has
no box and no action icons, and its Actions cell is an "Open in Pledges"
link that opens Pledges at that stage, named for screen readers by its row
("Open in Pledges: the answer of" and the Family's name and DUID, which starts with
the visible text, so voice control finds it). It is listed for viewers who may
open Pledges (Administrators, and Staff with the [Family pledges designation](../spec.md#family-pledges-designation)) while the campaign has the
financial module, only while Show is everything (the Show choices name the
two Limitations answers only) and matching the search as Pledges' search
does. Its stage counts in the Stage choice whose value it shares (To
review, Ignored); a pledge at a stage Limitations does not name (To enter
by hand, Entered by hand, and any later Pledges stage such as Confirmed) is
listed, and counted, under Every stage only, so a Cannot contribute answer
that needs no work never shows in the default To review view. A Pledges read that cannot be shaped
leaves these rows out with a logged warning rather than failing the
page. The PDF's frame counts each kind on its own (Members, Families
that cannot attend Mass, Families that cannot contribute financially), and
the XLSX's Report information counts the Families table's rows as Family
rows, since one Family can be listed for both.
Talents that older responses recorded are never shown: no talent column,
count or filter appears on the page or in the downloads, and no Member is
listed only for such talents.

The filters are always open: **Stage** first (To review by default, each
choice with its count), then a name or Family DUID search and a Show choice
(`show`) of everything, cannot participate or cannot attend; any other value
is refused. No summary sits above the table: the counts are the Stage
choices'. The search and filters travel in POST bodies; the one address a
link may carry is a Stage alone (`?stage=<value>`, a
[My review work](../review-pipeline/spec.md#role-views) card's,
[#2101](https://github.com/epiphany40223/parishkit/issues/2101)), and any
other query string, or a Stage the filter does not offer, is refused with
the page's plain-language filter error (a 400). Staff and Administrators Accept (To handle: the office will act on
it), Ignore, mark Handled, and send a decision Back to review (with an
optional note, #1889), one row at a time or in bulk, all or
none, as the pipeline's
[role-specific actions](../review-pipeline/spec.md#role-specific-actions)
allow. Back to review of a Handled answer needs a note too and returns it
to To handle
([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage)).
There is no Add.

**Which answer counts.** A Member's answer is the one in the Family's latest
response, live or of the same Testing rehearsal, that answers for them
([#3497](https://github.com/epiphany40223/parishkit/issues/3497), frozen migration
0259). Two kinds of response give no answer, so an earlier "cannot participate"
stays listed and counted at its stage. The Family did not take it back and may never
submit again, so open work would be lost. Staff Ignore one that no longer matters.

- One that **leaves the Member out**: ParishSoft did not list them then, or the
  section was not shown.
- One with a **No that nobody gave**, stored for a Member whose Ministries the
  submitted page did not ask about (named under `not_asked` in the response's
  [card answers](../data/spec.md#last-submit-wins)).

These end the answer and take its row off, whatever its stage:

- **A No that the Family gave.**
- **The Family's report that the Member moved or died**, as it withdraws the Member's
  open [Ministry requests](../review-pipeline/spec.md#ministry-requests-at-a-submit)
  (rule 6). An accepted request stays there, for what it asks of ParishSoft; a
  limitation asks the office to act on somebody who has gone, so To handle goes too.
  What the response says decides, as for the requests: the row does not come back
  when Staff Ignore the report, but when the Family next submits and answers Yes for
  the Member, at the stage it had. The form
  [opens with the box checked](../review-pipeline/spec.md#what-the-reviewed-form-shows),
  so leaving it alone is that Yes. A Member whom ParishSoft stopped listing, without a
  word from the Family, stays.

**A New Member's** answer goes on counting once Staff have entered the person in
ParishSoft and the form no longer shows them. From then on a New Member and the
ParishSoft Member a refresh
[linked them to](../data/spec.md#proposed-changes) are one person, and the newer
answer for either counts; without a link, the New Member's stays until Staff decide it.
It ends when the Family takes the person off the form, or submits again after Staff
Ignored them. Staff's decision is not carried over: a Yes for the ParishSoft Member is
a new item.

The [Ministry leaders' contact rule](#ministry-change-summary) is stricter, as it
protects the person: there a Yes also outlasts a report and a New Member taken off.

The Family's own answer (cannot attend) is the current response's alone. Submitted is
the time of the response that gives the answer, and when the Family has sent another
since, the row says "From an earlier response." under its stage. A Member's name is the
one in that response, then ParishSoft's now, then ParishSoft's when the response was
made. One SQL function holds the rule (`stewardship_limitations_given_v1`); the list and
its files, the menu's count, My review work, Review one at a time, the Family's page and
the check of each decision all ask it.

No item is stored when a Family submits: each row is an answer in a live response,
so the Family's form and its submission do not change. Each decision is one immutable row
(`stewardship_limitation_review`, schema migration 0126) naming the Family,
the Member (or the Family itself, for cannot attend), the live response that
gives the answer, the decision, the note, who and when, paired with a
`limitation_reviewed` audit event that names only versions. A decision stays
in force until a later live response from the Family answers the other way,
so answering again unchanged keeps it; a response that answers the other way
removes the row from the page, and a later response that gives the answer
again starts a new To review row (the pipeline's
[resubmission rule](../review-pipeline/spec.md#resubmission-before-the-reviewed-form)).
A response that leaves the answer out changes no decision, and neither does a No
that nobody gave (**Which answer counts**, above;
[#3495](https://github.com/epiphany40223/parishkit/issues/3495), frozen migration
0258).
Every decision is checked against the row's version, the number of
decisions recorded for that answer, as the page showed it; a row someone
else changed first is left as it is and the notice says so. The report reads
through `stewardship_limitations_report_v3` (migration 0234), which returns
each row with its answer key, Family record and latest decision, and whether
that decision is still in force; it takes the `search` and `show` values and
the answers to read.

The export pane below the table downloads the filtered list immediately as
CSV (Members, then Families),
XLSX (one sheet each, then a "Report information" sheet stating what the
PDF's page frame states: parish, campaign, download time and zone, both
counts and the privacy line) or PDF (a card for each row under a heading, on
every page, that says what is listed, the Families starting on a new page, in the
shared page frame with both counts), with times in the browser's zone
([time zones](../ui-conventions/spec.md#downloaded-files)), applying the
Stage filter too. Each table lists its rows in the
[order](../ui-conventions/spec.md#default-row-order) of the page's one
table, so a Family's two answers stay together. Each table has the columns Member, Member DUID, Family,
ParishSoft status, Family DUID,
[Phones, Emails](#phones-and-emails-in-the-files-for-calling), Cannot participate
in Ministries, Submitted
([responses and submissions](../ui-conventions/spec.md#responses-and-submissions))
Stage, Last decision, Last decision at and Note for Members, and Family, ParishSoft
status, Family DUID, Phones, Emails, Limitation, Submitted, Stage, Last decision,
Last decision at and
Note for Families, whose rows include the
Cannot contribute financially answers the table lists, each with its
Pledges stage. Stage adds what the page says under it: "Accepted." and "From an
earlier response." Last decision (who
decided, by email address), its time and Note are those under the row's decision on the
page, blank where the page shows none, as when the answer changed since
([#4244](https://github.com/epiphany40223/parishkit/issues/4244),
[#4322](https://github.com/epiphany40223/parishkit/issues/4322)). Limitation names the Family's limitation in the page's
words, "Cannot attend Mass or prayer services" or "Cannot contribute
financially", so a reader of the Families sheet sees what each row is about
(R39 finding 11); the Members sheet says it with its Cannot participate in
Ministries column, which reads Yes on every row. The PDF's heading over the
Families names Cannot contribute financially only while such a row is listed
([#4077](https://github.com/epiphany40223/parishkit/issues/4077)).
ParishSoft status splits out the page's
[badge](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
for a Family the data no longer has, whose Family cell is then blank
(#1216); the report reads no activity, so it marks no inactive Family. Every format carries these columns and rows
([downloaded files](../ui-conventions/spec.md#downloaded-files)); the PDF
words the times in the parish's date format. It printed tables until
[#4386](https://github.com/epiphany40223/parishkit/issues/4386): with the phones and
emails, thirteen columns don't fit a letter page without breaking addresses. A download is rendered in memory on the web
connection under the interactive campaign read guard, not through the
dedicated download pool, whose login cannot read the response and source
data the report needs.

Viewing and downloading are audited with the row count, the Show choice
(`report_filter`, a closed word), whether the search box was used
(`search_used`) and the ParishSoft snapshot read (`snapshot_id`, recorded
only when a refresh did not promote a new one while the report ran)
([#556](https://github.com/epiphany40223/parishkit/issues/556)). The events
keep the names they had as Talents and limitations
(`talents_report_viewed` and `talents_report_exported`), and System logs
still word older events' `option` choice and `talent_option_id`. The search
text itself is never recorded, because it can name a Family. These answers
are never written to ParishSoft. The follow-up queue on Ministry requests
also notes when
a leave comes from a Member who cannot participate in any Ministries.

## Answers to your questions

**Access:** Admin and Staff only (`CAMPAIGN_REPORT`, and `REPORT_EXPORT` for a download,
as [Limitations](#limitations)). An answer may hold something private, so Ministry leaders
never see one ([privacy of the
answers](../family-page-designer/spec.md#privacy-of-the-answers)).

A campaign may ask [questions of the parish's
own](../family-page-designer/spec.md#own-questions)
([#1063](https://github.com/epiphany40223/parishkit/issues/1063)). This page, at
`/admin/reports/question-answers/` in Reports and queries, lists the answers. It is only
to read and to download: there are no stages, and nothing marks an answer as handled
(Administrator, December 25, 2026).

**What a row is.** One for each Family that submitted and each question the campaign has
now, from the Family's latest response among the
[answers that count now](#answers-that-count-now). So a second Submit replaces the first,
a reworded question shows its present words, and the answers to a deleted one are no
longer listed. The page and the Family's
[Additional tab](../admin-portal/spec.md#hub-additional-tab) use the same words:

- a tick box: **Ticked**, or **Not ticked**, which also stands for a response from before
  the question;
- Choose one: the choice's present words; **A choice since removed** for a choice that is
  gone, which only a Testing answer can hold, and which counts as no answer; or
  **No answer**;
- a short answer: the Family's words, with their line breaks, or **No answer**.

The words that aren't a Family's own are drawn muted. One statement reads the answers of
all Families, and one more their names, whatever their number; the page then filters,
sorts and [pages](../ui-conventions/spec.md#admin-tables) the rows as the other reports do.

**Table.** Family (the row header, named and linked as on the
[Campaign Family directory](#campaign-family-directory)), Family DUID, Question, Answer and
Submitted (the response's time). It opens by Family, then in the questions' order. Every
column sorts: Question by the parish's order, Answer with the empty ones last, Submitted
newest first. The fixed
[population line](../ui-conventions/spec.md#population-of-report-figures) stands above the
filters.

**Filters.** Question and Answer, both menus with counts. Beside each question is how many
Families answered (or ticked) it; a long question is cut there, and whole in the table.
Every question offers With an answer and Without an answer; a question offers Ticked and
Not ticked, or each of its choices and No answer (with A choice since removed while a
Family has one), or With an answer and No answer. The Answer menu changes as soon as
another question is chosen, starting at Every answer, and Apply filters lists the rows:
its select has `data-options-of` with the Question menu's id, and one `template`
(`data-options-for`, `data-when`) holds the choices for each question (`ui-v1.js`). Each
in-place answer replaces the templates, so the counts are always those of the rows listed.

An address and a form hold only IDs, such as `question=2&answer=2-4`, never the words of a
question or an answer. A filter in another form is the page's 400. One that the campaign
no longer has falls back to Every question or Every answer on the page; a download refuses
it with 409 and asks for a reload, since the file would hold other rows than the page.

**Without questions.** The [menu entry](../admin-portal/spec.md#menu-groups) is left out.
The page, opened by its address, says that the form has no questions of the parish's own,
and has no filters and no download.

**Downloads.** CSV, XLSX and PDF of every row the filters list, in the table's sort,
rendered on request (`/admin/reports/question-answers/exports/`) as for
Limitations. The columns are the table's, with the name's
[badge](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
in a **ParishSoft status** column after Family
([#4315](https://github.com/epiphany40223/parishkit/issues/4315)). A spreadsheet reads an
answer as text, never as a formula. The XLSX's Report information sheet and the PDF name
the filters in words. The XLSX always explains the codes that stand for characters a file
can't show; the PDF does so when it has one, such as for an emoji.

A list can be too long for a PDF ([Shared report behavior](#shared-report-behavior)).

**Audit.** Viewing (`question_answers_viewed`) and downloading
(`question_answers_exported`) are audited with the row count, the answers' mode and the
ParishSoft snapshot read (as for [Memberships to renew](#memberships-to-renew)). Which
question was chosen isn't recorded, and no log, notice or audit entry holds a question or
an answer.

## Memberships to renew

**Access:** Admin and Staff only (`CAMPAIGN_REPORT`, as
[Limitations](#limitations)), while the campaign asks about Ministries.
Ministry leaders may not open it: its rows span every campaign Ministry,
and it is read in Python, not through the database's Ministry scope that
[Ministry change summary](#ministry-change-summary) uses.

Some parishes end every Ministry membership with the year and renew only
the ones the Family kept
([#3361](https://github.com/epiphany40223/parishkit/issues/3361)). On the
Family form **Continue in this ministry** is the default and stores no
request (see
[Ministry stewardship](../parishioner-portal/spec.md#ministry-stewardship)),
so Ministry requests never lists it. This page, at
`/admin/reports/memberships-to-renew/` in Reports and queries, lists one
row for each Member and Ministry that was kept, so Staff can set the new end
date in ParishSoft. It needs no schema change: it reads tables the web
login already reads for the Family form. It is offered to every parish
whose campaign asks about Ministries; for a parish whose memberships have
no end date, nearly every row is No end date.

**What a row is.** From each Family's responses among the
[answers that count now](#answers-that-count-now), the Ministries a form
showed the Member, less the ones the Member leaves (**Leaves**, below). The last
response whose form showed a membership decides (**A later answer**, below). What
the form showed is read as the form drew it: from the ParishSoft snapshot the response was
checked against (its validation snapshot, which the response pins, so it is
never compacted), under the configuration it was submitted with, so a Ministry
added to the campaign or a role setting changed after the Family answered
does not change its rows. It is the Member's current roster rows in that
configuration's Ministries whose role counted there
([active Ministry roles](../data/spec.md#active-ministry-roles)). A Member
the response does not answer for (added on the form, or
reported gone unless Staff turned that down) has no row, and nor has a membership that lapsed before the Family
first answered (no form showed it). A Member with two roles in one
Ministry is one row, its roles joined, and its end date the latest of
theirs, or none while any has none, so renewing either role renews the
row.

**Status.** Each row compares the end date to beat with what the current
ParishSoft data holds. The end date to beat is the one the membership had
in the snapshot of the Family's first counted response that showed it, not
the latest: a Family that answers again after Staff renewed, or whose paper
card Staff enter then, would otherwise undo the renewal, and a change made
before the Family first answered (a parish-wide move of every end date) is
not a renewal. Today's side counts the current rows by the roles that count
now, and also a row that has not started yet, so a renewal entered as a
new row that starts when the old one ends counts at once (ParishSoft sends
no membership after its end date). The help recommends changing the end date
instead, since many second rows make the roster count fall sharply when the
old ones end ([#4239](https://github.com/epiphany40223/parishkit/issues/4239)).
In order:

- **Member gone:** the current data no longer has the Member as an active
  Member of that Family (moved to another Family, died, made inactive, or
  the Family is no longer in ParishSoft). This also keeps a Member who
  moved between Families during the campaign from being renewed twice. A Member
  who moved, as when two Family records are merged, has rows under the new
  Family only once it answers for them. Until then nothing at To renew stands
  for their memberships, so the help says how to renew them from the rows at
  Member gone, or from ParishSoft alone when the Family reported the move and
  Staff accepted it, which leaves no row (**Leaves**, below)
  ([#4079](https://github.com/epiphany40223/parishkit/issues/4079)).
- **Role no longer counts:** ParishSoft still sends the membership, but only
  in roles that no longer count as active. Its End date cell and Role show
  that membership.
- **No end date:** it had no end date at the reference, so there is nothing
  to renew.
- **Renewed:** the current data holds a later end date, or none. So is a
  membership that the Family's first counted response did not show, if it now
  ends on or after the last day of the
  [commitment period](../data/spec.md#commitment-period)
  ([#4077](https://github.com/epiphany40223/parishkit/issues/4077)): one that
  Staff entered during the campaign, for a join or a New Member, has its new
  end date from the start, so no later one will come. With an earlier end, or
  in a campaign without a commitment period, nothing tells the new year's date
  from the old one's, and the row stays To renew.
- **Leave to review:** it would be To renew, but whether the Member leaves is
  still to be decided. For a Confirmed leave that came back (**Leaves**, below)
  also in place of Renewed and No end date.
- **To renew:** the end date is not later yet. A membership ParishSoft no
  longer sends (it passed its end date, which drops it from ParishSoft's
  answer, or Staff ended it) stays To renew, and its End date cell says
  "Not in ParishSoft".

Only To renew asks Staff to renew; the first three say why a row can never
become Renewed, so To renew can reach zero. The Status filter lists them as
To renew, Leave to review, Renewed, No end date, Role no longer counts and
Member gone. A row is marked Renewed rather than dropped: the same rule then also answers
"which have I done?", the Status filter's counts show progress, and a row
cannot vanish for a reason Staff cannot see (a lapsed membership, a
mis-typed date). The page opens on To renew, so done rows are out of the
way. Any later date counts as renewed, with no campaign setting. In
Testing mode, a rehearsal answer given before the end dates were moved
shows those rows Renewed.

**A later answer.** A Family's wish to keep a Ministry stays until somebody
renews the membership or the Family says otherwise (Administrator, 2026-12-29,
[#4263](https://github.com/epiphany40223/parishkit/issues/4263)). ParishSoft stops
sending a membership that has ended, so the form of an answer given after that
doesn't show it, and that answer, online or from a paper card, says nothing of it.
Before, the row vanished with no count to show it. Now it goes by the last answer
whose form showed the membership, and its Answered cell gives that answer's time.

- It doesn't matter why the later forms lacked it: the membership had ended, its
  Ministry was removed from the campaign, its role no longer counted, or ParishSoft
  had the Member away for a while. An answer without a Ministry section (the module
  was off) is not read at all.
- A later form that does show it decides alone: kept, left, or renewed by then.
- Renewed since, the row is Renewed; ended again, To renew, as with one answer.
- For a Member who has left the Family or the parish it is Member gone, which asks
  for nothing. A reported move or death decides as below (**Leaves**).
- An answer that reports a Member as moved or deceased leaves them out, though its
  form showed their memberships. Those go by the report then, and once Staff ignore
  it, a later answer after the end takes them off no more than any other. Whom the
  form showed is read from its snapshot: an active Member of that same Family.
- A newer request to join the Ministry again takes the row's place: it is the
  Family's newest wish, and a row here too would have it entered twice. One that
  Staff ignored still does: they settled it on Ministry requests, where it stays
  and can be taken up again. One edited into another Ministry does not. An ignored
  leave is no such case: the Member stays, so the row is To renew.
- Where a later answer raises a doubt, the row is Leave to review in place of To
  renew: the Family took back such a join, or now says that the Member cannot
  participate in Ministries, for which its form could send no leave. A leave that
  Staff add settles it, accepted or ignored.
- A membership that no form showed stays out: most are new ones, which nobody has
  to decide.
- A membership that Staff ended on purpose stays at To renew until they add a leave
  for it on Ministry requests, which the help says. For a Ministry removed from the
  campaign no request can be added, so its rows stay, and the help says to leave
  them out with the Ministry filter.

Showing ended memberships on the form again was rejected: it would offer what
ParishSoft no longer holds.

**Leaves.** What holds after
[review](../review-pipeline/spec.md#ministry-requests-at-a-submit) decides, not
the answer alone ([#4029](https://github.com/epiphany40223/parishkit/issues/4029)):
a leave turned down would otherwise be missing here, and the membership would
lapse. The requests that the Family has not withdrawn or replaced are read, by
the Ministry each is about now. Their stages, and "Family chose to continue",
are the ones Ministry requests shows. Where the data can't
tell, the row is Leave to review: never no row, and never To renew.

| The leave of this Ministry | The membership |
| --- | --- |
| Ignored, or edited into another Ministry | Kept |
| Still to review, whoever made it | Leave to review in place of To renew; any other Status stays |
| Accepted or Entered by hand, also one the parish added or edited into this Ministry | No row |
| The same, but in its latest answer the Family chose to continue | Leave to review |
| Confirmed, and ParishSoft does not have the Member there on the [Ministry roster date](../review-pipeline/spec.md#ministry-roster-date), though perhaps until then | No row; Leave to review if a newer request about this Ministry is not accepted |
| Confirmed, and ParishSoft has the Member there again | As a newer request says. With none: kept if the Family has since answered that the Member continues, else Leave to review, also in place of Renewed and No end date |
| In the answer, with no request about it: Staff took back an Edit that the Family's form had shown, or the database [refused the request](../background-processing/spec.md#a-response-kept-without-its-ministry-changes) | Leave to review |

A Confirmed leave comes back when, for example, a bulk change of end dates also
extends the membership Staff had ended. The request stays Confirmed and no other
count has it, so its new end date must not read as a renewal
([#4156](https://github.com/epiphany40223/parishkit/issues/4156)). An answer
says that the Member continues only if its form held the membership beyond the
first day of the commitment period: until then the form still shows one that
Staff ended for that day. Moving the request back to an open stage was rejected:
a decided request would change with nobody's action.

A Family that answers again while the membership is gone has a form without that
Ministry, so its latest answer says nothing of it
([#4159](https://github.com/epiphany40223/parishkit/issues/4159)). The table
applies then too, with the last answer whose form showed the membership
(**A later answer**, above). So it is at Leave to review once ParishSoft has the
Member there again, and follows the request when Staff send it back and decide it
anew. Edited into another Ministry then, it keeps the row of the first one. A
newer request to join that Ministry says why the Member is back, so there is no
row, unless Staff ignored it: then nobody has said so. Nor is there a row for a
Member gone whose leave a refresh once Confirmed.

A Member the Family reports as moved or deceased has no Ministry part in that
answer, so their memberships go by the report
([#4035](https://github.com/epiphany40223/parishkit/issues/4035)): at To review
or Conflict they are at Leave to review; Ignored, they are kept, less what the
Member leaves by the table above, read from the last answer that had them;
accepted, or entered since, they have no row. A report a refresh Confirmed, of a
Member ParishSoft has in the Family again, is Leave to review.

A request to join never changes the row of a membership the latest form showed;
only the membership entered for it does.
The downloads and the count on
[Finish the campaign](../admin-portal/spec.md#finish-the-campaign) read the same
rows. Finish the campaign counts To renew and Leave to review apart: an entered or
confirmed leave that waits here is in none of its review counts.

**Table.** Its columns follow the
[column order](../admin-portal/spec.md#table-column-order): Family (the
row header, named and linked as on the
[Campaign Family directory](#campaign-family-directory), with the shared
mark for a Family the current data no longer has), Family DUID, Member
(as the snapshot of the Family's latest answer that has them names them), Member DUID,
Ministry, Status (a badge: word, icon and colour,
[UI-R-022](../../ui-conventions/spec.md#buttons-and-status)), Role (as the
current data names it, or as it did then when the membership is gone), End
date in ParishSoft and Answered (the latest response's time, or that of the
earlier one the row goes by,
[responses and submissions](../ui-conventions/spec.md#responses-and-submissions)).
Status, the column Staff work from, comes right after Ministry, ahead of
Role and the dates, so it stays in view (Administrator, 2026-12-20). Its headings
wrap, so the default view fits a 1366-pixel window with names of usual length
([#4464](https://github.com/epiphany40223/parishkit/issues/4464)); a wider one, such
as Every status with its longer badges, scrolls inside its own region
([UI-R-030](../../ui-conventions/spec.md#tables)). It opens sorted by Family, then Member, then Ministry, so a Family's rows
stay together; every column but Role sorts. Above the filters, the fixed
[population line](../ui-conventions/spec.md#population-of-report-figures)
says it counts Including Families that left (a Family that left the
campaign keeps its rows, marked with the shared badge), with the time of
the ParishSoft data its end dates come from. The filters are **Status** (To
renew by default, each choice with its count among the chosen Ministry's
rows, which an in-place Apply updates, and Every status) and **Ministry**
(every campaign Ministry, and any other a row has). Both are closed choices
that name nobody, so they travel in the address and apply in place, with
the table's sort and page. Any other value is refused with the page's
filter error (a 400). An empty table
([UI-R-031](../../ui-conventions/spec.md#tables)) says no Family has kept a
membership yet, or, in the default view, that nothing is left to renew, or
names the Status and Ministry nothing matches. In the default view it also
says how many wait at Leave to review. While the site is in Testing
mode the page reads the current rehearsal's answers under the shared notice.

While ParishSoft's new data is refused, as on the day after most memberships end, a
[shared notice](../ui-conventions/spec.md#pages-that-update-themselves) above the
filters says so and not to type anything again
([#4463](https://github.com/epiphany40223/parishkit/issues/4463)).

**Downloads.** The export pane downloads the filtered rows, in the table's
sort, as CSV, XLSX (with a Report information sheet naming the parish,
campaign, download time and zone, the filters and the count) or PDF (the
shared page frame), with the table's columns
([downloaded files](../ui-conventions/spec.md#downloaded-files)) and, after Family,
**ParishSoft status**: the name's
[badge](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
([#4315](https://github.com/epiphany40223/parishkit/issues/4315)). The sheet and
the PDF's header also say "ParishSoft data as of", the page's own time, which
is the [start of that refresh](../operations/spec.md#parishsoft-data-age-and-connection)
as on Home: a row
typed into ParishSoft since then is still To renew in the file
([#4239](https://github.com/epiphany40223/parishkit/issues/4239)). A
download is rendered in memory on the web connection under the interactive
read guard, as [Limitations](#limitations)' is.

Viewing (`memberships_to_renew_viewed`) and downloading
(`memberships_to_renew_exported`) are audited with the row count, the
Ministry chosen (`ministry_duid`), the answers' mode and the ParishSoft
snapshot read (`snapshot_id`, recorded only when a refresh did not promote
a new one while the report ran). The page's own re-read is marked `automatic`.
The Status choice is not recorded: the audit's closed `report_filter` words would need a schema change.

Not built: a search box. Nothing is written to ParishSoft.

### Memberships that aren't on the list

Where every membership ends with the year, those without a row on
[Memberships to renew](#memberships-to-renew) end too, and nothing else on the
site names them ([#4462](https://github.com/epiphany40223/parishkit/issues/4462)).
A parish may want exactly that. So the page says how many there are and exports
them with the reason each has no row, as information: nothing here says that they
should be renewed, and no row, Status or count of the list depends on them.

**Which end dates count.** Every membership in the current ParishSoft data that ends
before the last day of the
[commitment period](../data/spec.md#commitment-period), the same rule by which a
membership that Staff entered counts as lasting (**Renewed**, above). Without a
commitment period, those that end within 365 days of the day the data was read. One
without an end date never counts. The most common coming end date was rejected: a
parish may use several, and the others would again be on no list.

**Which are not on the list.** Those whose Member and Ministry have no row on the
list, in any Status. A Member with two roles in a Ministry is one membership, whose
end date is read as the list reads today's: the latest among the roles that count,
else among all. So the list and the file together are every membership that ParishSoft
has with such an end date, and none is in both:

- Every Ministry, role and Member counts, also a Member who isn't active or whose
  Family isn't in the campaign, such as an inactive one.
- A membership entered during the campaign, such as for a join, is in the file until
  a form of the Family shows it, unless it lasts to the end of the period.
- When a Family answers, or answers again, the memberships it keeps move to the list,
  and one whose leave is accepted moves to the file.
- A Member who moved to another Family can have a row at Member gone under the old
  one. It is on the list then, and the page's help says how to find it.
- In Testing mode the rehearsal's answers decide, as for the list.

**Why each has no row** is one of these, the first that holds. What no answer of the
Family can change comes before what one can:

| Reason | When |
| --- | --- |
| The Member isn't active, or the Family isn't in the campaign | By the current data and the campaign's Families rule |
| The Member is leaving the Ministry | A leave that holds after review (**Leaves**, above), unless the Family has asked to join again since. For a membership no form showed, a Confirmed leave holds only while ParishSoft has the Member out: once they are back, the list would say Leave to review, but has no row for it, and the last reasons apply |
| The campaign doesn't ask about this Ministry | It isn't among the campaign's Ministries now |
| The role doesn't count as active | None of the Member's roles there counts now |
| The Family reported the Member as moved or deceased | Staff accepted the report of the Family that the Member is in now, not one they left |
| The Family hasn't answered about Ministries | No answer that counts has a Ministry section |
| It wasn't on the form that the Family answered | Anything else: the membership, the Member or the Ministry came later, or it is on Ministry requests as a join |

**On the page.** One line above the filters gives the date and the number, as a
label with its value, and links the section below the list, which says what the
file holds and offers it. That section is not an export row of the table above, so
its sentences are no exception to
[Export actions](../ui-conventions/spec.md#downloaded-files), which bars a sentence
about rows that the page shows. The filters don't apply. With none to export, the
buttons are unavailable and say so. Finish the campaign gives the
[same number](../admin-portal/spec.md#finish-the-campaign).

**The file** is CSV, XLSX or PDF, titled "Not on Memberships to renew", by the list's
own code and with the same access, report details, read guard and Testing notice. Its
columns are the list's, with Why it isn't on the list in place of Status, and Start
date in ParishSoft in place of Answered; it is in the list's default order. It is
audited as `memberships_to_renew_exported` with its own row count: the event doesn't
say which of the two files it was, since that would need a schema change.

**After the end date** ParishSoft no longer sends them, so they are gone from the
number and the file; the page and its help say to export before then. Reading them
from an older snapshot is not built. The web login may read those tables, and daily
copies are [kept for a year](../data/spec.md#source-snapshot), but finding the last copy that
had each membership means searching every copy since, whose cost isn't measured.

**Cost.** One statement for each view of the page or of Finish the campaign, the
current roster, and four more for the file's names, however many rows there are.
`test_unlisted_memberships_postgresql.py` holds the page to that at 900 Families
and 3,000 memberships. A PDF of that many rows takes some 20 to 30 seconds to
draw, a little more than the list's own, under the same deadline.

## System logs

**Access:** Admin only.

The report behavior, levels, source filters, timezone export, and CSV, XLSX
and JSON Lines formats (CSV and XLSX with plain headings, JSON Lines with
program keys) are defined by the
[Admin log specification](../admin-portal/spec.md#logs).
It is included in the shared report/export audit pipeline but not offered to
Staff.

## Daily email report parity

A report email's fact blocks use the same query/calculation service and chart
data as the participation/statistics web reports for the report's stored as-of
point ([as of](../report-emails/spec.md#as-of)) and count today's campaign
Families, the current population scope, as the report pages do by default;
its Compared with past campaigns block alone reads the historical scope
([report-emails decision 18](../report-emails/spec.md#administrator-decisions),
[#2331](https://github.com/epiphany40223/parishkit/issues/2331)). The report occurrence records the promoted source
snapshot, effective-submission version cutoff, selected population scope,
report parameters, and campaign-local day boundary. That boundary is resolved
using the immutable campaign timezone recorded with the campaign, not the
current Parish default.
The occurrence waits for and records the exact ready `CampaignDailyFactSet`.
The email's [saved copy](../report-emails/spec.md#saved-copies) is drawn from
exactly those inputs and fact generation, even when current eligibility later
changes; its Response dashboard link opens the live report.
Separate implementations that can drift are prohibited. The email simplifies
interaction into an image/text table but its values must be reproducible from
those recorded inputs. A Testing send has no fact set: it counts its
rehearsal's answers by the same calculation and keeps its figures in its
snapshot ([Testing figures](../report-emails/spec.md#testing-figures)). Its [response funnel](#response-funnel) is reproduced
from durable timestamps instead, at the report's as-of moment, over the
campaign Families of the recorded source snapshot.
