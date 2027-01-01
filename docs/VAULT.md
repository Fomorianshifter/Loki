# Loki loot vault

`plugins/loot_vault.py` turns everything Loki collects into one plain directory tree you
can open in a file manager, grep, back up or zip: cracked Wi-Fi passwords, mimikatz
credentials, usernames, access points and clients, GPS fixes, Krawl attackers,
Flipper Zero events and H4X-Tools results, plus copies of the captures and
potfiles that produced them.

The plugin is discovered automatically (`plugins/loot_vault.py`), is **on by default**
and writes to your state directory - never into the repository.

---

## Where the vault lives

Default root (XDG-aware):

1. `$LOKI_VAULT_ROOT` when set (explicit override),
2. else `$LOKI_STATE_DIR/vault` when `LOKI_STATE_DIR` is set (the same variable
   `./loki-setup` uses for the state dir),
3. else `$XDG_DATA_HOME/loki/vault`,
4. else `~/.local/share/loki/vault` (on the Pi: `/home/loki/.local/share/loki/vault`).

Override it with `root` under `[plugins.loot_vault]` in `config.toml` (see
[Configuration](#configuration)). The CLI and the plugin compute the same default:
`python3 tools/loot_vault.py tree` prints the root it used.

Because the vault is local state it is git-ignored (`vault/`, `creds.jsonl`,
`LOOT.md`, `index.json`, `*.jsonl`) and `tools/repo_audit.py` flags any of those
paths if they ever end up in the release tree.

---

## The tree

    <root>/
    ├── LOOT.md                          human report (sections: Wi-Fi cracked, Usernames,
    │                                    Networks, GPS, Events, Where each came from, Timestamps)
    ├── index.json                       {updated, counts, paths, tree, sources}
    ├── creds/
    │   ├── wifi/
    │   │   └── creds.jsonl              one cracked Wi-Fi credential per line
    │   ├── mimikatz/
    │   │   └── creds.jsonl              Windows credentials from mimikatz.potfile
    │   └── usernames/
    │       └── usernames.txt            unique usernames, sorted, one per line
    ├── networks/
    │   ├── aps.jsonl                    access points (+ a summary row from bettercap counts)
    │   ├── clients.jsonl                stations (MAC, hostname, IP, SSID)
    │   └── gps.jsonl                    GPS fixes and place lookups
    ├── events/
    │   ├── krawl.jsonl                  honeypot attackers and status snapshots
    │   ├── flipper.jsonl                Flipper Zero events
    │   └── h4x.jsonl                    H4X-Tools results
    └── loot/
        ├── captures/                    copies of *.pcap / *.pcapng / *.cap from the run dir
        └── potfiles/                    copies of *potfile* files (bettercap, hashcat, mimikatz)

All of these are created (empty) the first time the plugin starts, so the
folders are there to browse before the first capture lands.

### What each file holds

Every `.jsonl` line is one self-contained JSON object with at least `id`, `ts`
(epoch seconds, UTC), `source` and the fields below. Lines are append-only; the
same id is never written twice.

| File | Fields (besides id, ts, source) |
| --- | --- |
| `creds/wifi/creds.jsonl` | `ssid`, `passwd`, `bssid`, `rssi`, `key` ("ssid\|passwd"), `ap_location` (`{lat, lon, city, country, address}` or null) |
| `creds/mimikatz/creds.jsonl` | `account` ("DOMAIN\user"), `username`, `domain`, `password` |
| `creds/usernames/usernames.txt` | one unique username per line, sorted (case-insensitive) |
| `networks/aps.jsonl` | `bssid`, `ssid`, `channel`, `rssi`, `encryption`, `vendor`, `clients`; a summary row has `kind: "summary"`, `ap_count`, `client_count` |
| `networks/clients.jsonl` | `mac`, `hostname`, `ip`, `ssid`, `bssid`, `vendor`, `rssi` |
| `networks/gps.jsonl` | `lat`, `lon`, `kind` (fix / place), `ssid`, `bssid`, `address`, `city`, `country` |
| `events/krawl.jsonl` | attacker: `ip`, `city`, `country`, `lat`, `lon`, `requests`, `category`, `label`, `last_seen`; status: `honeypot_triggers`, `credentials_captured`, `attack_detections`, `attackers`, `accesses`, `online` |
| `events/flipper.jsonl` | `kind` (subghz / nfc / ir / rfid / ...), `name`, plus `rssi`, `frequency`, `protocol`, `data` when the event carried them |
| `events/h4x.jsonl` | `tool`, `kind`, `label`, `data` (the whole JSON-safe result) |

`loot/captures/` and `loot/potfiles/` keep the original file names. Each file is
copied when it is new or changed; set `link = true` to symlink captures instead
(falls back to a copy where symlinks are unavailable).

Example line from `creds/wifi/creds.jsonl`:

    {"ap_location":{"address":"","city":"Berlin","country":"DE","lat":52.52,"lon":13.405},"bssid":"AA:BB:CC:DD:EE:FF","id":"wifi:74e4f3d760709310","key":"CafeNet|latte","passwd":"latte","rssi":-61,"source":"hashcat","ssid":"CafeNet","ts":1798772016.16}

---

## Where each item comes from

The plugin reads (tolerantly) these `shared_state` blocks every tick:

| Source (in `sources`) | shared_state block | Lands in |
| --- | --- | --- |
| `capture_engines` | `capture_engines`.`cracks` / `summary.cracks` (ssid, passwd, mac, rssi, source); `run_dir` handshakes dir (`*.pcap`, `*.pcapng`, `*.cap`, `*potfile*`); optional `aps` / `clients` lists | wifi, mimikatz, aps, clients, captures, potfiles |
| `display-password` | `display-password` (`ssid`, `passwd`, `rssi`, `demo`) | wifi (source `display-password`) |
| `bettercap` | `bettercap` (`aps` / `clients` lists, or `ap_count` / `client_count`) | aps, clients |
| `flipper` | `flipper_events` (list) and `flipper` (`last_event`, `events_count`) | events/flipper |
| `krawl` | `krawl_map`.`entries` and `krawl` / `krawl_honeypot` counters | events/krawl |
| `h4x_tools` | `h4x_tools` (list, or dict with `results` / `items` / `events` / `history` / `last_result`, or a single result dict) | events/h4x (+ usernames, and wifi/place when the result carries ssid + password/lat/lon) |
| `gps` | `gps` (`{lat, lon}`, `{fix: {...}}`, a list of fixes, or a `"lat, lon"` string) | networks/gps (kind `fix`) |
| `place` | `place` (`{ssid, lat, lon, city, country, address}`, a list, or `{results: [...]}`) | networks/gps (kind `place`); also fills `ap_location` on matching wifi creds |

Details:

- **Cracks** - `source` tells the vault which engine found it: `potfile_kind()` maps
  `bettercap*` -> `bettercap`, `hashcat*` -> `hashcat`, `*mimikatz*` / `*pypykatz*` ->
  `mimikatz`, `*wpa*sec*` -> `wpa_sec`, otherwise the potfile stem. A mimikatz
  crack is stored in `creds/mimikatz/creds.jsonl` instead (account `DOMAIN\user` is split
  into `domain` + `username`; the username joins the usernames list).
- **Potfiles and captures** are also read straight from the run dir
  (`capture_engines.run_dir`, default `~/.local/share/loki/captures`): the handshakes dir plus
  the run dir root are scanned for `*.pcap`, `*.pcapng`, `*.cap` and `*potfile*` files at most once per
  `scan_interval` seconds (1 s by default; nothing is re-parsed while the files do not
  change - the copy check compares size and mtime). That is how the vault picks up every
  crack, not just the newest eight `capture_engines` keeps in its snapshot.
- **Usernames** come from mimikatz creds (bare username), from h4x result dicts
  (`username` / `user` / `login` / `handle` / `usernames`), and from free text in h4x
  results or ssh lines (`username: bob`, `ssh alice@10.0.0.5`, `bob@host`). MAC
  addresses, IPs, `null` and anything with whitespace are rejected. `usernames.txt` is
  rewritten atomically, sorted, unique.
- **Krawl** - every attacker row in `krawl_map.entries` becomes one event
  (`kind: "attacker"`) keyed by ip + last_seen + requests; every new counter signature
  in `krawl` becomes one `kind: "status"` event (hits, creds, attacks).
- **Flipper** - every event in `flipper_events` (keyed by its `id` / `seq`) and
  `flipper.last_event`; when no event list is published, a changing `events_count`
  adds a status row.
- **H4X-Tools** - any result shape is accepted: a list, a dict holding
  `results` / `items` / `events` / `history` / `last_result`, or the result dict itself.
  Items without an `id` get a stable hash id from their JSON, so a re-tick never
  duplicates them.
- **GPS / place** - a fix is deduplicated by rounded coordinates
  (5 decimals); a place by its ssid/address/coordinates. A machine-local fix (no
  ssid) is attached to wifi creds that have no place of their own.

Missing sources are simply skipped: with nothing in `shared_state` a tick adds nothing and
`error` stays empty.

---

## shared_state contract

`shared_state["loot_vault"]` (also `plugin.state`) is a JSON-safe snapshot:

| Key | Meaning |
| --- | --- |
| `root` | absolute vault root |
| `updated` | last write, epoch seconds |
| `counts` | `{wifi, usernames, networks, gps, events}` plus `mimikatz`, `aps`, `clients`, `krawl`, `flipper`, `h4x`, `captures`, `potfiles`, `total` |
| `last_added` | newest-first list (max 12) of `{kind, id, text, ts}` |
| `report` / `index` | absolute paths to `LOOT.md` and `index.json` |
| `error` | last error text (empty when healthy) |
| `line` | one-line summary (`3 wifi · 1 users · 4 events · 0 caps`) for the tools-page tile |
| `sources`, `enabled`, `started` | diagnostics |

`networks` in `counts` is `aps + clients`; `events` is `krawl + flipper + h4x`.

`shared_state["loot_vault_add"]` is a stable callable other plugins or the API can call:

    add(kind, item, source=None) -> {ok, kind, id, added, path, error?}

It never raises. `kind` (case-insensitive) picks the store:

| kind | item | store |
| --- | --- | --- |
| `wifi` (aliases `wpa`, `cred`) | `{ssid, passwd, bssid?, rssi?}` or `"ssid: pass"` | creds/wifi/creds.jsonl |
| `mimikatz` | `{account\|username+domain, password}` or `"DOMAIN\\user:secret"` | creds/mimikatz/creds.jsonl |
| `username` | a name or a list of names | creds/usernames/usernames.txt |
| `ap` | `{bssid, ssid, channel?, rssi?}` | networks/aps.jsonl |
| `client` | `{mac, hostname?, ip?, ssid?}` | networks/clients.jsonl |
| `gps` / `place` | `{lat, lon, ssid?, city?, country?, address?}` | networks/gps.jsonl |
| `krawl` | attacker `{ip, city?, country?, lat?, lon?, requests?}` or status dict | events/krawl.jsonl |
| `flipper` | `{id\|seq, kind, name, ts?}` or a string | events/flipper.jsonl |
| `h4x` / `event` | a result dict or string | events/h4x.jsonl |
| `capture` / `potfile` | `"/path/to/file"` or `{path}` | loot/captures or loot/potfiles |

Example (from a custom plugin):

    shared_state["loot_vault_add"]("gps", {"lat": 52.52, "lon": 13.405, "ssid": "CafeNet", "city": "Berlin"})
    shared_state["loot_vault_add"]("username", ["alice", "bob"])

Unknown kinds return `{ok: False, error: "unknown kind", kinds: [...]}`; duplicates return
`{ok: True, added: False, id: ...}` and write nothing.

---

## Configuration

`[plugins.loot_vault]` in `config.toml` (shipped in `config.example.toml`). Every key is
optional; the plugin is ON when the table is missing.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | `false` switches the plugin off (no folders, no shared_state) |
| `root` | XDG-aware `~/.local/share/loki/vault` | vault directory |
| `sources` | all eight sources | list of shared_state blocks to read; aliases: `capture`, `h4x`, `krawl_honeypot`, `display_password`... |
| `index` | `true` | write `index.json` |
| `report` | `true` | write `LOOT.md` |
| `max_index` | `50000` | how many dedupe ids stay in memory (oldest forgotten first) |
| `keep_days` | unset (never) | prune jsonl records older than N days on a tick (checked hourly) |
| `scan_interval` | `1.0` | seconds between run-dir capture/potfile scans |
| `link` | `false` | symlink captures/potfiles into the vault instead of copying |
| `max_report_rows` | `40` | rows per section in `LOOT.md` (older rows stay in the jsonl files) |
| `last_added_limit` | `12` | entries kept in `last_added` |
| `prune_interval` | `3600` | seconds between automatic prunes while `keep_days` is set |

Example:

    [plugins.loot_vault]
    enabled = true
    root = "~/.local/share/loki/vault"
    sources = ["capture_engines", "display-password", "bettercap", "flipper", "krawl", "h4x_tools", "gps", "place"]
    index = true
    report = true
    max_index = 50000
    # keep_days = 30
    scan_interval = 1.0
    link = false
    max_report_rows = 40

---

## Reading LOOT.md

`LOOT.md` is a Markdown report regenerated atomically whenever new loot arrives. It has
the same sections every time:

1. **Header** - root path, last update (UTC), a one-line count summary.
2. **Wi-Fi cracked** - table of SSID, password, BSSID, RSSI, source engine, when (UTC),
   location (city/country or lat,lon when a place lookup exists).
3. **Mimikatz credentials** - account, secret, source, when.
4. **Usernames** - the sorted unique list in a code block (up to 200 shown).
5. **Networks** - access points, clients and bettercap summary rows.
6. **GPS** - lat, lon, what the fix belongs to (ssid / label), source, kind, when.
7. **Events** - newest krawl attackers / status, flipper events and h4x results.
8. **Where each came from** - one row per folder naming the source and the fields.
9. **Timestamps** - records carry `ts` in epoch seconds; tables render UTC.

Sections with no data say so ("No Wi-Fi credentials yet.") instead of disappearing, so
the file always reads the same way. Rows older than `max_report_rows` are summarised
as an "older record(s) in <file>" line - the data is still in the jsonl.

---

## index.json

`index.json` (written atomically, pretty-printed, sorted keys):

    {
      "updated": 1798772016.16,
      "root": "/home/loki/.local/share/loki/vault",
      "counts": {"wifi": 3, "usernames": 2, "networks": 5, "gps": 1, "events": 4, ...},
      "paths": {"root": "...", "index": "index.json", "report": "LOOT.md",
                 "wifi": "creds/wifi/creds.jsonl", ...},
      "tree": {"LOOT.md": {"bytes": 2010}, "creds": {"wifi": {"creds.jsonl": {"bytes": 412, "records": 3}}}, ...},
      "sources": ["bettercap", "capture_engines", ...]
    }

`tree` is the nested directory view: directories map to dicts, files to
`{bytes, records?}` (`records` is the line count for `.jsonl` files and
`usernames.txt`). Temp files are never listed.

Both `index.json` and `LOOT.md` are written through a temp file in the same
directory + `os.replace`: if the replace fails (disk full, permission), the previous
file stays intact, the temp file is removed and `error` in the snapshot says why. The
jsonl files are append-only; a corrupt line left behind by a power cut is skipped on
reload and when building the report.

---

## CLI - tools/loot_vault.py

    python3 tools/loot_vault.py tree                    # the vault tree + counts
    python3 tools/loot_vault.py index [--json]          # index.json (built live if missing)
    python3 tools/loot_vault.py report [--json]         # LOOT.md text
    python3 tools/loot_vault.py export --dest DIR       # copy the whole vault
    python3 tools/loot_vault.py export --dest v.tar.gz --tar   # tar.gz archive (vault/...)
    python3 tools/loot_vault.py prune --days 30         # drop records older than 30 days
    python3 tools/loot_vault.py prune --days 30 --dry-run
    python3 tools/loot_vault.py --root /tmp/vault tree  # a different vault root

Options: `--root DIR` (default: the plugin default - `LOKI_VAULT_ROOT`, then
`LOKI_STATE_DIR`, then `XDG_DATA_HOME`, then `~/.local/share/loki`), `--json`
(machine-readable), `--version`.
Flags may come before or after the command.

| Command | What it does |
| --- | --- |
| `tree` | Prints the directory tree with sizes, record and username counts plus a counts line. `--json` returns `{root, exists, tree, counts}`. |
| `index` | Prints `index.json`; when it is missing, it is built live from the files (`index_file: false`). |
| `report` | Prints `LOOT.md`; when missing, the report is rendered live from the jsonl files. |
| `export --dest PATH [--tar]` | Copies the vault tree into a directory (or writes a `.tar.gz` with `vault/...` arcnames) without touching the live vault. `--dest` being a file is an error unless `--tar`. |
| `prune --days N [--dry-run]` | Rewrites each jsonl store keeping records newer than N days, drops corrupt lines, then refreshes `index.json` / `LOOT.md`. `--dry-run` only counts. |

Exit codes: **0** ok, **1** vault root missing or a step failed, **2** usage error
(unknown command, missing `--days`, non-positive days). `--help` exits 0.

The CLI is read-only except for `export` (writes the destination) and `prune`
(rewrites the jsonl stores / index / report).

---

## Pruning and retention

- `keep_days = N` in `config.toml`: on a tick (checked at most once per
  `prune_interval`, default hourly) records older than N days are dropped from every
  jsonl store and the index is refreshed. `usernames.txt` is kept as is.
- `python3 tools/loot_vault.py prune --days 30` does the same offline. Records without a
  timestamp are never pruned; corrupt lines are removed.
- `max_index` bounds only the in-memory dedupe set (oldest ids are forgotten first), not the
  files; the files grow until you prune or delete them.
- To wipe the vault: stop Loki and delete the root directory.

---

## Editing, backup and export

- Everything is plain text (jsonl / md / json) plus the copied captures; `export --dest`
  makes a point-in-time copy, `export --dest vault.tar.gz --tar` a compressed archive.
- The vault is never uploaded anywhere: the plugin does no network I/O at all.
- Treat the root like a password store: it holds real Wi-Fi passwords and Windows
  credentials. Keep it on an encrypted disk or chmod `700` if the box is shared. It is
  excluded from git and from the release audit (see below).

---

## Repo safety

`.gitignore` ignores `vault/`, `creds.jsonl`, `LOOT.md`, `index.json`, `usernames.txt` and
`*.jsonl`. `tools/repo_audit.py` treats the same paths as local state: a planted
`vault/creds.jsonl`, `vault/.../*.jsonl`, `creds.jsonl`, `LOOT.md`, `index.json` or any
`*.jsonl` file is a hard finding (`state-file`), so loot can never ship by accident.
Run `python tools/repo_audit.py -q` before pushing.

---

## Legal note

The vault holds data you captured from networks and machines you are authorised to
test. Recording, cracking and keeping credentials is subject to the law where you
are and to the permission you have (written, ideally) to touch the network, the
radio spectrum and the devices involved. This is the same "authorised use only"
line as the rest of Loki: see [docs/LEGAL.md](LEGAL.md), [NOTICE.md](../NOTICE.md) and
[LICENSE](../LICENSE). The vault does not change that - it only writes down what
the engines you chose to run already collected. Keep it private, keep it lawful.
