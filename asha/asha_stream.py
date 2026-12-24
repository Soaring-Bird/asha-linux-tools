#!/usr/bin/env python3
"""ASHA audio streaming tool for ASHA hearing aids / implants.

Streams any audio file (or a built-in test tone) over BlueZ's ASHA L2CAP
transport to an ASHA device (tested with GN/ReSound hearing aid and Cochlear
Nucleus 8; for Nucleus use --nucleus, which applies 20 ms interval /
latency 10 / CE 3.75 ms and LE Data Length 251).

Requires a Linux kernel with the L2CAP LE Flow Control Credit ident-0 fix
(accept `L2CAP_LE_CREDITS` PDUs with identifier 0x00).  Without it the
kernel drops a credit grant every 256 signalling PDUs and long streams
stall after their initial credit cushion (~20-30 s).  The fix is applied in
the local patched bluetooth.ko for 7.3.3-1-cachyos; with it, streams run
indefinitely with zero retries.

How it works:
  1. Find the hearing aid's ASHA MediaTransport1 via BlueZ D-Bus
     (org.bluez, UUID 0000FDF0-0000-1000-8000-00805f9b34fb).
  2. Optionally set MediaTransport1.Volume (0..127; maps to ASHA int8
     volume -128..0 where 0 = full scale, -128 = mute; ~0.375 dB/step).
  3. MediaTransport1.Acquire(): BlueZ opens the LE L2CAP CoC (PSM 0x0081),
     writes the ASHA Audio Control Point "Start" command, waits for the
     aid's Audio Status notification and returns the connected socket fd.
  4. ffmpeg encodes the input as raw G.722 (16 kHz mono, 64 kbit/s:
     160 bytes = 20 ms of audio).
  5. Send 161-byte packets every 20 ms (50 packets/s):
         [1-byte sequence number (mod 256)] + [160 bytes G.722]
  6. Close the fd and call Release() when done.

Requirements:
  - BlueZ >= 5.66 with ASHA support; hearing aid LE-connected and its ASHA
    service resolved.
  - Python with PyGObject (gi, Gio).
  - ffmpeg (adpcm_g722 encoder).

Usage:
  python3 asha_stream.py song.mp3
  python3 asha_stream.py --volume 52 --start 30 song.mp3
  python3 asha_stream.py --tone 3
  python3 asha_stream.py --list
  python3 asha_stream.py --dry-run song.mp3
"""
import argparse
import glob
import math
import os
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

ASHA_UUID_PREFIX = "0000FDF0"
FRAME_SEC = 0.020  # 20 ms per G.722 SDU


def get_objects(bus):
    res = bus.call_sync(
        "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects",
        None, GLib.VariantType.new("(a{oa{sa{sv}}})"),
        Gio.DBusCallFlags.NONE, 5000, None)
    return res.unpack()[0]


def find_asha_transports(bus):
    out = []
    for path, ifaces in get_objects(bus).items():
        tr = ifaces.get("org.bluez.MediaTransport1")
        if tr and str(tr.get("UUID", "")).upper().startswith(ASHA_UUID_PREFIX):
            out.append((path, tr))
    return out


def make_tone_wav(seconds, freq=1000.0, amplitude=8000, rate=16000):
    fd, path = tempfile.mkstemp(suffix=".wav", prefix="asha_tone_")
    os.close(fd)
    w = wave.open(path, "w")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    n = int(rate * seconds)
    fade = max(1, int(rate * 0.01))
    for i in range(n):
        env = min(1.0, i / fade, (n - 1 - i) / fade)
        s = int(amplitude * env * math.sin(2 * math.pi * freq * i / rate))
        w.writeframesraw(struct.pack("<h", s))
    w.close()
    return path


def encode_g722(input_path):
    """Run ffmpeg and return a Popen emitting raw G.722 on stdout (160 B/frame)."""
    cmd = ["ffmpeg", "-v", "error", "-i", input_path,
           "-ar", "16000", "-ac", "1", "-c:a", "g722", "-f", "g722", "pipe:1"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)


def set_transport_volume(bus, path, value):
    """Set BlueZ's ASHA MediaTransport1.Volume (0..127) before Acquire."""
    if not (0 <= value <= 127):
        raise SystemExit("volume must be 0..127")
    bus.call_sync(
        "org.bluez", path, "org.freedesktop.DBus.Properties", "Set",
        GLib.Variant("(ssv)", ("org.bluez.MediaTransport1", "Volume", GLib.Variant("q", value))),
        None, Gio.DBusCallFlags.NONE, 5000, None)
    asha_vol = (value * 128) // 127 - 128
    print("set ASHA transport Volume=%d (ASHA int8 volume=%d, ~%.1f dB atten)"
          % (value, asha_vol, asha_vol * 0.375), flush=True)


