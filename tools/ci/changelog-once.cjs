// Lists each change once in what Release Please writes (#3444;
// docs/specs/intro/spec.md, "What Release Please reads").
//
// release-please.yml's build loads this into the pinned Release Please action
// (NODE_OPTIONS --require), which has no setting for it. Just before the action
// sends the new version's section, it loses its repeats wherever it is written:
// the changelog file, the pull request's description, and the file that holds a
// description too long for GitHub. `release_please.py once`, beside this file,
// decides what repeats.
//
// Nothing here may stop a release: from the first failure on, the action sends
// what it wrote, and the workflow warns because the step output changelog_once
// is missing. The action's token never reaches Python.

"use strict";

const { execFileSync } = require("node:child_process");
const { appendFileSync } = require("node:fs");
const path = require("node:path");

// A version's section: its heading, and the lines up to the next version's
// heading or the rule below the notes in a description.
const SECTION = /^###? \[?\d+\.\d+\.\d+.*(?:\n(?!###? \[?\d|---$).*)*/m;
const LIMIT_SECONDS = 120;
const sections = new Map();
const cleaned = new Set();
let failed = false;

// What a section says: each of its lines once, without an entry's links.
function says(section) {
  const words = section.replace(/ \(\[[0-9a-f]+\]\(.*/g, "");
  return [...new Set(words.split("\n"))].join("\n");
}

// The section with each change once. Each is asked for once, so every place
// it is written in gets the same. Python only reads, so past its limit it is
// killed at once: nothing it does can hold the action.
function once(section) {
  if (!sections.has(section)) {
    const { PATH, HOME } = process.env;
    const listed = execFileSync(
      "python3",
      [path.join(__dirname, "release_please.py"), "once"],
      {
        input: section,
        encoding: "utf8",
        // Git never asks GitHub for a commit that the checkout does not have.
        env: { PATH, HOME, PYTHONUTF8: "1", GIT_NO_LAZY_FETCH: "1" },
        stdio: ["pipe", "pipe", "inherit"],
        timeout: LIMIT_SECONDS * 1000,
        killSignal: "SIGKILL",
      },
    );
    if (says(listed) !== says(section)) {
      throw new Error("release_please.py once changed more than repeats");
    }
    sections.set(section, listed);
  }
  return sections.get(section);
}

// The text with its section changed; place is what the text is for.
function rewrite(text, place) {
  return text.replace(SECTION, (found) => {
    const section = found.trimEnd();
    const listed = once(section);
    cleaned.add(place);
    return listed + found.slice(section.length);
  });
}

// A request's body with the section changed, if it is one that writes it.
function changed(url, text) {
  const body = JSON.parse(text);
  if (/\/git\/trees$/.test(url)) {
    for (const file of body.tree) {
      if (file.path.endsWith(".md")) file.content = rewrite(file.content, "file");
    }
  } else if (/\/pulls(\/\d+)?$/.test(url)) {
    body.body = rewrite(body.body, "description");
  } else {
    // Release Please encodes the long description as Latin-1.
    const notes = Buffer.from(body.content, "base64").toString("latin1");
    const listed = rewrite(notes, "description");
    body.content = Buffer.from(listed, "latin1").toString("base64");
  }
  return JSON.stringify(body);
}

const WRITES = /\/(git\/trees|pulls(\/\d+)?|contents\/release-notes\.md)$/;
const send = globalThis.fetch;

globalThis.fetch = (url, options) => {
  if (!failed && typeof options?.body === "string" && WRITES.test(url)) {
    const started = Date.now();
    try {
      const body = changed(String(url), options.body);
      if (cleaned.size === 2) {
        appendFileSync(process.env.GITHUB_OUTPUT, "changelog_once=true\n");
        cleaned.clear();
      }
      options = { ...options, body };
    } catch (error) {
      failed = true;
      const seconds = (Date.now() - started) / 1000;
      console.log(
        `The changelog keeps its repeats: ${error.message}` +
          ` (after ${seconds} s; Python's limit is ${LIMIT_SECONDS} s)`,
      );
    }
  }
  return send(url, options);
};
