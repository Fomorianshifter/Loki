# Caplet index

Built with tools/caplets.py --write; every .cap under caplets/.

Total: **140 caplets** (official 30, loki 5, community 105 in 24 repos).

Load one with bettercap: `caplet <name>` (from this folder or any session where
CAPSPATH points here; Loki's bettercap engine sets CAPSPATH). Examples:
`hstshijack/hstshijack`, `http-ui`, `loki-autostart`,
`community/kaisenlinux--bettercap-caplets/<name>`.

| Caplet | Source | Lines | Summary |
| --- | --- | ---: | --- |
| `ap` | official | 20 | interface to use to create the AP |
| `community/ac3lives__Bettercap2-Caplets/smb-inject` | community/ac3lives__Bettercap2-Caplets | 11 | targeting the whole subnet by default, to make it selective: |
| `community/Achraf-Bouharkat__Bettercap-Caplet-Script-for-arp-dns-spoofing/dns+arp spoof` | community/Achraf-Bouharkat__Bettercap-Caplet-Script-for-arp-dns-spoofing | 9 |  |
| `community/Achraf-Bouharkat__Bettercap-Caplet-Script-for-arp-spoofing/arp spoof` | community/Achraf-Bouharkat__Bettercap-Caplet-Script-for-arp-spoofing | 5 |  |
| `community/amesysia__mitm-automation-bettercap/mymitm` | community/amesysia__mitm-automation-bettercap | 14 | Scan the network to discover active devices |
| `community/androidmalware__bettercap_caplets/bettercap_log_wifiRecon` | community/androidmalware__bettercap_caplets | 4 |  |
| `community/b3tt3rfun__caplets-bugs/req-header-bug` | community/b3tt3rfun__caplets-bugs | 10 | targeting the whole subnet by default, to make it selective: |
| `community/b3tt3rfun__caplets-bugs/res-header-bug` | community/b3tt3rfun__caplets-bugs | 10 | targeting the whole subnet by default, to make it selective: |
| `community/Beef4104__Bettercap-HSTS-Hijack/hstshijack/hstshijack` | community/Beef4104__Bettercap-HSTS-Hijack | 11 |  |
| `community/Beef4104__Bettercap-HSTS-Hijack/hstshijack/old version/hstshijack` | community/Beef4104__Bettercap-HSTS-Hijack | 13 | Documentation can be found at https://github.com/bettercap/caplets/blob/master/hstshijack/ |
| `community/Beef4104__Bettercap-Spoof-Caplet/spoof` | community/Beef4104__Bettercap-Spoof-Caplet | 5 |  |
| `community/emirhangungormez__bettercap_caplets_hstshijack_update/hstshijack` | community/emirhangungormez__bettercap_caplets_hstshijack_update | 11 |  |
| `community/favian-jpt__hsthijack-caplet/hstshijack/hstshijack` | community/favian-jpt__hsthijack-caplet | 11 |  |
| `community/favian-jpt__MITM-Caplet/mitm-https-downgrade` | community/favian-jpt__MITM-Caplet | 9 |  |
| `community/fugitivus__bettercap-caplets/dns-spoof` | community/fugitivus__bettercap-caplets | 18 | usage: |
| `community/fugitivus__bettercap-caplets/print-jobs` | community/fugitivus__bettercap-caplets | 27 | usage: |
| `community/fugitivus__bettercap-caplets/replace-images` | community/fugitivus__bettercap-caplets | 21 | usage: |
| `community/gnebbia__bettercap_caplets/arpspoof/arpspoof` | community/gnebbia__bettercap_caplets | 7 |  |
| `community/gnebbia__bettercap_caplets/hstshijack/hstshijack` | community/gnebbia__bettercap_caplets | 11 |  |
| `community/griffin-sh__bettercap-mitm-automation/bettercap-mitm-automation` | community/griffin-sh__bettercap-mitm-automation | 5 |  |
| `community/kaisenlinux__bettercap-caplets/ap` | community/kaisenlinux__bettercap-caplets | 20 | interface to use to create the AP |
| `community/kaisenlinux__bettercap-caplets/crypto-miner/crypto-miner` | community/kaisenlinux__bettercap-caplets | 19 | this module lets you inject a javascript crypto miner |
| `community/kaisenlinux__bettercap-caplets/download-autopwn/download-autopwn` | community/kaisenlinux__bettercap-caplets | 44 | documentation can be found at https://github.com/bettercap/blob/master/download-autopwn/RE |
| `community/kaisenlinux__bettercap-caplets/enumerate/events/module` | community/kaisenlinux__bettercap-caplets | 11 | events.stream |
| `community/kaisenlinux__bettercap-caplets/enumerate/hosts/module` | community/kaisenlinux__bettercap-caplets | 17 | enumerate.hosts |
| `community/kaisenlinux__bettercap-caplets/fb-phish/fb-phish` | community/kaisenlinux__bettercap-caplets | 5 |  |
| `community/kaisenlinux__bettercap-caplets/gitspoof/gitspoof` | community/kaisenlinux__bettercap-caplets | 7 |  |
| `community/kaisenlinux__bettercap-caplets/gps` | community/kaisenlinux__bettercap-caplets | 3 |  |
| `community/kaisenlinux__bettercap-caplets/hstshijack/hstshijack` | community/kaisenlinux__bettercap-caplets | 17 | Documentation can be found at https://github.com/bettercap/caplets/tree/master/hstshijack |
| `community/kaisenlinux__bettercap-caplets/http-req-dump/http-req-dump` | community/kaisenlinux__bettercap-caplets | 22 | targeting the whole subnet by default, to make it selective: |
| `community/kaisenlinux__bettercap-caplets/http-ui` | community/kaisenlinux__bettercap-caplets | 13 | api listening on http://127.0.0.1:8081/ and ui to http://127.0.0.1 |
| `community/kaisenlinux__bettercap-caplets/https-ui` | community/kaisenlinux__bettercap-caplets | 18 | api listening on https://0.0.0.0:8083/ and ui on https://0.0.0.0 |
| `community/kaisenlinux__bettercap-caplets/jsinject/jsinject` | community/kaisenlinux__bettercap-caplets | 7 | Set the path to your JavaScript payload |
| `community/kaisenlinux__bettercap-caplets/local-sniffer` | community/kaisenlinux__bettercap-caplets | 9 | events.stream off |
| `community/kaisenlinux__bettercap-caplets/login-manager-abuse/login-man-abuse` | community/kaisenlinux__bettercap-caplets | 7 | targeting the whole subnet by default, to make it selective: |
| `community/kaisenlinux__bettercap-caplets/mana` | community/kaisenlinux__bettercap-caplets | 1 |  |
| `community/kaisenlinux__bettercap-caplets/massdeauth` | community/kaisenlinux__bettercap-caplets | 10 |  |
| `community/kaisenlinux__bettercap-caplets/mitm6` | community/kaisenlinux__bettercap-caplets | 17 | let's spoof Microsoft and Google ^_^ |
| `community/kaisenlinux__bettercap-caplets/netmon` | community/kaisenlinux__bettercap-caplets | 4 |  |
| `community/kaisenlinux__bettercap-caplets/pita` | community/kaisenlinux__bettercap-caplets | 26 | More info about this caplet: https://twitter.com/evilsocket/status/1021367629901115392 |
| `community/kaisenlinux__bettercap-caplets/proxy-script-test/proxy-script-test` | community/kaisenlinux__bettercap-caplets | 2 |  |
| `community/kaisenlinux__bettercap-caplets/pwnagotchi-auto` | community/kaisenlinux__bettercap-caplets | 10 | enable interface monitor mode and define wifi interface to be mon0 |
| `community/kaisenlinux__bettercap-caplets/pwnagotchi-manual` | community/kaisenlinux__bettercap-caplets | 14 | enable interface monitor mode and define wifi interface to be mon0 |
| `community/kaisenlinux__bettercap-caplets/rogue-mysql-server` | community/kaisenlinux__bettercap-caplets | 17 | set the target for arp spoofing |
| `community/kaisenlinux__bettercap-caplets/rtfm/rtfm` | community/kaisenlinux__bettercap-caplets | 7 | targeting the whole subnet by default, to make it selective: |
| `community/kaisenlinux__bettercap-caplets/simple-passwords-sniffer` | community/kaisenlinux__bettercap-caplets | 5 |  |
| `community/kaisenlinux__bettercap-caplets/steal-cookies/steal-cookies` | community/kaisenlinux__bettercap-caplets | 3 |  |
| `community/kaisenlinux__bettercap-caplets/tcp-req-dump/tcp-req-dump` | community/kaisenlinux__bettercap-caplets | 15 | targeting the whole subnet by default, to make it selective: |
| `community/kaisenlinux__bettercap-caplets/web-override/web-override` | community/kaisenlinux__bettercap-caplets | 8 | targeting the whole subnet by default, to make it selective: |
| `community/m4rv4x__caplets/ap` | community/m4rv4x__caplets | 26 | interface to use to create the AP |
| `community/m4rv4x__caplets/blemon` | community/m4rv4x__caplets | 4 |  |
| `community/m4rv4x__caplets/wifimon` | community/m4rv4x__caplets | 4 |  |
| `community/MBHudson__bettercap-apex/backup/spoof` | community/MBHudson__bettercap-apex | 8 |  |
| `community/MBHudson__bettercap-apex/backup/stage1` | community/MBHudson__bettercap-apex | 29 |  |
| `community/MBHudson__bettercap-apex/backup/stage2` | community/MBHudson__bettercap-apex | 19 |  |
| `community/MBHudson__bettercap-apex/backup/swarm` | community/MBHudson__bettercap-apex | 34 |  |
| `community/MBHudson__bettercap-apex/backup/swarm2` | community/MBHudson__bettercap-apex | 15 |  |
| `community/MBHudson__bettercap-apex/beef-active` | community/MBHudson__bettercap-apex | 11 | targeting the whole subnet by default, to make it selective: |
| `community/MBHudson__bettercap-apex/hsts2/hstshijack` | community/MBHudson__bettercap-apex | 16 |  |
| `community/MBHudson__bettercap-apex/hstshijack` | community/MBHudson__bettercap-apex | 16 |  |
| `community/MBHudson__bettercap-apex/jsinject` | community/MBHudson__bettercap-apex | 8 | Set the path to your JavaScript payload |
| `community/MBHudson__bettercap-apex/mana` | community/MBHudson__bettercap-apex | 1 |  |
| `community/MBHudson__bettercap-apex/massdeauth` | community/MBHudson__bettercap-apex | 10 |  |
| `community/MBHudson__bettercap-apex/mitm6` | community/MBHudson__bettercap-apex | 17 | let's spoof Microsoft and Google ^_^ |
| `community/MBHudson__bettercap-apex/spoof` | community/MBHudson__bettercap-apex | 8 |  |
| `community/MBHudson__bettercap-apex/stage1` | community/MBHudson__bettercap-apex | 29 |  |
| `community/MBHudson__bettercap-apex/stage2` | community/MBHudson__bettercap-apex | 19 |  |
| `community/MBHudson__bettercap-apex/swarm` | community/MBHudson__bettercap-apex | 29 |  |
| `community/MBHudson__bettercap-apex/swarm2` | community/MBHudson__bettercap-apex | 15 |  |
| `community/MBHudson__bettercap-apex/web-override/web-override` | community/MBHudson__bettercap-apex | 8 | targeting the whole subnet by default, to make it selective: |
| `community/paarthkaringula2004__Ultimate-Spoof-Caplet/Basic Spoofing Caplets/BasicSpoof` | community/paarthkaringula2004__Ultimate-Spoof-Caplet | 16 | Enable network probing |
| `community/paarthkaringula2004__Ultimate-Spoof-Caplet/Basic Spoofing Caplets/hstshijack` | community/paarthkaringula2004__Ultimate-Spoof-Caplet | 11 |  |
| `community/paarthkaringula2004__Ultimate-Spoof-Caplet/Ultimate Spoofing Caplets/UltimateSpoof` | community/paarthkaringula2004__Ultimate-Spoof-Caplet | 48 | Enable network probing |
| `community/saccharide__bettercap-caplets/http-req-dump` | community/saccharide__bettercap-caplets | 22 | targeting the whole subnet by default, to make it selective: |
| `community/saccharide__bettercap-caplets/transparent-http-proxy` | community/saccharide__bettercap-caplets | 11 | discover a few hosts |
| `community/Samsar4__Caplets/hstshijack/hstshijack` | community/Samsar4__Caplets | 11 |  |
| `community/Samsar4__Caplets/spoof` | community/Samsar4__Caplets | 6 |  |
| `community/vernonthedev__drule-https-downgrader/drule` | community/vernonthedev__drule-https-downgrader | 11 |  |
| `community/warecrer__Bettercap-caplets/airodump` | community/warecrer__Bettercap-caplets | 10 | let's add some api :D |
| `community/warecrer__Bettercap-caplets/ap-config` | community/warecrer__Bettercap-caplets | 3 |  |
| `community/warecrer__Bettercap-caplets/ap` | community/warecrer__Bettercap-caplets | 10 |  |
| `community/warecrer__Bettercap-caplets/beef-active` | community/warecrer__Bettercap-caplets | 11 | targeting the whole subnet by default, to make it selective: |
| `community/warecrer__Bettercap-caplets/beef-passive` | community/warecrer__Bettercap-caplets | 7 | inject beef hook |
| `community/warecrer__Bettercap-caplets/crypto-miner` | community/warecrer__Bettercap-caplets | 19 | this module lets you inject a javascript crypto miner |
| `community/warecrer__Bettercap-caplets/download-autopwn` | community/warecrer__Bettercap-caplets | 44 | documentation can be found at https://github.com/bettercap/caplets/blob/master/download-au |
| `community/warecrer__Bettercap-caplets/fb-phish` | community/warecrer__Bettercap-caplets | 5 |  |
| `community/warecrer__Bettercap-caplets/gps` | community/warecrer__Bettercap-caplets | 3 |  |
| `community/warecrer__Bettercap-caplets/http-req-dump` | community/warecrer__Bettercap-caplets | 22 | targeting the whole subnet by default, to make it selective: |
| `community/warecrer__Bettercap-caplets/local-sniffer` | community/warecrer__Bettercap-caplets | 9 | events.stream off |
| `community/warecrer__Bettercap-caplets/login-man-abuse` | community/warecrer__Bettercap-caplets | 7 | targeting the whole subnet by default, to make it selective: |
| `community/warecrer__Bettercap-caplets/mitm6` | community/warecrer__Bettercap-caplets | 17 | let's spoof Microsoft and Google ^_^ |
| `community/warecrer__Bettercap-caplets/netmon` | community/warecrer__Bettercap-caplets | 3 |  |
| `community/warecrer__Bettercap-caplets/proxy-script-test` | community/warecrer__Bettercap-caplets | 2 |  |
| `community/warecrer__Bettercap-caplets/recon-active` | community/warecrer__Bettercap-caplets | 4 |  |
| `community/warecrer__Bettercap-caplets/recon-passive` | community/warecrer__Bettercap-caplets | 3 |  |
| `community/warecrer__Bettercap-caplets/rest-api` | community/warecrer__Bettercap-caplets | 6 | change these! |
| `community/warecrer__Bettercap-caplets/rogue-mysql-server` | community/warecrer__Bettercap-caplets | 17 | set the target for arp spoofing |
| `community/warecrer__Bettercap-caplets/rtfm` | community/warecrer__Bettercap-caplets | 7 | targeting the whole subnet by default, to make it selective: |
| `community/warecrer__Bettercap-caplets/simple-passwords-sniffer` | community/warecrer__Bettercap-caplets | 5 |  |
| `community/warecrer__Bettercap-caplets/stsoy` | community/warecrer__Bettercap-caplets | 21 | let's spoof Microsoft and Google ^_^ |
| `community/warecrer__Bettercap-caplets/tcp-req-dump` | community/warecrer__Bettercap-caplets | 15 | targeting the whole subnet by default, to make it selective: |
| `community/warecrer__Bettercap-caplets/test-prompt-stats` | community/warecrer__Bettercap-caplets | 1 |  |
| `community/warecrer__Bettercap-caplets/web-override` | community/warecrer__Bettercap-caplets | 7 | targeting the whole subnet by default, to make it selective: |
| `community/warecrer__Bettercap-caplets/wpa_handshake` | community/warecrer__Bettercap-caplets | 34 | swag prompt for wifi |
| `community/XingSc29__hstshijack/hstshijack` | community/XingSc29__hstshijack | 11 |  |
| `community/xscriptt13__bettercap-caplet-for-beef/jsinject` | community/xscriptt13__bettercap-caplet-for-beef | 7 |  |
| `crypto-miner/crypto-miner` | official | 19 | this module lets you inject a javascript crypto miner |
| `download-autopwn/download-autopwn` | official | 44 | documentation can be found at https://github.com/bettercap/blob/master/download-autopwn/RE |
| `enumerate/events/module` | official | 11 | events.stream |
| `enumerate/hosts/module` | official | 17 | enumerate.hosts |
| `fb-phish/fb-phish` | official | 5 |  |
| `gitspoof/gitspoof` | official | 7 |  |
| `gps` | official | 3 |  |
| `hstshijack/hstshijack` | official | 28 | Documentation can be found at https://github.com/bettercap/caplets/tree/master/hstshijack |
| `http-req-dump/http-req-dump` | official | 22 | targeting the whole subnet by default, to make it selective: |
| `http-ui` | official | 13 | api listening on http://127.0.0.1:8081/ and ui to http://127.0.0.1 |
| `https-ui` | official | 18 | api listening on https://0.0.0.0:8083/ and ui on https://0.0.0.0 |
| `jsinject/jsinject` | official | 7 | Set the path to your JavaScript payload |
| `local-sniffer` | official | 9 | events.stream off |
| `login-manager-abuse/login-man-abuse` | official | 7 | targeting the whole subnet by default, to make it selective: |
| `loki-autostart` | loki | 7 | Loki default bettercap session: WiFi recon + handshake capture. |
| `loki-caplets` | loki | 3 | Show every caplet bettercap can see (CAPSPATH includes the repo caplets/ folder). |
| `loki-dashboard` | loki | 2 | Loki web dashboard for bettercap: loads the shipped http-ui caplet. |
| `loki-handshake-hunt` | loki | 7 | Handshake hunt: recon, probe, ticker; the caplets/ folder has massdeauth/hstshijack etc. |
| `loki-wifi-recon` | loki | 7 | Passive WiFi recon + network probing (no attacks). |
| `mana` | official | 1 |  |
| `massdeauth` | official | 10 |  |
| `mitm6` | official | 17 | let's spoof Microsoft and Google ^_^ |
| `netmon` | official | 4 |  |
| `pita` | official | 26 | More info about this caplet: https://twitter.com/evilsocket/status/1021367629901115392 |
| `proxy-script-test/proxy-script-test` | official | 2 |  |
| `pwnagotchi-auto` | official | 10 | enable interface monitor mode and define wifi interface to be mon0 |
| `pwnagotchi-manual` | official | 14 | enable interface monitor mode and define wifi interface to be mon0 |
| `rogue-mysql-server` | official | 17 | set the target for arp spoofing |
| `rtfm/rtfm` | official | 7 | targeting the whole subnet by default, to make it selective: |
| `simple-passwords-sniffer` | official | 5 |  |
| `sshproxy` | official | 105 | sshproxy.cap — Comprehensive MITM caplet |
| `steal-cookies/steal-cookies` | official | 3 |  |
| `tcp-req-dump/tcp-req-dump` | official | 15 | targeting the whole subnet by default, to make it selective: |
| `web-override/web-override` | official | 8 | targeting the whole subnet by default, to make it selective: |
