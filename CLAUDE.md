# Agent and Developer Instructions

ParishKit contains reusable Python automation for Catholic parishes.

- Keep package code parish-neutral.
- Target Python 3.12 or newer.
- Store shared code under `src/parishkit`.
- Store executable wrappers under `scripts/<tool-name>/`.
- Store project documentation under `docs/`, and design and behavior
  specifications under `docs/specs/` (each spec file named `spec.md`). Keep
  them cross-linked and avoid duplicating prose across specs; link to another
  spec rather than copying text so the copies cannot drift.
- Read the governing UI conventions spec before any UI work:
  - ParishKit-wide, for Sync, every new product and every Stewardship page
    on a new base template:
    [docs/specs/ui-conventions/spec.md](docs/specs/ui-conventions/spec.md).
    Its rules carry IDs (such as `UI-R-010`); cite them in code comments,
    tests and reviews. It outranks product UI specs on general rules.
  - Sync's own UI:
    [docs/specs/sync/ui/spec.md](docs/specs/sync/ui/spec.md), which holds
    only Sync-specific UI and its recorded exceptions.
  - Stewardship's own UI, on its new base templates:
    [docs/specs/stewardship/ui/spec.md](docs/specs/stewardship/ui/spec.md),
    which names those templates and holds the recorded exceptions.
  - Stewardship's classic pages, until each is converted (#2420), and the
    rules that stay Stewardship's own:
    [docs/specs/stewardship/ui-conventions/spec.md](docs/specs/stewardship/ui-conventions/spec.md).
    It has precedence over Stewardship feature specs; feature-specific UX
    stays in its feature spec.
  - A Stewardship page's base template says which spec governs its look and
    layout, except the Admin shell, which Stewardship's own UI spec governs
    on every Admin page; behaviour rules that did not change stay in force
    on both.
  - New general rules go in the top-level spec (Stewardship-only general
    rules in Stewardship's conventions spec), never in a product or feature
    spec; other specs link to the rule instead of restating it.
- Read the security spec,
  [docs/specs/security/spec.md](docs/specs/security/spec.md), before work
  that touches authentication, sessions, secrets or credentials, or access
  control. Its rules carry IDs (such as `SEC-R-001`); cite them in code
  comments, tests and reviews. New product-neutral security rules go there,
  never in a product spec.
- Keep command behavior in `src/parishkit` modules exposed through console
  entry points; wrapper scripts should only delegate to package code.
- Sync's host tools (installer, host command, updater) are a deliberate
  exception to this file's console-entry-point, shared-helper and
  PARISHKIT_ROOT rules: see
  [host tooling](docs/specs/sync/host-tooling/spec.md#departures-from-the-repositorys-conventions).
  The shared installer and updater of the draft
  [host-tooling spec](docs/specs/host-tooling/spec.md) are built from
  them, and that exception's fixed paths, and so its PARISHKIT_ROOT
  part, extend to their own files (that spec's P-13, decided
  2026-12-15).
- Statements, a desktop app, is an exception to the console-entry-point rule
  (Administrator, 2026-12-18,
  [#3413](https://github.com/epiphany40223/parishkit/issues/3413)): it ships
  only as built Windows and macOS apps, and runs from a checkout as
  `python -m parishkit.statements`. An entry point would put a desktop app
  into both server images.
- Do not commit credentials, secrets, local logs, caches, generated reports, or
  local runtime configuration.
- Put parish-specific mappings and operational settings in YAML configuration.
- Use `/opt/parishkit/{config,credentials,cache,logs,reports,run}` as the
  fallback deployment root. If `PARISHKIT_ROOT` is set, all ParishKit default
  paths must be rooted under that directory instead. Every runtime path must
  still be overridable by CLI option or YAML config.
- Use shared CLI, logging, configuration, retry, and authentication helpers.
- Shared `parishkit.cli`, `parishkit.config`, `parishkit.logging`, and
  `parishkit.retry` helpers are the default place for common option parsing,
  YAML loading, startup validation, logging, Slack notification, and retry
  behavior.
- New wrapper scripts must start with `#!/usr/bin/env python3` and have their
  executable bit set.
- Do not add ad hoc `sys.path` changes to import package code.
- Use `ruff` and `pytest` for local validation.
- Match CI locally with:
  - `python -m ruff check .`
  - `python -m ruff format --check .`
  - `python -m pymarkdown --config .pymarkdown.json scan $(git ls-files '*.md')`
  - `python -m pytest`
  - `python -m pytest tests --ds parishkit.sync.settings.test`
- Normal CI must not require real ParishSoft, Google, Constant Contact, Slack,
  or email-provider credentials.
- Credential-dependent validation belongs in documented, human-run smoke-test
  tools that read credentials at runtime, redact sensitive output, and stay out
  of normal CI.
- REST API usage may be modernized during migration when current supported APIs
  or client-library patterns are better than old script patterns; preserve
  behavior unless the intentional change is documented.
- Preserve existing tool behavior unless an intentional behavior change is
  requested or documented.
- Stewardship is in production (since October 3, 2026). Every schema change
  follows the
  [post-launch schema policy](docs/specs/stewardship/operations/spec.md#post-launch-schema-policy):
  a new forward migration with a frozen SQL file, never an edit to an applied
  migration. Never infer permission to delete existing databases from this
  policy.
- Stewardship v1 launched on October 3, 2026. Choose post-launch work from the
  [Stewardship roadmap project board](https://github.com/orgs/epiphany40223/projects/1)
  (Status and Timeframe fields);
  the [v1 launch scope](docs/plans/stewardship/v1-launch.md) records what
  launched and what was deferred. Production deploys happen only when the
  Administrator approves them.
- Stewardship implementation follows its
  [automated delivery cycle](docs/plans/stewardship/overall.md#automated-phase-delivery-cycle),
  including smaller coherent PRs, correction-focused review rounds, and the
  human's standing merge/continue authority. Preserve full integrated gate
  reviews and explicit production-readiness, deployment and release boundaries.
- Stewardship follow-up work is tracked in GitHub issues labeled
  `stewardship` plus one `timing: …` label, which appear on the
  [project board](https://github.com/orgs/epiphany40223/projects/1); labels and
  filing conventions are in
  [Tracking post-launch work](docs/plans/stewardship/v1-launch.md#tracking-post-launch-work).
  Link PRs to their issue (`Closes #N`). Record each new deferred idea as an
  issue with full context, analysis and rejected approaches, and add it to the
  board. Keep host addresses, deployment identifiers and credentials out of
  issues; this repository is public.
- Keep Stewardship's Admin help accurate in the PR that changes the
  behaviour it describes, and file an issue for stale help you notice outside
  your change; see
  [Keeping help accurate](docs/specs/stewardship/ui/spec.md#keeping-help-accurate).
- Prefer shorter, simpler code when it remains clear, especially when that
  makes behavior easier to unit test. This code does not require ultra-high
  performance, but avoid gratuitously careless inefficiency.
- Comment code for long-term maintainability. In general, functions that are
  three or more lines long should at least have a short docstring explaining
  their purpose. Longer or more complicated functions should have more thorough
  explanations. Use inline comments when code is long, complicated, or has
  subtle or non-obvious rationale, so future maintainers understand why the
  code is shaped the way it is.
- `main` is production. This repository does not use release branches.
- Do work on a topic branch named `pr/<short-topic>` and land it through a
  GitHub pull request. Do not commit directly to `main`.
- Working in git worktrees is fine, especially when coordinating with multiple
  agents or teams. When working in a worktree, avoid repo-global commands such
  as `git stash` or `git worktree prune`.
- Stewardship, Sync and Statements have separate semantic versions, tagged
  `stewardship-vX.Y.Z`, `sync-vX.Y.Z` and `statements-vX.Y.Z`. Merging a
  product's Release Please pull request releases it and creates its tag (see
  [Versioning and releases](docs/specs/intro/spec.md#versioning-and-releases)).
  Do not merge one unless a human has authorized that release. Never create or
  push a release tag by hand, and never edit a version file or changelog by
  hand.
- Never merge Dependabot's monthly GitHub Actions pull request: take its
  pins into a signed-off pull request of your own and close it, as
  [Updating GitHub Actions](docs/specs/intro/spec.md#updating-github-actions)
  describes.
- Sign off every commit. Each commit needs a `Signed-off-by:` line per the
  Contributor's Declaration; use `git commit -s`. Commits without it are not
  accepted. This applies to AI-assisted work too: the human submitter certifies
  the contribution. Use your real name and email.
- Write every commit message in Conventional Commits form, following
  [Commit messages](docs/specs/intro/spec.md#commit-messages), which lists
  the allowed types and scopes and says when to use `feat` or `fix`: a
  header `type(scope): description` of at most 72 characters saying what
  changed, such as `fix(stewardship): keep the reminder date`, then a blank
  line, then a body explaining why.
- A breaking change (`!` after the type or scope, or a `BREAKING CHANGE:`
  footer) is only a release whose upgrade needs manual prerequisites or that
  drops a supported platform. An internal code or API change is never
  breaking.
- CI's `commits` job checks every commit a pull request adds against these
  rules, including the sign-off trailer and the ban on AI attribution; a
  failure blocks merging.
- Do not add AI tooling attribution to commits. Do not include `Co-Authored-By:`
  trailers for AI tools or "Generated with" trailers.
- Wrap commit message body lines at 75 characters; only a line holding a URL,
  or a trailer ending in an address, may be longer.
- Use an editor or message file for multi-line commit messages; avoid relying
  on inline `\n` sequences in command-line arguments.
- One logical change per commit. Keep incidental drive-by fixes as standalone
  commits, separate from the main change, so each can be reviewed and bisected
  on its own.
- Squash fixup commits appropriately before pull requests are merged into their
  target branches. CI fails a `fixup!`, `squash!` or `amend!` commit, so
  squash them before pushing for review.
- GitHub issue and pull request descriptions should use one line per paragraph
  and let GitHub render wrapping.
