# ASHA Linux streaming and HCI diagnostics

This repository collects ASHA interoperability findings and diagnostics for
Linux. It contains userspace streaming tools, HCI diagnostics, and current
findings.

## Reviewer quick start

This repository currently covers a BlueZ ASHA lifecycle bug and an
RTL8852BE-VT dual-link firmware study.

### BlueZ ASHA lifecycle findings

BlueZ 5.88 closes the ASHA L2CAP CoC before ACP STOP completes. A normal
`MediaTransport1.Release()` produces ATT `Invalid PDU (0x04)` and the daemon
log `Failed to send AudioControlPoint command: 4`. An immediate re-Acquire can
return an empty reply, time out after 3 s, or leave later Acquire calls stuck
in `NotAuthorized`. See
[`docs/bluez_asha_lifecycle.md`](docs/bluez_asha_lifecycle.md) and
[BlueZ issue #3097](https://github.com/bluez/bluez/issues/3097).

### RTL8852BE-VT dual-link findings

- Single-link ASHA audio is stable.
- Two concurrent 20 ms ASHA links on one RTL8852BE-VT controller show paired
  NOCP bursts about 39 ms apart and intermittent L2CAP credit stalls.
- The NOCP cadence from `tools/check_cadence.py` exposes the controller
  scheduling pattern. Paired NOCP bursts about 39 ms apart and credit waits
  show when the dual-link schedule is not clean, even if host write counters
  look normal. No tested firmware or link tuning configuration made dual-link
  streaming repeatable. Where the controller is replaceable, replacing the
  RTL8852BE-VT with a known-good controller such as Intel AX210 is the
  practical workaround.

Read [`docs/firmware_findings_report.md`](docs/firmware_findings_report.md)
and inspect the representative captures:

```bash
python3 tools/check_cadence.py examples/redacted/fw_A_06ebc65f_cold_dual_redacted.btsnoop
python3 tools/check_cadence.py examples/redacted/fw_04d763f7_dual_tuned_run1_redacted.btsnoop
python3 tools/check_cadence.py examples/redacted/fw_04d763f7_dual_tuned_run2_redacted.btsnoop
```

The first shows the unpaired 40 ms baseline. The second shows paired NOCPs
around 39 ms with clean host timing. The third repeats the same tuned setup
and shows CI gaps that resume after credit returns. See
[`examples/redacted/README.md`](examples/redacted/README.md) for the charged
music capture.

The report's open questions target reviewers familiar with Linux Bluetooth
and binaural ASHA, especially whether the kernel identifier-0 credit fix or
the CE-length path changes these observations.

For Realtek Bluetooth bug reports, run
`python3 tools/realtek_bt_report.py --capture capture.btsnoop` and use the
report guide in
[`docs/realtek_bt_debug.md`](docs/realtek_bt_debug.md).

## Contents

| Path | What it does |
|---|---|
| `asha/asha_stream.py` | Streams a file or test tone over BlueZ's ASHA `MediaTransport1` using G.722 packets at a 20 ms cadence. Supports optional raw-HCI link tuning and a CI-oriented `--nucleus` preset. |
| `asha/asha_live_bridge.py` | Captures a PipeWire null-sink monitor, encodes G.722, and writes an ASHA transport with a credit-aware writer. Requires `--address`. |
| `asha/g722_enc.c` | Small libavcodec helper that emits one 160-byte G.722 frame per 20 ms input frame with low latency. |
| `asha/le_audio_play.sh` | LE Audio single-sink ASE workaround using BlueZ and PipeWire. Set `HA_ADDR` to the device address. |
| `asha/bluez_asha_lifecycle_repro.py` | Reproducer for BlueZ ASHA Acquire/Release lifecycle failures. |
| `tools/le_link_tune.py` | Raw-HCI helper for PHY, connection interval, latency, connection event length, data length, and optional USB controller reset. DLE is verified from the negotiated `LE Data Length Change` payload. |
| `tools/dle_only.py` | Standalone raw-HCI DLE negotiation helper for explicit LE connection handles. |
| `tools/check_inflight.py` | Standalone btsnoop analyzer for peak in-flight HCI ACL/ISO packets and NOCP gaps. |
| `tools/check_cadence.py` | Standalone btsnoop analyzer for per handle ASHA audio TX gaps, paired NOCP completions, DLE changes, connection updates, LE credit returns, and credit waits. |
| `tools/realtek_bt_report.py` | Collects host, adapter, firmware, and btsnoop cadence data for Realtek Bluetooth and ASHA bug reports. |
| `docs/le_audio_wireplumber.md` | Troubleshooting stale WirePlumber LE Audio BAP profiles after a bluetoothd restart. |
| `docs/realtek_bt_debug.md` | Guide and issue template for Realtek Bluetooth and ASHA diagnostics. |
| `docs/bluez_asha_lifecycle.md` | BlueZ ASHA Acquire/Release lifecycle findings, root causes, and proposed fix. |
| `docs/firmware_findings_report.md` | RTL8852BE-VT firmware comparison findings, controls, redacted results, and recommendations. |
| `examples/bluez/` | Redacted BlueZ ASHA lifecycle evidence, journal excerpt, and patched stress result. |
| `examples/redacted/` | Redacted example and firmware-test btsnoop captures for `tools/check_cadence.py`. |

## Requirements

- Linux with BlueZ ASHA support and a working ASHA `MediaTransport1`.
- PipeWire and WirePlumber for the live bridge and LE Audio helper.
- Python 3 with PyGObject (`gi`, `Gio`, `GLib`) for the ASHA tools.
- `ffmpeg` with the `adpcm_g722` encoder, or the optional native helper.
- Root for raw-HCI link tuning such as `--nucleus` and the DLE or
  connection-parameter helpers.
- For the native G.722 helper, a C compiler and FFmpeg development headers
  (`libavcodec` and `libavutil`).

## Build and run

```bash
gcc -O2 -o asha/g722_enc asha/g722_enc.c \
  $(pkg-config --cflags --libs libavcodec libavutil)
chmod +x asha/asha_stream.py asha/asha_live_bridge.py asha/le_audio_play.sh

# List BlueZ ASHA transports
python3 asha/asha_stream.py --list

# Stream a test tone or a file
python3 asha/asha_stream.py --tone 3
sudo python3 asha/asha_stream.py --nucleus --volume 100 song.mp3

# Stream a PipeWire sink monitor through the credit-aware bridge
python3 asha/asha_live_bridge.py --address AA:BB:CC:DD:EE:FF \
  --target ha_asha_bridge.monitor

# LE Audio single-sink workaround
HA_ADDR=AA:BB:CC:DD:EE:FF ./asha/le_audio_play.sh song.wav

# Tune the LE link parameters for an ASHA device (requires root)
sudo python3 tools/le_link_tune.py --address AA:BB:CC:DD:EE:FF --dry-run
sudo python3 tools/le_link_tune.py --address AA:BB:CC:DD:EE:FF

# Reset a Realtek 0bda:b86a USB Bluetooth controller (requires root)
sudo python3 tools/le_link_tune.py --reset-controller

# Analyze an HCI capture
python3 tools/check_inflight.py capture.btsnoop

# Analyze ASHA audio/NOCP/credit cadence
python3 tools/check_cadence.py capture.btsnoop
python3 tools/check_cadence.py examples/redacted/dual_ci_ha_dle251_2026-12-24_redacted.btsnoop

# Generate a Realtek Bluetooth/ASHA diagnostic report
python3 tools/realtek_bt_report.py --capture capture.btsnoop
```

The raw-HCI paths are local link-layer experiments, so treat them as optional
and verify the resulting parameters with `btmon` instead of assuming a request
was applied. `le_link_tune.py` reports the negotiated `Max TX octets` and time
from `LE Data Length Change`. A successful `LE Set Data Length` command with no
event is reported as unverified, and a request for 251 that negotiates 180 is
reported as below the requested value and exits non-zero. `--nucleus` is an
empirical CI-oriented preset that requests a 20 ms interval, latency 10,
CE 3.75 ms, DLE 251, 2M PHY and a longer pre-roll. Other ASHA devices may need
different flags.

## Firmware comparison dataset

The RTL8852BE-VT/ASHA firmware study is summarized in
[`docs/firmware_findings_report.md`](docs/firmware_findings_report.md).
The public dataset includes selected redacted link-layer captures in
[`examples/redacted/`](examples/redacted/).

All public Bluetooth addresses are replaced with placeholder addresses, and
personal device names, host paths, and private identifiers are removed. Raw
firmware binaries are not redistributed.

## Troubleshooting

- If `bap-sink`, `bap-source`, or `bap-duplex` disappear after a `bluetoothd`
  restart, restart user WirePlumber before reconnecting the device. See
  [`docs/le_audio_wireplumber.md`](docs/le_audio_wireplumber.md).
- If an ASHA stream becomes choppy or stops, inspect NOCP cadence and credit
  waits with `tools/check_cadence.py`. Host write timing alone can look clean.
  Try resetting the USB Bluetooth controller with
  `sudo python3 tools/le_link_tune.py --reset-controller`, then reconnect the
  device and verify the link parameters with `btmon`.
- The `le_link_tune.py` defaults are an empirical Nucleus 8 preset. Other ASHA
  devices may need different values. Use `--dry-run` first, and confirm the
  applied parameters in an HCI capture.

## Two link cadence diagnostics

`tools/check_cadence.py` prints, per ACL handle, ASHA audio TX gap statistics,
paired NOCP completion counts and spacing, `LE Data Length Change` negotiated
TX/RX values, `LE Connection Update Complete` events, LE Flow Control Credit
returns, and how many >25 ms audio gaps resume within 5 ms after a credit
return. It accepts btmon monitor captures and H4 captures.

On RTL8852BE-VT captures with two equal 20 ms links and DLE 251 active, it
reports NOCP pairs about 1 ms apart every ~40 ms on both handles. When the
CI stream is audibly not continuous, the CI handle also shows host audio write
gaps around 40 ms (and up to 80 ms), most of which resume immediately after a
credit return. The HA handle stays at a 20 ms median. That pattern indicates the
controller is serving each equal interval link only every other connection
event and the host is then waiting for LE credits, rather than packet loss or a
sender scheduling fault.

## Kernel note

Long single-device streams can hit a separate Linux kernel issue in which
`L2CAP_LE_CREDITS` PDUs with signalling identifier `0x00` are dropped. The
upstream fix is bluetooth-next commit `215f422f72f0`. Check that your kernel
contains it.

## Related reports and projects

- [BlueZ issue #3097](https://github.com/bluez/bluez/issues/3097) documents
  ASHA Acquire/Release lifecycle and teardown failures. The reproducer is in
  `asha/bluez_asha_lifecycle_repro.py`.
- [linux-bluetooth: equal-interval multi-link LE scheduling on RTL8852BE-VT](https://lore.kernel.org/linux-bluetooth/CAL5LVLX+oKJssTbtHCrWOywGWX7EKm+OvbjqQh3w=2GY-LKirw@mail.gmail.com/T/#u)
  is an earlier report on firmware `0x06ebc65f`. It describes alternating
  20 ms slots, 40 ms per-link event periods, paired NOCP bursts with DLE 251,
  and CI audio stutter. The firmware study here extends that report across
  additional firmware images and link tuning.
- [artu72/asha-binaural-linux](https://github.com/artu72/asha-binaural-linux)
  provides binaural ASHA kernel and PipeWire fixes for other controllers and
  lists RTL8852BE-VT as one device works, two do not.

## Scope and safety

- These tools are for devices you own or are authorized to test.
- ASHA is a Bluetooth SIG specification. This is an independent
  interoperability project and is not affiliated with or endorsed by any
  hearing-device vendor or Bluetooth SIG.

Portions of the analysis and code were developed with AI assistance and tested
on real hardware.

## License

MIT. See [LICENSE](LICENSE).
