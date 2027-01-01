# Release checklist — public GitHub push without secrets or local state

Everything the repo needs to go from "my working Loki" to "public GitHub release"
with **no API keys, no captured handshakes, no personal state and no local paths**.
Run it before every push to `main`, every tag, and every time a new plugin or
screenshot is added.

The gate is one command:

    python3 tools/repo_audit.py

It exits **0** only when the release tree is clean (what `git add -A` would stage:
tracked files + untracked files that are not gitignored). Exit **1** = hard
findings (secret, local state, broken config, provenance traces). Exit **2** = usage error.
Add `--json` for CI, `-q` for one line, `--history` to scan every commit diff,
`--include-ignored` to also look at gitignored files on disk, `--strict` to make
review notes fail too.

---

## 1. What must never ship

| Never ship | Lives in (usually) | Instead |
|---|---|---|
| API keys / tokens / passwords | `config.toml` (gitignored local copy) | `config.local.toml` (gitignored) or env vars — see §2 |
| The working config itself | `config.toml` (gitignored) | ships as `config.example.toml`; copy it to `config.toml` |
| Captured handshakes (`.pcap`, `.pcapng`, `.cap`, `.hccapx`, `.22000`, `.16800`, `.pmkid`) | `handshakes/`, `captures/`, `~/.local/share/loki/captures/` | stays on the Pi; gitignored |
| Cracked passwords (`.potfile`, `*.cracked`, `hashcat.potfile*`) | potfile directories, `hashcat.potfile` | stays on the Pi; gitignored |
| Runtime state (`*_state.json`, `a2c_state.json`, `pet_state.json`, `companions.json`, `companion_brain.json`, `theme.txt`, `badusb_state.json`, `seen_cracks.json`) | repo root if a tool was run from the checkout, normally `~/.local/share/loki/` | stays on the device; gitignored |
| Databases (`*.db`, `*.sqlite*`), logs (`*.log`, `logs/`), pid files | `deploy/krawl/data/`, `deploy/krawl/logs/`, repo root | stays on the host; gitignored |
| Secrets files (`.env*`, `krawl.env`, `secrets.*`, `*.pem`, `*.key`, `id_rsa*`, `known_hosts`) | repo root, `deploy/krawl/` | `deploy/krawl/krawl.env.example` and `config.local.toml.example` are the tracked templates |
| Local paths / usernames | `C:\Users\<you>\…`, `/home/<you>/…` | use `/home/loki/…`, `loki.local`, `<pi-ip>`; the audit lists them as review notes |

The audit's hard rules live in `tools/repo_audit.py` (`STATE_NAMES`,
`STATE_EXT_MESSAGES`, `STATE_DIR_RE`, `SECRET_RULES`, `SECRET_KEY_EXACT`).
`.gitignore` already ignores all of the above — do **not** `git add -f` them.

## 2. Where your API keys go (not in the tracked config)

**`config.example.toml`** is tracked and ships **placeholders only** (`""`,
`"change-me"`, `"login"`, `"test"`). `config.toml` is **gitignored** (local
working copy): `cp config.example.toml config.toml`. Real values go in one of:

1. **`config.local.toml`** next to `config.toml` — gitignored, deep-merged over
   `config.toml` at boot (`loki_config.py`, used by `main.py` and
   `tools/preflight.py`). Tables merge key-by-key, anything you set wins, lists
   replace the whole list. `git pull` never touches it and `git status` stays clean.

       cp config.example.toml config.toml
       cp config.local.toml.example config.local.toml
       $EDITOR config.local.toml          # fill in wpa_sec / wigle / ui.web / ...

2. **Environment variables** (they win over both files where the code reads them):
   `LOKI_WPA_SEC_API_KEY`, `LOKI_OHC_EMAIL`, `WIGLE_API_NAME`, `WIGLE_API_TOKEN`.

3. **`/etc/loki/config.toml`** on the Pi via `LOKI_CONFIG_PATH=/etc/loki/config.toml
   python3 main.py` (the file then never lives in the checkout). A
   `config.local.toml` next to that file is merged too.

4. **Krawl**: `deploy/krawl/krawl.env` (copy from `krawl.env.example`), gitignored.

5. **Another overlay path**: `LOKI_CONFIG_LOCAL=/path/to/my-keys.toml` replaces the
   default `config.local.toml` lookup (it does not stack with it).

Notes:

- The web dashboard config editor (`ConfigWebUI`) reads/writes `config.toml` only
  (your gitignored local copy — safe to hold keys).
