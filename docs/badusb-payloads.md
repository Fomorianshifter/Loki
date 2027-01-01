# Loki BadUSB payload catalog

<!-- Built by tools/badusb_catalog.py --write. Do not edit by hand. -->

**392 bundled DuckyScript payloads** live in `payloads/badusb/` - 392 compile clean with plugins/badusb.py's DuckyScript compiler and together send about 41472 keystrokes. Pick one on the **/badusb** page, arm the safety switch and run it (one arm = one run).

This catalog is generated from the payload files themselves.  Re-generate or verify it with:

```bash
python3 tools/badusb_catalog.py            # counts + verdict
python3 tools/badusb_catalog.py --list     # one line per payload
python3 tools/badusb_catalog.py --risk high
python3 tools/badusb_catalog.py --write    # rebuild this file
python3 tools/badusb_catalog.py --check    # exit 1 if this file or a payload is out of date
```

**Flipper Zero copy:** `python3 tools/flipper_badusb.py --write` converts every payload to `flipper/badusb/<name>.txt` (Flipper BadUSB dialect) and packs `flipper/loki_badusb.zip` with a `badusb/` folder for the SD card; `--check` verifies it. See `docs/FLIPPER.md` section 3.4.

## Payload header

Every payload starts with the same five REM lines and nothing else before the DuckyScript:

```
REM TITLE: Opens a Command Prompt window from the Run dialog
REM OS: Windows 10/11
REM RISK: low - no lasting change
REM REQUIRES: Run dialog
REM USAGE: arm + run on the target
```

- **TITLE** - one line; the /badusb page shows the TITLE value as the description.
- **OS** - the target machine the payload is typed into.
- **RISK** - `low`, `medium` or `high`, then a short note on what makes it that:
  - **low** (244 payloads): Read-only, opens a window or is harmless fun - nothing to undo.
  - **medium** (123 payloads): Changes settings, installs software, adds persistence, creates an account, copies local data or changes power state - usually reversible.
  - **high** (25 payloads): Opens a remote shell, downloads and runs code or weakens a security control - use only on machines you own or are authorised to test.
- **REQUIRES** - what has to exist or be edited first (tools, placeholder values, admin).
- **USAGE** - how to run it: arm + run, plus what to click or edit.

## Categories

| Category | Prefix | Payloads | What is in it |
| --- | --- | ---: | --- |
| **Windows** | `win-` | 127 | Windows 10/11 host payloads: Run-dialog launchers, Settings pages, admin repair and cleanup, tweaks, winget installers, Startup-folder helpers and show-me reports. |
| **macOS** | `mac-` | 49 | macOS host payloads: Terminal launchers, Finder and system tweaks, screenshots, Homebrew / Xcode installs, reports and power commands. |
| **Linux** | `linux-` | 38 | Linux desktop and server payloads: apt installs and updates, systemd, network, power, cleanup and quick reports. |
| **Loki / Raspberry Pi** | `loki-` | 31 | Drive Loki from any host (dashboard, BadUSB page, SSH, API status, clone, ping) and look after the Pi itself (update + restart, logs, selfcheck, preflight, provision engines, BadUSB gadget, wlan1 monitor/managed, reboot). |
| **Recon** | `recon-` | 41 | Read-only information gathering for Windows, macOS and Linux: writes a report under Desktop/loki-recon (or ~/Desktop/loki-recon) and opens it. |
| **Security / red team** | `sec-` | 63 | Reverse shells, download-and-exec, persistence, loot copies and firewall/AV toggles.  Placeholders to edit first: 10.0.0.1:4444 (listener), Loki123! (new account password), the SSH key placeholder and the download URL. |
| **Pranks and fun** | `prank-` | 35 | Harmless crowd-pleasers: Rickrolls, voices, fake screens, notepad and calculator armies, rainbow text, caps-lock light show. |
| **Demos and keyboard tests** | `demo-` | 8 | Typing tests, key tours and hello payloads - prove the HID keyboard reaches the target before running the bigger payloads. |
| **Total** | | **392** | |

## Before you run one

- **Placeholders to edit first** (open the payload in the /badusb editor, change, save a copy):
  `10.0.0.1` / `10.0.0.1:4444` = your listener host/port (sec-* shells and downloaders);
  `Loki123!` = password of the account the payload creates;
  `AAAAC3NzaC1lZDI1NTE5AAAAILOKI_REPLACE_ME` = your SSH public key;
  `HomeWiFi` = the Wi-Fi profile/SSID to look up;
  `loki-rpi.local` = the Pi's mDNS name (use its IP if mDNS does not resolve);
  `login:login` = the dashboard's default Basic-auth login;
  `192.168.1.0/24` or `192.168.1.%i` = your LAN subnet.
- **UAC prompts on Windows**: admin payloads type `CTRL SHIFT ENTER` in the Run dialog, then
  send `LEFT` + `ENTER` to click *Yes*.  If UAC requires the secure desktop the timing can
  need a longer `DELAY` - edit the payload if a window opens un-elevated.
- **sudo / passwords on macOS and Linux**: commands that start with `sudo` stop at the password
  prompt; type the password or run the payload where sudo is cached.  Terminal payloads open
  with `CMD SPACE` -> terminal (macOS) or `CTRL ALT t` (Linux) - change the shortcut if the
  desktop uses another one.
- **Cleanup payloads** undo what the others add: `win-remove-startup-loki`,
  `sec-win-remove-persistence`, `sec-mac-remove-persistence` and `sec-linux-remove-persistence`.

## Writing your own

Drop a `.duck` (or `.txt`) file into `~/.local/share/loki/badusb/payloads` or save one from the
/badusb editor.  The TITLE value (or the first plain `REM ` line) is the description shown on the page; for the /badusb page
only that line matters.  Start yours with the same header:

```
REM TITLE: My payload
REM OS: Windows 10/11
REM RISK: low - no lasting change
REM REQUIRES: Run dialog
REM USAGE: arm + run on the target
DELAY 600
GUI r
DELAY 700
STRING notepad
ENTER
```

Supported DuckyScript: `REM`, `DELAY ms`, `DEFAULT_DELAY ms`, `STRING text`, `STRINGLN text`,
`REPEAT n`, single keys (`ENTER`, `TAB`, `ESC`, `BACKSPACE`, `DELETE`, `SPACE`, `CAPSLOCK`, arrows,
`HOME`/`END`, `INSERT`, `PAGEUP`/`PAGEDOWN`, `PRINTSCREEN`, `MENU`, `PAUSE`, `F1`-`F12`) and
combos like `GUI r`, `CTRL SHIFT ESC` or `CTRL-SHIFT-ESC` (`CTRL`/`CONTROL`, `SHIFT`, `ALT`,
`GUI`/`WINDOWS`/`WIN`/`CMD`/`COMMAND`/`SUPER` plus the `RIGHT_*` variants).  `STRING` types US-layout
ASCII (letters, digits, shifted symbols, space, tab); anything else is reported as a compile error.
A user payload with the same file name overrides a bundled one; bundled payloads are read-only.

## Windows - `win` (127)

Windows 10/11 host payloads: Run-dialog launchers, Settings pages, admin repair and cleanup, tweaks, winget installers, Startup-folder helpers and show-me reports.

