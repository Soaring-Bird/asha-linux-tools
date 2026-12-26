# LE Audio profiles missing after a bluetoothd restart

## Symptom

A connected LE Audio hearing aid exposes ASCS, PACS, and BASS GATT services,
but the PipeWire card offers only:

```
off
asha-sink
```

The expected `bap-sink`, `bap-source`, and `bap-duplex` profiles are missing,
so `asha/le_audio_play.sh` cannot select `bap-sink`.

## Cause

The user WirePlumber process started before the current `bluetoothd` process.
After `bluetoothd` was restarted, WirePlumber did not register its LE Audio BAP
MediaEndpoints with the new process. Restarting the hearing aid connection
alone does not fix a stale WirePlumber process.

## Fix

Restart user WirePlumber, then reconnect the device so BlueZ and PipeWire
enumerate the BAP profiles on the fresh connection:

```bash
systemctl --user restart wireplumber
```

Check the card profiles with:

```bash
pactl list cards | grep -A25 "bluez_card."
```

Reconnect the hearing aid, wait a few seconds, and confirm that `bap-sink`,
`bap-source`, and `bap-duplex` are listed again.

Before reconnecting or performing a controller reset, compare the service
start times:

```bash
systemctl status bluetooth --no-pager
systemctl --user status wireplumber --no-pager
```

If `bluetoothd` is newer than WirePlumber, restart WirePlumber first.

## Optional systemd drop-in

A system-wide drop-in can refresh the user WirePlumber process whenever
`bluetooth.service` starts. Replace `YOUR_USER` and `YOUR_UID` before use:

```ini
# /etc/systemd/system/bluetooth.service.d/10-restart-wireplumber.conf
[Service]
ExecStartPost=-+/usr/bin/runuser -u YOUR_USER -- env XDG_RUNTIME_DIR=/run/user/YOUR_UID DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/YOUR_UID/bus /usr/bin/systemctl --user try-restart --no-block wireplumber
```

Then reload systemd and test:

```bash
sudo systemctl daemon-reload
sudo systemctl restart bluetooth.service
```

The `+` prefix is required so systemd allows `runuser` to drop privileges
outside the sandboxed `bluetooth.service`. Without it, `runuser` fails with
`cannot set groups: Operation not permitted`. The leading `-` tells systemd to
ignore a failed command so Bluetooth startup is not blocked.
