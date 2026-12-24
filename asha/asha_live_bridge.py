#!/usr/bin/env python3
"""Live PipeWire -> G.722 -> ASHA bridge with zero dropped packets.

Captures audio from a PipeWire null sink monitor, encodes G.722 with ffmpeg,
acquires the hearing aid's ASHA MediaTransport fd directly, and writes
161-byte ASHA packets every 20 ms.  Unlike PipeWire's asha-sink, this writer
never drops a frame on EAGAIN: it waits for L2CAP credit and retries until the
frame is accepted.
"""
import argparse
import json
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time

try:
    import numpy as np
except Exception:
    np = None

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asha_stream as a  # noqa: E402
from gi.repository import Gio  # noqa: E402

FRAME_SEC = 0.020
FRAME_BYTES = 160
SILENCE = bytes([0xFA]) * FRAME_BYTES

stop_event = threading.Event()


def _sig(_signum, _frame):
    stop_event.set()


signal.signal(signal.SIGTERM, _sig)
signal.signal(signal.SIGINT, _sig)


def write_status(path, data):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except Exception:
        pass


def find_ha_transport(bus, addr):
    want = "dev_" + addr.upper().replace(":", "_")
    for path, tr in a.find_asha_transports(bus):
        if want in path:
            return path, tr
    return None, None


