---
title: Export status page
audience: it
group: page
summary: Download a file from an export's own address, which no page links.
pages: [report_export]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/report-export.html
  - src/parishkit/stewardship/accounts/templates/stewardship/report-export-error.html
  - src/parishkit/stewardship/accounts/templates/stewardship/report-export-gone.html
---

Every export button in the portal downloads its file on the same page, and no
page sends you here. This page opens only when an export's address is opened
directly, such as the address of a chosen-Family test names file. Only a
retired command-line export asked for that file, so the portal makes no new
ones.

## Download the file {#download}

The page updates by itself, and the download starts once the file is ready. If
it doesn't, choose **Download export** before the time the page shows. After
that, the file can't be downloaded.

The file holds the data as it was when the export was requested. Only its phone numbers
and emails can be newer, if ParishSoft was refreshed before the file was made: an XLSX or
PDF file then gives their date.

A file made from Testing answers says Testing. It can't be downloaded once its
Testing rehearsal ends, and going live deletes it.

## If the file could not be made {#failed}

Choose **Retry export**. A retry uses the same data and request time, except
for those phone numbers and emails. If it fails again, check [System logs](page:logs).

## Related {#related}

- [System logs](help:system-logs)
- [During the campaign: when something looks wrong](help:during-the-campaign#wrong)