def acquire_asha(bus, path, timeout_ms=8000, retries=2):
    for attempt in range(retries + 1):
        try:
            variant, fdlist = bus.call_with_unix_fd_list_sync(
                "org.bluez", path, "org.bluez.MediaTransport1", "Acquire",
                None, GLib.VariantType.new("(hqq)"),
                Gio.DBusCallFlags.NONE, timeout_ms, None, None)
            fd_idx, imtu, omtu = variant.unpack()
            return fdlist.get(fd_idx), imtu, omtu
        except GLib.Error as e:
            if attempt < retries and "NotAuthorized" in str(e):
                print("Acquire NotAuthorized; retrying after 1.5s...", flush=True)
                time.sleep(1.5)
                continue
            raise


def release_asha(bus, path, timeout_ms=2000):
    try:
        bus.call_sync("org.bluez", path, "org.bluez.MediaTransport1", "Release",
                      None, None, Gio.DBusCallFlags.NONE, timeout_ms, None)
    except Exception:
        pass


_hci_sock = None
_hci_dev = 0


def set_hci_dev_from_path(path):
    """Select the HCI device index from a BlueZ path like /org/bluez/hci1/..."""
    global _hci_dev, _hci_sock
    for part in str(path).split("/"):
        if part.startswith("hci") and part[3:].isdigit():
            idx = int(part[3:])
            if idx != _hci_dev:
                _hci_dev = idx
                _hci_sock = None
            return idx
    return _hci_dev


def _hci_socket():
    global _hci_sock
    if _hci_sock is None:
        try:
            s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
            s.setsockopt(socket.SOL_HCI, socket.HCI_FILTER,
                         struct.pack("<IIIH2x", 1 << 4,
                                     (1 << 14) | (1 << 15) | (1 << 0x13),
                                     1 << (0x3E - 32), 0))
            s.bind((_hci_dev,))
            _hci_sock = s
        except Exception as e:
            raise SystemExit("cannot open raw HCI socket (%s); run with sudo" % e)
    return _hci_sock


def hci_cmd(opcode, params=b""):
    """Send a raw HCI command and wait for Command Status/Complete; retry on busy."""
    s = _hci_socket()
    deadline = time.monotonic() + 3.0
    while True:
        try:
            while s.recv(1024, socket.MSG_DONTWAIT):
                pass
        except BlockingIOError:
            pass
        except OSError:
            pass
        s.send(struct.pack("<BHB", 0x01, opcode, len(params)) + params)
        end = min(deadline, time.monotonic() + 1.0)
        got = False
        while time.monotonic() < end:
            r, _, _ = select.select([s], [], [], max(0.0, end - time.monotonic()))
            if not r:
                continue
            p = s.recv(1024)
            if len(p) < 7 or p[0] != 0x04:
                continue
            ev = p[1]
            if ev == 0x0E:  # Command Complete
                op = struct.unpack_from("<H", p, 4)[0]
                if op == opcode:
                    status = p[6]
                    if status == 0:
                        return
                    if status in (0x0B, 0x0C):  # unacceptable / command disallowed: retry
                        got = "busy"
                        break
                    raise SystemExit("HCI 0x%04x failed: status 0x%02x" % (opcode, status))
            elif ev == 0x0F:  # Command Status
                status = p[3]
                op = struct.unpack_from("<H", p, 5)[0]
                if op == opcode:
                    if status == 0:
                        return
                    if status in (0x0B, 0x0C):
                        got = "busy"
                        break
                    raise SystemExit("HCI 0x%04x failed: status 0x%02x" % (opcode, status))
        if got == "busy":
            if time.monotonic() >= deadline:
                raise SystemExit("HCI 0x%04x busy (status 0x0c); gave up" % opcode)
            time.sleep(0.1)
            continue
        if time.monotonic() >= deadline:
            raise SystemExit("HCI command 0x%04x timed out" % opcode)


