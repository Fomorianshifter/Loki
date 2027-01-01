# Loki bettercap caplets

This folder is the single home for every bettercap caplet Loki ships or
can use. It was filled on 2027-01-01 from the official bettercap/caplets repo
and 24 community caplet repositories (see SOURCES.json for URLs +
commit hashes; INDEX.md lists every file).

- **140 caplets** total (105 under community/, the official
  tree at the root, plus the Loki presets below).
- Official names work exactly as documented upstream:
  `hstshijack/hstshijack`, `http-ui`, `https-ui`, `netmon`, `massdeauth`,
  `download-autopwn/download-autopwn`, ...
- Community caplets: `community/<owner>--<repo>/<path>`.
- Loki presets: `loki-autostart` (same commands as the bettercap engine
  eval), `loki-wifi-recon`, `loki-handshake-hunt`, `loki-dashboard`,
  `loki-caplets` (runs caplets.paths + caplets.show).

## How Loki uses them

The bettercap capture engine prepends this folder to `CAPSPATH` when it
starts (plugins/capture_engines.py bettercap_env), so inside a Loki-started
bettercap session `caplets.show` lists them and `-caplet <name>` /
`caplets.load <name>` resolve them from any working directory. Pick one
with config.toml:

`@toml
[plugins.capture_engines.engines.bettercap]
caplet = "hstshijack/hstshijack"   # extra caplet loaded after the eval
caplets_dir = "caplets"            # default: <repo>/caplets
`@

Manual runs (from the repo root, where the engine sits in `./caplets/`):

`@bash
bettercap -iface wlan1 -caplet loki-autostart
bettercap -iface wlan1 -eval "wifi.recon on" -caplet hstshijack/hstshijack
cd caplets && bettercap -iface wlan1 -caplet netmon
`@

On the Pi the checkout is `/opt/loki`, so `/opt/loki/caplets` is picked up
automatically when running from `/opt/loki` (systemd WorkingDirectory).
`python3 tools/caplets.py --list` lists them, `--search <text>` filters,
`--show <name>` prints one, `python3 tools/caplets.py --sync` copies the
whole folder to `~/caplets` (also in bettercap's default search path).

## Sources

- [bettercap/caplets](https://github.com/bettercap/caplets) - 135 caplets, commit eb626871ad99
- [androidmalware/bettercap_caplets](https://github.com/androidmalware/bettercap_caplets) - 1 caplets, commit 3e534cce1710
- [Samsar4/Caplets](https://github.com/Samsar4/Caplets) - 2 caplets, commit 667694df7f36
- [Beef4104/Bettercap-HSTS-Hijack](https://github.com/Beef4104/Bettercap-HSTS-Hijack) - 2 caplets, commit 032bcdf29ea6
- [warecrer/Bettercap-caplets](https://github.com/warecrer/Bettercap-caplets) - 26 caplets, commit 5fe595c13327
- [XingSc29/hstshijack](https://github.com/XingSc29/hstshijack) - 1 caplets, commit 3547b93739f1
- [MBHudson/bettercap-apex](https://github.com/MBHudson/bettercap-apex) - 18 caplets, commit 75da18a09eda
- [ac3lives/Bettercap2-Caplets](https://github.com/ac3lives/Bettercap2-Caplets) - 1 caplets, commit 2240b24a7c64
- [vernonthedev/drule-https-downgrader](https://github.com/vernonthedev/drule-https-downgrader) - 1 caplets, commit 6aab88e78d9b
- [gnebbia/bettercap_caplets](https://github.com/gnebbia/bettercap_caplets) - 2 caplets, commit b93ca95e79ab
- [fugitivus/bettercap-caplets](https://github.com/fugitivus/bettercap-caplets) - 3 caplets, commit 2b8dd3efb2e7
- [amesysia/mitm-automation-bettercap](https://github.com/amesysia/mitm-automation-bettercap) - 1 caplets, commit e7364fa9c3b4
- [kaisenlinux/bettercap-caplets](https://github.com/kaisenlinux/bettercap-caplets) - 29 caplets, commit 7e7c15091c4e
- [Achraf-Bouharkat/Bettercap-Caplet-Script-for-arp-spoofing](https://github.com/Achraf-Bouharkat/Bettercap-Caplet-Script-for-arp-spoofing) - 1 caplets, commit 629822d70de4
- [Achraf-Bouharkat/Bettercap-Caplet-Script-for-arp-dns-spoofing](https://github.com/Achraf-Bouharkat/Bettercap-Caplet-Script-for-arp-dns-spoofing) - 1 caplets, commit cb9797ebba76
- [m4rv4x/caplets](https://github.com/m4rv4x/caplets) - 3 caplets, commit 486b09624504
- [saccharide/bettercap-caplets](https://github.com/saccharide/bettercap-caplets) - 2 caplets, commit a1d3b895934e
- [emirhangungormez/bettercap_caplets_hstshijack_update](https://github.com/emirhangungormez/bettercap_caplets_hstshijack_update) - 1 caplets, commit a1001c4ad02a
- [Beef4104/Bettercap-Spoof-Caplet](https://github.com/Beef4104/Bettercap-Spoof-Caplet) - 1 caplets, commit ff51e6749fc1
- [b3tt3rfun/caplets-bugs](https://github.com/b3tt3rfun/caplets-bugs) - 2 caplets, commit 8659e543c100
- [favian-jpt/MITM-Caplet](https://github.com/favian-jpt/MITM-Caplet) - 1 caplets, commit ca8780f2f9b8
- [griffin-sh/bettercap-mitm-automation](https://github.com/griffin-sh/bettercap-mitm-automation) - 1 caplets, commit 6c8ed4ef7719
- [paarthkaringula2004/Ultimate-Spoof-Caplet](https://github.com/paarthkaringula2004/Ultimate-Spoof-Caplet) - 3 caplets, commit 202b1ef99c19
- [favian-jpt/hsthijack-caplet](https://github.com/favian-jpt/hsthijack-caplet) - 1 caplets, commit 7099906218b6
- [xscriptt13/bettercap-caplet-for-beef](https://github.com/xscriptt13/bettercap-caplet-for-beef) - 1 caplets, commit f900d8a5ea0d
