# Stewardship help audit

[Keeping help accurate](../specs/stewardship/ui/spec.md#keeping-help-accurate) ·
[#3017](https://github.com/epiphany40223/parishkit/issues/3017)

The pull request help check keeps the Admin portal's help topics in step with
the code, one change at a time. This audit is its backstop. It reads every
topic against what the code does now, and finds drift that slipped past the
check, such as behaviour that a shared file or an uncovered module changed.

## When to run it

- Before each campaign, in time to fix what it finds before the invitation
  goes out.
- After each batch of UI revamp work.
- Whenever someone asks for it. It has no schedule.

## Steps

1. From an up-to-date checkout of `main`, list what each topic covers:
   `python -m parishkit.stewardship.help.coverage --list`. Each topic is
   listed with its audience, phase, pages, files and spec sections. The
   topics are in `src/parishkit/stewardship/help/en/`.
2. Read each topic beside its files and spec sections, starting with the
   topics for the coming phase (`before`, then `any`, `during` and `after`).
   For each sentence that says what happens or what to do, check what the
   code does. For a guide or the glossary, which has no files of its own,
   read the pages and topics it links.
3. For each mismatch, record the topic file and line, what the topic says,
   what the code does (file and line, or the spec section), and wording that
   would be accurate. Keep to the topic's audience and voice
   ([Help](../specs/stewardship/ui/spec.md#help)).
4. Confirm each mismatch with a second, independent read before filing it.
   Give the second reader the topic line and the code only, not the first
   reader's conclusion. Drop what the second read does not confirm.
5. File one issue for each confirmed mismatch, labelled `stewardship` and
   one `timing: …` label, with the evidence and the suggested wording, and
   add it to the
   [project board](https://github.com/orgs/epiphany40223/projects/1)
   ([tracking post-launch work](../plans/stewardship/v1-launch.md#tracking-post-launch-work)).
6. Where a mismatch came from code that no topic covered, the fix also adds
   that path to the topic's `covers` front matter, or the governing spec
   section to its `specs`, so the help check catches the next change.
7. When a kind of drift could be caught by a test, such as a limit quoted in
   help that lives in configuration, file an issue for a guard of that kind
   rather than relying on the next audit.

## Running it with an agent

An agent can run the audit. Give it this guide, and have a second, separate
agent do the confirming read in step 4, with only each finding's topic line
and code. The first agent files nothing until the second has confirmed it.
