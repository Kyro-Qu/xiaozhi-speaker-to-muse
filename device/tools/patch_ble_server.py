#!/usr/bin/env python3
"""Insert a 6-handle GATT "pad" service into musegadget's ble_server.py.

Why
---
Pairing on the speaker registers the Muse GATT service from a local Python
process. On Android, the phone caches the GATT database of an adapter across
reconnects (and without root you cannot easily clear that cache). If
bluetoothd is restarted, BlueZ's gatt-db `next_handle` allocator restarts from
0x0015, so the real service moves from 0x001b-0x0020 down to 0x0015-0x001a.
The phone then writes the TX CCCD at its cached handle 0x0020 and gets
`Invalid Handle (0x01)` forever.

The pad service below occupies 6 handles (service decl + char decl + value,
twice) at 0x0015-0x001a, so the real Muse service lands back at 0x001b-0x0020:

    _pad  Service 0000f00d-0000-1000-8000-00805f9b34fb
      char 0000f00d-0001-...  ["write"]
      char 0000f00d-0002-...  ["read", "notify"]

You only need this patch if you hit `Invalid Handle` when re-pairing after
restarting bluetoothd. It is harmless otherwise. The original file is saved
next to the target as `ble_server.py.bak-<timestamp>`.

IMPORTANT: restart bluetoothd right before `musegadget pair` so next_handle
starts fresh at 0x0015 (see pair_with_bluetoothd_patch.sh).

Usage
-----
    python3 patch_ble_server.py /path/to/musegadget/ble_server.py
"""

import shutil
import sys
import time
from pathlib import Path

OLD = """        app = Application(bus)
        service = Service(bus, 0, SERVICE_UUID)"""

NEW = """        app = Application(bus)
        # Handle-alignment pad: occupies 6 GATT handles (0x0015-0x001a) before the
        # real service so the real service lands at 0x001b-0x0020, matching the
        # GATT database the phone may have cached for this adapter (CCCD 0x0020).
        _pad = Service(bus, "pad", "0000f00d-0000-1000-8000-00805f9b34fb")
        _pad.characteristics.append(Characteristic(
            bus, _pad, 0, "0000f00d-0001-1000-8000-00805f9b34fb", ["write"],
        ))
        _pad.characteristics.append(Characteristic(
            bus, _pad, 1, "0000f00d-0002-1000-8000-00805f9b34fb", ["read", "notify"],
        ))
        app.services.append(_pad)
        service = Service(bus, 1, SERVICE_UUID)"""


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    path = Path(sys.argv[1])
    if not path.is_file():
        print(f"not found: {path}")
        return 1
    text = path.read_text(encoding="utf-8")
    if "0000f00d-0000-1000-8000-00805f9b34fb" in text:
        print("already patched (pad service UUID present); nothing to do")
        return 0
    if OLD not in text:
        print("REFUSING: expected snippet not found. Your ble_server.py version differs;")
        print("inspect the `app = Application(bus)` / `service = Service(bus, 0, SERVICE_UUID)`")
        print("lines and insert the pad service manually (see docs/03-BLE配对与BlueZ修复.md).")
        return 1
    backup = path.with_name(path.name + ".bak-" + time.strftime("%Y%m%d%H%M%S"))
    shutil.copy2(path, backup)
    path.write_text(text.replace(OLD, NEW, 1), encoding="utf-8", newline="\n")
    print(f"patched {path}")
    print(f"backup  {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())