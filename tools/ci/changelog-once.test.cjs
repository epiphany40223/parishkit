// What changelog-once.cjs does to the requests Release Please sends (#3444):
// `node --test tools/ci/changelog-once.test.cjs`, which CI's commits job runs.
// The requests have the form that release-please 17.12.0, in the pinned
// action, gives them. tests/test_changelog_once.py has the rule itself.

"use strict";

const assert = require("node:assert/strict");
const child = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { beforeEach, test } = require("node:test");

const API = "https://api.github.com/repos/o/r";
const SITE = "https://github.com/o/r/commit";
const OLD = "## [1.0.0](x) (2054-09-01)\n\n\n### Bug Fixes\n\n* a ([1](x))";
const PATH = process.env.PATH;

const repository = fs.mkdtempSync(path.join(os.tmpdir(), "changelog-once-"));
process.on("exit", () => fs.rmSync(repository, { recursive: true }));
process.chdir(repository);

function git(...args) {
  const who = ["-c", "user.name=T", "-c", "user.email=t@example.org"];
  return child.execFileSync("git", [...who, ...args], { encoding: "utf8" }).trim();
}

function commit(message) {
  git("commit", "-q", "--allow-empty", "-m", message);
  return git("rev-parse", "HEAD");
}

// A pull request of one commit, merged.
git("init", "-q", "-b", "main");
commit("chore: start");
git("switch", "-q", "-c", "topic");
const own = commit("fix: a ⚠");
git("switch", "-q", "main");
git("merge", "-q", "--no-ff", "-m", "Merge pull request #1\n\nfix: a ⚠", "topic");
const merge = git("rev-parse", "HEAD");

const entry = (sha) => `* a ⚠ ([${sha.slice(0, 7)}](${SITE}/${sha}))`;
const head = "## [1.0.1](x) (2054-10-01)\n\n\n### Bug Fixes\n\n";
const twice = `${head}${entry(merge)}\n${entry(own)}`;
const listed = `${head}${entry(merge)}`;
const changelog = (section) => `# Changelog\n\n${section}\n\n${OLD}\n`;
const description = (section) => `:robot:\n---\n\n\n${section}\n\n---\nBy a robot`;
const overflow = (section) =>
  Buffer.from(description(section), "binary").toString("base64");

let sent, output;

// Load the script afresh, around a fetch that records what it is given.
function load() {
  sent = [];
  output = path.join(repository, "output");
  fs.writeFileSync(output, "");
  process.env.GITHUB_OUTPUT = output;
  process.env.PATH = PATH;
  globalThis.fetch = async (url, options) => sent.push([url, options]);
  delete require.cache[require.resolve("./changelog-once.cjs")];
  require("./changelog-once.cjs");
}

beforeEach(load);

async function send(method, url, body) {
  const options = { method, headers: { a: "b" }, body: JSON.stringify(body) };
  await fetch(url, options);
  const [address, { body: text, ...rest }] = sent.at(-1);
  assert.equal(address, url);
  assert.deepEqual(rest, { method, headers: { a: "b" } });
  return JSON.parse(text);
}

// A build's requests, in order, with the section each carries.
async function build(section) {
  const version = { path: "src/version.py", content: `VERSION = "1.0.1"\n${twice}` };
  return [
    await send("POST", `${API}/git/trees`, {
      tree: [{ path: "docs/a.md", content: changelog(section) }, version],
      base_tree: "1",
    }),
    await send("PATCH", `${API}/pulls/7`, { title: "t", body: description(section) }),
    await send("POST", `${API}/pulls`, { title: "t", body: description(section) }),
  ];
}

test("the changelog and the description list a change once", async () => {
  const [tree, updated, created] = await build(twice);
  assert.equal(tree.tree[0].content, changelog(listed));
  assert.ok(tree.tree[1].content.endsWith(twice));
  assert.equal(tree.base_tree, "1");
  assert.deepEqual(updated, { title: "t", body: description(listed) });
  assert.deepEqual(created, updated);
  assert.equal(fs.readFileSync(output, "utf8"), "changelog_once=true\n");
});

test("a description too long for GitHub is cleaned in its file", async () => {
  const url = `${API}/contents/release-notes.md`;
  const { content } = await send("PUT", url, { content: overflow(twice) });
  assert.equal(content, overflow(listed));
  // The changelog file has yet to be cleaned.
  assert.equal(fs.readFileSync(output, "utf8"), "");
  const body = "This release is too large to preview. View it here: u";
  assert.deepEqual(await send("PATCH", `${API}/pulls/7`, { body }), { body });
});

test("every other request is passed on as it is", async () => {
  for (const url of [`${API}/git/commits`, `${API}/issues/7`, "https://a/graphql"]) {
    assert.deepEqual(await send("POST", url, { body: twice }), { body: twice });
  }
  await fetch(`${API}/pulls`);
  assert.deepEqual(sent.at(-1), [`${API}/pulls`, undefined]);
});

test("a failure sends what Release Please wrote, and sets no output", async () => {
  // A commit the checkout does not have; then a Python that fails, and ones
  // that succeed with nothing, half the section, or something else.
  const unknown = `${twice}\n${entry("0".repeat(40))}`;
  const bin = path.join(repository, "bin");
  fs.mkdirSync(bin);
  for (const script of ["", "exit 1", "exit 0", "head -n 4", "echo odd; cat"]) {
    load();
    const section = script ? twice : unknown;
    if (script) {
      const python = path.join(bin, "python3");
      fs.writeFileSync(python, `#!/bin/sh\n${script}\n`, { mode: 0o755 });
      process.env.PATH = `${bin}:${PATH}`;
    }
    const [tree, updated, created] = await build(section);
    assert.equal(tree.tree[0].content, changelog(section), script);
    assert.equal(updated.body, description(section));
    assert.equal(created.body, description(section));
    assert.equal(fs.readFileSync(output, "utf8"), "");
  }
});

test("a Python past its limit is killed, and the log says so", async (t) => {
  // The clock and the call are stubs: nothing is started or killed.
  t.mock.timers.enable({ apis: ["Date"] });
  const run = t.mock.method(child, "execFileSync", () => {
    t.mock.timers.tick(120_000);
    throw new Error("spawnSync python3 ETIMEDOUT");
  });
  const log = t.mock.method(console, "log", () => {});
  load();
  const [tree, updated] = await build(twice);
  assert.equal(tree.tree[0].content, changelog(twice));
  assert.equal(updated.body, description(twice));
  assert.equal(run.mock.callCount(), 1);
  const { timeout, killSignal } = run.mock.calls[0].arguments[2];
  assert.deepEqual([timeout, killSignal], [120_000, "SIGKILL"]);
  assert.match(log.mock.calls[0].arguments[0], /python3 ETIMEDOUT \(after 120 s;.* 120 s\)$/);
});

test("a request of another form is sent as it is", async () => {
  for (const body of [{}, { tree: [{}] }, []]) {
    assert.deepEqual(await send("POST", `${API}/git/trees`, body), body);
  }
  await fetch(`${API}/pulls/7`, { body: "not JSON" });
  assert.deepEqual(sent.at(-1), [`${API}/pulls/7`, { body: "not JSON" }]);
});