| Payload | Title | OS | Risk | Requires | Usage | Keys |
| --- | --- | --- | --- | --- | --- | ---: |
| `lock-screen` | Locks a Windows workstation (Win+L) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 1 |
| `system-info-win` | Opens cmd and shows OS name and host name | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 57 |
| `wifi-key-win` | Shows the cleartext key of a saved Wi-Fi profile (edit the profile name first) | Windows 10/11 | low - no lasting change | Run dialog + cmd, Wi-Fi profile HomeWiFi (edit) | arm + run on the target | 82 |
| `win-abort-shutdown` | Cancels a pending shutdown (shutdown /a) | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 17 |
| `win-add-admin-user` | Creates local user loki (password Loki123!) and adds it to Administrators | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 75 |
| `win-battery-report` | Writes a battery report HTML to the Desktop and opens it | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 134 |
| `win-bitlocker-status` | Shows BitLocker status for every drive as admin | Windows 10/11 | low - no lasting change | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 26 |
| `win-check-activation` | Shows the Windows activation status dialog | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 16 |
| `win-chkdsk-scan` | Runs a read-only NTFS check of C: as admin (chkdsk /scan) | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 23 |
| `win-clear-temp` | Deletes the current user Temp folder contents (best effort) | Windows 10/11 | low - no lasting change | PowerShell | arm + run on the target | 89 |
| `win-component-cleanup` | Cleans up old WinSxS components with DISM as admin | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, PowerShell | arm + run on the target | 74 |
| `win-dark-mode` | Switches Apps and Windows to dark mode | Windows 10/11 | medium - changes the system | Run dialog + cmd | arm + run on the target | 240 |
| `win-dism-restorehealth` | Runs DISM RestoreHealth to repair the component store as admin | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, PowerShell | arm + run on the target | 62 |
| `win-driver-list` | Writes the verbose driver list to the Desktop and opens it in Notepad | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 102 |
| `win-empty-recycle-bin` | Empties the Recycle Bin without confirmation | Windows 10/11 | low - no lasting change | PowerShell | arm + run on the target | 87 |
| `win-enable-rdp` | Enables Remote Desktop and its firewall rule as admin | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, PowerShell | arm + run on the target | 181 |
| `win-enable-winrm` | Enables PowerShell Remoting / WinRM as admin | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, PowerShell | arm + run on the target | 69 |
| `win-energy-report` | Runs a 60 second powercfg energy trace, then opens the report from the Desktop | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 125 |
| `win-flush-dns` | Flushes the DNS resolver cache | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 24 |
| `win-god-mode` | Creates the GodMode control panel folder on the Desktop and opens it | Windows 10/11 | medium - changes the system | PowerShell | arm + run on the target | 174 |
| `win-gpupdate` | Refreshes Group Policy with gpupdate /force | Windows 10/11 | medium - changes the system | Run dialog + cmd | arm + run on the target | 21 |
| `win-high-performance-power` | Switches the power plan to High performance | Windows 10/11 | medium - changes the system | Run dialog + cmd | arm + run on the target | 36 |
| `win-install-7zip` | Installs 7-Zip with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 105 |
| `win-install-browsers` | Installs Firefox, Chrome and Brave with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 305 |
| `win-install-chat-apps` | Installs Discord, Zoom and Slack with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 313 |
| `win-install-choco` | Installs Chocolatey package manager as admin | Windows 10/11 | medium - installs software | admin: click Yes on UAC, PowerShell | arm + run on the target | 229 |
| `win-install-dev-tools` | Installs dev tools with winget (Git, VSCode, Node LTS, Python, PowerShell 7, Windows Terminal, 7zip) | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 704 |
| `win-install-docker` | Installs Docker Desktop with winget | Windows 10/11 | medium - installs software | PowerShell, winget, internet access | arm + run on the target | 116 |
| `win-install-essentials` | Installs a starter pack with winget (7zip, Git, VSCode, Notepad++, Firefox, VLC, PuTTY, Python, Node) | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 874 |
| `win-install-gaming` | Installs Steam and Discord with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 213 |
| `win-install-git` | Installs Git for Windows with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 103 |
| `win-install-hacking-tools` | Installs a blue/red-team kit with winget (Wireshark, Nmap, PuTTY, Sysinternals, 7zip, Git) | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 600 |
| `win-install-media` | Installs VLC, Spotify and OBS Studio with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 313 |
| `win-install-node` | Installs Node.js LTS with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 113 |
| `win-install-notepadpp` | Installs Notepad++ with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 115 |
| `win-install-powertoys` | Installs Microsoft PowerToys with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 115 |
| `win-install-python` | Installs Python 3.12 with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 114 |
| `win-install-scoop` | Installs the Scoop package manager for the current user | Windows 10/11 | medium - installs software | PowerShell | arm + run on the target | 99 |
| `win-install-terminal` | Installs Windows Terminal with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 121 |
| `win-install-vscode` | Installs Visual Studio Code with winget | Windows 10/11 | medium - installs software | PowerShell, winget | arm + run on the target | 122 |
| `win-install-wsl` | Installs WSL with the default Linux distro as admin | Windows 10/11 | medium - installs software | admin: click Yes on UAC, PowerShell | arm + run on the target | 33 |
| `win-light-mode` | Switches Apps and Windows back to light mode | Windows 10/11 | medium - changes the system | Run dialog + cmd | arm + run on the target | 240 |
| `win-long-paths` | Enables long file path support | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 105 |
| `win-open-calculator` | Opens Calculator | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 6 |
| `win-open-char-map` | Opens Character Map for special symbols | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 9 |
| `win-open-cmd-admin` | Opens an elevated Command Prompt | Windows 10/11 | low - no lasting change | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 7 |
| `win-open-cmd` | Opens a Command Prompt window from the Run dialog | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 5 |
| `win-open-control-panel` | Opens the classic Control Panel | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 9 |
| `win-open-credential-manager` | Opens the classic Stored User Names and Passwords dialog | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 38 |
| `win-open-date-time` | Opens the classic Date and Time dialog (timedate.cpl) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 14 |
| `win-open-device-manager` | Opens Device Manager | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 13 |
| `win-open-disk-management` | Opens Disk Management | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 14 |
| `win-open-display-settings-panel` | Opens the classic Display Settings dialog (desk.cpl) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 10 |
| `win-open-dxdiag` | Opens the DirectX Diagnostic Tool (dxdiag) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 8 |
| `win-open-event-viewer` | Opens Event Viewer | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 14 |
| `win-open-explorer` | Opens File Explorer | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 10 |
| `win-open-firewall-panel` | Opens Windows Defender Firewall with Advanced Security | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 8 |
| `win-open-hostfile` | Opens the hosts file in Notepad as admin | Windows 10/11 | low - no lasting change | admin: click Yes on UAC, Run dialog | arm + run on the target | 49 |
| `win-open-magnifier` | Opens the Magnifier tool (Win + Plus) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 9 |
| `win-open-mouse-settings` | Opens the classic Mouse Properties dialog (main.cpl) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 10 |
| `win-open-msconfig` | Opens System Configuration (msconfig) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 10 |
| `win-open-network-connections` | Opens Network Connections (adapters) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 10 |
| `win-open-notepad` | Opens Notepad (notepad.exe) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 9 |
| `win-open-on-screen-keyboard` | Opens the On-Screen Keyboard (osk) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 5 |
| `win-open-optional-features` | Opens the Windows Features dialog (optionalfeatures) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 18 |
| `win-open-paint` | Opens Microsoft Paint (mspaint) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 9 |
| `win-open-power-options` | Opens the classic Power Options dialog (powercfg.cpl) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 14 |
| `win-open-powershell-admin` | Opens an elevated PowerShell window | Windows 10/11 | low - no lasting change | admin: click Yes on UAC, PowerShell | arm + run on the target | 19 |
| `win-open-powershell` | Opens a normal PowerShell window from the Run dialog | Windows 10/11 | low - no lasting change | PowerShell | arm + run on the target | 17 |
| `win-open-programs-uninstall` | Opens Programs and Features (uninstall a program) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 12 |
| `win-open-regedit` | Opens the Registry Editor | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 9 |
| `win-open-reliability-monitor` | Opens the Reliability Monitor history | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 14 |
| `win-open-resource-monitor` | Opens Resource Monitor (resmon) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 8 |
| `win-open-services` | Opens the Services console | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 14 |
| `win-open-snipping-tool` | Opens the classic Snipping Tool | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 14 |
| `win-open-sound-panel` | Opens the classic Sound control panel | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 11 |
| `win-open-startup-folder` | Opens the current user Startup folder (shell:startup) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 15 |
| `win-open-system-info` | Opens System Information (msinfo32) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 10 |
| `win-open-system-properties` | Opens System Properties (sysdm.cpl) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 11 |
| `win-open-task-manager` | Opens Task Manager with Ctrl+Shift+Esc | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 1 |
| `win-open-temp-folder` | Opens the current user Temp folder | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 8 |
| `win-open-user-accounts` | Opens User Accounts (netplwiz) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 10 |
| `win-open-windows-tools` | Opens the classic Windows Administrative Tools folder | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 18 |
| `win-optimize-c-drive` | Runs a TRIM/optimize pass on C: as admin (defrag C: /O) | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 20 |
| `win-remove-startup-loki` | Removes the loki-note, loki-calc and loki-roll Startup entries created by these payloads | Windows 10/11 | medium - changes the system | PowerShell | arm + run on the target | 131 |
| `win-rename-pc-loki` | Renames this PC to LOKI-PC as admin (takes effect after reboot) | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, PowerShell | arm + run on the target | 59 |
| `win-renew-ip` | Releases and renews the DHCP lease | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 39 |
| `win-repair-network` | Resets DNS, Winsock and TCP/IP then renews the lease | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 81 |
| `win-restart-explorer` | Restarts explorer.exe to fix a frozen taskbar or desktop | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 49 |
| `win-restart-now` | Restarts the PC immediately | Windows 10/11 | medium - changes power state | Run dialog + cmd | arm + run on the target | 22 |
| `win-restore-point` | Creates a System Restore checkpoint named Loki as admin | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, PowerShell | arm + run on the target | 91 |
| `win-screenshot-pictures` | Takes a full-screen screenshot saved to Pictures\Screenshots (Win+PrintScreen) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 1 |
| `win-settings-about` | Opens Settings > About this PC | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 19 |
| `win-settings-apps` | Opens Settings > Installed apps | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 26 |
| `win-settings-bluetooth` | Opens Settings > Bluetooth and devices | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 23 |
| `win-settings-default-apps` | Opens Settings > Default apps | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 25 |
| `win-settings-display` | Opens Settings > Display | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 21 |
| `win-settings-proxy` | Opens Settings > Proxy | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 27 |
| `win-settings-startup-apps` | Opens Settings > Startup apps | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 25 |
| `win-settings-storage` | Opens Settings > Storage | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 26 |
| `win-settings-update` | Opens Settings > Windows Update | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 27 |
| `win-settings-wifi` | Opens Settings > Wi-Fi | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 26 |
| `win-sfc-scan` | Runs System File Checker (sfc /scannow) as admin | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 20 |
| `win-share-c-drive` | Shares the whole C: drive as Loki$ with Everyone full access | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 47 |
| `win-show-arp` | Opens cmd and shows the ARP neighbour table | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 12 |
| `win-show-drivers` | Opens cmd and shows the loaded driver list | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 17 |
| `win-show-file-extensions` | Turns on file name extensions in Explorer and refreshes it | Windows 10/11 | medium - changes the system | Run dialog + cmd | arm + run on the target | 160 |
| `win-show-hidden-files` | Shows hidden files in Explorer and refreshes it | Windows 10/11 | medium - changes the system | Run dialog + cmd | arm + run on the target | 155 |
| `win-show-hostname` | Opens cmd and shows the computer name and logged-in user | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 23 |
| `win-show-ipconfig` | Opens cmd and shows the full ipconfig /all output | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 19 |
| `win-show-netstat` | Opens cmd and shows every connection with PIDs | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 18 |
| `win-show-nslookup` | Opens cmd and resolves google.com with nslookup | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 25 |
| `win-show-ping` | Opens cmd and pings 8.8.8.8 four times | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 18 |
| `win-show-route` | Opens cmd and shows the routing table | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 17 |
| `win-show-systeminfo` | Opens cmd and shows the full systeminfo report | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 16 |
| `win-show-tasklist` | Opens cmd and lists all running processes | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 14 |
| `win-show-tracert` | Opens cmd and traces the route to 8.8.8.8 | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 21 |
| `win-show-whoami` | Opens cmd and shows whoami /all (user, groups, privileges) | Windows 10/11 | low - no lasting change | Run dialog + cmd | arm + run on the target | 17 |
| `win-shutdown-60` | Schedules a shutdown in 60 seconds with a Loki message | Windows 10/11 | medium - changes power state | Run dialog + cmd | arm + run on the target | 62 |
| `win-sleep` | Puts the PC to sleep via SetSuspendState | Windows 10/11 | medium - changes power state | Run dialog + cmd | arm + run on the target | 53 |
| `win-snip-screen` | Opens the Snipping Tool overlay (Win+Shift+S) | Windows 10/11 | low - no lasting change | Run dialog | arm + run on the target | 1 |
| `win-startup-calc` | Adds a Startup entry that opens Calculator at every logon (and opens one now) | Windows 10/11 | medium - changes the system | PowerShell | arm + run on the target | 151 |
| `win-startup-notepad` | Adds a Startup entry that opens Notepad at every logon (and opens one now) | Windows 10/11 | medium - changes the system | PowerShell | arm + run on the target | 157 |
| `win-startup-rickroll` | Adds a Startup entry that opens the Rickroll video at every logon | Windows 10/11 | medium - changes the system | PowerShell | arm + run on the target | 156 |
| `win-ultimate-performance` | Enables the hidden Ultimate Performance power plan | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, PowerShell | arm + run on the target | 139 |
| `win-upgrade-all-winget` | Upgrades every installed winget package (may take a while) | Windows 10/11 | low - no lasting change | PowerShell, winget | arm + run on the target | 117 |
| `win-winget-list` | Writes the installed winget packages to the Desktop and opens the list | Windows 10/11 | low - no lasting change | PowerShell, winget | arm + run on the target | 125 |

