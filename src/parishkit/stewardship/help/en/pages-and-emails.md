---
title: Pages and emails
audience: staff
group: page
summary: Write the Family pages and the emails, and send yourself a test.
pages: [content_catalog, content_edit, content_revision, content_delete, content_page_add#own, content_page_order, campaign_mail#test, campaign_mail_families#chosen]
roles: [administrator]
phase: before
covers:
  - src/parishkit/stewardship/accounts/content_tabs.py
  - src/parishkit/stewardship/accounts/templates/stewardship/content-emails.html
  - src/parishkit/stewardship/accounts/templates/stewardship/content-outside.html
  - src/parishkit/stewardship/accounts/templates/stewardship/own-page-add.html
  - src/parishkit/stewardship/accounts/templates/stewardship/own-page-rename.html
  - src/parishkit/stewardship/accounts/templates/stewardship/page-order-boxes.html
  - src/parishkit/stewardship/accounts/templates/stewardship/page-order-list.html
  - src/parishkit/stewardship/accounts/templates/stewardship/page-question-row.html
  - src/parishkit/stewardship/accounts/templates/stewardship/page-questions.html
  - src/parishkit/stewardship/accounts/templates/stewardship/page-text.html
  - src/parishkit/stewardship/accounts/templates/stewardship/text-state.html
---

Every Family page and email starts with default text. You can change any of
them, or reset one to its default text, but you don't have to. Each Family
page, and the confirmation email, has one current text.

If the campaign was created from [last year's file](help:campaign-settings#from-file),
**See what to check in last year's file** opens a list of what may still say something
from last year, and of what didn't come along. The link is there until the campaign goes
live, if there is anything to see.

## Edit a page or email {#edit}

Pages and emails has three tabs:

- **Family form**: the pages a Family opens after signing in. Choose a page's text.
- **Outside the form**: the texts for sign-in, and for before and after the
  campaign, with when Families see each one. Choose a text.
- **Emails**: the invitations, the reminders and the confirmation email, with when
  each is sent. Choose Edit in the Actions column. **Add an invitation** and **Add a
  reminder** start a new one.

Choose
**Preview changes** to see a fictional sample, with sample links that open
nothing, then choose Apply.
Text you haven't applied is gone when you leave the page and come back, also with
the browser's Back, so apply it first.

Apply saves a new copy and keeps the old one, so a past campaign still shows
the text it used, and you can
[read and copy the old text](help:campaign-settings#history). Schedules that send
the email switch to the new text.
Families who already got it don't get it again, and a
[stopped send](help:mail-queue#stop) stays stopped.

The change waits while an email it affects is still being sent, or is marked
[Not sure it arrived](help:glossary#not-sure).
[Change status](help:change-status) says so. If you correct the
email again before it is applied, the second correction
[fails](help:change-status#earlier); its review says so.

If the email's send time has passed, the new text goes out to every Family
still owed it, such as one whose email failed. The review says so, and when:
usually right after you apply it. If it goes out right after, the button is
Apply and send. It can't be recalled.

A reminder doesn't go to a Family that a later reminder has reached, or may
have.

In the campaign wizard, Save and go back saves instead. To see an email
filled in with sample data there, use
[Preview and test email](help:pages-and-emails#test).

**Reset to the default text** fills in the default, asking first if you have
typed something. Nothing changes until you apply it.

An update can bring better default texts. Your campaign's pages and emails keep
the text they have, also those you never changed. To get the newer text, choose Reset to
the default text there.

To take an email away, choose Delete this email at the end of its page; on a
Family page it is Remove this page's text. You see what goes before anything
changes. An email that a mail schedule sends can't be deleted until the
schedule sends another.

The Closing page and your own pages always need a text. To take one of them away,
delete the page on the Family form tab.

On the Emails tab, an email no schedule sends has Delete in its Actions
column too, or tick several and choose **Delete selected**. Either asks first,
and deletes nothing if any chosen email is now sent by a schedule.

## Change the order of the pages {#order}

**Family form** lists the pages a Family opens after signing in, in order. You can
move them until the campaign has ended, also while it is live:

1. Choose a page's new place in its **Position** menu, or drag its handle. Welcome
   is always first, Review and submit next to last and Thank you last. Family
   information and people is one row: the household's page, then a page for each
   person.
2. Choose **Save**, check the order now and after, then choose Apply.

**Use the usual order** puts the pages back as they were at first; choose Save to
keep it. If you choose a link or another tab before you save, the page asks first, so no change is
lost.

The list has only the pages that Families see. A page marked Required is in every
form, or a choice in Campaign settings asks for it; choose the "i" beside the word
to see which. Those choices lock when the campaign is scheduled or goes live.

A page whose choice is off stands under the list, as **Switched off in Campaign
settings**, and keeps its place and its text. Until those choices lock, its line has a link to
Campaign settings, where you can switch it on.

To take the Closing page out, choose the trash can in its row. The page can't be
restored, but you can still
[read and copy its words](help:campaign-settings#history). If you want such a page later,
[add one of your own](help:pages-and-emails#own).

Review and submit shows a Family's answers in the same order. A Family with the
form open keeps the order it has, and can still submit; the new order shows the
next time it opens the form.

## Add a page of your own {#own}

You can add up to five pages, such as one about a building project. Every Family
has to open each of them, every time it fills in the form: that is one more press
of Next for each page. So add one only for what every Family should read.

1. At the top right of the Family form tab, choose **Add a page**.
2. Type its title, then its text. You have all the tools of
   [the other pages](help:pages-and-emails#write): headings, lists, images, links
   and buttons.
3. Choose **Review the page**, check it, then choose Add the page. Nothing is saved
   before that.
4. The new page is the last one before Review and submit. Move it if it belongs
   elsewhere. Choose its text in the list to change it later.

A title is plain words, up to 100 characters, and can't be another page's title.

In the Actions column, **Rename** changes the title of one of your pages, and the
trash can deletes it with its text. A deleted page can't be restored,
but you can still [read and copy its words](help:campaign-settings#history). The
other pages can't be renamed, and only the Closing page can be deleted. Your own
page always needs a text.

The page that holds [“Cannot attend Mass”](help:pages-and-emails#boxes) can't be
deleted. Its row says Required; choose another page for that box first, or switch it
off.
Nor can a page that holds [a question of yours](help:pages-and-emails#questions): move
or delete the question first.

Rename and Delete wait while a change on the tab isn't saved. Choose Save, or put it
back. All this works while the campaign is live; a Family with the form open keeps the
pages it has.

## Choose the “cannot” boxes {#boxes}

With these boxes a Family says on its form that something isn't possible, such as
coming to Mass. Under the pages, the Family form tab has a panel for the three:

- “Cannot attend Mass”: for the whole household, on the Welcome page at first.
- “Cannot participate in Ministries”: for one person, above their Ministries. It is
  there only if the campaign asks about Ministries.
- “Cannot contribute financially”: with the pledge, if the campaign asks for one.

To take a box off the form, untick it, choose **Save**, check the review, then choose
Save. While the second box is off, nobody can skip the question about Ministries. While the third is off, each Family has to fill in a pledge; 0 is allowed.

If one of your texts mentions a box that is now off, edit that text after you save.

To put “Cannot attend Mass” on another page, choose it in the **Page** menu, then
Save. The menu has the pages that every Family sees.

The box stands at the end of its new page. To place it within the text, use
[Form part](help:pages-and-emails#parts) in that page's editor. If the old page's text
had a place for it, the box is also taken out there. The words stay: if they mention
the box, edit them after you save.

While “Cannot attend Mass” is on a page, that page stays in the form: it can't be
deleted, and Campaign settings doesn't let you switch off what asks for it.

The boxes lock when the campaign is scheduled or goes live. The next campaign starts
with all three on. While it is locked, you can still move the page that holds “Cannot
attend Mass” and edit its text.

If a Family ticked a box in Testing that is now off, that answer stays in the reports
until the Family submits again. Going live deletes all Testing answers.

The site's public Privacy policy names only the boxes that are on, so it changes too
when you switch one.

## Ask questions of your own {#questions}

You can ask every Family up to ten questions. Each one makes the form longer for every
Family, so ask only what the parish will use. Don't ask for ID, bank or card numbers, or
medical details.

1. On the Family form tab, under the “cannot” boxes, choose **Add a question**.
2. Type the question, and choose its page. The menu has the pages that every Family sees.
3. Choose its kind:
   - **Choose one**: type two to ten choices, such as Yes and No.
   - **Tick box**: the Family ticks it or not. An unticked box can't tell No from “didn't
     answer”, so use Choose one if you need to know.
   - **Short answer**: the Family writes up to 500 characters.
4. Tick **Mandatory** if no Family may go on without an answer. Staff who fill in the
   form for a Family must answer it too. A tick box can't be mandatory.
5. Add the other questions, then choose **Save**. The review shows them as a Family sees
   them. Choose Save there.

To change a question, choose **Edit** in its row. To move a question or a choice, choose
its new place in the Position menu, or drag its handle. The trash can removes it, and
Save deletes it. A question's kind can't change: delete the question and add a new one.

A question stands at the end of its page. To place it within the text, save it, then use
[Form part](help:pages-and-emails#parts) in that page's editor. When you move or delete
a question, it also leaves the old page's text. The words there stay: if they mention the
question, edit them after you save.

While a question is on a page, that page stays in the form: it can't be deleted, and
Campaign settings doesn't let you switch off what asks for it.

The questions lock when the campaign is scheduled or goes live. If you find a mistake
after that, add a sentence that corrects it to the text of its page, which you can
still edit.

Until the campaign starts, you can also correct the question itself: choose **Cancel
go-live** on [Production activation](page:production_progress), correct it, then go
live again, with a new test email.
[A scheduled campaign](help:production-activation#scheduled) says what cancelling
does.

Going live deletes the answers given in Testing.
[Next year's starting file](help:finish-the-campaign#starting-file) has the questions,
without any answers.

Administrators and Staff see the answers under
[Answers to your questions](help:answers-to-your-questions); Ministry leaders don't. The
campaign's [archive file](help:after-the-campaign#keep) holds them too. The site's public Privacy
policy says all this while you ask a question.

## Write the text {#write}

The white sheet looks like the email or page Families get. Type in it, and use
the buttons above it:

- Bold, Italic, Heading, Small heading and the two lists act on the words or
  lines you choose. Choose the same button again to take it off.
- Undo takes back your last change, and Redo puts it back.
- **Placeholder** lists what can be filled in for each Family, such as their
  name, and puts your choice where you were typing. It looks like
  family_name inside double braces.

The green button in an invitation or reminder is a link to that Family's own
form. You can change its words, but not where it goes. If it is lost, choose
**Placeholder**, then Button to the Family's form. Must include, under the
text, shows whether an invitation or reminder still has the Family's link and
code.

If Preview changes finds a mistake, the message at the top says which
placeholder is wrong and what you probably meant. Choose the message to go to
it.

A few email programs show only plain text. The Plain-text version under the
text is made for you; untick its box to write your own. Changes to the email text
then no longer reach it, and the message after you save says so. Make the same
change in your plain text, or tick its box again to replace yours.

HTML source is for someone who knows HTML: you need it only to write HTML of
your own.

These keys work too, with Ctrl (Command on a Mac): B for Bold, I for Italic,
K for Link, Z for Undo, Shift and Z for Redo, Shift and 8 for a bulleted list, and Shift
and 7 for a numbered list.

You can edit once the campaign is live, but not while go-live or other
campaign work is running.

If a message says "This text or other settings changed in another tab or session",
somebody saved another change after you opened the page. Copy your text first,
because reloading the page discards it. Then reload the page and make your change
again.

A user or Ministry leader added meanwhile doesn't matter: go on with your text.

## Place the form's own part {#parts}

Some texts share their page with a part that the form draws itself: Family information
has the household's details, Financial stewardship the pledge, and Additional
information its box to write in. “Cannot attend Mass” is a part of Welcome, or of
[the page you chose](help:pages-and-emails#boxes). Each of
[your own questions](help:pages-and-emails#questions) is a part of its page.

A part stands after your text, and the editor shows a picture of it under the sheet.

To write above and below it, select a place in the text and choose **Form part**.
The part goes there, on a line of its own. Choose Form part again elsewhere to move
it. To send it back to the end, choose the picture and press Delete. A Family always
has the part, wherever it stands.

A page with more than one part has a button for each, with its name. A question's is
its first words.

While “Cannot attend Mass” is switched off, no Family sees it. Its place in a text
stays, so it is back there when you switch it on.

The picture is only a sample. Each Family sees its own details there.

## What a placeholder holds {#placeholders}

In the HTML source, a placeholder is its name inside double braces. Choose
one from **Placeholder**, which puts in its name; only the ones it offers for
this page or email work. A placeholder names the same people in an email and
on a page:

- Heads of household, `head_salutation`: the household's heads, such as Alex
  and Sam Sample. Its older name, `family_member_names`, still works.
- Everyone in the Family, `all_family_member_names`: every active Member,
  such as Alex, Sam and Jordan Sample.
- Family name, `family_name`: the household's name.

A hosted file's link is its placeholder too, such as `file.parish-map`
inside double braces. Copy it from [Hosted files](page:hosted_files).

## Add an image {#images}

1. Select where the image goes in the text, then choose **Image** above it.
2. Choose one of the images in [Hosted files](page:hosted_files), or
   **Upload an image**. Anyone with its link can open it, so never upload
   anything private. An uploaded image stays in Hosted files even if you cancel.
3. Describe the image, or tick that it's only decoration. Many email programs
   hide images until the reader allows them, and Families then see the
   description instead. Put anything they must know in the text too.
4. Choose Small, Medium or Full width, then **Insert image**. It shrinks to fit
   a phone.

To change or remove an image, choose it in the text. To move one, remove it and
insert it in the new place.

An iPhone saves photos as HEIC, which isn't accepted. On a Mac, open the photo
in Preview and choose File, then Export, then JPEG. Or, for new photos, set the
iPhone's Settings, Camera, Formats to Most Compatible.

In the plain-text version an image is written as its description, such as
[Image: Lunch at the parish picnic]. Report emails can't hold images.

## Add a link {#links}

1. Choose the words in the text that will be the link, then choose **Link**
   above it. With no words chosen, it asks for them. Say where the link goes,
   such as "sign up for the picnic", not "click here".
2. Choose where it goes:
   - **Web address** or **Email address**: type it.
   - **Hosted file**: choose one of the [Hosted files](page:hosted_files). To
     link to a new file, upload it there first. Files with the same name are
     shown with their placeholder names too.
   - **Online giving page** or **Parish website**: the address in
     [Parish settings](page:parish_settings). If it changes there, the link
     follows. Without a giving page, the link goes to the website.
   - **Sign-in page**, in an email to Families: this site's page that asks for
     the Family's code.
3. Choose **Add link**.

To change or remove a link, select a place in its words, then choose **Link**.

To make an image a link, choose the image, then Cancel, then **Link**. Its
description must say where the link goes, since screen readers say it.

A Family's own link comes from **Placeholder**, not from Link. The plain-text
version writes a link as its words and its address.

## Add a button {#buttons}

A button stands on a line of its own, in an email or on a page, and leads
wherever a link can.

1. Select a place in the text, then choose **Button** above it. The button goes
   after that paragraph, heading or list. If you choose words first, they move
   onto the button. If you then type other words for it, the text keeps the
   ones you chose.
2. Type the **Words on the button**. It helps to say where it goes, such as
   "Give online". Don't use a web or email address as the words: a long one
   makes the whole email too wide for a phone.
3. Choose where it goes, as for a link, then **Add button**.

To change or remove a button, select a place in its words, then choose
**Button**. Removing it removes its words too.

The green button to a Family's own form comes from **Placeholder**. Every other
button's address is yours to choose. The plain-text version writes a button as
its words and its address. Report emails can't hold buttons.

## Invitations and reminders {#emails}

Each can have several emails, and each mail schedule chooses one. **Emails** shows
which schedules send an email, and when; set the dates on
[Dates and mail schedules](page:schedule_settings). An email no
schedule sends can be deleted.

Two emails of one type can share a subject. The first one written keeps its
subject alone, and each later one adds a number, such as "Please respond
(copy 2)", here, on the mail schedules and on the calendar. Editing an email
keeps its number, unless you change a subject. Deleting one moves the later
copies down by one.

Re-save recommended means the saved text has markup that is cleaned whenever
the page or email is shown or sent: check it, then preview and apply it again
to store the cleaned version. A scheduled email marked Can't be sent until
fixed blocks going live until its Family code or link is put back.

## Say how many Families have responded {#responded}

In an invitation or reminder, `families_responded` inside double braces shows
how many campaign Families have responded, for example 212. It counts as the
Response dashboard does and names nobody.

The number is the count at the email's scheduled time, or when its first email
was planned if that is later, such as when you go live after that time. Every
Family gets the same number. If mail is paused, the number stays the same when
it resumes, so it can be a few days old.

Samples and tests show the count when you make them. In Testing, every count is
of the Testing answers.

The number can be 0 or 1, so write a sentence that reads well with any number,
such as "Families who have already responded: 212". In an Initial invitation
it is normally 0, and the editor warns you. Pages, the confirmation email and
report emails can't use it.

## Send yourself a test {#test}

**Preview and send test**, or **Preview** for an email with no test, opens
**Preview and test email**. Tests come to
you, never to Families: every test goes to the
[Testing recipient](help:glossary#testing-recipient).

The email is shown last as the Family sees it, with made-up details. Highlighted text is
filled in for each Family when the email is sent, such as their names and
their own code and link; here it shows made-up values. The test email itself
has no highlights.

The sign-in address is highlighted too: it is your site's own, the same for
every Family. A parish contact detail you have not set yet in Parish
settings is highlighted as a made-up sample. The legend above the email says
which of these it holds.

In Testing, a test is the email as real Families get it. **Choose Families to
try** opens the page that sends it: see
[Try this email as real Families](help:pages-and-emails#chosen). Delivered means
the mail service took it; look in the inbox to be sure it arrived.

Going live needs one such test of an invitation or reminder that a schedule
sends, sent after the last change to people or settings. Adding a user is such
a change, so send it last of all.

One test is enough for the campaign. The panel's badge says Needed to go live, or
Done for go-live and which email was tested.

Each test in **Test emails sent** names its email and says whether it counts. One
marked Not sure it arrived counts once you record on
[Sent mail](page:deliveries) that it was sent. A test of unsaved text, sent from
a scheduled email's page, counts too.

A new Google Workspace key or a Cancel go-live after the test means a new test
too. After Stop go-live, [Check](help:go-live#check) says whether you need one.

### See the confirmation email {#confirmation}

The confirmation email has no test of its own. While testing, fill in the form
of a Family with an email address in ParishSoft: its confirmation email goes to
the Testing recipient, never to the Family.

### Send a test once the campaign is live {#sample}

Once Production is confirmed, a test can be sent only while mail is
[paused](page:delivery_control), and never uses a real Family. **Send sample
test** sends the email filled in for a made-up Family. Its Family code and own
link are samples and open nothing. While mail runs, **Preview and send test** is
greyed out; **Edit** still shows the email.

Resume mail as soon as you have finished, before the next email is due: until
then the campaign's emails wait.

## Try this email as real Families {#chosen}

While the campaign is a Testing draft, this is how you test an invitation or
reminder that a schedule sends. **Choose Families to try**, on its Preview and
test email page, opens **Try this email as real Families**.

1. Choose and send. In **Add a Family**, type a name, street, phone
   number, envelope number or Family DUID, then select Add. Each Family is
   checked and shows Ready; one that can't be tried says why and has no Add.
   Remove takes a Family off. Then select Send, which counts the test
   emails; up to ten at once.
2. Open and try. The page lists each test email with its progress, then says
   what to do: open the Testing recipient's inbox, find the email whose
   subject starts with [TEST], and select its link to fill in the form as
   that Family. **Try more Families** starts again. A test marked Failed or
   Not sent (cancelled) isn't tried again; send another.

When a search lists only one Family, the list closes once that Family is
added, ready for your next search.

Each email is exactly the one that Family would get, with its real code and
link and a TEST banner, and goes only to the Testing recipient, never to the
Family. Its link opens the Family's form at once, before the campaign starts
too, with the Testing banner.

The codes keep working after go-live, so delete the emails when you're done.

A delivered test
[counts for going live](help:pages-and-emails#test), but it isn't a scheduled
email: it doesn't count as the Family's invitation or reminder. Answers given
while testing are deleted when you go live.

To walk through a Family's form without any email, use Open form
in the [Campaign Family directory](page:family_directory). To send just one
Family's invitation, use
[Send to the Testing recipient](help:family-directory#link-email) there or on
the Family's Timeline.

Tests can be sent before the campaign starts, once the Testing rehearsal has
started and a full ParishSoft refresh has made the Family links. Until then,
Choose Families to try says why it is unavailable.

## Related {#related}

- [Before the campaign: write the pages and emails](help:before-the-campaign#pages)
- [Before the campaign: try everything in Testing mode](help:before-the-campaign#try)
- [How campaign mail works](help:how-campaign-mail-works)
