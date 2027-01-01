"""Flipper BadUSB export: converter, validator, generated folder/zip, CLI, docs."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import sys

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools import flipper_badusb as fb


class ConverterTests(unittest.TestCase):
    def test_cmd_becomes_gui_and_single_letters_lowercase(self):
        self.assertEqual(fb.convert_key_line("CMD R"), "GUI r")
        self.assertEqual(fb.convert_key_line("GUI R"), "GUI r")
        self.assertEqual(fb.convert_key_line("CTRL CMD Q"), "CTRL GUI q")
        self.assertEqual(fb.convert_key_line("CTRL SHIFT ESC"), "CTRL SHIFT ESC")
        self.assertEqual(fb.convert_key_line("CTRL ALT DELETE"), "CTRL ALT DELETE")
        self.assertEqual(fb.convert_key_line("LEFT"), "LEFT")
        self.assertEqual(fb.convert_key_line("F11"), "F11")
        self.assertEqual(fb.convert_key_line("ENTER"), "ENTER")
        self.assertEqual(fb.convert_key_line("CTRL d"), "CTRL d")

    def test_convert_script_keeps_strings_headers_and_commands(self):
        script = (
            "REM TITLE: Demo\n"
            "REM OS: Windows 10/11\n"
            "REM RISK: low - note\n"
            "REM REQUIRES: Run\n"
            "REM USAGE: arm + run\n"
            "DELAY 500\n"
            "GUI R\n"
            "DELAY 700\n"
            "STRING cmd /c echo GUI R\n"
            "STRINGLN notepad\n"
            "ENTER\n"
            "CAPSLOCK\n"
            "REPEAT 24\n"
            "DEFAULT_DELAY 120\n"
            "CTRL CMD Q\n"
        )
        converted = fb.convert_script(script)
        self.assertIn("REM TITLE: Demo", converted)
        self.assertIn("GUI r\n", converted)
        self.assertIn("STRING cmd /c echo GUI R", converted)  # strings untouched
        self.assertIn("STRINGLN notepad", converted)
        self.assertIn("REPEAT 24", converted)
        self.assertIn("DEFAULT_DELAY 120", converted)
        self.assertIn("CTRL GUI q\n", converted)
        self.assertEqual(fb.validate_script(converted), [])

    def test_validator_catches_bad_lines(self):
        self.assertIsNone(fb.validate_line("GUI r"))
        self.assertIsNone(fb.validate_line("STRING anything goes"))
        self.assertIsNone(fb.validate_line("REM long comment"))
        self.assertIsNotNone(fb.validate_line("NOPE x"))
        self.assertIsNotNone(fb.validate_line("DELAY soon"))
        self.assertIsNotNone(fb.validate_line("CTRL WATKEY"))
        self.assertIsNotNone(fb.validate_line("BOGUS 42"))
        errors = fb.validate_script("GUI r\nNOPE x\nDELAY 5\nMADEUP\n")
        self.assertEqual(len(errors), 2)
        self.assertEqual(errors[0]["line"], 2)

    def test_all_bundled_payloads_convert_valid(self):
        files, records, errors = fb.build_outputs()
        self.assertEqual(errors, [])
        payloads = fb.badusb_catalog.read_payloads()
        self.assertEqual(len(records), len(payloads))
        self.assertGreaterEqual(len(payloads), 392)
        txt = [name for name in files if name.endswith(".txt")]
        self.assertEqual(len(txt), len(payloads))
        for name, text in files.items():
            if name.endswith(".txt"):
                self.assertEqual(fb.validate_script(text), [], name)
                self.assertTrue(text.startswith("REM TITLE: "), name)
                self.assertEqual(text.count("\r"), 0)

    def test_repeat_payload_and_cmd_rewrite_present_in_output(self):
        files, _records, _errors = fb.build_outputs()
        capslock = files["prank-win-capslock-show.txt"]
        self.assertIn("CAPSLOCK\nREPEAT 24\n", capslock)
        joined = "\n".join(v for k, v in files.items() if k.endswith(".txt"))
        self.assertNotRegex(joined, r"(?m)^(?:GUI|CTRL|ALT|SHIFT|CMD)\s.*\bCMD\b")
        self.assertTrue(any("GUI " in text for text in files.values() if isinstance(text, str)))


class RepoOutputTests(unittest.TestCase):
    def test_committed_gallery_and_zip_match_payloads(self):
        problems = fb.check_outputs()
        self.assertEqual(problems, [])
        self.assertEqual(len(list(fb.DEFAULT_OUT_DIR.glob("*.txt"))), len(fb.badusb_catalog.read_payloads()))
        with zipfile.ZipFile(fb.DEFAULT_ZIP) as archive:
            names = archive.namelist()
        self.assertEqual(len(names), len(list(fb.DEFAULT_OUT_DIR.glob("*.txt"))) + 1)
        self.assertTrue(all(name.startswith("badusb/") for name in names))
        self.assertIn("badusb/README.md", names)
        self.assertIn("badusb/win-open-cmd.txt", names)

    def test_check_detects_drift_missing_and_extra(self):
        files, _records, _errors = fb.build_outputs()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "badusb"
            zp = Path(tmp) / "loki_badusb.zip"
            fb.write_outputs(out_dir=out, zip_path=zp)
            self.assertEqual(fb.check_outputs(out_dir=out, zip_path=zp), [])
            first = sorted(out.glob("*.txt"))[0]
            first.write_text("tampered\n", encoding="utf-8")
            self.assertTrue(any("drift" in p for p in fb.check_outputs(out_dir=out, zip_path=zp)))
            (out / "extra.txt").write_text("x\n", encoding="utf-8")
            self.assertTrue(any("extra" in p for p in fb.check_outputs(out_dir=out, zip_path=zp)))
            zp.unlink()
            self.assertTrue(any("missing" in p for p in fb.check_outputs(out_dir=out, zip_path=zp)))

    def test_zip_is_deterministic(self):
        files, _records, _errors = fb.build_outputs()
        self.assertEqual(fb.zip_bytes(files), fb.zip_bytes(files))

    def test_readme_lists_install_steps_and_count(self):
        readme = (fb.DEFAULT_OUT_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("badusb/ folder", readme)
        self.assertIn("Apps > BadUSB", readme)
        self.assertIn("tools/flipper_badusb.py --write", readme)
        self.assertIn(str(len(fb.badusb_catalog.read_payloads())) + " scripts", readme)


class CliTests(unittest.TestCase):
    def test_repo_check_ok_and_json_manifest(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = fb.main(["--check"])
        self.assertEqual(rc, 0)
        self.assertIn("OK", buf.getvalue())

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = fb.main(["--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["summary"]["count"], len(fb.badusb_catalog.read_payloads()))
        self.assertEqual(data["summary"]["invalid"], 0)
        self.assertTrue(all(p["flipper_valid"] for p in data["payloads"]))

    def test_list_and_write_to_temp(self):
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "badusb"
            zp = Path(tmp) / "out.zip"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = fb.main(["--write", "--out", str(out), "--zip", str(zp)])
            self.assertEqual(rc, 0)
            self.assertTrue(zp.is_file())
            self.assertTrue((out / "README.md").is_file())
            self.assertEqual(len(list(out.glob("*.txt"))), len(fb.badusb_catalog.read_payloads()))
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = fb.main(["--check", "--out", str(out), "--zip", str(zp)])
            self.assertEqual(rc, 0)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = fb.main(["--list", "--out", str(out), "--zip", str(zp)])
            self.assertEqual(rc, 0)
            self.assertIn("win-open-cmd.txt", buf.getvalue())

    def test_usage_error_exit_code(self):
        with self.assertRaises(SystemExit) as ctx:
            fb.main(["--not-a-flag"])
        self.assertEqual(ctx.exception.code, 2)


class DocsTests(unittest.TestCase):
    def test_docs_mention_generated_folder_zip_and_tool(self):
        for rel in ("docs/FLIPPER.md", "docs/flipper-inventory.md", "README.md", "tools/README.md"):
            text = (_REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("flipper_badusb.py", text, rel)
            self.assertIn("flipper/badusb", text, rel)
            self.assertIn("loki_badusb.zip", text, rel)
        flipper_doc = (_REPO_ROOT / "docs/FLIPPER.md").read_text(encoding="utf-8")
        self.assertIn("### 3.4 BadUSB scripts on the Flipper SD card", flipper_doc)


if __name__ == "__main__":
    unittest.main()
