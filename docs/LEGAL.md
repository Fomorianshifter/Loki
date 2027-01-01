# Creator, liability and use disclaimer

**Creator:** Nicholas Allen James Lane ("Beau", GitHub [Beaucephus710](https://github.com/Beaucephus710)).
**What this is:** Loki is a dragon game and dashboard for a Raspberry Pi with a small TFT, published as a game with optional add-on tooling. The repository ships the game, the plugins, the docs and a library of optional payloads. It does not ship API keys, captured handshakes or working installs of the third-party tools; anyone who wants those clones and configures them from their own terminal, on their own hardware, under their own accounts.

**The short version:** everything here is provided "as is", for education and lawful use. The creator is not responsible or liable for any other person's actions, installations, modifications, misuse or consequences. If you run an installer, a payload, a capture engine or a script from this repo, you do so at your own risk, and you are responsible for knowing and obeying the law where you are. Nothing in this file is legal advice.

The rest of this page sets out, clause by clause, why that notice is written the way it is, with the authorities behind it so a reader can check them.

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

- **Computer access — 18 U.S.C. § 1030 (CFAA).** *Van Buren v. United States, 593 U.S. 374 (2021)* reads "exceeds authorized access" narrowly: using access one lawfully has, for an improper purpose, is not itself a CFAA violation, but accessing areas or machines one is not permitted to reach still is. *United States v. Nosal, 676 F.3d 854 (9th Cir. 2012) (en banc)* refused to turn the CFAA into a general breach-of-contract or anti-disclosure statute. Neither case licenses entering a network or device you do not own or have permission to test.
- **Interception and stored messages — 18 U.S.C. § 2511 (ECPA wiretap) and § 2701 (stored communications).** *Bartnicki v. Vopper, 532 U.S. 514 (2001)* protects publishing information of public concern that was lawfully obtained from someone who intercepted it, but it does not protect the person who does the intercepting; capturing traffic on a network you are not a party to can violate § 2511 even if later publication is protected.
- **Radio — 47 U.S.C. § 301 and § 333; FCC rules at 47 C.F.R. Part 15.** A radio licence is required to transmit on most bands, and wilful interference with licensed communications is prohibited. *Receiving* is mostly passive; jamming, spoofing or injecting frames on frequencies you are not authorised to use is a separate regulatory problem in almost every country.
- **Outside the United States.** The same pattern appears everywhere: see for example the **UK Computer Misuse Act 1990, sections 1-3** (unauthorised access, access with intent to commit further offences, unauthorised acts impairing operation). Local rules on privacy, interception and radio apply in addition to the law of the country where the hardware is plugged in.

Authorised testing (your own lab, a written engagement, a capture-the-flag range) is the safe way to learn this stack. Permission, in writing, is the difference between a demo and a case file.

## 8. Limits of this notice: what it cannot do

- **No notice guarantees immunity.** A court decides liability on the facts; a disclaimer is strong evidence of assumed risk and allocated responsibility, not a force field. Fraud, willful misconduct and gross negligence are not waived by an "as is" line in most jurisdictions, and consumer-protection law can override disclaimers in some places.
- **The licence's own limits still apply.** The MIT warranty disclaimer covers the software as supplied. It does not turn unauthorised access, interception or unsafe radio use into lawful activity.
- **Third-party tools are not this project's.** bettercap, kismet, wifite2, airgeddon, airodump-ng, metasploit, mimikatz, marauder and the other engines are separate projects under their own licences and rules; this repo only knows how to look for them and launch them when the user installs them.
- **This is not legal advice.** It is a plain-English map of the authorities the notice rests on, written so the reader can look them up. If a real dispute is on the horizon, talk to a lawyer in the relevant jurisdiction before relying on any of it.

## 9. The notice in one paragraph

Loki and everything in this repository are provided "as is", without warranty of any kind. The creator, Nicholas Allen James Lane ("Beau"), is not responsible or liable for any third party's actions, installations, modifications, misuse or consequences. Third parties choose for themselves whether to install the optional tools and whether to use any payload or engine lawfully; that choice, and the responsibility for it, is theirs alone.
