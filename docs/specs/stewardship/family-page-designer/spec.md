# Family page designer

**Status: draft. Nothing here is built.** Everything under
[Today](#today) describes the code; everything after it is proposed, for the
Administrator to decide
([#1063](https://github.com/epiphany40223/parishkit/issues/1063)). Building
starts after the running campaign. The names of new settings are working names.

The goal: an Administrator creates, edits, deletes and re-orders the pages a
Family sees after signing in, sees them as Families will, and adds a few
questions of the parish's own. ParishSoft's data stays the centre of the form.

**This is not a form engine.** It has no branching, calculated fields, uploads
from Families or free-form data model. The census, Ministry and pledge parts
stay built in. Nothing here is ever written to ParishSoft.

## Today

### Pages and their order

The order is fixed in the Family form's script. The
[parishioner portal](../parishioner-portal/spec.md#form-state-and-navigation)
lists the steps:

| Page | Shown | Parish text | What the system adds |
| --- | --- | --- | --- |
| Welcome | Always, first | `welcome` | The "cannot attend Mass" box, the last-submitted notice, the shared-computer line |
| Family information | Census on | `census` | The household card and fields |
| One page per Member | Census or Ministry on | `member_census` and `ministry`, each once, on the first Member page it fits | The Member's cards; "cannot participate"; Add a person on the last one |
| Financial stewardship | Financial on | `financial` | The pledge; "cannot contribute" |
| Closing | Its text isn't empty | `closing` | Nothing |
| Additional information | Its campaign setting is on | `additional` | One free-text box |
| Review and submit, then Thank you | Always, last | `review`, `thank_you` | The whole response; the confirmation |

- Each page's text stands above the system's part. Only the Ministry
  introduction stands inside it.
- A parish can already remove Closing (by emptying it), Additional information
  and whole modules. It can't move, add or rename a page.

### Editing and previews

- The [content editor](../admin-portal/spec.md#the-content-editor) is our own.
  It shows a page at its real width, type and colours, with headings, lists,
  links, buttons, placeholders and
  [images](../hosted-files/spec.md#inline-images), and stores only what the
  sanitizer keeps. It doesn't show the system's part of the page.
- [Campaign images](../admin-portal/spec.md#parish-and-integration-configuration)
  are separate: a banner for emails only, and one icon each above the
  Welcome, Member, Financial and Closing headings.
- A change is reviewed with fictional sample values. The whole form is seen only
  by opening it: in Testing, with a Family's code or link, or with
  [Open form](../reports/spec.md#open-form).

### What may change while live

Every change is a new immutable configuration version, reviewed before it is
applied. After go-live, a page's text and the images stay editable. The
modules, the Additional information setting and the share options' meaning are
[locked](../spec.md#campaign-lifecycle), in Python and again in SQL.

There are no saved drafts to protect: unsent answers live only in the browser.
A form open during a change is still accepted, under
[Last Submit wins](../data/spec.md#last-submit-wins).

### The limitation answers

Three boxes are built in and stored only in the response, except for the
archive's copy named below:

| Box | Stored as | Rule |
| --- | --- | --- |
| Family: cannot attend Mass or prayer services | `cannot_attend` | None |
| Member: cannot participate in any Ministries | `cannot_serve`, per person | [Stops every Ministry and allows no join](../parishioner-portal/spec.md#cannot-participate-in-ministries) |
| Family: cannot contribute financially | `cannot_give`, in the financial answer | [Hides the pledge](../parishioner-portal/spec.md#financial-stewardship), which is stored as $0 |

The server and the database guard both enforce these rules. The answers are
read by:

- **Reviews:** [Limitations](../reports/spec.md#limitations) lists all three.
  Staff decide the first two there, and the third on
  [Pledges](../reports/spec.md#pledges), where its row links. Review one at a
  time shows the third with Limitations, and with Pledges only when Limitations
  isn't offered (it needs the Ministry module).
- **Reports:** the Financial report's Pledge amount filter and total, the
  Family's page and Timeline, and Ministry requests. Ministry leaders see only
  "cannot participate", which
  [limits the contact details they get](../reports/spec.md#ministry-change-summary).
- **Files and pages:** those reports' downloads; the
  [archive workbook](../campaign-history/spec.md#archive-workbook-format), only
  `cannot_give`; and the public privacy page, all but the third. No email holds
  any of them.

### Corrections to the issue

The issue describes October 2026. Since then the editor was built (#3268, #3357);
talents were removed (#970); "cannot attend" and "cannot participate" became
reviewed answers (#1685); the answer cards and the household question were added;
an out-of-date form is accepted, not refused (#3371); and copying a campaign was
removed (#145), since
[one installation runs one campaign](../spec.md#one-campaign-per-installation).

## A parish that changes nothing

It gets exactly today's form, stored answers, reports and emails. Each new setting
is absent until an Administrator saves one, as campaign images are. An absent
setting:

- means the built-in order, with no own page and no question;
- leaves the form's definition digest as it is, so an upgrade makes no open form
  out of date; and
- stores no new key in a response.

A test compares the form, its stored response and its digest with those from
before each slice.

Once saved, the order and each own page's title, text revision and questions
enter that digest, whose list of texts is fixed today. A test changes each in
turn: one left out would leave open forms looking up to date. The projection
version stays the same.

## The design

### The page list

The **Family pages** list on Pages and emails becomes the form's order. Each
row is a page, moved with the shared
[reordering control](../../ui-conventions/spec.md#controls-and-saving)
(UI-R-019). Pages shown before sign-in are listed apart, without an order.

- **Welcome is always first; Review and Thank you are always last.** Each says
  so in place of its position menu. "Always first" is new to the shared control,
  so slice 1 adds it to UI-R-019 and `reorder.js`.
- **Family information and people** is one row. The census and the Member pages
  belong together: adding a person starts there and makes a page.
- **Financial, Closing, Additional information and own pages** go anywhere
  between.
- A page whose module is off is listed as not shown, with the reason, and keeps
  its place.
- Review's sections follow the same order.

One limit is accepted: the Timeline's furthest page is ranked by the built-in
order, in SQL too.

### Own pages

**Add a page** makes a page of the parish's own, up to five of them. Its title is
required and is the page's one first-level heading. Its text has the same editor,
rules and size limit as every page, and it can hold own questions. It can be
deleted; built-in pages can only be left out as today.

- **Every own page is one more press of Next** for every Family, each time:
  Review opens only when every page was visited, on a repeat visit too. Add a
  page says so.
- **An empty page can't be saved.** Without a text or a question, Save is refused
  with "Add a text or a question. Every Family has to open this page."
- **Progress:** the form reports the Family's page by a name from a closed list,
  checked in SQL too. All own pages report one new name, `own`, ranked just after
  Welcome. So reaching one counts as past the first step in the
  [response funnel](../reports/spec.md#funnel-stages), and never moves the
  Timeline's furthest page back.

### System parts in the editor

The editor draws the system's part under the text as a locked box with a sample
of it ("The Financial form goes here"), so the sheet reads as the page does. In
a later slice the box can be moved: one placeholder, `{{ system_part }}`, on a
line of its own, puts text above and below it.

- A text without the placeholder draws the part at the end, as now. So no saved
  text changes, and no edit can lose the pledge form.
- It is allowed once, and refused in an email and on a page with no part. Member
  pages don't have it: their two texts already have their places.

### Own questions

A question belongs to one own page and stands after its text, in the
Administrator's order.

| Kind | The Family sees | Stored |
| --- | --- | --- |
| Tick box | One box with the parish's words | Ticked, or nothing |
| Choose one | Two to ten choices, none chosen at first, and a way to clear | The choice's ID |
| Short answer | One box of up to 500 characters | The text |

- **They are for the Family as a whole.** Questions for each Member are slice 5.
- **None is required, and none changes another field.** An unticked box can't
  tell No from "didn't answer", and the editor says so: use Choose one with Yes
  and No.
- Review shows each answer, and a repeat visit starts with the last one.
- At most five questions, 300 characters each, and 100 for a choice.

## The issue's ten questions

1. **Which editor?** The one we have. Rejected: a library (weight, and markup we
   would clean again); a block editor (a second editor to keep).
2. **How are system parts placed?** By [one optional
   placeholder](#system-parts-in-the-editor). Rejected: one for each part, on any
   page (rules for missing, doubled and misplaced parts); a required one (it
   changes every saved text).
3. **Several Members?** One row that repeats; its texts show once, as today.
   Rejected: text on every Member page (long forms on a phone).
4. **Which pages are fixed?** See [the page list](#the-page-list). Rejected: a
   free order (Welcome carries the notices and the funnel's first step; Submit
   needs Review); census and Ministries on separate pages (two visits to each
   person).
5. **Which questions?** [Three kinds](#own-questions). The three "cannot" boxes
   **stay built in, unchanged:** two change other answers, and each has its
   reviews, SQL checks and reports. Rejected: converting them (it needs the rules
   engine this isn't); a switch to stop asking one (not requested, and an earlier
   Yes would go on hiding choices with no box to untick); several choices at
   once, dates and numbers (a short answer does).
6. **How is it previewed?** In the editor, in the review (old and new order), and
   by walking through the real form in Testing, on a phone too. Rejected: a
   preview of an unsaved design as a chosen Family (a second way to issue a form).
7. **Versions?** The design is part of the campaign's configuration, reviewed
   and applied like the rest; there is nothing to clone. Pages stay editable
   while live, questions don't. Rejected: locking pages too (no notice could be
   added mid-campaign); editing questions live (earlier answers would be to
   other words).
8. **Accessibility and phones?** The design can't break them: the title is the
   heading, images need a description, and the buttons and fields are the
   system's.
9. **Languages?** The parish owns its texts, titles and questions. The system's
   labels stay in code, under the
   [language rule](../ui-conventions/spec.md#language-and-localization).
10. **Limits and carrying over?** Five own pages and five questions; a new
    installation starts from the default pages. Rejected for now: a design file to
    download and upload.

## Data and reporting

### Stored design

Two optional campaign settings, and more page texts:

- `family_pages`: the ordered rows, with an own page's ID and title; and
- `family_questions`: each question's ID, page, kind, words and choices, with an
  ID for each choice.

An own page's text is an ordinary immutable content revision, so the sanitizer,
the review, history and hosted files' "Used in" work as now, and the last two show
its title. Its slot is named from the page's ID, so a deleted page's history
never passes to another page. The database's content guard must learn that form
of name; the fixed slot list, which the setup draft's frozen check is built from,
stays as it is.

A new setting is locked at go-live unless the database names it as editable.
`family_questions` stays locked; slice 2 makes `family_pages` editable. A page
that holds a question can't be deleted.

### Stored answers

Answers go in the response's answers under one new key, `questions`, by question
ID. It is present only when the campaign asks some.

- The server checks each answer against the campaign's questions. The database
  guard, which refuses unknown keys today, checks it again.
- The words aren't copied: the response names its configuration version, which
  keeps them for good.
- Under Last Submit wins they are answers, so the last page's stand as a whole.

**When a question changes or goes.** This happens only before go-live, or
between Cancel go-live and the start, to Testing answers, which
[go-live deletes](../data/spec.md#testing-records-deleted-at-go-live).
Until then, reworded questions keep their ID; a different kind makes a new
question; a removed one leaves the form and the list, and stays in the Testing
responses that hold it. An open form that still asks it gets the existing "isn't
in your response" line.

### Reports and downloads

One new page, **Answers to your questions**, lists the latest answers: Family,
Family DUID, question, answer, submitted. It filters by question and answer,
with counts, and downloads as CSV, XLSX and PDF like
[Limitations](../reports/spec.md#limitations). The Family's page shows them on
its [Additional tab](../admin-portal/spec.md#hub-additional-tab). In Testing it
lists the rehearsal's answers, under each question's present words.

- **There is no review:** no stages, decisions, queue or menu count. A review
  stream would cost more than the rest of the slice.
- **The archive file keeps them,** on a sheet of their own, `parish_answers`:
  the Family's key, the question's words and the answer, from each Family's last
  submission. The [format](../campaign-history/spec.md#files-and-versions) allows
  this as version 1.1: older files still import, and import stores nothing from
  the sheet. The file's
  [privacy rule](../campaign-history/spec.md#privacy-of-the-file), which leaves
  out free-text answers, gets this one exception.

### Privacy of the answers

A parish may ask something sensitive, so every answer is treated as if it were.

- On the site, Administrators and Staff see them. Ministry leaders never do.
- Only an Administrator can download the archive file. After that, anyone who can
  open the parish's restricted archive folder can read the answers, also when the
  site is gone. The file's README, the Past campaigns help and the
  [take-down guide](../../../guides/stewardship-take-down.md#the-archive-file)
  say so.
- They are in no email, log or audit entry. A download is audited without them.
- The privacy page says that the parish asks questions of its own, who sees the
  answers, and that the parish keeps them in its yearly file.
- The question editor says: "Ask only what you need. Don't ask for ID, bank or
  card numbers, or medical details."

## Delivery slices

Each is delivered alone, behind the rule for
[a parish that changes nothing](#a-parish-that-changes-nothing), with its help.
Small is about one ordinary pull request, medium two or three, large more.

| Slice | What a parish gets | Migration | Risk | Size |
| --- | --- | --- | --- | --- |
| 1. Order | Re-order the pages. Locked at go-live | None expected | Low: Review, Back and Next, and phones must follow the order | Medium |
| 2. Own pages | Add, rename, delete and move own pages, also while live; the editor shows the system's part | One: the content guard; the name `own` in two checks and the rank function; the page list editable while live | Medium: it replaces the guard on every configuration change | Medium |
| 3. Family questions | Own questions, their list and downloads, and the archive's sheet | One: the response guard, and the download's audit entry | High: every Submit passes this guard | Large |
| 4. Text around the system's part | Text below the pledge form, for example | None expected | Low | Small |
| 5. Member questions | Own questions on each Member page | One: the response guard again | High: added, moved and deceased people, the answer cards, and which response counts | Large |
| Images (any time) | Page icons become ordinary hosted images | None expected | Low | Small |

**Worth stopping after slice 3,** or after slice 2 if no parish has a question to
ask. Slice 4 is the rest of the issue's vision. Slice 5 should wait for a real
need: talents, the one question of that kind, was removed.

**Images,** which the issue asks for, get an issue of their own. One reviewed
action copies each page icon into Hosted files and puts it at the top of that
page's text, below the heading; then the four icon slots go. Nothing changes until
an Administrator uses it. The email banner stays, and the addresses in emails
already sent keep working.

**Every slice** also answers for:

- **The form's weight.** Its compressed
  [budget](../ui/spec.md#weight-of-family-pages) is nearly used up, so each slice
  reviews a raise.
- **Schema.** Migrations follow the
  [post-launch policy](../operations/spec.md#post-launch-schema-policy) and change
  no stored row.
- **Going back.** An older release refuses a setting it doesn't know, so once a
  design is saved a fault is fixed forward.

## Decisions for the Administrator

Each starts with what we recommend. "Yes" accepts it.

1. **Build three things, then stop: the order of the form's pages, pages of the
   parish's own, and a few questions of its own.** Two things wait until someone
   asks: text below the pledge form (a page's text stays above the system's
   part), and questions about each person.
2. **Keep Welcome first and Review and Thank you last, and keep the household's
   page together with the pages for each person.** Every other page can move.
3. **Allow up to five pages of the parish's own.** Each is one more page that
   every Family must open, with one more press of Next, every time it fills in
   the form.
4. **Leave the three built-in boxes as they are: "cannot attend Mass", "cannot
   participate in Ministries" and "cannot contribute financially".** The issue
   hoped to turn them into ordinary questions, but their rules, staff reviews and
   reports would all have to be rebuilt.
5. **Allow up to five questions, each a tick box, a choice of one from a list, or
   a short written answer.** They ask the Family as a whole, and a Family may
   leave any of them blank.
6. **Show the answers to Administrators and Staff in a list they can download,
   with no steps for reviewing them.** Ministry leaders don't see them. A request
   that needs action belongs in the form's Additional information box, which
   staff already review.
7. **Put the answers in the yearly archive file, on a sheet of their own.** The
   parish keeps that file after the site is taken down. Only an Administrator can
   download it, but anyone who can open the folder it is kept in can read the
   answers. If no, they are lost unless someone downloads the list first.
8. **Once the campaign is live, let Administrators still change, add and move
   pages, but lock the questions.** Then every Family answers the same question.
   The cost: a typing mistake in a question stays until the campaign ends.
