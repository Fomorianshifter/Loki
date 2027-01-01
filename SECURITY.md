# Security policy

Loki is a Wi-Fi capture / BadUSB / honeypot gadget that runs with root on a
Raspberry Pi. Treat the device, its SD card and its configuration as
sensitive: a Pi with a real `config.toml` holds your upload keys and
(locally) cracked networks.

## The repo never ships secrets

The tracked `config.toml` contains placeholders only. Real API keys, passwords
and tokens belong in **`config.local.toml`** (gitignored, deep-merged over
`config.toml` at boot by `loki_config.py`) or in environment variables:

| Key | Env var | Where to get it |
|---|---|---|
| wpa-sec API key | `LOKI_WPA_SEC_API_KEY` | https://wpa-sec.stanev.org |
| onlinehashcrack e-mail | `LOKI_OHC_EMAIL` | https://onlinehashcrack.com |
| WiGLE API name / token | `WIGLE_API_NAME` / `WIGLE_API_TOKEN` | https://wigle.net |
| Web dashboard login | (config only) | `[ui.web]` in `config.local.toml` |
| Krawl dashboard password | `KRAWL_DASHBOARD_PASSWORD` | `deploy/krawl/krawl.env` (gitignored) |

Copy `config.local.toml.example` to `config.local.toml` and fill it in; never
edit the tracked `config.toml` with real values.

Before every push run:

    python3 tools/repo_audit.py            # tree: secrets, local state, config.toml
    python3 tools/repo_audit.py --history  # every commit diff

The same audit runs in CI (`.github/workflows/audit.yml`) on every push and pull
request. `docs/RELEASE.md` is the full release procedure, including
what to do if a key ever reached a commit (rotate first, then `git filter-repo`).

## Reporting a vulnerability

Please **do not** open a public issue that contains a real API key, token,
password, captured handshake, SSID list, or a way to read someone else's
device. Open a private report through GitHub
(**Security → Report a vulnerability**) or contact the repository owner
directly; include the affected file/version and steps to reproduce. We aim to
answer within a few days. Good-faith research on your own hardware is welcome;
do not test against networks or devices you do not own.

Please also report plugins or payloads that could leak a user's keys or run
unexpected commands on the device — the audit rules are in
`tools/repo_audit.py` (`SECRET_RULES`, `STATE_NAMES`) if you want to send a patch
with a test in `tests/test_repo_audit.py`.

## Supported versions

The `main` branch and the latest tagged release receive fixes. When in doubt,
pull `main`, run `python3 tools/repo_audit.py` and `python3 tools/selfcheck.py`,
and rotate any key you suspect was exposed.
