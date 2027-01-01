"""Mock Flipper Zero for the Loki <-> Flipper line protocol.

The Loki bridge (plugins/flipper.py) talks ASCII lines to the Loki Companion
FAP over USB CDC serial or BLE UART at 115200 8N1.  Every line is pipe
separated and starts with `LOKI|`:

    host -> Flipper   LOKI|HELLO|1|loki
    host -> Flipper   LOKI|CMD|<id>|<action>|<payload-json-or-empty>
    Flipper -> host   LOKI|HELLO|<proto>|<firmware>|<app>|<battery>
    Flipper -> host   LOKI|ACK|<id>|<ok|err>|<message>
    Flipper -> host   LOKI|STATUS|<state>|<battery>|<app>
    Flipper -> host   LOKI|EVENT|<type>|<key=value>|...

This module is a library (MockFlipperDevice / MockSerial, used by mock mode
and the tests) and a CLI:

    python tools/flipper_mock.py --help
    python tools/flipper_mock.py --demo           # scripted conversation
    python tools/flipper_mock.py --serve          # stdin host lines -> stdout FAP lines
    python tools/flipper_mock.py --serve --emit feed --emit crack|ssid=Cafe|passwd=latte

The device answers the same commands the real FAP does, queues a matching
EVENT for each command (scan/subghz/nfc/ir/rfid/feed/play) and can be driven
by hand with feed_line()/queue_event().
"""

from __future__ import annotations

import argparse
import sys
from collections import deque

PROTOCOL_VERSION = 1
DEFAULT_FIRMWARE = "Flipper Zero 1.0.0"
DEFAULT_APP = "loki_companion 1.0.0"
DEFAULT_BATTERY = 87

# Commands the mock answers with an EVENT after its ACK.
EVENT_FOR_COMMAND = {
    "scan": "LOKI|EVENT|scan|networks=3",
    "subghz": "LOKI|EVENT|subghz|freq=433920000|proto=Princeton|key=0x0012AB34",
    "nfc": "LOKI|EVENT|nfc|uid=04A1B2C3D4E5F6|kind=mifare",
    "ir": "LOKI|EVENT|ir|proto=NEC|code=0x20DF10EF",
    "rfid": "LOKI|EVENT|rfid|id=0102030405|kind=em4100",
    "feed": "LOKI|EVENT|feed",
    "play": "LOKI|EVENT|play",
}


class MockFlipperDevice:
    """In-memory Flipper FAP that speaks the Loki line protocol."""

    def __init__(
        self,
        firmware=DEFAULT_FIRMWARE,
        app=DEFAULT_APP,
        battery=DEFAULT_BATTERY,
        proto=PROTOCOL_VERSION,
        state="idle",
        auto_events=True,
    ):
        self.firmware = str(firmware)
        self.app = str(app)
        try:
            self.battery = max(0, min(100, int(battery)))
        except (TypeError, ValueError):
            self.battery = 0
        self.proto = proto
        self.state = str(state)
        self.auto_events = bool(auto_events)
        self.written = []          # host lines received, newest last
        self._out = deque()        # device lines waiting to be read by the host
        self._buf = ""
        self.closed = False

    # -- device side -----------------------------------------------------
    def queue_line(self, line):
        """Queue one FAP -> host line."""
        text = str(line).strip()
        if not text:
            return
        if not text.upper().startswith("LOKI|"):
            text = "LOKI|" + text
        self._out.append((text + "\n").encode("utf-8"))

    def queue_event(self, event_type, **fields):
        """Queue LOKI|EVENT|<type>|k=v|... for the host."""
        parts = ["LOKI", "EVENT", str(event_type)]
        for key, value in fields.items():
            if value is None or value == "":
                continue
            parts.append("%s=%s" % (key, value))
        self.queue_line("|".join(parts))

    def feed_line(self, line):
        """Queue a raw FAP -> host line (alias kept for readability)."""
        self.queue_line(line)

    def queue_command(self, action, cmd_id=1):
        """Queue a Flipper-menu CMD: LOKI|CMD|action=<action>|id=<id>."""
        self.queue_line("LOKI|CMD|action=%s|id=%s" % (action, cmd_id))

    def drain(self):
        """Return every queued device line and empty the queue."""
        lines = []
        while self._out:
            lines.append(self._out.popleft().decode("utf-8", "replace").rstrip("\n"))
        return lines

    def pending(self):
        return len(self._out)

    # -- transport interface --------------------------------------------
    def write(self, data):
        """Receive bytes/str from the host; answer complete lines."""
        if isinstance(data, (bytes, bytearray)):
            text = bytes(data).decode("utf-8", "replace")
        else:
            text = str(data)
        self._buf += text
        while "\n" in self._buf:
            line, _, rest = self._buf.partition("\n")
            self._buf = rest
            line = line.strip()
            if line:
                self.written.append(line)
                self._respond(line)

    def readline(self):
        """Next queued device line (bytes with trailing newline) or b''."""
        if self._out:
            return self._out.popleft()
        return b""

    def close(self):
        self.closed = True

    # -- protocol --------------------------------------------------------
    def _respond(self, line):
        fields = line.split("|")
        if fields and fields[0].strip().upper() == "LOKI":
            fields = fields[1:]
        if not fields:
            return
        kind = fields[0].strip().upper()
        if kind == "HELLO":
            self.queue_line(
                "LOKI|HELLO|%s|%s|%s|%s"
                % (self.proto, self.firmware, self.app, self.battery)
            )
        elif kind == "CMD":
            kv = {}
            for field in fields[1:]:
                if "=" in field:
                    key, _, value = field.partition("=")
                    kv[key.strip().lower()] = value.strip()
            if kv.get("action"):
                action = kv.get("action", "").strip().lower()
                cmd_id = kv.get("id", "")
            else:
                cmd_id = fields[1].strip() if len(fields) > 1 else ""
                action = fields[2].strip().lower() if len(fields) > 2 else ""
            self._ack(cmd_id, "ok", "%s ack" % (action or "cmd"))
            if action in ("status", "sync"):
                self._status()
            elif action == "ping":
                pass
            elif self.auto_events and action in EVENT_FOR_COMMAND:
                self.queue_line(EVENT_FOR_COMMAND[action])
        elif kind == "STATUS":
            self._status()
        elif kind == "PING":
            self._ack("0", "ok", "pong")

    def _ack(self, cmd_id, status, message):
        self.queue_line("LOKI|ACK|%s|%s|%s" % (cmd_id, status, message))

    def _status(self):
        self.queue_line(
            "LOKI|STATUS|%s|%s|%s" % (self.state, self.battery, self.app)
        )


