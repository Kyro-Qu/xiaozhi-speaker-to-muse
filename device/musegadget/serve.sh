#!/bin/sh
# Start the Muse Gadget service (prototype, unprivileged daemon on userdata).
# Stops any previous instance first. Memory note: the service uses ~26 MB RSS;
# do NOT run it together with `musegadget pair` on this 116 MB device.
D=/userdata/musegadget
PIDF=$D/musegadget.pid
if [ -f "$PIDF" ]; then
  OLD=$(cat "$PIDF" 2>/dev/null)
  [ -n "$OLD" ] && kill "$OLD" 2>/dev/null && sleep 1
fi
for p in $(ps w | grep 'python3.9 -m musegadget run' | grep -v grep | awk '{print $1}'); do kill $p 2>/dev/null; done
sleep 1
setsid /userdata/runtime/musegadget.sh run --run-as root >> $D/musegadget.log 2>&1 < /dev/null &
echo $! > $PIDF
sleep 3
echo "musegadget service pid=$(cat $PIDF)"
tail -3 $D/musegadget.log
