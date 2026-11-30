# Product

<!-- impeccable:product-schema 1 -->

This file is Impeccable's product record for ParishKit Sync's admin portal.
It points into the specifications instead of repeating them; the
[ParishKit UI conventions](../../ui-conventions/spec.md), the
[Sync UI spec](spec.md) and the [Sync spec](../spec.md) are authoritative.

## Platform

web

## Stack

Server-rendered Django templates, one hand-written stylesheet and one small
vanilla JavaScript helper for in-place updates. No frontend build pipeline,
no JavaScript framework and no third-party JavaScript (Administrator
decision, 2026-11-29, [#2436](https://github.com/epiphany40223/parishkit/issues/2436)).

## Users

- **Primary: the regular operator.** Parish office staff who open Sync
  weekly or more often to change module configuration: add a Google Group
  rule, point a roster at another ministry, adjust a schedule. Comfortable
  with computers, not developers.
- **Secondary: the parish IT administrator.** Installs Sync, runs the
  first-run setup, binds credentials and handles failures that need host
  access.

Both are administrators on the allowlist; there are no other roles (see
[core sign-in](../core/spec.md#sign-in)).

## Product Purpose

Sync runs a parish's periodic integrations unattended: ParishSoft to Google
Groups, to Constant Contact, to ministry roster spreadsheets, and calendar
reservation checks. Its portal is where people configure those integrations,
see whether they are working and fix them when they are not. Success: an
operator makes a configuration change correctly on the first try, knows
before saving what it will do, and is told loudly when something breaks.

## Positioning

Configuration binds durable upstream IDs, picked by current name from live
lists, and every change can be previewed as a dry run and reverted. A rename
in ParishSoft can never silently move people into or out of a rule.

## Operating Context

- The most common visit is **editing configuration**; status and run history
  are the next most common.
- Real configuration sizes: about 102 Google Group rules, 76 roster
  spreadsheets, 18 calendars and 4 Constant Contact lists; hundreds of
  ParishSoft ministries to pick from.
- Used on office laptops and desktops; must still work at 320 px wide.
- One parish per installation, on a 512 MB to 1 GB VM.

## Capabilities and Constraints

See the [Sync spec](../spec.md) and its subsystem specs. Binding for design:
Save applies immediately with Preview and revert as the safety net; the
portal requires JavaScript; times show in the browser's time zone; secrets
are never shown back.

## Brand Commitments

- The header carries the **parish's logo and name**; "ParishKit Sync" is the
  secondary product label (Administrator decision, 2026-11-29).
- Parish-neutral: nothing parish-specific is hard-coded.
- **The category standard, played straight.** The portal looks like a
  modern admin tool: a sidebar, quiet neutrals, one blue accent and system
  type, with no parish-themed or novelty styling. Its craft bar is GitHub's
  settings pages, Linear, the Stripe Dashboard and the Google Workspace
  Admin console (Administrator decision, 2026-11-29).
- Light and dark schemes, following the device unless the person picks one;
  the choice is saved to their account.

## Evidence on Hand

No real parish data may appear in this public repository. Prototypes use
synthetic names and data at real-world sizes.

## Product Principles

1. Configuration is the main job; make the common edit fast and safe.
2. Show what a change will do before it does it.
3. Fail loudly and say how to fix it.
4. Plain language for office staff; technical detail only where IT needs it.
5. Small and quiet: nothing on the page that does not help the task.

## Accessibility & Inclusion

WCAG 2.2 AA, keyboard operable, visible labels, and target sizes that hold
at 320 px; see the
[accessibility rules](../../ui-conventions/spec.md#accessibility).
