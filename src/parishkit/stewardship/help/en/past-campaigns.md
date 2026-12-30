---
title: Past campaigns
audience: staff
group: page
summary: Import earlier campaigns' archive files for Campaign comparison, and download this campaign's.
pages: [past_campaigns]
roles: [administrator]
phase: any
---

[Campaign comparison](page:campaign_comparison) compares this campaign with
the past campaigns imported here. Each is one archive file: an Excel workbook
(.xlsx) in the stewardship archive format, one per campaign year. The files of
earlier campaigns were converted from the old system's exports; later
campaigns are exported from this system when they close.

The files hold each Family's giving and any answers to the parish's own
questions, so keep them only in the parish's restricted archive folder in Google
Drive. Only the totals and pledge bands are kept here, with each responding
Family's id and first response day while **Keep Family rows** is ticked. The
file itself is not kept.

Nothing about a single Family leaves the Admin portal: the comparison shows
totals only.

## Import a year {#import}

1. Under **Add an archive file**, choose the year's file, up to 20 MB. A
   20 MB file needs an upload speed of about 6 Mbit/s; a typical 2 MB file
   needs well under 1 Mbit/s.
2. Leave **Keep Family rows** ticked for Campaign comparison's renewal figure.
3. Choose **Review**. It checks the whole file and shows what it holds and
   what Apply will do. A file that can't be imported lists its problems by
   sheet and cell, never the values.
4. Choose **Apply**.

Import several years one file at a time. A file for a year already imported
replaces it once you confirm, which is how a corrected file is imported. A
partial file never replaces a final one, and the same file again changes
nothing.

If this campaign's year can't be worked out, **Review** is greyed out until
the year label is set in Campaign settings.

## Remove a year {#remove}

A row's Remove icon asks first, then deletes the year's figures and kept
Family rows. A record of the import stays, and the file can be imported again.

## This campaign's archive {#archive}

**Download campaign archive** makes the same kind of file from this campaign's
responses and the report's daily figures. While the campaign runs, the file is
partial, up to yesterday. Once the campaign has closed, the file is final and
holds every response. While the button is greyed out, the line under it says
why.

If the parish asked Families questions of its own, the file also holds each
Family's answers, on the sheet `parish_answers`. Anyone who can open the archive
folder can read them, even when this site is gone. Importing the file keeps none
of them.

Where Staff corrected a pledge, the file holds the corrected one, not the
Family's own. Its sheet `metadata` says for how many Families. The file from
[Pledges](page:pledges_to_enter) has the Family's latest answer beside what
Staff entered.

Don't count joins from the sheet `ministry_responses`. It holds what Families
asked for, not what was decided, and only each Family's last answer, which leaves
out a join once the Member is in the Ministry. Use the files from [Ministry requests](page:ministry_report).

Download the final file before the site is taken down, and again if a late
answer or a corrected pledge comes after it. The next campaign runs on a new
site: import the file there.

## Related {#related}

- [After the campaign: keep a copy](help:after-the-campaign#keep)
- [Campaign comparison: how campaigns line up](help:campaign-comparison#days)