def wait_le_event(subevent, handle, timeout=2.0):
    """Wait for an LE Meta subevent for handle. Returns True/False/None timeout."""
    s = _hci_socket()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r, _, _ = select.select([s], [], [], max(0.0, end - time.monotonic()))
        if not r:
            break
        p = s.recv(1024)
        if len(p) < 6 or p[0] != 0x04 or p[1] != 0x3E:
            continue
        sub = p[3]
        if sub != subevent:
            continue
        if subevent == 0x07:  # LE Data Length Change: handle at [4:6]
            h = struct.unpack_from("<H", p, 4)[0]
            if h == handle:
                return True
        else:  # Connection Update Complete (0x03) / PHY Update Complete (0x0c)
            status = p[4]
            h = struct.unpack_from("<H", p, 5)[0]
            if h == handle:
                return status == 0
    return None


def detect_le_handle():
    """Find the single active LE connection handle from sysfs (hci0:<handle>)."""
    handles = []
    for entry in glob.glob("/sys/class/bluetooth/hci*:*"):
        suffix = os.path.basename(entry).rsplit(":", 1)[-1]
        if suffix.isdigit():
            handles.append(int(suffix))
    if len(handles) == 1:
        return handles[0]
    if not handles:
        raise SystemExit("no active LE connection found in /sys/class/bluetooth")
    raise SystemExit("multiple LE connections %s; pass --le-handle" % handles)


_hci_cap = 0
_hci_pending = {}
_hci_cv = threading.Condition()


def wait_hci_slot(handle):
    """Block until our outstanding ACL writes for handle are below the cap."""
    if _hci_cap <= 0 or handle is None:
        return
    with _hci_cv:
        while _hci_pending.get(handle, 0) >= _hci_cap:
            _hci_cv.wait(0.2)


def note_hci_write(handle):
    if _hci_cap <= 0 or handle is None:
        return
    with _hci_cv:
        _hci_pending[handle] = _hci_pending.get(handle, 0) + 1


def start_hci_completion_tracker(cap):
    """Start a daemon reading HCI Number Of Completed Packets events.

    Tracks our outstanding ACL writes per LE connection handle so workers can
    keep the controller below its TX buffer limit (Realtek 0bda:b86a has 8).
    """
    global _hci_cap, _hci_pending
    _hci_cap = int(cap or 0)
    if _hci_cap <= 0:
        return None
    s = _hci_socket()
    # Discard any stale events queued during setup.
    try:
        while s.recv(2048, socket.MSG_DONTWAIT):
            pass
    except (BlockingIOError, OSError):
        pass
    stop = threading.Event()

    def run():
        while not stop.is_set():
            try:
                r, _, _ = select.select([s], [], [], 0.1)
            except (OSError, ValueError):
                break
            if not r:
                continue
            try:
                p = s.recv(2048)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                break
            if len(p) < 5 or p[0] != 0x04 or p[1] != 0x13:
                continue
            n = p[3]
            if len(p) < 4 + 4 * n:
                continue
            with _hci_cv:
                for i in range(n):
                    h = struct.unpack_from("<H", p, 4 + 2 * i)[0] & 0x0FFF
                    c = struct.unpack_from("<H", p, 4 + 2 * n + 2 * i)[0]
                    if h in _hci_pending:
                        _hci_pending[h] = max(0, _hci_pending[h] - c)
                _hci_cv.notify_all()

    threading.Thread(target=run, daemon=True).start()
    return stop


def set_le_conn_interval(ms, handle=None, latency=0, ce_ms=0.0):
    """Request an LE connection parameter update via raw HCI (requires root).

    For ASHA the device derives its audio timing from the 20 ms connection
    interval (ASHA requires 20 ms).  BlueZ's asha.c asks for 20 ms /
    latency 10 / timeout 1 s with CE length 0; on adapters that split the
    167-byte ACL packet (e.g. Realtek 135-byte LE buffers) a nonzero CE
    length (3.75 ms = 0x0006) lets both fragments go in one connection event.
    """
    if handle is None:
        handle = detect_le_handle()
    units = int(round(ms / 1.25))
    if not (6 <= units <= 3200):
        raise SystemExit("LE interval must be 7.5..4000 ms")
    ce_units = int(round(ce_ms / 0.625))
    # conn_handle, min_interval, max_interval, latency, timeout(100=1s), ce_min, ce_max
    params = struct.pack("<7H", handle, units, units, int(latency), 100, ce_units, ce_units)
    hci_cmd(0x2013, params)
    ok = wait_le_event(0x03, handle, 2.0)
    print("requested LE connection interval %.2f ms latency %d CE %.2f ms "
          "(handle 0x%04x) complete=%s" % (ms, int(latency), ce_ms, handle, ok), flush=True)


