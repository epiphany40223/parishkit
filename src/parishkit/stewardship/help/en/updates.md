---
title: Updates
audience: it
group: page
summary: See whether the site updates itself, choose when, and check that the server uses what you saved.
pages: [updates]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/updates-form.html
  - src/parishkit/stewardship/accounts/templates/stewardship/updates-review.html
  - src/parishkit/stewardship/accounts/templates/stewardship/updates-status.html
  - src/parishkit/stewardship/accounts/update_settings_change.py
  - src/parishkit/stewardship/accounts/update_settings_form.py
  - src/parishkit/stewardship/accounts/update_settings_views.py
---

Where automatic updates are set up, the server looks for new releases of
Stewardship and installs them by itself, at the hours you choose. The site is
closed for some minutes while an update goes in.

The top of the page says what the server does now, and updates itself every 30
seconds. The settings are below it.

**New version** names a version that isn't installed yet, in the words of
[Home](page:index). “None to show” doesn't always mean that there is none: the
server may install one by itself at its next update time.

If the page says that updates wait for off-site backup copies, choose **Set up
off-site backups** there. No update is installed before that.

## What each setting does {#settings}

- **Check for new releases:** when off, the server doesn't look at all, so
  nothing is installed and nobody is told about security fixes.
- **Install updates automatically:** when off, the server looks once a day and
  installs nothing by itself. [Home](page:index) names a new version once it is
  old enough to install. A person installs it on the server, with
  `sudo parishkit-stewardship-update --now`.
- **How often:** every hour between **From** and **To**, once a day, or once a
  week on the day you choose.
- **From and To:** when an update may start, at least an hour apart. One
  that has started may finish later. The same time in both means any time of
  day.
- **Wait after a release is published:** how many days old a release must be
  before the server installs it, 0 to 30.
- **Hold all updates during the campaign:** when on, nothing is installed,
  not even a security fix, whether or not a campaign is running. It doesn't
  end with the campaign: somebody must turn it off.

A setting that has no effect is greyed, and a line says which switch it needs.

## Change the settings {#change}

1. Change what you like. The times are in your computer's time zone.
2. Choose **Save**. A dialog lists each change, and warns you of one that could
   leave the site unprotected or close it during the day.
3. Choose **Apply**.

The settings are saved at once, but the server uses them only once it has read
them. A change never stops an update that has already started.

If the hours were saved for another time zone, the page shows them in yours and
names the other one. They stay exactly as saved unless you change the day,
**From** or **To**.

If the page has no **Save**, it lists the settings and says why they can't be
changed here. The hours are then in the time zone they were saved in; if yours is
another one, your own time is beside them. Your IT person can then change them on
the server: see “The update policy” in the deployment guide.

## Does the server use these settings? {#used}

The server reads the settings every 15 minutes, so a change isn't used at once.
**Settings last read by the server** says when it last looked.

- “The server has not used the saved settings yet” is ordinary for up to 15
  minutes after a change.
- “The server has not looked at its update settings for over an hour”: the
  server may have been off, an update may be running, or the timer that starts
  the updater is off.
- “The server can’t use the saved update settings”, or they are gone, or can't
  be read or found: see [Put unusable settings right](help:updates#repair).
- “This page can’t read the saved settings”: the server could when it last
  looked, and goes by them. Save the settings again, if the page has a **Save**.
- “The server’s update settings need attention”: the folder with the settings
  has the wrong owner or permissions, or something else is in its place. Your IT
  person sets it up as the deployment guide says.
- “Can’t tell whether automatic updates are on”: the updater may be an older
  one, or its report can't be read. If the page says that the saved settings are
  damaged, save good ones.

## Put unusable settings right {#repair}

[Home](page:index), [System health](page:system_health) and this page say when
the server can't use the saved update settings, or when they are gone. The
server then goes by the last ones that worked. If it has none, it installs no
updates at all, not even security fixes.

1. If the page has a **Save**, check every setting. They may not be the ones you
   saved before.
2. Choose **Save**, then **Apply**. That replaces the settings that can't be
   used.
3. Look again after 15 minutes, once the server has read them.

> **Ask IT:** If the page has no **Save**, or the line comes back, ask your IT
> person. The line says where to look: in the update log on the server, or in
> “The update policy” in the deployment guide.

## Past updates {#past}

**See past updates in System logs** lists what the server did, usually at night:
the version it installed, or the update that failed and the step it stopped at.

- “The server installed a new version of this site”: there is nothing to do.
- “…the server put the version before it back”: the site works as before, and
  you need do nothing. The server doesn't install the failed version again by
  itself; to try it again, ask your IT person.
- “A person put this site back to an earlier version”: somebody did this on the
  server on purpose. There is nothing to do.
- “An update of this site did not finish”: if you can read this, the site is
  open. Look at [Home](page:index). If it says that an update did not finish, ask
  your IT person to look at the updater on the server. If it says nothing of it,
  the matter is settled.
- “The server could not install updates when it looked”: once is nothing to
  worry about; the site keeps working. If it is there day after day, do what
  [Home](page:index) says: set up off-site backup copies if it asks for them,
  else ask your IT person. The update log on the server says why.

A check that found nothing new isn't listed. An update shows up a minute or so
after the site is back. The list begins with the version that brought it.

## When something is wrong {#wrong}

If an update fails, is held up or needs a person, [Home](page:index) says so and
what to do. The [alerts about updates](help:system-health#update-alerts) say
the same by email.

## Related {#related}

- [For Administrators: keep the system running](help:for-administrators#system)
- [System health](help:system-health)
- [Questions for IT staff](help:questions-for-it-staff)
