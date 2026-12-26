#!/bin/sh
# Disable Muse voice autoboot and restore stock Xiaozhi speaker_app permanently.
rm -f /userdata/musegadget/autoboot_muse /tmp/muse_voice.pid
for p in $(ps w | grep 'muse_voice.py' | grep -v grep | awk '{print $1}'); do
  kill "$p" 2>/dev/null
done
killall arecord mpg123 2>/dev/null || true
sleep 1
/etc/init.d/S99speaker.sh restart
sleep 3
ps w | grep -E 'speaker_app|muse_voice|bluetoothd' | grep -v grep
