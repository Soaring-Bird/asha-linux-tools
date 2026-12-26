#!/usr/bin/env python3
"""Tune LE connection parameters for an ASHA device over raw HCI.

This is a generic, sanitized helper for the experimental raw-HCI paths used by
asha/asha_stream.py. It can also reset a Realtek USB Bluetooth controller by
unbinding and rebinding its btusb interfaces.

DLE requests are verified from the LE Data Length Change event payload: the
script reports the negotiated Max TX octets/time and returns non-zero if the
requested TX octets were not reached. An event-less Set Data Length request is
reported as unverified rather than treated as success.

Run with sudo for tuning or controller reset. The defaults match the empirical
20 ms ASHA link preset used for the Nucleus 8, but every value is configurable.

Examples:
  sudo python3 tools/le_link_tune.py --address AA:BB:CC:DD:EE:FF --dry-run
  sudo python3 tools/le_link_tune.py --address AA:BB:CC:DD:EE:FF
  sudo python3 tools/le_link_tune.py --reset-controller
  sudo python3 tools/le_link_tune.py --address AA:BB:CC:DD:EE:FF \
      --phy 1m --interval-ms 20 --latency 0 --ce-ms 2.5 --dle 251 \
      --tx-time-us 17040
"""
import argparse
import glob
import os
import select
import struct
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "asha"))
import asha_stream as a  # noqa: E402


def _read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _parse_usb_id(value):
    parts = value.lower().replace(":", " ").split()
    if len(parts) != 2:
        raise ValueError("expected --usb-id VVVV:PPPP, got %r" % value)
    return parts[0], parts[1]


def _force_usb_power_on(vid, pid):
    for dev in glob.glob("/sys/bus/usb/devices/*"):
        try:
            if (_read_text(os.path.join(dev, "idVendor")) != vid or
                    _read_text(os.path.join(dev, "idProduct")) != pid):
                continue
            with open(os.path.join(dev, "power", "control"), "w") as f:
                f.write("on")
        except OSError:
            pass


def _find_btusb_interfaces(vid, pid):
    out = []
    for dev in sorted(glob.glob("/sys/bus/usb/devices/*")):
        if ":" in os.path.basename(dev):
            continue
        if (_read_text(os.path.join(dev, "idVendor")) != vid or
                _read_text(os.path.join(dev, "idProduct")) != pid):
            continue
        for iface in sorted(glob.glob(dev + ":*")):
            driver = os.path.join(iface, "driver")
            if not os.path.exists(driver):
                continue
            if "btusb" in os.path.realpath(driver):
                out.append(os.path.basename(iface))
    return out


def _hci_and_handles(preferred_hci=None):
    hci = preferred_hci or None
    if hci:
        base = os.path.basename(hci)
        if not base.startswith("hci") or not base[3:].isdigit():
            raise SystemExit("invalid --hci value: %s" % hci)
        if not os.path.exists("/sys/class/bluetooth/" + base):
            raise SystemExit("Bluetooth adapter %s not found" % base)
        hci = base
    else:
        # Find the adapter directory first. Connected-device handle links
        # (hciN:handle) can be absent after a reset, while the adapter hciN
        # directory still exists.
        for entry in sorted(glob.glob("/sys/class/bluetooth/hci*")):
            base = os.path.basename(entry)
            if ":" not in base and base[3:].isdigit():
                hci = base
                break
    handles = []
    for entry in sorted(glob.glob("/sys/class/bluetooth/hci*:*")):
        base = os.path.basename(entry)
        if ":" not in base:
            continue
        prefix, suffix = base.rsplit(":", 1)
        if not prefix.startswith("hci") or not suffix.isdigit():
            continue
        if hci is None:
            hci = prefix
        if prefix == hci:
            handles.append(int(suffix))
    return hci, sorted(handles)


def reset_controller(usb_id, preferred_hci=None):
    """Unbind and rebind the selected USB Bluetooth controller interfaces."""
    vid, pid = _parse_usb_id(usb_id)
    _force_usb_power_on(vid, pid)
    ifaces = _find_btusb_interfaces(vid, pid)
    if not ifaces:
        print("no btusb interfaces found for USB %s:%s" % (vid, pid), file=sys.stderr)
        return False
    print("resetting Bluetooth controller interfaces: %s" % " ".join(ifaces), flush=True)
    for iface in ifaces:
        try:
            with open("/sys/bus/usb/drivers/btusb/unbind", "w") as f:
                f.write(iface)
        except OSError as e:
            print("unbind %s failed: %s" % (iface, e), file=sys.stderr)
    time.sleep(2.0)
    for iface in ifaces:
        try:
            with open("/sys/bus/usb/drivers/btusb/bind", "w") as f:
                f.write(iface)
        except OSError as e:
            print("bind %s failed: %s" % (iface, e), file=sys.stderr)
    time.sleep(2.0)
    _force_usb_power_on(vid, pid)
    hci, handles = _hci_and_handles(preferred_hci)
    print("controller reset done; hci=%s handles=%s" % (hci, handles), flush=True)
    return bool(hci)


