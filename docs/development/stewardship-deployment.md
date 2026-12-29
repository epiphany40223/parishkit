# Stewardship deployment metadata

This documents the implemented portion of
[ARC-02](../tasks/stewardship/architecture.md#arc-02-shared-cli-configuration-paths-and-app-startup).
The [architecture specification](../specs/stewardship/architecture/spec.md#configuration-and-secrets)
owns the separation of deployment input, authoritative parish YAML, database
runtime state, and credential files.

## Input and precedence

The `deployment` mapping in a shared ParishKit YAML file accepts schema
version 1. The other recognized top-level sections are `calendars`, `common`,
`constant_contact`, `email`, `google`, `jobs`, `lock`, `logging`, `parishsoft`,
`print_member`, `print_ministries`, `rosters`, `runner`, `slack`, and `sync`.
Their contents belong to the other tools/shared helpers; this deployment parser
does not reinterpret or validate their individual fields. Unknown top-level
section names are rejected, including misspellings such as `deploymnet`.
When a tool introduces a new section, update the recognized list in the
[deployment loader](../../src/parishkit/stewardship/deployment.py); regression
tests check compatibility with every tool's example configuration.
An absent deployment document supplies only safe development defaults, not a
configured parish. Unknown deployment fields and unknown environment variables
in the `PARISHKIT_STEWARDSHIP_` namespace are rejected without echoing contents.

Explicit CLI overrides win over environment, then YAML, then built-in defaults.
YAML-relative paths use the YAML file's directory; environment/CLI-relative paths
use the working directory. Paths expand `~` using the existing shared convention.
No parse operation creates a directory or opens a referenced credential file.
Duplicate YAML keys are rejected, including nested/merge overrides. The separate
[configuration-authority contract](stewardship-authority.md) describes versioned
parish YAML and its required database materialization interface.

Use the [example configuration](../../scripts/pk-stewardship/example-config.yaml):

```sh
pk-stewardship --config scripts/pk-stewardship/example-config.yaml validate-deployment
```

Successful output includes `"startup_validated": false`. This is a metadata
diagnostic, not a statement that credentials, mounts, migrations, database/YAML
agreement, or service availability were checked. Production remains disabled in
the scaffold until those checks are implemented and connected.

## Strict YAML loading

Deployment validation, `config-check`, and authority-file reads opt into the
shared strict YAML loader. It limits each input to 8,000,000 UTF-8 bytes, 100,000
parsed node occurrences (including alias references), and 64 nesting levels
(the root is level 1; mapping keys and scalar values also count as nodes).
The reader requests at most the byte ceiling plus one, so file growth after
a filesystem size check cannot cause an unbounded read.

Before constructing values or flattening merged mappings, the loader also
checks the alias-expanded graph against the same node/depth ceilings. Shared
references are counted each time they occur; cycles and excessive expansion
are rejected. Ordinary aliases and unambiguous merges within these limits
remain supported. Limit violations and unexpected recursion failures raise
sanitized `ConfigError` responses; no recursion traceback or input content is
printed by stewardship's diagnostic commands.

The [authority layer](stewardship-authority.md#version-envelope) retains its
additional schema, canonical-size, and structural checks. Legacy non-strict
ParishKit YAML loading keeps its existing behavior and does not inherit these
new limits.

## Schema version 1

All environment suffixes below use `PARISHKIT_STEWARDSHIP_`, except the shared
`PARISHKIT_ROOT` override. The loader's explicit overrides use the same names;
the CLI exposes the profile, role, origin, and root options initially.

| YAML key within deployment | Environment suffix | Default / validation |
| --- | --- | --- |
| `schema_version` | None | Integer `1`; bool and unknown versions rejected |
| `profile` | `PROFILE` | `development`, `test`, `local`, or `production`; default development |
| `service_role` | `SERVICE_ROLE` | Default `web`; process identities below |
| `public_origin` | `PUBLIC_ORIGIN` | Development and test default `http://localhost:8000`; `local` is exactly `https://localhost:8443`; production requires an explicit HTTPS origin. Its host name is also the name every mail connection gives the Workspace SMTP relay in `EHLO` ([Sending through the Workspace SMTP relay](../specs/stewardship/background-processing/spec.md#sending-through-the-workspace-smtp-relay)) |
| `trusted_proxy_hops` | `TRUSTED_PROXY_HOPS` | Exactly one in production and `local`, zero in development and test |
| `postgres.host` | `POSTGRES_HOST` | `postgres`; IP or DNS hostname, never a connection URL |
| `postgres.port` | `POSTGRES_PORT` | `5,432`; integer 1–65,535 |
| `postgres.name` | `POSTGRES_NAME` | `stewardship`; nonempty string |
| `postgres.user` | `POSTGRES_USER` | `stewardship`; nonempty string |
| `postgres.password_file` | `POSTGRES_PASSWORD_FILE` | No fallback credential; optional reference during syntax checking |
| `postgres.connect_timeout` | `POSTGRES_CONNECT_TIMEOUT` | Five seconds; integer 1–60 |
| `valkey.host` | `VALKEY_HOST` | `valkey`; IP or DNS hostname |
| `valkey.port` | `VALKEY_PORT` | `6,379`; integer 1–65,535 |
| `valkey.database` | `VALKEY_DATABASE` | Zero; integer 0–15 |
| `valkey.password_file` | `VALKEY_PASSWORD_FILE` | No fallback credential |
| `valkey.password_files.<identity>` | `VALKEY_PASSWORD_FILE_<IDENTITY>` | Individual broker/limiter file override; hyphens become underscores in environment names |
| `credential_target` | `CREDENTIAL_TARGET` | Required only for `credential-installer` |
| `mail_consumers` | `MAIL_CONSUMERS` | `2` (default) or `1` mail consumer processes; see [two mail consumers](../guides/stewardship-family-mail-dispatch.md#two-mail-consumers) |
| `family_mail_transport` | `FAMILY_MAIL_TRANSPORT` | `batched` (default) or `per_message`; see [Family mail dispatch](../guides/stewardship-family-mail-dispatch.md#implementation-checkpoints) |
| `export_download_window_minutes` | `EXPORT_DOWNLOAD_WINDOW_MINUTES` | `60` (default); integer 15–240. How long a finished export stays downloadable and a failed one retryable; see [point-in-time exports](../specs/stewardship/operations/spec.md#point-in-time-exports). An operational switch, not a provisioning input: `retarget-image` with the variable changes it, and the upgrade script carries the current value over (refusing a value outside 15–240 before anything stops; a rollback by hand renders the deployment YAML's value or the default) |

Public origins cannot include user information, paths other than `/`, queries,
fragments, whitespace, or invalid ports/hosts. Development and test use loopback
HTTP; production uses HTTPS; the `local` profile accepts only
`https://localhost:8443`, as the
[local environment specification](../specs/stewardship/local-environment/spec.md#origin-proxy-and-image)
requires. `DeploymentProfile.behind_proxy` is true for production and `local`,
the two profiles whose web service sits behind the deployment's own Caddy hop.
Deployment profile does not set Testing/Production campaign mode; that remains
database-authoritative.

Valkey file-map identities are `web`, `worker`, `scheduler`, `mail-dispatch`
and `backup-worker`. The scalar reference belongs only to the input profile's
identity; disagreeing scalar and map references are rejected. Fresh runtime
provisioning defaults these individual paths below `credentials/valkey/`,
creates the implemented web/worker/scheduler/mail-dispatch credentials, and puts only
password hashes in the server-only ACL. Each consumer receives only its own
file mount. Independent credentials cannot alias SQL files, writable application
storage, credential-installer targets, each other or the ACL itself. Declaring a
future backup-worker identity does not provision it or enable its runtime.

Service identities are `web`, `worker`, `scheduler`, `config-installer`,
`credential-installer`, `backup-worker`, `mail-dispatch`, `token-key-rotation`,
`bootstrap`, and `migration`. Parsing a role is not permission to invoke it or
access its secrets. Actual mount/queue/admission checks remain separate tasks.

### Changing the YAML of an installed site

An installed site can change only these fields: `admin_starts` under
`authentication_limits`, `bulk_send_batch` and
`export_download_window_minutes`. An update alone doesn't always apply them: see
[Changing a setting without an update](../guides/stewardship-deployment-runbook.md#changing-a-setting-without-an-update).
Don't change any other. It would have no
effect, since the services read what the installation wrote, and the next
update would be refused.

An update compares the YAML with the installation's record,
`.stewardship-provisioned.json` in the runtime root, while the site is still
up. If another field differs, it says `deployment YAML changed` and names the
fields, and nothing is installed. To go on:

1. See what the record holds:
   `sudo jq .deployment.deployment RUNTIME_ROOT/.stewardship-provisioned.json`.
   It also shows defaults that your YAML leaves out. Never edit that file.
2. Give each named field that value in the YAML. If the record has no value for
   it, take the field out of the YAML.
3. Run the same command again. If a failed update holds the site for a person,
   that is `sudo parishkit-stewardship-update --resume`.

After an update that failed once it had begun to change the database,
`--record-running` refuses such a YAML too, until the values are back.

If an update says `upgrade check unavailable` instead, the YAML may have a mistake in
it, or the server's commands can't read it: compare it with your copy, and see
that its mode is `0644`. If it says that the YAML could not be compared, and
you changed `paths.root`, put that back first, whatever else it says.

A server without the updater finds the same with the scripted upgrade or
rollback, in their step 1. But a release from before this check (1.59.0 or
older) compares only once the site is down: before a rollback to one, compare
the YAML yourself, with step 1 here.

### Authentication thresholds

`deployment.authentication_limits` accepts the closed count fields in
[`AuthenticationLimits`](../../src/parishkit/stewardship/authentication_policy.py).
Each has an `AUTH_LIMIT_<UPPERCASE_FIELD>` environment/explicit-override suffix;
normal CLI/environment/YAML precedence applies. Values must be integers from
1 through 1,000. Unknown names, booleans and out-of-range values fail validation.
The source dataclass owns the default counts; windows are fixed by the
[authentication policy](../specs/stewardship/architecture/spec.md#identity-and-session-security).
Production parsing warns when a threshold is weaker than its default, naming
only the affected fields. Runtime assembly must pass these validated limits to
the shared limiter; syntactic parsing alone does not enable authentication.

An installed site may change `admin_starts` in its YAML, or take it out to get the
default; its next update applies it. Any other threshold is a provisioning input,
which [an installed site can't change](#changing-the-yaml-of-an-installed-site).
A release before this one still
compares `admin_starts` too: before a rollback, take the line out; before a
restore to such a release, put back the number that the set's record holds.

An update to the release that already runs does nothing, so an edited setting
waits for the next release. An update also carries over a send batch or an
export window that is not the default, and then ignores the YAML's. To change
one of these three at once, see
[Changing a setting without an update](../guides/stewardship-deployment-runbook.md#changing-a-setting-without-an-update).

### Paths

`paths.root` defaults through the shared runtime helper to `/opt/parishkit`;
`PARISHKIT_ROOT` or `--runtime-root` overrides it. Each child has a YAML
`paths.<name>` override and a `PATH_<UPPERCASE_NAME>` environment suffix:

- `config`, `credentials`, `cache`, `logs`, `reports`, `run`, and `backups`
  default to same-named directories immediately under the root.
- `authority` defaults to `config/stewardship` under the resolved config path.
- `persistent_root` defaults to `persistent` under the resolved run path.
- `postgresql`, `valkey`, `caddy`, and `media` each default to a same-named
  directory under the resolved persistent root.

Overrides propagate into derived defaults: moving `paths.run`, for example,
moves persistent stores unless those stores were separately overridden.
Temporary cleanup must never recurse into the persistent root. File ownership,
modes, symlink safety, and Compose mounts are verified by later startup/operations
integration, not inferred from a syntactically valid path.

### Secret references

`secrets.<name>` contains a file path, never credential contents. Each accepts
`SECRET_<UPPERCASE_NAME>` as an environment suffix. Recognized names are
`django_signing`, `general_encryption`, `family_code_mac`, `token_public`,
`token_private`, `google_oauth`, `google_workspace`, `parishsoft`, `slack`,
`backup_target`, `backup_data`, `metrics`, and `handoff_private`.
All except `handoff_private` are valid credential-installer target names.
Do not create a broad shared secret mount from this list: every service receives
only individually authorized files under the operations mount policy.
