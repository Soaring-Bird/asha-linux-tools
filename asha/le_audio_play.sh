#!/usr/bin/env bash
# Play one audio file to an ASHA LE Audio device (single sink ASE workaround).
# Usage: HA_ADDR=AA:BB:CC:DD:EE:FF le_audio_play.sh AUDIO_FILE
set -euo pipefail
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"

: "${HA_ADDR:?set HA_ADDR to the Bluetooth address of the LE Audio device}"
ADDR="$HA_ADDR"
UND="${ADDR//:/_}"
CARD_PATH="bluez_card.${UND}"
BT_DEV=$(busctl tree org.bluez 2>/dev/null | grep -oE "/org/bluez/hci[0-9]+/dev_${UND}" | head -1 || true)
[ -n "$BT_DEV" ] || BT_DEV="/org/bluez/hci0/dev_${UND}"
FILE="${1:?usage: $0 AUDIO_FILE}"

[ -f "$FILE" ] || { echo "no such file: $FILE" >&2; exit 1; }

# Find card id and profile indices from pw-dump
read -r CARD_ID BAP_SINK_IDX ASHA_IDX < <(python3 - <<PY
import json,subprocess
d=json.loads(subprocess.check_output(["pw-dump"]))
for o in d:
    p=o.get('info',{}).get('props',{})
    if p.get('device.name')=='${CARD_PATH}':
        ep=o.get('info',{}).get('params',{}).get('EnumProfile',[])
        m={e['name']:e['index'] for e in ep}
        print(o['id'], m.get('bap-sink',0), m.get('asha-sink',0))
        break
PY
)
[ -n "${CARD_ID:-}" ] || { echo "hearing-aid card not found" >&2; exit 1; }

restore() {
  wpctl set-profile "$CARD_ID" "$ASHA_IDX" >/dev/null 2>&1 || true
}
trap restore EXIT

echo "[1/4] profile -> bap-sink (card $CARD_ID)"
wpctl set-profile "$CARD_ID" "$BAP_SINK_IDX" >/dev/null
sleep 1.5

# Remove the BAP source node so only the sink ASE remains
SRC_NODES=$(pw-dump 2>/dev/null | python3 -c "
import json,sys
for o in json.load(sys.stdin):
    p=o.get('info',{}).get('props',{})
    if p.get('node.name','').startswith('bluez_input.${UND}'):
        print(o['id'])
")
for n in $SRC_NODES; do
  echo "[2/4] destroy BAP source node $n"
  pw-cli destroy "$n" >/dev/null 2>&1 || true
done
sleep 0.4

# Clear source endpoint configuration / release source transport
SRC_EP="${BT_DEV}/pac_source0"
SRC_TR=$(busctl tree org.bluez 2>/dev/null | grep -oE "${BT_DEV}/pac_source0/fd[0-9]+" | head -1 || true)
if [ -n "$SRC_TR" ]; then
  echo "[3/4] ClearConfiguration $SRC_TR"
  busctl call org.bluez "$SRC_EP" org.bluez.MediaEndpoint1 ClearConfiguration o "$SRC_TR" >/dev/null 2>&1 || true
fi
sleep 0.3

SINK_NAME="bluez_output.${UND}.1"
echo "[4/4] playing via $SINK_NAME: $FILE"
pw-play --target "$SINK_NAME" "$FILE"
