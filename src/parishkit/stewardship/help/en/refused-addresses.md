---
title: Refused addresses
audience: staff
summary: See the addresses that refuse campaign email, and clear one once its mailbox works again.
pages: [delivery_refusals, delivery_refusal]
roles: [administrator]
phase: during
---

When the mail service refuses an address for good, campaign email stops going
to it for that Family. An address marked **Bounce reported** was reported on
an email's page instead, and is set aside the same way. On
[Sent mail](page:deliveries), **Review refused addresses** opens this list and
counts the unresolved ones.

- **Exact Family DUID** shows one Family's addresses.
- **Open email** shows the email that recorded the refusal. It can still show
  Delivered, because another address of the Family accepted it.

## Clear a refusal {#clear}

First check with the Family that the mailbox works again. Choose the address
to open its page. Say how you checked, tick the confirmation, then choose
**Clear verified refusal**.

Clearing sends no email and removes only this refusal. The same address can
have other refusals that still stop email to it, so check the list afterward.
