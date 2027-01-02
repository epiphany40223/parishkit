# ParishKit Sync module — Google Groups

Keeps the members and owners of Google Groups in step with ParishSoft's
ministries and workgroups. Overview: [Sync spec](../spec.md).

It is being built ([tasks](tasks.md)). What a run asks Google, and how it changes
a group, comes with later parts.

## Behavior

A **rule** names one Google Group and says where its people come from. Sync adds
everybody whom the rule brings, removes everybody else, and sets who is an owner.
What a sync adds, removes and preserves is unchanged from
[`pk-sync-ps-to-ggroup`](../../pk-sync-ps-to-ggroup/spec.md), but for the
[differences](#differences). A test compares the two over thousands of made-up
parishes and groups.

- Consumes `parishsoft.core` (see
  [ParishSoft download](../parishsoft-download/spec.md)).
- Credential slot: a Google service account with a delegated subject.

### Where people come from

A rule has one list of sources, each of one of four types:

| Type | Is a member | Is an owner |
|---|---|---|
| **Ministries** | everybody in any of them | anyone with a leader role there |
| **Workgroup** | everybody in the workgroup | everybody in a leaders' workgroup, even if they aren't in the other |
| **Ministry leaders** | anyone with a leader role in any of the ministries | all of them; or only an address at one of the domains given; or nobody |
| **Ministry roles** | anyone with one of the roles named | anyone with one of the owners' roles named, or with a leader role among the members' |

Besides, two plain lists of addresses: **Always members** and **Always owners**.

- **All sources count together.** Anyone whom one of them brings is in the group,
  and is an owner if any of them says so.
- **Leader roles** are a setting of the module, "Chairperson" and "Staff" at
  first. The list can't be empty: every owner would become a member.
- **Roles are compared without regard to case,** or to spaces around them, here and
  in Ministry roles: "chairperson" is "Chairperson".
- **A source that brings nobody is named,** in the Preview and in what a run says,
  before its people are removed. It may be right, or a role that nobody has.
- **Every address of a person counts.** By domain decides for each address by
  itself. Somebody without one isn't in the group. What is no address, such as two
  with a comma between them, is passed over, and the person is known by their
  ParishSoft number so that it can be mended.
- **One address of several people** stays while any source brings one of them, and
  is an owner's while one of them is.
- **A source can't be saved if it would bring nobody,** such as one without a
  ministry, a role or a workgroup. Nor can a rule without any source or address.
  Its group would be emptied.
- **Two rules can't have one group.** Each would undo the other's work.
- **IDs, not names:** ministries, workgroups and groups are bound by durable ID.
  One that is missing or can't be used fails its rule, whatever its other sources
  bring, and never empties the group (see
  [missing references](../modules/spec.md#missing-references)).

### What is changed

- **When two addresses are one.** Upper and lower case are the same. At a domain in
  the setting "Google's mail domains" (`gmail.com` and `googlemail.com` at first) a
  `+` and what follows it before the @ don't count. At `gmail.com` and
  `googlemail.com` dots before the @ don't count either, as long as the domain is
  in the setting. At any other domain they count. The domain itself always counts:
  pat@gmail.com and pat@googlemail.com are two addresses, and only Google's answer
  says that they are one person's.
- **Google lists a member under one address only.** So each address that no member
  has by its text is one to ask Google about: it may be another address of
  somebody who is in the group, and matches by Google's own ID, or by the address
  where Google gives no ID. An address that Google didn't answer about is never
  taken for one that isn't there.
- **The order:** removals, then roles, then additions. An old address of somebody
  must be gone before Google takes their new one.
- **A manager,** Google's role between the two, becomes a member or an owner.
- **A group in the group** is removed like anybody else, unless its address is
  always a member.
- **A member without an address,** such as everybody in the organization together,
  is never touched, and is reported.
- **Anyone added in Google by hand is removed,** and anyone removed by hand is
  added again. The form says so, and has Always members for them.

### Limits

*To be decided by the Administrator:* how many people a run may remove before it
stops and asks, and whether a rule that meets its group for the first time may
remove anybody. Until then `decide.py` has a place for them and no more, and a test
fails if anything uses its `compare`. Today's tool stops at more than 25 people who are also more than half of
the group.

### Differences

Meant to differ from today's tool:

1. **Ministries, workgroups and groups go by ID,** not by name. A name that changes
   is no longer a ministry that is gone.
2. **Somebody with two roles in one ministry has both.** Today's tool knows only the last
   that ParishSoft sends, so a Chairperson who is also listed as a plain member may
   not be an owner.
3. **A member without an address is left alone.** Today's tool ends with an error
   of its own.
4. **A source that would bring nobody is refused.** Today's tool takes some of
   them, and a group could be emptied.
5. **Roles are compared without regard to case** and to spaces around them. In
   today's tool "chairperson" is a role that nobody has, so a group of ministry
   leaders would be emptied.
6. **`googlemail.com` is one of Google's mail domains at first.** Today's tool
   starts with `gmail.com` alone.

## The forms

They are generated from the settings (see [modules](../modules/spec.md)).

- **A rule:** Google Group, On, Sources, Always members, Always owners,
  Who is told of changes, Note. A new rule is off. The note says what the group is
  for, and is in the mail on its changes.
- **The module:** leader roles, and Google's mail domains.

## What changes from the CLI tool

- **Config** moves from YAML to the generated UI. Where each part goes:

| Today | In a rule |
|---|---|
| `ministries` | a source Ministries |
| `workgroups`, each "X" | a source Workgroup, with "`X Ldr`" and "`X Leader`" as its leaders' workgroups |
| selector `ministry_chair` | Ministry leaders; everybody is an owner |
| selector `all_ministry_chairs` | Ministry leaders; By domain with `staff_owner_domains`, or Nobody where that is empty |
| selector `ministry_role` | Ministry roles: `member_roles` are the members' roles, `leader_roles` the owners' |
| `static_members` | Always members, Always owners |
| `notify`, `purpose` | Who is told of changes, Note |

- **Leader workgroups:** today's tool finds the siblings "`X Ldr`" and
  "`X Leader`" by name, so a rename breaks the pair. A source holds their IDs
  instead. "X" itself can be left out, as today it need not exist. The legacy
  importer fills these from the naming convention (see
  [legacy YAML import](../modules/spec.md#legacy-yaml-import)).
- **No name patterns:** each source has a list of ministries, chosen with the
  [picker](../modules/spec.md#pickers), in place of `ministry_prefix` and
  `ministry_pattern` (see
  [no name patterns](../modules/spec.md#no-name-patterns-in-stored-config)).
- **Dry run** becomes Preview.
- **Notifications** go through the core send-email service (`ctx.mail`; see
  [providers](../providers/spec.md#mail)).

Parity target: a real parish config with 102 group rules.
