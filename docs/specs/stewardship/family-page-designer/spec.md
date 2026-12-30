# Family page designer

**Status: decided design, being built in [slices](#delivery-slices).** It doesn't
wait for the running campaign to end (Administrator, December 25, 2026). Slices 1
and 2 are built: [the order](#the-page-list), [own pages](#own-pages), and the
system's [form parts](#form-parts-in-the-text) in the text. So is slice 3, the
[switches](#switches-for-the-three-boxes). Of slice 4, the
[questions](#own-questions) are built: an Administrator sets them, Families answer
them, Staff can [read the answers](#reports-and-downloads), and the archive file
holds the answers. [Today](#today) describes
what a parish had before; everything after it is the design, on the Administrator's
[decisions](#decisions)
([#1063](https://github.com/epiphany40223/parishkit/issues/1063)). The names of
new settings are working names.

The goal: an Administrator creates, edits, deletes and re-orders the pages a
Family sees after signing in, sees them as Families will, and adds a few
questions of the parish's own. ParishSoft's data stays the centre of the form.

**This is not a form engine.** It has no branching, calculated fields, uploads
from Families or free-form data model. The census, Ministry and pledge parts
stay built in. Nothing here is ever written to ParishSoft.

## Today

### Pages and their order

This is the built-in order, whose steps the
[parishioner portal](../parishioner-portal/spec.md#form-state-and-navigation)
lists:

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
- A parish can already remove Closing, Additional information
  and whole modules, and move pages. It can't add or rename one.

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
order, the modules, the Additional information setting and the share options'
meaning are [locked](../spec.md#campaign-lifecycle), in Python and again in SQL.

Unsent answers live only in the browser. A form open during a change is still
accepted, under [Last Submit wins](../data/spec.md#last-submit-wins).

### The limitation answers

Three boxes are built in and stored only in the response, except for the
archive's copy named below:

| Box | Stored as | Rule |
| --- | --- | --- |
| Family: cannot attend Mass or prayer services | `cannot_attend` | None |
| Member: cannot participate in any Ministries | `cannot_serve`, per person | [Stops every Ministry and allows no join](../parishioner-portal/spec.md#cannot-participate-in-ministries) |
| Family: cannot contribute financially | `cannot_give`, in the financial answer | [Hides the pledge](../parishioner-portal/spec.md#financial-stewardship), which is stored as $0 |

The server and the database guard both enforce these rules.
[Limitations](../reports/spec.md#limitations) lists all three answers; staff decide
the third on [Pledges](../reports/spec.md#pledges). Reports and their downloads
use them too, and Ministry leaders see only "cannot participate". The
[archive workbook](../campaign-history/spec.md#archive-workbook-format) holds only
`cannot_give`. The public privacy page named all but the third. No email holds any.

## A parish that changes nothing

It gets exactly today's form, stored answers, reports and emails, and a new
installation starts from the default pages. Each new setting is absent until an
Administrator saves one, as campaign images are. An absent setting:

- means the built-in order, no own page and no question, the three boxes on, and
  each form part where it stands today;
- leaves the form's definition digest as it is, so an upgrade makes no open form
  out of date; and
- stores no new key in a response.

Without a question there is no list page, no archive sheet and no line on the
privacy page. A test compares the form, its stored response, its digest and the
archive file with those from before each slice.

Once saved, the order, the switches, each question and each own page's title and
text revision enter that digest. A test changes each in turn: one left out would leave open forms looking up to date. The
projection version stays the same.

## The design

### The page list

The **Family form** tab of Pages and emails lists the pages in the form's order. Each
row is a page, moved with the shared
[reordering control](../../ui-conventions/spec.md#controls-and-saving)
(UI-R-019). The texts shown outside the form
have a [tab of their own](../admin-portal/spec.md#default-content), without an order.

- **Welcome is always first, Review next to last and Thank you last.** Each says
  so in place of its position menu.
- **Family information and people** is one row. The census and the Member pages
  belong together: adding a person starts there and makes a page.
- **Financial, Closing, Additional information and own pages** go anywhere
  between.
- **A page that isn't in the form isn't in the list** (Administrator, December 26,
  2026). One whose module or setting is off stands under the list with the reason
  and, until the settings lock, a link to them. The positions count only the pages
  that are in the form.
- **It keeps its place,** counted from the first page of the whole order: the others
  are moved round it, and it comes back there. Only when the pages in the form stand
  in the usual order does every page go back to it.
- **Closing can be deleted from its row, for good,** as an own page is
  (Administrator, December 26, 2026). Whoever wants such a page again adds one.
  Every other built-in page says that it is required, and why.
- **A deleted Closing is a Closing without words.** Its text leaves the
  configuration; its name stays in the stored order, which names every built-in
  page, and is read by nobody. While its text holds nothing, however that came about,
  the page has no row, no line, no editor and no default text to start from, and the
  form leaves it out. So neither the usual order, the campaign wizard nor a change of
  settings brings it back. Its editor refuses to save it without words, and so has
  no Remove this page's text to use. A new campaign starts with every default text, so with a
  Closing page too. An own page may then be called Closing.
- **A Closing page with only a picture,** which an older release could save, is in no
  Family's form. It keeps its row, so that it can get words or be deleted.
- Review's sections follow the same order.
- **Use the usual order** puts the rows back in the built-in order. Like a move, it
  waits for Save.

The pages can change until the campaign has ended, also while it is live; the list
then shows them without controls. How the list saves is in the
[admin portal spec](../admin-portal/spec.md#default-content). A form that is open
while the pages change keeps the ones it has, and its Submit is accepted without a
word; the next time it opens, it has the new ones.

One limit is accepted: the Timeline's furthest page is ranked by the built-in
order, in SQL too.

#### How the form reads an order

Whatever is stored, every page is in the form once, so no order can break a
Family's form. The server's rule:

- an unknown name, or a page named again, is passed over;
- a page that isn't named follows the named ones, in the built-in order, with own
  pages last;
- an own page is found by its whole name (`own_10` isn't `own_1`), and shows only
  with a text; and
- a value of another shape counts as no order.

So the form is sent every name once, and only when the order differs from the
built-in one; only then is it in the form's definition digest too. The script only
sorts the pages it has drawn, so a name it doesn't know, as in a tab left open
over an update, adds and removes nothing. The step bar, Next and Back, Review's
sections and the list of errors after a refused Submit all follow the order.

### Own pages

**Add a page** makes a page of the parish's own, up to five of them. Its title is
required and is the page's one first-level heading. Its text has the same editor,
rules and size limit as every page, from the first draft on: Add a page is that
editor with a title above it, and stores nothing before its review is applied. It
can hold own questions. It can be deleted; of the built-in pages only Closing can.
A title or a text of nothing
but spaces and characters that draw nothing is refused, and so is a title that
another page has, a built-in one's included: a Family couldn't tell them apart.

- **Every own page is one more press of Next** for every Family, each time:
  Review opens only when every page was visited, on a repeat visit too. Add a
  page says so.
- **It always needs a text of its own,** besides any form parts. Without one, Save
  is refused with "Add a text. Every Family has to open this page."
- **Progress:** the form reports the Family's page by a name from a closed list,
  checked in SQL too. All own pages report one new name, `own`, ranked just after
  Welcome. So reaching one counts as past the first step in the
  [response funnel](../reports/spec.md#funnel-stages), and never moves the
  Timeline's furthest page back.

### Form parts in the text

A form part is something the system draws within a page's text:

| Part | Its page | In the HTML source |
| --- | --- | --- |
| The page's system part: the household card, the pledge or the free-text box | Its own, always | `{{ part.system }}` |
| "Cannot attend Mass" | Welcome, or another page chosen | `{{ part.mass }}` |
| An own question | The page chosen for it | `{{ part.question_3 }}`, by its ID |

**Each part belongs to one page**, a setting kept apart from the texts. The page's
text says only where on that page it stands, and may hold it once. So no part is
ever twice in the form, and no edit of a text can remove one. Changing a part's
page, or deleting a question, takes its token out of the old text in the same save.

- **A part without its token stands at the end of its page:** the system's part
  first, as now, then "cannot attend Mass", then questions in their order. Welcome's
  shared-computer line stays last. So no saved text changes, and no save is refused
  for a missing part.
- **Which pages:** Welcome, Family information, Financial, Closing, Additional
  information and own pages. Not the Member pages, since a household may have none.
- **A page that holds a question or "cannot attend Mass" must be shown.** Deleting
  it, or turning off its module or setting, is refused with the part's name: "Move
  or delete it first." While live, such a page stays. Closing needs words of its
  own beside a part, as an own page does. If those are only placeholders that have
  no value, the form has no Closing page, and the box and the page's questions are
  drawn on Welcome.
- **A box that is switched off holds no page.** Its token stays in the text and draws
  nothing, and its page can be deleted, also while live. In Testing the same save
  puts the box back on Welcome. While live its setting is locked, and goes on naming
  that page, which no other page can become. The editor of a text that still has the
  token shows its block, as switched off; samples draw nothing.

**In the editor,** the insert tools get **Form part**, one button for each of this
page's parts, which says the part's name when there are two. A question's is its words,
cut to the button's one line; its name and title have all of them. The buttons wrap, and
on a phone with more than three of them the tools scroll away with the text. A part is a
locked block with a sample of what the Family will see, drawn from its token as an
[image](../admin-portal/spec.md#the-content-editor) is.

- A part without a token is drawn at the end of the sheet, outside the text.
  Inserting it puts it on a line of its own at the caret; Delete or Backspace
  sends it back to the end, from the block or from the line beside it, and the
  status line says so.
- A block takes no typing: letters typed while it is chosen go below it. It is one
  step for Undo and the arrow keys, and has a name for screen readers ("Form part:
  your pledge").
- A paste drops a part that the text already holds or that is another page's, and
  says so.
- Samples of a page, in a review and in its history, draw the same picture, where
  the part stands or after the text.

**What is accepted.** The sanitizer's tags don't change: a token is plain text.
Save refuses, as it does a wrong placeholder, one that is unknown, doubled, of
another page, or not alone in a paragraph outside any list or quotation; and any
in an email or on another kind of page. The server cuts the sanitized text at the
tokens and the form's own code draws the parts between, so no form field ever
comes from a text. It cuts before it fills in any placeholder, so no value can name
a part. A form that is open passes over a part its script doesn't know.

### Own questions

A question is made in a list of its own on Pages and emails, with its page, and
is placed as a [form part](#form-parts-in-the-text). The list is a panel of the
**Family form** tab, [under the boxes](../admin-portal/spec.md#default-content).

| Kind | The Family sees | Stored |
| --- | --- | --- |
| Tick box | One box with the parish's words | Ticked, or nothing |
| Choose one | Two to ten choices, none chosen at first | The choice's ID |
| Short answer | One box of up to 500 characters | The text |

- **They are for the Family as a whole,** and none changes another field.
- **An unticked box can't tell No from "didn't answer",** and the editor says so:
  "Use Choose one with Yes and No." Review and the
  [list of answers](#reports-and-downloads) say "Not ticked".
- **On the page,** questions that follow each other share one panel. Under a short
  answer the form says how much is left ("Characters left: 500"), in the room where
  its message shows. A browser cuts a longer pasted text without a word, so a full
  box says there "Characters left: 0. Anything longer isn't kept.", in room kept for
  it. An optional Choose one gets **Clear my answer** once it has an answer, in room
  kept for it.
- **Review shows each question** with its answer, or "No answer", in its page's
  section, after what else that section holds, under "Questions from the parish" and
  with an Edit of their own. Welcome, Closing and own pages get a section, named as
  the page, only for their questions. They are in the parish's order; Edit goes to
  the one that stands first on the page, where the text may place them otherwise.
  The box is headed "Your answers". Each question stands over its answer at every
  width, since it is a sentence, also when two in a row have the same words.
- **Control characters,** which a paste can bring unseen, are left out of a short
  answer. The server would refuse them. A word processor's own line break becomes
  a real one.
- A repeat visit starts with the last answers.
- **At most ten questions,** of 300 characters each, and 100 for a choice. From the
  fifth on, the list, in which a question is edited, warns, and so does the review of
  a new one: "You have 5 questions; 10 is the most. Each one makes the form longer
  for every Family. Ask only what the parish will use."
- **Two choices of one question** can't have the same words, whatever their capitals.
  Two questions can, but the review warns that their answers couldn't be told apart.
- **What is saved can change until go-live:** words, page, mandatory, order and
  choices. The kind can't, since the answers are read by it: delete the question and
  add a new one.

### Mandatory questions

Each question is **optional** at first and can be made **mandatory** until
go-live. A tick box can't, since the only way on would be to tick it. The rules
follow the [Member cards' answers](../parishioner-portal/spec.md#answering-each-card):

- **On the page,** the question ends in "(required)". Next marks every unanswered
  one ("Choose an answer." or "Write an answer.", in room kept for it) and goes to
  the first; the check before Review covers every page again. Only an optional
  Choose one can be cleared. Spaces alone are no answer.
- **For screen readers,** "(required)" is part of the question's name, and the
  message describes the control that takes focus, so it is read once.
- **At Submit,** the server and the database guard both refuse a missing answer. A
  text of nothing but spaces and characters that draw nothing is one.
  For the cards, whose answers only confirm, the server accepts one.
- **A form opened before a change in Testing** that lacks an answer now mandatory
  gets today's `review_required`: nothing is saved, and the current form opens.
- **A repeat visit** whose earlier response has no answer starts with the question
  empty, and Next stops there. The earlier response stays valid.
- **Open form** asks Staff the same, and the switch says so: "Staff who fill in the
  form for a Family must answer it too."

### Switches for the three boxes

The three boxes stay built in. Each gets an on/off switch, on by default and locked
at go-live, apart from any text. "Cannot participate" and "cannot contribute" stay
with the choices they switch off. Off means:

- **The form** doesn't draw the box. Every Ministry card must then be answered, and
  a pledge given, of which $0 is one.
- **The response** keeps its shape and stores No, which also ends an
  [older Yes](../reports/spec.md#limitations). The server and the database guard
  refuse a Yes.
- **An earlier Yes in a Testing answer** is passed over with all it caused, as if
  the Family had unticked the box: the Ministries continue, their card is
  unanswered, and the pledge is empty, not $0. A pledge that Staff entered since is a
  real one, so the form opens with it. A stop that the parish added stays with
  Staff, as after unticking.
- **A form open in Testing** with that box ticked gets `review_required`.
- **Reviews, reports and downloads** don't change. A Testing answer from before the
  switch, and its Ministry requests, stay until the Family submits again or go-live
  deletes them.
- **The archive file** leaves `cannot_give` blank, which its
  [format](../campaign-history/spec.md#archive-workbook-format) uses for a form
  without that box. A No would say that Families were asked.
- **The public privacy page** names only the boxes that are on, "cannot contribute"
  among them. Without "cannot participate" it doesn't say that Ministry leaders see it.

**On the site** the switches are a panel of their own on the **Family form** tab,
[under the pages](../admin-portal/spec.md#default-content). A box whose module is off
isn't there, and keeps its switch. "Cannot attend Mass" has a menu of the pages that
every Family has now: Welcome, Family information, Financial, Closing if it has words,
Additional information and own pages. Turning off the module or setting of the page
that holds it is refused in Campaign settings, at that setting. While the box is off it
isn't refused. The text of that page is then kept, with the box's place, and the
campaign doesn't refer to it while the page is off. Switching the box on again, on a
page that is there, takes the place out of that text. When the page itself comes back,
Campaign settings
[refers to its text again](../admin-portal/spec.md#campaign-settings-page), as that
text is then.

## The issue's other questions

- **Previews** are in the editor, in the review (old and new order), and a walk
  through the real form in Testing, on a phone too.
- **Languages:** the parish owns its texts, titles and questions. The system's
  labels follow the
  [language rule](../ui-conventions/spec.md#language-and-localization).

**Rejected:**

- another editor: a library (markup we would clean again) or a block editor;
- a required token (it changes every saved text), or a part's page taken from its
  token (it could be lost or doubled);
- a text on every Member page (long forms on a phone), and census and Ministries on
  separate pages (two visits to each person);
- a free order (Welcome carries the notices; Submit needs Review);
- turning the "cannot" boxes into own questions (two change other answers);
- several choices at once, dates and numbers (a short answer does);
- a preview of an unsaved design as a chosen Family (a second way to issue a form);
- locking pages while live (no notice could be added), or editing questions then
  (earlier answers would be to other words); and
- for now, a design file to download and upload.

## Data and reporting

### Stored design

Three optional campaign settings, and more page texts:

- `family_pages`: the pages in order (`people`, `financial`, `closing`,
  `additional` and own pages, under `order`), each own page's ID and title (`own`),
  and the highest ID ever given (`last_id`). An order names every page once. Without
  own pages, and with none ever made, the built-in order is stored as no value and
  the last two keys are absent. Once a page was made they stay, also with none left;
- `family_boxes`: the boxes that are off (`off`, by their names in the answers,
  sorted), and the page of "cannot attend Mass" (`attend_page`, by its text's
  slot). With all three on and that box on Welcome, there is no value; and
- `family_questions`: the questions in the parish's order (`questions`), and the
  highest ID ever given (`last_id`). Each has its ID (`id`), its page by that text's
  slot (`page`), its kind (`kind`: `tick`, `choice` or `text`), its words (`words`)
  and whether it is mandatory (`mandatory`). A Choose one also has its choices in
  order (`choices`, each an `id` and `words`) and the highest choice ID ever given
  (`last_choice_id`). Words are plain, as an own page's title is. Once there was a
  question, the value stays, also with none left; the form and the answers are then
  as if there had never been one.

An own page's text is an ordinary immutable content revision, so the sanitizer,
the review, history and hosted files' "Used in" work as now, and the last two show
its title. Its slot is `own_` and the page's ID, which is also the page's name in the
order. The database's content guard knows that form of name; the fixed slot list,
which the setup draft's frozen check is built from, stays as it is. A configuration
with an own page but no text for it, or a text for no page, is refused.

**The ID of a page, question or choice is never used again,** so the highest one
given is stored too. No history or answer can pass to another. Python and the
database hold the same rule for each change: `stewardship_family_pages_change_v1` of
`family_pages`, and `stewardship_family_questions_change_v1` of `family_questions`,
where a question also keeps its kind. One list of cases tests both.

`stewardship_family_design_v1` compares a campaign's whole values, so it holds what
ties these settings to each other, to the modules and to the Additional information
setting: the boxes' shape, and that the page of "cannot attend Mass" and of each
question is in the form.
It checks them only when one of those changed, so nothing saved earlier refuses
another change. Whether a page has words, only Python checks.

A new setting is locked at go-live unless the database names it as editable. Only
`family_pages` is. So a live question or box keeps its page, but may move within that
page's text. No page with a system part can go, since an order names every built-in
page. An own page that holds "cannot attend Mass" or a question can't go either:
`stewardship_family_design_v1` [refuses it](#form-parts-in-the-text).

**The form** gets the boxes that are off, and the page of "cannot attend Mass" when
it isn't Welcome, and each question with its page and the Family's last answer. With
any of these but the first it also gets the order of the pages, the built-in one too.
A new campaign starts with none of these settings.

### Stored answers

Answers go in the response's answers under one new key, `questions`, by question
ID: `true` for a ticked box, a choice's ID, or the text. A question without an answer
has no key, so an unticked box hasn't either. `questions` is present exactly when the
campaign asks some.

- The server checks each answer against the campaign's questions. The database
  guard checks it again (`stewardship_question_answers_guard_v1`). No refusal
  repeats what the Family wrote.
- The words aren't copied: the response names its configuration version, which
  keeps them for good.

**When a question changes or goes,** only Testing answers can hold it, which
[go-live deletes](../data/spec.md#testing-records-deleted-at-go-live). A reworded
question or choice keeps its ID; a different kind makes a new question.

- A removed question leaves the form and the list. An open form that still asks it
  gets a line, "This form no longer asks “…”, so your answer to it isn't in your
  response.", if the Family answered it.
- **The last Submit wins** for each question that its page asked, also where the
  Family left it unanswered there. A question that the page didn't have keeps the
  answer that another device gave.
- An answer whose choice was removed counts as no answer: the question starts
  empty, and the list says "A choice since removed". An open form gets the
  line "“…” is no longer a choice for “…”, so your answer to it isn't in your
  response.", or `review_required` if the question is mandatory.

### Reports and downloads

One new page,
[**Answers to your questions**](../reports/spec.md#answers-to-your-questions),
lists the latest answers: Family, Family DUID, question, answer, submitted. It
filters by question and answer, with counts, and downloads as CSV, XLSX and PDF
like [Limitations](../reports/spec.md#limitations). Its menu entry is left out
while the campaign has no questions. The Family's page shows the answers on
its [Additional tab](../admin-portal/spec.md#hub-additional-tab). In Testing it
lists the rehearsal's answers, under each question's present words.

- **There is no review:** no stages, decisions, queue or menu count. A request
  that needs action belongs in Additional information, which Staff review.
- **The archive file keeps them,** on a sheet of their own, `parish_answers`:
  from each Family's last submission, under the words it was asked. The
  [format](../campaign-history/spec.md#version-11) defines the sheet as version
  1.1, which only a campaign with questions gets: older files still import, and
  import stores nothing from the sheet. The file's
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
- The list of questions says: "Ask only what you need. Don't ask for ID, bank or
  card numbers, or medical details."

## Delivery slices

Each is delivered alone, in this order, behind the rule for
[a parish that changes nothing](#a-parish-that-changes-nothing), with its help.
Small is about one pull request, medium two or three, large more; a slice's
settings can't be saved until its last one is in.

| Slice | What a parish gets | Migration | Risk | Size |
| --- | --- | --- | --- | --- |
| 1. Order | Re-order the pages. Locked at go-live until slice 2 | None expected | Low: Review, Back and Next, and phones must follow the order | Medium |
| 2. Own pages and form parts | Add, rename, delete and move own pages, also while live; Form part in the editor, for the system's part | One: the content guard; the name `own` in two checks and the rank function; the page list editable while live | Medium: it replaces the guard on every configuration change, and the editor gets its first locked block | Large |
| 3. The three boxes | The switches; "cannot attend Mass" on another page | One, 0278: the response guard refuses a Yes to a box that is off; no deletion of an own page that holds "cannot attend Mass" | Medium: every Submit passes this guard, but the change is small | Medium |
| 4. Own questions | Questions, optional or mandatory, placed in the text; their list and downloads; the archive's sheet | Two: 0279, the response guard again, and no deletion of a page that holds a question; and 0280, the archive file's reading of the answers | High: every Submit passes this guard | Large |

**Then stop.** Questions about each person wait until a parish asks: they are large
and risky (added, moved and deceased people, and which response counts).

**Images** get an issue of their own, small and at any time. One reviewed action
copies each page icon into Hosted files and puts it at the top of that page's text,
below the heading; then the four icon slots go. Nothing changes until then. The
email banner stays, and the addresses in emails already sent keep working.

**Every slice** also answers for:

- **The form's weight.** Its compressed
  [budget](../ui/spec.md#weight-of-family-pages) is nearly used up, so each slice
  reviews a raise.
- **Going back.** An older release refuses a setting or token it doesn't know, so
  once a design is saved a fault is fixed forward.

## Decisions

Decided by the Administrator on December 25, 2026:

1. Build page order, own pages and own questions, then stop.
2. Welcome first, Review and Thank you last, the household's page with the people's.
3. At most five own pages, for the Families' sake.
4. The three "cannot" boxes stay built in, each with a switch, locked at go-live.
5. At most ten questions, with a warning from the fifth. Each is optional at first
   and can be made mandatory until go-live, except a tick box.
6. Staff and Administrators get a list with downloads, without review steps.
7. The answers go into the archive file.
8. After go-live pages may change; questions are locked.
9. Questions and system parts are placed in the text, each at most once.

Told to the Administrator, without objection so far: "cannot attend Mass" may stand
on any page that takes form parts; the other two boxes stay with their choices; and
on and off is a switch, not an edit of a text.
