# pk-parishsoft-api-watch: notice ParishSOFT API changes

## Purpose

ParishSOFT changes its API without notifying customers. The changes show up
only in its published OpenAPI documents and in the help center's "What's
New in ParishSOFT Family Suite" articles.
`pk-parishsoft-api-watch` checks both on a schedule, so nobody has to
read the release notes by hand
([#2088](https://github.com/epiphany40223/parishkit/issues/2088)). It is a
product-neutral ParishKit tool: Stewardship, Sync and the command-line
tools all read ParishSOFT.

- **Category:** Audit (read-only). It writes only its own snapshots in the
  cache directory and never calls the ParishSOFT data API.
- **Credentials:** none. Every source is public.
- **Implementation:** `src/parishkit/parishsoft_api_watch.py`. The console
  entry point is `parishkit.cli:parishsoft_api_watch_main`, and
  `scripts/parishsoft-api-watch/parishsoft-api-watch.py` is the thin
  wrapper. `scripts/parishsoft-api-watch/example-config.yaml` documents
  every setting.

[`../../parishsoft-api-analysis.md`](../../parishsoft-api-analysis.md) has
the API comparison this tool keeps current.

## Sources

| Name | What | Default URL |
| --- | --- | --- |
| `openapi-v2` | The v2 OpenAPI document, the API ParishKit calls | `https://ps-fs-external-api-prod.azurewebsites.net/swagger/v2/swagger.json` |
| `openapi-v1` | The v1 OpenAPI document | `https://fsapi.parishsoft.app/swagger/v1/swagger.json` |
| `release-notes` | The "What's New" articles | the help center's public article API at `https://support.parishsoft.com/api/v2/help_center/` |

The help center's HTML pages refuse automated requests, but its article API
answers with each article's HTML body and `updated_at` time. One search
request (`articles/search.json`, the query "What's New in ParishSOFT Family
Suite", the first 100 results) finds the articles whose title matches
`^What.s New in ParishSOFT Family Suite\b`. That picks up each new year's
article without a code change. Article IDs listed in `article_ids` are
fetched one by one from `en-us/articles/<id>.json`.

Neither API publishes a version that moves when the API changes: v2's
`info.version` stays "2.0" and v1's stays "v1", and the responses carry no
`Last-Modified` or `ETag`. Change detection therefore comes from the
content.

## Run it

```sh
pk-parishsoft-api-watch [--config FILE] [--cache-dir DIR] [--notify-slack | --no-notify-slack]
```

The command accepts the shared flags
([intro spec, shared CLI layer](../intro/spec.md#shared-cli-layer)). The
ParishSoft key and cache flags are accepted but unused. `--version` prints
the version without reading config or the network.

Run it weekly, by hand or from cron or a systemd timer. For example, this
crontab line runs it every Monday at 06:00 and keeps a log of each report:

```cron
0 6 * * 1 pk-parishsoft-api-watch --config /opt/parishkit/config/parishsoft-api-watch.yaml >> /opt/parishkit/logs/parishsoft-api-watch.log 2>&1
```

Under
[`pk-cron-runner`](../pk-cron-runner/spec.md) any non-zero exit counts as a
failed job, so a change arrives as a failure notice. With
`stop_on_first_failure`, a change would also stop the jobs after it, so
give the watch its own runner config, or make it the last job.

Runs that overlap are refused. Each run holds an advisory `flock` on
`lock` in the cache directory. A second run that finds the lock held stops
at once with a configuration error (exit 2). The kernel drops the lock when
a run ends, so a killed run leaves nothing to clean up.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Nothing changed, or a first run recorded its baseline |
| 1 | At least one source changed |
| 2 | Configuration error (the shared CLI's code), a damaged cache file, or another run holding the lock |
| 3 | At least one source could not be fetched or was malformed |

A failed fetch outranks a change, because the check is incomplete. The
report shows both.

A cache file that does not decode or has the wrong shape (`state.json` or a
snapshot) gives exit 2, and its message says which file to remove to record
a new baseline. A fetched document with the wrong shape fails that source
(exit 3). So no crash can read as "changed".

## Configuration

Everything is optional. The `parishsoft_api_watch` section accepts:

- `cache_dir`: the snapshot directory. The default is
  `<cache root>/parishsoft-api`, which is `$PARISHKIT_ROOT/cache/parishsoft-api`
  or `/opt/parishkit/cache/parishsoft-api`. `--cache-dir` overrides it. A
  relative path is read from the config file's directory.
- `notify_slack`: post the report to Slack when something changed or a fetch
  failed. It needs `slack.token_file` and `slack.channel`.
  `--notify-slack` and `--no-notify-slack` override it.
- `timeout_seconds`: a whole number of seconds, 1 to 600, that bounds each
  request attempt. The default is 60.
- `history_keep`: how many history copies to keep per source, at least 1.
  The default is 52, about a year of weekly changes.
- `openapi_urls`: the documents to watch, by name (lowercase, digits and
  hyphens).
- `help_center_url`, `release_notes_query`, `release_notes_title_pattern` and
  `article_ids`: where to find the release notes.

Unknown keys and invalid values are configuration errors.

## Fetching

Each source is fetched with a GET request. The request sends a
`pk-parishsoft-api-watch/<version>` User-Agent and stops reading at
16 MiB. `timeout_seconds` applies to the connection and to each socket
read. The whole attempt must also finish within `timeout_seconds`, checked
between reads, so a body that trickles in slowly is stopped too, and the
error names the limit and the time taken. Connection errors, timeouts, 429
and 5xx answers are retried, three attempts in all, through the shared retry
helper. Any other non-200 answer fails that source at once. So does a body
that is not JSON, and so does a document without `openapi` or `swagger` and
a `paths` mapping. A document where the diff would meet the wrong type
fails too: for example a path item, operation, `components` or schema that
is not a mapping, `parameters` that are not a list, or `required` that is
not a list of names. So does a search that finds no matching article. That
last rule stops a moved help center from reading as "every release note
was removed".

A failed fetch is logged at ERROR. With `notify_slack` it is logged at
WARNING instead, because the report already goes to Slack and an
ERROR-level Slack log handler would post it a second time.

The sources are checked one at a time. A source that fails keeps its
previous snapshot, and the other sources are still compared and stored.

## Normalizing and hashing

- **OpenAPI documents** are stored as JSON with sorted keys. List order is
  kept, because in OpenAPI it can carry meaning. The tool can drop volatile
  fields (`VOLATILE_FIELDS`, dotted keys) before hashing, but the list is
  empty: neither document carried a timestamp or build number when checked
  on 2026-10-23 and 2026-12-05. The state keeps a SHA-256 of the normalized
  text, and also of the raw bytes.
- **Release notes** are stored per article: its title, URL, `updated_at`
  and entries. Each article is split into entries at its highest heading
  level. Each release is an `h2` such as "November 4, 2026 - Version
  5.0.82", and its lower headings (Enhancements, Fixes) stay in its text.
  Each entry keeps its heading, the ISO dates and version numbers in the
  heading, its plain text and a SHA-256 of the text. The content hash
  covers titles and entries but not `updated_at`. The help center moves
  `updated_at` for edits that change no text, so it is stored but is not a
  change by itself.

### First run

With no stored snapshot, a document's raw SHA-256 is compared with the
reference recorded for the
[#2087](https://github.com/epiphany40223/parishkit/issues/2087) evaluation
on 2026-12-05 (`REFERENCE_RAW_SHA256`). A match records the baseline
quietly. A difference counts as a change, but there is no structural diff,
since no earlier snapshot exists. The release notes have no reference, so
their first run only records the baseline.

## The report

The report is printed, saved as `last-report.txt` and, with
`notify_slack`, posted to Slack. A Slack message longer than about 3,500
characters is cut and names the saved copy. It starts with one line:
`ParishSOFT API watch, <UTC time>: no change | CHANGED | FETCH FAILED`. Then
each source has a section.

For a changed OpenAPI document:

- `info.version` when it moved;
- paths added and removed, and paths whose path-item fields outside the
  operations changed, such as `summary`, `servers` or shared `parameters`;
- operations (method and path) added, removed and changed. A changed
  operation lists the parameters added, removed or changed (by location and
  name, path-level ones included), whether the request body changed, the
  response codes added, removed or changed, `parameter order changed` for
  a pure reorder, and any other field that changed;
- schemas (`components.schemas`, or Swagger 2 `definitions`) added, removed
  and changed. A changed schema lists properties added, removed or changed,
  enum values added or removed (for the schema and for each changed
  property), fields newly required or no longer required (`required
  order changed` for a pure reorder), and any other
  field that changed, such as an enum whose values were only reordered;
- any other top-level field that changed, such as `servers` or `security`.

In the `openapi-v2` section the operations ParishKit calls come first,
marked `*`. So do the schemas those operations reach through `$ref`, at
any depth, in either version. The list of operations is
`PARISHKIT_V2_OPERATIONS` in `src/parishkit/parishsoft.py`, kept next to
the client. A test fails when the client calls an endpoint the list lacks
(method and path), or when the list stops matching the Stewardship HTTP
worker's allowlist.

For changed release notes, each article that is new, removed or edited
gets a line with its `updated_at` (an article that is only missing from
the search results, and not confirmed gone, is marked "not in this run's
search results"). Under it, entries are marked `+` for
added, `~` for edited (the same heading with a new text hash) and `-` for
removed, and `entries reordered` is added when the shared entries changed
order. Each added or edited entry lists the API paths its text names,
such as `names: members/quick-search`. A path matches when the note
writes it whole: path parameters such as `{memberDUID}` compare as `{}`,
and only paths with at least two segments match. The matching uses the
current OpenAPI documents, so a note and the API change it announces
appear in the same report.

## Snapshot files

All files are in the cache directory, mode `0640`, written atomically:

| File | Contents |
| --- | --- |
| `<source>.json` | The latest normalized snapshot of each source |
| `history/<UTC stamp>-<source>.json` | A copy of each new snapshot, kept when it changes and on the first run; the newest `history_keep` per source are kept |
| `state.json` | Per-source hashes, raw document hashes, and check and change times |
| `last-report.txt` | The last report |

The `lock` file is there too. Nothing is written until every source has
been compared. Then the history copies and the report are written, and
the current snapshots and `state.json` come last. If a write fails part
way, for example on a full disk, the old snapshots stay in place and the
next run reports the change again. Old history copies are pruned after
that; a copy that cannot be removed is logged as a warning and does not
change the exit code. Only files with the tool's own name pattern are
pruned.

These are third-party data and stay out of git (see
[development guidelines](../intro/spec.md#development-guidelines)).

## Testing

`tests/test_parishsoft_api_watch.py` serves small synthetic OpenAPI
documents and article JSON from a fake fetcher, and replaces
`requests.get` for the HTTP tests. Normal CI makes no network request.

To check against the real sources, a person runs the command once by hand
with a throwaway cache. It needs no credentials:

```sh
PARISHKIT_ROOT="$(mktemp -d)" pk-parishsoft-api-watch
```

A first run should print `no change`. All three sources should record a
baseline, and both documents should match the 2026-12-05 reference unless
ParishSOFT has changed them since.

## Limitations

- Only the first 100 search results are read. The "What's New" articles
  ranked first on 2026-12-05. If they ever fall out of that page, list
  their IDs in `article_ids`.
- An article that drops out of the search is reported as "not in this
  run's search results", not as removed: the search is relevance-ranked
  and capped. It is reported as removed only when a direct fetch of
  `articles/<id>.json` answers HTTP 404.
- Changes to the `components` entries that operations reference
  (`parameters`, `responses`, `requestBodies`) are reported only as
  `other top-level fields changed: components`, not under the operations
  that use them.
- Matching notes to paths finds only paths written out in the text, not
  prose such as "the member contact endpoint".
