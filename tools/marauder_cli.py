#!/usr/bin/env python3
"""Host-side `marauder` CLI for the ESP32 Marauder capture engine.

The ESP32 Marauder firmware (https://github.com/justcallmekoko/ESP32Marauder)
is driven over its USB serial console (115200 baud, one command per line:
`scanall`, `scan -2.4`, `sniffbeacon`, ...).  plugins/capture_engines.py
launches this script as

    marauder --port /dev/ttyUSB0 --command scanall

It opens the serial port (pyserial when installed, a raw binary handle
otherwise), sends the command and streams everything the board prints to
stdout until the process is killed.  When --port is absent or does not exist
the first serial device on the machine is used (COM ports from the Windows
SERIALCOMM registry key, /dev/ttyUSB* and /dev/ttyACM* elsewhere).

    marauder --list     # print the serial ports found on this machine

Exit code 2 means no serial port could be opened, so the supervisor retries
and then falls back to its Python stand-in.
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
import time


def _windows_ports():
    """COM ports from HKLM\\HARDWARE\\DEVICEMAP\\SERIALCOMM (no pyserial needed)."""
    try:
        import winreg  # type: ignore
    except Exception:
        return []
    ports = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            index = 0
            while True:
                try:
                    _name, value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                if value:
                    ports.append(str(value))
                index += 1
    except OSError:
        return []
    return sorted(set(ports), key=_port_sort_key)


def _port_sort_key(name):
    digits = "".join(ch for ch in str(name) if ch.isdigit())
    return (int(digits) if digits else 0, str(name).lower())


# USB-serial bridges ESP32 boards enumerate as: WCH CH340/CH341/CH9102 (1a86),
# SiLabs CP210x (10c4), Espressif native USB (303a), FTDI (0403), Prolific
# (067b).  On Windows a controller's CDC-ACM COM port is not a Marauder board.
ESP32_USB_SERIAL_VIDS = frozenset({0x1A86, 0x10C4, 0x303A, 0x0403, 0x067B})


def list_serial_ports():
    """Serial ports that could be an ESP32 Marauder board, stable order.

    Windows: pyserial's list_ports filtered to the ESP32 USB-serial bridge
    VIDs when pyserial is installed, else the SERIALCOMM registry key.
    POSIX: /dev/ttyUSB* and /dev/ttyACM*.
    """
    if os.name == "nt":
        try:
            from serial.tools import list_ports  # type: ignore
        except Exception:
            list_ports = None
        if list_ports is not None:
            found = list(list_ports.comports())
            matched = sorted(
                {
                    str(port.device)
                    for port in found
                    if port.device and getattr(port, "vid", None) in ESP32_USB_SERIAL_VIDS
                },
                key=_port_sort_key,
            )
            if matched:
                return matched
            # No ESP32 bridge VID: a clone board (or another CDC device) is on
            # a COM port anyway, so fall back to every COM port rather than none.
            return sorted(
                {str(port.device) for port in found if getattr(port, "device", None)},
                key=_port_sort_key,
            )
        return _windows_ports()
    found = []
    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*"):
        found.extend(glob.glob(pattern))
    return sorted(set(found), key=_port_sort_key)


def resolve_port(requested):
    """Use the requested port when it exists, else the first serial device."""
    name = str(requested or "").strip()
    ports = list_serial_ports()
    if name:
        if name in ports or (os.name != "nt" and os.path.exists(name)):
            return name, ports
    if ports:
        return ports[0], ports
    return (name or ""), ports


def _open_port(port, baud):
    try:
        import serial  # type: ignore

        return serial.Serial(port, baudrate=int(baud), timeout=1)
    except ImportError:
        return open(port, "r+b", buffering=0)


def stream(port, baud, command):
    """Send one command line and echo the board output until killed."""
    handle = _open_port(port, baud)
    try:
        setattr(handle, "timeout", 1)
    except Exception:
        pass
    line = (str(command or "").strip() + "\r\n").encode("ascii", "ignore")
    write = getattr(handle, "write", None)
    if callable(write):
        write(line)
    try:
        handle.flush()
    except Exception:
        pass
    sys.stdout.write(f"marauder: {port} <- {command}\n")
    sys.stdout.flush()
    out = getattr(sys.stdout, "buffer", None)
    try:
        while True:
            try:
                data = handle.readline()
            except Exception:
                break
            if not data:
                time.sleep(0.05)
                continue
            if out is not None:
                out.write(data if isinstance(data, bytes) else str(data).encode("utf-8", "replace"))
                out.flush()
            else:
                sys.stdout.write(data.decode("utf-8", "replace") if isinstance(data, bytes) else data)
                sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            handle.close()
        except Exception:
            pass
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Drive an ESP32 Marauder board over USB serial")
    parser.add_argument("--port", default="", help="serial port (default: first port found)")
    parser.add_argument("--command", default="scanall", help="Marauder command to send (default: scanall)")
    parser.add_argument("--baud", type=int, default=115200, help="baud rate (default: 115200)")
    parser.add_argument("--list", action="store_true", help="print serial ports and exit")
    args = parser.parse_args(argv)

    if args.list:
        ports = list_serial_ports()
        print("\n".join(ports) if ports else "(no serial ports found)")
        return 0

    port, ports = resolve_port(args.port)
    if not port:
        sys.stderr.write("marauder: no serial port found (--port /dev/ttyUSB0, COM3, ...)\n")
        return 2
    try:
        return stream(port, args.baud, args.command)
    except OSError as exc:
        sys.stderr.write(f"marauder: cannot open {port}: {exc}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
