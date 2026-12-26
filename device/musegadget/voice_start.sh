#!/bin/sh
# Enable Muse voice autoboot and start/restart it via S99speaker.sh supervisor.
# RAM safety: old muse_voice.py / musegadget run instances MUST be fully gone
# before restarting, otherwise two KWS daemons trigger OOM -> watchdog reset.
touch /userdata/musegadget/autoboot_muse
if [ ! -x /oem/bin/speaker_app.orig ]; then
  echo "error: /oem/bin/speaker_app.orig missing; wrapper not installed"
  exit 1
fi

for p in $(ps w | grep 'python3.9 -m musegadget' | grep -v grep | awk '{print $1}'); do
  kill "$p" 2>/dev/null
done
for p in $(ps w | grep 'muse_voice.py' | grep -v grep | awk '{print $1}'); do
  kill "$p" 2>/dev/null
done
killall arecord mpg123 2>/dev/null || true

# Wait up to 8s for old voice daemons to exit; escalate to kill -9 if stuck
n=0
while [ $n -lt 40 ]; do
  ps w | grep -q '[m]use_voice.py' || break
  sleep 0.2
  n=$((n+1))
done
for p in $(ps w | grep '[m]use_voice.py' | awk '{print $1}'); do
  kill -9 "$p" 2>/dev/null
done

/etc/init.d/S99speaker.sh restart
sleep 8
echo "--- muse_voice processes ---"
ps w | grep '[m]use_voice.py'
tail -n 15 /tmp/muse_voice.log
