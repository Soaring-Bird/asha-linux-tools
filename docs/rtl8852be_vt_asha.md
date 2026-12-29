# RTL8852BE-VT ASHA findings and testing notes

Date 2026-12-29

Findings from firmware and link-parameter testing on a Realtek RTL8852BE-VT
(`0bda:b86a`) with a Cochlear Nucleus 8 CI and a GN/ReSound hearing aid.

The earlier
[linux-bluetooth report](https://lore.kernel.org/linux-bluetooth/CAL5LVLX+oKJssTbtHCrWOywGWX7EKm+OvbjqQh3w=2GY-LKirw@mail.gmail.com/T/#u)
documented the equal-interval multi-link behavior on firmware `0x06ebc65f`.
This report extends that work across additional firmware images and link
tuning.

Related work: [`artu72/asha-binaural-linux`](https://github.com/artu72/asha-binaural-linux)
provides binaural ASHA fixes for other controllers and lists RTL8852BE-VT as
one device works, two do not. ASHA lifecycle failures are tracked in
[BlueZ issue #3097](https://github.com/bluez/bluez/issues/3097).

## Summary

- Single-link ASHA audio is stable.
- Two concurrent 20 ms ASHA links on one RTL8852BE-VT controller show paired
  NOCP bursts about 39 ms apart and intermittent L2CAP credit stalls.
- `0x04d763f7` produced the best host-side dual-link result. With CI connected
  first on handle 16, HA second on handle 17, DLE active, PHY 2M, and CE
  3.75 ms, one run completed with clean host timing.
- The same tuned configuration was not consistent across repeats. Credit
  stalls moved between CI and HA.
- NOCP cadence from `tools/check_cadence.py` exposes the controller schedule
  and credit waits directly, even when host write counters look normal.
- No tested firmware or tuning combination produced reliable, repeatable
  dual-link music.
- Where the controller is replaceable, replacing the RTL8852BE-VT with a
  known-good controller such as Intel AX210 is the practical workaround.

## Test environment

| Item | Value |
|---|---|
| Adapter | Realtek RTL8852BE-VT USB (`0bda:b86a`), `02:00:00:00:00:01` |
| Kernel | `7.3.3-1-cachyos` |
| BlueZ | `5.88` |
| CI | Nucleus 8, `02:00:00:00:00:02` |
| HA | GN/ReSound, `02:00:00:00:00:03` |
| ASHA codec | G.722, 16 kHz mono, 160-byte packets |
| CI RenderDelay | 1000 ms |
| HA RenderDelay | 2060 ms |
| Phone Bluetooth | Must remain disabled for streaming tests |
| Test clip | 30 s excerpt from a local test media file, not redistributed |
| Sustained stream volume | 127 unless noted |

Phone Bluetooth being on caused or worsened CI `Connection Timeout 0x08`.
Disabling phone Bluetooth was required for all valid tests.

## Firmware inventory and results

| Label | Version | Date | Cold-boot 30 s dual result | NOCP cadence |
|---|---|---|---|---|
| A (stock package) | `0x06ebc65f` | 2026-01-16 | Stable, 40 ms cadence | Single NOCP |
| B | `0x1881ba06` | 2025-04-21 | Stable, paired NOCP, 20 ms cadence | Paired |
| C | `0x488cdb55` | 2025-12-18 | Stable, 40 ms cadence | Single NOCP |
| D | `0x3bacadba` | 2025-10-01 | Stable on repeat. First run had a transient CI timeout | Single NOCP |
| `0x17e916ed` | `0x17e916ed` | 2025-04-01 | Stable, paired NOCP, near-20 ms cadence | Paired |
| `0x047170a6` | `0x047170a6` | 2025-03-31 | Stable, paired NOCP, near-20 ms cadence | Paired |
| `0x04d763f7` | `0x04d763f7` | 2024-11-10 | Cleanest paired-tone run | Paired |
| Initial | `0x04be960c` | 2023-12-25 | Initially clean, later highly unreliable | Single NOCP |

Cold-boot tone runs were at volume 20. They established cadence and initial
stability but did not prove acceptable real-audio quality.

### Stock A `0x06ebc65f`

- Cold dual-link tone was stable at 40 ms cadence with no paired NOCPs.
- Charged dual music at volume 127 completed both links but was badly stalled.
- CI had 706 retries, 703 reanchors, 1434 gaps over 25 ms, max gap 100 ms.
- HA had 722 retries, 720 reanchors, 1439 gaps over 25 ms, max gap 142 ms.
- Not reliable for dual music.

### B `0x1881ba06`

- Restored paired NOCPs and 20 ms per-device cadence.
- Charged dual music completed both links but had repeated stalls.
- CI had 25 retries, 12 reanchors, 50 gaps over 25 ms, max gap 279.9 ms.
- HA had 57 retries, 10 reanchors, 32 gaps over 25 ms, max gap 58.1 ms.
- Not reliable for dual music.

### C `0x488cdb55` and D `0x3bacadba`

Both behaved like single-NOCP 40 ms firmware in cold-boot tone testing. D had
one transient CI timeout in the first run and then relapsed on repeat. They
were not carried forward once paired firmwares and `0x04d763f7` looked better
for dual-link testing.

### `0x17e916ed` and `0x047170a6`

Both restored paired NOCPs with near-20 ms cadence. Their 30 s tone runs had
CI startup gaps of about 203 to 206 ms and HA gaps of 61 to 100 ms. Neither
was tested as extensively with real audio because `0x04d763f7` produced the
cleanest paired tone result and later the best host-side real-audio result.

### `0x04be960c`

Pre-charge, this was the best dual-link result:

- 30 s dual tone at volume 20 clean, 1500/1500 both.
- 120 s muted soak at volume 0 clean, 6000/6000 both after CI restart.
- 30 s dual music at volume 127 clean on HCI, 1498/1498 both, 0 retries,
  max gap about 20.4 ms.

It was never consistent after that. Real-audio attempts around the clean run
timed out after 76/1500 and 54 frames. Later attempts usually failed with
`Connection Timeout 0x08` after 8 to 84 frames. Four fresh reconnects with DLE
on CI handle 17 sent 8, 84, 10, and 10 frames out of 250 and each timed out.
A later 5 s volume 80 run completed 250/250 with 119 CI retries and 100 HA
retries and the informal listening impression was garbled. Connection order,
handle assignment, DLE state, settle delay, volume preset, and CPU governor did
not make it reproducible. `0x04be960c` is not suitable for reliable use.

### `0x04d763f7`

This firmware produced the best host-side dual-link result.

Dual music with HA first on handle 16 and CI second on handle 17 at volume 127:

- Run 1. CI 4 retries, 2 reanchors, max gap 60 ms. HA 157 retries, 46
  reanchors, 81 gaps over 25 ms, max gap 101 ms.
- Run 2. CI 5 retries, 3 reanchors, 304 ms startup gap. HA 78 retries, 47
  reanchors, 83 gaps over 25 ms, max gap 99 ms.

Reverse order with CI first on handle 16 and HA second on handle 17:

- Run 1. CI 1 retry, 1 reanchor, one 204 ms startup gap, then clean. HA 0
  retries, 0 reanchors, max gap 20 ms.
- Run 2. Host measurements were clean on both links, 1500/1500, 0 retries,
  0 gaps over 25 ms. The informal listening impression reported CI jitter.
  NOCP cadence analysis exposes the controller scheduling pattern directly.

Tuned reverse order with PHY 2M and CE 3.75 ms at interval 20 ms and latency 10:

- Run 1. CI 0 retries, 0 gaps, max gap 21 ms. HA 1 retry, 1 reanchor, one
  34 ms gap. The informal listening impression was positive, but this was not
  an objective quality measurement.
- Run 2. HA clean, CI 75 retries, 9 reanchors, 7 gaps from 2.45 s through
  25.69 s, max gap 61 ms. The informal listening impression reported CI as
  late and delayed.
- Run 3. CI 8 retries, 7 reanchors, 164 ms startup gap and five 42 to 60 ms
  gaps through 3.11 s. HA 109 retries, 32 reanchors, 51 gaps over 25 ms, max
  gap 101 ms.
- Volume 80. CI 164 retries, 111 reanchors, max gap 265 ms. HA 233 retries,
  140 reanchors, max gap 181 ms.
- Latency 0 and CE 5. CI 15 retries, 5 reanchors, max gap 60 ms. HA 28
  retries, 12 reanchors, max gap 68 ms. Some stalls remained and paired NOCPs
  persisted.

Across these runs the stall target moved between CI and HA. One run could have
clean host timing while the next delayed the other link. Paired NOCP cadence
stayed around 39 ms.

## Asymmetric and symmetric parameter matrix

Tested on `0x04d763f7` using per-handle tuning. All links stayed connected and
all runs completed 1500/1500 frames unless noted.

| Test | CI | HA | Outcome |
|---|---|---|---|
| Asymmetric CE, CI 3.75 ms, HA 5.0 ms | 49 retries, 3 reanchors, 2 gaps, max 57 ms | 0 retries, 0 gaps | Approximately the same as baseline |
| Asymmetric PHY, CI 2M, HA 1M | 27 retries, 5 reanchors, 145 ms startup gap | 3 retries, 3 reanchors, max 60 ms | Approximately the same as baseline |
| Asymmetric CE, CI 3.75 ms, HA 7.5 ms | 55 retries, 22 reanchors, max 100 ms | 42 retries, 32 reanchors, max 100 ms | More host stalls |
| Asymmetric latency, CI 0, HA 10 | 9 retries, 8 reanchors, 263 ms startup gap | 26 retries, 10 reanchors, max 60 ms | Startup stalls remained |
| Asymmetric interval, CI 20 ms, HA 25 ms | 22 retries, 10 reanchors, max 184 ms | 20 retries, 4 reanchors, max 61 ms | Requested 25 ms, capture still reported 20 ms updates |
| Asymmetric CE, CI 3.75, HA 5.0 reverse order | 22 retries, 7 reanchors, max 60 ms | 15 retries, 10 reanchors, max 61 ms | Balanced but not clean |
| Asymmetric CE, CI 3.75, HA 5.0 repeat | 17 retries, 9 reanchors, 145 ms startup gap | 45 retries, 30 reanchors, max 98 ms | Not reproducible |
| Symmetric CE 5.0 ms, PHY 2M | 10 retries, 6 reanchors, max 60 ms | 139 retries, 35 reanchors, max 100 ms | HA heavily stalled. One PHY request unconfirmed |
| Symmetric PHY 1M, CE 3.75 ms | 5 retries, 4 reanchors, max 99 ms | 176 retries, 47 reanchors, max 61 ms | HA heavily stalled. PHY 1M request unconfirmed |

None of the matrix rows removed paired NOCPs. Results varied between repeats
and stalls moved between devices. Asymmetric connection parameters also add
scheduling delay not represented in ASHA RenderDelay values, so they are not
suitable when both ears need to stay synchronized.

Symmetric PHY 2M and CE 3.75 ms at 20 ms interval and latency 10 remains the
best synchronized dual-link configuration, but it is not repeatable.

## Confounders and failure modes

1. **Phone Bluetooth interference.** Phone Bluetooth caused or worsened CI
   `Connection Timeout 0x08` and must be disabled for valid tests.
2. **CI battery state.** CI reported ALMOST FULL at 2560 mV before charging.
   The resting voltage did not reflect audio-load behavior.
3. **Missing DLE after reconnect.** Fresh CI connections can negotiate without
   DLE, causing severe choppiness and L2CAP stalls. Negotiate DLE 167/2120 on CI
   after reconnect.
4. **Connection order and handle mapping.** Reversing CI and HA changed which
   device suffered host stalls. CI first on handle 16 and HA second on handle 17
   was best for `0x04d763f7`, though handles could change after reconnects.
5. **Paired NOCP scheduling.** Paired firmwares group NOCP events about 39 ms
   apart even when host writes are 20 ms apart. This is the main remaining
   controller limitation.
6. **Use NOCP cadence to judge dual-link quality.** Streamer totals and host
   write gaps can look clean. `tools/check_cadence.py` exposes paired NOCP
   bursts and credit waits directly.
7. **Volume is not a reliability fix.** Lowering volume from 127 to 80 did not
   reduce stalls and produced some of the worst retry counts.
8. **CPU governor is not a fix.** Performance governor on `0x04be960c` did
   not stop CI link timeouts.

## Best attempted dual-link configuration

- Firmware `0x04d763f7`
- Connect CI first for handle 16
- Connect HA second for handle 17
- Negotiate DLE on both handles
- Keep phone Bluetooth off and CI charged
- Use `--all --le-phy 2m --le-interval-ms 20 --le-latency 10 --le-ce-ms 3.75,3.75 --le-handle 16 --le-handle 17`

Result is capable of a 30 s run with clean host timing, but it is not
consistent across repeats.

## Open questions for review

1. **Is paired NOCP delivery around 39 ms expected when two 20 ms ASHA links
   share one RTL8852BE-VT controller?** The related binaural ASHA project
   describes the controller serving each link every other event. Is this a
   hard controller limitation, or does the CE-length path or another host
   setting change it?
2. **How much of the intermittent credit stall is the kernel identifier-0
   credit bug?** The related project documents a Linux fix for dropping LE
   Flow Control Credit packets with identifier 0, plus a CE-length workaround.
   These captures do not isolate that bug. Repeating the run with those fixes
   would separate a known kernel drop from controller scheduling.
3. **Can BlueZ or kernel connection settings change the paired schedule
   without asymmetric delay?** Asymmetric settings did not remove the paired
   schedule and add delay not represented by ASHA RenderDelay. CE length was
   tested through raw HCI only, not the patched kernel parameter.
4. **Is `0x04d763f7` worth further firmware investigation?** It produced the
   cleanest paired-tone and host-side dual-link runs, but repeats were not
   consistent. It is unclear whether that clean window reflects a real
   firmware advantage or a transient scheduling state.

## Try it with a CI and hearing aid

You need a CI and a hearing aid that both expose ASHA transports, and a
Realtek adapter that BlueZ can use. Phone Bluetooth must be off. Stop PipeWire
playback and any automatic ASHA service before this test so the two paths do
not contend for the transports.

1. Check the adapter and current firmware:

   ```bash
   python3 tools/realtek_bt_report.py
   ```

2. Check that BlueZ sees both transports:

   ```bash
   python3 asha/asha_stream.py --list
   ```

3. Start a capture in another terminal:

   ```bash
   sudo btmon -w realtek-dual.btsnoop
   ```

4. Play a short dual tone, then inspect the cadence:

   ```bash
   python3 asha/asha_stream.py --all --tone 30 --volume 20
   python3 tools/check_cadence.py realtek-dual.btsnoop
   ```

   The result to compare is the NOCP pattern. On RTL8852BE-VT, two equal
   20 ms links should show paired NOCP completions about 1 ms apart every
   about 40 ms. `realtek_bt_report.py --capture realtek-dual.btsnoop` adds
   host and adapter data to the cadence summary.

5. For a longer or realistic test, use the same streamer with a file and a
   volume you normally use. Keep one test per boot or reconnect where
   possible.

## Reference logs

- [`logs/realtek/`](../logs/realtek/README.md) contains the equal-interval,
  unequal-interval, DLE 27, and DLE 251 control captures from the earlier
  linux-bluetooth report.
- [`logs/firmware-tests/`](../logs/firmware-tests/README.md) contains the
  firmware comparison and baseline captures.
- [`logs/bluez/`](../logs/bluez/README.md) contains the BlueZ ASHA lifecycle
  evidence and the `audio_test2` trace.

The stock `audio_test2` capture is the same trace as
`logs/bluez/stock_cycle.btsnoop`.

## Feedback and trial suggestions

Feedback from other RTL8852BE-VT setups is welcome. Useful trials include a
different host or adapter, a replacement-controller comparison, a rerun with
the kernel identifier-0 credit fix applied, and a test of the kernel
`le_conn_ce_len` parameter. Reports of what worked, what did not, and the
resulting NOCP cadence are welcome.
