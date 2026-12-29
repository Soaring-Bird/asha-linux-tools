# Realtek Bluetooth diagnostics for community reports

This page is for Realtek Bluetooth, linux-bluetooth, BlueZ, and Realtek driver
maintainers debugging ASHA or multi-link LE issues. It defines a compact set of
data to collect and how to interpret the existing tools in this repository.

## Generate a report

Run the report helper from the repository root:

```bash
python3 tools/realtek_bt_report.py --capture capture.btsnoop
```

It collects:

- kernel, OS, and BlueZ version
- HCI adapter USB ID, manufacturer, product, driver, and RTL firmware version
- per-handle audio TX counts and gaps from the capture
- NOCP pairing and spacing
- negotiated DLE values and connection updates
- LE Flow Control Credit returns and credit waits

The helper prints the capture filename only and does not print Bluetooth device
addresses. Raw btsnoop captures still contain addresses, so redact or omit them
before sharing a report publicly.

## Collecting a capture

Start a capture before connecting or streaming:

```bash
sudo btmon -w capture.btsnoop
```

Run one controlled test per boot or reconnect. Record:

- adapter USB ID and loaded RTL firmware version
- kernel and BlueZ versions
- one-link or two-link test, device make and model, and connection order
- link interval, latency, supervision timeout, CE length, PHY, and DLE values
- whether phone Bluetooth and other LE peripherals were disabled
- whether the device battery was charged before the test

The adapter data and firmware version can be checked with:

```bash
journalctl -k -b --no-pager | grep 'RTL: fw version'
```

## Reference result for RTL8852BE-VT

On RTL8852BE-VT `0bda:b86a` with two equal 20 ms ASHA links and DLE 251:

- Both links can average about 50 packets per second.
- Each handle receives paired NOCP completions about 1 ms apart every 40 ms.
- Each link is active only every other 20 ms connection event.
- The CI side can stutter when NOCP cadence shows paired bursts every 40 ms,
  even if host write counters show no drops.
- One link streams cleanly at about 50 packets per second.

Useful diagnostic patterns:

- `check_cadence.py` reports `paired NOCP ~39 ms` when the controller is
  alternating event slots between two equal-interval links.
- `Cadence: audio write gaps >25 ms` with `resumed after credits` points to
  host writes waiting for LE credits.
- A missing `LE Data Length Change` for a requested DLE update should be
  recorded separately from a lower negotiated value.
- A 20 ms plus 25 ms control run tests whether the behavior depends on equal
  intervals, though 25 ms is not valid for ASHA timing.

## Known separate issues

- Check whether the kernel contains the `L2CAP_LE_CREDITS` identifier-0 fix
  from commit `215f422f72f0`. Without it, a stream can lose credits and stall
  independently of the dual-link scheduling behavior.
- Check whether the test is affected by the BlueZ ASHA lifecycle bug in
  [BlueZ issue #3097](https://github.com/bluez/bluez/issues/3097). See
  [`bluez_asha_lifecycle.md`](bluez_asha_lifecycle.md) for the reproducer and
  expected behavior.
- Earlier RTL8852BE-VT reports are linked in the [firmware findings
  report](firmware_findings_report.md).

## Suggested issue report template

```text
Adapter:
  USB ID:
  Driver:
  Firmware:
Host:
  Kernel:
  BlueZ:
Devices:
  Device 1:
  Device 2:
Link parameters:
  Interval / latency / timeout / CE length / PHY / DLE:
Symptom:
  What was heard or seen:
Controls tested:
  What was changed and what stayed the same:
Cadence summary:
  Output of tools/realtek_bt_report.py --capture capture.btsnoop
Attachments:
  Redacted btsnoop capture if safe to share:
```

Keep one capture per question where possible. For a dual-link report, include
whether the link is a synchronized pair or two independent ASHA transports.
