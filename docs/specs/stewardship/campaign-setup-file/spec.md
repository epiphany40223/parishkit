# Stewardship campaign setup file

A site runs one campaign, and next year's campaign gets a new site
([#527](https://github.com/epiphany40223/parishkit/issues/527)). This
specification fixes the format of the **campaign setup file**, which carries
what an Administrator set up on the old site: the pages, texts, emails,
pictures, colours and campaign settings. The portal calls it **next year's
starting file**.

Status: the old site writes the file. A new site can
[check it, keep it and show what is in it](#a-new-sites-upload),
[create its campaign from it](#creating-the-campaign-from-the-file), and then
[suggest last year's mail schedules and report emails](#suggesting-last-years-schedules-and-report-emails).
The kept file is deleted when the campaign goes live.

The file is for the parish's own next site, but a parish may give it to
another one. Its settings hold nobody's name or address. What the parish typed
or uploaded itself (texts, titles, names, pictures and documents) is in it as
it is, and may name a person or the parish.

## Getting the file

**Download next year's starting file** is in the last row of
[Finish the campaign](../admin-portal/spec.md#finish-the-campaign). It is an
in-memory download
([Downloaded files](../ui-conventions/spec.md#downloaded-files)).

- **Who and when.** Administrators, once the campaign has closed. Before that
  the page and the download give the menu's reason. While a
  [restore is under review](../operations/spec.md#restore) both are
  refused. Access is checked again once the file is made.
- **What is read.** The applied configuration, the names that ParishSoft gives
  the chosen Ministries and funds, and the pictures. Making the file changes
  nothing.
- **One at a time.** Making a file takes some 60 MB in the process that serves
  Families, so a PostgreSQL advisory lock lets one be made at a time. A second
  request gets 409 and is told to try again in a moment.
- **Audit.** Each download records `campaign_setup_file_downloaded` on the
  campaign: `matching_count` (pictures and documents in the file), `count`
  (those that were missing), `file_size` and `file_fingerprint` (the
  [digest](#digest)). It records no text and no name.
- **The row's state.** Look, with when and by whom, once the file is
  downloaded and as long as nothing is missing from it. To do until then,
  again once the digest of the setup differs from that of the last download,
  and while a picture or document is missing now or was missing at the last
  download. The page can't know whether the file was kept.
- **`pk-admin`** saves the same file:
  `pk-admin post finish_campaign --form campaign-setup-file --out FILE`
  (route `campaign_setup_file`, `/admin/campaign/finish/setup-file/`).

## What the row says

The answer to the download is the file itself, so the page says the rest, and
says it before the download too:

- each picture or document that is [left out](#limits), by name. The page
  looks whether each is there with its recorded size, and reads none. Bytes
  that changed are found by the download, so the row says how many after it;
- how many hosted files no text uses, and so are not in the file. Their names
  are on Hosted files and not in the file;
- how many people and addresses the report emails lose;
- **the texts to check next year**: whatever a person typed that holds an email
  address, a telephone number, a date, a year from 1900 to 2099 or a link to
  this site, by the name the portal gives it, with the words found (below).
  That is each text that is not a default, the titles of the parish's own pages,
  the campaign's name, the share options with their short names, the words of the
  parish's own questions
  and their choices, the role names, the No-reminders WorkGroup, the names and
  texts of report emails, and the names of hosted files.

All of these are written as they are. The list is found by pattern in the
visible words and link targets, without placeholders, so what is not listed may
still name somebody, and so may a picture or a document. Each page that shows the
list says that it can miss something, and to read every text once.

**A date** ([#4465](https://github.com/epiphany40223/parishkit/issues/4465)) is, with
or without a year:

- an English month's name, long or short, with a day before or after it, also with
  "th", "st", "nd" or "rd": "February 8", "Feb. 21st", "Feb.21", "8 February";
- numbers with a year, "2/8/26", and "2/8" only after a weekday, "Sunday 2/8".

Not found are "2/8" alone, which is as often a fraction or "24/7", a weekday alone,
and a month in another language. "May", "March" and "Mar" need their capital letter,
since they are words too. A date's own year isn't listed again as a year.

**The words found** stand in brackets after what they are: a date (“February 8”). Each
is said once, at most three of a kind and then "and 2 more", cut to 60 characters. They
are the parish's own words, never a Family's, and each page escapes them.

## Form of the file

One JSON document (RFC 8259) in UTF-8 without a byte-order mark, indented by one
space, ending in one newline. Object keys come in the order given here and
lists in the stated order, so the same setup gives the same bytes but for
`made_by` and `made_on`. The name is `stewardship-campaign-setup-YEAR.json`,
where `YEAR` is `campaign_year` with each run of other characters than ASCII
letters and digits as one hyphen. It never holds the parish's name.

| Key | Value |
| --- | --- |
| `format` | `"stewardship-campaign-setup"` |
| `format_version` | `1` |
| `made_by` | The Stewardship version that wrote it, `"1.57.0"` |
| `made_on` | The day it was made, in the campaign's time zone, `"2054-11-03"` |
| `campaign_year` | The campaign's year as the portal shows it, a string |
| `parish` | [The parish's look](#the-parishs-look) |
| `campaign` | [Campaign settings](#campaign-settings) |
| `texts` | [Texts](#texts) |
| `schedules` | [Schedules and reports](#schedules-and-reports) |
| `reports` | [Schedules and reports](#schedules-and-reports) |
| `pictures` | [Pictures and documents](#pictures-and-documents) |
| `left_out` | [What is left out](#what-is-left-out) |

`tests/stewardship/fixtures/campaign_setup_file.json` is a whole example with
made-up names. It is frozen: a test compares the writer with it byte for byte.

## The parish's look

| Key | Value |
| --- | --- |
| `palette` | The colour palette's code, or null for the default |
| `date_format` | The date format's code, or null for the default |
| `logos` | The picture key of each logo size: `favicon`, `icon`, `menu`, `large` |

The parish's name, website, telephone number, time zone and online giving
address are not in the file: setup asks each site for its own.

## Campaign settings

A key stands for the setting of the same meaning in
[the campaign's configuration](../data/spec.md#campaign) and has
its form there unless the table says otherwise. A setting that the campaign
doesn't have is absent.

| Key | Value | For the new site |
| --- | --- | --- |
| `name`, `year_label` | Strings; `year_label` may be null | Suggested |
| `timezone` | IANA name | Suggested |
| `start_date`, `end_date` | ISO dates | Suggested, a year later |
| `modules` | The modules that are on | Taken |
| `additional_information` | True or false | Taken |
| `families` | The Families rule: `rule`, and for `"advanced"` also `registered`, `family_groups` (each `number` and `name`) and `member_statuses` | Taken; groups compared by number and name |
| `ministries` | The chosen Ministries, each `number` (its ParishSoft DUID) and `name` ([below](#names-from-parishsoft)) | Suggested; compared by number and name |
| `ministry_leader_roles`, `ministry_inactive_roles` | Lists of role names | Taken |
| `reminder_workgroup` | A ParishSoft WorkGroup's name | Suggested |
| `financial` | Null, or `start`, `end`, `comparison_start`, `comparison_end` (ISO dates), `funds` and `comparison_funds` (as `ministries`) | Dates suggested a year later; funds compared by number and name |
| `share_options` | In order, each `label`, `short_label` (or null) and `free_text` | Taken, with new IDs |
| `family_pages` | `order`, and with own pages `own` (each `id` and `title`) and `last_id`. The IDs are kept, because the texts' slots use them | Taken |
| `family_boxes` | The three "cannot" boxes: `off` (those that are off) and `attend_page` (the slot of the page that holds "cannot attend Mass"). Not there while all are on and in their usual places | Taken |
| `family_questions` | The parish's own [questions](../family-page-designer/spec.md#own-questions): `questions` in order (each `id`, `page`, `kind`, `words` and `mandatory`, and for the kind `"choice"` also `choices`, each `id` and `words`, and `last_choice_id`) and `last_id`. The IDs are kept, because the texts name them. Not there if the campaign never had a question | Taken |
| `artwork` | `images` (the picture key of each place that has one) and `hide_banner` (the emails without the banner) | Taken |

Never in the file: `content_versions` and every record's ID, which mean nothing
elsewhere; the retired `talent_options`; `overlap_confirmed`, which a
person confirms for each campaign's own dates; and the
[update settings](../../host-tooling/spec.md#timer-and-policy), which belong to
the server.

The writer names each key that it takes and each that it leaves out. A test
fails for a key of the configuration, also one inside a setting, and for a
section of it, that is in neither list.

A site can write a file only once its campaign has closed. Until a released site
can have done so, an added key joins version 1; after that, it needs a new
version.

### Names from ParishSoft

`name` of a Ministry or fund is ParishSoft's name with control characters and
surplus spaces removed, as the portal shows it. For one that ParishSoft no
longer sends it is the last name that the site knew. A blank name is written
`Ministry NUMBER` or `Fund NUMBER`, and null means that the site never knew
one. A Family group's `name` is the one that the campaign stored.

## Texts

One entry for each saved text: the Family pages in the order that Pages and
emails lists them, the parish's own pages by ID, the confirmation email, then
the invitations and the reminders, each in the order they were written.

| Key | Value |
| --- | --- |
| `key` | Unique: `page.SLOT`, `email.confirmation`, `email.initial.N` or `email.reminder.N`, with `N` from 1 |
| `kind`, `slot` | As in [content records](../data/spec.md#content-and-email-templates); an own page's slot is `own_ID` |
| `removed` | True when this campaign could show the page but its text was taken away. The entry then ends here, and the new site has no text there either: the Closing page is skipped this way |
| `default` | True when the text is still a built-in default, of this release or an [earlier one](../data/spec.md#content-and-email-templates). The entry then ends here, and the new site uses its own release's default |
| `subject` | An email's subject; null for a page |
| `html`, `text` | The two bodies, with their placeholders |

- A page without an entry has no text and belongs to a module, or to Additional
  information, that is off. If the new campaign turns it on, the page gets its
  default. Without an entry for the confirmation email, receipts used the
  built-in text, and the new site's default stands.
- A page text that is saved but that the campaign doesn't use is not in the
  file, as no Family sees it.
- A raw link to one of the site's [hosted files](../hosted-files/spec.md) is
  written as its `{{ file.SLUG }}` placeholder, because the address ends with
  the site. A link to a file that isn't there stays as it is.
- The retired closing note is folded into the confirmation email, as that
  email's editor does.
- The texts of retired emails that nothing sends are not in the file.

## Schedules and reports

`schedules` has the invitations and reminders by date and time, each with
`kind` (`initial` or `reminder`), `date`, `time` and `text`, the `key` of the
email it sends. The dates are this year's: a new site suggests them moved to
its own campaign. That some reminders came from one repeating rule is not kept.

`reports` has the [report emails](../report-emails/spec.md#stored-form) by
name, each with `name`, `subject`, `intro_html`, `intro_text`, `recipients`,
`schedule`, `as_of`, `slot_basis`, `content_required` and `blocks` (each
`block`, `version` and `options`; an option is a yes or no, a number, a text, null or a
short list of texts, such as the chosen charts). `recipients` lists only the groups
`administrators` and `staff`. Users and addresses are left out and counted; a
report with neither group goes to `administrators`. Skipped days and pauses are
this year's and are left out. An introduction can't use a file's placeholder, so a
raw link in one stays as it is. It stops working with the site, the row lists it
as a link to this site, and its document counts as one that no text uses.

## Pictures and documents

In the order logos, campaign images, then the hosted files that a text uses, by
slug. Each has:

| Key | Value |
| --- | --- |
| `key` | `logo.SIZE`, `artwork.PLACE` or `file.SLUG`, as the settings and placeholders name it |
| `name` | A hosted file's original name; null for a logo or campaign image |
| `kind` | `png` for a logo or campaign image; a hosted file's [kind](../hosted-files/spec.md#accepted-types-and-validation) |
| `width`, `height` | In pixels; null for a document |
| `size`, `sha256` | Of the decoded bytes; the digest in lower-case hexadecimal |
| `data` | The bytes in Base64 (RFC 4648, section 4, with padding) |

A picture is written only if its stored bytes match its receipt.

## Limits

Pictures and documents take at most 20 MiB together before Base64, and the file
at most 28 MiB, so long texts leave the pictures less. When something doesn't
fit, documents are left out first, the largest before the others, and then the
pictures in texts. Logos, campaign images and texts are always in the file. A
picture whose bytes are missing or don't match is left out too, and the file is
still made.

## What is left out

| Key | Value |
| --- | --- |
| `pictures` | Each `key` that isn't in `pictures` although a setting or text names it, with `name`, `size` (null when unknown) and `reason`: `no_room` or `missing` |
| `report_recipients` | Each report that lost people or addresses: `report` (its name) and `count` |

Families, answers, codes, users, sign-in rules, connections, credentials, the
ParishSoft refresh times and the campaign's history are never in the file and
are not listed.

## Digest

The digest in the audit event is not in the file. It is the SHA-256 of the
setup alone: every key but `made_by` and `made_on`, and each picture by its
`key`, `name` and `sha256`, before anything is left out for its size. The page
can therefore work it out without reading a picture. It differs when a new
download would set up something else. `left_out` is not part of it, so another
person who gets a report email changes the file and not the digest. Another release that changes
the writer, or a default text, may change it as well; the row then asks for a
download too many.

## Rules for a reader

- **Every later release reads version 1**, and each version after it. The
  frozen example of a version stays, and a test reads it. A `format_version`
  that is newer than the release knows is refused, saying that a newer
  Stewardship made the file.
- Refuse a file over 28 MiB before parsing it, one with more than 4 MiB beside
  its pictures, one whose `format` it doesn't know, one with a duplicate or
  missing key or a value of the wrong type, one whose keys don't fit each other
  (a schedule's `text`, a text's `key`), and one whose Base64, `size` or `sha256`
  is wrong. A refusal is in fixed words, and nothing of the file is logged.
- List an unknown key by its name and never take it over: a later release may
  have added it without a new version.
- Trust nothing: a file may come from another parish and may have been
  edited. Each value passes the same validation as one typed into the portal,
  HTML the same sanitizing, and a picture the same decoding and re-encoding as
  an upload. An image whose size isn't the stated one, or is more than any site
  stores, isn't decoded. HTML with more than 100 tags that no stored text has
  isn't sanitized. HTML with more than 100 tags open at once, or that sanitizing
  makes longer than a text may be, refuses the file: no site wrote it, and each
  such text would cost the sanitizer seconds.
- A value of the right type that this release refuses doesn't refuse the file: it
  may have been right when the file was made. Examples are a palette, a date
  format, a picture's place, a text's slot, a placeholder, or a report's block or
  its version. Take the default, or leave that part out, and name it to the
  person. An own page whose text is refused goes with it, as it has no default.
- A module that this release lacks takes its Ministries, or its funds and share
  options, along. All of them are named.
- A question goes with its page: an own page that is left out, a page whose module
  is missing, or a Closing page without words. "Cannot attend Mass" then goes back
  to Welcome. A text that places a question or box that isn't on its page loses
  that place and keeps its words. All of them are named, a question by its words.
- If any logo size isn't there, the new site keeps its own logos.
- Each schedule is checked by itself. The rules that take several together (one
  invitation, before every reminder, no two at one time) are those of saving the
  schedules on the new site.
- `removed` and `default` texts are as [Texts](#texts) says. Never add a default
  for a page that is marked `removed`.
- Every picture key that a setting names, and every `{{ file.SLUG }}` in a
  text, is in `pictures` or in `left_out.pictures`, or the site that wrote it
  didn't have the file either. A text loses the links to a file that isn't there
  and keeps their words. The person is told which file and which texts, and that
  the links stay if the file is uploaded to Hosted files under its placeholder
  name and the page of the setup file opened again.
- Match a Ministry, fund or Family group only when both number and name are the
  same in the new site's ParishSoft, with ParishSoft's name cleaned
  [as the writer did](#names-from-parishsoft); show the others for a person to
  choose. Show too what ParishSoft has and the file doesn't. The file can't say
  which of those are new, since it names only what was chosen.
- Never apply a date without asking.
- Show what `left_out` says, so that a person can add it.

## A new site's upload

On a site without a campaign,
[Create the campaign](../admin-portal/spec.md#create-the-campaign) first asks how
to start. **Start from last year's file** takes the file, and **Check this file**
opens **Starting file from last year** (`/admin/campaign/first/file/`), the page
that says what is in it. While that way is chosen and no file is kept, the campaign can't
be created: a site has one campaign, so a fresh one would be for good. The page holds the
button with the reason, and the server refuses the form, since the two choices belong to
the campaign's form and are sent with it, also without a script. The file is sent to `/admin/campaign/first/file/uploads/`,
and Start fresh on that page posts to `/admin/campaign/first/file/removal/`.

- **The next step.** The page of a kept file has one primary button, **Use this
  file**, which opens Create the campaign. While ParishSoft's data isn't loaded, or
  campaign work holds the creation, it is unavailable with the reason
  ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)). Beside it are
  **Choose another file**, the last panel of the same page, and Start fresh.
- **Who and when.** Administrators, while Create the campaign admits the first
  campaign. The page of a kept file, and Start fresh on it, also work while
  ParishSoft's data isn't loaded or campaign work holds the creation.
- **What is kept.** One file at most, as its bytes, with its name, SHA-256, version,
  and who uploaded it and when
  ([`CampaignSetupUpload`](../data/spec.md#campaign)). What the check found is not
  stored: each load of the page reads the bytes again, so it follows today's rules
  and today's ParishSoft. Another file takes the kept one's place, and a refused one
  leaves it.
- **Which file is meant.** The version starts again at 1 when a file is kept after
  one was forgotten. So whatever acts on the kept file that a person saw compares its
  version and its SHA-256 together, never the version alone: Start fresh does, and so
  does each step of creating the campaign from the file.
- **Once a campaign was created from the file** the same address shows what is left to
  do, to read only, with the file's name and year: **Please check**, **Not suggested from
  last year** (the [list](#suggesting-last-years-schedules-and-report-emails) of Dates
  and mail schedules) and **Not taken over**. The lists are made from the file on each
  load, so a line stays when its text is changed, and the page says so. Nothing can be
  uploaded, chosen or forgotten there.
- **Go live's Check step recalls the list**: its [summary](../admin-portal/spec.md#go-live-page)
  says how many things are under Please check, with a link to the page, while there are
  any. That holds nothing up.
- **Its links.** Pages and emails and Dates and mail schedules link it while it has
  something to say; that, and how many things there are to check, is worked out once for
  a kept file in each web process. It is a sub-page of the wizard step that it was
  opened from: the link says which of the two by a fixed word (`?from=schedules`),
  never by an address. From Dates
  and mail schedules it opens a new tab, which discards nothing
  ([rule 6](../ui-conventions/spec.md#wizards)): in the same tab, coming back would set
  every tick again.
  If the campaign was made by hand, the page is refused as before.
- **Going live deletes the kept file**, in the transaction that confirms Production, and
  records `campaign_setup_file_discarded`. Nothing reads it any more, and each backup
  would carry it. Going live never waits for it or fails because of it: a row that
  another session holds is left alone, and a deletion that the database refuses is
  undone by itself and logged. Such a file stays, and no page shows it while the campaign
  isn't a draft. Only a lost connection stops going live, since
  [nothing is stored then](../architecture/spec.md#lost-transactions). If a planned
  go-live is withdrawn, a file that stayed is shown again, and the next go-live deletes
  it. Nothing else deletes a campaign
  ([data](../data/spec.md#campaign)), so there is no other time.
- **Copies.** Backups made before going live hold the file until
  [retention](../../../guides/stewardship-backup-runbook.md#retention) removes them. A
  restore of one brings the file back with its draft, and going live deletes it again.
  The archive workbook never has it.
- **Limits.** The upload is the third route with a larger body: the proxy admits
  29 MiB there, and the view 28 MiB for the file. The view refuses the token, the
  role, the site's state and the `Content-Length` before it reads the body.
- **Time.** Every body that is read has 30 seconds to arrive. On this route alone each
  200,000 bytes that arrived add a second, so the largest file may take three minutes
  and needs an upload speed of about 1.6 Mbit/s. (The proxy's server-wide limit caps
  every route, so it is 185 seconds, and the other routes get their 30 seconds one by
  one.) The proxy doesn't know who sends. That is
  acceptable: a slower sender is cut off after 30 seconds as on any route, the size
  bounds the rest, and the view refuses a stranger before the body.
- **A cut-off upload** is said at the file field ("The file didn't arrive whole."),
  with the file still chosen. The page script says it, as an answer rarely arrives
  then. It isn't recorded as a refused file.
- **One at a time.** Two advisory locks let one file be sent and one be read at a
  time on the whole site. A second upload gets 503, "Another starting file is being
  checked right now.", and keeps the file chosen. The page of a kept file waits up to
  five seconds, and only while another file is read, not while one is sent. After that
  it says that the file is kept and to open the page again, and is no error.
- **A refused file** is the file field's error on the same panel, in the reader's
  fixed words. A kept file that a later release no longer accepts is said on its page
  in words of its own, since it isn't damaged.
- **The page** shows, in this order: whether the file can be used, **Please check**
  (each text or name that holds something from last year, a picture without a
  description, a report email whose groups are gone, and the No-reminders WorkGroup),
  **Not taken over**, **Compared with
  ParishSoft**, **What comes along**, the campaign settings as they were last year,
  and colors, dates and logos beside this site's. Nothing under Please check holds
  anybody up. With or without a list the page says that the site can't find everything.
- **Everything is named.** Each setting that comes along is in one of the two lists,
  the logos are in the table of the look, as they come only if chosen, and Families in this campaign, which can't change once the campaign is created, is
  marked so. A long list shows 20 things, and "And N more" opens the others. Without
  ParishSoft data the page never says that there is nothing to check: it says that
  the file isn't compared yet, and gives last year's numbers of Ministries and funds.
- **Its words are a stranger's.** Each is escaped, and a text is named but never
  drawn.
- **Start fresh** on that page asks first, then deletes the kept file. The question,
  and the choice on Create the campaign, say that the file can't be used any more once
  the campaign is created.
- **Check this file asks first** while the campaign's own form holds typing, since the
  file then fills that form in: the question of a link out of a changed form, in words
  for a file (`campaign-start-v1.js`). A refused file leaves what was typed.
- **Audit.** `campaign_setup_file_checked` (`file_size`, `file_fingerprint`,
  `matching_count` for the things to check and `count` for those left out),
  `campaign_setup_file_refused` (`review_reason`, the reader's code) and
  `campaign_setup_file_discarded`. Here the fingerprint is that of the whole file.
  No name or word of the file is recorded, logged or put in an address.

## Creating the campaign from the file

While a file is kept, [Create the campaign](../admin-portal/spec.md#create-the-campaign)
draws its form filled in from it, and a panel that says so in place of the two choices.
One creation, with its review and Apply, does the rest
(`campaign_setup_create`). Without a kept file nothing differs from a fresh start.

**What the form opens with.** Each value is the person's to change, and the server's
checks are those of any new campaign.

| Setting | First value |
| --- | --- |
| Start and end date | Last year's, 364 days later, so a Sunday stays a Sunday. A start that would be past is empty, and the panel says so; the rest still moves on. Once the end would be past too, no date, year label or period is filled in: such a file is older than a year, and the panel says that the name is still last year's, as it is without a label |
| Stewardship year label, name | If the label is a plain year, the next one, also where the name holds it. Otherwise the label is empty, the name is last year's, and the panel says so |
| Time zone | Last year's, instead of the browser's |
| Commitment and comparison period | The year that follows last year's, day for day, so none is left out |
| Ministries, funds, Family groups | Ticked where number and name are the same in ParishSoft now. The panel names the others, with "(no longer in ParishSoft)" where neither the number nor the name is there, or for a fund "(no longer in ParishSoft, or inactive there)", and says how many Ministries and funds last year's campaign didn't choose |
| Families, modules, Ministry leader roles, roles that count as active, Additional information | As last year |

**What it asks as well.** Neither is taken over in silence:

- **Colors, dates and logos.** Colors and date format are asked if they differ and this
  release has last year's; logos whenever the file has them, without comparing the
  pictures. Both sites' are drawn side by side and this site's own is chosen, since the
  look is the whole site's. Last year's logo is drawn from the kept file (`/admin/campaign/first/file/logo.png`),
  encoded again and never stored by a browser.
- **The No-reminders WorkGroup**, under the Families and not ticked, because last year's
  Families may still be in it.

A link that leaves the form asks first once something in it was changed, since the file
fills it in anew. For the same reason a browser may not restore this form's fields on
Back (`autocomplete="off"`): it would put those of the fresh form that had the same
address, mostly empty, over what the file filled in
([#4465](https://github.com/epiphany40223/parishkit/issues/4465)). A fresh form gets
its typing back as before.

**What comes along unasked** is what the check page lists: the texts, the share options
with new IDs, the order of the pages, the parish's own pages and questions, the boxes
that are off and the campaign images. It is fitted to the modules chosen: a page whose
module is off goes with its questions, and the review names them. A page that the file
doesn't have gets the default text, and one marked `removed` gets none. A text that
Pages and emails would refuse to save, for example with the Family code in a picture's
description or a document as a picture, is not taken over: the default text takes its
place, and Not taken over says why. Share options go with Financial stewardship. An
undescribed picture comes along: it is under Please check, and Pages and emails asks for the
description when the text is edited.

**Order of emails.** Emails written in one change are ordered by their record IDs, so
the ID of an invitation or reminder starts with its number in the file.

**The review** is Create the campaign's confirmation. It also says how many pages and
emails come from the file, which parts of the look the whole site gets, and what the
choices leave out. One change may hold 100 operations: a file with more texts than
that is refused in words. The change is too large to sign, so the preview signs what it
is made from (the file's version and SHA-256, the campaign's values, the chosen look and
the new campaign's ID) and the SHA-256 of the result. Apply reads the kept bytes again
and makes the change again. If another file is kept, or the result differs, for example
because a hosted file took a name meanwhile, the page is out of date
([UI-R-004](../../ui-conventions/spec.md#pages-and-navigation)) and nothing is created.
Pressing Apply twice gives the first press's request.

**Hosted files.** One that this site has under the same placeholder name with the same
bytes is used as it is. One with the same name and other bytes stays, and the file's gets
a free name, which its texts then use. If the library has no room for them all, the form
says so.

**All or nothing.** The parish's look, the campaign, its texts and pictures are one
configuration request. The logos and campaign images are staged as an upload of them is,
and scrubbed if the request is refused. The hosted files are rows of the request's own
transaction, and their bytes are removed if it is rolled back. So a refusal at any point
leaves no campaign, request, hosted file or picture, and the kept file can be used again.
That holds until the request is recorded. If installing it fails afterwards, for example
because another Administrator's change came first, the hosted files stay in Hosted files
and the staged pictures go when they expire. The next try uses the same hosted files.

## Suggesting last year's schedules and report emails

A campaign that was created from the kept file gets last year's on
[Dates and mail schedules](../admin-portal/spec.md#create-the-campaign) in place of the
usual suggestions, under the same conditions: in the campaign wizard, while no schedule
is saved. Nothing is stored and nothing is sent until the person presses **Add these
schedules and continue** (`campaign_setup_mailings`). The site knows such a campaign by
the ID of its first Confirmation email, which only this creation gives.

- **Days from the start.** Each date keeps its distance in days from the campaign's
  first day, so it follows a start that is changed before the schedules are added. The
  time of day stays, in the campaign's time zone.
- **Schedules.** The invitation and every reminder, each with the text that came along
  with it, also after that text was edited. An invitation written since the campaign was
  created, such as a correction made on a schedule that was deleted again, is sent in
  place of last year's ([#4189](https://github.com/epiphany40223/parishkit/issues/4189)).
  A reminder corrected that way is suggested with last year's text, because nothing says
  which of several reminders a new one corrects. One is not suggested if it falls outside the
  campaign, isn't after the invitation, shares its moment with another, or its email is
  gone. At most 80 are suggested, the earliest: one save is one change of at most 100
  operations, and 20 are kept for report emails. Without an invitation to suggest, or if
  this release refuses the file, the usual set stands, and the page says why. Once the
  invitation's time has passed nothing is suggested, as always, and the page says so.
- **Report emails.** Each is a row with a tick, its schedule in words, recipients and
  blocks. It has its time, so there is no time field; the row says so when it sends after
  the last day. The dates of a one-time send, and calendar days as bounds, move as the
  schedules do. A chosen chart that needs Financial stewardship is left out of a
  campaign without it, and so is a block or a report that shows nothing else. A report
  is not suggested if a report of the campaign has its name, or if
  its last send would be in the past. If the file has none to suggest, Daily and Weekly
  report are offered as usual. Recipients are groups alone, and no paused or skipped send
  comes along.
- **What isn't suggested** is listed under the tables as **Not suggested from last
  year**, each with the reason, together with what the reader leaves out of schedules and
  reports, such as a block that this release doesn't have. The page asks to add the
  suggestions first, since saving any schedule ends them. The list stays on the
  [file's own page](#a-new-sites-upload).
- **The save** works everything out again and is refused if the page is out of date. A
  one-time send is signed with it, so it is refused once its time has passed.

## Rejected alternatives

- **Deleting the kept file when the schedules are saved.** Its list of what to check is
  needed until the campaign goes live.
- **Storing that list with the campaign.** It would be a second copy that later rules
  don't reach; reading the file again gives it.
- **Moving dates by whole weeks or to the same date.** The start is moved by whole weeks
  already, and a person may change it: only the distance from it means the same.
- **Applying the look with the campaign.** It is the whole site's, and a new site has
  just chosen its own in setup.
- **Signing the whole change.** Texts and own pages go past what a form field may hold.
- **Several requests, one for each kind of thing.** A site would be left with half of
  last year if one was refused.

- **Storing what the check found.** An update or a refresh from ParishSoft would
  make it wrong, and the bytes would have to stay anyway for the pictures.

- **The backup.** It carries every Family's answers and the site's secrets, and
  restoring it brings back the old campaign.
- **The configuration file itself.** It holds sign-in rules, connections, IDs
  and addresses, and its schema changes with each release.
- **A ZIP archive.** One JSON document needs no unpacking rules, can be read in
  any editor, and compares by its bytes. Base64 costs a third more, within the
  limit.
- **Copying everything except a list of secrets.** A new setting would then
  leave the site before anybody had decided about it.
- **Changing or removing names in the texts.** No rule finds them all, and a
  text changed by a rule is no longer what the parish wrote.
