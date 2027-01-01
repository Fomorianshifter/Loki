# Creator, liability and use disclaimer

**Creator:** Nicholas Allen James Lane ("Beau", GitHub [Beaucephus710](https://github.com/Beaucephus710)).
**What this is:** Loki is a dragon game and dashboard for a Raspberry Pi with a small TFT, published as a game with optional add-on tooling. The repository ships the game, the plugins, the docs and a library of optional payloads. It does not ship API keys, captured handshakes or working installs of the third-party tools; anyone who wants those clones and configures them from their own terminal, on their own hardware, under their own accounts.

**The short version:** everything here is provided "as is", for education and lawful use. The creator is not responsible or liable for any other person's actions, installations, modifications, misuse or consequences. If you run an installer, a payload, a capture engine or a script from this repo, you do so at your own risk, and you are responsible for knowing and obeying the law where you are. Nothing in this file is legal advice.

**Authorized use only:** run it on your own hardware, on your own network, or on systems and spectrum you have written permission to test. Nothing in this repository is permission to access, intercept or transmit anywhere else, and every tool you install is your own act, done at your own risk.

The rest of this page sets out, clause by clause, why that notice is written the way it is, with the authorities behind it so a reader can check them. Every authority is listed with its year, court and one-line holding — and how Loki stays on the safe side — in [docs/CASELAW.md](CASELAW.md).

---

## 1. Third-party misuse breaks the chain

A creator is answerable for harm that is a **foreseeable result of their own conduct**. When someone else steps in later and makes their own choice to misuse a thing, the law normally treats that choice as an intervening cause and stops the chain of responsibility there.

- **Palsgraf v. Long Island R.R., 248 N.Y. 339 (1928)** — duty runs only to people within the risk the conduct created; a defendant is not liable to a remote plaintiff for an unforeseeable result. Cardozo's card: no duty, no negligence, however strange the accident.
- **Watson v. Kentucky & Ind. Bridge & R.R., 137 Ky. 619 (1910)** — a railroad that left a car blocking a street was not liable when a passer-by deliberately pushed a barrel of gasoline toward it and caused an explosion: the intentional, criminal act of a third person was an intervening cause that superseded the railroad's negligence.
- **Restatement (Second) of Torts § 448 (1965)** — the act of a third person that is intentional or criminal is a superseding cause unless the actor, at the time of their conduct, knows or should know that such conduct is likely to occur.
- **Restatement (Second) of Torts § 449 (1965)** — an unforeseeable *manner* of harm does not break the chain if the harm itself was foreseeable; § 448 and § 449 work together, so the question is always whether a particular misuse was foreseeable to the person being blamed.

**Applied here:** the creator writes a game and publishes optional scripts and payloads. The next step is somebody else's: they decide to clone a tool, plug in a radio, point a payload at a machine they may or may not own, or aim an engine at a network they may or may not be allowed to touch. Those are independent, deliberate choices made after the repository leaves the creator's hands, and they are the kind of intervening conduct § 448 describes. The creator has no part in them and no control over them.

## 2. No duty to control what other people do

Outside a few special relationships, the law does not impose a duty on one person to control the conduct of another.

- **Tarasoff v. Regents of Univ. of Cal., 17 Cal. 3d 425 (1976)** — a duty to protect a third person arises only from a special relationship (there, therapist and patient) that gives the actor the ability to control the other's conduct; without such a relationship there is no duty.

The creator has no such relationship with anyone who downloads the repo: no licence to direct their conduct, no ability to stop them, no say in what they connect the hardware to. A disclaimer is not a substitute for a duty, but the absence of a duty is the first reason the notice can say plainly that the creator is not responsible for other people's use.

## 3. People who choose to run the tools take the risk

- **Restatement (Second) of Torts § 496C (1965)** — a person who voluntarily takes part in an activity with actual knowledge of the risk and an appreciation of its magnitude assumes the risk; the defendant is not liable for harm that results.

Everyone who clones the repo sees the same README: the tools are optional, they touch networks and hardware, and the law where they live applies. Someone who then installs an engine stack, arms the BadUSB switch and plugs the Pi into a stranger's laptop has knowingly accepted that risk. The repo makes the risk obvious on purpose; that is what an assumption-of-risk notice is for.

## 4. Dual-use tools: the Sony line and its edge

Tools that can be used legitimately and illegitimately are ordinary products. Courts do not treat the mere ability to misuse them as infringement or negligence.

- **Sony Corp. of Am. v. Universal City Studios, Inc., 464 U.S. 417 (1984)** — the VCR was lawful because it was "capable of substantial noninfringing uses"; a staple article of commerce does not become unlawful because some buyers use it to copy.
- **MGM Studios Inc. v. Grokster, Ltd., 545 U.S. 913 (2005)** — the limit on Sony: liability attaches when a distributor promotes a tool *for* infringement (inducement), even if the tool is also capable of lawful use. Marketing and instruction matter, not just code.

**Applied here:** Loki is described as a dragon game and a security-learning dashboard; the README walks through installation and lawful lab use. It is not advertised as a service for breaking into somebody else's network, and it targets no third-party system. That posture is deliberate: it keeps the project on the Sony side of the line Grokster drew by putting the emphasis on legitimate use instead of encouraging misuse.

## 5. Code is speech, but not consequence-free speech

Source code gets First Amendment protection, and the cases that say so also show the limits.

- **Universal City Studios, Inc. v. Corley, 273 F.3d 429 (2d Cir. 2001)** — computer code is expression protected by the First Amendment, but the DMCA's anti-circumvention rules survived intermediate scrutiny; publishing a tool can still carry legal consequences.
- **Bernstein v. U.S. Dep't of Justice, 176 F.3d 1132 (9th Cir. 1999)** — encryption source code is expressive speech; the export rules at issue had to be judged as speech regulation.
- **United States v. Elcom Ltd., 203 F. Supp. 2d 1111 (N.D. Cal. 2002)** — the criminal provisions of the DMCA were upheld against a challenge that they burdened speech by restricting a program's distribution.

So the repo may be published as speech, but running what it points to is conduct. The disclaimer separates the two: reading and sharing the code is one thing; using a payload on a real machine is another.

## 6. "As is", and what a warranty disclaimer really does

Loki ships under the **MIT License** (see LICENSE): permission to use, copy, modify and distribute, on the condition that the copyright and permission notice travel with it, and with this warranty text:

> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

Where the Uniform Commercial Code applies to goods (for example adopted state law in the United States), **U.C.C. § 2-316** lets a seller exclude implied warranties of merchantability and fitness by a conspicuous written disclaimer, and the usual "as is" formula is the stock example. Combined with the no-duty and assumption-of-risk points above, that is the legal shape of "if it breaks, or if you break something with it, that is on you".

## 7. What the user side looks like: rules the notice pushes onto the user

The disclaimer puts the legal homework on the person doing the installing. The main rules that catch people out:

- **Computer access — 18 U.S.C. § 1030 (CFAA).** *Van Buren v. United States, 593 U.S. 374 (2021)* reads "exceeds authorized access" narrowly: using access one lawfully has, for an improper purpose, is not itself a CFAA violation, but accessing areas or machines one is not permitted to reach still is. *United States v. Nosal, 676 F.3d 854 (9th Cir. 2012) (en banc)* refused to turn the CFAA into a general breach-of-contract or anti-disclosure statute. Neither case licenses entering a network or device you do not own or have permission to test. *hiQ Labs, Inc. v. LinkedIn Corp., 31 F.4th 1180 (9th Cir. 2022)* held that scraping public web pages is likely not access "without authorization" (hiQ still lost on a breach-of-contract claim), and *Sandvig v. Barr, 451 F. Supp. 3d 73 (D.D.C. 2020)* held the CFAA does not criminalise mere terms-of-service violations — neither is a licence to enter a system you are not allowed to reach.
- **Interception and stored messages — 18 U.S.C. § 2511 (ECPA wiretap) and 18 U.S.C. § 2701 (stored communications).** *Bartnicki v. Vopper, 532 U.S. 514 (2001)* protects publishing information of public concern that was lawfully obtained from someone who intercepted it, but it does not protect the person who does the intercepting; capturing traffic on a network you are not a party to can violate § 2511 even if later publication is protected. *Joffe v. Google, Inc., 746 F.3d 920 (9th Cir. 2013)* held that payload data on unencrypted Wi-Fi is not "readily accessible to the general public", so passive sniffing can be interception too (see § 12).
- **Radio — 47 U.S.C. § 301 and § 333; FCC rules at 47 C.F.R. Part 15.** A radio licence is required to transmit on most bands, and wilful interference with licensed communications is prohibited. *Receiving* is mostly passive; jamming, spoofing or injecting frames on frequencies you are not authorised to use is a separate regulatory problem in almost every country. 47 U.S.C. § 302a(b) bans jamming devices outright, 47 U.S.C. § 605 bars unauthorised interception and publication of radio communications, and the FCC's Jammer Enforcement advisory restates that RF jammers are generally illegal (see § 12).
- **Outside the United States.** The same pattern appears everywhere: see for example the **UK Computer Misuse Act 1990, sections 1-3** (unauthorised access, access with intent to commit further offences, unauthorised acts impairing operation). Local rules on privacy, interception and radio apply in addition to the law of the country where the hardware is plugged in.

Authorised testing (your own lab, a written engagement, a capture-the-flag range) is the safe way to learn this stack. Permission, in writing, is the difference between a demo and a case file.

## 8. Limits of this notice: what it cannot do

- **No notice guarantees immunity.** A court decides liability on the facts; a disclaimer is strong evidence of assumed risk and allocated responsibility, not a force field. Fraud, willful misconduct and gross negligence are not waived by an "as is" line in most jurisdictions, and consumer-protection law can override disclaimers in some places.
- **The licence's own limits still apply.** The MIT warranty disclaimer covers the software as supplied. It does not turn unauthorised access, interception or unsafe radio use into lawful activity.
- **Third-party tools are not this project's.** bettercap, kismet, wifite2, airgeddon, airodump-ng, metasploit, mimikatz, marauder and the other engines are separate projects under their own licences and rules; this repo only knows how to look for them and launch them when the user installs them.
- **This is not legal advice.** It is a plain-English map of the authorities the notice rests on, written so the reader can look them up. If a real dispute is on the horizon, talk to a lawyer in the relevant jurisdiction before relying on any of it.

## 9. Authorized use only: the four questions before you arm anything

Everything in this repository is published on one condition of use: **run it only against hardware, networks and spectrum you own or have written permission to test.** A written scope — your own lab, a CTF range, a signed engagement with named targets and a date window — is what keeps a capture a demo instead of a case file. Ask four questions before any tool or payload is armed:

1. **Is it mine, or do I have it in writing?** The Pi, the network, the devices on it, the radio frequencies, the accounts. If the answer is "probably", stop.
2. **What does the tool actually send?** Passive listening (monitor mode, a probe, a log scrape) is one thing; deauth frames, association attempts, ARP spoofing, keystroke injection and radio transmission are another. Loki's own plugins listen; the active engines (wifite2, airgeddon, metasploit, marauder, the BadUSB payloads) are opt-in and named so you can see where the line is.
3. **What am I collecting, and whose is it?** Handshakes and hashes from your own capture are yours to crack. Traffic on a network you are not a party to, or whose users have not agreed, can be protected by 18 U.S.C. § 2511 whatever you do with it next (see § 12).
4. **Where does the loot go?** Potfiles, cracked passwords and honeypot credentials stay on your own machine. Publishing what somebody else intercepted is its own legal question (Bartnicki v. Vopper, 532 U.S. 514 (2001), protects the publisher, not the interceptor).

If any answer is shaky: capture less, do not transmit, and keep it on your own hardware.

## 10. The tools are not in this repo — installing them is your act

The repository ships the game, the plugins, the docs, the payload scripts and installers that *know where to look* for optional tools. It does **not** ship the tools themselves:

- no capture engine binaries (bettercap, kismet, wifite2, airgeddon, airodump-ng, metasploit, mimikatz, marauder, hcxtools, hashcat, gps) and no account for the optional cloud helpers (wpa-sec, onlinehashcrack, wigle, webgpsmap) — those work only with your own keys and your own uploads;
- no API keys, no captured handshakes, no potfiles, no saved brain or pet state: `.gitignore` excludes them and `tools/repo_audit.py` fails a release that would carry one;
- no Flipper Zero firmware and no third-party firmware or payload collections.

Installation is a deliberate act you take on your own machine: `./loki-setup`, `tools/install_capture_engines.sh`, `tools/provision_engines.sh`, a `pip install` of the engine you chose, or the vendor's own installer (step-by-step: [SETUP.md](SETUP.md)). Each of those tools is a separate project under its own licence and its own terms; some are dual-use and some are restricted where you live. **From the moment you install one — and for everything it then does — you assume the liability.** The creator was not part of that install, is not a party to it, and gives no warranty for it (see § 6 and § 8). The MIT licence on this repository grants copyright permissions on Loki's own files only; it grants nothing for someone else's binary, no radio licence, and no permission to touch a network.

## 11. Passive-first, and the honeypot is yours

Loki's default posture is **listen, record, crack offline**:

- The capture stack runs on the Pi's own radio (monitor mode on the capture interface), writes the handshake or PMKID into `handshakes/`, and cracks the hash later with hashcat/hcxtools. It does not log in to anything and does not carry the conversation away.
- Active engines are optional and visible: they run only when you installed them and enabled the plugin, and the tools page shows the state of every engine and plugin.
- **The Krawl honeypot is a server you run** (`plugins/krawl_honeypot.py` only polls its metrics; operator guide: [KRAWL.md](KRAWL.md)). It answers requests sent to *it* — fake links, canary tokens, decoy logins and credentials — and its logs (visitor IP, request path, the bait credential someone typed in) are your own records of visitors who came to your host. A trespasser who accesses a protected computer without authorization has no reasonable expectation of privacy in communications sent to it (18 U.S.C. § 2510(21)), and the Wiretap Act's computer-trespasser exception (18 U.S.C. § 2511(2)(i)) lets law enforcement intercept a trespasser's traffic when the owner of the protected computer authorizes it. For a private operator the safe lane is the same: put a notice on the host, record only what the visitor sends to the honeypot, do not tap real users' traffic, and collect evidence instead of striking back — a honeypot is a sensor, not a licence to attack.
- Honeypot logs are still personal data. Keep them on your own machine, keep them only as long as you need them, and remember that visitor-IP and access logs can fall under privacy rules and breach-notification laws if they leak.
- Passive capture is not a free pass either: *Joffe v. Google, Inc., 746 F.3d 920 (9th Cir. 2013)* held that payload data from unencrypted Wi-Fi is not "readily accessible to the general public", so grabbing other users' traffic on a network you happen to be near can be an interception under § 2511 even though your radio was only listening.

## 12. Radio, RF and interception rules (United States)

Three legal layers apply the moment Loki touches a radio, and only one of them is about Wi-Fi:

- **Transmitting needs a licence or a rule part.** 47 U.S.C. § 301 makes it unlawful to operate a radio transmitter without a licence or an exemption. The exemption most hobby devices rely on is **47 C.F.R. Part 15** (§ 15.1: unlicensed, low-power intentional radiators on the frequencies and at the power limits Part 15 sets). A Pi's Wi-Fi chip or a Flipper Zero running stock firmware sits inside that box; modified firmware, external amplifiers or a frequency outside the Part 15 allocation do not.
- **Jamming is illegal, almost always.** 47 U.S.C. § 333 bans willful or malicious interference with licensed or authorised radio communications, and 47 U.S.C. § 302a(b) makes it unlawful to operate, manufacture, sell, offer, import or ship a jammer; the FCC's *Jammer Enforcement* advisory (updated September 2026) restates that operating a jammer — Wi-Fi, GPS, cell, drone — is generally illegal, with narrow federal exceptions. Deauth frames on a channel you are authorised to test are Wi-Fi management frames, not a jammer; a device that drowns the whole band is a jammer.
- **Interception applies to radio too.** 18 U.S.C. § 2511 forbids intercepting wire, oral or electronic communications without consent: one-party consent under § 2511(2)(d) covers people who are a party to the communication, not a bystander sniffing a network, and the § 2511(2)(g) exemption is only for communications "readily accessible to the general public" (see Joffe above). 47 U.S.C. § 605 separately bars unauthorised interception and publication of radio communications. That is why Loki works on captured handshakes and hashes instead of other people's plaintext.
- **Outside the United States.** The same three layers exist almost everywhere: the UK Wireless Telegraphy Act 2006 (unauthorised transmission and interference) and Computer Misuse Act 1990; the EU Radio Equipment Directive; local wiretap and privacy statutes. Check the rules where the hardware is plugged in.

## 13. Flipper Zero, BadUSB payloads and DMCA § 1201

- **Flipper Zero is a separate product** made by Flipper Devices Inc. (its firmware is its own project under its own licence; setup guide: [FLIPPER.md](FLIPPER.md)). Loki is not affiliated with, sponsored or endorsed by Flipper. Sub-GHz transmission from the Flipper follows the same 47 U.S.C. § 301 / 47 C.F.R. Part 15 rules as any other ISM-band radio: the stock firmware stays inside the unlicensed low-power bands for the selected region; a modified radio or a licensed band is your risk. Reading NFC, RFID, iButton, IR and Sub-GHz signals is passive; replaying a captured signal to a reader you do not control is not.
- **BadUSB payloads are keystrokes.** The DuckyScript payloads in `payloads/badusb/` exploit nothing — they type keys into the machine the Flipper is plugged into (Run box, terminal, PowerShell, Finder). Plug it only into hardware you own or have written permission to type on; a `REM RISK: high` payload (reverse shell, persistence, credential dump) is a high-risk action on that machine.
- **DMCA § 1201 (17 U.S.C. § 1201).** Section 1201(a)(1)(A) bars circumventing a technological measure that controls access to a copyrighted work, and § 1201(a)(2) and (b) bar trafficking in tools built or marketed for that. *Universal City Studios v. Corley*, 273 F.3d 429 (2d Cir. 2001) upheld it against a First Amendment challenge; *Chamberlain Group v. Skylink Technologies*, 381 F.3d 1178 (Fed. Cir. 2004) required a reasonable connection to copyright protection; *MDY Industries v. Blizzard Entertainment*, 629 F.3d 928 (9th Cir. 2010) kept contract breaches and copyright infringement apart (a bot in breach of the game's terms was not itself infringement) yet upheld § 1201 liability for trafficking the bot and declined to follow Chamberlain's nexus requirement. The statute carries a narrow reverse-engineering exception (§ 1201(f)) and triennial rulemaking exemptions under § 1201(a)(1)(C) (the "jailbreak" exemptions). Copying an access card you own for your own use is normally a cloning question; breaking DRM on media you do not own, or selling a tool built to do it, is squarely § 1201.
- **Payload scripts are educational.** Their `REM RISK` headers say what they do; no payload in the repo knows whether the machine it is plugged into is yours.

---

Every authority in this page is listed with its year, court and one-line holding, plus the safe-side mapping table, in [docs/CASELAW.md](CASELAW.md).

## 14. The notice in one paragraph

Loki and everything in this repository are provided "as is", without warranty of any kind. The creator, Nicholas Allen James Lane ("Beau"), is not responsible or liable for any third party's actions, installations, modifications, misuse or consequences. Third parties choose for themselves whether to install the optional tools and whether to use any payload or engine lawfully; that choice, and the responsibility for it, is theirs alone.

Case-law quick reference (authority, year, court, holding, and how Loki stays on the safe side): [docs/CASELAW.md](CASELAW.md).
