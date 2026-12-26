#!/usr/bin/env python3
"""Report ASHA audio, NOCP, and LE credit cadence from a btsnoop file.

Usage: check_cadence.py FILE.btsnoop

Supports btmon monitor format (datalink 2001) and H4 format (1002).
For each ACL handle carrying ASHA audio, reports:
  - host audio write gaps (including >25 ms and >50 ms stalls),
  - NOCP completion spacing, including paired completions ~1 ms apart,
  - LE Data Length Change events (negotiated TX/RX octets and times),
  - LE Connection Update Complete events,
  - LE Flow Control Credit returns for CID 0x0040,
  - how many >25 ms audio gaps resumed within 5 ms after a credit return.

This is useful for distinguishing controller event serialization / credit
starvation from packet loss or host scheduling. It does not modify the capture.
"""
import statistics
import struct
import sys
from collections import defaultdict

AUDIO_CID = 0x0040
SIGNAL_CID = 0x0005
LE_FLOW_CONTROL_CREDIT = 0x16


def iter_packets(path):
    """Yield (kind, hci_payload, timestamp_us) from a btsnoop file."""
    with open(path, "rb") as f:
        magic, version, link = struct.unpack(">8sII", f.read(16))
        if magic != b"btsnoop\x00":
            raise SystemExit("Not btsnoop: %r" % (magic,))

        while True:
            hdr = f.read(24)
            if len(hdr) < 24:
                break
            _, incl_len, flags, _, ts = struct.unpack(">IIIIQ", hdr)
            pkt = f.read(incl_len)
            if len(pkt) < incl_len:
                break

            if link == 2001:  # btmon monitor format
                op = flags & 0xFFFF
                if op == 4:
                    yield "acl_tx", pkt, ts
                elif op == 5:
                    yield "acl_rx", pkt, ts
                elif op == 3:
                    yield "evt", pkt, ts
            elif link == 1002:  # H4 UART format
                ind = pkt[0]
                body = pkt[1:]
                is_rx = bool(flags & 1)
                if ind == 0x02:
                    yield ("acl_rx" if is_rx else "acl_tx"), body, ts
                elif ind == 0x04 and is_rx:
                    yield "evt", body, ts
            else:
                raise SystemExit("Unsupported btsnoop datalink: %d" % link)


def gap_ms(timestamps):
    return [(b - a) / 1000.0 for a, b in zip(timestamps, timestamps[1:])]


def median(values):
    return statistics.median(values) if values else None


def fmt_ms(value):
    return "n/a" if value is None else "%.1f" % value


def fmt_rel(ts, first_ts):
    if ts is None or first_ts is None:
        return "n/a"
    return "%.3fs" % ((ts - first_ts) / 1e6)


def within_window(events, start, end):
    if start is None or end is None:
        return events
    return [event for event in events if start <= event[0] <= end]


