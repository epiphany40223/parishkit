// Sample messages pin commitlint.config.mjs (#3241). Run after
// `npm ci --ignore-scripts --prefix tools/ci/commitlint` with
// `node --test tools/ci/commitlint/commitlint.test.mjs`; CI's commits job
// runs it before checking a pull request's commits, so a rule that stops
// biting fails there first.
import assert from "node:assert/strict";
import { test } from "node:test";

import load from "@commitlint/load";
import lint from "@commitlint/lint";

const SIGN_OFF = "Signed-off-by: A Contributor <contributor@example.org>";

// The loaded configuration, and lint options built from it as
// @commitlint/cli builds them, so these verdicts are the CI job's.
const config = await load(
  {},
  { file: "commitlint.config.mjs", cwd: import.meta.dirname },
);
const options = {
  parserOpts: config.parserPreset?.parserOpts ?? {},
  plugins: config.plugins,
  ignores: config.ignores ?? [],
  defaultIgnores: config.defaultIgnores !== false,
};

/** Lint MESSAGE; return its error rule names (empty when it passes). */
async function errors(message) {
  const result = await lint(message, config.rules, options);
  assert.deepEqual(result.warnings, [], "the rules give no mere warnings");
  return result.errors.map((error) => error.name).sort();
}

/** A message from a header, body paragraphs and a trailer paragraph. */
function message(header, ...paragraphs) {
  return [header, ...paragraphs].join("\n\n") + "\n";
}

const BODY = "Explain why the change was made, wrapped near 75 columns.";

test("a typed, scoped, signed-off message passes", async () => {
  for (const header of [
    "feat(stewardship): add a reminder preview",
    "fix(sync): retry a timed-out ParishSoft read",
    "docs: switch commit messages to Conventional Commits",
    "ci: check commit messages against Conventional Commits",
    "build(deps): upgrade Django to 5.2.20",
    "refactor(ui): rename the shared table helper",
    "revert: feat(stewardship): add a reminder preview",
  ]) {
    assert.deepEqual(await errors(message(header, BODY, SIGN_OFF)), [], header);
  }
});

test("every listed type and scope passes", async () => {
  const { types, scopes } = (
    await import("./conventions.json", { with: { type: "json" } })
  ).default;
  for (const type of types) {
    assert.deepEqual(await errors(message(`${type}: do it`, SIGN_OFF)), [], type);
  }
  for (const scope of scopes) {
    const header = `fix(${scope}): do it`;
    assert.deepEqual(await errors(message(header, SIGN_OFF)), [], header);
  }
});

test("a header without a known type fails", async () => {
  // Today's area prefixes are scopes now, not types.
  for (const header of [
    "add a reminder preview",
    "stewardship: add a reminder preview",
    "tests: cover the reminder preview",
    "feature(sync): add a page",
  ]) {
    assert.ok((await errors(message(header, SIGN_OFF))).length > 0, header);
  }
  assert.deepEqual(await errors(message("stewardship: add X", SIGN_OFF)), [
    "type-enum",
  ]);
});

test("an unlisted scope fails", async () => {
  assert.deepEqual(await errors(message("fix(tests): cover X", SIGN_OFF)), [
    "scope-enum",
  ]);
  assert.deepEqual(
    await errors(message("fix(Stewardship): add X", SIGN_OFF)),
    ["scope-case", "scope-enum"],
  );
});

test("a header over 72 characters fails", async () => {
  const fits = `fix: ${"x".repeat(67)}`;
  assert.equal(fits.length, 72);
  assert.deepEqual(await errors(message(fits, SIGN_OFF)), []);
  assert.deepEqual(await errors(message(`${fits}x`, SIGN_OFF)), [
    "header-max-length",
  ]);
});

test("a body line over 75 characters fails unless it holds a URL", async () => {
  const fits = "y".repeat(75);
  assert.deepEqual(await errors(message("fix: x", fits, SIGN_OFF)), []);
  assert.deepEqual(await errors(message("fix: x", `${fits}y`, SIGN_OFF)), [
    "line-max-length",
  ]);
  const url = `See https://example.org/${"z".repeat(80)} for the details.`;
  assert.deepEqual(await errors(message("fix: x", url, SIGN_OFF)), []);
  const long = `Signed-off-by: ${"N".repeat(70)} <a@example.org>`;
  assert.deepEqual(await errors(message("fix: x", BODY, long)), []);
  // A long trailer without an address is held to the limit.
  const refs = `Refs: ${"#1234 ".repeat(14)}`;
  assert.deepEqual(await errors(message("fix: x", BODY, `${refs}\n${SIGN_OFF}`)), [
    "line-max-length",
  ]);
});

test("the line-length failure names each line's number and length", async () => {
  const result = await lint(
    message("fix: x", `${"a".repeat(76)}\nshort\n${"b".repeat(80)}`, SIGN_OFF),
    config.rules,
    options,
  );
  const [error] = result.errors;
  assert.equal(error.name, "line-max-length");
  assert.match(error.message, /line 3 \(76 > 75\): "a{40}\.\.\."/);
  assert.match(error.message, /line 5 \(80 > 75\): "b{40}\.\.\."/);
});

