#!/usr/bin/env python3
"""Small standalone BlueZ ASHA MediaTransport1 lifecycle reproducer.

This has no dependency on the rest of the repository. It talks directly to
org.bluez on the system bus and uses MediaTransport1 Acquire and Release.

Warning. More than two immediate Acquire and Release cycles caused reset beeps
and disconnected both test devices during development. Use one or two cycles
only and keep the devices on charge. Stop immediately if a device resets.
"""

import argparse
import os
import sys
import time

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

ASHA_UUID_PREFIX = "0000FDF0"


def get_objects(bus):
    res = bus.call_sync(
        "org.bluez",
        "/",
        "org.freedesktop.DBus.ObjectManager",
        "GetManagedObjects",
        None,
        GLib.VariantType.new("(a{oa{sa{sv}}})"),
        Gio.DBusCallFlags.NONE,
        5000,
        None,
    )
    return res.unpack()[0]


def find_transports(bus):
    out = []
    for path, ifaces in get_objects(bus).items():
        tr = ifaces.get("org.bluez.MediaTransport1")
        if tr and str(tr.get("UUID", "")).upper().startswith(ASHA_UUID_PREFIX):
            out.append((path, tr))
    return sorted(out)


def state(bus, path):
    try:
        res = bus.call_sync(
            "org.bluez",
            path,
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", ("org.bluez.MediaTransport1", "State")),
            GLib.VariantType.new("(v)"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        return str(res.unpack()[0])
    except Exception as exc:
        return "ERR %s" % exc


def acquire(bus, path, timeout_ms):
    variant, fdlist = bus.call_with_unix_fd_list_sync(
        "org.bluez",
        path,
        "org.bluez.MediaTransport1",
        "Acquire",
        None,
        GLib.VariantType.new("(hqq)"),
        Gio.DBusCallFlags.NONE,
        timeout_ms,
        None,
        None,
    )
    fd_idx, imtu, omtu = variant.unpack()
    return fdlist.get(fd_idx), imtu, omtu


def release(bus, path, timeout_ms):
    bus.call_sync(
        "org.bluez",
        path,
        "org.bluez.MediaTransport1",
        "Release",
        None,
        None,
        Gio.DBusCallFlags.NONE,
        timeout_ms,
        None,
    )


def main():
    parser = argparse.ArgumentParser(
        description="Direct BlueZ ASHA MediaTransport1 Acquire and Release test"
    )
    parser.add_argument(
        "--address",
        help="Bluetooth address or address substring, for example 02:00:00:00:00:03",
    )
    parser.add_argument("--path", help="Exact BlueZ ASHA transport path")
    parser.add_argument(
        "--cycles",
        type=int,
        default=2,
        help="Number of immediate cycles, only 1 or 2 allowed, default 2",
    )
    parser.add_argument("--timeout-ms", type=int, default=3000)
    parser.add_argument("--release-timeout-ms", type=int, default=2500)
    args = parser.parse_args()

    if args.cycles not in (1, 2):
        parser.error("--cycles must be 1 or 2. Rapid loops can reset devices.")

    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    transports = find_transports(bus)
    if not transports:
        print("No ASHA transports found")
        return 2

    if not args.path and not args.address:
        print("ASHA transports")
        for path, tr in transports:
            print("  %s state=%s" % (path, tr.get("State", "?")))
        print("Use --address or --path to select one transport")
        return 0

    if args.path:
        path = args.path
        if path not in [p for p, _ in transports]:
            print("Transport path not found")
            return 2
    else:
        needle = args.address.replace(":", "_").upper()
        matches = [p for p, _ in transports if needle in p.upper()]
        if not matches:
            print("No transport matches address substring")
            return 2
        if len(matches) > 1:
            print("Address substring matched more than one transport")
            return 2
        path = matches[0]

    print("WARNING. More than two immediate Acquire and Release cycles caused")
    print("reset beeps and disconnected both devices in testing. Use one or two")
    print("cycles only. Keep the devices on charge and stop if one resets.")
    print("transport=%s initial_state=%s cycles=%d" % (path, state(bus, path), args.cycles))

    result = 0
    for index in range(1, args.cycles + 1):
        start = time.monotonic()
        try:
            fd, imtu, omtu = acquire(bus, path, args.timeout_ms)
            print(
                "cycle %d acquire ok %.1fms fd=%d imtu=%d omtu=%d state=%s"
                % (
                    index,
                    (time.monotonic() - start) * 1000.0,
                    fd,
                    imtu,
                    omtu,
                    state(bus, path),
                )
            )
        except Exception as exc:
            print(
                "cycle %d acquire ERROR %.1fms %s %s state=%s"
                % (
                    index,
                    (time.monotonic() - start) * 1000.0,
                    type(exc).__name__,
                    exc,
                    state(bus, path),
                )
            )
            result = 1
            break

        os.close(fd)
        start = time.monotonic()
        try:
            release(bus, path, args.release_timeout_ms)
            print(
                "cycle %d release ok %.1fms state=%s"
                % (
                    index,
                    (time.monotonic() - start) * 1000.0,
                    state(bus, path),
                )
            )
        except Exception as exc:
            print(
                "cycle %d release ERROR %.1fms %s %s state=%s"
                % (
                    index,
                    (time.monotonic() - start) * 1000.0,
                    type(exc).__name__,
                    exc,
                    state(bus, path),
                )
            )
            result = 1
            break

        if index < args.cycles:
            time.sleep(0)

    print("final_state=%s" % state(bus, path))
    return result


if __name__ == "__main__":
    sys.exit(main())
