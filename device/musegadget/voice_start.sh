#!/bin/sh
# Enable Muse voice autoboot and start/restart it via S99speaker.sh supervisor.
touch /userdata/musegadget/autoboot_muse
if [ -x /oem/bin/speaker_app.orig ]; then
  # Stop any old standalone instances
  for p in $(ps w | grep 'python3.9 -m musegadget run' | grep -v grep | awk '{print $1}'); do
    kill "$p" 2>/dev/null
  done
  for p in $(ps w | grep 'muse_voice.py' | grep -v grep | awk '{print $1}'); do
    kill "$p" 2>/dev/null
  done
  killall arecord mpg123 2>/dev/null || true
  /etc/init.d/S99speaker.sh restart
  sleep 6
  tail -n 15 /tmp/muse_voice.log
else
  echo "error: /oem/bin/speaker_app.orig missing; wrapper not installed"
  exit 1
fi