test("git's comment lines and the verbose diff are not checked", async () => {
  // Only a commit-msg hook (commitlint --edit) sees them: git strips them
  // from the stored message.
  const edited = [
    "fix: x",
    "",
    BODY,
    "",
    SIGN_OFF,
    `# Please enter the commit message for your changes. ${"#".repeat(40)}`,
    "#\tmodified:   a/file/with/a/very/long/path/that/goes/on/and/on/and/on.py",
    "# ------------------------ >8 ------------------------",
    `+${"z".repeat(120)}`,
    "",
  ].join("\n");
  assert.deepEqual(await errors(edited), []);
  // A line that only starts with "#" is text, and checked.
  const issue = `#3241 ${"y".repeat(76)}`;
  assert.deepEqual(await errors(message("fix: x", issue, SIGN_OFF)), [
    "line-max-length",
  ]);
});

test("a CRLF message is checked like an LF one", async () => {
  const crlf = message("fix: x", BODY, SIGN_OFF).replaceAll("\n", "\r\n");
  assert.deepEqual(await errors(crlf), []);
  assert.deepEqual(await errors(`fix: x\r\n${BODY}\r\n\r\n${SIGN_OFF}\r\n`), [
    "blank-line-after-header",
  ]);
});

test("a body line opening with 'word: ' is still body", async () => {
  // commitlint's parser starts the footer at such a line; the length and
  // blank-line rules read the raw lines instead, so neither is fooled.
  const wrapped = [
    "Measured in the browser image, the refusals wrap the same",
    "way: all of them at 320 px, and the link's at 390 px.",
  ].join("\n");
  assert.deepEqual(await errors(message("fix: x", wrapped, SIGN_OFF)), []);
  const tooLong = `${wrapped}\n${"y".repeat(76)}`;
  assert.deepEqual(await errors(message("fix: x", tooLong, SIGN_OFF)), [
    "line-max-length",
  ]);
  assert.deepEqual(await errors(`fix: x\nway: on line two\n\n${SIGN_OFF}\n`), [
    "blank-line-after-header",
  ]);
});

test("a message without a sign-off fails", async () => {
  assert.deepEqual(await errors(message("fix: x", BODY)), ["signed-off-by"]);
  // The sign-off must be in the trailers, not quoted in the body.
  const quoted = `${SIGN_OFF}\nwas missing from the last commit.`;
  assert.deepEqual(await errors(message("fix: x", quoted, BODY)), [
    "signed-off-by",
  ]);
  // Other trailers may follow it.
  assert.deepEqual(
    await errors(message("fix: x", BODY, `${SIGN_OFF}\nRefs: #3241`)),
    [],
  );
});

test("AI attribution fails", async () => {
  for (const trailer of [
    // By an AI tool's or bot's address, whatever the display name.
    "Co-Authored-By: Claude <noreply@anthropic.com>",
    "Co-Authored-By: Claude Opus 4.5 <noreply@anthropic.com>",
    "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>",
    "Co-authored-by: copilot-swe-agent[bot] <198982749+copilot-swe-agent[bot]@users.noreply.github.com>",
    "Co-authored-by: devin-ai-integration[bot] <158243242+devin-ai-integration[bot]@users.noreply.github.com>",
    "Co-authored-by: Cursor Agent <cursoragent@cursor.com>",
    // By a tool's full name, whatever the address.
    "Co-authored-by: Claude Code <someone@example.org>",
    "Co-authored-by: GitHub Copilot <someone@example.org>",
    "Co-authored-by: Devin AI <devin@example.org>",
    "Co-authored-by: Grok <x@x.ai>",
    "Co-authored-by: Windsurf <someone@example.org>",
    "Co-authored-by: Amazon Q Developer <someone@example.org>",
    "Co-developed-by: Gemini <someone@example.org>",
    "Assisted-by: ChatGPT",
    "Assisted-by: Cursor",
    "Generated-by: OpenAI Codex",
    // A Generated-with trailer credits a tool whatever it names.
    "Generated-with: Claude Code",
    "Generated-with: some assistant",
  ]) {
    assert.deepEqual(
      await errors(message("fix: x", BODY, `${trailer}\n${SIGN_OFF}`)),
      ["no-ai-attribution"],
      trailer,
    );
  }
  for (const line of [
    "🤖 Generated with [Claude Code](https://claude.com/claude-code)",
    "Generated with an assistant",
    "Generated by Gemini from the issue text.",
  ]) {
    assert.deepEqual(
      await errors(message("fix: x", BODY, line, SIGN_OFF)),
      ["no-ai-attribution"],
      line,
    );
  }
});

