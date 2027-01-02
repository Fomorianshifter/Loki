"""Tests for the legal shield: LICENSE, NOTICE.md, docs/LEGAL.md and docs/CASELAW.md.

The docs are the project's written notice: MIT licence plus warranty disclaimer,
authorized-use-only terms, tools-not-shipped and liability-after-install wording,
the passive-first and Krawl honeypot posture, the RF and interception rules, and
the U.S. authorities behind each clause. These tests keep the files present, the
required authorities and disclaimers in place, the tables well formed and every
link resolving. The link check is offline by default; run with LOKI_TEST_NETWORK=1
to fetch every external link over the network.
"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LEGAL_FILES = ("LICENSE", "NOTICE.md", "docs/LEGAL.md", "docs/CASELAW.md")
EXTERNAL_HOSTS = {
    "github.com",
    "www.courtlistener.com",
    "www.law.cornell.edu",
    "www.fcc.gov",
    "www.justice.gov",
    "opencasebook.org",
}

_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_TABLE_ROW_RE = re.compile(r"^\|(.+)\|\s*$")


def _read(rel):
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def _links(text):
    return [m.group(1).strip("<>") for m in _LINK_RE.finditer(text)]


def _relative_links(rel):
    out = []
    for target in _links(_read(rel)):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path = target.split("#", 1)[0]
        if path:
            out.append(path)
    return out


def _table_rows(text):
    """Every data row of every markdown table, as a list of stripped cells."""
    rows = []
    for line in text.splitlines():
        m = _TABLE_ROW_RE.match(line)
        if not m:
            continue
        cells = [c.strip() for c in m.group(1).split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        rows.append(cells)
    return rows


class LegalFilesTests(unittest.TestCase):
    def test_files_exist_and_end_with_newline(self):
        for rel in LEGAL_FILES:
            path = REPO_ROOT / rel
            self.assertTrue(path.is_file(), rel)
            text = _read(rel)
            self.assertGreater(len(text), 500, rel)
            self.assertTrue(text.endswith("\n"), rel + " must end with a newline")
            self.assertNotIn("\r", text, rel + " should use plain LF line endings")

    def test_license_is_pure_mit_with_creator(self):
        text = _read("LICENSE")
        for needle in (
            "MIT License",
            "Copyright (c) 2026-2027 Fomorianshifter",
            "created by Fomorianshifter (GitHub: https://github.com/Fomorianshifter)",
            "Permission is hereby granted, free of charge",
            'THE SOFTWARE IS PROVIDED "AS IS"',
            "WITHOUT WARRANTY OF ANY KIND",
        ):
            self.assertIn(needle, text)
        # keep LICENSE to the plain MIT text so GitHub's licence detector
        # reports "MIT" instead of "Other" (extra clauses live in NOTICE.md)
        for extra in ("Credit stays", "Authorized use only", "docs/LEGAL.md"):
            self.assertNotIn(extra, text)

    def test_license_scope_lives_in_notice(self):
        text = _read("NOTICE.md")
        for needle in (
            "Credit stays",
            "Authorized use only",
            "Third-party tools are not shipped",
            "No keys, no captured data",
            "You assume the liability",
            "NOTICE.md",
            "docs/LEGAL.md",
            "docs/CASELAW.md",
        ):
            self.assertIn(needle, text)

    def test_notice_keeps_original_terms_and_adds_points(self):
        text = _read("NOTICE.md")
        for needle in (
            "created by Fomorianshifter (GitHub: https://github.com/Fomorianshifter)",
            "Credit and forks",
            "provided \"as is\", without warranty of any kind (MIT License, see LICENSE)",
            "The creator is not responsible or liable for any other person's actions",
            "It ships no API keys, no captured handshakes and no third-party tools",
            "at their own risk",
            "Authorized use only",
            "You assume the liability after installing",
            "Passive first",
            "Krawl honeypot",
            "not affiliated with or endorsed by Flipper Devices Inc.",
            "docs/LEGAL.md",
            "docs/CASELAW.md",
            "LICENSE",
            "docs/SETUP.md",
        ):
            self.assertIn(needle, text)

    def test_creator_and_licence_agree_across_files(self):
        for rel in ("LICENSE", "NOTICE.md", "docs/LEGAL.md"):
            self.assertIn("Fomorianshifter", _read(rel), rel)
            self.assertNotIn("Nicholas", _read(rel), rel)
            self.assertNotIn("Beaucephus710", _read(rel), rel)
            self.assertNotIn("Beau", _read(rel), rel)
        self.assertIn("MIT License", _read("LICENSE"))
        self.assertIn("MIT License", _read("NOTICE.md"))
        self.assertIn("Fomorianshifter", _read("LICENSE"))

    def test_legal_covers_required_points(self):
        text = _read("docs/LEGAL.md")
        low = text.lower()
        for needle in (
            "authorized use only",
            "passive-first",
            "honeypot",
            "krawl honeypot",
            "not legal advice",
            "tools are not in this repo",
            "assume the liability",
            "flipper zero",
            "badusb",
            "krawl_honeypot",
        ):
            self.assertIn(needle, low, needle)
        for needle in (
            "18 U.S.C. § 1030",
            "18 U.S.C. § 2511",
            "18 U.S.C. § 2510(21)",
            "18 U.S.C. § 2511(2)(i)",
            "18 U.S.C. § 2701",
            "17 U.S.C. § 1201",
            "47 U.S.C. § 301",
            "47 U.S.C. § 302a(b)",
            "47 U.S.C. § 333",
            "47 U.S.C. § 605",
            "47 C.F.R. Part 15",
            "Jammer Enforcement",
            "Van Buren",
            "Nosal",
            "hiQ",
            "Sandvig",
            "Bartnicki",
            "Joffe",
            "Corley",
            "Chamberlain",
            "MDY Industries",
            "repo_audit.py",
            "docs/CASELAW.md",
        ):
            self.assertIn(needle, text, needle)

    def test_legal_keeps_original_sections(self):
        text = _read("docs/LEGAL.md")
        for n in range(1, 9):
            self.assertRegex(text, r"(?m)^## %d\. " % n)
        self.assertIn("## 14. The notice in one paragraph", text)
        self.assertIn("## 9. Authorized use only", text)
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS"', text)
        self.assertIn("not responsible or liable for any third party's actions", text)

    def test_caselaw_required_authorities(self):
        text = _read("docs/CASELAW.md")
        required = {
            "CFAA statute": (r"18 U\.S\.C\. § 1030",),
            "Van Buren": (
                r"Van Buren v\. United States",
                r"593 U\.S\. 374 \(2021\)",
                r"Supreme Court",
            ),
            "Nosal I": (
                r"United States v\. Nosal",
                r"676 F\.3d 854 \(9th Cir\. 2012\)",
                r"Ninth Circuit",
            ),
            "Nosal II": (r"844 F\.3d 1024 \(9th Cir\. 2016\)",),
            "hiQ": (
                r"hiQ Labs, Inc\. v\. LinkedIn Corp\.",
                r"938 F\.3d 985",
                r"31 F\.4th 1180",
                r"Ninth Circuit",
            ),
            "Sandvig": (
                r"Sandvig v\. Barr",
                r"451 F\. Supp\. 3d 73 \(D\.D\.C\. 2020\)",
                r"District of Columbia",
            ),
            "ECPA / Wiretap Act": (
                r"18 U\.S\.C\. § 2511",
                r"ECPA",
                r"Wiretap Act",
                r"§ 2701",
            ),
            "FCC RF rules": (
                r"47 U\.S\.C\. § 333",
                r"47 U\.S\.C\. § 301",
                r"47 C\.F\.R\. Part 15",
                r"[Jj]ammer",
            ),
            "DMCA 1201": (
                r"17 U\.S\.C\. § 1201",
                r"DMCA",
                r"§ 1201\(a\)\(2\)",
            ),
        }
        for name, patterns in required.items():
            for pattern in patterns:
                self.assertRegex(text, pattern, name + " missing " + pattern)

    def test_caselaw_authority_table_has_name_year_court_holding_link(self):
        text = _read("docs/CASELAW.md")
        section = text.split("## 2.", 1)[0]
        rows = _table_rows(section)
        self.assertGreaterEqual(len(rows), 17)
        self.assertEqual(rows[0][:5], ["Authority", "Year", "Court", "Holding in one line", "Source"])
        cases = 0
        for cells in rows[1:]:
            self.assertEqual(len(cells), 5, cells)
            self.assertRegex(cells[1], r"\d{4}", cells[0])
            self.assertTrue(cells[3], cells[0])
            self.assertIn("](", cells[4], cells[0])
            if " v. " in cells[0] or " v.\n" in cells[0] or cells[0].startswith("**") and " v. " in cells[0]:
                cases += 1
        self.assertGreaterEqual(cases, 9)

    def test_caselaw_safe_side_table_maps_loki_postures(self):
        text = _read("docs/CASELAW.md")
        self.assertIn("## 2. How Loki stays on the safe side", text)
        section = text.split("## 2. How Loki stays on the safe side", 1)[1].split("## 3.", 1)[0]
        rows = _table_rows(section)
        self.assertGreaterEqual(len(rows), 7)
        self.assertEqual(rows[0][:4], ["Posture", "What Loki does", "Why it stays on the safe side", "Authority"])
        for cells in rows[1:]:
            self.assertEqual(len(cells), 4, cells)
            self.assertTrue(cells[3], cells[0])
        first_col = " ".join(r[0].lower() for r in rows[1:])
        for posture in ("passive-first", "own device", "opt-in tools", "honeypot logs"):
            self.assertIn(posture, first_col)
        joined = " ".join(" ".join(r) for r in rows[1:])
        self.assertIn("Loki", joined)

    def test_relative_links_resolve(self):
        root = REPO_ROOT.resolve()
        seen = 0
        for rel in LEGAL_FILES:
            for target in _relative_links(rel):
                resolved = ((REPO_ROOT / rel).parent / target).resolve()
                self.assertTrue(
                    resolved == root or root in resolved.parents,
                    f"{rel}: {target} escapes the repository",
                )
                self.assertTrue(resolved.exists(), f"{rel}: {target} does not exist")
                seen += 1
        self.assertGreaterEqual(seen, 8)

    def test_external_links_are_https_and_known_hosts(self):
        external = []
        for rel in LEGAL_FILES:
            for target in _links(_read(rel)):
                if target.startswith(("http://", "https://")):
                    external.append((rel, target))
        self.assertGreaterEqual(len(external), 15)
        hosts = set()
        for rel, target in external:
            self.assertTrue(target.startswith("https://"), f"{rel}: {target}")
            host = target.split("://", 1)[1].split("/", 1)[0]
            self.assertIn(host, EXTERNAL_HOSTS, f"{rel}: {target}")
            hosts.add(host)
        for host in (
            "www.law.cornell.edu",
            "www.courtlistener.com",
            "www.fcc.gov",
            "www.justice.gov",
            "opencasebook.org",
        ):
            self.assertIn(host, hosts)

    def test_primary_sources_linked_for_key_cases(self):
        links = "\n".join(_links(_read("docs/CASELAW.md")))
        for needle in (
            "law.cornell.edu/uscode/text/18/1030",
            "law.cornell.edu/supremecourt/text/19-783",
            "courtlistener.com/c/F.3d/676/854/",
            "courtlistener.com/c/F.3d/844/1024/",
            "courtlistener.com/c/F.3d/938/985/",
            "courtlistener.com/c/F.4th/31/1180/",
            "opencasebook.org/casebooks/1797-tlc-casebook/resources/4.5-sandvig-v-barr/",
            "law.cornell.edu/uscode/text/18/2511",
            "law.cornell.edu/uscode/text/47/333",
            "law.cornell.edu/uscode/text/47/301",
            "law.cornell.edu/cfr/text/47/15.1",
            "law.cornell.edu/uscode/text/17/1201",
            "fcc.gov/general/jammer-enforcement",
            "justice.gov/opa/pr/department-justice-announces-new-policy-charging-cases-under-computer-fraud-and-abuse-act",
            "courtlistener.com/c/F.3d/273/429/",
            "courtlistener.com/c/F.3d/381/1178/",
            "courtlistener.com/c/F.3d/629/928/",
            "courtlistener.com/c/F.3d/746/920/",
            "law.cornell.edu/supremecourt/text/99-1687",
        ):
            self.assertIn(needle, links)

    def test_no_raw_html_entities(self):
        for rel in LEGAL_FILES:
            text = _read(rel)
            for entity in ("&amp;", "&gt;", "&lt;", "&quot;", "&#39;"):
                self.assertNotIn(entity, text, f"{rel} contains raw entity {entity}")

    def test_caselaw_states_verification_date_and_not_legal_advice(self):
        text = _read("docs/CASELAW.md")
        self.assertIn("2027-01-01", text)
        self.assertIn("not legal advice", text.lower())

    def test_readme_links_the_legal_documents(self):
        targets = set(_links(_read("README.md")))
        for needle in ("LICENSE", "NOTICE.md", "docs/LEGAL.md", "docs/CASELAW.md", "docs/KRAWL.md"):
            self.assertIn(needle, targets, "README.md does not link " + needle)

    def test_legal_links_the_operator_guides(self):
        targets = _links(_read("docs/LEGAL.md"))
        for guide in ("SETUP.md", "KRAWL.md", "FLIPPER.md"):
            self.assertIn(guide, targets, "docs/LEGAL.md does not link " + guide)

    def test_legal_docs_match_the_current_engine_roster(self):
        engines = (
            "bettercap", "kismet", "wifite2", "airgeddon", "airodump-ng", "metasploit",
            "mimikatz", "marauder", "gps", "hcxtools", "hashcat", "wpa-sec",
            "onlinehashcrack", "wigle", "webgpsmap",
        )
        legal_text = _read("docs/LEGAL.md")
        notice_text = _read("NOTICE.md")
        for name in engines:
            self.assertIn(name, legal_text, "docs/LEGAL.md does not name " + name)
            self.assertIn(name, notice_text, "NOTICE.md does not name " + name)
        for rel in LEGAL_FILES:
            self.assertNotIn("hcxdumptool", _read(rel).lower(), rel + " names the retired hcxdumptool")


def _external_links():
    """Every external URL linked from the legal files, deduplicated, in order."""
    links = []
    for rel in LEGAL_FILES:
        for target in _links(_read(rel)):
            if target.startswith(("http://", "https://")) and target not in links:
                links.append(target)
    return links


def _probe_url(url, timeout=25):
    """Return (status, detail): the HTTP status a link answers with, or None on a network error."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        import requests
    except ImportError:  # pragma: no cover - requests is in requirements.txt
        requests = None
    if requests is not None:
        try:
            resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
            return int(resp.status_code), resp.url
        except Exception as exc:  # reported through the test assertion
            return None, type(exc).__name__ + ": " + str(exc)
    import urllib.error
    import urllib.request

    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(resp.status), resp.geturl()
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 405, 429) and method == "HEAD":
                continue
            return int(exc.code), url
        except Exception as exc:
            if method == "HEAD":
                continue
            return None, type(exc).__name__ + ": " + str(exc)
    return None, "no response"


class LiveLegalLinkTests(unittest.TestCase):
    """Opt-in network check: LOKI_TEST_NETWORK=1 python -m unittest tests.test_legal_docs.

    The offline tests above only check the scheme and host; this class fetches every
    external link the four legal files use and fails if one stops answering. A host
    that blocks scripted clients (HTTP 403 or 429) still counts as reachable.
    """

    @unittest.skipUnless(
        os.environ.get("LOKI_TEST_NETWORK") == "1",
        "set LOKI_TEST_NETWORK=1 to check the external legal links over the network",
    )
    def test_every_external_legal_link_answers(self):
        links = _external_links()
        self.assertGreaterEqual(len(links), 15)
        failures = []
        blocked = []
        for url in links:
            status, detail = _probe_url(url)
            with self.subTest(url=url):
                if status is None:
                    failures.append(url + ": " + detail)
                elif status >= 400 and status not in (403, 429):
                    failures.append(url + ": HTTP " + str(status))
                elif status in (403, 429):
                    blocked.append(url + ": HTTP " + str(status))
        self.assertEqual(failures, [])
        self.assertLessEqual(len(blocked), 3, blocked)
        self.assertGreaterEqual(len(links) - len(blocked), 15)


if __name__ == "__main__":
    unittest.main()
