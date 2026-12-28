# Stewardship Google setup guide

This guide walks a parish's IT person through every Google step a new
Stewardship deployment needs, in order, click by click. It is written for a
parish that already uses Google Workspace and may already run the ParishKit
Sync command-line tools, but it assumes no Google Cloud experience beyond
that.

It is the "how" for the Google items the
[deployment runbook's "Before you start"](stewardship-deployment-runbook.md#before-you-start)
lists. The rules themselves live in the runbook's
[Google sign-in project](stewardship-deployment-runbook.md#google-sign-in-project)
section and the guides linked below; where this guide and one of them
disagree, the linked document is right, so fix this guide. The
[README's Google Cloud and Google Workspace section](../../README.md#google-cloud-and-google-workspace)
is the same kind of walkthrough for the Sync tools; this guide points into it
rather than repeating it.

Google changes its consoles from time to time. Each click path below was
checked against the Google page cited beside it on November 29, 2026; if a
screen looks different, that page is the place to look first.

Throughout, `https://stewardship.example.org` stands for the deployment's
public origin (the `public_origin` in its deployment YAML) and
`example.org` for the parish's domain. Keep the real values, project IDs,
client IDs and addresses in the parish's private deployment notes, never in
this repository.

## What you will end up with

| Item | Where it goes |
| --- | --- |
| A Google Cloud project for Stewardship | Nothing to enter; it holds the two items below |
| Google Auth Platform settings (Branding, Audience, Data Access) | Set in the Cloud console only |
| The parish domain verified in Google Search Console | Search Console only |
| An OAuth client (Web application) as a two-field JSON file | A host file, before the first start (this guide's step 4) |
| A mail service account and its JSON key | Pasted into the setup wizard's **Google Workspace connection** step |
| Domain-wide delegation for that service account | Workspace Admin console only |
| The sending mailbox, From address and Reply-to address | The setup wizard's **Outgoing email settings** step |
| The SMTP relay service, for the host's fixed public IP address | Workspace Admin console only (step 5) |
| SPF, DKIM and DMARC for the From address's domain | The domain's DNS records, and Gmail's settings in the Workspace Admin console (step 5) |
| Optional: a Google Drive folder for off-site backups | The setup wizard's **Off-site backups (optional)** step, or later under Integrations |

Nothing here involves GitHub: the release image is public (since
2026-11-29), so a new host needs no registry login or token.

You need three kinds of access: **Owner** (or Editor) of the Google Cloud
project, **super administrator** of the parish's Google Workspace (for
domain-wide delegation), and control of the parish domain's DNS records
(for Search Console and for [email authentication](#set-up-spf-dkim-and-dmarc)). One person can hold all three; if not, line the
others up before you start. The server also needs a **fixed public IP
address**: Stewardship sends all its mail through the Workspace SMTP
relay service, which accepts mail only from the addresses listed for it
(step 5).

## 1. Choose the Google Cloud project

Stewardship needs one Google Cloud project to hold its OAuth client (for
signing in to the Admin portal) and, usually, its mail service account.

**Recommended: a new project used only for Stewardship.**

1. Sign in to the [Google Cloud console](https://console.cloud.google.com/)
   with the parish Google account that will own the project.
2. Open the project picker at the top of the page and select
   **New project**.
3. Give it a name such as `ParishKit Stewardship`, choose the parish's
   organization as its location if offered, and select **Create**.
4. Make sure the new project is the one selected in the picker before every
   step below. Record its project ID in the parish's private notes.

**If off-site backups to Drive will be turned on, use a dedicated
project.** With the Drive scope the key can reach every user's Drive, so the
[backup runbook](stewardship-backup-runbook.md#off-site-copies-to-google-drive)
requires the service account to live in a project used for nothing else,
with few people able to create or download its keys. Anyone with
key-management rights on a project can create a new key for any service
account in it, which is why a shared project is not enough there.

**Without Drive backups, reusing the Sync tools' project is possible, but
keep the service account separate.** If the parish will not copy backups to
Drive and prefers one project, the OAuth client and the mail service account
can live in the Sync project. Even then, create a **new, separate service
account and key** for Stewardship mail (step 5); never reuse the Sync
tools' service account or its key file. Why:

- Domain-wide delegation grants scopes **per service account**. The Sync
  service account may already hold Calendar, Groups, Drive and mail scopes;
  Stewardship needs only mail. A separate account keeps each key to the
  scopes its own program uses.
- Stewardship's key is pasted into the setup wizard and kept, encrypted, in
  the Stewardship deployment; the Sync key is a file on another machine.
  Separate keys mean a key exposed in one place can be deleted and replaced
  without breaking the other system.
- Each key can be revoked and rotated on its own schedule, and the
  delegation entries in the Workspace Admin console say plainly which
  program each one is for.

If the parish later turns on Drive backups, it first moves the mail service
account to a dedicated project: a new service account, key and delegation
entry there, pasted in as a replacement key (step 5).

(Google:
[Create service accounts](https://docs.cloud.google.com/iam/docs/service-accounts-create).)

## 2. Google Auth Platform

Google renamed the "OAuth consent screen" to **Google Auth Platform**. Its
pages (Branding, Audience, Data Access, Clients) decide what people see when
they sign in and who may sign in. What each setting must be, and why, is in
the runbook's
[Google sign-in project](stewardship-deployment-runbook.md#google-sign-in-project);
this section is the clicks.

### First-time setup

If the project has never used Google Auth Platform:

1. In the Cloud console, open the menu (☰) and go to
   **Google Auth Platform** → **Branding**.
2. The page says Google Auth Platform is not configured yet. Select
   **Get started**.
3. **App information:** set **App name** to exactly `ParishKit Stewardship`
   and choose a **User support email** (your own address or a Google Group
   you manage, such as the parish office). Select **Next**.
4. **Audience:** choose **External**. Select **Next**.
5. **Contact information:** enter an address where Google may send notices
   about the project, such as the IT person's parish address. Select
   **Next**.
6. **Finish:** read and tick **I agree to the Google API Services: User
   Data Policy**, then select **Continue** and **Create**.

(Google:
[Configure the OAuth consent screen](https://developers.google.com/workspace/guides/configure-oauth-consent).)

### Branding

Open **Google Auth Platform** → **Branding** and fill in:

- **App name:** exactly `ParishKit Stewardship` (the runbook says why).
- **User support email:** as above.
- **App logo:** optional. Leave it empty unless the parish wants one;
  adding a logo means Google must verify the brand before it is shown.
- **Authorized domains:** add the parish's top private domain, for example
  `example.org` (not the full `stewardship.example.org`). Google says to
  add authorized domains before the home page, privacy policy and terms of
  service links below. It must be verified in Search Console (step 3).
- **App domain:**
  - **Application home page:** `https://stewardship.example.org/about/`
  - **Application privacy policy link:** `https://stewardship.example.org/privacy/`
  - **Application terms of service link:** `https://stewardship.example.org/terms/`
- **Developer contact information:** an address for Google's notices.

Select **Save**. The three pages exist once the deployment is running;
have the parish approve their wording before the project is published (see
the runbook's **Pages Google requires**).

(Google:
[Manage OAuth App Branding](https://support.google.com/cloud/answer/10311615).)

### Audience

Open **Google Auth Platform** → **Audience**:

- **User type** must say **External**. Internal would refuse every Ministry
  leader whose Google account is not in the parish's Workspace.
- **Publishing status** starts as **Testing**. Because Stewardship asks only
  for the basic sign-in scopes, a Testing project already lets any Google
  account sign in, with no warning page and no seven-day expiry, so you do
  **not** need to add test users for validation. Stewardship's own Users
  page still decides who gets in.
- When the parish is ready for production, select **Publish app** to move to
  **In production**. Read the runbook's **When Google must verify the app**
  first: with the basic scopes there is no scope review, but Google may
  verify the brand (name and links) before it shows the app's name.

(Google:
[Manage App Audience](https://support.google.com/cloud/answer/15549945).)

### Data Access

Open **Google Auth Platform** → **Data Access**:

1. Select **Add or remove scopes**.
2. Tick only `openid` and `.../auth/userinfo.email` (Google's name for the
   `email` scope, described as "See your primary Google Account email
   address"). Do not tick `.../auth/userinfo.profile` or anything else.
3. Select **Update**, then **Save**.

The page shows both scopes in the non-sensitive scopes table. If any scope
appears under sensitive or restricted, delete it with the delete icon
beside it: Stewardship never asks for one, and listing one brings back the
test-user list, the warning page and Google's review.

(Google:
[Manage App Data Access](https://support.google.com/cloud/answer/15549135).)

## 3. Verify the parish domain in Search Console

Google accepts the Branding page's links only on an authorized domain,
and an authorized domain must be verified in
[Google Search Console](https://search.google.com/search-console). Google
also requires that a Google account that owns the domain in Search Console
is associated with the Cloud project, so do this signed in as a project
Owner or Editor (or add the account that verifies the domain to the project
as one).

If the parish's domain already shows in Search Console for that account as
a verified **Domain** property, skip to step 4. Otherwise:

1. Open Search Console and add a new property (from the property selector
   at the top left).
2. Choose **Domain** (not URL prefix), enter the bare domain,
   `example.org`, and go on to the next screen.
3. Search Console shows a TXT record value. Copy it. (If it lists the
   parish's DNS provider, **Start verification** there can add the record
   for you; otherwise choose **Any DNS provider** and continue below.)
4. At the parish's DNS provider, add a new **TXT** record on the domain
   itself (host `@` or blank, as your provider's form asks) with that value.
5. Back in Search Console, select **Verify**. If it fails, wait and try
   again: Google says a new record can take up to two or three days to be
   served.
6. Leave the TXT record in place permanently; removing it un-verifies the
   domain.

(Google:
[Verify your site ownership](https://support.google.com/webmasters/answer/9008080);
[brand verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/brand-verification).)

## 4. Create the OAuth client

1. In the Cloud console go to **Google Auth Platform** → **Clients** and
   select **Create client**.
2. **Application type:** **Web application**.
3. **Name:** something recognizable, such as `Stewardship Admin sign-in`
   (only you see it).
4. **Authorized JavaScript origins:** leave empty. Stewardship signs in
   through server-side redirects and calls no Google API from the browser,
   so Google needs no JavaScript origin.
5. **Authorized redirect URIs:** select **Add URI** and enter exactly one:
   `https://stewardship.example.org/admin/oauth/callback`, with your
   deployment's public origin, no trailing slash, and nothing else. Don't add
   a localhost or second address here.
6. Select **Create**.
7. The dialog that opens shows the **Client ID** and **Client secret** (and
   a JSON download of them). **Copy or download them now.** Google
   shows the full secret only at creation; afterwards the console shows its
   last four characters, and a lost secret means adding a new one.

Google may take from five minutes to a few hours to apply a new or changed
redirect URI. It also deletes OAuth clients that have been unused for six
months, so a validation deployment left untouched that long needs a new
client.

(Google:
[Manage OAuth Clients](https://support.google.com/cloud/answer/15549257).)

### The file the host needs

This part is only for an installation by hand: Stewardship's installer takes
the file that Google downloads as it is.

Stewardship reads a JSON file with exactly two fields and nothing else:

```json
{"client_id": "CLIENT_ID", "client_secret": "CLIENT_SECRET"}
```

The file Google downloads is a different shape (everything nested under
`"web"`, with extra fields), and Stewardship refuses it as invalid. Either
type the two values into a new file, or extract them with `jq` on a
machine you trust:

```sh
umask 077
jq '{client_id: .web.client_id, client_secret: .web.client_secret}' \
    downloaded-client.json > google-oauth.json
```

Then delete the downloaded file. The client secret is a secret: keep the
two-field file out of every git checkout, email and chat. Where the file
goes on the host, and its owner and mode, are in the runbook's
[Commands and generated paths](stewardship-deployment-runbook.md#commands-and-generated-paths);
it is installed in step 2 of
[First installation](stewardship-deployment-runbook.md#first-installation),
before the web service first starts. It is the only Google item placed on
the host by hand.

## 5. The mail service account

Stewardship sends all its email as one real Workspace mailbox, through
Google Workspace's SMTP relay service (`smtp-relay.gmail.com`, port 465
with TLS). It signs in to the relay as that mailbox with OAuth 2.0
`XOAUTH2`, using a service account authorized through domain-wide
delegation, so no password is stored. It does **not** use the Gmail
API, so nothing needs enabling for mail; the relay itself is turned on
in the Workspace Admin console
([below](#turn-on-the-smtp-relay-service)).

### APIs to enable

- **For mail:** none.
- **For optional off-site backups:** the **Google Drive API**, in the
  project that owns the service account. In the Cloud console go to
  **APIs & Services** → **Library**, search for `Google Drive API`, open
  it and select **Enable**. Skip this if the parish will not copy backups
  to Drive; it can be done later, when backups are turned on.

(Google:
[Enable and disable APIs](https://support.google.com/googleapi/answer/6158841).)

### Create the service account and key

Follow the
[README's Part 2](../../README.md#part-2--create-the-service-account-and-its-key),
with these differences:

- Name it for Stewardship, for example `stewardship-mail`, with a
  description such as `Sends ParishKit Stewardship email`.
- Grant it **no** project roles (the README explains why).
- Create a **JSON** key on its **Keys** tab and keep the download private,
  but do **not** move it into `/opt/parishkit/credentials` as the README
  does for the Sync tools: the Stewardship key is pasted into the setup
  wizard, never copied onto the host.
- The downloaded file is the only copy of this key: Google keeps only its
  public half and cannot download it again. A lost key means creating a
  new one. Keep the download until setup has finished, since a setup that
  ends early and is started again asks for the key again. Then delete the
  download and any other copies (the README's Part 2 makes the same point
  for the Sync key).
- Copy the service account's **Unique ID** (its OAuth 2 client ID, a long
  number on its **Details** tab) for the next step.

#### If key creation is blocked

If **Create new key** is refused by an organization policy, the parish's
Google Cloud organization blocks key creation. Google enforces this by
default on organizations created on or after May 3, 2024, through one of
two constraints:

- `iam.managed.disableServiceAccountKeyCreation` (named on Google's
  secure-by-default organizations page), or
- the legacy `iam.disableServiceAccountKeyCreation` (named on Google's
  service account keys page).

Allow key creation for **this project only**, never for the whole
organization:

1. A Workspace super administrator does not automatically hold the
   **Organization Policy Administrator** role
   (`roles/orgpolicy.policyAdmin`). Someone who can grant roles on the
   organization (its Organization Administrator) must first grant it, at
   the **organization** level; a project-level grant is not enough.
2. With the Stewardship project selected, go to **IAM & Admin** →
   **Organization policies** and open whichever of the two constraints
   above is enforced.
3. Select **Manage policy**, then **Override parent's policy**, then
   **Add a rule**; set **Enforcement** to **Off** and select **Set policy**.
   (These labels are from Google's page for boolean constraints; the managed
   constraint's form may word them differently.)
4. Wait up to 15 minutes, then create the key.

Google's keys page also describes a tag-based way to exempt chosen
projects; either is fine, as long as the rest of the organization stays
enforced.

(Google:
[Create and delete service account keys](https://docs.cloud.google.com/iam/docs/keys-create-delete);
[Allow service account key creation](https://docs.cloud.google.com/iam/docs/keys-create-delete#allow-creation);
[secure-by-default organizations](https://docs.cloud.google.com/resource-manager/docs/secure-by-default-organizations);
[Creating and managing organization policies](https://docs.cloud.google.com/resource-manager/docs/organization-policy/creating-managing-policies);
[User-managed key pairs](https://docs.cloud.google.com/iam/docs/service-account-creds).)

### Authorize domain-wide delegation

Follow the
[README's Part 3](../../README.md#part-3--authorize-domain-wide-delegation-in-workspace-admin)
as a super administrator, entering:

- **Client ID:** the Stewardship service account's Unique ID.
- **OAuth scopes:** add each scope the deployment uses:
  `https://mail.google.com/` always, and also
  `https://www.googleapis.com/auth/drive` if the parish will copy backups
  to Google Drive. Google's page doesn't say whether the field takes one
  scope at a time or a comma-separated list; the README's Part 3 enters a
  comma-separated list. Afterwards, **View details** on the entry should
  list every scope.

To add the Drive scope later (only for a service account in a dedicated
project, step 1), open the same entry under **Manage Domain Wide
Delegation**, select **Edit**, add the scope, and select **Authorize**. Google says a change can take up to 24 hours but usually
takes effect sooner, so do it at least a day before the setup wizard.
`https://mail.google.com/` is a restricted, high-risk scope, and with Drive
the key can reach every user's Drive: read the
[README's scope reference](../../README.md#scope-reference) and the
[backup runbook](stewardship-backup-runbook.md#off-site-copies-to-google-drive)
before authorizing them.

(Google:
[Control API access with domain-wide delegation](https://knowledge.workspace.google.com/admin/apps/control-api-access-with-domain-wide-delegation).)

### Prepare the sending mailbox

Choose the Workspace user Stewardship will send as, the **delegated
mailbox**:

- It must be a real, **licensed** Workspace user with Gmail turned on, for
  example `stewardship@example.org`. Not a Google Group, not an alias, and
  not the service account's own `…iam.gserviceaccount.com` address.
- Sign in to it once, so its mailbox exists. Copies of everything
  Stewardship sends appear in its **Sent** folder.
- The relay's limits count per sending user
  ([below](#turn-on-the-smtp-relay-service)), so a dedicated mailbox
  keeps Stewardship from sharing them with a person's own mail.
- If Families should see a different From address, add it in that
  mailbox's Gmail settings as a **Send mail as** address and complete
  Gmail's verification first. Otherwise the From address is the mailbox
  itself.
- Pick a Reply-to address someone reads, such as the parish office, and a
  Testing recipient: a parish mailbox only trusted staff can read, since
  every Testing-mode message goes there, including test emails with a real
  Family's details.

(Google:
[Route outgoing SMTP relay messages through Google](https://knowledge.workspace.google.com/admin/gmail/advanced/route-outgoing-smtp-relay-messages-through-google).)

### Turn on the SMTP relay service

Stewardship sends every email through Google Workspace's **SMTP relay
service**, and only through it, so the relay must be turned on before the
setup wizard can send its test email.

**When to do this:** right after authorizing domain-wide delegation above,
and at least a day before the setup wizard's **Test email** step. Google
says a relay change can take up to 24 hours to apply, though it is usually
sooner; until it applies, every test email is refused.

**Limits.** The relay lets one user send to 10,000 different recipients in
any 24 hours, and takes at most 100 recipients in one SMTP transaction.
Stewardship stays inside both: it sends each email as its own transaction,
to at most 100 addresses, and stops at 9,750 recipients in 24 hours, with
Family invitations, reminders and tests stopping at 9,550 so receipts,
report emails and alerts keep a reserve of 200. A message to a Family with
two head-of-household addresses counts as two recipients. When a send
reaches the limit, the rest of it waits and goes out by itself as the
24-hour window moves on. The
[background processing spec](../specs/stewardship/background-processing/spec.md#sending-through-the-workspace-smtp-relay)
describes how Stewardship uses the relay.

**What you need:**

- **Super administrator access** to the parish's Google Workspace, or the
  **Gmail Settings** administrator privilege.
- **The host's fixed public IP address.** This is the address Google sees
  when the Stewardship server connects out, not its address on the parish
  network. For a server in the parish office it is usually the office
  internet connection's public address, which the firewall's WAN or
  internet settings show. For a cloud server it is the server's public
  address. Stewardship needs this address to stay the same: Google refuses
  mail from any address the rule doesn't list.

**In the Google Admin console** (`https://admin.google.com`):

1. Go to **Menu** → **Apps** → **Google Workspace** → **Gmail** →
   **Routing**. The direct link is
   `https://admin.google.com/ac/apps/gmail/routing`. Stay on the top-level
   organization, which Google selects by default: the relay can only be
   set there.
2. Scroll to **SMTP relay service** and select **Configure**. If a rule
   already exists, for example one for the office copier, select **Add
   another rule** rather than changing that one.
3. **Name:** for example `Stewardship relay`.
4. **Allowed senders:** select **Only registered Apps users in my
   domains**. Stewardship sends as the delegated mailbox above, which must
   be a registered user. Google counts the 10,000 limit against that
   mailbox.
5. **Authentication:** check **both** boxes:
   - **Only accept mail from the specified IP addresses**, then select
     **Add**: a **Description** such as `Stewardship server`, the host's
     public IP address alone as **IP address or range** (such as
     `203.0.113.10`, not a wider range), leave **Enable** checked, and
     select **Save**.
   - **Require SMTP Authentication**. Stewardship signs in to the relay as
     the delegated mailbox with the same service-account key and
     domain-wide delegation it uses for everything else, so no password is
     needed. Google's documentation doesn't say whether this sign-in
     satisfies **Require SMTP Authentication**; the first **Test email**
     confirms it. If the relay refuses that email, see
     [If the relay refuses mail](#if-the-relay-refuses-mail).
6. **Encryption:** check **Require TLS encryption**. Stewardship always
   uses TLS.
7. Select **Save**.
8. **Keep copies in the Sent folder.** Mail sent through the relay is
   stored in the sending mailbox only when comprehensive mail storage is
   on. Stewardship's runbooks use those copies, for example to settle
   an email marked **Not sure it arrived**: a copy shows that it was sent,
   but a missing one doesn't show that it wasn't. Go to **Menu** → **Apps** →
   **Google Workspace** → **Gmail** → **Compliance**, select the top-level
   organization (or the one that holds the delegated mailbox), scroll to
   **Comprehensive mail storage**, check **Ensure that a copy of all sent
   and received mail is stored in associated users' mailboxes**, and
   select **Save**.

**Why both checks.** The IP address limits where mail can come from. The
sign-in ties each message to the sending mailbox, which matters when the
server shares its public address with other computers: in a parish office,
every computer usually reaches the internet through the same address, and
IP checking alone would let any of them, including one infected with
malware, send mail through the relay as any registered user.

**If the public IP address changes,** add the new address to the rule (and
remove the old one) before the change if you can. Mail is refused from the
moment the address changes until the rule lists the new one and Google has
applied it.

**What changes for Families:** nothing visible. Mail still comes from the
same delegated mailbox and From address and still goes through Google.
With comprehensive mail storage on (step 8), copies still appear in the
mailbox's **Sent** folder.

**Record in the parish's private notes:** the rule's name, the IP address
it allows, and the date it was saved.

#### If the relay refuses mail

The relay accepts the mailbox's sign-in from any address. It checks its
rule only when Stewardship offers it an email, so a missing or wrong rule
usually shows up as a refused email, not as a refused sign-in. Here is what
each page shows:

- **Setup wizard, Test email step:** "The latest test was not sent",
  followed by advice that names both the service-account key and the SMTP
  relay service.
- **Integrations › Google Workspace mail:** saving a new key checks only
  the sign-in, so it usually succeeds even when the relay rule is wrong.
  When the relay does refuse the sign-in, the page says Google did not
  accept the key or the SMTP relay refused it.
- **System health:** Family email stops, and the **Mail sender** line says
  **Halted**. Its help names a Google Workspace SMTP relay rule that doesn't
  allow this server as a likely cause. **Clear the halt** first checks the
  mailbox. That check usually passes, because it tests only the sign-in;
  the page says that the probe email after the clear tests the rest,
  including the SMTP relay rule. If the rule is still wrong, the relay
  refuses the probe email and sending halts again.

The usual causes, in the order to check them:

- **The relay is not turned on,** or the rule was saved in a child
  organization instead of the top-level one.
- **The server's public IP address is not listed** in the rule, or it
  changed.
- **The sender is not a registered user:** the delegated mailbox must be a
  real, licensed user in one of the parish's domains, and the rule must
  allow **Only registered Apps users in my domains**.
- **The change has not applied yet:** Google can take up to 24 hours. A
  setup may end before then: start a new one the next day and enter the
  settings and the key again.
- **The relay doesn't accept Stewardship's sign-in** for **Require SMTP
  Authentication** (step 5). Suspect this only when all of the above are
  right and the first Test email is still refused. If the server's public
  IP address is used by no other computer, you can turn **Require SMTP
  Authentication** off and rely on the IP address alone; otherwise, don't,
  and report it to the ParishKit maintainers.

Google's replies for these are usually `550 5.7.0 Mail relay denied`,
`Invalid credentials for relay` or `Email sending denied`. Stewardship
treats them as a setup fault, whether the relay sends them before or after
the email's contents (the last one only before): it stops sending and never
marks a Family's address as refused because of one. Once the rule is fixed,
send the test again (during setup) or clear the halt on System health, as the
[mail-provider outage runbook](stewardship-launch-runbooks.md#mail-provider-outage)
describes.

(Google:
[Route outgoing SMTP relay messages through Google](https://knowledge.workspace.google.com/admin/gmail/advanced/route-outgoing-smtp-relay-messages-through-google);
[SMTP relay service error messages](https://knowledge.workspace.google.com/admin/gmail/advanced/smtp-relay-service-error-messages);
[Set up comprehensive mail storage](https://knowledge.workspace.google.com/admin/gmail/advanced/set-up-comprehensive-mail-storage).)

### Set up SPF, DKIM and DMARC

These three records in the DNS of the From address's domain let Gmail, Yahoo
and Outlook check that an email really comes from the parish. Without them
many invitations can land in spam folders, and Stewardship can't see it: it
shows each email as sent once Google takes it.

**When to do this:** at least a week before the first invitations. Each
change can take up to 48 hours to work, and DMARC comes 48 hours after the
other two. Much of it may be there already, so look first. Do it for the
domain after the `@` of the **From address**, `example.org` here.

1. **SPF**, at the domain's DNS provider. Look for a **TXT** record on the
   domain itself (host `@`) that starts with `v=spf1`.
   - If there is one, it must contain `include:_spf.google.com`. If it
     doesn't, add that to the same record, before its last part (`~all` or
     `-all`), and keep the rest: it names the other services that send the
     parish's email. Never add a second `v=spf1` record; two make SPF fail.
     The whole record may need at most 10 DNS lookups, counting those inside
     each `include:`, or SPF fails for all of the parish's email. If it names
     several services, check it with Google's
     [Check MX](https://toolbox.googleapps.com/apps/checkmx/).
   - If there is none, and only Google sends the parish's email, add
     `v=spf1 include:_spf.google.com ~all`. A newsletter or donation service
     that sends as the parish needs its own part too; its help pages give it.
2. **DKIM**, in the Google Admin console, as a super administrator: **Menu** →
   **Apps** → **Google Workspace** → **Gmail** → **Authenticate email**.
   Choose the domain under **Selected domain**.
   - If the status is **Authenticating email with DKIM**, it is done.
   - Otherwise, if the page already shows a host name and a value, use those.
     If not, select **Generate New Record**, keep **2048** and the prefix
     `google`, and select **Generate**. (Choose 1024 only if the DNS provider
     can't take the longer key, and another prefix only if another service
     already uses `google`.) At the DNS provider, add a **TXT** record with the
     host name and the value the page shows. Then come back and select **Start
     authentication**. The status can take up to 48 hours to change. Until
     then the page may still say that you must update the DNS records; don't
     generate another key.
   - A new Workspace gives no key for the first 24 to 72 hours.
3. **DMARC**, at the DNS provider, once SPF and DKIM have worked for 48 hours.
   Look for a **TXT** record with the host `_dmarc`.
   - If there is one, leave it.
   - If there is none, add `v=DMARC1; p=none; rua=mailto:dmarc@example.org`,
     where the address is a group or mailbox made for the daily reports.
     **Begin with `p=none`:** it asks for reports and changes nothing about
     what is delivered. `p=quarantine` and `p=reject` send to spam, or refuse,
     whatever fails the check. That includes the parish's own email from any
     service that isn't set up, so don't use them before the reports have
     been clean for some weeks, and don't change them during a campaign.

**Check a real email.** The setup wizard's Test email goes to a parish
mailbox, where the check may show nothing, since the email never leaves the
parish's Google Workspace. Send one to a personal Gmail address of your own
instead, with the `google_workspace` check and `--send-to` of the
[smoke tools](stewardship-smoke-tools.md#scope). Open it in Gmail on a
computer and select **More** (the three dots) → **Show original**. The table
at the top must say:

| Line | What it must say |
| --- | --- |
| SPF | PASS |
| DKIM | PASS, with the parish's own domain. A name that ends in `gappssmtp.com` means that step 2 isn't finished |
| DMARC | PASS |

That email comes from the delegated mailbox. If the From address is in another
domain, that domain needs the three records too, and only an email from
Stewardship itself shows whether they work.

If a line is missing or says anything else, wait until 48 hours have passed
since the last change and send another. Then use Google's troubleshooting
pages, linked from those below. See whether the email came to the inbox or to
spam, too: the three records help, but don't promise the inbox.

(Google, read on December 28, 2026:
[Set up SPF](https://knowledge.workspace.google.com/admin/security/set-up-spf);
[Troubleshoot SPF issues](https://knowledge.workspace.google.com/admin/security/troubleshoot-spf-issues);
[Set up DKIM](https://knowledge.workspace.google.com/admin/security/set-up-dkim);
[Set up DMARC](https://knowledge.workspace.google.com/admin/security/set-up-dmarc);
[Email sender guidelines](https://support.google.com/mail/answer/81126).)

### Where each value is entered

After the [first installation](stewardship-deployment-runbook.md#first-installation)
starts the deployment, the initial Administrator signs in with Google
(through the OAuth client from step 4) and runs the setup wizard, whose
on-page help repeats these points:

| Wizard step | What to enter |
| --- | --- |
| **Outgoing email settings** | **Delegated mailbox** (the sending mailbox), **From address** (the mailbox or its verified Send mail as address), sender name, **Reply-to address** |
| **Testing recipient** | The trusted staff mailbox for Testing mode |
| **Google Workspace connection** | The whole service-account JSON key file, pasted from `{` to `}` unchanged |
| **Test email** | Nothing to enter: select **Send test email**; it goes to the Testing recipient, through the [SMTP relay](#turn-on-the-smtp-relay-service), which must be on by then |
| **Off-site backups (optional)** | The Google Drive folder link, after the Drive setup in the [backup runbook](stewardship-backup-runbook.md#off-site-copies-to-google-drive) (a shared-drive folder with the delegated mailbox user as Content manager) |

The key is stored encrypted, never shown again, and installed by the
Google Workspace credential installer; nothing is copied onto the server
([runtime guide](stewardship-runtime.md#first-database-and-application-startup)).
To replace it later, use the Google Workspace integration's page, as
[Replacing an integration key from the web](stewardship-credential-installers.md#replacing-an-integration-key-from-the-web)
describes. The initial Administrator's Google address is not a wizard
field: the operator gives it to the bootstrap command
(`--admin-email`) during first installation.

## 6. Confirm it works

- **Sign-in:** open `https://stewardship.example.org/admin/login` and sign
  in with the initial Administrator's Google account. A
  `redirect_uri_mismatch` error from Google means the redirect URI in
  step 4 does not match the public origin exactly (or Google has not
  applied it yet).
- **Smoke checks:** run the `google_oauth`, `google_workspace` (with one
  test message) and, if backups are on, `backup_drive` checks from the
  [smoke tools guide](stewardship-smoke-tools.md#scope), as the runbook's
  [Validation in Testing mode](stewardship-deployment-runbook.md#validation-in-testing-mode)
  lists.
- **Email authentication:** in that test message, **Show original** says PASS
  for SPF, DKIM and DMARC
  ([Set up SPF, DKIM and DMARC](#set-up-spf-dkim-and-dmarc)).
- **Failures:** the wizard's Test email and the off-site backups' **Test
  access** name the cause in plain language. A delegation or scope problem
  usually means the Unique ID or scope list in step 5 is wrong, or Google
  has not applied the change yet. A refused test email can also be the
  relay: see [If the relay refuses mail](#if-the-relay-refuses-mail).

### If parish staff cannot sign in

If the Workspace Admin console restricts third-party apps, a parish
Workspace user may be refused even though Gmail addresses work. Under
**Security** → **Access and data control** → **API controls**, either
leave unconfigured apps at **Allow users to access third-party apps that
only request basic info needed for Sign in with Google** (or the more open
default), or select **Manage App Access** → **Configure new app**, search
for the OAuth client ID from step 4, and mark it **Trusted**.

(Google:
[Control which third-party & internal apps access Google Workspace data](https://knowledge.workspace.google.com/admin/apps/control-which-apps-access-google-workspace-data).)

Record in the parish's private notes: the project ID, the OAuth client ID
(never the secret), the service account's address and Unique ID, the
authorized scopes, the delegated mailbox, and the date and result of each
smoke check.
