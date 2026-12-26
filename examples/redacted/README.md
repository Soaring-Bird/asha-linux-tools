# Redacted example captures

These btsnoop captures are provided for trying `tools/check_cadence.py` without
recording new HCI traffic. Bluetooth addresses were replaced with placeholders:

```
adapter  02:00:00:00:00:01
CI       02:00:00:00:00:02
HA       02:00:00:00:00:03
```

Included captures:

- `single_ci_2026-12-24_redacted.btsnoop`: single ASHA link, 8 second tone,
  20 ms interval, latency 10, CE 3.75 ms, 2M PHY, DLE 251.
- `dual_ci_ha_dle251_2026-12-24_redacted.btsnoop`: two concurrent ASHA links
  with DLE 251, showing paired NOCP completions about 1 ms apart every 40 ms.

Run the cadence analyzer:

```bash
python3 tools/check_cadence.py examples/redacted/single_ci_2026-12-24_redacted.btsnoop
python3 tools/check_cadence.py examples/redacted/dual_ci_ha_dle251_2026-12-24_redacted.btsnoop
```
