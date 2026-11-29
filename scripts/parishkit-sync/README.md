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
- Any other command is a Django management command, such as `migrate` or
  `check --deploy`.
- `--version` prints the version without reading any configuration.

The options come before the command. They override the bootstrap file, a
small YAML file of paths and network trust only (example:
[example-sync.yaml](example-sync.yaml)). The file is `--config`, else
`$PARISHKIT_SYNC_CONFIG`, else `$PARISHKIT_ROOT/config/sync.yaml`; its keys
and defaults are listed in the
[core tasks](../../docs/specs/sync/core/tasks.md#runtime-configuration).
