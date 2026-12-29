#!/usr/bin/env python3
"""Send only HCI_OP_LE_SET_DATA_LEN to one or more handles."""

import argparse
import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "asha"))
sys.path.insert(0, here)
import asha_stream as a
import le_link_tune as le


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--hci", default="hci3")
    p.add_argument("--handles", required=True, help="comma separated, decimal or 0xHEX")
    p.add_argument("--octets", type=int, default=167)
    p.add_argument("--tx-time-us", type=int, default=2120)
    args = p.parse_args()

    handles = [int(x, 0) for x in args.handles.split(",")]
    a.set_hci_dev_from_path("/org/bluez/%s/" % args.hci)
    ok = True
    for handle in handles:
        result = le._set_dle(handle, args.octets, args.tx_time_us, tries=3, wait=1.0)
        print("DLE_ONLY", "OK" if result else "FAIL", "handle", handle,
              "target", args.octets, args.tx_time_us)
        ok = ok and result
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
