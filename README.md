# ipma-archive

Preserves what IPMA's API publishes. The API only ever serves the current
version, so whatever isn't fetched is lost. Each run fetches every source in a
group once and keeps each **distinct** response, byte for byte.

| Group | Sources | Changes | Fetch |
|---|---|---|---|
| `forecasts` | `public-data/forecast/aggregate/{id}.json` for all locations in `locations.json` (423); open-data `hp-daily-forecast-day{0,1,2}.json`, `distrits-islands.json` | ~twice a day, at different times per location | hourly |
| `observations` | open-data `observations.json` (rolling 24 h, ~1 MB), `stations.json` | hourly, at about :35 | hourly |
| `warnings` | open-data and public-data `warnings_www.json` | any time | every 15 min |

## Usage

```sh
uv sync
ipma-archive --root /srv/ipma-archive fetch forecasts      # or: observations, warnings; none = all
ipma-archive --root /srv/ipma-archive pack                 # daily, after midnight UTC
ipma-archive --root /srv/ipma-archive status               # exit 1 on problems
```

`fetch` requests one source at a time (`--delay`, default 0.5 s), because IPMA's
server drops parallel bursts. A forecasts run takes about 4 minutes, and the
other groups take a few seconds. Sources that fail are tried again once after
`--retry-pause` seconds. The run exits 1 if more than `--max-failures` sources
still fail. If `locations.json` can't be fetched, the run falls back to the
locations already in the archive.

Different groups can fetch at the same time. A second fetch of a group that is
already running exits 2. `pack` waits until no fetch is running.

`status` prints one line per group and a `PROBLEM` line for each of these:

- a source not checked recently: 3 h for forecasts and observations, 1 h for warnings
- a location whose latest forecast was issued more than 36 h ago
- observations whose newest hour is more than 4 h old

## Deploying

`contrib/` has systemd units: one `ipma-archive-fetch@.service` shared by the
groups, a `ipma-archive-fetch@<group>.timer` for each group, and
`ipma-archive-pack.timer`. They expect a system user `ipma-archive`, a venv at
`/opt/ipma-archive` and data in `/srv/ipma-archive`:

```sh
sudo useradd --system --home-dir /srv/ipma-archive --shell /usr/sbin/nologin ipma-archive
sudo install -d -o ipma-archive -g ipma-archive /srv/ipma-archive
sudo python3 -m venv /opt/ipma-archive
sudo /opt/ipma-archive/bin/pip install https://github.com/open-ipma/ipma-archive/archive/<commit>.tar.gz
sudo cp contrib/*.service contrib/*.timer /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now ipma-archive-fetch@{forecasts,observations,warnings}.timer ipma-archive-pack.timer
```

To upgrade, run the same `pip install` with a newer commit.

### Web listing

`contrib/nginx/ipma-archive.conf` serves the archive read-only, with directory
listings (it needs nginx's fancyindex module). The live `state.sqlite3` and the
lock files are not served. The listing theme goes inside the data directory,
owned by root:

```sh
sudo install -d /srv/ipma-archive/.index/theme
sudo install -m 644 contrib/nginx/theme/* /srv/ipma-archive/.index/theme/
sudo install -m 644 contrib/nginx/ipma-archive.conf /etc/nginx/conf.d/
sudo nginx -t && sudo systemctl reload nginx
```

### Alerts

A failed fetch loses data for good, so failures are pushed to
[ntfy](https://ntfy.sh):

- **Units:** every unit has `OnFailure=ipma-archive-notify@%n.service`, which
  runs `contrib/ipma-archive-notify`. A fetch fails when more than
  `--max-failures` sources still fail after the retry, or when the previous
  fetch of its group is still running.
- **Status check:** `ipma-archive-status.timer` runs `status` hourly at :55.
  When it reports problems, the alert lists the `PROBLEM` lines, at high
  priority.
- **Throttling:** at most one alert per unit and kind every 6 hours, tracked in
  `/var/lib/ipma-archive-notify`.

```sh
sudo install -m 755 contrib/ipma-archive-notify /usr/local/bin/
sudo install -d -m 700 /etc/ipma-archive
echo 'NTFY_URL=https://ntfy.sh/<your-topic>' | sudo tee /etc/ipma-archive/ntfy.env
sudo chmod 600 /etc/ipma-archive/ntfy.env
sudo systemctl enable --now ipma-archive-status.timer
sudo NTFY_URL=... /usr/local/bin/ipma-archive-notify --test
```

Don't put a comment at the end of the `NTFY_URL=` line: systemd keeps it as
part of the value.

The state is in `state.sqlite3`. To back it up while a fetch may be running,
use `sqlite3 state.sqlite3 ".backup copy.sqlite3"` rather than copying the file.

## Layout

```
state.sqlite3                              latest version of each source + log of every fetch
raw/YYYY-MM-DD/manifest.jsonl              one line per saved response: key, url, fetched_at,
                                           sha256, fingerprint, issued, size, selected headers
raw/YYYY-MM-DD/<key>/HHMMSSZ-<sha8>.json   the body, as served
archive/YYYY/YYYY-MM-DD.tar.zst            packed days (same tree, relative to raw/)
```

Keys look like `public-data/aggregate/1110600`, `open-data/observations` and
`public-data/warnings`. Days are in UTC and refer to the time of the fetch.
`issued` is the issue or data time the body carries: the latest `dataUpdate`
for forecasts, the newest hour for observations, and the latest `reportDate`
for public-data warnings.

## What counts as new

IPMA rewrites its files on the server more often than their content changes,
and each rewrite gets a new `ETag` and `Last-Modified`. Conditional requests
are still sent, but a body is saved only when its **fingerprint** differs from
the last saved one for that source:

- For most sources, the fingerprint is the SHA-256 of the body.
- The public-data warnings file restamps its top-level `dataAtualiza` on every
  rewrite. Its fingerprint hashes the JSON without that field. The saved body
  still has it.

`pack` packs only days before today (UTC). Before deleting a day's directory,
it reads the new archive back and compares every file's hash with the original.