def set_le_data_length(tx_octets=251, handle=None, tx_time=17040):
    """Request LE Data Length Extension for the link via raw HCI (requires root)."""
    if handle is None:
        handle = detect_le_handle()
    params = struct.pack("<HHH", handle, int(tx_octets), int(tx_time))
    hci_cmd(0x2022, params)
    ok = wait_le_event(0x07, handle, 0.8)
    print("requested LE data length TX octets=%d time=%d (handle 0x%04x) change=%s"
          % (tx_octets, tx_time, handle, ok), flush=True)


def set_le_phy(phy, handle=None):
    """Request LE PHY update via raw HCI (requires root). phy: 0x01=1M, 0x02=2M."""
    if handle is None:
        handle = detect_le_handle()
    params = struct.pack("<HBBBH", handle, 0x00, int(phy), int(phy), 0x0000)
    hci_cmd(0x2032, params)
    ok = wait_le_event(0x0C, handle, 1.0)
    print("requested LE PHY %s (handle 0x%04x) complete=%s"
          % ("2M" if phy == 2 else "1M", handle, ok), flush=True)


def main():
    ap = argparse.ArgumentParser(
        description="Stream audio to an ASHA hearing aid over BlueZ's ASHA L2CAP transport.")
    ap.add_argument("file", nargs="?", help="audio file (any ffmpeg-supported format)")
    ap.add_argument("--tone", nargs="?", const=3.0, type=float, metavar="SECONDS",
                    help="play a 1 kHz test tone instead of a file (default 3 s)")
    ap.add_argument("--volume", type=int, default=None, metavar="LEVEL",
                    help="ASHA transport Volume 0..127 (127 = 0 dB/full scale, 0 = mute)")
    ap.add_argument("--start", type=float, default=0.0, metavar="SEC",
                    help="start playback at SEC seconds into the audio")
    ap.add_argument("--pre-roll", type=float, default=None, metavar="SEC",
                    help="send SEC seconds of G.722 silence first to absorb the "
                         "startup credit gap (Nucleus preset default 0.6)")
    ap.add_argument("--late-ms", type=float, default=None, metavar="MS",
                    help="extra time to wait for an L2CAP credit before dropping a "
                         "frame (default 0; Nucleus preset 200 ms)")
    ap.add_argument("--credit-paced", action="store_true",
                    help="send as L2CAP credits allow (keeps the device buffer full; "
                         "no host-side 20 ms timer)")
    ap.add_argument("--prefill-frames", type=int, default=0, metavar="N",
                    help="send first N pre-roll silence frames as an initial burst "
                         "(default 0: keep initial L2CAP credit cushion)")
    ap.add_argument("--catch-up", action="store_true",
                    help="keep the absolute content timeline and send late frames as "
                         "credits allow instead of re-anchoring (prevents cumulative lag "
                         "in synchronized playback)")
    ap.add_argument("--content-at", type=float, default=None, metavar="EPOCH",
                    help="absolute Unix time at which audio content should start "
                         "(for synchronized playback with another stream)")
    ap.add_argument("--hci-cap", type=int, default=0, metavar="N",
                    help="limit outstanding ACL writes per device to N by waiting for "
                         "HCI Number Of Completed Packets events (e.g. 3; requires root)")
    ap.add_argument("--list", action="store_true", help="list ASHA transports and exit")
    ap.add_argument("--dry-run", action="store_true", help="encode only, don't stream")
    ap.add_argument("--le-interval-ms", type=float, default=None, metavar="MS",
                    help="request LE connection parameter update before streaming "
                         "(ASHA timing = 20 ms; requires root)")
    ap.add_argument("--le-latency", type=int, default=None, metavar="N",
                    help="peripheral latency for --le-interval-ms (BlueZ ASHA uses 10)")
    ap.add_argument("--le-ce-ms", type=str, default=None, metavar="MS[,MS...]",
                    help="connection event length(s) for --le-interval-ms (e.g. 3.75; "
                         "comma-separated values map to repeated --le-handle order)")
    ap.add_argument("--le-tx-octets", type=int, default=None, metavar="N",
                    help="request LE Data Length Extension TX octets (e.g. 251; requires root)")
    ap.add_argument("--le-handle", type=lambda x: int(x, 0), action="append", default=None,
                    metavar="HANDLE",
                    help="HCI LE connection handle; repeat for multiple devices "
                         "(default: auto-detect when a single LE link exists)")
    ap.add_argument("--le-phy", choices=["1m", "2m"], default=None,
                    help="request LE PHY before streaming (2M needed for dual ASHA; requires root)")
    ap.add_argument("--nucleus", action="store_true",
                    help="Nucleus 8 preset: 20 ms interval/latency 10/CE 3.75 ms + DLE 251")
    ap.add_argument("--all", action="store_true",
                    help="stream the same audio to all connected ASHA transports (e.g. CI + hearing aid)")
    args = ap.parse_args()
    if args.nucleus:
        if args.le_interval_ms is None:
            args.le_interval_ms = 20.0
        if args.le_tx_octets is None:
            args.le_tx_octets = 251
        if args.pre_roll is None:
            args.pre_roll = 0.6
        if args.le_phy is None:
            args.le_phy = "2m"
    if args.late_ms is None:
        args.late_ms = 200.0 if args.nucleus else 0.0
    if args.le_latency is None:
        args.le_latency = 10 if args.nucleus else 0
    if args.le_ce_ms is None:
        args.le_ce_ms = 3.75 if args.nucleus else 0.0

    if not args.file and args.tone is None and not args.list:
        ap.error("give an audio file, or --tone, or --list")

    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

    if args.list:
        trs = find_asha_transports(bus)
        if not trs:
            print("no ASHA transport found (hearing aid not connected / ASHA service not resolved)")
            return 1
        for path, tr in trs:
            print(path, "State:", tr.get("State", "?"), "Volume:", tr.get("Volume", "?"),
                  "Delay:", tr.get("Delay", "?"), "Codec:", tr.get("Codec", "?"))
        return 0

    tmp_wav = None
    if args.tone is not None:
        tmp_wav = make_tone_wav(float(args.tone))
        input_path = tmp_wav
    else:
        input_path = args.file
        if not os.path.exists(input_path):
            print("file not found:", input_path)
            return 1

    dec = encode_g722(input_path)
    frames = bytearray()
    while True:
        chunk = dec.stdout.read(1600)
        if not chunk:
            break
        frames.extend(chunk)
    dec.wait()
    if tmp_wav:
        try:
            os.unlink(tmp_wav)
        except OSError:
            pass
    if dec.returncode != 0:
        print("ffmpeg failed:", dec.stderr.read().decode(errors="replace").strip()[:300])
        return 1

    if args.start > 0:
        skip = int(round(args.start / FRAME_SEC))
        if skip * 160 >= len(frames):
            print("--start %.2fs is beyond the end of the audio" % args.start)
            return 1
        frames = frames[skip * 160:]
        print("skipping first %.2fs (%d frames) - starting at %.2fs"
              % (args.start, skip, skip * FRAME_SEC), flush=True)

    n_frames = len(frames) // 160
    if n_frames == 0:
        print("no audio frames")
        return 1
    print("G.722 stream: %d bytes, %d frames (%.2f s)"
          % (n_frames * 160, n_frames, n_frames * FRAME_SEC), flush=True)
    if args.dry_run:
        return 0

    trs = find_asha_transports(bus)

    if not trs:
        print("no ASHA transport found (hearing aid not connected / ASHA service not resolved)")
        return 1
    targets = trs if args.all else trs[:1]
    if targets:
        set_hci_dev_from_path(targets[0][0])
    streams = []
    threads = []
    start_wall = time.monotonic()
    pre_n = 0
    try:
        for path, tr in targets:
            if args.volume is not None:
                set_transport_volume(bus, path, args.volume)
            print("ASHA transport:", path, flush=True)
            fd, imtu, omtu = acquire_asha(bus, path)
            os.set_blocking(fd, False)
            delay_ms = float(tr.get("Delay", 0) or 0) / 10.0
            print("acquired fd=%d imtu=%d omtu=%d delay=%.1fms [%s]"
                  % (fd, imtu, omtu, delay_ms, path), flush=True)
            streams.append({"path": path, "fd": fd, "ok": 0, "dropped": 0,
                            "retries": 0, "drop_seq": [], "delay_ms": delay_ms, "offset": 0.0,
                            "max_gap": 0.0, "gaps": [], "max_block": 0.0, "reanchors": 0,
                            "done_wall": time.monotonic(),
                            "label": path.split("/")[-3].replace("dev_", "")[:8]})
        handles = None
        if args.le_interval_ms is not None or args.le_tx_octets is not None or args.le_phy is not None:
            if args.le_handle:
                handles = args.le_handle
            else:
                handles = [detect_le_handle()]
        elif args.le_handle:
            handles = args.le_handle
        if args.le_phy is not None:
            phyval = 0x02 if args.le_phy == "2m" else 0x01
            for h in handles:
                set_le_phy(phyval, h)
        if args.le_interval_ms is not None:
            ce_list = [float(x) for x in str(args.le_ce_ms).split(",")]
            for idx, h in enumerate(handles):
                ce = ce_list[idx] if idx < len(ce_list) else ce_list[-1]
                set_le_conn_interval(args.le_interval_ms, h,
                                     args.le_latency, ce)
        if args.le_tx_octets is not None:
            for h in handles:
                set_le_data_length(args.le_tx_octets, h)
        if handles:
            if len(handles) == len(streams):
                for st, h in zip(streams, handles):
                    st["handle"] = h
            elif len(streams) == 1:
                streams[0]["handle"] = handles[0]
            else:
                print("warning: %d --le-handle values for %d streams; "
                      "HCI in-flight cap disabled" % (len(handles), len(streams)),
                      flush=True)
        if args.hci_cap > 0:
            if any(st.get("handle") is not None for st in streams):
                start_hci_completion_tracker(args.hci_cap)
                print("hci-cap: <=%d ACL in-flight per device (%s)" % (
                    args.hci_cap,
                    ", ".join("%s=%d" % (st["label"], st["handle"])
                              for st in streams if st.get("handle") is not None)),
                    flush=True)
            else:
                print("warning: --hci-cap needs --le-handle; cap disabled", flush=True)
        if args.pre_roll and args.pre_roll > 0:
            pre_n = int(round(args.pre_roll / FRAME_SEC))
            print("pre-roll %.2fs (%d silence frames)" % (args.pre_roll, pre_n), flush=True)
        max_delay = max(st["delay_ms"] for st in streams)
        for st in streams:
            st["offset"] = (max_delay - st["delay_ms"]) / 1000.0
        print("sync: " + ", ".join("%s delay=%.1fms offset=%.1fms" %
                                    (st["label"], st["delay_ms"], st["offset"] * 1000.0)
                                    for st in streams), flush=True)
        print("streaming...", flush=True)
        silence = bytes([0xFA]) * 160
        total_n = pre_n + n_frames
        prefill = min(pre_n, max(0, args.prefill_frames))
        if args.content_at is not None:
            target_mono = time.monotonic() + (args.content_at - time.time())
            start_wall = target_mono - pre_n * FRAME_SEC
            print("aligned content start at epoch %.3f" % args.content_at, flush=True)
        else:
            start_wall = time.monotonic() + 0.05
        print_lock = threading.Lock()

        def worker(st):
            fd = st["fd"]
            t0 = start_wall + st["offset"]
            mv = memoryview(frames)
            pkt = bytearray(161)

            def build(i):
                if i < pre_n:
                    pkt[0] = i & 0xFF
                    pkt[1:] = silence
                    return False, i
                seq = i - pre_n
                pkt[0] = i & 0xFF
                off = seq * 160
                if off + 160 <= len(frames):
                    pkt[1:] = mv[off:off + 160]
                else:
                    tailb = frames[off:]
                    pkt[1:1 + len(tailb)] = tailb
                    pkt[1 + len(tailb):] = bytes(160 - len(tailb))
                return True, seq

            def send_pkt(timeout):
                endt = time.monotonic() + timeout
                waits = 0
                blocked = 0.0
                while True:
                    try:
                        os.write(fd, pkt)
                        return True, time.monotonic(), waits, blocked
                    except BlockingIOError:
                        waits += 1
                        left = endt - time.monotonic()
                        if left <= 0:
                            return False, time.monotonic(), waits, blocked
                        tb = time.monotonic()
                        select.select([], [fd], [], left)
                        blocked += time.monotonic() - tb

            handle = st.get("handle")

            def send_guarded(timeout):
                wait_hci_slot(handle)
                ok, stime, waits, blocked = send_pkt(timeout)
                if ok:
                    note_hci_write(handle)
                return ok, stime, waits, blocked

            # Optional initial prefill: send first N pre-roll silence frames
            # early (leaving the rest of the 8 initial credits as cushion).
            wait = t0 - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            for i in range(prefill):
                build(i)
                send_guarded(0.5)

            # Pre-roll silence: paced on the fixed grid, but catch up freely
            # (bursts are silence and absorb the CI start-up credit gap).
            # In credit-paced mode, send immediately as L2CAP credits allow
            # so the device's receive buffer is filled before content starts.
            for i in range(prefill, pre_n):
                build(i)
                if not args.credit_paced:
                    target = t0 + i * FRAME_SEC
                    w = target - time.monotonic()
                    if w > 0:
                        time.sleep(w)
                send_guarded(2.0)

            # Content: exact 20 ms pacing.  By default, if a credit wait delays
            # a packet, re-anchor the stream phase to that send time + 20 ms so
            # we stay aligned with the device's 2-credits/40 ms credit cadence.
            # With --catch-up, keep the absolute timeline and immediately send
            # any late frames once credits allow, preventing cumulative lag.
            base_target = t0 + pre_n * FRAME_SEC
            next_target = base_target
            prev_send = None
            for seq in range(n_frames):
                build(pre_n + seq)
                now = time.monotonic()
                if not args.credit_paced and next_target > now:
                    time.sleep(next_target - now)
                target = now if args.credit_paced else next_target
                ok, stime, waits, blocked = send_guarded(2.0)
                st["retries"] += waits
                if blocked > st["max_block"]:
                    st["max_block"] = blocked
                if ok:
                    st["ok"] += 1
                else:
                    st["dropped"] += 1
                    st["drop_seq"].append(seq)
                if prev_send is not None:
                    gap = stime - prev_send
                    if gap > st["max_gap"]:
                        st["max_gap"] = gap
                    if gap > 0.025 and len(st["gaps"]) < 30:
                        st["gaps"].append((seq, round(gap, 3), round(stime - t0, 2)))
                prev_send = stime
                if args.credit_paced:
                    next_target = stime
                elif args.catch_up:
                    next_target = base_target + (seq + 1) * FRAME_SEC
                elif stime - target > 0.0015:
                    next_target = stime + FRAME_SEC
                    st["reanchors"] += 1
                else:
                    next_target = target + FRAME_SEC
                if (seq + 1) % 500 == 0:
                    with print_lock:
                        if len(streams) == 1:
                            print("progress seq=%d t=%.1fs sent=%d dropped=%d retries=%d"
                                  % (seq + 1, time.monotonic() - t0 - pre_n * FRAME_SEC,
                                     st["ok"], st["dropped"], st["retries"]), flush=True)
                        else:
                            print("progress [%s] seq=%d sent=%d dropped=%d retries=%d"
                                  % (st["label"], seq + 1, st["ok"], st["dropped"], st["retries"]), flush=True)
            st["done_wall"] = time.monotonic()

        for st in streams:
            th = threading.Thread(target=worker, args=(st,), daemon=False)
            th.start()
            threads.append(th)
        for th in threads:
            th.join()
        time.sleep(0.05)
    finally:
        for st in streams:
            try:
                os.close(st["fd"])
            except OSError:
                pass
            release_asha(bus, st["path"])

    if len(streams) == 1:
        st = streams[0]
        elapsed = st["done_wall"] - (start_wall + st["offset"] + pre_n * FRAME_SEC)
        print("DONE sent=%d/%d dropped=%d retries=%d elapsed=%.2fs%s max_gap=%.3f max_block=%.3f reanchors=%d gaps=%s"
              % (st["ok"], n_frames, st["dropped"], st["retries"], elapsed,
                 (" drop_seq=%s" % st["drop_seq"][:20]) if st["drop_seq"] else "",
                 st["max_gap"], st["max_block"], st["reanchors"], st["gaps"][:10]))
    else:
        for st in streams:
            elapsed = st["done_wall"] - (start_wall + st["offset"] + pre_n * FRAME_SEC)
            print("DONE [%s] sent=%d/%d dropped=%d retries=%d elapsed=%.2fs%s max_gap=%.3f max_block=%.3f reanchors=%d gaps=%s"
                  % (st["path"], st["ok"], n_frames, st["dropped"], st["retries"], elapsed,
                     (" drop_seq=%s" % st["drop_seq"][:20]) if st["drop_seq"] else "",
                     st["max_gap"], st["max_block"], st["reanchors"], st["gaps"][:10]))
    return 0
if __name__ == "__main__":
    sys.exit(main())
