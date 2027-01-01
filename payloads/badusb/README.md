# Loki BadUSB bundled payloads

Bundled DuckyScript payloads for the Loki BadUSB runner (`plugins/badusb.py`,
the **/badusb** page). One file per payload, named `<category>-<slug>.duck`.
Every payload starts with the same five REM header lines and nothing else
before the DuckyScript:

```text
REM TITLE: Open a Command Prompt window from the Run dialog
REM OS: Windows 10/11
REM RISK: low - no lasting change
REM REQUIRES: Run dialog
REM USAGE: arm + run on the target
```

- `TITLE` - one line; the /badusb page shows the TITLE value as the description.
- `OS` - the target machine the payload is typed into.
- `RISK` - `low`, `medium` or `high`, then a short note on what makes it that.
- `REQUIRES` - what has to exist or be edited first (tools, placeholder values, admin).
- `USAGE` - how to run it: arm + run, plus what to click or edit.

Categories: `win`, `mac`, `linux`, `loki`, `recon`, `sec`, `prank`, `demo`.
Five legacy file names keep their historical ids (`hello-notepad`,
`lock-screen`, `system-info-win`, `wifi-key-win`, `linux-terminal-banner`);
their category comes from the name prefix or the catalog's legacy table.

The full catalog - every payload with title, OS, risk, requires, usage and
key count - is generated into [`docs/badusb-payloads.md`](../../docs/badusb-payloads.md)
by `tools/badusb_catalog.py`.  For the Flipper Zero's own BadUSB app run
`python3 tools/flipper_badusb.py --write`: it converts every payload to
`flipper/badusb/<name>.txt` and packs `flipper/loki_badusb.zip` (copy the folder
or unzip at the SD-card root into `badusb/`; `--check` verifies the copy).
Catalog commands:

```bash
python3 tools/badusb_catalog.py            # counts + verdict
python3 tools/badusb_catalog.py --list     # one line per payload
python3 tools/badusb_catalog.py --risk high
python3 tools/badusb_catalog.py --write    # regenerate the catalog
python3 tools/badusb_catalog.py --check    # exit 1 on drift or an invalid payload
```

Your own payloads live in `~/.local/share/loki/badusb/payloads` (or the
`payloads_dir` of `[plugins.badusb]`) and override a bundled payload with the
same file name.  Bundled payloads are read-only on the page - edit one and
save a copy under your own name.
