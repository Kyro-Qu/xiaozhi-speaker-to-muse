#!/bin/sh
# Muse Linux Device SDK launcher for RK3308 xiaozhi speaker (userdata runtime prototype)
BASE=/userdata/runtime
[ -f "$BASE/musegadget-env.sh" ] && . "$BASE/musegadget-env.sh"
exec "$BASE/usr/bin/python3.9" -m musegadget "$@"
