# BlueZ ASHA lifecycle and teardown findings

Date 2026-12-24

Upstream issue: [BlueZ issue #3097](https://github.com/bluez/bluez/issues/3097)

Reproducer: `asha/bluez_asha_lifecycle_repro.py`

## Summary

BlueZ 5.88 closes the ASHA L2CAP CoC before the ACP `Stop` transaction
completes. A normal `MediaTransport1.Release()` races the STOP Write Request
with CoC teardown, producing ATT `Invalid PDU (0x04)` and a daemon log line
`Failed to send AudioControlPoint command: 4`.

After that race, an immediate `Acquire()`/`Release()` cycle can return an
empty D-Bus reply, wait for the 3 s D-Bus timeout, or leave the transport in a
state where every later `Acquire()` fails with `org.bluez.Error.NotAuthorized`.

## Environment

- BlueZ 5.88 (`34b6f8e`, Arch package 5.88-1.1) with `Experimental = true`
- Kernel `7.3.3-1-cachyos`
- Adapter Realtek RTL8852BE-VT
- Nucleus 8 and GN/ReSound ASHA transports
- No PipeWire patches required

## Observed failures

### 1. Release tears down the CoC before STOP completes

Stock BlueZ sends the L2CAP Disconnection Request before the ACP STOP Write
Request completes:

```text
< LE L2CAP: Disconnection Request
< ATT: Write Request handle 0x0079 data 02 (ACP Stop)
> ATT: Error Response: Invalid PDU (0x04)
> ATT: AudioStatus notification data fe
```

The daemon logs:

```text
src/shared/asha.c:asha_acp_sent() Failed to send AudioControlPoint command: 4
```

### 2. Immediate re-Acquire fails after Release

Stock 5.88 in a 0 ms Acquire/Release loop:

```text
cycle 0: acquire ok
cycle 1: ERROR after 97.4 ms: Method "Acquire" returned type "()", but expected "(hqq)"
cycle 2: ERROR after 3003.3 ms: Timeout was reached
cycles 3-9: ERROR: org.bluez.Error.NotAuthorized
```

The daemon also logs a CoC connect failure:

```text
profiles/audio/asha.c:connect_cb() connect to ... Connection refused (111)
```

### 3. Missing ASHA set after disconnect

After a successful Acquire and later disconnect:

```text
src/shared/asha.c:update_asha_set() Missing ASHA set
```

## Root causes

- `profiles/audio/asha.c:bt_asha_device_stop()` queues ACP STOP and immediately
  shuts down the CoC. It does not wait for Write Response and AudioStatus
  before completing `Release()`.
- `profiles/audio/asha.c:connect_cb()` returns on CoC connection failure
  without invoking the pending callback. The pending `Acquire()` remains
  owned until timeout or removal.
- `src/shared/asha.c:asha_acp_sent()` invokes the state callback before
  resetting `ASHA_STARTING`, so a failed `Acquire()` is not completed.
- `profiles/audio/transport.c:asha_transport_state_cb()` replies with an
  empty success to a pending `Acquire()` in the `ASHA_STOPPED` path. The
  D-Bus method expects `(hqq)`.
- `transport_asha_suspend()` publishes `State=idle` before the release
  callback removes the previous owner, allowing a fast client to call
  `Acquire()` while the previous owner still exists.
- `src/shared/asha.c:bt_asha_reset()` clears `hisyncid` before calling
  `update_asha_set(false)`. The set lookup uses `hisyncid`, so removal fails
  and leaves a stale set entry.

## Expected behavior

- `Release()` should send ACP STOP as a Write Request, wait for its Write
  Response and AudioStatus notification, and only then close the CoC and
  report the transport idle.
- A failed `Acquire()` should return a normal BlueZ D-Bus error such as
  `org.bluez.Error.Failed: Input/output error` and release its pending owner.
- Set removal should identify the object directly so reset and free cannot
  log `Missing ASHA set` or leave a stale pointer.

## Proposed fix

The patch series attached to BlueZ issue #3097:

1. **Fix CoC connect and release error paths**
   - propagate CoC connect failures and cancel pending connects
   - reply EIO to a pending Acquire instead of empty success
   - reset ASHA state before invoking the ACP failure callback
   - do not publish idle before the owner is removed
   - cancel `ASHA_STARTING` on stop
2. **Wait for STOP completion before closing the CoC**
   - send STOP as an ASHA-compliant Write Request
   - wait for Write Response and AudioStatus with a bounded timeout
   - close the CoC and complete `Release()` only afterward
   - supersede the `d3e258ce4` STOP-Write-Command workaround on current master

BlueZ master already contains `e7570aec8` for `Missing ASHA set`. That change
is also needed as a backport for 5.88. Current master contains `d3e258ce4`
which masks the `Invalid PDU` log but still completes Release before STOP and
does not fix the Acquire failure paths.

## Verification

- Stock 5.88, 0 ms Acquire/Release loop: empty reply, 3 s timeout, then
  persistent `NotAuthorized`.
- Patched 5.88, same loop: 10/10 cycles succeeded, Release took 59 to 161 ms,
  no daemon errors.
- Patched HCI trace: STOP Write Request, Write Response, AudioStatus `00`, CoC
  Disconnection Request and Response. No `Invalid PDU` and no `fe`.
- Patched 1 s G.722 tone: 50/50 frames sent, 0 dropped, no daemon errors.
- Patched Acquire/Release/disconnect: no `Missing ASHA set`.

Supporting excerpts are in
[`examples/bluez/`](../examples/bluez/README.md):

- `stock_journal_redacted.log` for the stock journal lines
- `stock_cycle_redacted.btsnoop` for the failing exchange on both handles
- `patched_async_stop_cycle_redacted.txt` for the STOP ordering after the fix
- `patched_async_stop_stress.log` for the ten immediate Acquire/Release cycles

The redacted stock trace is also attached to BlueZ issue #3097.