## macOS - `mac` (49)

macOS host payloads: Terminal launchers, Finder and system tweaks, screenshots, Homebrew / Xcode installs, reports and power commands.

| Payload | Title | OS | Risk | Requires | Usage | Keys |
| --- | --- | --- | --- | --- | --- | ---: |
| `mac-battery-report` | Writes the power/battery report to the Desktop and opens it in TextEdit | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 106 |
| `mac-brew-essentials` | Installs a CLI starter pack with Homebrew (git, wget, jq, htop, tree, nmap, tmux) | macOS | medium - installs software | macOS Terminal, Homebrew, nmap | arm + run on the target | 55 |
| `mac-brew-upgrade` | Updates Homebrew and upgrades every installed formula | macOS | medium - installs software | macOS Terminal, Homebrew | arm + run on the target | 36 |
| `mac-clear-quarantine` | Removes the quarantine flag from everything in Downloads | macOS | medium - changes settings | macOS Terminal | arm + run on the target | 32 |
| `mac-emoji-picker` | Opens the emoji and symbol picker (Ctrl+Cmd+Space) | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 1 |
| `mac-empty-trash` | Empties the Trash for the current user | macOS | medium - changes settings | macOS Terminal | arm + run on the target | 28 |
| `mac-filevault-status` | Shows whether FileVault disk encryption is on | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 26 |
| `mac-finder-list-view` | Makes Finder open folders in list view and restarts Finder | macOS | medium - changes settings | macOS Terminal | arm + run on the target | 94 |
| `mac-flush-dns` | Flushes the DNS cache | macOS | medium - changes settings | macOS Terminal, sudo password | arm + run on the target | 72 |
| `mac-force-quit` | Opens the Force Quit Applications dialog (Cmd+Option+Esc) | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 1 |
| `mac-gatekeeper-status` | Shows the Gatekeeper assessment status | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 25 |
| `mac-hardware-info` | Writes the hardware overview to the Desktop and opens it in TextEdit | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 111 |
| `mac-hide-hidden-files` | Hides hidden files in Finder and restarts Finder | macOS | medium - changes settings | macOS Terminal | arm + run on the target | 88 |
| `mac-install-homebrew` | Installs Homebrew with the official install script | macOS | medium - installs software | macOS Terminal, internet access | arm + run on the target | 106 |
| `mac-install-xcode-cli` | Installs the Xcode Command Line Tools (git, make, clang) | macOS | medium - installs software | macOS Terminal | arm + run on the target | 33 |
| `mac-installed-apps` | Writes the /Applications list to the Desktop and opens it in TextEdit | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 85 |
| `mac-listening-ports` | Lists every listening TCP port with process names | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 38 |
| `mac-lock-screen` | Locks the screen (Ctrl+Cmd+Q) | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 1 |
| `mac-logout` | Opens the Log Out confirmation (Cmd+Shift+Q) | macOS | medium - changes power state | macOS Terminal | arm + run on the target | 1 |
| `mac-mission-control` | Shows Mission Control (Ctrl+Up) | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 1 |
| `mac-mute` | Mutes the output volume | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 54 |
| `mac-open-activity-monitor` | Opens Activity Monitor via Spotlight | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 18 |
| `mac-open-applications` | Opens the Applications folder in Finder | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 29 |
| `mac-open-downloads` | Opens the Downloads folder in Finder | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 27 |
| `mac-open-network-settings` | Opens the Network preference pane | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 72 |
| `mac-open-system-settings` | Opens System Settings | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 36 |
| `mac-open-terminal` | Opens Terminal via Spotlight (Cmd+Space, terminal) | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 10 |
| `mac-public-ip` | Shows the public IP address and saves it to the Desktop | macOS | low - no lasting change | macOS Terminal, curl | arm + run on the target | 60 |
| `mac-rename-computer` | Renames the Mac hostname to loki-mac | macOS | medium - changes settings | macOS Terminal, sudo password | arm + run on the target | 128 |
| `mac-restart` | Restarts the Mac | macOS | medium - changes power state | macOS Terminal, sudo password | arm + run on the target | 31 |
| `mac-screensaver` | Starts the screen saver immediately | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 36 |
| `mac-screenshot-clipboard` | Takes a screenshot to the clipboard (Ctrl+Cmd+Shift+3) | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 1 |
| `mac-screenshot-desktop` | Takes a full screenshot to the Desktop (Cmd+Shift+3) | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 1 |
| `mac-screenshot-toolbar` | Opens the screenshot/recording toolbar (Cmd+Shift+5) | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 1 |
| `mac-show-extensions` | Shows all file extensions in Finder and restarts Finder | macOS | medium - changes settings | macOS Terminal | arm + run on the target | 90 |
| `mac-shutdown` | Shuts the Mac down gracefully via System Events | macOS | medium - changes power state | macOS Terminal | arm + run on the target | 71 |
| `mac-sip-status` | Shows whether System Integrity Protection is enabled | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 25 |
| `mac-sleep-display` | Turns the display off without sleeping | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 32 |
| `mac-sleep` | Puts the Mac to sleep immediately | macOS | medium - changes power state | macOS Terminal | arm + run on the target | 25 |
| `mac-software-update` | Installs all available macOS software updates | macOS | medium - installs software | macOS Terminal, sudo password | arm + run on the target | 34 |
| `mac-timemachine-backup` | Starts a Time Machine backup now | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 29 |
| `mac-timemachine-stop` | Stops a running Time Machine backup | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 28 |
| `mac-toggle-dark-mode` | Toggles dark mode on or off | macOS | medium - changes settings | macOS Terminal | arm + run on the target | 115 |
| `mac-toggle-hidden-files` | Shows hidden files in Finder and restarts Finder | macOS | medium - changes settings | macOS Terminal | arm + run on the target | 87 |
| `mac-volume-max` | Sets the output volume to 100 percent | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 54 |
| `mac-weather` | Shows the terminal weather report from wttr.in | macOS | low - no lasting change | macOS Terminal, curl | arm + run on the target | 26 |
| `mac-wifi-info` | Shows the current Wi-Fi network details with airport -I | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 103 |
| `mac-wifi-password` | Prints the saved password for the Wi-Fi network HomeWiFi (edit the SSID | macOS | low - no lasting change | macOS Terminal, Wi-Fi profile HomeWiFi (edit) | arm + run on the target | 88 |
| `mac-wifi-preferred-list` | Lists the saved preferred Wi-Fi networks | macOS | low - no lasting change | macOS Terminal | arm + run on the target | 58 |

## Linux - `linux` (38)

Linux desktop and server payloads: apt installs and updates, systemd, network, power, cleanup and quick reports.

| Payload | Title | OS | Risk | Requires | Usage | Keys |
| --- | --- | --- | --- | --- | --- | ---: |
| `linux-apt-cleanup` | Removes unused packages and clears the apt cache | Linux | medium - changes the system | Linux terminal, sudo password, apt (Debian/Ubuntu) | arm + run on the target | 50 |
| `linux-battery` | Prints the charge percentage of every battery | Linux | low - no lasting change | Linux terminal | arm + run on the target | 77 |
| `linux-clone-loki` | Clones the Loki repo into ./loki and lists it (edit the URL for your fork) | Linux | medium - changes the system | Linux terminal, git | arm + run on the target | 77 |
| `linux-create-admin-user` | Creates user loki (password Loki123!) in the sudo group | Linux | medium - changes the system | Linux terminal, sudo password | arm + run on the target | 80 |
| `linux-disk-usage` | Shows the 15 biggest items in your home folder | Linux | low - no lasting change | Linux terminal | arm + run on the target | 45 |
| `linux-empty-trash` | Empties the Trash folder for the current user | Linux | low - cleanup | Linux terminal | arm + run on the target | 31 |
| `linux-enable-ssh` | Enables and starts the OpenSSH server | Linux | medium - changes the system | Linux terminal, sudo password | arm + run on the target | 33 |
| `linux-firewall-off` | Disables the ufw firewall | Linux | medium - changes the system | Linux terminal, sudo password | arm + run on the target | 18 |
| `linux-firewall-on` | Enables the ufw firewall | Linux | medium - changes the system | Linux terminal, sudo password | arm + run on the target | 17 |
| `linux-flush-dns` | Flushes the systemd-resolved DNS cache | Linux | medium - changes the system | Linux terminal, sudo password | arm + run on the target | 69 |
| `linux-full-upgrade` | Apt full-upgrade then removes unused packages | Linux | medium - changes the system | Linux terminal, sudo password, apt (Debian/Ubuntu) | arm + run on the target | 52 |
| `linux-install-docker` | Installs Docker with the official get.docker.com convenience script | Linux | medium - installs software | Linux terminal, internet access | arm + run on the target | 40 |
| `linux-install-essentials` | Installs curl, git, jq, htop, tree, tmux and nmap with apt | Linux | medium - installs software | Linux terminal, sudo password, apt (Debian/Ubuntu), nmap, curl | arm + run on the target | 53 |
| `linux-install-net-tools` | Installs nmap, tcpdump and tshark for packet capture and scanning | Linux | medium - installs software | Linux terminal, sudo password, apt (Debian/Ubuntu), nmap | arm + run on the target | 41 |
| `linux-install-tailscale` | Installs Tailscale with the official install script | Linux | medium - installs software | Linux terminal, internet access | arm + run on the target | 50 |
| `linux-install-wireguard` | Installs WireGuard tools and kernel module with apt | Linux | medium - installs software | Linux terminal, sudo password, apt (Debian/Ubuntu) | arm + run on the target | 31 |
| `linux-ip-address` | Shows the hostname IPs and every IPv4 address on the machine | Linux | low - no lasting change | Linux terminal | arm + run on the target | 42 |
| `linux-journal-errors` | Shows the errors from the current boot journal (priority 3 and up) | Linux | low - no lasting change | Linux terminal | arm + run on the target | 32 |
| `linux-listening-ports` | Lists every listening socket with its process (ss -tulpn) | Linux | low - no lasting change | Linux terminal | arm + run on the target | 11 |
| `linux-lock-screen` | Locks the current session with loginctl | Linux | low - no lasting change | Linux terminal | arm + run on the target | 23 |
| `linux-logout` | Logs the current desktop user out immediately | Linux | medium - changes the system | Linux terminal | arm + run on the target | 86 |
| `linux-nmap-lan` | Pings every host on 192.168.1.0/24 with nmap (edit subnet if needed) | Linux | low - no lasting change | Linux terminal, LAN subnet 192.168.1.x (edit), nmap | arm + run on the target | 25 |
| `linux-nmap-localhost` | Runs an nmap TCP connect scan of localhost | Linux | low - no lasting change | Linux terminal, nmap | arm + run on the target | 20 |
| `linux-open-github-loki` | Opens the Loki GitHub page in the default browser | Linux | low - no lasting change | Linux terminal | arm + run on the target | 68 |
| `linux-open-terminal` | Opens the terminal with Ctrl+Alt+T | Linux | low - no lasting change | Linux terminal | arm + run on the target | 1 |
| `linux-public-ip` | Prints the public IP address and saves it to ~/public-ip.txt | Linux | low - no lasting change | Linux terminal, curl | arm + run on the target | 49 |
| `linux-reboot` | Reboots the machine | Linux | medium - changes power state | Linux terminal, sudo password | arm + run on the target | 13 |
| `linux-restart-network` | Restarts NetworkManager to reconnect networking | Linux | medium - changes the system | Linux terminal, sudo password | arm + run on the target | 39 |
| `linux-screenshot` | Takes a screenshot with gnome-screenshot, scrot or ImageMagick (first one found) | Linux | low - no lasting change | Linux terminal, gnome-screenshot or scrot | arm + run on the target | 153 |
| `linux-shutdown` | Powers the machine off | Linux | medium - changes power state | Linux terminal, sudo password | arm + run on the target | 15 |
| `linux-ssh-keys-copy` | Copies ~/.ssh into ~/Desktop/loki-recon/ssh and opens the folder | Linux | low - no lasting change | Linux terminal | arm + run on the target | 133 |
| `linux-suspend` | Suspends the machine to RAM | Linux | medium - changes power state | Linux terminal | arm + run on the target | 19 |
| `linux-sysinfo` | Prints kernel, distro, CPU, memory and disk summary | Linux | low - no lasting change | Linux terminal | arm + run on the target | 71 |
| `linux-terminal-banner` | Opens a terminal and prints a dated Loki banner | Linux | low - no lasting change | Linux terminal | arm + run on the target | 31 |
| `linux-time-sync` | Shows NTP sync state, timezone and local time | Linux | low - no lasting change | Linux terminal | arm + run on the target | 13 |
| `linux-top-processes` | Shows the 15 processes using the most CPU | Linux | low - no lasting change | Linux terminal | arm + run on the target | 32 |
| `linux-update-upgrade` | Apt update and upgrade every package | Linux | medium - changes the system | Linux terminal, sudo password, apt (Debian/Ubuntu) | arm + run on the target | 40 |
| `linux-weather` | Prints the terminal weather report from wttr.in | Linux | low - no lasting change | Linux terminal, curl | arm + run on the target | 17 |

## Loki / Raspberry Pi - `loki` (31)

Drive Loki from any host (dashboard, BadUSB page, SSH, API status, clone, ping) and look after the Pi itself (update + restart, logs, selfcheck, preflight, provision engines, BadUSB gadget, wlan1 monitor/managed, reboot).

| Payload | Title | OS | Risk | Requires | Usage | Keys |
| --- | --- | --- | --- | --- | --- | ---: |
| `loki-api-status-linux` | Fetches /api/status from the Loki dashboard with the default login:login credentials | Linux | low - opens or queries Loki | Linux terminal, Loki Pi reachable as loki-rpi.local:8082, curl | arm + run on the target | 82 |
| `loki-api-status-mac` | Fetches /api/status from the Loki dashboard with the default login:login credentials | macOS | low - opens or queries Loki | macOS Terminal, Loki Pi reachable as loki-rpi.local:8082, curl | arm + run on the target | 91 |
| `loki-api-status-win` | Fetches /api/status from the Loki dashboard with curl.exe and the default login:login credentials | Windows 10/11 | low - opens or queries Loki | PowerShell, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 82 |
| `loki-badusb-page-linux` | Opens the Loki BadUSB page (http://loki-rpi.local:8082/badusb) in the default browser | Linux | low - opens or queries Loki | Linux terminal, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 62 |
| `loki-badusb-page-mac` | Opens the Loki BadUSB page (http://loki-rpi.local:8082/badusb) in the default browser | macOS | low - opens or queries Loki | macOS Terminal, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 49 |
| `loki-badusb-page-win` | Opens the Loki BadUSB page (http://loki-rpi.local:8082/badusb) in the default browser | Windows 10/11 | low - opens or queries Loki | Run dialog, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 35 |
| `loki-clone-mac` | Clones the Loki repo to ~/Loki and opens the folder in Finder | macOS | low - opens or queries Loki | macOS Terminal, git | arm + run on the target | 86 |
| `loki-clone-win` | Clones the Loki repo to %USERPROFILE%\Loki and opens the folder in Explorer | Windows 10/11 | low - opens or queries Loki | PowerShell, git | arm + run on the target | 128 |
| `loki-dashboard-linux` | Opens the Loki dashboard (http://loki-rpi.local:8082) in the default browser | Linux | low - opens or queries Loki | Linux terminal, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 55 |
| `loki-dashboard-mac` | Opens the Loki dashboard (http://loki-rpi.local:8082) in the default browser | macOS | low - opens or queries Loki | macOS Terminal, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 42 |
| `loki-dashboard-win` | Opens the Loki dashboard (http://loki-rpi.local:8082) in the default browser | Windows 10/11 | low - opens or queries Loki | Run dialog, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 28 |
| `loki-pi-follow-logs` | Follows the Loki service journal live (Ctrl+C to stop) | Loki Pi (Raspberry Pi OS) | low - read only | terminal on the Loki Pi | run in a terminal on the Loki Pi | 31 |
| `loki-pi-ip` | Prints every IP address of the Pi | Loki Pi (Raspberry Pi OS) | low - read only | terminal on the Loki Pi | run in a terminal on the Loki Pi | 13 |
| `loki-pi-logs` | Shows the last 120 journal lines of the Loki service | Loki Pi (Raspberry Pi OS) | low - read only | terminal on the Loki Pi | run in a terminal on the Loki Pi | 46 |
| `loki-pi-preflight` | Runs tools/preflight.py (engine and radio report) | Loki Pi (Raspberry Pi OS) | low - read only | terminal on the Loki Pi | run in a terminal on the Loki Pi | 44 |
| `loki-pi-provision` | Runs tools/provision_engines.sh to install missing capture engines | Loki Pi (Raspberry Pi OS) | medium - installs or repairs engines | terminal on the Loki Pi, sudo password | run in a terminal on the Loki Pi | 54 |
| `loki-pi-reboot` | Reboots the Loki Pi | Loki Pi (Raspberry Pi OS) | medium - restarts the Pi or its service | terminal on the Loki Pi, sudo password | run in a terminal on the Loki Pi | 13 |
| `loki-pi-restart-service` | Restarts the Loki service | Loki Pi (Raspberry Pi OS) | medium - restarts the Pi or its service | terminal on the Loki Pi, sudo password | run in a terminal on the Loki Pi | 37 |
| `loki-pi-selfcheck` | Runs tools/selfcheck.py (engines, UI config, handshakes dir, simulated reward tick) | Loki Pi (Raspberry Pi OS) | low - read only | terminal on the Loki Pi | run in a terminal on the Loki Pi | 44 |
| `loki-pi-setup-badusb` | Sets up the USB HID keyboard gadget (/dev/hidg0) with scripts/setup_badusb_gadget.sh | Loki Pi (Raspberry Pi OS) | medium - configures the USB gadget | terminal on the Loki Pi, sudo password | run in a terminal on the Loki Pi | 58 |
| `loki-pi-shutdown` | Powers the Pi off safely | Loki Pi (Raspberry Pi OS) | medium - restarts the Pi or its service | terminal on the Loki Pi, sudo password | run in a terminal on the Loki Pi | 15 |
| `loki-pi-status` | Shows the Loki service status and the last log lines | Loki Pi (Raspberry Pi OS) | low - read only | terminal on the Loki Pi | run in a terminal on the Loki Pi | 56 |
| `loki-pi-update-restart` | Pulls the latest code in /opt/loki and restarts the loki.service unit | Loki Pi (Raspberry Pi OS) | medium - pulls code and restarts the service | terminal on the Loki Pi, sudo password | run in a terminal on the Loki Pi | 72 |
| `loki-pi-wifi-managed` | Puts wlan1 back into normal managed mode | Loki Pi (Raspberry Pi OS) | medium - changes wlan1 mode | terminal on the Loki Pi, sudo password | run in a terminal on the Loki Pi | 108 |
| `loki-pi-wifi-monitor` | Puts wlan1 into monitor mode (same steps as start.sh) | Loki Pi (Raspberry Pi OS) | medium - changes wlan1 mode | terminal on the Loki Pi, sudo password | run in a terminal on the Loki Pi | 108 |
| `loki-ping-linux` | Pings loki-rpi.local four times | Linux | low - opens or queries Loki | Linux terminal, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 26 |
| `loki-ping-mac` | Pings loki-rpi.local four times | macOS | low - opens or queries Loki | macOS Terminal, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 35 |
| `loki-ping-win` | Pings loki-rpi.local four times and leaves the window open | Windows 10/11 | low - opens or queries Loki | Run dialog + cmd, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 33 |
| `loki-ssh-linux` | SSHes into the Loki Pi as loki@loki-rpi.local from a terminal | Linux | low - opens or queries Loki | Linux terminal, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 25 |
| `loki-ssh-mac` | SSHes into the Loki Pi as loki@loki-rpi.local from Terminal | macOS | low - opens or queries Loki | macOS Terminal, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 34 |
| `loki-ssh-win` | Opens PowerShell and SSHes into the Loki Pi as loki@loki-rpi.local | Windows 10/11 | low - opens or queries Loki | PowerShell, Loki Pi reachable as loki-rpi.local:8082 | arm + run on the target | 41 |

## Recon - `recon` (41)

Read-only information gathering for Windows, macOS and Linux: writes a report under Desktop/loki-recon (or ~/Desktop/loki-recon) and opens it.

| Payload | Title | OS | Risk | Requires | Usage | Keys |
| --- | --- | --- | --- | --- | --- | ---: |
| `recon-linux-apt-history` | Shows the last 30 package install/upgrade events from dpkg.log | Linux | low - read only | Linux terminal | arm + run on the target | 60 |
| `recon-linux-browser-history` | Copies Chrome, Chromium and Firefox history databases to ~/Desktop/loki-recon | Linux | low - read only | Linux terminal | arm + run on the target | 346 |
| `recon-linux-cron` | Shows the user crontab and system cron directories | Linux | low - read only | Linux terminal | arm + run on the target | 67 |
| `recon-linux-env` | Prints every environment variable, sorted | Linux | low - read only | Linux terminal | arm + run on the target | 12 |
| `recon-linux-full-report` | Writes kernel, distro, CPU, memory, disks, network and ports to ~/Desktop/loki-recon/report.txt and opens it | Linux | low - read only | Linux terminal | arm + run on the target | 230 |
| `recon-linux-hardware` | Prints CPU, block devices, USB devices and memory | Linux | low - read only | Linux terminal | arm + run on the target | 41 |
| `recon-linux-installed` | Writes every installed Debian package with version to ~/Desktop/loki-recon/installed.txt | Linux | low - read only | Linux terminal | arm + run on the target | 152 |
| `recon-linux-network` | Prints interfaces, routes, DNS config, listening sockets and ARP neighbours | Linux | low - read only | Linux terminal | arm + run on the target | 60 |
| `recon-linux-services` | Lists every running systemd service | Linux | low - read only | Linux terminal | arm + run on the target | 53 |
| `recon-linux-ssh-keys` | Lists ~/.ssh and prints every public key | Linux | low - read only | Linux terminal | arm + run on the target | 45 |
| `recon-linux-suids` | Finds every setuid root binary and saves the list to ~/Desktop/loki-recon/suid.txt | Linux | low - read only | Linux terminal | arm + run on the target | 106 |
| `recon-linux-users` | Lists accounts, sudo group members and recent logins | Linux | low - read only | Linux terminal, sudo password | arm + run on the target | 93 |
| `recon-linux-wifi-scan` | Scans nearby Wi-Fi networks with nmcli (SSID, signal, security) | Linux | low - read only | Linux terminal | arm + run on the target | 48 |
| `recon-mac-browser-history` | Copies Chrome and Safari history databases to ~/Desktop/loki-recon and opens the folder | macOS | low - read only | macOS Terminal | arm + run on the target | 403 |
| `recon-mac-firewall-state` | Prints the macOS application firewall global state | macOS | low - read only | macOS Terminal | arm + run on the target | 75 |
| `recon-mac-full-report` | Writes hardware, software, network, users and listening ports to ~/Desktop/loki-recon/report.txt and opens it | macOS | low - read only | macOS Terminal | arm + run on the target | 287 |
| `recon-mac-launchagents` | Lists all LaunchAgents and LaunchDaemons to ~/Desktop/loki-recon/launchagents.txt and opens it | macOS | low - read only | macOS Terminal | arm + run on the target | 222 |
| `recon-mac-login-items` | Lists the login items that start with your account and shows them | macOS | low - read only | macOS Terminal | arm + run on the target | 137 |
| `recon-mac-mounts` | Lists mounted volumes and disk usage to ~/Desktop/loki-recon/disks.txt and opens it | macOS | low - read only | macOS Terminal | arm + run on the target | 167 |
| `recon-mac-network` | Writes ifconfig, routing table, ARP cache and DNS config to ~/Desktop/loki-recon/network.txt and opens it | macOS | low - read only | macOS Terminal | arm + run on the target | 159 |
| `recon-mac-shell-history` | Copies the zsh and bash command history to ~/Desktop/loki-recon and opens it | macOS | low - read only | macOS Terminal | arm + run on the target | 184 |
| `recon-mac-ssh-keys` | Copies ~/.ssh to ~/Desktop/loki-recon/ssh and opens the folder | macOS | low - read only | macOS Terminal | arm + run on the target | 116 |
| `recon-mac-users` | Lists local user accounts to ~/Desktop/loki-recon/users.txt and opens it | macOS | low - read only | macOS Terminal | arm + run on the target | 240 |
| `recon-mac-wifi-scan` | Scans nearby Wi-Fi networks with airport -s | macOS | low - read only | macOS Terminal | arm + run on the target | 103 |
| `recon-win-antivirus` | Lists installed antivirus products and their state to Desktop\loki-recon\antivirus.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 365 |
| `recon-win-arp-sweep` | Pings 192.168.1.1-254 in parallel, then writes the ARP table to Desktop\loki-recon\arp-sweep.txt and opens it (edit subnet if needed) | Windows 10/11 | low - read only | Run dialog + cmd, LAN subnet 192.168.1.x (edit) | arm + run on the target | 280 |
| `recon-win-browser-history` | Copies Chrome, Edge and Firefox history databases to Desktop\loki-recon and opens the folder | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 615 |
| `recon-win-dns-cache` | Dumps the DNS cache to Desktop\loki-recon\dns-cache.txt and opens it | Windows 10/11 | low - read only | Run dialog + cmd | arm + run on the target | 223 |
| `recon-win-drives` | Lists filesystem drives with size and free space to Desktop\loki-recon\drives.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 279 |
| `recon-win-env-vars` | Writes all environment variables to Desktop\loki-recon\env.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 276 |
| `recon-win-full-report` | Writes whoami, systeminfo, ipconfig, netstat, arp, route, users and admins to Desktop\loki-recon\report.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 716 |
| `recon-win-hotfixes` | Lists the 40 most recent Windows updates to Desktop\loki-recon\hotfixes.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 331 |
| `recon-win-installed` | Lists installed programs with versions and publishers to Desktop\loki-recon\installed-apps.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 592 |
| `recon-win-network` | Full network report (ipconfig, arp, route, netstat, nslookup) to Desktop\loki-recon\network.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 334 |
| `recon-win-open-ports` | Lists every listening TCP port with its PID to Desktop\loki-recon\listening-ports.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 270 |
| `recon-win-scheduled-tasks` | Writes all scheduled tasks (verbose) to Desktop\loki-recon\scheduled-tasks.txt and opens it | Windows 10/11 | low - read only | Run dialog + cmd | arm + run on the target | 242 |
| `recon-win-shares` | Lists SMB shares and their permissions to Desktop\loki-recon\shares.txt and opens it | Windows 10/11 | low - read only | Run dialog + cmd | arm + run on the target | 206 |
| `recon-win-ssh-keys` | Copies the user .ssh folder to Desktop\loki-recon\ssh and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 294 |
| `recon-win-startup-items` | Lists every Startup item (registry Run keys, startup folders) to Desktop\loki-recon\startup.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 315 |
| `recon-win-users` | Writes local users, privileges and admins to Desktop\loki-recon\users.txt and opens it | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 274 |
| `recon-win-wifi-keys` | Dumps every saved Wi-Fi profile and its cleartext key to Desktop\wifi-keys.txt and opens it (English Windows) | Windows 10/11 | low - read only | PowerShell | arm + run on the target | 431 |

## Security / red team - `sec` (63)

Reverse shells, download-and-exec, persistence, loot copies and firewall/AV toggles.  Placeholders to edit first: 10.0.0.1:4444 (listener), Loki123! (new account password), the SSH key placeholder and the download URL.

| Payload | Title | OS | Risk | Requires | Usage | Keys |
| --- | --- | --- | --- | --- | --- | ---: |
| `sec-linux-add-ssh-key` | Appends the Loki public key to ~/.ssh/authorized_keys (replace the key placeholder first) | Linux | medium - changes the system | Linux terminal, SSH public key placeholder (edit) | arm + run on the target | 166 |
| `sec-linux-bashrc-persistence` | Appends a downloader line to ~/.bashrc so it runs with every new shell | Linux | medium - adds persistence | Linux terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 57 |
| `sec-linux-chrome-logins` | Copies Chrome and Chromium Login Data, Cookies and Local State to ~/Desktop/loki-loot | Linux | medium - copies local data | Linux terminal | arm + run on the target | 342 |
| `sec-linux-cron-persistence` | Adds an @reboot cron job that downloads a.sh and runs it at every boot | Linux | medium - adds persistence | Linux terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 90 |
| `sec-linux-download-exec` | Downloads a.sh from 10.0.0.1 with curl and pipes it into bash (edit URL) | Linux | high - downloads and runs code | Linux terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 37 |
| `sec-linux-firewall-off` | Flushes iptables and disables ufw so nothing blocks connections | Linux | high - weakens security | Linux terminal, sudo password | arm + run on the target | 55 |
| `sec-linux-loot-all` | One-shot loot - SSH keys, shell history, browser logins, Wi-Fi profiles and system info into ~/Desktop/loki-loot | Linux | medium - copies local data | Linux terminal | arm + run on the target | 558 |
| `sec-linux-pty-upgrade` | Spawns a PTY around /bin/bash to upgrade a dumb shell | Linux | high - opens a remote shell | Linux terminal, python3 | arm + run on the target | 49 |
| `sec-linux-remove-persistence` | Removes the Loki cron job, bashrc line and user systemd unit added by the persistence payloads | Linux | low - cleanup | Linux terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 209 |
| `sec-linux-reverse-shell-nc` | Netcat reverse shell to 10.0.0.1:4444 using a FIFO (edit IP and port) | Linux | high - opens a remote shell | Linux terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 80 |
| `sec-linux-reverse-shell-python` | Python3 reverse shell to 10.0.0.1:4444 (edit IP and port) | Linux | high - opens a remote shell | Linux terminal, listener at 10.0.0.1:4444 (edit), python3 | arm + run on the target | 189 |
| `sec-linux-reverse-shell` | Bash reverse shell to 10.0.0.1:4444 (start a listener first | Linux | high - opens a remote shell | Linux terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 40 |
| `sec-linux-setuid-bash` | Copies bash to /tmp/loki-sh with the setuid bit as a quick root shell trick | Linux | high - weakens security | Linux terminal | arm + run on the target | 72 |
| `sec-linux-ssh-root-login` | Allows SSH root login with PermitRootLogin yes and restarts sshd | Linux | high - weakens security | Linux terminal, sudo password | arm + run on the target | 107 |
| `sec-linux-sudo-nopasswd` | Grants the current user passwordless sudo via /etc/sudoers.d/loki | Linux | high - weakens security | Linux terminal, sudo password | arm + run on the target | 103 |
| `sec-linux-systemd-user-persistence` | Installs a user systemd unit loki-agent that runs a downloader at boot and enables linger | Linux | medium - adds persistence | Linux terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 335 |
| `sec-linux-tcpdump-capture` | Captures 30 seconds of all traffic to /tmp/loki.pcap with tcpdump, then shows the file | Linux | medium - changes the system | Linux terminal, sudo password | arm + run on the target | 76 |
| `sec-linux-wifi-monitor` | Puts wlan0 into monitor mode and shows the interface info (edit the interface if needed) | Linux | medium - changes the system | Linux terminal, sudo password | arm + run on the target | 108 |
| `sec-mac-add-ssh-key` | Appends the Loki public key to ~/.ssh/authorized_keys (replace the key placeholder first) | macOS | medium - changes the system | macOS Terminal, SSH public key placeholder (edit) | arm + run on the target | 172 |
| `sec-mac-admin-user` | Creates admin user loki (password Loki123!) with sysadminctl | macOS | medium - creates an admin account | macOS Terminal, sudo password | arm + run on the target | 67 |
| `sec-mac-download-exec` | Downloads a.sh from 10.0.0.1 and pipes it straight into bash (edit URL) | macOS | high - downloads and runs code | macOS Terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 46 |
| `sec-mac-enable-screen-sharing` | Enables Screen Sharing / VNC as root | macOS | medium - changes the system | macOS Terminal, sudo password | arm + run on the target | 93 |
| `sec-mac-enable-ssh` | Turns on Remote Login (SSH) | macOS | medium - changes the system | macOS Terminal, sudo password | arm + run on the target | 46 |
| `sec-mac-firewall-off` | Turns the application firewall off | macOS | high - weakens security | macOS Terminal, sudo password | arm + run on the target | 84 |
| `sec-mac-firewall-on` | Turns the application firewall on | macOS | low - restores security | macOS Terminal, sudo password | arm + run on the target | 83 |
| `sec-mac-gatekeeper-off` | Disables Gatekeeper so unsigned apps can launch | macOS | high - weakens security | macOS Terminal, sudo password | arm + run on the target | 38 |
| `sec-mac-gatekeeper-on` | Re-enables Gatekeeper | macOS | low - restores security | macOS Terminal, sudo password | arm + run on the target | 37 |
| `sec-mac-launchagent-persistence` | Installs a LaunchAgent com.loki.agent that re-runs a downloader at every login and loads it now | macOS | medium - adds persistence | macOS Terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 531 |
| `sec-mac-login-item-persistence` | Adds Calculator as a login item that opens at every login | macOS | medium - adds persistence | macOS Terminal | arm + run on the target | 159 |
| `sec-mac-loot-all` | One-shot loot - browser data, keychain dump, SSH keys, shell history and system info into ~/Desktop/loki-loot | macOS | medium - copies local data | macOS Terminal | arm + run on the target | 604 |
| `sec-mac-loot-chrome` | Copies Chrome Login Data, Cookies and Local State to ~/Desktop/loki-loot | macOS | medium - copies local data | macOS Terminal | arm + run on the target | 425 |
| `sec-mac-loot-keychain` | Dumps the login keychain metadata to ~/Desktop/loki-loot/keychain-dump.txt (click Allow on prompts) | macOS | medium - copies local data | macOS Terminal | arm + run on the target | 157 |
| `sec-mac-loot-safari` | Copies Safari History.db and cookies to ~/Desktop/loki-loot | macOS | medium - copies local data | macOS Terminal | arm + run on the target | 302 |
| `sec-mac-remove-persistence` | Unloads and deletes the com.loki.agent LaunchAgent installed by the persistence payload | macOS | low - cleanup | macOS Terminal | arm + run on the target | 133 |
| `sec-mac-reverse-shell-nc` | Netcat reverse shell to 10.0.0.1:4444 using a FIFO (edit IP and port) | macOS | high - opens a remote shell | macOS Terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 89 |
| `sec-mac-reverse-shell-python` | Python3 reverse shell to 10.0.0.1:4444 (edit IP and port) | macOS | high - opens a remote shell | macOS Terminal, listener at 10.0.0.1:4444 (edit), python3 | arm + run on the target | 198 |
| `sec-mac-reverse-shell` | Bash reverse shell to 10.0.0.1:4444 from Terminal (start a listener first | macOS | high - opens a remote shell | macOS Terminal, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 49 |
| `sec-mac-ssh-keygen` | Generates an ed25519 key pair ~/.ssh/id_loki without a passphrase and prints the public key | macOS | medium - changes the system | macOS Terminal | arm + run on the target | 91 |
| `sec-mac-sudo-nopasswd` | Grants the current user passwordless sudo via /etc/sudoers.d/loki | macOS | high - weakens security | macOS Terminal, sudo password | arm + run on the target | 123 |
| `sec-win-amsi-patch` | Patches the AMSI context in this PowerShell window so script scanners see nothing | Windows 10/11 | high - weakens security | PowerShell | arm + run on the target | 193 |
| `sec-win-chrome-logins` | Copies Chrome Login Data, Local State and Cookies to Desktop\loki-loot for offline decryption | Windows 10/11 | medium - copies local data | PowerShell | arm + run on the target | 637 |
| `sec-win-defender-exclusion` | Adds C:\ and powershell.exe to the Defender exclusions as admin | Windows 10/11 | medium - changes the system | admin: click Yes on UAC, PowerShell | arm + run on the target | 109 |
| `sec-win-defender-off` | Disables Defender realtime, IOAV and script scanning as admin (until reboot/update) | Windows 10/11 | high - weakens security | admin: click Yes on UAC, PowerShell | arm + run on the target | 161 |
| `sec-win-defender-reenable` | Turns Defender realtime protection back on as admin | Windows 10/11 | low - restores security | admin: click Yes on UAC, PowerShell | arm + run on the target | 70 |
| `sec-win-discord-leveldb` | Copies the Discord Local Storage leveldb folder (session tokens) to Desktop\loki-loot | Windows 10/11 | medium - copies local data | PowerShell | arm + run on the target | 301 |
| `sec-win-download-exec` | Downloads payload.exe from 10.0.0.1 into TEMP and runs it | Windows 10/11 | high - downloads and runs code | PowerShell, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 108 |
| `sec-win-edge-logins` | Copies Edge Login Data, Local State and Cookies to Desktop\loki-loot | Windows 10/11 | medium - copies local data | PowerShell | arm + run on the target | 473 |
| `sec-win-firefox-logins` | Copies Firefox logins.json, key4.db and cookies.sqlite to Desktop\loki-loot | Windows 10/11 | medium - copies local data | PowerShell | arm + run on the target | 560 |
| `sec-win-firewall-off` | Turns off all three Windows Firewall profiles as admin | Windows 10/11 | high - weakens security | admin: click Yes on UAC, PowerShell | arm + run on the target | 88 |
| `sec-win-firewall-on` | Turns Windows Firewall back on for all profiles as admin | Windows 10/11 | low - restores security | admin: click Yes on UAC, PowerShell | arm + run on the target | 87 |
| `sec-win-hidden-admin` | Creates admin user loki (Loki123!) and hides it from the logon screen | Windows 10/11 | medium - creates an admin account | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 198 |
| `sec-win-loot-all` | One-shot loot - copies browser logins, Wi-Fi keys, SSH keys, PS history and a system report into Desktop\loki-loot | Windows 10/11 | medium - copies local data | PowerShell | arm + run on the target | 1594 |
| `sec-win-open-port-4444` | Adds an inbound firewall rule allowing TCP 4444 (listener port) as admin | Windows 10/11 | high - weakens security | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 107 |
| `sec-win-powershell-history` | Copies the PowerShell command history to Desktop\loki-loot\ps-history.txt | Windows 10/11 | medium - copies local data | PowerShell | arm + run on the target | 369 |
| `sec-win-ps-exec-bypass` | Sets the PowerShell ExecutionPolicy to Bypass machine-wide as admin | Windows 10/11 | high - weakens security | admin: click Yes on UAC, PowerShell | arm + run on the target | 73 |
| `sec-win-remove-persistence` | Removes the LokiAgent Run key, scheduled task and Startup file added by the persistence payloads | Windows 10/11 | low - cleanup | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 199 |
| `sec-win-reverse-shell-downloader` | One-liner that downloads and runs shell.ps1 from 10.0.0.1 (edit URL) | Windows 10/11 | high - opens a remote shell | PowerShell, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 74 |
| `sec-win-reverse-shell` | PowerShell reverse shell to 10.0.0.1:4444 (start a listener first | Windows 10/11 | high - opens a remote shell | PowerShell, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 353 |
| `sec-win-run-key-persistence` | Adds an HKCU Run key that re-runs a PowerShell downloader at every logon | Windows 10/11 | medium - adds persistence | PowerShell, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 162 |
| `sec-win-sam-hive-copy` | Saves the SAM, SYSTEM and SECURITY registry hives to the Desktop for offline hash cracking | Windows 10/11 | medium - copies local data | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 185 |
| `sec-win-schtask-persistence` | Creates a hidden highest-privilege logon scheduled task LokiAgent that runs a downloader | Windows 10/11 | medium - adds persistence | admin: click Yes on UAC, PowerShell, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 138 |
| `sec-win-startup-persistence` | Writes loki-agent.cmd (PowerShell downloader) into the Startup folder for every logon | Windows 10/11 | medium - adds persistence | PowerShell, listener at 10.0.0.1:4444 (edit) | arm + run on the target | 189 |
| `sec-win-uac-off` | Disables the UAC consent prompt (EnableLUA=0, reboot needed) as admin | Windows 10/11 | high - weakens security | admin: click Yes on UAC, Run dialog + cmd | arm + run on the target | 112 |

## Pranks and fun - `prank` (35)

Harmless crowd-pleasers: Rickrolls, voices, fake screens, notepad and calculator armies, rainbow text, caps-lock light show.

| Payload | Title | OS | Risk | Requires | Usage | Keys |
| --- | --- | --- | --- | --- | --- | ---: |
| `prank-linux-fake-hack` | Runs cmatrix when installed, else prints a wall of base64 noise like a hacker screen | Linux | low - harmless fun | Linux terminal, cmatrix (optional) | arm + run on the target | 115 |
| `prank-linux-fortune-cow` | Prints a fortune through cowsay when installed, else a friendly Loki line | Linux | low - harmless fun | Linux terminal, fortune + cowsay (optional) | arm + run on the target | 60 |
| `prank-linux-open-tabs` | Opens the Rickroll, a random Wikipedia page and a Loki search in the default browser | Linux | low - harmless fun | Linux terminal | arm + run on the target | 146 |
| `prank-linux-rickroll-fullscreen` | Opens the Rickroll (autoplay) and presses F11 for fullscreen | Linux | low - harmless fun | Linux terminal | arm + run on the target | 71 |
| `prank-linux-rickroll` | Opens the Rickroll video in the default browser | Linux | low - harmless fun | Linux terminal | arm + run on the target | 57 |
| `prank-linux-say-hello` | Speaks "Loki was here" with spd-say, falling back to espeak | Linux | low - harmless fun | Linux terminal, spd-say or espeak | arm + run on the target | 75 |
| `prank-linux-yes-loki` | Floods the terminal with 500 lines of "Loki was here" | Linux | low - harmless fun | Linux terminal | arm + run on the target | 35 |
| `prank-mac-open-tabs` | Opens the Rickroll, a random Wikipedia page and a Loki search in the default browser | macOS | low - harmless fun | macOS Terminal | arm + run on the target | 133 |
| `prank-mac-rickroll-fullscreen` | Opens the Rickroll (autoplay) and toggles fullscreen in the browser | macOS | low - harmless fun | macOS Terminal | arm + run on the target | 58 |
| `prank-mac-rickroll` | Opens the Rickroll video in the default browser | macOS | low - harmless fun | macOS Terminal | arm + run on the target | 44 |
| `prank-mac-say-hello` | Makes the Mac say "Loki was here" out loud | macOS | low - harmless fun | macOS Terminal | arm + run on the target | 30 |
| `prank-mac-say-rickroll` | Makes the Mac speak the first lines of Never Gonna Give You Up | macOS | low - harmless fun | macOS Terminal | arm + run on the target | 66 |
| `prank-mac-say-takeover` | Makes the Mac announce that Loki has taken over | macOS | low - harmless fun | macOS Terminal | arm + run on the target | 55 |
| `prank-mac-screenshot-spam` | Takes five screenshots to the Desktop in a row (Cmd+Shift+3) | macOS | low - harmless fun | macOS Terminal | arm + run on the target | 5 |
| `prank-mac-volume-rickroll` | Sets the volume to 100 and opens the Rickroll video | macOS | low - harmless fun | macOS Terminal | arm + run on the target | 88 |
| `prank-win-beep-melody` | Plays a short three-tone beep melody three times through the PC speaker | Windows 10/11 | low - harmless fun | PowerShell | arm + run on the target | 138 |
| `prank-win-calc-army` | Opens 10 Calculator windows | Windows 10/11 | low - harmless fun | Run dialog + cmd | arm + run on the target | 42 |
| `prank-win-capslock-show` | Blinks Caps Lock 25 times like a tiny light show | Windows 10/11 | low - harmless fun | Run dialog | arm + run on the target | 25 |
| `prank-win-fake-bsod` | Shows a fullscreen fake blue-screen-of-death form with a Loki message (press Esc to close) | Windows 10/11 | low - harmless fun | PowerShell | arm + run on the target | 530 |
| `prank-win-fake-error` | Pops a fake System Error message box that says Loki has taken over this PC | Windows 10/11 | low - harmless fun | PowerShell | arm + run on the target | 166 |
| `prank-win-fake-progress` | Shows a fake "Installing Loki" progress bar from 0 to 100 percent in PowerShell | Windows 10/11 | low - harmless fun | PowerShell | arm + run on the target | 139 |
| `prank-win-ghost-typer` | Opens Notepad and types a mysterious ghost message with pauses | Windows 10/11 | low - harmless fun | Run dialog | arm + run on the target | 91 |
| `prank-win-hack-screen` | Green hacker-style cmd window streaming netstat connections with a LOKI IS IN title | Windows 10/11 | low - harmless fun | Run dialog + cmd | arm + run on the target | 91 |
| `prank-win-love-note` | Opens Notepad and types a friendly note for whoever finds the PC | Windows 10/11 | low - harmless fun | Run dialog | arm + run on the target | 138 |
| `prank-win-matrix-tree` | Green-on-black cmd window that streams the directory tree of C: | Windows 10/11 | low - harmless fun | Run dialog + cmd | arm + run on the target | 34 |
| `prank-win-notepad-army` | Opens 10 Notepad windows | Windows 10/11 | low - harmless fun | Run dialog + cmd | arm + run on the target | 45 |
| `prank-win-rainbow-text` | Fills the PowerShell window with lines of LOKI WAS HERE in cycling colours | Windows 10/11 | low - harmless fun | PowerShell | arm + run on the target | 110 |
| `prank-win-rickroll-fullscreen` | Opens the Rickroll and hits F11 for fullscreen | Windows 10/11 | low - harmless fun | Run dialog + cmd | arm + run on the target | 52 |
| `prank-win-rickroll-tabs` | Opens the Rickroll plus two more browser tabs | Windows 10/11 | low - harmless fun | Run dialog + cmd | arm + run on the target | 161 |
| `prank-win-rickroll` | Opens the Rickroll video in the default browser | Windows 10/11 | low - harmless fun | Run dialog + cmd | arm + run on the target | 40 |
| `prank-win-screen-flip` | Flips the screen upside down with Ctrl+Alt+Down, waits 3 seconds, flips it back (Intel driver shortcut) | Windows 10/11 | low - harmless fun | Run dialog | arm + run on the target | 2 |
| `prank-win-screen-rotate` | Rotates the screen 180 degrees with Ctrl+Alt+arrows, waits, then puts it back (Intel driver shortcut) | Windows 10/11 | low - harmless fun | Run dialog | arm + run on the target | 4 |
| `prank-win-speak-hello` | Makes the PC say "Loki was here. Resistance is futile." out loud | Windows 10/11 | low - harmless fun | PowerShell | arm + run on the target | 156 |
| `prank-win-speak-rickroll` | Speaks the first lines of Never Gonna Give You Up | Windows 10/11 | low - harmless fun | PowerShell | arm + run on the target | 208 |
| `prank-win-take-a-break` | Opens Notepad with a take-a-break reminder | Windows 10/11 | low - harmless fun | Run dialog | arm + run on the target | 136 |

## Demos and keyboard tests - `demo` (8)

Typing tests, key tours and hello payloads - prove the HID keyboard reaches the target before running the bigger payloads.

| Payload | Title | OS | Risk | Requires | Usage | Keys |
| --- | --- | --- | --- | --- | --- | ---: |
| `demo-linux-typing-test` | Terminal writes a pangram plus every symbol row to /tmp/loki-typing-test.txt, then prints it | Linux | low - types text only | Linux terminal | arm + run on the target | 150 |
| `demo-mac-clipboard-hello` | Puts "Hello from Loki BadUSB" on the clipboard and prints it back in Terminal | macOS | low - types text only | macOS Terminal | arm + run on the target | 60 |
| `demo-mac-typing-test` | Terminal captures a pangram plus every symbol row to ~/Desktop/loki-typing-test.txt and opens it | macOS | low - types text only | macOS Terminal | arm + run on the target | 182 |
| `demo-win-countdown` | Notepad countdown from 10 to LIFTOFF, one STRINGLN per line | Windows 10/11 | low - types text only | Run dialog | arm + run on the target | 47 |
| `demo-win-key-tour` | Notepad demo of TAB, ENTER and arrow keys (types aXbc to show the cursor move) | Windows 10/11 | low - types text only | Run dialog | arm + run on the target | 46 |
| `demo-win-shell-ok` | Proves the keyboard works end to end - cmd writes loki-badusb-ok.txt to the Desktop and opens it | Windows 10/11 | low - types text only | Run dialog + cmd | arm + run on the target | 121 |
| `demo-win-typing-test` | Opens Notepad and types a pangram plus every symbol row - the full keyboard check | Windows 10/11 | low - types text only | Run dialog | arm + run on the target | 95 |
| `hello-notepad` | Opens Notepad and types a hello message - the safe first test payload | Windows 10/11 | low - types text only | Run dialog | arm + run on the target | 33 |

