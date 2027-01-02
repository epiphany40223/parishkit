# ParishKit Sync module — ParishSoft download

A producer module: downloads ParishSoft data once per run for every due
consumer. Overview: [Sync spec](../spec.md). Datasets:
[jobs](../jobs/spec.md#datasets).

## Behavior

- Has no schedule: it runs when a job that reads its dataset is due or asked
  for, or when an administrator presses Run now (see
  [jobs](../jobs/spec.md#scheduling)).
- Uses the shared ParishSoft v2 client, including pagination with automatic
  progress and the expected-organization check from core settings.
- Performs the load the sync tools use today:
  `load_families_and_members(active_only=True, parishioners_only=False)`.
  Google Groups, Constant Contact and ministry rosters all use this load.
- Produces the dataset `parishsoft.core` (families, members, contact info,
  family and member workgroups with memberships, ministry types with
  rosters), written in a streaming format to the run's temporary directory
  (see [The data](#the-data)).
- Updates the [current-names table](../modules/spec.md#current-names-table)
  for configured ParishSoft references and logs renames, but not in a
  [Preview](../jobs/spec.md#what-a-preview-may-not-do), which writes nothing.

Measured: about 77 seconds (network-bound) and a 106 MB child peak for a
parish of about 1,300 families; the serialized dataset was 7.4 MB (see
[Footprint](../spec.md#footprint)).

## Which rosters

Only the ministries and workgroups that a setting of a reader refers to are
loaded ([`ctx.wanted`](../jobs/spec.md#module-api)). `data.make` works that out
itself, so that no caller can choose others. Families, members and contacts are
always loaded whole.

## The data

One shared function makes the data and one rebuilds it for every module that reads
it (`src/parishkit/sync/parishsoft/data.py`). The first also loads it, so the
options of the load and the parish's day can't differ from what is stored.

- **Only what Sync uses is kept.** Everything else that ParishSoft sends is
  dropped, and so is every inactive or deceased person.

  | Of | Kept |
  |---|---|
  | A member | IDs of the member and the family, first and last name, nickname, email addresses, mobile and home phone, the two "may be published" marks, birthday, status |
  | A family | ID and postal address |
  | A roster's row | Who it is and the role |

- **A module that asks for anything else gets an error**, never an empty
  value. One that needs more adds it to the list in `data.py`.
- **People are as the shared ParishSoft code has them**, so that its helpers
  for addresses, phones and names give the same as in today's tools.
- **Rosters go by ID, with every row.** Two ministries may have one name, and
  a member two roles in one ministry.
  - Of a ministry, only the terms that count on the parish's day are there.
  - A roster that exists and has nobody active in it is empty. One that is gone
    raises `MissingReference`
    ([Module API](../jobs/spec.md#something-that-is-missing)).
  - **One that names hardly anybody whom ParishSoft's own lists have raises
    `Unusable`**, a kind of `MissingReference` (decided 2027-01-02). The download
    succeeds, and its log and its count of such rosters say so. Whatever the
    roster fills stays as it is, and the step of the module fails, with a reason
    that names the roster and the rules. Taken as it is, it would remove nearly
    everyone.
    - *Proposed:* it names at least 3 different people and none of them is known,
      or at least 10 of its rows name somebody unknown and these are more than
      half.
    - Of a ministry only the terms that count that day are judged.
  - **One that this download wasn't asked for raises `NotLoaded`**, whether it
    exists or not. Nothing lists the rosters there are, as such a list would
    silently leave out those that weren't loaded.
- **A rule that was saved while the download ran** may name such a roster.
  *Proposed:* the job leaves [the whole target of that
  rule](../modules/spec.md#missing-references) alone in this run and goes on
  with the others. Its summary says: "1 rule was changed while the ParishSoft
  data was loaded. It is used from the next run on, and until then what it
  fills stays as it is." It is no failure.
  - The dataset says which version of each module's settings the download went
    by. If the job's own version is no newer and still names a roster that wasn't
    loaded, that is a mistake in Sync, and the step fails (`Overlooked`).
    Otherwise the rule would be left alone in every run.
- **The member alone decides about a member's rows.** A roster's row can name a
  family that the member has left. Today's tools for Google Groups and for
  rosters keep such a person. The one for Constant Contact loses them if that
  family is inactive; Sync keeps them there too.
- **An answer that would make people disappear fails the download:**
  - no active family, no active member, or no email address for any member;
  - a field of the table that no record has, or a start date, an end date or a
    role that no row of any ministry has: ParishSoft may have renamed it;
  - a roster's row without the number of a member or family. *Proposed:* one
    such row is enough, until a real answer has shown what is usual;
  - rows that name people who aren't among ParishSoft's active members or
    families. *Proposed:* at least 10 rows and more than 10% of them, or, where
    the rows name nobody known, at least 3 different people. This is judged for
    the ministries, the member workgroups and the family workgroups, each by
    itself, and then for all together. So a few workgroups can't hide behind
    many ministries, and one small old roster stops nothing. Fewer are left out,
    as in today's tools, and counted.
- **An inactive or deceased person on a roster stops nothing** and is left out
  without being counted: that is how old rosters look.
- The log has the number of rows, of those that name somebody unknown or a
  former family, and of ministry terms without any date, which never count.

## What changes from the CLI tools

- Replaces each tool's own ParishSoft download and the `cache_dir` and
  `cache_limit` cache. Nothing is cached across runs.
- The API key is a credential slot, not a file.

## Config

None beyond core settings (ParishSoft credential slot and expected
organization). Its manifest names that slot, Sync's own `parishsoft`, in
`core_credentials` (see
[credentials](../credential-store/spec.md#slots-and-binding)).