# Short alias: a mock serial device is the same object.
MockSerial = MockFlipperDevice


def demo_transcript():
    """Run the scripted demo and return the printed lines."""
    device = MockFlipperDevice()
    out = []
    script = [
        "LOKI|HELLO|1|loki",
        "LOKI|CMD|1|scan|",
        "LOKI|CMD|2|feed|",
        "LOKI|CMD|3|status|",
    ]
    for line in script:
        out.append("host> " + line)
        device.write(line + "\n")
        for reply in device.drain():
            out.append("fap < " + reply)
    return out


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="flipper_mock.py",
        description="Mock Flipper Zero speaking the Loki line protocol (HELLO/CMD/ACK/STATUS/EVENT).",
    )
    parser.add_argument("--demo", action="store_true", help="run a scripted host/FAP conversation and exit")
    parser.add_argument("--serve", action="store_true", help="read host lines on stdin and print FAP replies")
    parser.add_argument("--emit", action="append", default=[], metavar="EVENT",
                        help="queue an EVENT before serving: TYPE or TYPE|key=value|... (repeatable)")
    parser.add_argument("--firmware", default=DEFAULT_FIRMWARE, help="HELLO firmware string")
    parser.add_argument("--app", default=DEFAULT_APP, help="HELLO app string")
    parser.add_argument("--battery", type=int, default=DEFAULT_BATTERY, help="battery percent 0-100")
    parser.add_argument("--state", default="idle", help="initial STATUS state")
    parser.add_argument("--no-auto-events", action="store_true", help="ACK commands without queueing EVENTs")
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not (args.demo or args.serve):
        parser.print_help()
        return 0
    device = MockFlipperDevice(
        firmware=args.firmware,
        app=args.app,
        battery=args.battery,
        state=args.state,
        auto_events=not args.no_auto_events,
    )
    for spec in args.emit:
        parts = [part.strip() for part in str(spec).split("|") if part.strip()]
        if not parts:
            continue
        if len(parts) == 1:
            device.queue_event(parts[0])
        else:
            fields = {}
            for token in parts[1:]:
                key, sep, value = token.partition("=")
                if sep:
                    fields[key.strip()] = value.strip()
                else:
                    fields.setdefault("value", token.strip())
            device.queue_event(parts[0], **fields)
    if args.demo:
        for line in demo_transcript():
            print(line)
        return 0
    # --serve
    for reply in device.drain():
        print("fap < " + reply, flush=True)
    for raw in sys.stdin:
        line = raw.rstrip("\r\n")
        if not line:
            continue
        device.write(line + "\n")
        for reply in device.drain():
            print("fap < " + reply, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