def credit_waits(audio_ts, credit_ts, gap_ms_threshold=25.0, limit_ms=5.0):
    """Count long audio gaps whose next write followed a credit return."""
    if len(audio_ts) < 2 or not credit_ts:
        return 0
    count = 0
    i = 0
    for prev, cur in zip(audio_ts, audio_ts[1:]):
        while i + 1 < len(credit_ts) and credit_ts[i + 1] <= cur:
            i += 1
        if ((cur - prev) / 1000.0 > gap_ms_threshold and
                credit_ts[i] <= cur and
                (cur - credit_ts[i]) / 1000.0 <= limit_ms):
            count += 1
    return count


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: %s FILE.btsnoop" % sys.argv[0])
    path = sys.argv[1]

    audio_tx = defaultdict(list)
    nocp = defaultdict(list)
    credits = defaultdict(list)
    dle_changes = defaultdict(list)
    conn_updates = defaultdict(list)
    packets = 0
    first_ts = None
    last_ts = None

    for kind, pkt, ts in iter_packets(path):
        packets += 1
        first_ts = first_ts if first_ts is not None else ts
        last_ts = ts

        if kind in ("acl_tx", "acl_rx") and len(pkt) >= 8:
            handle = struct.unpack_from("<H", pkt, 0)[0] & 0x0FFF
            l2 = pkt[4:]
            if len(l2) < 4:
                continue
            l2_len, cid = struct.unpack_from("<HH", l2, 0)
            payload = l2[4:4 + l2_len]

            if (kind == "acl_tx" and cid == AUDIO_CID and
                    len(payload) >= 3):
                sdu_len = struct.unpack_from("<H", payload, 0)[0]
                if sdu_len > 0 and sdu_len <= len(payload) - 2:
                    audio_tx[handle].append(ts)

            elif (kind == "acl_rx" and cid == SIGNAL_CID and
                  len(payload) >= 8 and payload[0] == LE_FLOW_CONTROL_CREDIT):
                sig_len = struct.unpack_from("<H", payload, 2)[0]
                if sig_len >= 4:
                    dest_cid = struct.unpack_from("<H", payload, 4)[0]
                    credit = struct.unpack_from("<H", payload, 6)[0]
                    if dest_cid == AUDIO_CID:
                        credits[handle].append((ts, credit))

        elif kind == "evt" and len(pkt) >= 5 and pkt[0] == 0x13:
            count_handles = pkt[2]
            if len(pkt) < 3 + 4 * count_handles:
                continue
            for i in range(count_handles):
                handle = struct.unpack_from("<H", pkt, 3 + 2 * i)[0] & 0x0FFF
                count = struct.unpack_from("<H", pkt,
                                           3 + 2 * count_handles + 2 * i)[0]
                if count:
                    nocp[handle].append((ts, count))

        elif kind == "evt" and len(pkt) >= 3 and pkt[0] == 0x3E:
            subevent = pkt[2]
            if subevent == 0x07 and len(pkt) >= 13:
                handle = struct.unpack_from("<H", pkt, 3)[0] & 0x0FFF
                tx_octets, tx_time, rx_octets, rx_time = (
                    struct.unpack_from("<HHHH", pkt, 5))
                dle_changes[handle].append(
                    (ts, tx_octets, tx_time, rx_octets, rx_time))
            elif subevent == 0x03 and len(pkt) >= 12:
                status = pkt[3]
                handle = struct.unpack_from("<H", pkt, 4)[0] & 0x0FFF
                interval, latency, timeout = struct.unpack_from("<HHH", pkt, 6)
                conn_updates[handle].append(
                    (ts, status, interval, latency, timeout))

    handles = sorted(set(audio_tx) | set(nocp) | set(credits) |
                     set(dle_changes) | set(conn_updates))
    if not handles:
        print("No ACL audio/NOCP/credit activity found.")
        return

    duration = 0.0 if first_ts is None else (last_ts - first_ts) / 1e6
    print("File: %s" % path)
    print("Packets: %d  Window: %.3f s" % (packets, duration))

    for handle in handles:
        audio = audio_tx[handle]
        start = audio[0] if audio else None
        end = audio[-1] if audio else None
        active_nocp = within_window(nocp[handle], start, end)
        active_credits = within_window(credits[handle], start, end)

        audio_gaps = gap_ms(audio)
        nocp_ts = [ts for ts, _ in active_nocp]
        nocp_gaps = gap_ms(nocp_ts)
        credit_ts = [ts for ts, _ in active_credits]
        credit_gaps = gap_ms(credit_ts)
        credit_total = sum(credit for _, credit in active_credits)

        pair_gaps = [gap for gap in nocp_gaps if gap < 2.0]
        long_gaps = [gap for gap in nocp_gaps if gap >= 5.0]
        long_median = median(long_gaps)
        credit_median = median(credit_gaps)
        waits = credit_waits(audio, credit_ts)
        long_audio_gaps = sum(1 for gap in audio_gaps if gap > 25.0)

        print("Handle 0x%02x:" % handle)
        print("  ASHA audio TX: %d, gap median %s ms, max %s ms, "
              ">25 ms: %d, >50 ms: %d" % (
                  len(audio), fmt_ms(median(audio_gaps)),
                  fmt_ms(max(audio_gaps)) if audio_gaps else "n/a",
                  sum(1 for gap in audio_gaps if gap > 25.0),
                  sum(1 for gap in audio_gaps if gap > 50.0)))
        print("  NOCP: %d events (all %d), pair gaps <2 ms: %d, "
              "long gaps >=5 ms: %d (median %s ms, overall median %s ms)" % (
                  len(active_nocp), len(nocp[handle]),
                  len(pair_gaps), len(long_gaps), fmt_ms(long_median),
                  fmt_ms(median(nocp_gaps))))
        dle = dle_changes.get(handle, [])
        if dle:
            details = ", ".join(
                "%s TX %d/%dus RX %d/%dus" % (
                    fmt_rel(entry[0], first_ts), entry[1], entry[2],
                    entry[3], entry[4]) for entry in dle)
            print("  DLE changes: %d (%s)" % (len(dle), details))
        else:
            print("  DLE changes: none (requested DLE not verified in capture)")
        updates = conn_updates.get(handle, [])
        if updates:
            details = ", ".join(
                "%s status=0x%02x interval=%.2f ms lat=%d timeout=%d ms" % (
                    fmt_rel(entry[0], first_ts), entry[1],
                    entry[2] * 1.25, entry[3], entry[4] * 10)
                for entry in updates)
            print("  Connection updates: %d (%s)" % (len(updates), details))
        else:
            print("  Connection updates: none")
        print("  LE credits: %d returns / %d credits, "
              "gap median %s ms, max %s ms" % (
                  len(active_credits), credit_total, fmt_ms(credit_median),
                  fmt_ms(max(credit_gaps)) if credit_gaps else "n/a"))
        print("  Long audio gaps whose next write followed a credit "
              "within 5 ms: %d/%d" % (waits, long_audio_gaps))

        features = []
        if (len(nocp_gaps) >= 10 and
                len(pair_gaps) >= max(4, len(nocp_gaps) // 10) and
                len(long_gaps) >= max(4, len(nocp_gaps) // 10) and
                long_median is not None and 30.0 <= long_median <= 50.0):
            features.append("paired NOCP ~%.0f ms" % long_median)
        if long_audio_gaps >= max(5, len(audio_gaps) // 20):
            features.append("audio write gaps >25 ms")
        if waits >= max(5, long_audio_gaps // 2):
            features.append("%d long gaps resumed after credits" % waits)
        print("  Cadence: %s" % (", ".join(features) if features
                                else "no paired ~40 ms pattern detected"))


if __name__ == "__main__":
    main()
