---
title: Change status
audience: staff
group: page
summary: Follow one settings change until it is applied, and see why one was not.
pages: [configuration_request]
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/review-earlier-change.html
roles: [administrator]
phase: any
---

This page follows one settings change. Some pages link it as “See the change's
status”. It updates by itself, and the change is not saved until the page says
it is applied, usually within a few seconds.

When a change to the campaign's Ministries is applied, the page names those it
removed and added. When a change to an email's text is applied, it says if a
plain-text version written by hand didn't change.

A change to a mail schedule, or to an email that one sends, waits while an email it
affects is still being sent, or is marked
[Not sure it arrived](help:glossary#not-sure). The page says which it is.

- Still being sent: this ends by itself, but in a large send perhaps only when
  the send ends. To have the rest go out corrected,
  [pause mail](page:delivery_control) until the change is applied.
- Not sure it arrived: choose the link and settle the email.

## An earlier change is still waiting {#earlier}

Changes are applied in the order they were made, whoever made them. A change made
while an earlier one waits fails once that one is applied, even if it is about
something else. The review says so before you apply it, and names the earlier
change:

1. Choose **Cancel**. What you entered stays on the page: copy it.
2. If the earlier change waits for an email, settle the email, or
   [pause mail](page:delivery_control).
3. Once the earlier change is finished, open the page again from the menu and make
   your change again. The review then no longer names an earlier change.

If you are correcting an email that could go out before then, such as a reminder
due soon, [pause mail](page:delivery_control) first. Until your change is applied,
that email goes out as it is.

If you applied it anyway, this page says **Not applied** once the earlier change is
applied. The earlier change's settings are then in use, without yours. If you
corrected an email twice, correct it again before you resume mail.

## Not applied {#not-applied}

When it says **Not applied**, it says why, and nothing was changed. The reason
can be that your account may no longer make the change. If the change did not
pass its checks, start it again.

If an earlier change was applied first, open the page from the menu and make the
change again. If the page where you made it is still open, copy what you typed
there first.

## Cancel a stuck end-date change {#cancel}

When your change to a live campaign's end date has started but can't finish,
the page offers **Cancel this change**. Give a reason, then choose **Cancel the
change**. The campaign keeps its end date, the earlier settings come back, and
the page then says Not applied, with your reason.

A cancelled change can't be resumed. To change the end date later, review it
again on [Campaign settings](page:campaign_settings).

## Related {#related}

- [Campaign settings: change a setting](help:campaign-settings#change)
- [Before the campaign: create the campaign](help:before-the-campaign#create)
