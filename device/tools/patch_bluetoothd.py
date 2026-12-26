#!/usr/bin/env python3
"""Patch the stock BlueZ 5.68 bluetoothd from the RK3308 speaker (GATT write length bug).

Background
----------
The stock bluetoothd shipped with the IceOS 0.1.8 speaker is BlueZ 5.68
(aarch64 PIE, stripped, 1,303,088 bytes). Its src/gatt-server.c counts the ATT
header inside `length`:

    write_cb():       check_length(length, 0)            # 512 + 2 > 512 -> status 0x0d
    prep_write_cb():  check_length(length + offset, 0)   # 4-byte header + offset

So the 512-byte single ATT Write used by Muse's `provision_v2` is rejected with
`Invalid Attribute Value Length` (ATT status 13). Official install.sh tries to
work around it with `[GATT] ExchangeMTU = 256`, but BlueZ 5.68's main.c has a
reversed range check (`if (tmp < max)`) that rejects every value below 517.

This script changes three bytes inside three `cmp` instructions (one byte each)
in the exact binary identified by ORIG_SHA256. (The byte edited is byte 1 of
the little-endian 4-byte instruction, so the offsets are instruction+1):

    0xbd389 (insn 0xbd388): cmp w22,#0x200 -> #0x204 (prep_write_cb, pdu len 512->516)
    0xbd39d (insn 0xbd39c): cmp w0,#0x200  -> #0x204 (prep_write_cb, length+offset 512->516)
    0xbe31d (insn 0xbe31c): cmp w23,#0x200 -> #0x202 (write_cb, length+2 header limit 512->514)

If your bluetoothd has a different SHA256 (different firmware/disto), DO NOT
run this blindly: the script will refuse. Compare the disassembly around the
`check_length` inlines (capstone/objdump/aarch64-linux-gnu-objdump) and adjust.

Usage
-----
    python3 patch_bluetoothd.py <bluetoothd.orig> <bluetoothd.patched>
"""

import hashlib
import sys

ORIG_SHA256 = "08b2b29d97a24b051450dd200ac1cf4e2b01a52f31af7e1f4a103994bebbcdd7"
PATCHED_SHA256 = "87db218a7724e01db43c8c423ce299e701fcef69838121d1a081735579e729ad"

# (file offset, expected original byte, new byte, description)
PATCHES = [
    (0xBD389, 0x02, 0x12, "prep_write_cb (insn 0xbd388): cmp #0x200 -> cmp #0x204 (pdu len 512 -> 516)"),
    (0xBD39D, 0x00, 0x10, "prep_write_cb (insn 0xbd39c): cmp #0x200 -> cmp #0x204 (length+offset 512 -> 516)"),
    (0xBE31D, 0x02, 0x0A, "write_cb (insn 0xbe31c): cmp #0x200 -> cmp #0x202 (length incl. 2-byte handle 512 -> 514)"),
]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    src, dst = sys.argv[1], sys.argv[2]
    with open(src, "rb") as f:
        data = bytearray(f.read())

    digest = sha256(data)
    if digest == PATCHED_SHA256:
        print("Input is already the patched binary; copying to output.")
        with open(dst, "wb") as f:
            f.write(data)
        return 0
    if digest != ORIG_SHA256:
        print(f"REFUSING: input SHA256 {digest} does not match the known BlueZ 5.68 binary")
        print(f"expected: {ORIG_SHA256}")
        return 1

    for offset, old, new, desc in PATCHES:
        if data[offset] != old:
            print(f"REFUSING: byte at 0x{offset:x} is 0x{data[offset]:02x}, expected 0x{old:02x}")
            return 1
        data[offset] = new
        print(f"patched 0x{offset:x}: 0x{old:02x} -> 0x{new:02x}  ({desc})")

    out_digest = sha256(data)
    if out_digest != PATCHED_SHA256:
        print(f"WARNING: result SHA256 {out_digest} differs from expected {PATCHED_SHA256}")
    else:
        print(f"SHA256 OK: {out_digest}")

    with open(dst, "wb") as f:
        f.write(data)
    print(f"wrote {dst} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())