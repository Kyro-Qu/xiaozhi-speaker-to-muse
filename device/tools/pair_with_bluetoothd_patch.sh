#!/bin/sh
# Restart BlueZ with the patched bluetoothd and open a Muse pairing window.
#
# Prerequisites (all on the speaker):
#   /userdata/musegadget/bluetoothd-patched   <- patched by tools/patch_bluetoothd.py
#   /userdata/musegadget/bluetooth-main.conf  <- from device/musegadget/
#   /userdata/musegadget/pair.sh              <- from device/musegadget/
#   /userdata/runtime/...                     <- Python runtime + musegadget
#
# What it does:
#   1. stops any running musegadget process and waits for it to exit (RAM is tight)
#   2. kills the stock bluetoothd from /etc/init.d/S40bluetoothd
#   3. starts bluetoothd-patched with an empty debug log -> gatt-db next_handle = 0x0015
#   4. makes the adapter discoverable and starts the 20-minute Muse pair window
#
# Usage: sh pair_with_bluetoothd_patch.sh [timeout_seconds]   (default 1200)
D=/userdata/musegadget
T=${1:-1200}
ALIAS="Xiaozhi-Muse"      # pre-pair label; musegadget pair overrides it to MuseGadgetXXXXXX
                          # (ble_server.py sets Adapter1 Alias and Advertisement LocalName
                          #  from local_name, which is MuseGadgetXXXXXX for this SDK).

[ -x "$D/bluetoothd-patched" ] || chmod +x "$D/bluetoothd-patched"

# 1. Stop musegadget/python process so the BLE stack has enough memory
for p in $(ps w | grep 'python3.9 -m musegadget' | grep -v grep | awk '{print $1}'); do
  kill "$p" 2>/dev/null
done
n=0
while [ $n -lt 50 ]; do
  ps w | grep -q '[p]ython3.9 -m musegadget' || break
  sleep 0.2
  n=$((n + 1))
done

# 2. Stop the stock bluetoothd
OLD=$(cat /var/run/bluetoothd.pid 2>/dev/null)
[ -n "$OLD" ] && kill "$OLD" 2>/dev/null
n=0
while [ -n "$OLD" ] && [ -d /proc/$OLD ] && [ $n -lt 30 ]; do
  sleep 0.2
  n=$((n + 1))
done
for p in $(ps w | grep '[b]luetoothd' | awk '{print $1}'); do
  kill -9 "$p" 2>/dev/null
done
sleep 1

# 3. Start patched bluetoothd (empty log; -d '*' adds a lot of I/O, omit in daily use)
rm -f /tmp/btd_patch.log
setsid "$D/bluetoothd-patched" -n -f "$D/bluetooth-main.conf" > /tmp/btd_patch.log 2>&1 < /dev/null &
echo $! > /var/run/bluetoothd.pid
sleep 3
bluetoothctl system-alias "$ALIAS" >/dev/null 2>&1
bluetoothctl discoverable-timeout 0 >/dev/null 2>&1
bluetoothctl discoverable on >/dev/null 2>&1
bluetoothctl show 2>&1 | grep -E 'Alias|Powered|Discoverable:'

# 4. Open the Muse BLE pairing window (stops old service first, starts pair)
sh "$D/pair.sh" "$T"
sleep 3
echo "--- processes ---"
ps w | grep -E 'bluetoothd|musegadget' | grep -v grep | cut -c1-120
echo "--- pair.log tail ---"
tail -n 8 "$D/pair.log"