- `config.toml` is gitignored: never `git add -f` it. The repo ships
  `config.example.toml`; the final push step runs `git rm --cached config.toml`
  if an older checkout still tracks it.
- `python3 tools/repo_audit.py` never prints a full secret — matches are masked to
  the first characters plus the length.
- Values that are allowed (treated as placeholders): `""`, `change-me`, `changeme`,
  `login`, `password`, `test`, `example`, `null`, `none`, `true`, `false`, `0`, `1`,
  `loki-krawl`, `krawl`, anything starting with `$` / `%` / `<`, anything containing
  `your_`, `example`, `placeholder`, `changeme`, `xxx`, `redacted`, `dummy`, `sample`
  or a `@@DL`{TEMPLATE}` / `{{template}}` marker.

## 3. One-time GitHub setup

- [ ] Repo **Settings → Code security and analysis → Secret scanning: On** and
      **Push protection: On** (blocks a push that contains a recognised token).
- [ ] **Actions** enabled — `.github/workflows/ci.yml` (ARM cross-compile) and
      `.github/workflows/audit.yml` (runs `tools/repo_audit.py --history` on every
      push/PR, plus `tests/test_repo_audit.py`).
- [ ] Optional but recommended: protect `main` (require the audit check), keep
      *Allow force pushes* off.
- [ ] Optional local hook (same gate before every commit):
      `git config core.hooksPath .githooks` — runs `tools/repo_audit.py -q`;
      bypass once with `git commit --no-verify`.
- [ ] Repo description/topics/license match the README; point people at
      `docs/SETUP.md` / the README quick start for install; `SECURITY.md` says
      where keys go and how to report a vulnerability.
- [ ] Never commit the Pi's real `config.toml`, `krawl.env`, `deploy/krawl/data/`
      or anything under `~/.local/share/loki/`.

## 4. Before every push / release

Copy-paste block (from the repo root):

    git status --short                       # know exactly what ships
    python3 tools/repo_audit.py              # exit 0 = clean (secrets, state, config, provenance)
    python3 tools/repo_audit.py --history    # nothing secret ever landed in a commit
    python3 tools/repo_audit.py --include-ignored   # optional: see the local state on disk
    python3 -m unittest discover -s tests    # full suite green (see note below if slow)
    python3 tools/engine_ids.py --check      # engine manifest in sync (15 engines)
    python3 tools/selfcheck.py -q            # config/reward sanity (when present)
    python3 tools/preflight.py --json --no-report | head -20
    bash -n tools/*.sh scripts/*.sh          # shell syntax
    python3 -m compileall -q plugins tools loki_ui.py themes.py loki_tiles.py main.py web_ui.py loki_config.py

Then the manual half:

- [ ] **config.example.toml** parses and contains placeholders only
      (`repo_audit.py` fails if not; a truncated `config.toml` boots to a white
      screen). `config.toml` stays gitignored / untracked.
- [ ] **No provenance traces** (`provenance` in the audit): comments, docs,
      tests and filenames read as a plain human project — reword hits instead
      of suppressing them.
- [ ] **Screenshots** (README + `docs/`): fresh, taken on the device/emulator;
      no API keys, tokens, terminal prompts, browser URL bars with tokens,
      personal SSIDs or real cracked passwords (use the demo/`CafeNet` fixtures),
      no private LAN IPs you would rather not publish; file names referenced by
      the README actually exist; reasonable size (< 2 MB each — larger files show
      up as review notes).
- [ ] **Docs**: every command in the README exists in the tree
      (`loki-setup`, `tools/*.py`, `scripts/*.sh`), engine count matches
      `tools/engine_ids.txt`, plugin list matches `plugins/`, the BadUSB payload
      list matches `payloads/badusb/`, screenshots are linked.
- [ ] **Payloads** (`payloads/badusb/*.duck`): reviewed — no real domains,
      personal e-mail addresses or keys baked into scripts; generic placeholders
      (`example.com`, `<TARGET>`) where needed.
- [ ] **Release notes / tag**: bump the version note, `git tag -a vX.Y.Z -m "…"`,
      `git push origin main --tags`.

If the full test suite is slow on the Pi, at minimum run the audit plus
`tests/test_repo_audit.py`, `tests/test_selfcheck.py`, `tests/test_scene_switch.py`,
`tests/test_a2c_brain.py`, `tests/test_capture_engines.py`, `tests/test_web_ui.py`
before tagging.

## 5. If a secret was ever committed (incident response)

Deleting the file in a new commit is **not** enough — it stays in history, in
forks and in GitHub's cache. Order matters:

1. **Rotate / revoke the key first** (GitHub token, WPA-sec key, WiGLE token,
   web password, Wi-Fi PSK, Discord webhook, ntfy token, Krawl dashboard
   password). Assume it is compromised the moment it was pushed.
2. Remove it from the tree (and move it to `config.local.toml` / env var).
3. Purge history with `git filter-repo` (install: `pipx install git-filter-repo`):

       git filter-repo --replace-text replacements.txt    # one "literal==>***REMOVED***" per line
       # or, to drop a whole file/folder:
       git filter-repo --path handshakes --invert-paths

4. Force-push the rewritten branches/tags (`git push --force --all` and `--tags`),
   have collaborators re-clone, and ask GitHub Support to garbage-collect if the
   old commits are still reachable by SHA.
5. Check GitHub **Security → Secret scanning alerts** and close them after rotation.
6. Re-run `python3 tools/repo_audit.py --history` — it must report 0 findings.
   (`--history` catches secrets added in any commit, even ones removed later;
   the same check runs in CI on every push.)

If a key only ever existed in `config.local.toml` or an env var, nothing leaked —
those are gitignored and never in the release tree.

## 6. Provenance / orchestration traces (provenance)

The repo must read as a plain human project. The audit flags every hit with
its exact `file:line` as `kind: provenance` — a hard finding (exit 1, also
with `--strict`):

- assistant / vendor / tool names — the assistant products, the model vendor,
  the code assistant and the orchestration service (exact patterns are in
  `TRACE_RULES` in `tools/repo_audit.py`);
- credit phrases: "generated" + "by/with", the two-letter model prefix +
  -generated / -written / -authored / -assisted, the co-authored trailer, and the robot emoji;
- orchestration references: role words (a-g-e-n-t), task-runner words
  (w-o-r-k-e-r), collective words (s-w-a-r-m), peer-part notes (s-i-b-l-i-n-g),
  instance tags like st<NN>, checkout copies (w-o-r-k-t-r-e-e) and nested-role
  words.

Allowed, because they are genuine product terms: `a2c_brain.py`, the A2C BRAIN
tile, A3C / A2C, `companion_brain`, real OpenAI / Wigle config keys and API
docs, HTTP `User-Agent` headers, the pwnagotchi plugin object, code
identifiers (a hashcat task-runner variable) and `--workers N`.

Fix a finding by rewording the comment / docstring / test note to describe what
the code does (or delete it); do not rename genuine product terms just to pass.
`--history` does not scan for provenance traces — only the release tree is
checked.

## 7. What the audit treats as clean (so you do not chase false alarms)

- Stock placeholders in `config.example.toml` / `config.local.toml.example` /
  `deploy/krawl/krawl.env.example` (`api_key = ""`, `password = "login"`,
  `token = "change-me"`, `password = null`, `api_key = "test"`).
- Documented example credentials: AWS docs key `AKIA…EXAMPLE`, URLs like
  `http://user:pass@host` / `http://login:login@127.0.0.1:8082`, `sk-xxxx` in
  prose, `@@DL`{ENV_VAR}` templates.
- Test fixtures inside `tests/` (generic names like `ghp_` + 30+ chars would be
  flagged anywhere — build fake tokens by concatenation in tests).
- `loki` and `core/loki` (tracked ARM ELF binaries) show up as **review notes**
  only; confirm they match the sources before a release.
- `docs/RELEASE.md` itself, `payloads/badusb/*.duck`, `docs/*.md`,
  `docs/*.png` are normal release files.

## 8. Quick reference

- Audit: `python3 tools/repo_audit.py` (`--json`, `-q`, `--history`,
  `--include-ignored`, `--strict`, `--root PATH`).
- Tests: `python3 -m unittest tests.test_repo_audit -v`.
- Local hook: `git config core.hooksPath .githooks` (pre-commit audit).
- Policies: `SECURITY.md` (key storage + reporting), `docs/RELEASE.md` (this file).
- Overlay: `cp config.local.toml.example config.local.toml` → fill → boot / restart.
- Pi update: `git pull --ff-only && sudo systemctl restart loki.service`
  (the unit's ExecStartPre re-runs provisioning + preflight on every start).
- If the TFT stays white after an install/update: `sudo bash scripts/loki-recover.sh`
  and `LOKI_SAFE_MODE=1 sudo systemctl restart loki` (see README troubleshooting).
