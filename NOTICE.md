# NOTICE

Loki — created by Fomorianshifter (GitHub: https://github.com/Fomorianshifter).

This repository is a dragon game plus optional tooling, provided "as is", without warranty of any kind (MIT License, see LICENSE).

The creator is not responsible or liable for any other person's actions, installations, modifications, misuse or consequences.

It ships no API keys, no captured handshakes and no third-party tools. Anyone who clones an engine, installs it, or runs a payload does so at their own risk and is responsible for obeying the law where they are.

- **Authorized use only.** Loki is for your own hardware, your own network and systems you have written permission to test. Nothing here authorizes access to, or interception of, anyone else's computer, traffic or radio signals.
- **Optional tools are not in the repository.** The capture engines (bettercap, kismet, wifite2, airgeddon, airodump-ng, metasploit, mimikatz, marauder, gps, hcxtools, hashcat, wpa-sec, onlinehashcrack, wigle, webgpsmap), the Flipper Zero firmware and every other third-party tool are separate works under their own licences. Loki only looks for them and launches them once *you* install them; `./loki-setup` and the installers only run when you run them.
- **You assume the liability after installing.** Every install, capture, crack, payload and radio transmission you run is your own act. The creator had no part in it and is not liable for it.
- **Passive first.** The default posture is listen, capture a handshake and crack it offline. The Krawl honeypot is a server you run; it only logs visitors who connect to it.
- **Radio and interception rules still apply.** Jamming, unauthorized radio transmission and intercepting communications you are not a party to can be illegal on their own (47 U.S.C. §§ 301, 333; 18 U.S.C. § 2511). See docs/LEGAL.md section 12.
- **No warranty.** The MIT disclaimer applies; the risk is assumed by whoever runs the tools.
- **Credit and forks.** Loki is © 2026-2027 Fomorianshifter (MIT, see LICENSE). Fork it, learn from it, improve it — but keep LICENSE and this NOTICE, keep the credit "Loki by Fomorianshifter" with a link to https://github.com/Fomorianshifter/Loki, and don't pass the project or the dragon art off as your own.

Loki is an independent project, not affiliated with or endorsed by Flipper Devices Inc., Raspberry Pi Ltd, or the maintainers of any third-party tool named here.

## Licence scope — what the MIT licence covers and what it does not

This licence covers the files in this repository: Loki's own source, plugins,
documentation, payload scripts and images. It is a copyright and warranty
notice, nothing more. It is not legal advice and it is not permission to touch
a system, a network or a frequency you are not authorized to use.

- **Authorized use only.** Loki is a dragon game plus optional security
  tooling for your own hardware and for networks you own or have written
  permission to test. Reading and running the code does not authorize access
  to anyone else's computer, network or radio spectrum.
- **Third-party tools are not shipped.** The capture engines, radio tools and
  utilities Loki can look for and launch (bettercap, kismet, wifite2,
  airgeddon, airodump-ng, metasploit, mimikatz, marauder, hcxtools, hashcat
  and the rest), the Flipper Zero firmware and every other third-party
  project are separate works under their own licences. None of them is
  included here; the repository only checks for them and starts them once
  you install them yourself. Their licences, and their lawful use, are your
  responsibility.
- **No keys, no captured data.** The repository ships no API keys, no
  handshakes and no saved state. Anything you capture, crack or store after
  you install tools is created by you, on your hardware, at your own risk.
- **You assume the liability.** From the moment you clone an engine, run an
  installer, arm a BadUSB payload or point a radio at a network, you are
  responsible for what happens next.
- **Credit stays.** Loki is © 2026-2027 Fomorianshifter. If you fork, copy
  or ship a modified version, keep this LICENSE and NOTICE.md, credit
  Fomorianshifter with a link to https://github.com/Fomorianshifter/Loki, and
  do not present Loki or its dragon art as your own. The MIT licence covers
  the code; the Loki name and the art stay with the creator.
- **No warranty.** The MIT warranty disclaimer above is the whole of it.
  See [NOTICE.md](NOTICE.md), [docs/LEGAL.md](docs/LEGAL.md) and
  [docs/CASELAW.md](docs/CASELAW.md) for the full notice, the
  passive-first and honeypot notes, the radio and interception rules, and
  the case law behind them.

Read the full notice and its sources: [docs/LEGAL.md](docs/LEGAL.md)
Case-law quick reference (authority, year, court, holding): [docs/CASELAW.md](docs/CASELAW.md)
Licence: [LICENSE](LICENSE)
Setup and optional tools: [docs/SETUP.md](docs/SETUP.md)
