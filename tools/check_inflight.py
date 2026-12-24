#!/usr/bin/env python3
"""Measure peak in-flight HCI ACL/ISO packets and NOCP gaps from a btsnoop file.

Usage: check_inflight.py FILE.btsnoop

Supports btmon monitor format (datalink 2001) and H4 format (1002).
"""
import struct
import sys
from collections import defaultdict


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: %s FILE.btsnoop" % sys.argv[0])
    path = sys.argv[1]

    acl_in = defaultdict(int)
    iso_in = defaultdict(int)
    acl_max = defaultdict(int)
    iso_max = defaultdict(int)
    acl_started = defaultdict(int)
    iso_started = defaultdict(int)
    max_total_acl = 0
    max_total_iso = 0
    max_stall_ms = 0.0
    max_active_nocp_gap_ms = 0.0
    max_full_ms = 0.0
    full_since = None
    last_nocp_ts = None
    last_tx_ts = None
    last_stall_info = ""
    stalls = 0
    acl_pkts = 0
    iso_pkts = 0
    nocp_events = 0

    with open(path, "rb") as f:
        magic, ver, link = struct.unpack(">8sII", f.read(16))
        if magic != b"btsnoop\x00":
            raise SystemExit("Not btsnoop: %r" % (magic,))

        while True:
            hdr = f.read(24)
            if len(hdr) < 24:
                break
            orig_len, incl_len, flags, drops, ts = struct.unpack(">IIIIQ", hdr)
            pkt = f.read(incl_len)
            if len(pkt) < incl_len:
                break

            if link == 2001:  # btmon monitor format
                op = flags & 0xFFFF
                if op == 4:
                    kind = "acl_tx"
                elif op == 18:
                    kind = "iso_tx"
                elif op == 3:
                    kind = "evt"
                else:
                    continue
            elif link == 1002:  # H4 UART format
                ind, pkt = pkt[0], pkt[1:]
                is_rx = flags & 1
                if ind == 0x02 and not is_rx:
                    kind = "acl_tx"
                elif ind == 0x05 and not is_rx:
                    kind = "iso_tx"
                elif ind == 0x04 and is_rx:
                    kind = "evt"
                else:
                    continue
            else:
                raise SystemExit("Unsupported btsnoop datalink: %d" % link)

            if kind == "acl_tx" and len(pkt) >= 2:
                h = struct.unpack_from("<H", pkt, 0)[0] & 0x0FFF
                acl_in[h] += 1
                acl_started[h] += 1
                acl_pkts += 1
                if last_tx_ts is None or (ts - last_tx_ts) / 1000.0 > 500.0:
                    last_nocp_ts = None
                last_tx_ts = ts
                acl_max[h] = max(acl_max[h], acl_in[h])
                tot = sum(acl_in.values())
                if tot > max_total_acl:
                    max_total_acl = tot
                if tot >= 8 and full_since is None:
                    full_since = ts
                if tot >= 8 and last_nocp_ts is not None and tot == max_total_acl:
                    gap = (ts - last_nocp_ts) / 1000.0
                    if gap > max_stall_ms:
                        max_stall_ms = gap
                        last_stall_info = "ACL hit %d (%s), %.1f ms since last NOCP" % (
                            tot, ",".join("%#x=%d" % (k, v) for k, v in acl_in.items()),
                            gap)
            elif kind == "iso_tx" and len(pkt) >= 2:
                h = struct.unpack_from("<H", pkt, 0)[0] & 0x0FFF
                iso_in[h] += 1
                iso_started[h] += 1
                iso_pkts += 1
                if last_tx_ts is None or (ts - last_tx_ts) / 1000.0 > 500.0:
                    last_nocp_ts = None
                last_tx_ts = ts
                iso_max[h] = max(iso_max[h], iso_in[h])
                max_total_iso = max(max_total_iso, sum(iso_in.values()))
            elif kind == "evt" and len(pkt) >= 3:
                evt = pkt[0]
                if evt == 0x13:  # HCI_Number_Of_Completed_Packets
                    nocp_events += 1
                    if len(pkt) < 5:
                        continue
                    n = pkt[2]
                    if len(pkt) < 3 + 4 * n:
                        continue
                    pending_before = sum(acl_in.values()) + sum(iso_in.values())
                    recent_tx = (last_tx_ts is not None and
                                 (ts - last_tx_ts) / 1000.0 < 250.0)
                    if last_nocp_ts is not None and pending_before > 0 and recent_tx:
                        gap = (ts - last_nocp_ts) / 1000.0
                        if gap > max_active_nocp_gap_ms:
                            max_active_nocp_gap_ms = gap
                        if gap > max_stall_ms:
                            max_stall_ms = gap
                            last_stall_info = "NOCP gap %.1f ms with ACL in-flight=%s ISO=%s" % (
                                gap,
                                {hex(k): v for k, v in acl_in.items()},
                                {hex(k): v for k, v in iso_in.items()})
                            stalls += 1
                    last_nocp_ts = ts
                    for i in range(n):
                        h = struct.unpack_from("<H", pkt, 3 + 2 * i)[0] & 0x0FFF
                        c = struct.unpack_from("<H", pkt, 3 + 2 * n + 2 * i)[0]
                        if h in acl_in:
                            acl_in[h] = max(0, acl_in[h] - c)
                        if h in iso_in:
                            iso_in[h] = max(0, iso_in[h] - c)
                    if full_since is not None and sum(acl_in.values()) < 8:
                        dur = (ts - full_since) / 1000.0
                        if dur > max_full_ms:
                            max_full_ms = dur
                        full_since = None
                elif evt == 0x05 and len(pkt) >= 6 and pkt[2] == 0x00:
                    h = struct.unpack_from("<H", pkt, 3)[0] & 0x0FFF
                    acl_in.pop(h, None)
                    iso_in.pop(h, None)

    print("Packets: ACL TX=%d ISO TX=%d NOCP events=%d" % (acl_pkts, iso_pkts, nocp_events))
    print("Peak ACL in-flight total: %d  per-handle: %s" % (
        max_total_acl, {hex(k): v for k, v in acl_max.items()}))
    print("Peak ISO in-flight total: %d  per-handle: %s" % (
        max_total_iso, {hex(k): v for k, v in iso_max.items()}))
    print("End in-flight ACL: %s  ISO: %s" % (
        {hex(k): v for k, v in acl_in.items()},
        {hex(k): v for k, v in iso_in.items()}))
    print("Max NOCP gap with packets pending: %.1f ms; max full-queue (8) duration: %.1f ms" % (
        max_active_nocp_gap_ms, max_full_ms))
    print("Worst stall metric: %.1f ms (%s)" % (max_stall_ms, last_stall_info))


if __name__ == "__main__":
    main()
