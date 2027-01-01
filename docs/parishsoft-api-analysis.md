# ParishSoft API Analysis: v1 vs. v2

This document compares the two ParishSoft REST API generations that a parish
deployment may encounter, records which one ParishKit uses and why, and analyzes
whether ParishKit should switch APIs, run a hybrid, or adopt currently-unused
capabilities (including the write endpoints both APIs now expose).

It is a companion to the [top-level ParishKit spec](specs/intro/spec.md) and is
referenced by every tool that reads ParishSoft data:
[`pk-sync-ps-to-cc`](specs/pk-sync-ps-to-cc/spec.md),
[`pk-sync-ps-to-ggroup`](specs/pk-sync-ps-to-ggroup/spec.md),
[`pk-create-ps-ministry-rosters`](specs/pk-create-ps-ministry-rosters/spec.md),
[`pk-query-ps-memfam`](specs/pk-query-ps-memfam/spec.md), and
[`pk-print-ps-ministries`](specs/pk-print-ps-ministries/spec.md).
[`pk-parishsoft-api-watch`](specs/parishsoft-api-watch/spec.md) watches
the published API documents and release notes for changes (see
[section 6](#6-reproducing-this-analysis)).

The package-level data layer that consumes whichever API is selected lives in
`src/parishkit/parishsoft.py`; its runtime wiring is `parishsoft_runtime.py`.
See the [intro spec's ParishSoft data layer section](specs/intro/spec.md#parishsoft-data-layer)
for how that code is structured.

## 1. Identities: two generations, not two copies

The two hosts are **two API generations of the same ParishSoft Family Suite
database**, not diverged forks of one API. They expose nearly identical record
data under different URL shapes, naming conventions, and authentication models.

| Property | **API v2 (ParishKit uses this)** | **API v1 (the "other" API)** |
| --- | --- | --- |
| Host | `ps-fs-external-api-prod.azurewebsites.net` | `fsapi.parishsoft.app` |
| Swagger UI | `…/index.html` | `…/index.html` |
| Raw spec | `…/swagger/v2/swagger.json` | `…/swagger/v1/swagger.json` |
| Spec title | **ParishSoft Family Suite 2.0** | **ParishSoft Customer API v1** |
| Base path | `/api/v2` | `/api` |
| Path style | lowercase, REST-ish (`families/search`, `members/{id}/contact`) | PascalCase, RPC-ish (`Families/UpdateFamilyContactInfo`) |
| Path count | 35 (2026-12-05) | 56 |
| Schema count | 43 (2026-12-05) | 44 |
| Pagination | Envelope with `pagingInfo` (`*ListPagingResponse`) | Mostly bare JSON lists |
| **Authentication** | **`x-api-key` request header** (no login endpoint) | **`POST /api/Login` + `/api/Token/Authenticate`** (username/password → token) |
| Write verb shape | `PUT` with the record id in the URL | `POST` with the record id in the body |

ParishKit targets **v2**. The default base URL is
`https://ps-fs-external-api-prod.azurewebsites.net/api/v2`
(`DEFAULT_API_BASE_URL` in `parishsoft.py`), and the client authenticates with
the `x-api-key` header read from a credential file at runtime.

**The authentication difference is the single most important practical fact.**
v2 needs only a parish-provisioned API key; v1 requires storing and rotating
parish login credentials and minting tokens. Any move toward v1 conflicts with
ParishKit's credential posture (API-key files on disk, no stored passwords).

## 2. Venn diagram — endpoint coverage

### 2.1 Shared by BOTH (same capability, different spelling)

- **Constituents** — search + detail.
- **Families** — search, detail, member list, ministry list, group lookup,
  workgroup list + per-workgroup roster, family-changes (incremental) feed,
  **contact-info update (write)**, **autofill update (write)**.
- **Members** — search, detail, sacrament list, status lookup, type lookup,
  workgroup lookups + per-workgroup roster, contact-info list,
  **contact-info update (write)**.
- **Ministry** — type list, minister roster (read only).
- **Offering** — funds, givers, family contribution summary.
- **Organizations** — search / detail.
- **QuickSearch** — families / members.
- A health/test ping endpoint.

### 2.2 Unique to v2 (ParishKit's API) — *absent in v1*

- `offering/pledge/list` — **full pledge listing**.
- `offering/contributiondetail/list` — **per-contribution detail listing**.
- Org-wide `offering/{organizationId}/givers`.
- `families/quick-search` / `members/quick-search` as first-class POST endpoints.
- Structured pagination envelopes (`PagingInfo`) on many list endpoints;
  other v2 collections return bare arrays with endpoint-specific paging.
- `MemberSearchResponseDto` adds `fatherName`, `motherName`,
  `responsibleAdultName`.

> **ParishKit depends on two of these v2-only endpoints**:
> `offering/pledge/list` and `offering/contributiondetail/list`
> (`load_pledges` / `load_contribution_details` in `parishsoft.py`). v1 has no
> equivalent — it offers only a per-family contribution *summary*. This alone
> rules out a wholesale switch to v1 without regressing giving features.

### 2.3 Unique to v1 (the "other" API) — *absent in v2*

- **MinistryScheduler** + `MinistryScheduler/MinistryRecords/{ID}` — liturgical
  / volunteer scheduling.
- **ReligiousEducation** — `Classes/{ID}`, `MemberAttendanceSummary/{ID}`.
- **Sacrament register reports** — Baptism, Confirmation, First Eucharist,
  Funeral, Matrimony, RCIA dynamic filter, Kenedy statistics summary, plus a
  generic `Sacraments` endpoint.
- **LifeEvent** feed.
- **Staff** — `/api/Staff`, `QuickSearch/Staff/List/Organization/{ID}/Active`.
- **Member SecureFields** — `GET SecureFields/{ID}` **and**
  `POST UpdateMemberSecureFields` (10 parish-defined encrypted fields + notes).
- Richer QuickSearch — organizations by name, org/member lookups.
- Per-family givers — `Offering/{ID}/Givers/{FamilyDUID}` (v2's givers endpoint
  is org-wide only).

### 2.4 Data fields are near-identical where they overlap

The underlying record shapes are the same database, just renamed:

| Record | v2 schema | v1 schema | Shared fields | v2-only | v1-only |
| --- | --- | --- | --- | --- | --- |
| Member (search) | `MemberSearchResponseDto` | `MemberResultModel` | 59 | `fatherName`, `motherName`, `responsibleAdultName` | (none) |
| Member contact | `MemberContactListResponseDto` | `MemberContactInfoResultModel` | 16 | (none) | (none) |
| Family (search) | `FamilySearchResponseDto` | `FamilyResultModel` | 40 | (none) | `webLinkDescription` |
| Family member | `FamilyMemberResponseDto` | `FamilyMemberResultModel` | 44 | (none) | `ssn` |
| Sacrament | `SacramentDto` | `SacrementModel` | 42 | (none) | (none) |
| Giver | `GiverListResponseDto` | `FundGiverModel` | 13 | (none) | (none) |

The one real divergence is the **ministry roster**: v1 uses `*DUID`/`*ID`
naming (`ministryTypeDUID`, `ministryRoleDUID`, `eventTypeDUID`, `familyDUID`),
while v2 uses `*Id` naming plus `trained`, `subOnly`, `emailAddress`, and
explicit `startDate`/`endDate`. Same concept, incompatible field names — code
written against one cannot read the other's roster rows without a translation
layer. ParishKit's `parishsoft.py` already tolerates several of these
`DUID`/`Id` naming inconsistencies via `_copy_first_duid`.

## 3. The "read-only" axiom is obsolete — but only narrowly

ParishKit's README and `parishsoft.py` historically state the ParishSoft API is
read-only. **Both APIs now expose write endpoints**, so the axiom should be
restated precisely:

> The ParishSoft APIs are read-only **except** for member/family
> contact-information fields (and, in v1 only, member secure custom fields).
> Census structure, ministry rosters, workgroup membership, giving, and
> sacraments remain read-only.

### 3.1 Families — writable in BOTH

**Contact update** (v2 `PUT families/{familyId}/contact` ≡ v1
`POST UpdateFamilyContactInfo`) — identical 36-field payload (v1 also carries
`familyDUID` in the body since the id is not in the URL):

- Names/salutations: `firstName`, `lastName`, `mailingName`,
  `informalMailingName`, `formalSalutation`, `informalSalutation`.
- Contact: `emailAddress`, `primaryPhone`, `emergencyPhone`, `primaryAddress`.
- Three full address blocks — **home / mailing / other** — each with
  `…AddressLine1`, `…AddressLine2`, `…City`, `…State`, `…Country`,
  `…PostalCode`, `…PostalCodePlus4`, `…AddressPhone`; the "other" block adds
  `otherAddressFromDate` / `otherAddressToDate`.
- `sdiocesanId`.

**Autofill update** (v2 `PUT families/{familyId}/autofill` ≡ v1
`UpdateFamilyAutoFill`) — takes only `organizationID`. This triggers
ParishSoft's server-side recomputation of the family's formal/informal mailing
names and salutations from its members (a "regenerate derived fields" action,
not a field write).

### 3.2 Members — contact writable in BOTH; SecureFields write only in v1

**Contact update** (v2 `PUT members/{memberId}/contact` ≡ v1
`POST UpdateMemberContactInfo`) — 15-field payload (v1 also carries `memberDUID`
and `familyDUID` in the body):

- Names: `firstName`, `nickName`, `middleName`, `lastName`, `maidenName`.
- Dates: `dateOfBirth`, `dateOfDeath`.
- `language`, `gender`.
- Contact: `emailAddress`, `homePhone`, `cellPhone`, `workPhone`, `pager`,
  `fax`.

**Secure fields** — **v1 only**: `POST UpdateMemberSecureFields` writes
`field1`–`field10` + `notes` (10 parish-defined encrypted custom fields). v2 has
no SecureFields endpoint at all.

### 3.3 Ministry & Workgroup records — READ-ONLY in BOTH

Neither API can write ministry data. There is **no** endpoint in either API to:

- create / edit / delete a ministry type;
- add or remove a minister from a roster;
- change a minister's role, training flag, or start/end dates;
- assign or unassign members/families to workgroups.

This directly constrains ParishKit's roster tooling
([`pk-create-ps-ministry-rosters`](specs/pk-create-ps-ministry-rosters/spec.md)): it
can **plan and report** roster state but cannot push roster changes back into
ParishSoft through either API. Roster mutation still requires the ParishSoft UI.

## 4. What ParishKit uses today vs. what is available

Apart from one write endpoint, ParishKit issues only reads and read-style
search POSTs, all against v2 (see `parishsoft.py` loaders). The write is
`PUT members/{id}/contact`, sent through one gateway
(`stewardship/responses/publication_gateway.py`) by two Stewardship
callers:

- Update ParishSoft, with the Administrator-applied Member names, birth
  date, language, email and phones. Writing is off unless the deployment's
  `parishsoft_publication` setting is turned on.
- The human-run Member contact smoke check
  (`stewardship/responses/contact_smoke.py`,
  `pk-stewardship smoke --target parishsoft_contact --send`), which writes a
  pager or fax marker to one chosen test Member and restores the original.

The reads are:

`organizations/search`, `families/search`, `members/search`,
`families/group/lookup/list`, `families/workgroup/list` + `/{id}/list`,
`members/contact/list`, `members/workgroup/lookup/list` + `/{id}/list`,
`ministry/type/list`, `ministry/{id}/minister/list`,
`offering/{org}/funds`, `offering/pledge/list`,
`offering/contributiondetail/list` and, for the registration date alone,
`offering/{org}/contribution/summary/list`.

**Organization fields and keys that reach several organizations**
([#1554](https://github.com/epiphany40223/parishkit/issues/1554)). One API key
may reach several organizations: `organizations/search` then lists them all.
ParishKit loads only the configured one (the Stewardship
[organization scope](specs/stewardship/data/spec.md#parishsoft-organization-scope)
gives the rules). A read-only probe of a real single-organization key
(2026-10-17, counts only) found which fields equal the requested
organization:

| Collection | Organization fields | Matches the requested organization |
| --- | --- | --- |
| `families/search` | `registeredOrganizationID` | about half; the rest are `0` or another parish. It is where a Family is registered, not whose record it is. |
| `members/search` | `organizationID` | every Member |
| | `ownerOrganizationID` | about 97% (the rest are owned by other organizations) |
| | `registeredOrganizationID` | about half |
| `members/contact/list` | `ownerOrganizationID` | every row; Members owned elsewhere have none |
| `ministry/type/list` | `organizationId` | every row |
| `members/workgroup/lookup/list` | `ownerOrganizationId` | every row |
| `families/workgroup/list` | `ownerOrganizationID`, `sourceOrganizationID` | every row |
| `offering/pledge/list` | `organizationID` | every row |
| `offering/contributiondetail/list` | `organizationId` | every row |
| `offering/{id}/funds`, rosters, Family groups, WorkGroup memberships | none | scoped by the request or by an ID from a scoped list |

So a multi-organization load filters Members on `organizationID`, and Ministry
types, WorkGroups and giving on the fields above, and relies on request
scoping for Families. A single-organization key cannot show how ParishSoft
fills these fields for a key that reaches several organizations; that
`organizationID` names the organization a Member was returned for is an
assumption to confirm with such a key if one becomes available.

**Family registration date**
([#3306](https://github.com/epiphany40223/parishkit/issues/3306)). It is
`membership_Date` in `offering/{org}/contribution/summary/list`: the
Administrator compared it with ParishSoft's own screens on 2026-12-16, which
call it the Registration date. The Family reads (`families/search`,
`families/quick-search`, `families/{id}`, and v1's equivalents) do not return
it: they return only `dateModified`, and the `families/search` request can
filter by `registrationDateFrom` and `registrationDateTo` without returning
the date. Member reads return only a registration status. A live read of one
parish (2026-12-16, counts only) showed:

- `startRowIndex` is a page number from 1, despite its name, and
  `maximumRows` takes 500. `recordCount` on every row is the total.
- There is one row for each Family, 2,719 in 6 pages, with or without a
  giving filter, so Families that never gave are included.
- 2,392 rows hold a date, and 1,234 of the 1,273 registered Families do. No
  date comes as an empty value or as a date starting `0001` or `1900-01-01`.
- The date is a midnight timestamp with no zone (`1997-01-01T00:00:00`): a
  calendar date. 49 are January 1, which may stand for the year alone.

Stewardship keeps only the Family DUID and this date of each row
([background processing](specs/stewardship/background-processing/spec.md#parishsoft-refresh)).
That a key for another parish gets it too is to be checked there.

Additional v2 capabilities, in priority order:

1. **`families/change/list` (FamilyChanges)** — an incremental "what changed
   since X" feed. ParishKit pages the entire census on every run. Stewardship's
   quick updates used this feed through a shared `parishsoft_changes` adapter
   (and `parishsoft_households` for the detail reads), but in Production it
   returned an empty list for every query (494 of 494,
   [#465](https://github.com/epiphany40223/parishkit/issues/465)), so quick
   updates and both adapters were removed in
   [#1147](https://github.com/epiphany40223/parishkit/issues/1147); no other
   tool used them. Nothing reads this feed today.
   [#2087](https://github.com/epiphany40223/parishkit/issues/2087) asked
   whether ParishSoft's 2025 change-list additions could replace full
   re-reads; [section 7](#7-2024-2026-additions-and-decisions-2087) records
   the answer.
2. **`PUT families/{id}/contact`** — would let ParishKit *write back*
   corrected Family addresses instead of only reporting discrepancies. It is
   not used: there is no confirmed read-back of a Family's address, so
   Family addresses stay manual. Its Member twin, `PUT members/{id}/contact`,
   is used (see the start of this section), through
   `BoundedPublicationSession.put` in `parishsoft_transport.py`.
3. **`members/{id}/sacrament/{type}/list`** — sacramental data for any future
   reporting need.
4. **`offering/{org}/contribution/summary/list`** — pre-aggregated giving
   summaries. Its totals are `int32`, so cents are lost
   ([section 7](#7-2024-2026-additions-and-decisions-2087)); only its
   registration date is read (above).

## 5. Recommendation

**Stay on v2 as the primary API. Do not switch wholesale. Treat a hybrid as a
last resort gated on a v1-exclusive requirement.**

### 5.1 Do not switch wholesale to v1

- v1 lacks `offering/pledge/list` and `offering/contributiondetail/list`, which
  ParishKit depends on (summaries only) — switching regresses giving features.
- v1 requires username/password login + token auth versus v2's single API key;
  heavier, less deployment-friendly, and at odds with ParishKit's secrets model.
- v1 has no pagination envelope (ParishKit's `_extract_page` handles both
  shapes, but v2's contract is cleaner).
- v1's only net-new *data* is `ssn`, `webLinkDescription`, and differently-named
  ministry roster fields — not worth a migration.

### 5.2 Stay on v2 and adopt its unused capabilities

v2 is the modern, actively-named ("Family Suite 2.0"), API-key-authenticated,
paginated generation, and is effectively a superset of v1 for everything
ParishKit needs. The near-term wins live entirely within v2: (optionally)
enable contact write-back through new `PUT` helpers. Incremental sync through
`families/change/list` was tried and removed (see
[section 4](#4-what-parishkit-uses-today-vs-what-is-available)).

### 5.3 Consider a narrow hybrid only if a v1-exclusive feature is required

v1 is the *only* source for SecureFields read/write, MinistryScheduler,
ReligiousEducation, sacrament register reports, Staff lists, and LifeEvent. If
one of those becomes a hard requirement, add a *secondary* v1 client (its own
base URL and its own login-token auth path) used solely for those endpoints,
while v2 remains the primary census/giving/workgroup source. `ParishSoftConfig`
is parameterized by `api_base_url`, so a second client instance is feasible —
but it needs a distinct authentication mechanism, so treat it as real work, not
a config toggle.

### 5.4 If write-back is pursued

Start with **member/family contact updates** (identical in both APIs, low risk,
high value for closing the "we detected a bad email" loop). Do **not** plan on
ministry-roster write-back — neither API supports it. Any write path must honor
ParishKit's dry-run discipline (see
[intro spec, dry-run and write safety](specs/intro/spec.md#dry-run-and-write-safety))
and the `expected_organization` guard before mutating a tenant.

## 6. Reproducing this analysis

The September 11, 2026 contract check against the
[published v2 OpenAPI document](https://ps-fs-external-api-prod.azurewebsites.net/swagger/v2/swagger.json)
confirmed `FamilyChangeList` is an unpaginated GET with required date-only
`StartDate` and `EndDate`, returning `family_DUID`, `logDate` and organization
fields alongside private contact detail. It has no server cursor or upper-event
watermark. The shared adapter (removed in #1147) returned only distinct sorted
Family IDs, checked the tenant uncached, and required full refresh for
malformed/oversized responses, unscoped organization changes or ambiguous
timestamps. Consumers had to overlap date windows and commit their own poll
boundary only after successful atomic reconciliation. This feed does not
replace full Member/Ministry/giving refresh.

The same contract check confirms heterogeneous full-load pagination:

| Collection | Paging request fields | Response evidence |
| --- | --- | --- |
| Family search | `pageSize`, `pageNumber` | Array; `totalResults`, `rowNumber` |
| Member search | `maximumRows`, `startRowIndex` | Array; `recordCount`, `rowNum` |
| Member contacts | `limit`, `offset` | Array |
| Family workgroups | `PageSize`, `PageNumber` | Array; `recordCount`, `rowNum` |
| Other workgroups/rosters, Ministries, giving | `PageSize`, `PageNumber` | `data`, `pagingInfo` |

Member search/contact positions default to zero but are described as page
numbers. The opt-in `CoherentParishSoftClient` therefore probes continuity rather
than assuming their origin or offset semantics. It also checks exact totals,
ordinals and unique identities before shared loaders index records. The
`ParishSoftClient` of the command-line tools reads from page 1 and checks
totals and identities, with the rules in the
[ParishSoft data layer](specs/intro/spec.md#parishsoft-data-layer). Bounded
source loads also disable caches and enforce aggregate request/byte/time limits.

The findings above were derived from the published OpenAPI specs:

```sh
curl -fsS https://ps-fs-external-api-prod.azurewebsites.net/swagger/v2/swagger.json
curl -fsS https://fsapi.parishsoft.app/swagger/v1/swagger.json
```

The raw spec JSON is generated/third-party data and is intentionally **not**
committed to this repository (see the no-generated-artifacts rule in the
[intro spec](specs/intro/spec.md#development-guidelines)). Re-fetch and diff the
`paths`, `components.schemas`, and per-endpoint `requestBody` blocks to refresh
this comparison when ParishSoft revises either API.

[`pk-parishsoft-api-watch`](specs/parishsoft-api-watch/spec.md)
([#2088](https://github.com/epiphany40223/parishkit/issues/2088)) does that
check on a schedule. It snapshots both documents and the help center's
"What's New" release notes under the cache root, and reports paths,
operations and schemas added, removed or changed, listing the operations
ParishKit calls first, along with new or edited release-note entries. When
it reports a change, refresh this document.

## 7. 2024-2026 additions and decisions (#2087)

[#2087](https://github.com/epiphany40223/parishkit/issues/2087) asked which
of ParishSoft's 2024-2026 Family Suite API v2 additions ParishKit should
adopt. The v2 document checked on 2026-12-05 has 35 paths and 43 schemas (the
September count was 34 and 41). The new path is `POST token/authenticate`,
which issues a JWT for internal ParishSoft products only; ParishKit
authenticates with `x-api-key`, so it is skipped. The comparison below used
only the public OpenAPI documents and ParishSoft's public release notes; no
real ParishSoft API call was made.

**Decision: adopt nothing in production code now.** A full Stewardship
refresh takes about a minute ([#364](https://github.com/epiphany40223/parishkit/issues/364):
a 34-72 s download for 2,614 Families, 7,093 Members and 95 Ministries), the
bulk of its requests are per-ministry rosters, and no addition
makes rosters incremental.

### 7.1 What ParishKit uses today

Two client layers read v2. The legacy `ParishSoftClient`
(`src/parishkit/parishsoft.py`) serves the CLI tools and the Sync download
(each endpoint's published size field, page size 500). The
`CoherentParishSoftClient` (`parishsoft_source.py`, `parishsoft_pagination.py`)
serves Stewardship's refresh, setup final load and provider checks with the
published contract per endpoint, page size 500, and exact total, ordinal,
identity and tenant checks. Stewardship's HTTP worker allowlist
(`parishsoft_http_worker.py`) admits only the read paths in section 4 plus
`PUT members/{id}/contact`; quick-search and `families/change/list` are not
admitted. Giving is already narrowed by fund and date. Families, Members and
contacts are the only full-table scans a change filter could replace.

### 7.2 Decision per addition

| Addition (release, date) | Decision | Why |
| --- | --- | --- |
| `members/quick-search` (5.0.42.1, 2025-02-19; `dateModified` 5.0.53) and `families/quick-search` (5.0.53, 2025-07-16) | Later | Same response objects as `members/search` and `families/search`, so field parity holds on paper. It saves no requests, and savings are bounded by the part of a 34-72 s download spent on Families and Members. Paging differs (see 7.3), and whether the total and ordinal fields are filled is unknown. |
| `families/change/list` registration-status rows (5.0.52, 2025-07-02) and `registeredOrganization_Changed` (5.0.56, 2025-08-25) | Skip | Nothing reads the feed (see 7.4). It returned nothing in every Production query ([#465](https://github.com/epiphany40223/parishkit/issues/465)). The schema types `registeredOrganization_Changed` as a nullable string, not the boolean in the release note. |
| Pledges and Contribution Detail (5.0.40, 2025-01-16) | Adopted | `load_pledges`, `load_contribution_details`, `source/giving.py`. |
| Ministers in a ministry; Families or Members in a WorkGroup (5.0.23/24, 2024-05-08); member WorkGroup lookup (5.0.28.1, 2024-06-10) | Adopted | The roster and lookup loaders. |
| `offering/{org}/givers` returns every donor Family (5.0.40, fixed in 5.0.41) | Skip | Lifetime totals per Family, with no date or fund filter. |
| `offering/{org}/contribution/summary/list` | Skip for giving | `totalContributions` and `averageContribution` are `int32`, so cents are lost. Read for `membership_Date` alone ([section 4](#4-what-parishkit-uses-today-vs-what-is-available)). |
| Faster `GET members/{id}`; not-found message (5.0.42.1) | No change | Only the human-run contact smoke probe and the local fake call it. A 404 maps to not found and any other failure to `read_unavailable`, which fails closed. |
| Canadian postal codes (5.0.46, 2025-04-09) | Skip | ParishKit does not write addresses. |
| API Family updates no longer blank City/State/Zip in IQ (5.0.63, 5.0.65.1) | Note | Removes one argument against Family address write-back, which is still out of scope. |
| `Member.DateModified` fixed (5.0.43, 2025-02-26) | Note | Member `dateModified` was unreliable before this; it matters only to a `dateModified`-based incremental design. |
| `dateModified` filters on `families/search` and `members/search`; `GET constituents/search` with `LastModifiedDate` (DUIDs added 5.0.54) | Later | All date-only. An incremental design on them cannot see deletions, merges or roster changes and needs overlapping windows. Whether "on a day" or "on or after" is meant is unknown. |
| `families/{id}/ministry/list`, `families/{id}`, `families/{id}/member/list`, `members/{id}/sacrament/{type}/list`, `organizations/{id}`, `GET test` | Skip | Per-record requests or weaker than `organizations/search`. |
| `members/memberstatus/list`, `members/membertype/list` | Later | Could validate configured status names; low value. |

### 7.3 Quick-search paging

`members/search` and `families/search` page by number (`startRowIndex` or
`pageNumber`). Both quick-search endpoints use a row `offset` and `limit`,
default 50 rows, with no documented maximum. The coherent client therefore
needs a row-offset mode, and a probe must establish the largest accepted
`limit` and whether `totalResults`, `rowNumber`, `recordCount` and `rowNum`
are filled. Quick-search also takes required `showDeletedMembers` /
`showDeletedFamily` booleans, whereas search has no such switch, so the
deleted-record defaults may differ.

### 7.4 Nothing reads families/change/list

Quick updates and the change-feed adapter were removed in #1147 after the
feed returned an empty list for 494 of 494 queries (#465), and the 2025
additions above predate those results. Even a working feed logs only
Family-level contact and registration fields, so Members, contacts, rosters
and giving would still need full reads. The `families/change/list` item in
section 4 is therefore history, not a current consumer.

### 7.5 Note for the Sync PM: Limit versus pageSize

Until [#2729](https://github.com/epiphany40223/parishkit/issues/2729), the
legacy loaders sent `Limit` where the published contract names `pageSize`
(`families/search`) or `PageSize` (family and member WorkGroup lists and
rosters, ministry types and rosters), so ParishSoft applied its own default
page size, which is not known. They now send the published names and ask for
500 rows, as the coherent client does. The Member
contact list still sends `Limit`, its real `limit` field, as names match
without regard to case. No loader depends on the size being honoured: see
"End of a collection" in the
[ParishSoft data layer](specs/intro/spec.md#parishsoft-data-layer).

Loading only the WorkGroup and Ministry rosters that consumers reference
would cut more requests. That belongs to the Sync download
([#2219](https://github.com/epiphany40223/parishkit/issues/2219)).

### 7.6 Follow-ups

- [#2088](https://github.com/epiphany40223/parishkit/issues/2088): a spec
  and release-note watcher, with the 2026-12-05 documents as the baseline.
- An optional human-run, read-only probe (PR C in the #2087 analysis) to
  settle quick-search parity, paging limits, date-filter semantics and
  whether the change feed is still empty. Quick-search in the coherent
  client (PR D) is gated on its results.
