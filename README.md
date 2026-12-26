# ASHA Linux streaming and HCI diagnostics

This repository is a small public subset of an independent, own-device
interoperability toolkit for **ASHA** (Audio Streaming for Hearing Aids) on
Linux. It contains userspace streaming and diagnostic tools.

## Contents

| Path | What it does |
|---|---|
| `asha/asha_stream.py` | Streams a file or test tone over BlueZ's ASHA `MediaTransport1` using G.722 packets at a 20 ms cadence. Supports optional raw-HCI link tuning and a CI-oriented `--nucleus` preset. |
| `asha/asha_live_bridge.py` | Captures a PipeWire null-sink monitor, encodes G.722, and writes an ASHA transport with a credit-aware writer. Requires `--address`. |
| `asha/g722_enc.c` | Small libavcodec helper that emits one 160-byte G.722 frame per 20 ms input frame with low latency. |
| `asha/le_audio_play.sh` | LE Audio single-sink ASE workaround using BlueZ and PipeWire. Set `HA_ADDR` to the device address. |
| `tools/le_link_tune.py` | Raw-HCI helper for PHY, connection interval, latency, connection event length, data length, and optional USB controller reset. DLE is verified from the negotiated `LE Data Length Change` payload. |
| `tools/check_inflight.py` | Standalone btsnoop analyzer for peak in-flight HCI ACL/ISO packets and NOCP gaps. |
| `tools/check_cadence.py` | Standalone btsnoop analyzer for per handle ASHA audio TX gaps, paired NOCP completions, DLE changes, connection updates, LE credit returns, and credit waits. |
| `docs/le_audio_wireplumber.md` | Troubleshooting stale WirePlumber LE Audio BAP profiles after a bluetoothd restart. |
| `examples/redacted/` | Redacted example btsnoop captures for `tools/check_cadence.py`. |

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
```

The raw-HCI paths are local link-layer experiments, so treat them as optional
and verify the resulting parameters with `btmon` instead of assuming a request
was applied. `le_link_tune.py` reports the negotiated `Max TX octets` and time
from `LE Data Length Change`; a successful `LE Set Data Length` command with no
event is reported as unverified, and a request for 251 that negotiates 180 is
reported as below the requested value and exits non-zero. `--nucleus` is an
empirical CI-oriented preset that requests a 20 ms interval, latency 10,
CE 3.75 ms, DLE 251, 2M PHY and a longer pre-roll. Other ASHA devices may need
different flags.

## Troubleshooting

- If `bap-sink`, `bap-source`, or `bap-duplex` disappear after a `bluetoothd`
  restart, restart user WirePlumber before reconnecting the device. See
  [`docs/le_audio_wireplumber.md`](docs/le_audio_wireplumber.md).
- If an ASHA stream becomes choppy or stops while host timing looks clean, try
  resetting the USB Bluetooth controller with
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
upstream fix is bluetooth-next commit `215f422f72f0`; check that your kernel
contains it. The `artu72/asha-binaural-linux` project has the related kernel
and PipeWire patch work.

## Related work and independent discovery

The `L2CAP_LE_CREDITS` identifier-0 credit stall has also been documented
independently in
[artu72/asha-binaural-linux](https://github.com/artu72/asha-binaural-linux).
We found the L2CAP behavior independently while testing a single ASHA device
with this toolkit, and no code or data from that repository was used here. We
do not claim to be first to report the kernel bug. That project is the right
place for paired or binaural PipeWire and kernel patch work; this repository
focuses on the userspace ASHA streamer and bridge plus HCI diagnostics.

The kernel fix was merged upstream as bluetooth-next commit `215f422f72f0`.
Credit goes to its author and the Bluetooth maintainers.

## Scope and safety

- These tools are for devices you own or are authorized to test.
- ASHA is a Bluetooth SIG specification. This is an independent
  interoperability project and is not affiliated with or endorsed by any
  hearing-device vendor or Bluetooth SIG.

Portions of the analysis and code were developed with AI assistance and tested
on real hardware.

## License

MIT. See [LICENSE](LICENSE).
