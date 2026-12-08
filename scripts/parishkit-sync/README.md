# ParishKit Sync command

`parishkit-sync` runs the [ParishKit Sync](../../docs/specs/sync/spec.md)
portal and its management commands. The wrapper in this directory delegates
to the same package entry point.

```text
parishkit-sync [--config FILE] [--data-dir DIR] [--database FILE]
               [--secret-key-file FILE] [--maintenance-file FILE]
               COMMAND [ARGS...]
```

- `serve` runs gunicorn with one worker (see
  [core](../../docs/specs/sync/core/spec.md#process-model)).
- `setup` prints a one-time setup code and the setup wizard's address
  (before setup has finished; the installer runs it).
- `recover reset-binding ADDRESS`, `recover add ADDRESS` and
  `recover setup-token` recover sign-in from the host when nobody can sign
  in (see
  [host-side recovery](../../docs/specs/sync/core/spec.md#host-side-recovery)).
  Every use is audited and notified.
- Any other command is a Django management command, such as `migrate` or
  `check --deploy`. Sync's settings are fixed: Django's `--settings` and
  `--pythonpath` are refused (see
  [the host command](../../docs/specs/sync/host-tooling/spec.md#the-host-command)).
  `help` lists the commands.
- `--version` prints the version without reading any configuration.

The options come before the command. They override the bootstrap file, a
small YAML file of paths and network trust only (example:
[example-sync.yaml](example-sync.yaml)). The file is `--config`, else
`$PARISHKIT_SYNC_CONFIG`, else `$PARISHKIT_ROOT/config/sync.yaml`; its keys
and defaults are listed in the
[core tasks](../../docs/specs/sync/core/tasks.md#runtime-configuration).
