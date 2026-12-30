---
title: Campaign comparison
audience: staff
group: page
summary: Compare this campaign with past campaigns on the same campaign day.
pages: [campaign_comparison]
roles: [administrator, staff]
phase: during
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/campaign-comparison-error.html
---

This page compares this campaign with the past campaigns an Administrator
imported on [Past campaigns](page:past_campaigns). With none imported, it
shows this campaign alone. An imported year that is also this campaign's year
isn't compared, and a line at the top says so. Only Administrators and Staff
can open it.

Testing answers are never counted here, even in
[Testing mode](help:glossary#testing-mode).

## How campaigns line up {#days}

Campaigns line up by campaign day, not by date. Day 1 is each campaign's first
invitation day. The page compares the last complete day: yesterday in the
campaign's time zone, or the campaign's last day once it has closed.

To compare another day, type it in **Compare on day** and choose **Compare**:
any day from day 1 to the last complete day. The tiles, charts and tables
change in place, and the page stays where you are.

## Read the figures {#figures}

Under each figure, a line compares it with last year on the same day, and with
the average of every imported year that has a figure for that day. Counts and
dollars show the difference as a percent. Percentages show it in percentage
points.

A year that ended before that day shows its final figures, marked (final). A
partial year, one exported before its campaign closed, shows — after its last
day.

A — means there is no figure. The list under the Every number table's download
buttons gives each reason once, with the years it is for. It explains a — in a
last-year line too.

## How Families are counted {#counted}

This page always counts the Families that left, as past campaigns' files do
([Families counted](help:families-and-codes#counted)). So its figures can
differ from the other reports.

This system counts every Family that was in the campaign at any time through
the day. An imported year counts the campaign Families its file names, as the
data notes say. So the two kinds of percentage are close, but not identical.

## Pledges {#pledges}

Average pledge is the annual pledges divided by the Families pledging more
than zero. Pledges are heavily skewed, so the median and the pledge bands
show how giving is spread. Amounts are in dollars of each year, not adjusted
for inflation.

## Read the charts {#charts}

- **Day by day**: this campaign is the thick colored line and last year is
  dashed. The average is dark and dash-dotted; every other year is a thin grey
  line, labelled at its end.
- **Final results by year**: each imported year's final figures, with this
  campaign's so far drawn lighter.
- **Pledge distribution**: the Families pledging more than zero, by the size of
  their annual pledge.
- **Every number**: every figure in one table.
- **Data notes**: how each imported year was counted. They start closed:
  select them to open them.

On a Day by day chart, a dashed vertical line marks the day compared. A year
that ended carries its final figures to the right edge, and a partial year
stops at its last day. Point at a line for a day's figures. The chart's
**Exact values**, and the Every number table, list them all.

Pledge distribution shows one year at a time, this campaign first, including
its bands so far. Choose another in **Year**, and the chart and table change
in place. Each band is labelled with its Families or dollars, and its share,
where there is room. The legend gives every band's figures.

## Download for parish leadership {#download}

Each file holds the day compared. Choose Export PDF for a summary to send to
parish leadership: the headline figures and the day-by-day charts, then the
Every number table. Choose Export XLSX or Export CSV for the Every number
table alone.

Downloads hold totals only. They leave out the data notes, the pledge bands
and the reasons for a missing figure. This campaign's quartiles, and a partial
year's, show On the page only. A figure that could single out fewer than 5
pledging Families shows Withheld.

After the campaign closes, the PDF and the XLSX say how many Families were
entered late, but not how much that changed the pledges.

The file downloads on this page, and a line under the buttons explains a delay
or a refusal.

## Related {#related}

- [After the campaign: read the results](help:after-the-campaign#results)
- [Families and codes](help:families-and-codes)
- [Questions](help:questions)