def _retry_cmd(opcode, params, subevent, handle, label, tries=5, wait=1.0):
    for attempt in range(tries):
        try:
            a.hci_cmd(opcode, params)
        except (Exception, SystemExit) as e:
            print("  %s command error: %s" % (label, e), flush=True)
            time.sleep(0.2)
            continue
        ok = a.wait_le_event(subevent, handle, wait)
        if ok:
            print("%s complete=True (attempt %d)" % (label, attempt + 1), flush=True)
            return True
        time.sleep(0.15)
    print("%s complete=False" % label, flush=True)
    return False


def _wait_dle_event(handle, timeout):
    """Wait for LE Data Length Change and return negotiated lengths, or None.

    HCI LE Data Length Change payload:
      handle, max_tx_octets, max_tx_time, max_rx_octets, max_rx_time
    """
    sock = a._hci_socket()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ready, _, _ = select.select([sock], [], [],
                                    max(0.0, end - time.monotonic()))
        if not ready:
            break
        packet = sock.recv(1024)
        if (len(packet) < 14 or packet[0] != 0x04 or packet[1] != 0x3E or
                packet[3] != 0x07):
            continue
        got_handle, tx_octets, tx_time, rx_octets, rx_time = (
            struct.unpack_from("<HHHHH", packet, 4))
        if got_handle == handle:
            return tx_octets, tx_time, rx_octets, rx_time
    return None


def _set_dle(handle, requested_octets, requested_time, tries=5, wait=1.0):
    """Request DLE and verify the negotiated TX octets from the LE event.

    The HCI command completing successfully only means the controller accepted
    the request. The peer/controller may negotiate a lower Max TX octet value,
    so success requires the LE Data Length Change payload to report at least
    the requested TX octets.
    """
    params = struct.pack("<HHH", handle, int(requested_octets),
                         int(requested_time))
    for attempt in range(tries):
        try:
            a.hci_cmd(0x2022, params)
        except (Exception, SystemExit) as e:
            print("  LE DLE h=0x%04x command error: %s" % (handle, e),
                  flush=True)
            time.sleep(0.2)
            continue
        event = _wait_dle_event(handle, wait)
        if event is not None:
            tx_octets, tx_time, rx_octets, rx_time = event
            print("LE DLE h=0x%04x requested TX %d/%d; negotiated "
                  "TX %d/%d RX %d/%d (attempt %d)" % (
                      handle, requested_octets, requested_time,
                      tx_octets, tx_time, rx_octets, rx_time, attempt + 1),
                  flush=True)
            if tx_octets < requested_octets:
                print("  warning: negotiated TX octets %d is below requested %d"
                      % (tx_octets, requested_octets), flush=True)
                return False
            return True
        time.sleep(0.15)
    print("LE DLE h=0x%04x requested TX %d/%d; no LE Data Length Change event "
          "(negotiated value unverified)" % (
              handle, requested_octets, requested_time), flush=True)
    return False


def _build_plan(args):
    interval_ms = float(args.interval_ms)
    latency = int(args.latency)
    ce_ms = float(args.ce_ms)
    timeout_ms = float(args.timeout_ms)
    dle = int(args.dle)
    tx_time_us = int(args.tx_time_us)

    interval_units = int(round(interval_ms / 1.25))
    timeout_units = int(round(timeout_ms / 10.0))
    ce_units = int(round(ce_ms / 0.625))

    if not 6 <= interval_units <= 3200:
        raise ValueError("--interval-ms must be between 7.5 and 4000")
    if not 0 <= latency <= 499:
        raise ValueError("--latency must be between 0 and 499")
    if not 10 <= timeout_units <= 3200:
        raise ValueError("--timeout-ms must be between 100 and 32000")
    if timeout_ms <= 2.0 * (1 + latency) * interval_ms:
        raise ValueError(
            "--timeout-ms must exceed 2 * (1 + latency) * interval-ms")
    if not 0 <= ce_units <= 0xFFFF:
        raise ValueError("--ce-ms is out of range")
    if not 27 <= dle <= 251:
        raise ValueError("--dle must be between 27 and 251")
    if not 1 <= tx_time_us <= 0xFFFF:
        raise ValueError("--tx-time-us is out of HCI range")

    phy_map = {"1m": (0x01, 0x01), "2m": (0x02, 0x02)}
    tx_phy, rx_phy = phy_map[args.phy]
    return {
        "interval_ms": interval_ms,
        "interval_units": interval_units,
        "latency": latency,
        "ce_ms": ce_ms,
        "ce_units": ce_units,
        "timeout_ms": timeout_ms,
        "timeout_units": timeout_units,
        "dle": dle,
        "tx_time_us": tx_time_us,
        "phy": args.phy,
        "tx_phy": tx_phy,
        "rx_phy": rx_phy,
    }


