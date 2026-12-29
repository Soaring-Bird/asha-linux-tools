# Realtek RTL8852BE-VT reference captures

Sanitized versions of the captures referenced in the earlier linux-bluetooth
report on equal-interval multi-link scheduling for RTL8852BE-VT firmware
`0x06ebc65f`.

Bluetooth addresses use the same placeholder scheme as the other captures:

```text
adapter  02:00:00:00:00:01
CI       02:00:00:00:00:02
HA       02:00:00:00:00:03
```

Included files:

- `equal_control.btsnoop`: equal 20 ms links with DLE 251, showing
  paired NOCP bursts and 40 ms per-link event periods.
- `unequal_25_20.btsnoop`: 20 ms and 25 ms unequal interval control
  run with DLE 251.
- `dle27_short.btsnoop`: explicit DLE 27 on both links.
- `dle251_short2.btsnoop`: DLE 251 short run.
- `audio_test2.log`: stream log from the 10 s dual-tone test.
- `audio_test2_btmon.log`: btmon text from the 10 s dual-tone test.

The redacted `audio_test2` capture is the same trace as
[`logs/bluez/stock_cycle.btsnoop`](../bluez/stock_cycle.btsnoop)
and is not duplicated here.

Analyze the captures with `tools/check_cadence.py`:

```bash
python3 tools/check_cadence.py logs/realtek/equal_control.btsnoop
python3 tools/check_cadence.py logs/realtek/unequal_25_20.btsnoop
python3 tools/check_cadence.py logs/realtek/dle27_short.btsnoop
python3 tools/check_cadence.py logs/realtek/dle251_short2.btsnoop
```