def write_packet(fd, pkt, stats):
    """Write one packet, waiting/retrying on EAGAIN. Never drops.

    Returns (ok, send_time, blocked_seconds).
    """
    t_enter = time.monotonic()
    blocked = 0.0
    while not stop_event.is_set():
        try:
            tb = time.monotonic()
            n = os.write(fd, pkt)
            if n == len(pkt):
                return True, time.monotonic(), blocked
            rest = pkt[n:]
            while rest and not stop_event.is_set():
                try:
                    tb = time.monotonic()
                    m = os.write(fd, rest)
                    blocked += time.monotonic() - tb
                    rest = rest[m:]
                except BlockingIOError:
                    stats["retries"] += 1
                    tb = time.monotonic()
                    select.select([], [fd], [], 0.05)
                    blocked += time.monotonic() - tb
            return True, time.monotonic(), blocked
        except BlockingIOError:
            stats["retries"] += 1
            tb = time.monotonic()
            select.select([], [fd], [], 0.02)
            blocked += time.monotonic() - tb
        except InterruptedError:
            continue
    return False, time.monotonic(), blocked


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--address", required=True,
                    help="Bluetooth address of the ASHA device")
    ap.add_argument("--target", default="ha_asha_bridge.monitor")
    ap.add_argument("--pre-roll", type=float, default=0.60)
    ap.add_argument("--prebuffer-frames", type=int, default=10)
    ap.add_argument("--credit-paced", action="store_true",
                    help="send as L2CAP credits allow (keeps the device buffer full; "
                         "no host-side 20 ms timer). Used for CI processors.")
    ap.add_argument("--encoder", choices=("ffmpeg", "native"), default="ffmpeg",
                    help="G.722 encoder backend: native uses the libavcodec "
                         "g722_enc helper with per-frame immediate output "
                         "(lower latency); ffmpeg uses the CLI pipe.")
    ap.add_argument("--capture-latency-ms", type=int, default=20,
                    help="parec latency/process-time hint in milliseconds")
    ap.add_argument("--status-file", default="/tmp/asha_bridge_status.json")
    ap.add_argument("--log-file", default="/tmp/asha_bridge.log")
    args = ap.parse_args()

    logf = open(args.log_file, "a", buffering=1)
    def log(msg):
        line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
        logf.write(line + "\n")
        print(line, flush=True)

    stats = {"state": "starting", "sent": 0, "dropped": 0, "retries": 0,
             "pre_roll": 0, "started": time.time(), "address": args.address,
             "credit_paced": bool(args.credit_paced)}
    volume_sink = args.target[:-8] if args.target.endswith(".monitor") else args.target

    def current_gain():
        """Monitor capture is pre-volume; mirror the null-sink software volume."""
        try:
            v = subprocess.check_output(["pactl", "get-sink-volume", volume_sink],
                                        stderr=subprocess.DEVNULL, timeout=1).decode()
            m = re.search(r"(\d+)%", v)
            if not m:
                return 1.0
            pct = max(0, min(100, int(m.group(1))))
            m2 = subprocess.check_output(["pactl", "get-sink-mute", volume_sink],
                                         stderr=subprocess.DEVNULL, timeout=1).decode()
            if "Mute: yes" in m2:
                return 0.0
            return (pct / 100.0) ** 3.0
        except Exception:
            return 1.0
    write_status(args.status_file, stats)
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    path, tr = find_ha_transport(bus, args.address)
    if not path:
        log("no ASHA transport for %s" % args.address)
        stats["state"] = "no-transport"
        write_status(args.status_file, stats)
        return 1
    # Make sure transport volume is full scale; software volume is applied by
    # the PipeWire null sink before capture.
    try:
        a.set_transport_volume(bus, path, 127)
    except Exception as e:
        log("set volume failed: %s" % e)

    fd = None
    rec = enc = None
    pump = None
    try:
        # PipeWire may still hold the MediaTransport right after playback is
        # paused/moved; Acquire returns NotAuthorized until it is released.
        idle_deadline = time.monotonic() + 4.0
        while time.monotonic() < idle_deadline and not stop_event.is_set():
            _, tr_now = find_ha_transport(bus, args.address)
            if tr_now and str(tr_now.get("State", "")).lower() == "idle":
                break
            time.sleep(0.1)
        fd, imtu, omtu = a.acquire_asha(bus, path, retries=5)
        os.set_blocking(fd, False)
        log("acquired %s fd=%d imtu=%d omtu=%d" % (path, fd, imtu, omtu))

        # Start PipeWire capture + G.722 encoder.
        rec_cmd = ["parec", "--device=" + args.target, "--format=s16le",
                   "--rate=16000", "--channels=1", "--raw",
                   "--latency-msec=%d" % args.capture_latency_ms,
                   "--process-time-msec=%d" % args.capture_latency_ms]
        if args.encoder == "native":
            native_enc = os.path.join(HERE, "g722_enc")
            if not os.path.exists(native_enc):
                raise RuntimeError("native g722_enc helper not found at %s" % native_enc)
            enc_cmd = [native_enc]
        else:
            enc_cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
                       "-f", "s16le", "-ar", "16000", "-ac", "1", "-i", "pipe:0",
                       "-c:a", "g722", "-f", "g722", "pipe:1"]
        rec = subprocess.Popen(rec_cmd, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, bufsize=0)
        enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               bufsize=0)

        vol_gain = [1.0]

        def volume_poller():
            while not stop_event.is_set():
                vol_gain[0] = current_gain()
                stop_event.wait(0.5)

        threading.Thread(target=volume_poller, daemon=True).start()

        def pump_capture():
            pending = b""
            try:
                rfd = rec.stdout.fileno()
                wfd = enc.stdin.fileno()
                while not stop_event.is_set():
                    gain = vol_gain[0]
                    r, _, _ = select.select([rfd], [], [], 0.1)
                    if not r:
                        continue
                    chunk = os.read(rfd, 4096)
                    if not chunk:
                        break
                    data = pending + chunk
                    pending = b""
                    if len(data) % 2:
                        pending = data[-1:]
                        data = data[:-1]
                    if gain != 1.0 and np is not None and data:
                        arr = np.frombuffer(data, dtype="<i2").astype(np.float32) * gain
                        data = np.clip(arr, -32768, 32767).astype("<i2").tobytes()
                    view = memoryview(data)
                    while view and not stop_event.is_set():
                        try:
                            n = os.write(wfd, view)
                            view = view[n:]
                        except BlockingIOError:
                            select.select([], [wfd], [], 0.05)
                        except (BrokenPipeError, OSError):
                            return
            except Exception:
                return
            finally:
                try:
                    enc.stdin.close()
                except Exception:
                    pass

        pump = threading.Thread(target=pump_capture, daemon=True)
        pump.start()
        log("capture started: %s" % args.target)

        # Pre-roll silence while the capture/encoder pipeline warms up, so
        # there is no gap between pre-roll and the first audio frames.
        pre_n = int(round(args.pre_roll / FRAME_SEC)) if args.pre_roll > 0 else 0
        stats["state"] = "pre-roll"
        write_status(args.status_file, stats)
        t0 = time.monotonic() + 0.03
        next_t = t0
        for i in range(pre_n):
            pkt = bytearray(161)
            pkt[0] = i & 0xFF
            pkt[1:] = SILENCE
            if not args.credit_paced:
                w = next_t - time.monotonic()
                if w > 0:
                    time.sleep(w)
            ok, _, _ = write_packet(fd, pkt, stats)
            if not ok:
                return 0
            stats["pre_roll"] += 1
            next_t += FRAME_SEC
        log("pre-roll done (%d frames)" % pre_n)

        # Read 160-byte G.722 frames and send on a 20 ms timeline.
        out_fd = enc.stdout.fileno()
        buf = bytearray()
        # Capture ran during the pre-roll silence, so the encoder pipe has
        # accumulated stale audio (~pre_roll seconds).  Discard it now so the
        # bridge does not add the whole pre-roll to steady-state latency.
        drained = 0
        while not stop_event.is_set():
            r, _, _ = select.select([out_fd], [], [], 0)
            if not r:
                break
            try:
                stale = os.read(out_fd, 4096)
            except OSError:
                break
            if not stale:
                break
            drained += len(stale)
        # Now pre-buffer only the requested fresh frames.  Limit each read to
        # the remaining target so a pipe full of data cannot overshoot it.
        target_buf = FRAME_BYTES * max(1, args.prebuffer_frames)
        while len(buf) < target_buf and not stop_event.is_set():
            r, _, _ = select.select([out_fd], [], [], 0.1)
            if not r:
                continue
            try:
                chunk = os.read(out_fd, min(4096, target_buf - len(buf)))
            except OSError:
                chunk = b""
            if not chunk:
                log("encoder EOF during prebuffer")
                stop_event.set()
                break
            buf.extend(chunk)
        if stop_event.is_set():
            return 0
        log("prebuffer ready: %d bytes (%d frames) [drained stale %d bytes]" % (
            len(buf), len(buf) // FRAME_BYTES, drained))
        stats["state"] = "running"
        write_status(args.status_file, stats)
        seq = pre_n
        last_status = 0.0
        prev_send = None
        while not stop_event.is_set():
            t_wait = time.monotonic()
            while len(buf) < FRAME_BYTES and not stop_event.is_set():
                r, _, _ = select.select([out_fd], [], [], 0.1)
                if not r:
                    continue
                try:
                    chunk = os.read(out_fd, FRAME_BYTES)
                except OSError:
                    chunk = b""
                if not chunk:
                    log("encoder/capture EOF")
                    stop_event.set()
                    break
                buf.extend(chunk)
            cap_wait_ms = (time.monotonic() - t_wait) * 1000
            if cap_wait_ms > stats.get("max_capture_wait_ms", 0):
                stats["max_capture_wait_ms"] = round(cap_wait_ms, 1)
            if stop_event.is_set():
                break
            frame = bytes(buf[:FRAME_BYTES])
            del buf[:FRAME_BYTES]
            pkt = bytearray(161)
            pkt[0] = seq & 0xFF
            pkt[1:] = frame
            now = time.monotonic()
            target = next_t
            if not args.credit_paced and target > now:
                time.sleep(target - now)
            ok, stime, blocked = write_packet(fd, pkt, stats)
            if not ok:
                break
            if blocked * 1000 > stats.get("max_block_ms", 0):
                stats["max_block_ms"] = round(blocked * 1000, 1)
            if prev_send is not None:
                gap = (stime - prev_send) * 1000
                if gap > stats.get("max_gap_ms", 0):
                    stats["max_gap_ms"] = round(gap, 1)
                if gap > 25.0:
                    stats["gaps_over_25ms"] = stats.get("gaps_over_25ms", 0) + 1
            prev_send = stime
            stats["sent"] += 1
            seq += 1
            # Only re-anchor when genuinely delayed by a credit wait (>4 ms),
            # not for sub-millisecond scheduler wakeups.  This keeps the 20 ms
            # cadence tight without bursting frames. Never drop a frame.
            if args.credit_paced:
                next_t = stime
            elif stime - target > 0.0015:
                next_t = stime + FRAME_SEC
                stats["reanchors"] = stats.get("reanchors", 0) + 1
            else:
                next_t = target + FRAME_SEC
            now = time.monotonic()
            if now - last_status >= 1.0:
                last_status = now
                stats["state"] = "running"
                write_status(args.status_file, stats)
                if stats["sent"] % 500 == 0:
                    log("sent=%d dropped=%d retries=%d" % (
                        stats["sent"], stats["dropped"], stats["retries"]))
        stats["state"] = "stopped"
        write_status(args.status_file, stats)
        log("stopped sent=%d dropped=%d retries=%d" % (
            stats["sent"], stats["dropped"], stats["retries"]))
        return 0
    except Exception as e:
        stats["state"] = "error"
        stats["error"] = str(e)
        write_status(args.status_file, stats)
        log("error: %s" % e)
        return 1
    finally:
        stop_event.set()
        for p in (enc, rec):
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass
        for p in (enc, rec):
            if p is not None:
                try:
                    p.wait(timeout=1.0)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass
            try:
                a.release_asha(bus, path)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
