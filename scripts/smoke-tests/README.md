# Smoke tests

Smoke tests are small scripts you run by hand to confirm that a set of
credentials actually works, *before* you wire it into a scheduled job. They are
for a human operator with real credentials installed locally — they are not part
of normal automated testing.

Run them only after reviewing what they will read or send. They prefer read-only
checks, offer dry-run/preview options, and expect token files to live outside
git. Most preview what they will do and require `--send` before making any
network call.

## Install the optional dependencies

Each integration's client libraries are optional dependency groups:

```sh
python -m pip install '.[slack]'    # Slack smoke test
python -m pip install '.[google]'   # Google smoke tests
```

## ParishSoft (read-only)

```sh
scripts/smoke-tests/parishsoft-connectivity.py \
  --api-key-file /opt/parishkit/credentials/parishsoft-api-key.txt \
  --expected-organization "Example Parish"
```

Add `--send --deep` to run representative read-only probes across the family,
member, contact, workgroup, ministry, and offering endpoints. It prints counts
only and writes no file, as it does not use the ParishSoft cache. For the
Family, Member WorkGroup and Ministry type lists it asks for one row, prints
how many came and the list's total, then reads the whole list and compares. It
exits 1 when more than one row came, so ParishSoft did not use the page size it
was asked for, or when the whole list does not match its total
([#2729](https://github.com/epiphany40223/parishkit/issues/2729)).

A key that reaches several ParishSoft organizations needs
`--organization-id N` to say which one to check; the script prints how many
organizations the key reaches. With such a key, add `--organization-fields`
to count, on one page of Members and Member contact rows, how many rows'
`organizationID`, `ownerOrganizationID` and `registeredOrganizationID` equal
that organization (counts only, no record values). That confirms which field
ParishKit should keep Members on
([#1554](https://github.com/epiphany40223/parishkit/issues/1554)).

### What Sync's download will find (read-only)

`parishsoft-download.py` loads once what Sync will load, all rosters included,
and says whether the answers are as Sync expects
([#2219](https://github.com/epiphany40223/parishkit/issues/2219)):

```sh
scripts/smoke-tests/parishsoft-download.py \
  --api-key-file /opt/parishkit/credentials/parishsoft-api-key.txt \
  --organization-id 12345 --send
```

Without the number it asks only which organizations the key opens, and shows
their names and numbers: another parish's data is never loaded by mistake.

It takes a minute or two and about as many requests as the parish has
ministries and workgroups. It can send nothing but the reads that it lists
without `--send`, and it writes no file. It prints counts, sizes, seconds,
ParishSoft's names of fields, and the parish's name in its first line: no
person, ministry or workgroup, and no traceback. The last lines say what
differs, and it exits 1 if anything does. It needs Sync's packages
(`pip install '.[sync]'`).

What it can't tell:

- It loads every roster. Sync will load only those that its rules use, so a
  fault in another roster wouldn't stop Sync's download.
- Families, family groups and the rosters name no organization. Only the
  request says whose they should be.
- If the key opens several organizations, the lists of members, ministries and
  workgroups can bring another parish's rows. They are counted and dropped, and
  nothing of them is shown.

## Google (read-only)

Use `google-api.py` for a read-only service-account or user-OAuth check, and
`google-workspace-email.py` to preview or send a Google Workspace SMTP/XOAUTH2
message. When running `google-api.py` with `--send`, give it a read-only target
for the selected service:

```sh
# Calendar
scripts/smoke-tests/google-api.py --service calendar --version v3 \
  --scope https://www.googleapis.com/auth/calendar.readonly \
  --service-account-file /opt/parishkit/credentials/google-service-account.json \
  --calendar-id parish-calendar@example.org --send

# Drive
scripts/smoke-tests/google-api.py --service drive --version v3 \
  --scope https://www.googleapis.com/auth/drive.metadata.readonly \
  --service-account-file /opt/parishkit/credentials/google-service-account.json \
  --drive-file-id example-file-id --send

# Drive scope used by pk-create-ps-ministry-rosters. The smoke test still reads
# only file metadata, but it verifies that the delegated client can use the
# write-capable scope authorized for roster uploads.
scripts/smoke-tests/google-api.py --service drive --version v3 \
  --scope https://www.googleapis.com/auth/drive \
  --service-account-file /opt/parishkit/credentials/google-service-account.json \
  --delegated-subject admin@example.org \
  --drive-file-id example-spreadsheet-file-id --send

# Google Workspace Admin SDK group membership
scripts/smoke-tests/google-api.py --service admin --version directory_v1 \
  --scope https://www.googleapis.com/auth/admin.directory.group.member.readonly \
  --service-account-file /opt/parishkit/credentials/google-service-account.json \
  --delegated-subject admin@example.org --group-key group@example.org --send
```

Create a user OAuth token for the rare workflow that cannot use a service
account:

```sh
scripts/smoke-tests/google-api.py \
  --client-secrets-file /opt/parishkit/credentials/google-oauth-client.json \
  --user-token-file /opt/parishkit/credentials/google-user-token.json \
  --scope https://www.googleapis.com/auth/calendar.readonly \
  --service calendar \
  --version v3 \
  --bootstrap-user-token \
  --send
```

## Microsoft 365 email (sends one message)

`ms365-email.py` sends one short message through Microsoft Graph `sendMail`,
only to the address you give with `--to`. It needs an app registration in the
parish's Microsoft Entra tenant with the **Mail.Send** *application*
permission (admin-consented), ideally limited to the sending mailbox with an
Exchange application access policy, and a client secret saved in a file
outside git:

```sh
scripts/smoke-tests/ms365-email.py \
  --tenant-id 00000000-0000-0000-0000-000000000000 \
  --client-id 00000000-0000-0000-0000-000000000000 \
  --client-secret-file /opt/parishkit/credentials/ms365-client-secret.txt \
  --sender office@example.org --to you@example.org --send
```

Without `--send` it only shows what it would do. It never prints the secret,
and shows the tenant and client IDs shortened. A failure prints Microsoft's
error code and, for permission or mailbox problems, what to fix. Uses only
`requests`, so no optional dependency group is needed.

## Gmail with permission to send only (sends one message)

`gmail-send-only.py` sends one short message through the Gmail API, as ParishKit
Sync will. The command-line tools don't use this way; theirs is
`google-workspace-email.py`. It needs the Gmail API turned on in the service
account's Google Cloud project, and domain-wide delegation for
`https://www.googleapis.com/auth/gmail.send`:

```sh
scripts/smoke-tests/gmail-send-only.py \
  --service-account-file /opt/parishkit/credentials/google-service-account.json \
  --mailbox no-reply@example.org --to you@example.org --send
```

Without `--send` it only shows what it would do. Add `--bcc` with a second address
of yours to see that the first one's copy doesn't name it. Nothing else can send to
hidden recipients this way until that has been seen. A failure says what to
fix, and never names the key or an address.

## Constant Contact (read-only)

```sh
scripts/smoke-tests/constant-contact-lists.py \
  --client-id-file /opt/parishkit/credentials/constant-contact-client.json \
  --access-token-file /opt/parishkit/credentials/constant-contact-token.json
```

Add `--send --deep` to read lists, contacts, and custom fields without mutating
data. The one-time `constant-contact-device-oauth.py` token bootstrap and the
automatic refresh behavior are documented in
[`scripts/pk-sync-ps-to-cc/README.md`](../pk-sync-ps-to-cc/README.md).

## Slack

```sh
scripts/smoke-tests/slack-notification.py \
  --slack-token-file /opt/parishkit/credentials/slack-token.txt \
  --slack-channel '#bot-alerts'
```

The Slack notification smoke test previews the target and message by default. Add
`--send` only after confirming the preview is safe to post.

## Stewardship (deployed credentials)

The Stewardship application keeps each provider credential in the deployed
consumer that uses it, so its smoke check runs inside that container with the
same Compose file and project name the deployment uses, and reads only the
credential already mounted there. The
[smoke tools guide](../../docs/guides/stewardship-smoke-tools.md) explains
what each check proves; the
[deployment runbook](../../docs/guides/stewardship-deployment-runbook.md#validation-in-testing-mode)
says when to run them.

```sh
# In each command for the worker: one that runs under compose-slack.json has
# worker-slack.yaml instead of worker.yaml.
# ParishSoft: the key sees exactly the configured organization (read-only).
docker compose ... exec -T worker pk-stewardship smoke \
  --config /opt/parishkit/config/services/worker.yaml \
  --target parishsoft --organization-id 12345

# Google Workspace mailbox: authenticate, then send one fixed message.
docker compose ... exec -T mail-dispatch pk-stewardship smoke \
  --config /opt/parishkit/config/services/mail-dispatch.yaml \
  --target google_workspace --delegated-email stewardship@parish.example \
  --send-to operator@parish.example

# Slack: authenticate the bot token, then post one fixed message.
docker compose ... exec -T worker pk-stewardship smoke \
  --config /opt/parishkit/config/services/worker.yaml \
  --target slack --channel-id C0123456789 --send

# ParishSoft Member contact read: probe one test Member's record; with
# --send, write one marker field, read it back and restore the original.
# Note the test Member's values first; see the smoke tools guide.
docker compose ... exec -T worker pk-stewardship smoke \
  --config /opt/parishkit/config/services/worker.yaml \
  --target parishsoft_contact --organization-id 12345 \
  --member-id 67890 --confirm-member-id 67890

# Google login: validate the OAuth client document and print the redirect
# URI to register; then sign in at the public origin yourself.
docker compose ... exec -T web pk-stewardship smoke \
  --config /opt/parishkit/config/services/web.yaml --target google_oauth
```

Each command prints one JSON line (`credential` is `valid`, `invalid` or
`unavailable`; `sent` says whether a message went out) and exits `0`, or one
generic line and exit `2`. Omit `--send-to` or `--send` to check without
sending. Nothing is printed about the credential itself.