test("a human co-author passes, whatever their name", async () => {
  for (const human of [
    "Co-authored-by: A Person <person@example.org>",
    "Co-authored-by: Claude Dupont <claude.dupont@example.fr>",
    "Co-authored-by: Claudette Ng <claudette@example.org>",
    "Co-authored-by: Devin Smith <devin@example.org>",
    "Co-authored-by: Devin Smith <12345+devinsmith@users.noreply.github.com>",
    "Co-authored-by: Pat Lee <pat@cursorlabs.example>",
    "Assisted-by: Claude Martin <claude.martin@example.org>",
  ]) {
    assert.deepEqual(
      await errors(message("fix: x", BODY, `${human}\n${SIGN_OFF}`)),
      [],
      human,
    );
  }
  // Naming a tool in the body is not attribution, nor is a wrapped body
  // line that starts with "generated with", or a "Generated by" line that
  // names no AI tool.
  for (const body of [
    "Pin the Copilot review action; generated files stay out.",
    "Keep the files that the fixture script writes, the ones\ngenerated with the old template, out of the image.",
    "Generated by the fixture script, the samples stay.",
  ]) {
    assert.deepEqual(await errors(message("fix: x", body, SIGN_OFF)), [], body);
  }
});

test("a breaking change uses ! or a BREAKING CHANGE footer", async () => {
  // Breaking means an upgrade with manual prerequisites, or a dropped
  // platform (docs/specs/intro/spec.md#commit-messages); never an internal
  // code or API change. commitlint cannot tell which, so only the form is
  // checked here.
  const footer = `BREAKING CHANGE: the upgrade needs PostgreSQL 17 first.\n${SIGN_OFF}`;
  assert.deepEqual(
    await errors(message("feat(stewardship)!: require PostgreSQL 17", SIGN_OFF)),
    [],
  );
  assert.deepEqual(
    await errors(message("feat(sync): require Podman 5", BODY, footer)),
    [],
  );
});

test("a scope, when given, is one listed word", async () => {
  // scope-enum passes an empty scope, which Release Please cannot parse.
  assert.deepEqual(await errors(message("fix(): keep the date", SIGN_OFF)), [
    "scope-single",
  ]);
  for (const header of [
    "fix( ): keep the date",
    "fix(sync,ui): x",
    "fix(sync/ui): x",
    "fix(sync, ui): x",
  ]) {
    assert.ok((await errors(message(header, SIGN_OFF))).includes("scope-single"), header);
  }
  assert.deepEqual(await errors(message("fix(sync)!: x", SIGN_OFF)), []);
});

test("blank lines must separate the header, body and trailers", async () => {
  assert.deepEqual(await errors(`fix: x\n${BODY}\n\n${SIGN_OFF}\n`), [
    "blank-line-after-header",
  ]);
  // A header alone, signed off, is fine.
  assert.deepEqual(await errors(message("docs: fix a typo", SIGN_OFF)), []);
});

test("a subject starts in lower case and has no trailing period", async () => {
  // config-conventional refuses a sentence-case subject, even when its
  // first word is a name: reword so the name comes later. A name inside
  // the subject is fine.
  for (const header of ["fix: Retry a read", "fix(parishsoft): ParishSoft reads retry"]) {
    assert.deepEqual(await errors(message(header, SIGN_OFF)), ["subject-case"], header);
  }
  assert.deepEqual(
    await errors(message("fix: retry a timed-out ParishSoft read", SIGN_OFF)),
    [],
  );
  assert.deepEqual(await errors(message("fix: retry a read.", SIGN_OFF)), [
    "subject-full-stop",
  ]);
});

test("git's own merge, revert and fixup messages are checked too", async () => {
  // Nothing is skipped by its text, so these fail like any other header
  // without a type; the commits job skips only real merge commits, by
  // their parents (git rev-list --no-merges).
  for (const header of [
    "Merge pull request #3237 from epiphany40223/pr/duid-wording",
    "Merge branch 'main' into pr/conventional-commits",
    "Merge the helpers into one module",
    'Revert "feat(stewardship): add a reminder preview"',
    "Revert the reminder change",
    'Reapply "feat(stewardship): add a reminder preview"',
    "fixup! fix(sync): keep the date",
    "squash! fix(sync): keep the date",
    "amend! fix(sync): keep the date",
  ]) {
    assert.ok((await errors(message(header, BODY, SIGN_OFF))).length > 0, header);
  }
  // Every rule runs, the sign-off and AI attribution rules included.
  const bypass = message(
    "Merge the helpers into one module",
    "Co-Authored-By: Claude <noreply@anthropic.com>",
  );
  const found = await errors(bypass);
  assert.ok(found.includes("no-ai-attribution"), found);
  assert.ok(found.includes("signed-off-by"), found);
  // A revert reworded the Conventional Commits way passes.
  const reverted = "This reverts commit 5f5f8538b8a0c1d2e3f4a5b6c7d8e9f0a1b2c3d4.";
  assert.deepEqual(
    await errors(message("revert: feat(stewardship): add a reminder preview", reverted, SIGN_OFF)),
    [],
  );
});
