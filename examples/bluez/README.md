# BlueZ ASHA lifecycle evidence

These files support
[`docs/bluez_asha_lifecycle.md`](../../docs/bluez_asha_lifecycle.md) and
[BlueZ issue #3097](https://github.com/bluez/bluez/issues/3097).

Bluetooth addresses use the same placeholder scheme as the other captures:

```text
adapter  02:00:00:00:00:01
CI       02:00:00:00:00:02
HA       02:00:00:00:00:03
```

Included files:

- `stock_journal_redacted.log`: stock BlueZ 5.88 bluetoothd journal excerpt
  showing `Failed to send AudioControlPoint command: 4`, `Connection refused`,
  and `Missing ASHA set`.
- `stock_cycle_redacted.btsnoop`: redacted stock BlueZ 5.88 capture with the
  failing exchange on both ASHA handles. This is the trace attached to BlueZ
  issue #3097.
- `patched_async_stop_cycle_redacted.txt`: btmon text excerpt from patched
  BlueZ 5.88 showing ACP START and STOP as Write Requests, their Write
  Responses, AudioStatus `00`, and only then the L2CAP Disconnection
  Request and Response.
- `patched_async_stop_stress.log`: ten immediate Acquire/Release cycles after
  the async STOP patch.
