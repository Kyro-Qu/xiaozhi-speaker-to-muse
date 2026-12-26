#!/bin/sh
# Roll RK3308 Muse voice back to an archived iteration (default: iter00_baseline).
# Usage: sh /userdata/musegadget/backups/rollback.sh [iter_dir_name]
B=/userdata/musegadget/backups
IT=${1:-iter00_baseline}
S=$B/$IT
[ -d "$S" ] || { echo "no such iteration: $S"; exit 1; }
[ -f "$S/muse_voice.py" ] && cp -p "$S/muse_voice.py" /userdata/musegadget/muse_voice.py
if [ -f "$S/speaker_app.wrapper" ]; then cp -p "$S/speaker_app.wrapper" /oem/bin/speaker_app; fi
if [ -f "$S/speaker_app" ]; then cp -p "$S/speaker_app" /oem/bin/speaker_app; fi
if [ -f "$S/voice_tuning.env" ]; then cp -p "$S/voice_tuning.env" /userdata/musegadget/voice_tuning.env; else echo 'VOICE_EXTRA_ARGS=""' > /userdata/musegadget/voice_tuning.env; fi
chmod +x /oem/bin/speaker_app
for p in $(ps w | grep muse_voice.py | grep -v grep | awk '{print $1}'); do kill "$p" 2>/dev/null; done
killall arecord mpg123 2>/dev/null
/etc/init.d/S99speaker.sh restart
sleep 8
echo "rolled back to $IT"
tail -n 12 /tmp/muse_voice.log
