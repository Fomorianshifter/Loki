"""Tests for tools/marauder_cli.py, the host-side ESP32 Marauder serial CLI."""

from __future__ import annotations

import importlib.util
import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "tools" / "marauder_cli.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("loki_marauder_cli_under_test", CLI)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


marauder_cli = _load_cli()


class MarauderCliTests(unittest.TestCase):
    def test_resolve_port_keeps_an_existing_port_and_falls_back_to_the_first_serial_device(self):
        with mock.patch.object(marauder_cli, "list_serial_ports", return_value=["COM7", "COM3"]):
            self.assertEqual(marauder_cli.resolve_port("COM3"), ("COM3", ["COM7", "COM3"]))
            self.assertEqual(marauder_cli.resolve_port("/dev/ttyUSB0")[0], "COM7")
            self.assertEqual(marauder_cli.resolve_port("")[0], "COM7")
        with mock.patch.object(marauder_cli, "list_serial_ports", return_value=[]):
            self.assertEqual(marauder_cli.resolve_port(""), ("", []))

    def test_list_prints_ports_and_no_ports_marker(self):
        out = io.StringIO()
        with mock.patch.object(marauder_cli, "list_serial_ports", return_value=["COM7", "COM3"]):
            with redirect_stdout(out):
                self.assertEqual(marauder_cli.main(["--list"]), 0)
        self.assertEqual(out.getvalue().splitlines(), ["COM7", "COM3"])
        out = io.StringIO()
        with mock.patch.object(marauder_cli, "list_serial_ports", return_value=[]):
            with redirect_stdout(out):
                self.assertEqual(marauder_cli.main(["--list"]), 0)
        self.assertEqual(out.getvalue().strip(), "(no serial ports found)")

    def test_no_serial_port_exits_two_so_the_supervisor_falls_back(self):
        with mock.patch.object(marauder_cli, "list_serial_ports", return_value=[]):
            self.assertEqual(marauder_cli.main(["--port", "", "--command", "scanall"]), 2)

    @unittest.skipUnless(os.name == "nt", "Windows COM-port fallback")
    def test_list_prefers_esp32_vids_then_falls_back_to_every_com_port(self):
        class _P:
            def __init__(self, device, vid=None):
                self.device = device
                self.vid = vid

        with mock.patch("serial.tools.list_ports.comports", return_value=[_P("COM3", 0x057E), _P("COM10", 0x303A)]):
            self.assertEqual(marauder_cli.list_serial_ports(), ["COM10"])
        with mock.patch("serial.tools.list_ports.comports", return_value=[_P("COM3", 0x057E)]):
            self.assertEqual(marauder_cli.list_serial_ports(), ["COM3"])

    def test_port_sort_orders_com10_after_com3(self):
        self.assertEqual(
            sorted(["COM10", "COM3", "COM1"], key=marauder_cli._port_sort_key),
            ["COM1", "COM3", "COM10"],
        )

    def test_stream_sends_the_command_then_echoes_board_output(self):
        class _FakeHandle:
            def __init__(self):
                self.writes = []
                self.lines = [b"Scanning...\n", b"Found 3 APs\n"]
                self.closed = False

            def write(self, data):
                self.writes.append(data)
                return len(data)

            def flush(self):
                pass

            def readline(self):
                if self.lines:
                    return self.lines.pop(0)
                raise KeyboardInterrupt

            def close(self):
                self.closed = True

        handle = _FakeHandle()
        out = io.BytesIO()

        class _Out:
            buffer = out

            def write(self, text):
                pass

            def flush(self):
                pass

        with mock.patch.object(marauder_cli, "_open_port", return_value=handle), \
                mock.patch.object(marauder_cli.sys, "stdout", _Out()):
            rc = marauder_cli.stream("COM3", 115200, "scanall")
        self.assertEqual(rc, 0)
        self.assertEqual(handle.writes, [b"scanall\r\n"])
        self.assertTrue(handle.closed)
        self.assertIn(b"Found 3 APs", out.getvalue())


if __name__ == "__main__":
    unittest.main()
