# ASHA Linux streaming and diagnostics

Findings and diagnostic tools from own-device ASHA work on Linux.

## Findings

### BlueZ ASHA lifecycle

BlueZ 5.88 closes the ASHA L2CAP CoC before ACP STOP completes. A normal
`MediaTransport1.Release()` can produce ATT `Invalid PDU (0x04)` and the daemon
log `Failed to send AudioControlPoint command: 4`. An immediate re-`Acquire()`
can return an empty reply, time out after 3 s, or leave later Acquire calls
stuck in `NotAuthorized`.

See [`docs/bluez_asha_lifecycle.md`](docs/bluez_asha_lifecycle.md) and
[BlueZ issue #3097](https://github.com/bluez/bluez/issues/3097).

### RTL8852BE-VT dual-link ASHA

- Single-link ASHA audio is stable.
- Two equal 20 ms ASHA links on one RTL8852BE-VT `0bda:b86a` controller are
  serialized into alternating events. Each link gets paired NOCP bursts
  about 39 ms apart.
- DLE 251 can keep the average near 50 packets per second per link, but
  delivery is bursty and the CI side can sound jittery.
- NOCP cadence from `tools/check_cadence.py` is the diagnostic signal. Paired
  NOCP bursts and credit waits show when the scheduler is not clean, even when
  host write counters look normal.
- No tested firmware or link tuning made dual-link streaming repeatable.
  Where the adapter is replaceable, replacing the RTL8852BE-VT with a
  known-good controller such as Intel AX210 is the practical workaround.

See [`docs/rtl8852be_vt_asha.md`](docs/rtl8852be_vt_asha.md).

### Streaming paths

`asha-auto.py` handles daily synchronized binaural playback through PipeWire on
adapters that can serve two equal 20 ms links. On RTL8852BE-VT, the controller
serves each link only every other event, below PipeWire.

`asha/asha_stream.py` is aimed at that controller-level issue that `asha-auto`
cannot address. It works directly over BlueZ `MediaTransport1` with raw HCI
helpers so the NOCP schedule and firmware behavior can be inspected without
PipeWire pacing, resampling, or ASHA patch versions in the comparison.

## Quick start

Analyze the representative firmware captures:

```bash
python3 tools/check_cadence.py logs/firmware-tests/fw_A_06ebc65f_cold_dual.btsnoop
python3 tools/check_cadence.py logs/firmware-tests/fw_04d763f7_dual_tuned_run1.btsnoop
python3 tools/check_cadence.py logs/firmware-tests/fw_04d763f7_dual_tuned_run2.btsnoop
```

The first is an unpaired 40 ms baseline with no paired NOCPs. The second shows
paired NOCPs around 39 ms with clean host timing. The third repeats the tuned
setup and shows CI gaps that resume after credit returns.

To test an RTL8852BE-VT with a CI and hearing aid, follow the steps in
[`docs/rtl8852be_vt_asha.md`](docs/rtl8852be_vt_asha.md).

## Layout

| Path | Contents |
|---|---|
| `docs/bluez_asha_lifecycle.md` | BlueZ ASHA lifecycle findings, root causes, and proposed fix |
| `docs/rtl8852be_vt_asha.md` | RTL8852BE-VT findings, firmware results, and testing steps |
| `docs/le_audio_wireplumber.md` | LE Audio WirePlumber troubleshooting |
| `asha/` | ASHA streamer, live bridge, G.722 helper, lifecycle reproducer, LE Audio helper |
| `tools/` | LE tuning, DLE, cadence and in-flight analyzers, Realtek report helper |
| `logs/bluez/` | BlueZ lifecycle evidence and logs |
| `logs/realtek/` | Earlier RTL8852BE-VT control captures and logs |
| `logs/firmware-tests/` | Firmware comparison and baseline captures |

All public Bluetooth addresses use placeholder values. Raw firmware binaries
are not redistributed.

## Requirements

- Linux with BlueZ ASHA support and a working ASHA `MediaTransport1`
- Python 3 with PyGObject (`gi`, `Gio`, `GLib`) for the ASHA tools
- `ffmpeg` with the `adpcm_g722` encoder or the optional C helper
- Root for raw-HCI tuning and reset helpers
- PipeWire and WirePlumber only for the live bridge and LE Audio helper
- A C compiler and FFmpeg development headers for `asha/g722_enc`

## Common commands

```bash
# Build the optional G.722 helper
gcc -O2 -o asha/g722_enc asha/g722_enc.c \
  $(pkg-config --cflags --libs libavcodec libavutil)
chmod +x asha/asha_stream.py asha/asha_live_bridge.py asha/le_audio_play.sh

# List ASHA transports
python3 asha/asha_stream.py --list

# Stream a test tone or file
python3 asha/asha_stream.py --tone 3
sudo python3 asha/asha_stream.py --nucleus --volume 100 song.mp3

# Stream from a PipeWire monitor
python3 asha/asha_live_bridge.py --address AA:BB:CC:DD:EE:FF \
  --target ha_asha_bridge.monitor

# Tune LE link parameters or reset a Realtek controller
sudo python3 tools/le_link_tune.py --address AA:BB:CC:DD:EE:FF --dry-run
sudo python3 tools/le_link_tune.py --address AA:BB:CC:DD:EE:FF
sudo python3 tools/le_link_tune.py --reset-controller

# Analyze captures
python3 tools/check_inflight.py capture.btsnoop
python3 tools/check_cadence.py capture.btsnoop
python3 tools/realtek_bt_report.py --capture capture.btsnoop
```

`le_link_tune.py` verifies negotiated DLE from `LE Data Length Change` and
reports an unverified request when no event arrives. The `--nucleus` preset is
empirical for Nucleus 8 and requests a 20 ms interval, latency 10, CE 3.75 ms,
DLE 251, 2M PHY, and a longer pre-roll. Verify applied parameters with `btmon`.

## Kernel note

Long single-device streams can hit a Linux issue where `L2CAP_LE_CREDITS` PDUs
with signalling identifier `0x00` are dropped. The upstream fix is bluetooth-next
commit `215f422f72f0`. Check that your kernel contains it.

## Related reports and projects

- [BlueZ issue #3097](https://github.com/bluez/bluez/issues/3097) documents
  ASHA Acquire/Release lifecycle and teardown failures.
- [linux-bluetooth: equal-interval multi-link LE scheduling on RTL8852BE-VT](https://lore.kernel.org/linux-bluetooth/CAL5LVLX+oKJssTbtHCrWOywGWX7EKm+OvbjqQh3w=2GY-LKirw@mail.gmail.com/T/#u)
  is the earlier report on firmware `0x06ebc65f`.
- [artu72/asha-binaural-linux](https://github.com/artu72/asha-binaural-linux)
  is the project behind `asha-auto.py` and provides binaural ASHA kernel and
  PipeWire fixes for other controllers. Its adapter table lists RTL8852BE-VT
  as one device works, two do not.

## Feedback and trial suggestions

Feedback from other RTL8852BE-VT setups is welcome. Useful trials include a
different host or adapter, a replacement-controller comparison, a rerun with
the kernel identifier-0 credit fix applied, and a test of the kernel
`le_conn_ce_len` parameter. Reports of what worked, what did not, and the
resulting NOCP cadence are welcome.

## Safety and disclosure

- Use these tools only with devices you own or are authorized to test.
- ASHA is a Bluetooth SIG specification. This is an independent
  interoperability project and is not affiliated with or endorsed by any vendor
  or the Bluetooth SIG.
- Portions of the analysis and code were developed with AI assistance and
  tested on real hardware.

## License

MIT. See [LICENSE](LICENSE).
