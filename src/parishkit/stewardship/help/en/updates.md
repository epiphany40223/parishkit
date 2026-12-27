---
title: Updates
audience: it
group: page
summary: See whether the site updates itself, when, and whether the server uses the settings that were saved.
pages: [updates]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/updates-status.html
  - src/parishkit/stewardship/accounts/update_settings_views.py
---

Where automatic updates are set up, the server looks for new releases of
Stewardship and installs them by itself, at the hours you choose. The site is
closed for some minutes while an update goes in.

The top of the page says what the server does now, and the settings are below
it. Both update themselves every 30 seconds.

**New version** names a version that isn't installed yet, in the words of
[Home](page:index). “None to show” doesn't always mean that there is none: the
server may install one by itself at its next update time.

If the page says that updates wait for off-site backup copies, choose **Set up
off-site backups** there. No update is installed before that.

## What each setting does {#settings}

- **Check for new releases:** when off, the server doesn't look at all, so
  nobody is told about security fixes.
- **Install updates automatically:** when off, the server looks once a day and
  installs nothing by itself. [Home](page:index) names a new version once it is
  old enough to install. A person installs it on the server.
- **How often:** each hour of the window, once a day or once a week.
- **Start between:** when an update may start, in the time zone it was saved
  in. If yours is another one, your own time is beside it. An update that has
  started may finish later.
- **Wait after a release is published:** how many days old a release must be
  before the server installs it.
- **Hold all updates during the campaign:** when on, nothing is installed,
  not even a security fix. It doesn't end with the campaign: somebody must turn
  it off.

An IT person changes the settings in a file on the server. The steps are in the
deployment guide, under “The update policy”.

## Does the server use these settings? {#used}

The server reads the settings every 15 minutes, so a change isn't used at once.
**Settings last read by the server** says when it last looked.

- “The server has not used the saved settings yet” is ordinary for up to 15
  minutes after a change.
- “The server has not looked at its update settings for over an hour”: the
  server may have been off, an update may be running, or the timer that starts
  the updater is off.
- “The server does not use the saved settings” means that it couldn't take
  them and goes by earlier ones. “The server can’t use the saved settings”
  means that it has no earlier ones, and installs nothing until they are put
  right. The update log on the server says why.
- “The server’s update settings need attention” means that the folder with the
  settings has the wrong owner or permissions, or something else is in its
  place. The deployment guide says how to set it up.
- “Can’t tell whether automatic updates are on”: the updater may be an older
  one, or its report can't be read.

## When something is wrong {#wrong}

If an update fails, is held up or needs a person, [Home](page:index) says so and
what to do. The [alerts about updates](help:system-health#update-alerts) say
the same by email.

## Related {#related}

- [For Administrators: keep the system running](help:for-administrators#system)
- [System health](help:system-health)
- [Questions for IT staff](help:questions-for-it-staff)
