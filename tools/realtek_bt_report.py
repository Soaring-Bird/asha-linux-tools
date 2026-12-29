#!/usr/bin/env python3
"""Generate a compact Realtek Bluetooth/ASHA diagnostic report.

This collects host, adapter, firmware, and optional btsnoop cadence data so a
Realtek Bluetooth or linux-bluetooth maintainer can diagnose a report without
asking for a full environment dump.

The capture summary is produced by tools/check_cadence.py and reports handles,
cadence, NOCP pairing, DLE, and credit waits. It does not print Bluetooth
addresses. Raw btsnoop files still contain addresses and must be redacted
before sharing.

Usage:
  python3 tools/realtek_bt_report.py
  python3 tools/realtek_bt_report.py --hci hci0
  python3 tools/realtek_bt_report.py --capture capture.btsnoop
"""
import argparse
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

CHECK_CADENCE = Path(__file__).resolve().with_name("check_cadence.py")


def run_command(argv, timeout=5):
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def read_attr(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def os_name():
    for line in read_attr(Path("/etc/os-release")).splitlines():
        if line.startswith("PRETTY_NAME="):
            value = line.split("=", 1)[1].strip()
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            return value
    return platform.platform()


def bluez_version():
    for argv in (["bluetoothctl", "--version"], ["bluetoothd", "-v"]):
        out = run_command(argv)
        if out:
            return out.splitlines()[0]
    return "unknown"


def select_hci(name=None):
    base = Path("/sys/class/bluetooth")
    if name:
        path = base / name
        return path if path.exists() else None
    if not base.exists():
        return None
    entries = list(base.glob("hci*"))
    if not entries:
        return None
    entries.sort(
        key=lambda path: (0, int(path.name[3:]))
        if path.name[3:].isdigit()
        else (1, path.name)
    )
    return entries[0]


def usb_info(hci):
    try:
        device = (hci / "device").resolve()
    except OSError:
        device = None
    if device is None:
        return {}
    info = {}
    driver_link = hci / "device" / "driver"
    try:
        info["driver"] = driver_link.resolve().name
    except OSError:
        pass
    current = device
    for _ in range(6):
        if "idVendor" not in info:
            value = read_attr(current / "idVendor")
            if value:
                info["idVendor"] = value.lower()
        if "idProduct" not in info:
            value = read_attr(current / "idProduct")
            if value:
                info["idProduct"] = value.lower()
        if "product" not in info:
            value = read_attr(current / "product")
            if value:
                info["product"] = value
        if "manufacturer" not in info:
            value = read_attr(current / "manufacturer")
            if value:
                info["manufacturer"] = value
        if current.parent == current:
            break
        current = current.parent
    return info


def firmware_version(hci_name):
    pattern = re.compile(
        r"\b" + re.escape(hci_name) + r":\s*RTL:\s*fw version\s+(0x[0-9a-fA-F]+)"
    )
    for argv in (["journalctl", "-k", "-b", "--no-pager"], ["dmesg"]):
        output = run_command(argv, timeout=8)
        if not output:
            continue
        matches = pattern.findall(output)
        if matches:
            return matches[-1]
    return "not found in current kernel log"


def capture_report(path):
    if not path.exists():
        return [f"Capture: {path.name}", "  ERROR: file not found"]
    if not CHECK_CADENCE.exists():
        return [f"Capture: {path.name}", "  ERROR: check_cadence.py not found"]
    try:
        result = subprocess.run(
            [sys.executable, str(CHECK_CADENCE), str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"Capture: {path.name}", f"  ERROR: {exc}"]
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        message = detail[-1] if detail else f"exit code {result.returncode}"
        return [f"Capture: {path.name}", f"  ERROR: {message}"]
    lines = [line for line in result.stdout.splitlines() if not line.startswith("File:")]
    return [f"Capture: {path.name}"] + lines


def main():
    parser = argparse.ArgumentParser(
        description="Generate a compact Realtek Bluetooth/ASHA diagnostic report."
    )
    parser.add_argument("--hci", help="adapter name, for example hci0")
    parser.add_argument(
        "--capture",
        action="append",
        help="btsnoop capture to summarize, may be repeated",
    )
    args = parser.parse_args()

    print("# Realtek Bluetooth/ASHA diagnostic report")
    print()
    print("Host:")
    print(f"  Kernel: {platform.release()}")
    print(f"  OS: {os_name()}")
    print(f"  BlueZ: {bluez_version()}")
    print()

    hci = select_hci(args.hci)
    print("Adapter:")
    if hci is None:
        if args.hci:
            print(f"  Error: /sys/class/bluetooth/{args.hci} not found")
        else:
            print("  Error: no /sys/class/bluetooth/hci* adapter found")
    else:
        info = usb_info(hci)
        vid = info.get("idVendor")
        pid = info.get("idProduct")
        print(f"  HCI: {hci.name}")
        print(f"  USB ID: {vid}:{pid}" if vid and pid else "  USB ID: unknown")
        if info.get("manufacturer"):
            print(f"  Manufacturer: {info['manufacturer']}")
        if info.get("product"):
            print(f"  Product: {info['product']}")
        print(f"  Driver: {info.get('driver', 'unknown')}")
        print(f"  Firmware: {firmware_version(hci.name)}")
    print()

    if args.capture:
        print("Captures:")
        for capture in args.capture:
            print()
            for line in capture_report(Path(capture)):
                print(line)
        print()

    print("Notes:")
    print("  Cadence metrics are from tools/check_cadence.py.")
    print("  Raw btsnoop captures contain Bluetooth addresses. Redact them before sharing.")


if __name__ == "__main__":
    main()
