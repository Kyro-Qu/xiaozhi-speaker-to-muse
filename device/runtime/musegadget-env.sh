#!/bin/sh
# Muse Gadget SDK environment for RK3308 speaker (prototype on userdata)
BASE=/userdata/runtime
R="$BASE/usr"
export LD_LIBRARY_PATH="$R/lib/aarch64-linux-gnu:$R/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PYTHONHOME="$R"
export PYTHONPATH="$R/lib/python3.9/site-packages:$R/lib/python3/dist-packages"
export GI_TYPELIB_PATH="$R/lib/aarch64-linux-gnu/girepository-1.0"
export PATH="$R/bin:$PATH"
export PYTHONUNBUFFERED=1
# musegadget state / runtime paths (writable userdata partition)
export MUSEGADGET_STATE_DIR=/userdata/musegadget
export MUSEGADGET_SOCKET=/userdata/musegadget/musegadget.sock
export MUSEGADGET_COMMANDS_DIR=/userdata/musegadget/commands.d
# Clean Mozilla CA bundle (certifi 2026.11.20): system store ships the two
# compromised eMudhra roots musegadget refuses to connect with.
export SSL_CERT_FILE=/userdata/musegadget/ca-bundle.pem
export SSL_CERT_DIR=/userdata/musegadget/certs.d