def _print_plan(address, hci, handles, plan):
    print("target address : %s" % address, flush=True)
    print("adapter        : %s" % (hci or "auto"), flush=True)
    print("handles        : %s" % (handles if handles else "auto"), flush=True)
    print("PHY            : %s (TX=0x%02x RX=0x%02x)" % (
        plan["phy"], plan["tx_phy"], plan["rx_phy"]), flush=True)
    print("connection     : %.2f ms (%d units), latency %d, CE %.2f ms (%d units)" % (
        plan["interval_ms"], plan["interval_units"], plan["latency"],
        plan["ce_ms"], plan["ce_units"]), flush=True)
    print("supervision    : %.1f ms (%d units)" % (
        plan["timeout_ms"], plan["timeout_units"]), flush=True)
    print("data length    : %d octets, TX time %d us "
          "(verify negotiated value from LE Data Length Change)" % (
              plan["dle"], plan["tx_time_us"]), flush=True)


def _parse_handles(value):
    out = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part, 0))
        except ValueError:
            raise argparse.ArgumentTypeError("invalid handle: %r" % part)
    return sorted(set(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--address", help="Bluetooth address of the ASHA device")
    ap.add_argument("--hci", help="adapter name, for example hci0 or hci2")
    ap.add_argument("--handles", type=_parse_handles, default=None,
                    help="comma separated LE handles (decimal or 0xHEX)")
    ap.add_argument("--reset-controller", action="store_true",
                    help="unbind/rebind the USB Bluetooth controller interfaces")
    ap.add_argument("--usb-id", default="0bda:b86a",
                    help="vendor:product of the USB Bluetooth controller (default 0bda:b86a)")
    ap.add_argument("--phy", choices=("1m", "2m"), default="2m",
                    help="LE PHY to request (default 2m)")
    ap.add_argument("--interval-ms", type=float, default=20.0,
                    help="connection interval in ms (default 20)")
    ap.add_argument("--latency", type=int, default=10,
                    help="peripheral latency (default 10)")
    ap.add_argument("--ce-ms", type=float, default=3.75,
                    help="connection event length in ms (default 3.75)")
    ap.add_argument("--timeout-ms", type=float, default=1000.0,
                    help="supervision timeout in ms (default 1000)")
    ap.add_argument("--dle", type=int, default=251,
                    help="maximum TX octets for data length update (default 251)")
    ap.add_argument("--tx-time-us", type=int, default=17040,
                    help="maximum TX time for data length update in us (default 17040)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the planned parameters and exit")
    args = ap.parse_args()

    if not args.reset_controller and not args.address:
        ap.error("--address is required for link tuning")
    try:
        plan = _build_plan(args)
    except ValueError as e:
        ap.error(str(e))
    address = args.address.upper() if args.address else ""

    if args.dry_run:
        hci, handles = (args.hci or "auto"), (args.handles or "auto")
        _print_plan(address or "not set", hci, handles, plan)
        return 0

    if os.geteuid() != 0:
        print("error: raw HCI tuning and controller reset require root (run with sudo)",
              file=sys.stderr)
        return 1

    if args.reset_controller:
        if not reset_controller(args.usb_id, args.hci):
            return 1
        if not args.address:
            return 0

    hci, discovered = _hci_and_handles(args.hci)
    handles = args.handles if args.handles else discovered
    if not hci or not handles:
        print("no connected LE handles found for adapter %s" % (hci or "?"),
              file=sys.stderr)
        return 1
    _print_plan(address, hci, handles, plan)

    dev_path = "/org/bluez/%s/dev_%s" % (hci, address.replace(":", "_"))
    a.set_hci_dev_from_path(dev_path)
    all_ok = True
    for handle in handles:
        phy_params = struct.pack("<HBBBH", handle, 0x00, plan["tx_phy"],
                                 plan["rx_phy"], 0x0000)
        if not _retry_cmd(0x2032, phy_params, 0x0C, handle,
                          "LE PHY %s h=0x%04x" % (plan["phy"], handle)):
            all_ok = False

        conn_params = struct.pack("<7H", handle, plan["interval_units"],
                                  plan["interval_units"], plan["latency"],
                                  plan["timeout_units"], plan["ce_units"],
                                  plan["ce_units"])
        if not _retry_cmd(0x2013, conn_params, 0x03, handle,
                          "LE conn %.2fms/lat%d/CE%.2fms h=0x%04x" % (
                              plan["interval_ms"], plan["latency"],
                              plan["ce_ms"], handle)):
            all_ok = False

        if not _set_dle(handle, plan["dle"], plan["tx_time_us"]):
            all_ok = False
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
