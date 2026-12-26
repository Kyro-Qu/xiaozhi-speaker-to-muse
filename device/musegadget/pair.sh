#!/bin/sh
# Open the Muse Bluetooth pairing window.
# Usage: sh /userdata/musegadget/pair.sh [timeout_seconds]   (default 600)
# Stops any musegadget service/pair first and WAITS for it to exit (memory is
# tight: two Python processes + speaker_app = OOM -> watchdog reset).
D=/userdata/musegadget
T=${1:-600}
stop_mg() {
  for p in $(ps w | grep 'python3.9 -m musegadget' | grep -v grep | awk '{print $1}'); do kill "$p" 2>/dev/null; done
  n=0
  while [ $n -lt 50 ]; do
    ps w | grep -q '[p]ython3.9 -m musegadget' || return 0
    sleep 0.2; n=$((n+1))
  done
  echo "warning: old musegadget still alive after 10s"
}
stop_mg
sleep 1
echo "=== pair window $(date) timeout=${T}s ===" >> $D/pair.log
setsid /userdata/runtime/musegadget.sh pair --timeout "$T" >> $D/pair.log 2>&1 < /dev/null &
echo $! > $D/pair.pid
sleep 4
echo "pair pid=$(cat $D/pair.pid)"
tail -4 $D/pair.log
