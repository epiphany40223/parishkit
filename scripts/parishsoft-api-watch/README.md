# pk-parishsoft-api-watch

Notice when ParishSOFT changes its API. This tool downloads ParishSOFT's
public OpenAPI documents (v1 and v2) and the help center's "What's New"
release notes, keeps normalized snapshots in the cache directory, and
reports what changed since the last run. It needs no ParishSOFT
credentials and never writes ParishSOFT.

The [tool spec](../../docs/specs/parishsoft-api-watch/spec.md) describes
the report, the exit codes and the snapshot files.

## Configure it

Every setting is optional. To change one, copy the example config and edit
it:

```sh
cp example-config.yaml /opt/parishkit/config/parishsoft-api-watch.yaml
```

## Run it

```sh
pk-parishsoft-api-watch --config /opt/parishkit/config/parishsoft-api-watch.yaml
```

The first run records a baseline. Later runs exit 0 when nothing changed, 1
when something changed, and 3 when a source could not be fetched (2 is a
configuration error). Run it weekly from cron or a systemd timer. Under
`pk-cron-runner` any non-zero exit counts as a failed job, so a change
arrives as a failure notice; set `parishsoft_api_watch.notify_slack` for a
notice that carries the report itself. With `stop_on_first_failure`, a
change would also stop the jobs after it, so give the watch its own runner
config, or make it the last job.
